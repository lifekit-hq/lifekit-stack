"""The budget alerts of docs/resource-budget.md, run through promtool against the
provisioned rules. Helpers come from test_alert_rules, which owns the rule parsing."""

from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml
from test_alert_rules import (
    POLICIES,
    PROM_RULES,
    RULES,
    deliveries,
    promtool_cmd,
    promtool_expr_alerts,
    queries,
    threshold,
)

# --- the memory groups of the recording rules ---------------------------------


def group_memory_expr():
    """The `lifekit:group_memory_bytes` recording rule's expression."""
    rules = yaml.safe_load(PROM_RULES.read_text())
    (expr,) = [
        r["expr"]
        for g in rules["groups"]
        for r in g["rules"]
        if r.get("record") == "lifekit:group_memory_bytes"
    ]
    return expr


def squash(text):
    return re.sub(r"\s+", "", text)


def named_group_selectors():
    """Group name -> squashed member selector, from the recording rule's own
    `label_replace(..., "name", ...)` branches (crew containers' is not one)."""
    return {
        name: squash(selector)
        for selector, name in re.findall(
            r'docker_container_memory_usage_bytes\{([^}]*)\}\),\s*"name", "([^"]+)"',
            group_memory_expr(),
        )
    }


def test_crew_containers_subtract_every_named_group():
    """Crew containers are everything minus the named groups, so a group
    missing from their `unless` list is counted twice - once in its own series
    and once with the crew, where it would hide from every budget."""
    block = group_memory_expr().split("unless (", 1)[1].split("))", 1)[0]
    subtracted = {
        squash(sel)
        for sel in re.findall(r"docker_container_memory_usage_bytes\{([^}]*)\}", block)
    }
    named = named_group_selectors()
    assert "openclaw" in named and "crew containers" not in named
    assert subtracted == set(named.values())


# --- the budget alerts (docs/resource-budget.md) -----------------------------

GIB_BYTES = 1024**3
BUDGET_SERIES_MINUTES = 40


def promtool_values(
    expr: str,
    series: list[tuple[str, str]],
    eval_time: str,
    expected: list[tuple[dict, float]],
    interval: str = "1m",
) -> tuple[int, str]:
    """Evaluate `expr` over the real Prometheus recording rules and the input
    series; `expected` is the exact set of (labels, value) the query returns."""
    with tempfile.TemporaryDirectory() as tmp:
        workdir = Path(tmp)
        cmd = promtool_cmd(workdir)
        (workdir / "rules.yml").write_text(PROM_RULES.read_text())
        (workdir / "test.yml").write_text(
            yaml.safe_dump(
                {
                    "rule_files": ["rules.yml"],
                    "evaluation_interval": interval,
                    "tests": [
                        {
                            "interval": interval,
                            "input_series": [
                                {"series": s, "values": v} for s, v in series
                            ],
                            "promql_expr_test": [
                                {
                                    "expr": expr,
                                    "eval_time": eval_time,
                                    "exp_samples": [
                                        {"labels": _labels(lab), "value": val}
                                        for lab, val in expected
                                    ],
                                }
                            ],
                        }
                    ],
                }
            )
        )
        out = subprocess.run(
            [*cmd, "test", "rules", str(workdir / "test.yml")],
            capture_output=True,
            text=True,
            check=False,
            cwd=workdir,
        )
    return out.returncode, out.stdout + out.stderr


def _labels(labels: dict) -> str:
    body = ",".join(f'{k}="{v}"' for k, v in labels.items())
    return "{" + body + "}"


def _container(name, project, service, oneoff, gib):
    selector = (
        f'docker_container_memory_usage_bytes{{name="{name}",project="{project}",'
        f'service="{service}",image="i",oneoff="{oneoff}"}}'
    )
    return selector, f"{gib * GIB_BYTES}x{BUDGET_SERIES_MINUTES}"


def test_memory_over_budget_rule_shape():
    rule = RULES["memory-over-budget"]
    assert rule["for"] == "2h"
    assert rule["noDataState"] == "OK"
    assert threshold(rule) == ("gt", 1)
    assert rule["labels"] == {"severity": "warning", "notify": "once"}


def test_memory_over_budget_judges_live_containers_against_the_budget_and_skips_the_crew():
    # Intent (the budget-alerts task): OpenClaw counts live containers only, so a
    # one-off gateway run stops counting; crew sessions and crew containers hold
    # the rest and never alert.
    (expr,) = queries(RULES["memory-over-budget"])
    series = [
        _container("gw", "openclaw", "openclaw-gateway", "false", 3),
        _container("browser", "openclaw", "openclaw-browser", "false", 1),
        _container("gw-run", "openclaw", "openclaw-gateway", "true", 6),
        _container("worker", "", "", "false", 9),
        (
            'host_group_memory_bytes{group="operator"}',
            f"{9 * GIB_BYTES}x{BUDGET_SERIES_MINUTES}",
        ),
    ]
    code, output = promtool_values(
        expr,
        series,
        f"{BUDGET_SERIES_MINUTES - 1}m",
        [({"name": "openclaw"}, 4 / 3.5)],
    )
    assert code == 0, output


def test_a_docker_run_of_the_gateway_image_counts_as_crew_not_openclaw():
    # Intent (budgets draw the paging alerts' declared-service line): a scratch
    # gateway is a `docker run` of lifekit-openclaw:local. It inherits the
    # image's project and service labels, and container-exporter reads its
    # oneoff empty, so its memory is the crew's, not the openclaw budget's.
    series = [
        _container(
            "openclaw-openclaw-gateway-1", "openclaw", "openclaw-gateway", "false", 3
        ),
        _container("scratch-gw-1", "openclaw", "openclaw-gateway", "", 2),
    ]
    record = "lifekit:group_memory_bytes"
    code, output = promtool_values(
        record,
        series,
        f"{BUDGET_SERIES_MINUTES - 1}m",
        [
            ({"__name__": record, "name": "openclaw"}, 3 * GIB_BYTES),
            ({"__name__": record, "name": "crew containers"}, 2 * GIB_BYTES),
        ],
    )
    assert code == 0, output


def test_memory_over_budget_stays_quiet_inside_the_budget():
    (expr,) = queries(RULES["memory-over-budget"])
    series = [_container("gw", "openclaw", "openclaw-gateway", "false", 3)]
    code, output = promtool_values(
        expr, series, f"{BUDGET_SERIES_MINUTES - 1}m", [({"name": "openclaw"}, 3 / 3.5)]
    )
    assert code == 0, output


def test_disk_over_budget_rule_shape():
    rule = RULES["disk-over-budget"]
    assert rule["for"] == "24h"
    assert rule["noDataState"] == "OK"
    assert threshold(rule) == ("gt", 1)
    assert rule["labels"] == {"severity": "warning", "notify": "once"}


def test_disk_over_budget_compares_each_group_with_its_own_budget():
    (expr,) = queries(RULES["disk-over-budget"])
    series = [
        (f'disk_group_bytes{{group="{g}"}}', f"{gib * GIB_BYTES}x10")
        for g, gib in (("wger", 5), ("openclaw", 10), ("reminder-bot", 1))
    ]
    code, output = promtool_values(
        expr,
        series,
        "5m",
        [
            ({"group": "wger"}, 5 / 4),
            ({"group": "openclaw"}, 10 / 25),
            ({"group": "reminder-bot"}, 1 / 2),
        ],
    )
    assert code == 0, output


def _avail_series(start_gib: float, lost_gib_per_day: float, days: int = 7):
    step = round(lost_gib_per_day * GIB_BYTES / 24)
    sign = "-" if step >= 0 else "+"
    return (
        'node_filesystem_avail_bytes{mountpoint="/"}',
        f"{round(start_gib * GIB_BYTES)}{sign}{abs(step)}x{days * 24}",
    )


@pytest.mark.parametrize(
    ("lost_gib_per_day", "fires"),
    [
        # 126 GiB free, 5 GiB lost a day: 91 GiB left after the week, 21 GiB after
        # the next 14 days.
        (5, False),
        # 10 GiB a day: 56 GiB left after the week, 84 GiB short 14 days on.
        (10, True),
        (-2, False),
    ],
)
def test_disk_fill_forecast_fires_when_the_weeks_pace_empties_it_within_14_days(
    lost_gib_per_day, fires
):
    rule = RULES["disk-fills-within-14-days"]
    assert threshold(rule) == ("lt", 0)
    (expr,) = queries(rule)
    code, output = promtool_expr_alerts(
        f"({expr}) < 0", [_avail_series(126, lost_gib_per_day)], "167h", interval="1h"
    )
    if fires:
        assert code != 0 and "got:" in output, output
    else:
        assert code == 0, output


def test_budget_alerts_tell_the_owner_once_and_the_other_warnings_stay_muted():
    # Intent (the budget-alerts task): the owner hears once. A warning is muted
    # by the policy unless it carries notify=once, which reaches Telegram unmuted
    # with a repeat interval no alert outlasts.
    doc = yaml.safe_load(POLICIES.read_text().replace("__HEARTBEAT_ROUTES__", ""))
    (root,) = doc["policies"]
    for uid in ("memory-over-budget", "disk-over-budget"):
        sent = deliveries(
            root, {"alertname": RULES[uid]["title"], **RULES[uid]["labels"]}, {}
        )
        assert len(sent) == 1 and sent[0]["receiver"] == "telegram-lifekit", uid
        assert sent[0]["mute"] == [], uid
        assert sent[0]["repeat_interval"] == "8760h", uid
    fill = RULES["disk-fills-within-14-days"]
    sent = deliveries(root, {"alertname": fill["title"], **fill["labels"]}, {})
    assert all(d["mute"] for d in sent)
