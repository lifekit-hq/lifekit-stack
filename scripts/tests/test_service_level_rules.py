"""Service levels (plan LIHG-88 S6; the captain's ask for 99.5% without a 5xx and 95% within
500 ms): the recording rules pass their promtool unit tests, and the Grafana burn-rate alerts,
evaluated by promtool over the real recording rules, fire for 10% 5xx answers for an hour and
fire none for 0.3%. Helpers come from test_alert_rules, which owns the rule parsing and the
promtool runner."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
from test_alert_rules import REPO, RULES, promtool_cmd, queries, threshold, yaml

PROM = REPO / "compose/observability/prometheus"
SLO = PROM / "rules-service-levels.yml"
ALERTS = [
    "api-availability-fast-burn",
    "api-availability-slow-burn",
    "api-latency-fast-burn",
    "api-latency-slow-burn",
]
COUNT = "http_server_request_duration_seconds_count"
BUCKET = "http_server_request_duration_seconds_bucket"


def run_promtool(workdir: Path, test: dict) -> tuple[int, str]:
    cmd = promtool_cmd(workdir)
    (workdir / "test.yml").write_text(yaml.safe_dump(test))
    out = subprocess.run(
        [*cmd, "test", "rules", str(workdir / "test.yml")],
        capture_output=True,
        text=True,
        check=False,
        cwd=workdir,
    )
    return out.returncode, out.stdout + out.stderr


@pytest.mark.parametrize("name", ["rules-service-levels", "rules-service-levels-30d"])
def test_the_recording_rules_pass_their_promtool_unit_tests(name):
    with tempfile.TemporaryDirectory() as tmp:
        workdir = Path(tmp)
        shutil.copytree(
            PROM, workdir / "prometheus", ignore=shutil.ignore_patterns("rules.yml")
        )
        # promtool reads the test's rule_files relative to the test file.
        cmd = promtool_cmd(workdir)
        out = subprocess.run(
            [
                *cmd,
                "test",
                "rules",
                str(workdir / "prometheus/tests" / f"{name}.test.yml"),
            ],
            capture_output=True,
            text=True,
            check=False,
            cwd=workdir,
        )
    assert out.returncode == 0, out.stdout + out.stderr


def series(
    ok_per_min: float,
    five_per_min: float,
    slow_per_min: float,
    minutes: int,
    route: str = "/api/orders",
    job: str = "api-a",
) -> list[dict]:
    """Per-minute counters of one route: `ok` answers 200 within 0.5 s, `slow` answers
    200 over 0.5 s, `five` answers 503 within 0.5 s."""
    base = f'job="{job}", http_route="{route}"'

    def vals(per_min):
        return f"0+{per_min:g}x{minutes}"

    return [
        {"series": f'{COUNT}{{{base}, http_response_status_code="200"}}', "values": vals(ok_per_min + slow_per_min)},
        {"series": f'{COUNT}{{{base}, http_response_status_code="503"}}', "values": vals(five_per_min)},
        {"series": f'{BUCKET}{{{base}, http_response_status_code="200", le="0.5"}}', "values": vals(ok_per_min)},
        {"series": f'{BUCKET}{{{base}, http_response_status_code="503", le="0.5"}}', "values": vals(five_per_min)},
    ]  # fmt: skip


def assert_fires(
    input_series: list[dict], eval_minutes: int, expected: set[str]
) -> None:
    """Exactly `expected` of the burn-rate alerts fire at `eval_minutes`: each Grafana
    query is evaluated by one promtool run over the real recording rules."""
    alerts = []
    for uid in ALERTS:
        (expr,) = queries(RULES[uid])
        assert threshold(RULES[uid]) == ("gt", 0)
        alerts.append({"alert": uid, "expr": expr})
    with tempfile.TemporaryDirectory() as tmp:
        workdir = Path(tmp)
        (workdir / "recording.yml").write_text(
            yaml.safe_dump(
                {  # Group intervals dropped: promtool evaluates every group each minute.
                    "groups": [
                        {"name": g["name"], "rules": g["rules"]}
                        for g in yaml.safe_load(SLO.read_text())["groups"]
                        if g["name"] == "service-levels"
                    ]
                }
            )
        )
        (workdir / "alerts.yml").write_text(
            yaml.safe_dump({"groups": [{"name": "burn", "rules": alerts}]})
        )
        code, text = run_promtool(
            workdir,
            {
                "rule_files": ["recording.yml", "alerts.yml"],
                "evaluation_interval": "1m",
                "tests": [
                    {
                        "interval": "1m",
                        "input_series": input_series,
                        "alert_rule_test": [
                            {
                                "eval_time": f"{eval_minutes}m",
                                "alertname": uid,
                                "exp_alerts": (
                                    [{"exp_labels": {"job": "api-a"}}]
                                    if uid in expected
                                    else []
                                ),
                            }
                            for uid in ALERTS
                        ],
                    }
                ],
            },
        )
    assert code == 0, f"expected exactly {sorted(expected)} at {eval_minutes}m:\n{text}"


def test_ten_percent_5xx_for_an_hour_fires_the_fast_availability_alert():
    # 100 requests a minute, 10 of them 503, for 60 minutes: 10% against the 7.2% line.
    # The slow pair reads the same hour at the same 10%, over its 3% line, so it fires too.
    assert_fires(
        series(90, 10, 0, 60),
        60,
        {"api-availability-fast-burn", "api-availability-slow-burn"},
    )


def test_point_three_percent_5xx_fires_no_alert_over_seven_hours():
    # 0.3% is 0.6 of a budget, under both the 14.4 and the 6 times lines.
    good = series(99.7, 0.3, 0, 420)
    assert_fires(good, 60, set())
    assert_fires(good, 420, set())


def test_a_burn_that_has_ended_does_not_fire_because_the_short_window_is_clean():
    # 20% 5xx for the first 30 minutes then none: the 1h window still reads 10%, the 5m one 0.
    burst = [
        {"series": f'{COUNT}{{job="api-a", http_route="/api/orders", http_response_status_code="200"}}',
         "values": "0+80x30 2400+100x30"},
        {"series": f'{COUNT}{{job="api-a", http_route="/api/orders", http_response_status_code="503"}}',
         "values": "0+20x30 600+0x30"},
        {"series": f'{BUCKET}{{job="api-a", http_route="/api/orders", http_response_status_code="200", le="0.5"}}',
         "values": "0+80x30 2400+100x30"},
        {"series": f'{BUCKET}{{job="api-a", http_route="/api/orders", http_response_status_code="503", le="0.5"}}',
         "values": "0+20x30 600+0x30"},
    ]  # fmt: skip
    assert_fires(burst, 60, set())


def test_ten_percent_5xx_on_fewer_than_20_requests_an_hour_fires_nothing():
    # 1 request in 6 minutes: 10 requests and one 5xx in the hour, all in the last 5 minutes.
    few = [
        {"series": f'{COUNT}{{job="api-a", http_route="/api/orders", http_response_status_code="200"}}',
         "values": "0x54 1+1x5"},
        {"series": f'{COUNT}{{job="api-a", http_route="/api/orders", http_response_status_code="503"}}',
         "values": "0x54 1x6"},
        {"series": f'{BUCKET}{{job="api-a", http_route="/api/orders", http_response_status_code="200", le="0.5"}}',
         "values": "0x54 1+1x5"},
        {"series": f'{BUCKET}{{job="api-a", http_route="/api/orders", http_response_status_code="503", le="0.5"}}',
         "values": "0x54 1x6"},
    ]  # fmt: skip
    assert_fires(few, 60, set())


def test_slow_answers_fire_the_latency_alert_and_a_healthy_share_does_not():
    # 80% over 0.5 s against the 72% fast line; 4% over 0.5 s is inside the 5% budget.
    assert_fires(
        series(20, 0, 80, 60), 60, {"api-latency-fast-burn", "api-latency-slow-burn"}
    )
    assert_fires(series(96, 0, 4, 420), 420, set())


def test_health_probes_and_metrics_scrapes_do_not_count():
    # An API whose real route is fine, with a probe route answering 500 on every call.
    probes = series(100, 0, 0, 60) + series(0, 50, 0, 60, route="/api/v1/health/ready")
    assert_fires(probes, 60, set())


def test_the_alerts_go_to_the_inbox_not_telegram():
    for uid in ALERTS:
        assert RULES[uid]["labels"]["inbox"] == "errors"
        assert RULES[uid]["labels"]["severity"] == "warning"
        assert RULES[uid]["noDataState"] == "OK"
