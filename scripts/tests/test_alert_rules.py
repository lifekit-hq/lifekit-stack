"""Semantics of the provisioned Grafana alert rules, parsed as YAML.

Docker metric names are checked against what the exporter really emits for a
fake daemon, not against its source text.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
from ci_tools import tool_missing

yaml = pytest.importorskip("yaml")

REPO = Path(__file__).resolve().parents[2]
PROM_RULES = REPO / "compose/observability/prometheus/rules.yml"
DOC = yaml.safe_load(
    (REPO / "compose/observability/grafana/provisioning/alerting/rules.yml").read_text()
)
RULES = {r["uid"]: r for g in DOC["groups"] for r in g["rules"]}

_SPEC = importlib.util.spec_from_file_location(
    "exporter", REPO / "compose/container-exporter/exporter.py"
)
exporter = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(exporter)


def emitted_docker_metrics() -> set[str]:
    inspect = {
        "Id": "x",
        "Name": "/x",
        "RestartCount": 0,
        "State": {
            "Status": "running",
            "Running": True,
            "Restarting": False,
            "OOMKilled": False,
            "ExitCode": 0,
            "StartedAt": "2026-09-13T09:23:03.800309061Z",
            "FinishedAt": "2026-09-13T09:23:05.689913813Z",
            "Health": {"Status": "healthy"},
        },
        "Config": {"Labels": {}},
    }
    stats = {"memory_stats": {"usage": 2, "limit": 3, "stats": {"inactive_file": 1}}}
    samples = exporter.container_samples(inspect, stats)
    samples.append(("docker_exporter_scrape_errors", {}, 0.0))
    return {name for name, _, _ in samples}


def queries(rule: dict) -> list[str]:
    return [
        d["model"]["expr"] for d in rule["data"] if d["datasourceUid"] == "prometheus"
    ]


def threshold(rule: dict) -> tuple[str, float]:
    (cond,) = [d for d in rule["data"] if d["model"]["refId"] == rule["condition"]]
    evaluator = cond["model"]["conditions"][0]["evaluator"]
    return evaluator["type"], evaluator["params"][0]


def test_no_rule_is_paused():
    assert not [uid for uid, r in RULES.items() if r.get("isPaused")]


def test_retired_rule_is_deleted_not_provisioned():
    deleted = {r["uid"] for r in DOC["deleteRules"]}
    for uid in (
        "container-memory-near-limit",
        "root-filesystem-readonly",
        "fleet-summary-stale",
        "fleet-summary-invalid",
        "fleet-summary-invalid-24h",
        "scout-judge-behind",
        "inbox-notes-stalled",
    ):
        assert uid not in RULES
        assert uid in deleted


def test_rules_only_reference_real_metrics():
    exprs = "\n".join(e for r in RULES.values() for e in queries(r))
    assert "openclaw_prometheus_series_dropped_total" not in exprs
    real = emitted_docker_metrics()
    for uid, rule in RULES.items():
        for expr in queries(rule):
            for name in re.findall(r"\bdocker_[a-z_]+", expr):
                assert name in real, f"{uid}: {name} is not exported"


@pytest.mark.parametrize(
    ("uid", "metric", "severity", "op", "limit"),
    [
        ("container-oom-killed", "docker_container_oom_killed", "critical", "gt", 0),
        (
            "textfile-collector-stale",
            "node_textfile_mtime_seconds",
            "warning",
            "gt",
            900,
        ),
        (
            "textfile-collector-scrape-error",
            "node_textfile_scrape_error",
            "warning",
            "gt",
            0,
        ),
        (
            "finance-backup-verify-stale",
            "finance_backup_last_verified_age_seconds",
            "warning",
            "gt",
            9 * 86400,
        ),
        (
            "finance-retention-stale",
            "finance_retention_last_run_age_seconds",
            "warning",
            "gt",
            2 * 86400,
        ),
        (
            "finance-job-consecutive-failures",
            "finance_job_consecutive_failures",
            "warning",
            "gt",
            1,
        ),
        ("weekly-release-not-merged", "weekly_release_blocked", "warning", "gt", 0),
        ("ledger-finance-drift", "ledger_finance_drift_file", "warning", "gt", 0),
    ],
)
def test_new_rules(uid, metric, severity, op, limit):
    rule = RULES[uid]
    assert any(metric in e for e in queries(rule))
    assert rule["labels"]["severity"] == severity
    assert threshold(rule) == (op, limit)


def test_host_ram_alert_uses_available_not_bare_free():
    rule = RULES["host-ram-nearly-exhausted"]
    assert any("node_memory_MemAvailable_bytes" in e for e in queries(rule))
    assert rule["labels"]["severity"] == "critical"
    assert threshold(rule) == ("lt", 0.10)


def test_tmp_filesystem_alert_uses_avail_over_size():
    rule = RULES["tmp-filesystem-nearly-full"]
    (expr,) = queries(rule)
    assert "tmp_filesystem_avail_bytes" in expr
    assert "tmp_filesystem_size_bytes" in expr
    assert rule["labels"]["severity"] == "warning"
    assert threshold(rule) == ("lt", 0.20)


def test_host_swap_alert_requires_ram_pressure_too():
    # Swap used alone sits near 100% permanently on this box (no swap-back-in),
    # so the rule must gate on available RAM as well, not swap in isolation.
    rule = RULES["host-swap-and-ram-pressure"]
    (expr,) = queries(rule)
    assert "node_memory_SwapTotal_bytes" in expr
    assert "node_memory_SwapFree_bytes" in expr
    assert "node_memory_MemAvailable_bytes" in expr
    assert " and " in expr
    assert rule["labels"]["severity"] == "warning"
    assert threshold(rule) == ("lt", 0.20)


def test_quota_pace_rule_active_and_no_five_hour_rule():
    rule = RULES["claude-quota-behind-pace"]
    assert rule["labels"]["severity"] == "warning"
    assert any("claude_quota_reserve_percent_points" in e for e in queries(rule))
    assert not [
        uid for uid, r in RULES.items() if any("five_hour" in e for e in queries(r))
    ]


def test_near_cap_rule_threshold():
    assert threshold(RULES["container-near-memory-cap"]) == ("gt", 90)


def test_memory_rules_ship_and_the_per_group_budget_rules_are_retired():
    assert set(RULES) >= {
        "host-memory-pressure",
        "container-near-memory-cap",
        "host-swap-high",
    }
    assert threshold(RULES["host-swap-high"]) == ("gt", 75)
    retired = {
        "project-memory-over-budget",
        "host-group-over-budget",
        "burst-pool-over-budget",
    }
    assert not retired & set(RULES)
    # Provisioning only adds and updates: a retired uid must be named to be deleted.
    assert retired <= {d["uid"] for d in DOC["deleteRules"]}


GIB = 1073741824
HOST_GAUGE_INTERVAL_S = 300
SCRAPE_INTERVAL_S = 15

_COMPARE = r"\(\s*(?:(?P<fn>rate)\((?P<metric>\w+)\[(?P<win>\d+)m\]\)|(?P<bare>\w+))\s*(?P<op>[<>])\s*(?P<rhs>[\d\s*()]+?)\s*\)"


def fires(expr: str, samples: dict[str, float]) -> bool:
    """Evaluate the pressure expression: `A or on() B` over scalar samples.

    A side with no sample yields no series, as in Prometheus, so it is false.
    """
    sides = re.split(r"\s+or\s+on\(\)\s+", " ".join(expr.split()))
    assert len(sides) == 2
    verdicts = []
    for side in sides:
        m = re.fullmatch(_COMPARE, side)
        assert m, side
        key = m["metric"] or m["bare"]
        if key not in samples:
            verdicts.append(False)
            continue
        rhs = eval(m["rhs"], {"__builtins__": {}})  # arithmetic literals only
        value = samples[key]
        verdicts.append(value < rhs if m["op"] == "<" else value > rhs)
    return any(verdicts)


def rate_window_seconds(expr: str) -> int:
    (win,) = re.findall(r"rate\(\w+\[(\d+)m\]\)", expr)
    return int(win) * 60


def rank_of(expr: str, groups: dict[str, float]) -> list[str]:
    """Evaluate `topk(n, m) [unless topk(k, m)]` over a group -> bytes map."""
    m = re.fullmatch(
        r"topk\((\d), [\w:]+\)(?: unless topk\((\d), [\w:]+\))?", expr.strip()
    )
    assert m, expr
    ordered = sorted(groups, key=groups.get, reverse=True)
    kept = set(ordered[: int(m[1])])
    if m[2]:
        kept -= set(ordered[: int(m[2])])
    return [g for g in ordered if g in kept]


def test_host_memory_pressure_rule_semantics():
    rule = RULES["host-memory-pressure"]
    assert threshold(rule) == ("gt", 0)
    assert rule["for"] == "15m"
    assert rule["labels"]["severity"] == "warning"
    expr = queries(rule)[0]
    healthy = {"node_memory_MemAvailable_bytes": 8 * GIB}
    assert not fires(expr, healthy)
    assert not fires(expr, healthy | {"host_vmstat_pswpin_pages_total": 68})
    assert fires(expr, {"node_memory_MemAvailable_bytes": 1.5 * GIB})
    assert not fires(expr, {"node_memory_MemAvailable_bytes": 2.5 * GIB})
    assert fires(expr, healthy | {"host_vmstat_pswpin_pages_total": 1500})
    # The swap-in counter is only rewritten every host-gauge interval; a rate
    # window must hold two writes even when one drifts by a scrape.
    assert rate_window_seconds(expr) >= 2 * (HOST_GAUGE_INTERVAL_S + SCRAPE_INTERVAL_S)


def test_host_memory_pressure_message_lists_the_top_three_groups():
    rule = RULES["host-memory-pressure"]
    groups = {
        "openclaw": 3.6 * GIB,
        "platform": 1.3 * GIB,
        "crew sessions": 4.3 * GIB,
        "CI runners": 0.4 * GIB,
        "OS and daemons": 0.75 * GIB,
    }
    by_ref = {d["refId"]: d["model"] for d in rule["data"]}
    names = {}
    for n in ("1", "2", "3"):
        assert by_ref[f"R{n}"]["expression"] == f"G{n}"
        (name,) = rank_of(by_ref[f"G{n}"]["expr"], groups)
        names[f"R{n}"] = name
    assert list(names.values()) == ["crew sessions", "openclaw", "platform"]
    rendered = re.sub(
        r"\{\{ \$values\.(R\d)\.Labels\.name \}\}",
        lambda m: names[m[1]],
        rule["annotations"]["description"],
    )
    ranks = re.findall(r"\d\. ([A-Za-z ]+?) \{\{", rendered)
    assert ranks == list(names.values())
    prom = yaml.safe_load(PROM_RULES.read_text())
    recorded = {r["record"] for g in prom["groups"] for r in g["rules"]}
    assert (
        set(re.findall(r"topk\(\d, ([\w:]+)\)", by_ref["G1"]["expr"]))
        == {"lifekit:group_memory_bytes"}
        <= recorded
    )


def test_claude_token_declared_date_matches_the_documented_date():
    # Intent: one declared-dates file holds CLAUDE_OAUTH_TOKEN's end date, and the
    # yearly rotation moves it together with the inventory row; a date changed in
    # one place only would alert a year early or not at all.
    import json

    declared = json.loads(
        (REPO / "scripts/credential-expiry/fixed-dates.json").read_text()
    )
    (entry,) = [
        e for e in declared["credentials"] if e["home"] == "lifekit-stack/agents"
    ]
    (row,) = [
        line
        for line in (REPO / "docs/secrets.md").read_text().splitlines()
        if line.startswith("| `CLAUDE_OAUTH_TOKEN` |")
    ]
    assert re.findall(r"Expires (\d{4}-\d{2}-\d{2})", row) == [entry["expires"]]
    assert entry["credential"] == "setup-token"


def test_the_token_date_is_not_written_into_a_rule():
    deleted = {r["uid"] for r in DOC["deleteRules"]}
    for uid in ("claude-oauth-token-expiring", "claude-credential-expiring"):
        assert uid not in RULES
        assert uid in deleted
    assert not [
        uid for uid, r in RULES.items() if any("1822262400" in e for e in queries(r))
    ]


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


def test_finance_job_age_rules_wait_an_hour_and_stay_quiet_without_data():
    for uid in ("finance-backup-verify-stale", "finance-retention-stale"):
        rule = RULES[uid]
        assert rule["for"] == "1h"
        assert rule["noDataState"] == "OK"
        assert rule["labels"]["service"] == "finance-sentry"


def test_finance_job_failure_rule_waits_five_minutes_and_stays_quiet_without_data():
    rule = RULES["finance-job-consecutive-failures"]
    assert rule["for"] == "5m"
    assert rule["noDataState"] == "OK"
    assert rule["labels"]["service"] == "finance-sentry"


# The Prometheus the stack runs, so a rule is judged by the build that loads it.
PROMTOOL_IMAGE = yaml.safe_load((REPO / "compose/docker-compose.yml").read_text())[
    "services"
]["prometheus"]["image"]


def promtool_cmd(workdir: Path) -> list[str]:
    __tracebackhide__ = True  # see ci_tools.tool_missing
    if shutil.which("promtool"):
        return ["promtool"]
    if (
        not shutil.which("docker")
        or subprocess.run(
            ["docker", "image", "inspect", PROMTOOL_IMAGE], capture_output=True
        ).returncode
    ):
        tool_missing("promtool", f"no promtool, and no {PROMTOOL_IMAGE} image")
    return [
        "docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{workdir}:{workdir}",
        "--entrypoint", "promtool", PROMTOOL_IMAGE,
    ]  # fmt: skip


def test_prometheus_recording_rules_are_valid_promql():
    """`promtool check rules` over the real Prometheus rule file.

    Every other test that reads this file parses it as YAML and regex-matches
    the expression text, so a typo *inside* an expression - an unbalanced
    paren, a malformed label matcher - passes all of them. Prometheus rejects
    the whole file at load, goes on serving the previous rule set and says so
    only in its own log; `scripts/deploy.sh` reloads it with `kill -s HUP` and
    never reads the result, so nothing downstream notices either. This is the
    one gate that reads the expressions as PromQL rather than as strings.
    """
    with tempfile.TemporaryDirectory() as tmp:
        workdir = Path(tmp)
        cmd = promtool_cmd(workdir)
        # Staged inside workdir because the docker form mounts only that path.
        staged = workdir / "rules.yml"
        staged.write_text(PROM_RULES.read_text())
        proc = subprocess.run(
            [*cmd, "check", "rules", str(staged)],
            capture_output=True,
            text=True,
            check=False,
        )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def promtool_alerts(uid: str, input_series: list[tuple[str, float]]) -> tuple[int, str]:
    """Evaluate the rule's own query and threshold in Prometheus (promtool)."""
    rule = RULES[uid]
    (expr,) = queries(rule)
    op, limit = threshold(rule)
    assert op == "gt"
    with tempfile.TemporaryDirectory() as tmp:
        workdir = Path(tmp)
        cmd = promtool_cmd(workdir)
        (workdir / "rules.yml").write_text(
            yaml.safe_dump(
                {
                    "groups": [
                        {
                            "name": "t",
                            "rules": [{"alert": "A", "expr": f"({expr}) > {limit}"}],
                        }
                    ]
                }
            )
        )
        (workdir / "test.yml").write_text(
            yaml.safe_dump(
                {
                    "rule_files": ["rules.yml"],
                    "evaluation_interval": "1m",
                    "tests": [
                        {
                            "interval": "1m",
                            "input_series": [
                                {"series": s, "values": f"{v}x10"}
                                for s, v in input_series
                            ],
                            "alert_rule_test": [
                                {"eval_time": "5m", "alertname": "A", "exp_alerts": []}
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


UP = 'up{job="finance-sentry-api"}'
BACKUP = "finance_backup_last_verified_age_seconds"
RETENTION = "finance_retention_last_run_age_seconds"


@pytest.mark.parametrize(
    ("uid", "series", "fires"),
    [
        ("finance-backup-verify-stale", [(UP, 1)], True),
        ("finance-backup-verify-stale", [(UP, 0)], False),
        ("finance-backup-verify-stale", [], False),
        ("finance-backup-verify-stale", [(UP, 1), (BACKUP, 9 * 86400 + 1)], True),
        ("finance-backup-verify-stale", [(UP, 1), (BACKUP, 86400)], False),
        ("finance-retention-stale", [(UP, 1)], True),
        ("finance-retention-stale", [(UP, 0)], False),
        (
            "finance-retention-stale",
            [(UP, 1), (RETENTION + '{run_type="Purge"}', 3600)],
            False,
        ),
        (
            "finance-retention-stale",
            [(UP, 1), (RETENTION + '{run_type="Downsample"}', 3600)],
            True,
        ),
        (
            "finance-retention-stale",
            [
                (UP, 1),
                (RETENTION + '{run_type="Purge"}', 3600),
                (RETENTION + '{run_type="Downsample"}', 2 * 86400 + 1),
            ],
            True,
        ),
    ],
)
def test_finance_age_rules_fire_on_stale_or_absent_series(uid, series, fires):
    code, output = promtool_alerts(uid, series)
    if fires:
        assert code != 0 and "got:" in output, output
    else:
        assert code == 0, output


FAILURES = "finance_job_consecutive_failures"


@pytest.mark.parametrize(
    ("series", "fires"),
    [
        ([], False),
        ([(FAILURES + '{exported_job="BackupJob.RunAsync"}', 0)], False),
        ([(FAILURES + '{exported_job="BackupJob.RunAsync"}', 1)], False),
        ([(FAILURES + '{exported_job="BackupJob.RunAsync"}', 2)], True),
        (
            [
                (FAILURES + '{exported_job="BackupJob.RunAsync"}', 0),
                (FAILURES + '{exported_job="RiskCheckJob.ExecuteAsync"}', 3),
            ],
            True,
        ),
    ],
)
def test_finance_job_failure_rule_fires_at_two_consecutive_failures(series, fires):
    code, output = promtool_alerts("finance-job-consecutive-failures", series)
    if fires:
        assert code != 0 and "got:" in output, output
    else:
        assert code == 0, output


def test_container_stopped_or_vanished_rule_shape():
    rule = RULES["container-stopped-or-vanished"]
    assert threshold(rule) == ("gt", 0)
    assert rule["for"] == "15m"
    assert rule["noDataState"] == "OK"
    assert rule["labels"]["severity"] == "critical"


STOPPED = "container-stopped-or-vanished"


def promtool_expr_alerts(
    expr: str, series: list[tuple[str, str]], eval_time: str, interval: str = "1m"
) -> tuple[int, str]:
    """Run an expression in promtool; `series` is (selector, values) pairs at 1m steps."""
    with tempfile.TemporaryDirectory() as tmp:
        workdir = Path(tmp)
        cmd = promtool_cmd(workdir)
        (workdir / "rules.yml").write_text(
            yaml.safe_dump(
                {"groups": [{"name": "t", "rules": [{"alert": "A", "expr": expr}]}]}
            )
        )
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
                            "alert_rule_test": [
                                {
                                    "eval_time": eval_time,
                                    "alertname": "A",
                                    "exp_alerts": [],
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


UP = 'up{job="containers",instance="container-exporter:9417"}'


def _series(project: str, service: str, metric: str) -> str:
    return (
        f'{metric}{{name="{service}-1",project="{project}",service="{service}",'
        'image="i"}'
    )


@pytest.mark.parametrize(
    ("series", "eval_time", "fires"),
    [
        # clean stop (exit code 0): running 0, restarting 0
        ({"running": "0x60", "restarting": "0x60"}, "50m", True),
        # running
        ({"running": "1x60", "restarting": "0x60"}, "50m", False),
        # between restarts
        ({"running": "0x60", "restarting": "1x60"}, "50m", False),
        # removed 10m ago: series gone, but had one 30m before
        ({"running": "1x20 _x40", "restarting": "0x20 _x40"}, "30m", True),
        # removed long ago: offset window has passed
        ({"running": "1x20 _x60", "restarting": "0x20 _x60"}, "70m", False),
    ],
)
def test_container_stopped_or_vanished_fires_on_stop_or_removal(
    series, eval_time, fires
):
    (expr,) = queries(RULES[STOPPED])
    code, output = promtool_expr_alerts(
        f"({expr}) > 0",
        [
            (_series("wger", "db", "docker_container_running"), series["running"]),
            (
                _series("wger", "db", "docker_container_restarting"),
                series["restarting"],
            ),
            (UP, "1x90"),
        ],
        eval_time,
    )
    if fires:
        assert code != 0 and "got:" in output, output
    else:
        assert code == 0, output


def _unhealthy_selector(image: str, name: str) -> str:
    inspect = {
        "Name": f"/{name}",
        "Config": {"Image": image, "Labels": {}},
        "State": {"Status": "running", "Health": {"Status": "unhealthy"}},
    }
    (labels,) = [
        lab
        for metric, lab, _ in exporter.container_samples(inspect)
        if metric == "docker_container_healthy"
    ]
    return (
        "docker_container_healthy{"
        + ",".join(f'{k}="{v}"' for k, v in labels.items())
        + "}"
    )


@pytest.mark.parametrize(
    ("image", "fires"),
    [
        ("lifekit-openclaw:rehearse", False),
        ("lifekit-openclaw:2026.11.9", True),
    ],
)
def test_container_unhealthy_skips_the_bump_rehearsal_image(image, fires):
    (expr,) = queries(RULES["container-unhealthy"])
    code, output = promtool_expr_alerts(
        f"({expr}) < 1", [(_unhealthy_selector(image, "doctor-1"), "0x10")], "5m"
    )
    if fires:
        assert code != 0 and "got:" in output, output
    else:
        assert code == 0, output


@pytest.mark.parametrize("project", ["devclaw", "openclaw"])
@pytest.mark.parametrize("running", ["0x60", "1x20 _x40"])
def test_container_stopped_or_vanished_ignores_other_projects_and_openclaw_cli(
    project, running
):
    (expr,) = queries(RULES[STOPPED])
    service = "devclaw-mcp" if project == "devclaw" else "openclaw-cli"
    series = [
        (UP, "1x90"),
        (_series(project, service, "docker_container_running"), running),
        (_series(project, service, "docker_container_restarting"), "0x60"),
    ]
    code, output = promtool_expr_alerts(f"({expr}) > 0", series, "30m")
    assert code == 0, output


@pytest.mark.parametrize("up", ["1x20 0x40", "1x20 _x40"])
def test_container_stopped_or_vanished_silent_during_exporter_outage(up):
    (expr,) = queries(RULES[STOPPED])
    series = [(UP, up)]
    for service in ("db", "web"):
        series += [
            (_series("wger", service, "docker_container_running"), "1x20 _x40"),
            (_series("wger", service, "docker_container_restarting"), "0x20 _x40"),
        ]
    code, output = promtool_expr_alerts(f"({expr}) > 0", series, "30m")
    assert code == 0, output


RESTARTS = _series("openclaw", "openclaw-gateway", "docker_container_restart_count")


@pytest.mark.parametrize(
    ("uid", "values", "eval_time", "fires"),
    [
        # lifekit-stack#775: one heap-crash restart about every 24 minutes
        ("container-restarting-slow", "0x200 1x24 2x24 3x24 4x24", "296m", True),
        ("container-restarting", "0x200 1x24 2x24 3x24 4x24", "296m", False),
        # two restarts in three hours is not a loop
        ("container-restarting-slow", "0x200 1x60 2x60", "320m", False),
        # a fast loop trips both
        ("container-restarting-slow", "0x200 1 2 3 4 5x30", "210m", True),
        ("container-restarting", "0x200 1 2 3 4 5x30", "210m", True),
    ],
)
def test_restart_rules_catch_fast_and_slow_crash_loops(uid, values, eval_time, fires):
    rule = RULES[uid]
    assert rule["labels"]["severity"] == "critical"
    assert rule["noDataState"] == "OK"
    (expr,) = queries(rule)
    op, limit = threshold(rule)
    assert op == "gt"
    code, output = promtool_expr_alerts(
        f"({expr}) > {limit}", [(RESTARTS, values)], eval_time
    )
    if fires:
        assert code != 0 and "got:" in output, output
    else:
        assert code == 0, output


RUNWAY = "claude_quota_runway_seconds"
LIMITING = 'claude_quota_limiting_window{window="seven_day"}'


def _resets(window: str, at: int) -> str:
    return f'claude_quota_resets_at_seconds{{window="{window}"}}', f"{at}x10"


def test_quota_runway_rule_shape():
    rule = RULES["claude-quota-runway-short"]
    assert rule["labels"]["severity"] == "warning"
    assert rule["noDataState"] == "OK"
    assert threshold(rule) == ("lt", 43200)


@pytest.mark.parametrize(
    ("series", "fires"),
    [
        # short runway, limiting window resets 100000s out: exhausted before the reset
        ([(RUNWAY, "3600x10"), (LIMITING, "1x10"), _resets("seven_day", 100000)], True),
        # same runway but the reset is within 12h: normal just before a reset
        ([(RUNWAY, "3600x10"), (LIMITING, "1x10"), _resets("seven_day", 30000)], False),
        # the gate follows the limiting window, not whichever window resets last
        (
            [
                (RUNWAY, "3600x10"),
                ('claude_quota_limiting_window{window="five_hour"}', "1x10"),
                _resets("five_hour", 20000),
                _resets("seven_day", 100000),
            ],
            False,
        ),
        # runway comfortably above the threshold
        (
            [(RUNWAY, "86400x10"), (LIMITING, "1x10"), _resets("seven_day", 100000)],
            False,
        ),
        # no runway reported (no exhaustion projected): nothing to alert on
        ([(LIMITING, "1x10"), _resets("seven_day", 100000)], False),
    ],
)
def test_quota_runway_alert_gates_on_the_limiting_windows_reset(series, fires):
    rule = RULES["claude-quota-runway-short"]
    (expr,) = queries(rule)
    _, limit = threshold(rule)
    code, output = promtool_expr_alerts(f"({expr}) < {limit}", series, "5m")
    if fires:
        assert code != 0 and "got:" in output, output
    else:
        assert code == 0, output


@pytest.mark.parametrize(
    ("file", "eval_time", "fires"),
    [
        # the Claude quota file is hourly too (SCR-225: one inference read an hour)
        ("claude_quota.prom", "100m", False),
        ("claude_quota.prom", "130m", True),
        # the hourly share file is judged on its own cadence: three missed hourly runs
        ("claude_quota_share.prom", "20m", False),
        ("claude_quota_share.prom", "100m", False),
        ("claude_quota_share.prom", "130m", True),
        # the Claude auth expiry file is hourly too (issue 890)
        ("claude_auth_expiry.prom", "100m", False),
        ("claude_auth_expiry.prom", "130m", True),
        # the credential expiry file likewise (issue 1011)
        ("credential_expiry.prom", "100m", False),
        ("credential_expiry.prom", "130m", True),
        # and so is the capability gauge (issue 796)
        ("lifekit_capability.prom", "100m", False),
        ("lifekit_capability.prom", "130m", True),
        # the daily disk gauge (a root timer, once a day): one missed run is 26 hours
        ("disk_owner.prom", "20h", False),
        ("disk_owner.prom", "25h", False),
        ("disk_owner.prom", "27h", True),
        # the spend guard (10 minutes) keeps the 15-minute threshold
        ("openclaw_api_spend.prom", "20m", True),
    ],
)
def test_textfile_staleness_is_per_file_cadence(file, eval_time, fires):
    rule = RULES["textfile-collector-stale"]
    (expr,) = queries(rule)
    op, limit = threshold(rule)
    assert op == "gt"
    series = [
        (
            f'node_textfile_mtime_seconds{{file="/var/lib/node_exporter/textfile/{file}"}}',
            "0x2000",
        )
    ]
    code, output = promtool_expr_alerts(f"({expr}) > {limit}", series, eval_time)
    if fires:
        assert code != 0 and "got:" in output, output
    else:
        assert code == 0, output


def test_weekly_release_rule_names_repo_pr_and_run_and_stays_quiet_without_data():
    rule = RULES["weekly-release-not-merged"]
    assert rule["for"] == "0s"
    assert rule["noDataState"] == "OK"
    text = rule["annotations"]["summary"] + rule["annotations"]["description"]
    for label in ("repo", "pr_url", "run_url"):
        assert f"$labels.{label}" in text


BLOCKED = "weekly_release_blocked"
FS = 'repo="lifekit-hq/finance-sentry"'
URLS = (
    'pr_url="https://github.com/lifekit-hq/finance-sentry/pull/9",'
    'run_url="https://github.com/lifekit-hq/finance-sentry/actions/runs/1"'
)
EMPTY = 'pr_url="",run_url=""'


@pytest.mark.parametrize(
    ("series", "fires"),
    [
        ([], False),
        ([(BLOCKED + "{" + FS + "," + EMPTY + "}", 0)], False),
        ([(BLOCKED + "{" + FS + "," + URLS + "}", 1)], True),
        (
            [
                (BLOCKED + '{repo="lifekit-hq/devclaw",' + EMPTY + "}", 0),
                (BLOCKED + "{" + FS + "," + URLS + "}", 1),
            ],
            True,
        ),
    ],
)
def test_weekly_release_rule_fires_only_on_a_blocked_repo(series, fires):
    code, output = promtool_alerts("weekly-release-not-merged", series)
    if fires:
        assert code != 0 and "got:" in output, output
    else:
        assert code == 0, output


def test_ledger_drift_rule_names_area_and_path_and_stays_quiet_without_data():
    rule = RULES["ledger-finance-drift"]
    assert rule["for"] == "0s"
    assert rule["noDataState"] == "OK"
    text = rule["annotations"]["summary"] + rule["annotations"]["description"]
    for label in ("area", "path"):
        assert f"$labels.{label}" in text


DRIFT = "ledger_finance_drift_file"


@pytest.mark.parametrize(
    ("series", "fires"),
    [
        # A clean run writes the file with no per-file series (issue 839).
        (
            [
                (
                    'node_textfile_mtime_seconds{file="/var/lib/node_exporter/textfile/ledger_finance_drift.prom"}',
                    0,
                )
            ],
            False,
        ),
        ([(DRIFT + '{area="auto-memory",path="thesis.md"}', 1)], True),
        ([(DRIFT + '{area="workspace",path="notes.md"}', 1)], True),
    ],
)
def test_ledger_drift_rule_fires_per_offending_file(series, fires):
    code, output = promtool_alerts("ledger-finance-drift", series)
    if fires:
        assert code != 0 and "got:" in output, output
    else:
        assert code == 0, output


# --- agent-mail: the Loki rule that pings on every send_gmail_message call ---

MAIL_DOC = yaml.safe_load(
    (
        REPO
        / "compose/observability/grafana/provisioning/alerting/rules-agent-mail.yml"
    ).read_text()
)
MAIL_RULE = MAIL_DOC["groups"][0]["rules"][0]

# Captured from a throwaway ghcr.io/taylorwilsdon/google_workspace_mcp:2.1.0
# container (ANSI colour codes included) and the same tool's forward path.
SEND_LINE = (
    "[GMAIL] \x1b[32m[send_gmail_message] Invoked. Email: 'someone@example.invalid', "
    "subject_len=13, Attachments: 0\x1b[0m\n"
)
# A forward logs only this line (it returns before the Invoked line): one match per call.
FORWARD_LINE = (
    "[send_gmail_message] Forwarding message 'abc123' for 'someone@example.invalid'"
)
READ_LINES = [
    "[GMAIL] \x1b[32m[search_gmail_messages] Invoked. Email: 'someone@example.invalid'\x1b[0m",
    "[GMAIL] [get_gmail_message_content] Invoked. Email: 'someone@example.invalid'",
    "[REGISTRY] Block list: disabling tool 'draft_gmail_message'",
    'level=info msg="executing query" query="{service_name=~\\".+\\"} |~ \\"\\\\[send_gmail_message\\\\] (Invoked\\\\. Email: |Forwarding message .)\\""',
]


def mail_pattern() -> re.Pattern[str]:
    (query,) = [d for d in MAIL_RULE["data"] if d["datasourceUid"] == "loki"]
    expr = query["model"]["expr"]
    # LogQL double-quoted string: \\ is one backslash. RE2 and re agree here.
    (raw,) = re.findall(r'\|~ "((?:[^"\\]|\\.)*)"', expr)
    return re.compile(raw.replace("\\\\", "\\"))


def test_agent_mail_rule_pings_on_send_with_a_generic_message():
    assert MAIL_RULE["uid"] == "agent-mail-sent"
    assert MAIL_RULE["annotations"]["summary"] == "an agent sent an email"
    assert MAIL_RULE["noDataState"] == "OK"
    assert MAIL_RULE["for"] == "0s"
    assert threshold(MAIL_RULE) == ("gt", 0)
    assert MAIL_RULE["labels"]["service"] == "google-workspace-mcp"
    # Only the call count is templated into the owner's message, never the log line.
    assert "{{" not in MAIL_RULE["annotations"]["summary"]
    description = MAIL_RULE["annotations"]["description"]
    assert "$labels" not in description
    assert re.findall(r"\{\{.*?\}\}", description) == [
        '{{ printf "%.0f" $values.B.Value }}'
    ]
    (query,) = [d for d in MAIL_RULE["data"] if d["datasourceUid"] == "loki"]
    assert query["model"]["instant"] is True
    assert query["model"]["queryType"] == "instant"


def test_agent_mail_rule_window_is_not_shorter_than_its_interval():
    (query,) = [d for d in MAIL_RULE["data"] if d["datasourceUid"] == "loki"]
    (win,) = re.findall(r"\[(\d+)m\]\)\)$", query["model"]["expr"])
    interval = MAIL_DOC["groups"][0]["interval"]
    assert interval.endswith("m")
    assert int(win) >= int(interval[:-1])


def test_agent_mail_pattern_matches_send_and_forward_only():
    pat = mail_pattern()
    assert pat.search(SEND_LINE)
    assert pat.search(FORWARD_LINE)
    for line in READ_LINES:
        assert not pat.search(line), line


# --- agent-drive: the warning copy of the agent-mail rule for Drive creates ---

DRIVE_DOC = yaml.safe_load(
    (
        REPO
        / "compose/observability/grafana/provisioning/alerting/rules-agent-drive.yml"
    ).read_text()
)
DRIVE_RULE = DRIVE_DOC["groups"][0]["rules"][0]


def test_agent_drive_rule_is_the_agent_mail_shape_at_warning():
    assert DRIVE_RULE["uid"] == "agent-drive-created"
    assert DRIVE_RULE["labels"]["severity"] == "warning"
    assert DRIVE_RULE["labels"]["service"] == MAIL_RULE["labels"]["service"]
    for key in ("noDataState", "execErrState", "for", "condition"):
        assert DRIVE_RULE[key] == MAIL_RULE[key]
    assert DRIVE_DOC["groups"][0]["interval"] == MAIL_DOC["groups"][0]["interval"]
    assert threshold(DRIVE_RULE) == threshold(MAIL_RULE)
    description = DRIVE_RULE["annotations"]["description"]
    assert re.findall(r"\{\{.*?\}\}", description) == [
        '{{ printf "%.0f" $values.B.Value }}'
    ]
    (query,) = [d for d in DRIVE_RULE["data"] if d["datasourceUid"] == "loki"]
    assert query["model"]["instant"] is True
    (win,) = re.findall(r"\[(\d+)m\]\)\)$", query["model"]["expr"])
    assert int(win) >= int(DRIVE_DOC["groups"][0]["interval"][:-1])


def test_agent_drive_pattern_matches_creates_only():
    (query,) = [d for d in DRIVE_RULE["data"] if d["datasourceUid"] == "loki"]
    (raw,) = re.findall(r'\|~ "((?:[^"\\]|\\.)*)"', query["model"]["expr"])
    pat = re.compile(raw.replace("\\\\", "\\"))
    assert pat.search("[DRIVE] \x1b[32m[create_drive_file] Invoked. Email: 'x'\x1b[0m")
    assert pat.search("[DRIVE] [create_drive_folder] Invoked. Email: 'x'")
    for line in (
        "[DRIVE] [search_drive_files] Invoked. Email: 'x'",
        "[DRIVE] [list_drive_items] Invoked. Email: 'x'",
        "[GMAIL] [send_gmail_message] Invoked. Email: 'x'",
        'level=info msg="executing query" query="{service_name=~\\".+\\"} |~ \\"\\\\[create_drive_(file|folder)\\\\] Invoked\\\\.\\""',
    ):
        assert not pat.search(line), line


def band_matcher(expr: str):
    """`m >= LOW [and m < HIGH]` -> a function of the gauge value (PromQL filter semantics)."""
    low, high = re.fullmatch(
        r"openclaw_api_credit_used_percent >= (\d+)(?: and openclaw_api_credit_used_percent < (\d+))?",
        expr,
    ).groups()
    return lambda v: v >= float(low) and (high is None or v < float(high))


def test_openclaw_api_credit_bands_page_once_per_crossing():
    # Three exclusive bands over the guard's used-percent gauge: a reading
    # matches exactly one rule once it passes 50, so crossing 90 never re-fires
    # 50 and 75, and below 50 nothing fires.
    bands = {
        "openclaw-api-credit-50": "warning",
        "openclaw-api-credit-75": "critical",
        "openclaw-api-credit-90": "critical",
    }
    matchers = {}
    for uid, severity in bands.items():
        rule = RULES[uid]
        (expr,) = queries(rule)
        matchers[uid] = band_matcher(expr)
        assert rule["labels"]["severity"] == severity
        assert rule["labels"]["service"] == "openclaw"
        assert threshold(rule) == ("gt", 0)
        assert rule["for"] == "0s"
        assert rule["noDataState"] == "OK"

    def firing(value):
        return [uid for uid, match in matchers.items() if match(value)]

    assert firing(0) == [] and firing(49.9) == []
    assert firing(50) == ["openclaw-api-credit-50"]
    assert firing(74.9) == ["openclaw-api-credit-50"]
    assert firing(75) == ["openclaw-api-credit-75"]
    assert firing(89.9) == ["openclaw-api-credit-75"]
    assert firing(90) == ["openclaw-api-credit-90"]
    assert firing(100) == ["openclaw-api-credit-90"]


def test_openclaw_fallback_alert_names_the_reason_and_pages():
    rule = RULES["openclaw-api-fallback-engaged"]
    (expr,) = queries(rule)
    assert expr == "openclaw_api_fallback_active"
    assert rule["labels"]["severity"] == "critical"
    assert "$labels.reason" in rule["annotations"]["summary"]
    assert "auth-mode.sh api" in rule["annotations"]["description"]


def test_openclaw_spend_guard_metrics_are_what_the_guard_writes():
    # The alert expressions only mean something if the guard emits these names.
    spec = importlib.util.spec_from_file_location(
        "spend_guard", REPO / "scripts/openclaw-auth/spend_guard.py"
    )
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    est = {
        "since_topup_usd": 1,
        "month_usd": 1,
        "credit_usd": 100,
        "used_percent": 1,
        "unpriced_tokens": 0,
    }
    text = guard.render_prom(est, "ok", {"reason": "spend", "at": 1})
    for metric in ("openclaw_api_credit_used_percent", "openclaw_api_fallback_active"):
        assert any(line.startswith(metric) for line in text.splitlines())


def load_claude_auth_expiry():
    spec = importlib.util.spec_from_file_location(
        "claude_auth_expiry", REPO / "scripts/openclaw-auth/claude_auth_expiry.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


EXPIRY_EXPORTER = load_claude_auth_expiry()


def exported_series(samples: list) -> list[tuple[str, float]]:
    """(selector, value) pairs from the exporter's own textfile output."""
    text = EXPIRY_EXPORTER.render_prom(samples)
    pairs = []
    for line in text.splitlines():
        if line and not line.startswith("#"):
            selector, value = line.rsplit(" ", 1)
            pairs.append((selector, float(value)))
    return pairs


DAY_S = 86400
# promtool evaluates at 5m = 300s after epoch 0; the exporter reads ms epochs.
AT = 300


def login(days: float) -> dict:
    return {"authMethod": "claude.ai", "loginExpiresAt": (AT + days * DAY_S) * 1000}


def profiles(*days: float) -> dict:
    return {
        "auth": {
            "oauth": {
                "profiles": [
                    {
                        "profileId": f"anthropic:{i}",
                        "provider": "anthropic",
                        "expiresAt": (AT + d * DAY_S) * 1000,
                    }
                    for i, d in enumerate(days)
                ]
            }
        }
    }


ON_TOKEN = {"authMethod": "oauth_token", "loginExpiresAt": None}


@pytest.mark.parametrize(
    ("status", "models", "week", "month"),
    [
        (ON_TOKEN, profiles(), False, False),
        (login(30), profiles(), False, False),
        (login(6), profiles(), True, False),
        (login(-AT / DAY_S), profiles(), True, False),
        (ON_TOKEN, profiles(300, 29), False, True),
        (ON_TOKEN, profiles(300, 31), False, False),
        (ON_TOKEN, profiles(300, 2), False, True),
    ],
)
def test_gateway_credentials_warn_30_days_ahead_for_tokens_and_7_for_logins(
    status, models, week, month
):
    # Intent: warnings "30 days ahead for yearly tokens, 7 days for monthly
    # sign-ins"; the gateway's dated credentials are in the same rule family.
    e = EXPIRY_EXPORTER
    series = exported_series(e.claude_samples(status) + e.profile_samples(models))
    for uid, fires in (("credential-expiring", week), ("setup-token-expiring", month)):
        rule = RULES[uid]
        (expr,) = queries(rule)
        _, limit = threshold(rule)
        code, output = promtool_expr_alerts(
            f"({expr}) < {limit}", [(s, f"{v}x10") for s, v in series], "5m"
        )
        if fires:
            assert code != 0 and "got:" in output, (uid, output)
        else:
            assert code == 0, (uid, output)


def test_claude_code_off_setup_token_rule_waits_ten_minutes():
    rule = RULES["claude-code-off-setup-token"]
    assert rule["for"] == "10m"
    assert rule["labels"] == {"service": "openclaw", "severity": "warning"}
    assert rule["noDataState"] == "OK"


@pytest.mark.parametrize(
    ("status", "fires"),
    [
        # On the setup token.
        (ON_TOKEN, False),
        # The wrapper fell back to the stored login, however far its expiry.
        (login(25), True),
        # No credential left: signed out, no authMethod at all.
        ({"loggedIn": False}, True),
        # `claude auth status` did not answer: the unit failing says so instead.
        (None, False),
    ],
)
def test_claude_code_off_setup_token_rule_fires_off_the_token(status, fires):
    series = exported_series(EXPIRY_EXPORTER.claude_samples(status))
    code, output = promtool_alerts("claude-code-off-setup-token", series)
    if fires:
        assert code != 0 and "got:" in output, output
    else:
        assert code == 0, output


# --- the readiness alert (issue 793) ----------------------------------------

# The rules that page on work that stopped moving, each with the runbook section
# its description points at: the readiness probe, and the owner's captures (the
# unrouted check's dead-man and the intake spool's age, which the retired fleet
# publisher's stalled list carried).
DECAY = {
    "service-not-ready": "Readiness alert",
    "unrouted-check-stale": "Daily unrouted check",
    "intake-spool-stuck": "Intake door",
}
RUNBOOK = REPO / "docs/runbook.md"
POLICIES = (
    REPO / "compose/observability/grafana/provisioning/alerting/policies.yml.tmpl"
)


def decay_fires(uid: str, series: list[tuple[str, str]], eval_time: str) -> bool:
    """The rule's own query and threshold in promtool at eval_time (1m steps)."""
    rule = RULES[uid]
    (expr,) = queries(rule)
    op, limit = threshold(rule)
    code, output = promtool_expr_alerts(
        f"({expr}) {'>' if op == 'gt' else '<'} {limit}", series, eval_time
    )
    assert code == 0 or "got:" in output, output
    return code != 0


def runbook_section(heading: str) -> str:
    """The text under a `##`/`###` heading of docs/runbook.md, up to the next one."""
    match = re.search(
        rf"^#{{2,3}} {re.escape(heading)}\n(.*?)(?=^#{{2,3}} )",
        RUNBOOK.read_text(),
        re.M | re.S,
    )
    assert match, heading
    return match.group(1)


@pytest.mark.parametrize("uid", DECAY)
def test_decay_rules_page_once_with_their_runbook_line(uid):
    rule = RULES[uid]
    # severity=critical is the one label the policy routes to Telegram.
    assert rule["labels"] == {"severity": "critical"}
    assert rule["noDataState"] == "OK"
    description = rule["annotations"]["description"]
    assert f'docs/runbook.md "{DECAY[uid]}"' in description
    assert f'"{uid}"' in description
    # The line it points at is there.
    assert f"`{uid}`" in runbook_section(DECAY[uid])


MATCH_OPS = {
    "=": lambda v, x: v == x,
    "!=": lambda v, x: v != x,
    "=~": lambda v, x: re.fullmatch(x, v) is not None,
    "!~": lambda v, x: re.fullmatch(x, v) is None,
}


def deliveries(node: dict, labels: dict, parent: dict) -> list[dict]:
    """Alertmanager routing (Grafana's policy tree): each child is tried in
    order, a match descends and stops the search unless it has `continue`; a
    node no child matched delivers itself. Receiver and repeat_interval are
    inherited; mute timings are collected along the path."""
    here = {
        "receiver": node.get("receiver", parent.get("receiver")),
        "repeat_interval": node.get("repeat_interval", parent.get("repeat_interval")),
        "mute": parent.get("mute", []) + node.get("mute_time_intervals", []),
        "continue": node.get("continue", False),
    }
    out: list[dict] = []
    for child in node.get("routes") or []:
        if all(
            MATCH_OPS[op](labels.get(name, ""), value)
            for name, op, value in child.get("object_matchers") or []
        ):
            out += deliveries(child, labels, here)
            if not child.get("continue"):
                break
    return out or [here]


def test_decay_rules_reach_telegram_and_repeat_no_sooner_than_4h():
    # The template as scripts/render-heartbeat.sh renders it with the heartbeat off.
    doc = yaml.safe_load(POLICIES.read_text().replace("__HEARTBEAT_ROUTES__", ""))
    (root,) = doc["policies"]
    for uid in DECAY:
        labels = {"alertname": RULES[uid]["title"], **RULES[uid]["labels"]}
        sent = deliveries(root, labels, {})
        assert [d for d in sent if not d["continue"]][0] == {
            "receiver": "telegram-lifekit",
            "repeat_interval": "4h",
            "mute": [],
            "continue": False,
        }, uid
        assert {d["repeat_interval"] for d in sent} == {"4h"}, uid
    # The oracle's other side: a non-critical alert reaches Telegram only muted.
    sent = deliveries(root, {"alertname": "x", "severity": "warning"}, {})
    assert all(d["mute"] for d in sent if d["receiver"] == "telegram-lifekit")


# A stopped or failing service: the probe reads 0 (a stopped notify-relay included,
# test_ready_gauge.py). Ready for an hour, then not.
@pytest.mark.parametrize(
    ("values", "eval_time", "fires"),
    [
        ("1x60 0x40", "80m", False),  # 20 min not ready: still within 30
        ("1x60 0x40", "95m", True),  # 34 min not ready
        ("1x60 0x40 1x20", "105m", False),  # ready again: resolved
        ("1x60 0x10 1x1 0x30", "95m", False),  # one ready probe in the window
        ("_x60 0x40", "80m", False),  # a new series gets its 30 minutes
        ("_x60 0x40", "95m", True),
    ],
)
def test_service_not_ready_fires_after_30_minutes(values, eval_time, fires):
    series = 'lifekit_ready{project="compose",service="notify-relay"}'
    assert decay_fires("service-not-ready", [(series, values)], eval_time) is fires


# The daily unrouted check's dead-man: its last run (or, before a first run, its
# install) is ten minutes into the series; 26 hours after it is the threshold.
UNROUTED_RAN = "lifekit_unrouted_last_run_timestamp_seconds"
UNROUTED_INSTALLED = "lifekit_unrouted_installed_timestamp_seconds"


@pytest.mark.parametrize(
    ("series", "eval_time", "fires"),
    [
        ([(UNROUTED_RAN, "600x1700")], "26h5m", False),  # 25h55m since the run
        ([(UNROUTED_RAN, "600x1700")], "26h15m", True),  # 26h05m: a missed day
        ([(UNROUTED_RAN, "600x900 54600x800")], "26h15m", False),  # it ran again
        ([(UNROUTED_INSTALLED, "600x1700")], "26h15m", True),  # never ran since install
        ([(UNROUTED_INSTALLED, "600x1700")], "26h5m", False),
        ([], "26h15m", False),  # not installed on this box
    ],
)
def test_the_unrouted_check_pages_26_hours_after_its_last_run(series, eval_time, fires):
    assert decay_fires("unrouted-check-stale", series, eval_time) is fires


# The intake door's oldest spooled hand-off, spooled ten minutes into the series.
SPOOL_OLDEST = "lifekit_intake_spool_oldest_timestamp_seconds"


@pytest.mark.parametrize(
    ("values", "eval_time", "fires"),
    [
        ("600x500", "6h5m", False),  # waited 5h55m
        ("600x500", "6h15m", True),  # waited 6h05m: the retry keeps failing
        ("600x300 _x200", "6h15m", False),  # the retry filed it: the spool is empty
        ("600x200 10800x300", "6h15m", False),  # filed; the next one waited 3h15m
    ],
)
def test_a_hand_off_stuck_in_the_intake_spool_pages_after_6_hours(
    values, eval_time, fires
):
    assert (
        decay_fires("intake-spool-stuck", [(SPOOL_OLDEST, values)], eval_time) is fires
    )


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
