"""Provisioned Grafana dashboards: valid JSON, unique stable uids, the
provisioned Prometheus datasource by uid, and node-exporter collectors the
Box dashboard's host panels depend on, and the collector pipelines the
Claude Code dashboard reads (no network; the capability table's query runs
in promtool, or its prom/prometheus image when only that is present)."""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
PROV = REPO / "compose/observability/grafana/provisioning"
DASHBOARDS = sorted((PROV / "dashboards/lifekit").glob("*.json"))


def _datasource_refs(node):
    if isinstance(node, dict):
        if "datasource" in node:
            yield node["datasource"]
        for v in node.values():
            yield from _datasource_refs(v)
    elif isinstance(node, list):
        for v in node:
            yield from _datasource_refs(v)


def test_uids_unique_and_present():
    uids = [json.loads(p.read_text())["uid"] for p in DASHBOARDS]
    assert uids and len(uids) == len(set(uids))


@pytest.mark.parametrize("path", DASHBOARDS, ids=lambda p: p.name)
def test_dashboard_shape(path):
    d = json.loads(path.read_text())
    assert d["title"] and d["panels"]
    ids = [p["id"] for p in d["panels"]]
    assert len(ids) == len(set(ids))
    for ref in _datasource_refs(d):
        assert ref == {"type": "prometheus", "uid": "prometheus"}


def test_box_dashboard_covers_rows():
    d = json.loads((PROV / "dashboards/lifekit/box.json").read_text())
    assert d["uid"] == "lifekit-box"
    assert sum(p["type"] == "row" for p in d["panels"]) == 8
    assert any(p["type"] == "alertlist" for p in d["panels"])
    exprs = " ".join(t["expr"] for p in d["panels"] for t in p.get("targets", []))
    for metric in (
        "fleet_workers",
        "fleet_decisions_open",
        "fleet_oldest_decision_age_seconds",
        "fleet_usage_limit_events_1h",
        "fleet_summary_generated_timestamp_seconds",
        "lifekit_capability_ok",
        "lifekit_capability_declared",
    ):
        assert metric in exprs


def capability_panel():
    d = json.loads((PROV / "dashboards/lifekit/box.json").read_text())
    (panel,) = [p for p in d["panels"] if p["title"] == "Capability register"]
    return panel


def test_capability_table_shows_defects_and_gaps():
    # Issue 796: one row per register row; a declared row with no ok series
    # (a gap) still shows, as -1, beside the 1s (ok) and 0s (defect).
    panel = capability_panel()
    assert panel["type"] == "table"
    (target,) = panel["targets"]
    assert target["format"] == "table" and target["instant"] and not target["range"]
    (override,) = panel["fieldConfig"]["overrides"]
    (mapping,) = [p for p in override["properties"] if p["id"] == "mappings"]
    options = mapping["value"][0]["options"]
    assert {k: v["text"] for k, v in options.items()} == {
        "1": "ok",
        "0": "defect",
        "-1": "gap",
    }


def test_capability_table_query_reads_ok_defect_and_gap():
    """The panel's own query, evaluated by Prometheus (promtool).

    The oracle is the register's contract (issue 796): a row whose smoke passed
    reads 1, a failed one 0 (not hidden by the declared fallback), and a
    declared row with no ok series -1, one sample per row whatever the scrape
    labels.
    """
    yaml = pytest.importorskip("yaml")
    from test_alert_rules import promtool_cmd

    (target,) = capability_panel()["targets"]
    scrape = 'instance="node-exporter:9100",job="node-exporter"'

    def row(cap):
        return f'capability="{cap}",agent="kit",mechanism="m-{cap}"'

    series = [
        (f"lifekit_capability_declared{{{row(c)},{scrape}}}", 1)
        for c in ("live", "broken", "gap")
    ] + [
        (f"lifekit_capability_ok{{{row('live')},{scrape}}}", 1),
        (f"lifekit_capability_ok{{{row('broken')},{scrape}}}", 0),
    ]
    expected = {"live": 1, "broken": 0, "gap": -1}
    with tempfile.TemporaryDirectory() as tmp:
        workdir = Path(tmp)
        cmd = promtool_cmd(workdir)
        if cmd is None:
            pytest.skip("promtool (or the prom/prometheus image) is not available")
        (workdir / "test.yml").write_text(
            yaml.safe_dump(
                {
                    "rule_files": [],
                    "evaluation_interval": "1m",
                    "tests": [
                        {
                            "interval": "1m",
                            "input_series": [
                                {"series": s, "values": f"{v}x10"} for s, v in series
                            ],
                            "promql_expr_test": [
                                {
                                    "expr": target["expr"],
                                    "eval_time": "5m",
                                    "exp_samples": [
                                        {"labels": f"{{{row(c)}}}", "value": v}
                                        for c, v in expected.items()
                                    ],
                                }
                            ],
                        }
                    ],
                }
            )
        )
        proc = subprocess.run(
            [*cmd, "test", "rules", str(workdir / "test.yml")],
            capture_output=True,
            text=True,
            check=False,
        )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_node_exporter_collectors():
    yaml = pytest.importorskip("yaml")
    compose = yaml.safe_load((REPO / "compose/docker-compose.yml").read_text())
    command = compose["services"]["node-exporter"]["command"]
    for flag in (
        "--collector.disable-defaults",
        "--collector.filesystem",
        "--collector.meminfo",
    ):
        assert flag in command
    # dropped by the metrics census (docs/metrics-census.md): nothing read them
    for flag in ("--collector.loadavg", "--collector.pressure"):
        assert flag not in command


def test_box_dashboard_has_runway_and_series_panels():
    d = json.loads((PROV / "dashboards/lifekit/box.json").read_text())
    exprs = {t["expr"]: p["title"] for p in d["panels"] for t in p.get("targets", [])}
    assert exprs["claude_quota_runway_seconds"] == "Quota runway"
    # the metrics census's after-trim count beside its before number (issue #802)
    assert exprs['count({__name__=~".+"})'] == "Series in Prometheus"
    assert exprs["sum(scrape_samples_scraped)"] == "Series in Prometheus"
    assert exprs["vector(26594)"] == "Series in Prometheus"
    # the quota-share gauge was removed from Box only
    assert not any("claude_quota_share_percent" in e for e in exprs)
    # no panel overlaps another on the grid
    cells = set()
    for p in d["panels"]:
        g = p["gridPos"]
        for x in range(g["x"], g["x"] + g["w"]):
            for y in range(g["y"], g["y"] + g["h"]):
                assert (x, y) not in cells, p["title"]
                cells.add((x, y))


def test_runway_status_and_window_are_unitless_and_unthresholded():
    d = json.loads((PROV / "dashboards/lifekit/box.json").read_text())
    (panel,) = [p for p in d["panels"] if p["title"] == "Quota runway"]
    overrides = {
        o["matcher"]["options"]: {p["id"]: p["value"] for p in o["properties"]}
        for o in panel["fieldConfig"]["overrides"]
    }
    assert overrides["A"]["unit"] == "s"
    assert "thresholds" in overrides["A"]
    assert panel["fieldConfig"]["defaults"]["unit"] == "none"
    (step,) = panel["fieldConfig"]["defaults"]["thresholds"]["steps"]
    assert step["color"] == "text"


def test_quota_panels_show_only_current_values():
    d = json.loads((PROV / "dashboards/lifekit/box.json").read_text())
    (panel,) = [p for p in d["panels"] if p["title"] == "Quota runway"]
    assert all(t["instant"] and not t["range"] for t in panel["targets"])


def test_runway_panel_shows_projected_exhaustion_as_instant_datetime():
    d = json.loads((PROV / "dashboards/lifekit/box.json").read_text())
    (panel,) = [p for p in d["panels"] if p["title"] == "Quota runway"]
    (target,) = [
        t
        for t in panel["targets"]
        if t["expr"].startswith("claude_quota_projected_exhausted_at_seconds")
    ]
    assert target["instant"] and not target["range"]
    assert target["expr"].endswith("* 1000")
    (override,) = [
        o
        for o in panel["fieldConfig"]["overrides"]
        if o["matcher"]["options"] == target["refId"]
    ]
    assert {p["id"]: p["value"] for p in override["properties"]}[
        "unit"
    ] == "dateTimeAsIso"


def test_runway_status_and_window_value_mappings_are_not_empty_text():
    # Grafana 11 renders a lone series blank when its value maps to "" - in the
    # no_projection state only the status/window series exist, so they must map to
    # non-empty text to stay visible.
    d = json.loads((PROV / "dashboards/lifekit/box.json").read_text())
    (panel,) = [p for p in d["panels"] if p["title"] == "Quota runway"]
    overrides = {
        o["matcher"]["options"]: {p["id"]: p["value"] for p in o["properties"]}
        for o in panel["fieldConfig"]["overrides"]
    }
    for ref in ("B", "C"):
        for mapping in overrides[ref]["mappings"]:
            for result in mapping["options"].values():
                assert result["text"] != ""


def test_claude_code_dashboard_compares_native_with_transcript_share():
    d = json.loads((PROV / "dashboards/lifekit/claude-code.json").read_text())
    assert d["uid"] == "lifekit-claude-code"
    by_title = {p["title"]: p for p in d["panels"]}
    native = by_title["Imputed share of the account's used quota (native)"]
    transcript = by_title[
        "Imputed share of the account's used quota (transcript-derived)"
    ]
    # side by side on the top row, same unit and scale
    assert native["gridPos"]["y"] == transcript["gridPos"]["y"] == 0
    assert native["gridPos"]["x"] + native["gridPos"]["w"] == transcript["gridPos"]["x"]
    assert native["fieldConfig"]["defaults"] == transcript["fieldConfig"]["defaults"]
    cells = set()
    for p in d["panels"]:
        g = p["gridPos"]
        for x in range(g["x"], g["x"] + g["w"]):
            for y in range(g["y"], g["y"] + g["h"]):
                assert (x, y) not in cells, p["title"]
                cells.add((x, y))


def test_otel_collector_ships_otlp_logs_to_loki():
    yaml = pytest.importorskip("yaml")
    cfg = yaml.safe_load(
        (
            REPO / "compose/observability/otel-collector/otel-collector-config.yml"
        ).read_text()
    )
    pipelines = cfg["service"]["pipelines"]
    assert "otlp" in pipelines["logs"]["receivers"]
    assert "filelog/docker" in pipelines["logs"]["receivers"]
    assert pipelines["logs"]["exporters"] == ["otlphttp/loki"]
    assert "deltatocumulative" in pipelines["metrics"]["processors"]
