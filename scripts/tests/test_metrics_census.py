"""The metrics census (scripts/lint/metrics-census.py, docs/metrics-census.md).

What this file pins: the committed census passes its own lint; PromQL name
extraction skips functions, keywords, labels, numbers and durations; keep/drop
relabelling on __name__ is read the way Prometheus applies it; a conditional
textfile series is credited to the gauge whose writer names it; and on a
synthetic repo, `--live` regeneration plus hand-set verdicts lints clean, while a
new job with no row, a keep-list name no reader uses, a reader of a dropped name,
a verdict that disagrees with the relabelling, a panel nothing points at and a
cited reader that does not exist each fail. Dashboard opens: `--live` counts each
dashboard's opens from the Loki stream and the opens before its first line from
Grafana's box-wide counter, and keeps the hand-set rule; a dashboard under the
30-day rule with zero opens fails only while no open is unattributed, and a missing,
stale or unruled row, an exempt or trial with no reason and an ended trial fail.
Prometheus and Loki are fakes; no network. The box-wide count's query itself is
evaluated by promtool across Grafana restarts.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

pytest.importorskip("yaml")

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/lint/metrics-census.py"

spec = importlib.util.spec_from_file_location("metrics_census", SCRIPT)
mc = importlib.util.module_from_spec(spec)
sys.modules["metrics_census"] = mc
spec.loader.exec_module(mc)


def test_committed_census_lints_clean():
    assert mc.lint(mc.CENSUS.read_text()) == []


@pytest.mark.parametrize(
    "expr, names",
    [
        ('sum by (job) (rate(a_total{job="x"}[5m])) > 1e12', {"a_total"}),
        ("time() - b_seconds offset 1h > 3 * 3600", {"b_seconds"}),
        ("c and on (instance) d unless ignoring(x) e", {"c", "d", "e"}),
        ("max_over_time(f[30m:1m]) # comment g\n> bool 0.5", {"f"}),
        ('count({__name__=~".+"})', set()),
        ('label_replace(h, "dst", "$1", "src", "(.*)")', {"h"}),
    ],
)
def test_promql_names(expr, names):
    assert mc.promql_names(expr) == names


CLASH_KEEP = {
    "source_labels": ["exported_job", "exported_instance", "__name__"],
    "action": "keep",
    "regex": "[^;].*|;[^;].*|;;(?:a|b_total)",
}
UNREAD = {
    "source_labels": ["exported_job", "exported_instance"],
    "action": "drop",
    "regex": ";",
}


def test_relabelling_on_name():
    # Prometheus joins the source labels' values with `;` (empty when unset) and
    # fullmatches the regex against that string.
    keep = [{"source_labels": ["__name__"], "action": "keep", "regex": "a|b_total"}]
    other = [{"source_labels": ["job"], "action": "drop", "regex": "x"}]
    assert mc.survives(keep, "a") and mc.survives(keep, "b_total")
    assert not mc.survives(keep, "a_bucket")  # fullmatch, like Prometheus
    assert mc.survives(other, "a") and mc.survives([], "a")
    assert mc.kept_names(keep) == {"a", "b_total"}
    assert mc.kept_names([CLASH_KEEP]) == {"a", "b_total"}
    assert mc.survives([CLASH_KEEP], "a") and not mc.survives([CLASH_KEEP], "c")
    assert not mc.survives([UNREAD], "a")
    assert mc.drops_all([UNREAD]) and not mc.drops_all([CLASH_KEEP])


def test_trims_keep_series_carrying_exported_job_or_instance():
    # the platform contract's `labels` item counts stored series with exported_job
    # or exported_instance; a trim must not hide them
    for configs in ([CLASH_KEEP], [UNREAD]):
        assert mc.survives(configs, "c", exported_job="basket")
        assert mc.survives(configs, "c", exported_instance="x:1")
        assert mc.keeps_clashes(configs)
    name_only = [{"source_labels": ["__name__"], "action": "keep", "regex": "a"}]
    drop_all_names = [{"source_labels": ["__name__"], "action": "drop", "regex": ".+"}]
    assert not mc.survives(name_only, "c", exported_job="basket")
    assert not mc.keeps_clashes(name_only)
    assert not mc.keeps_clashes(drop_all_names)


def test_owner_textfile_prefers_the_longest_shared_prefix():
    writers = {
        "fleet.prom": {"fleet_stalled_age", "x"},
        "fleet_lane.prom": {"other"},
        "host.prom": {"fleet_stalled_age"},
    }
    assert mc.owner_textfile("fleet_stalled_age", writers) == "fleet.prom"
    assert mc.owner_textfile("nobody_writes_this", writers) is None


# --------------------------------------------------------------------------
# a synthetic repo

PROM_YML = """\
scrape_configs:
  - job_name: app
    static_configs: [{targets: ['app:1']}]
    metric_relabel_configs:
      - source_labels: [exported_job, exported_instance, __name__]
        action: keep
        regex: "[^;].*|;[^;].*|;;(?:a_read)"
  - job_name: quiet
    static_configs: [{targets: ['quiet:1']}]
    metric_relabel_configs:
      - source_labels: [exported_job, exported_instance]
        regex: ";"
        action: drop
  - job_name: node-exporter
    static_configs: [{targets: ['node:1']}]
    metric_relabel_configs:
      - source_labels: [exported_job, exported_instance, __name__]
        action: keep
        regex: "[^;].*|;[^;].*|;;(?:g_read|g_cond)"
  - job_name: grafana
    static_configs: [{targets: ['grafana:1']}]
    metric_relabel_configs:
      - source_labels: [exported_job, exported_instance, __name__]
        action: keep
        regex: "[^;].*|;[^;].*|;;(?:grafana_http_request_duration_seconds_count)"
"""

ALERTS = """\
groups:
  - name: g
    rules:
      - uid: target-down
        data: [{datasourceUid: prometheus, model: {expr: "up == 0"}}]
      - uid: a-high
        data: [{datasourceUid: prometheus, model: {expr: "a_read > 1"}}]
      - uid: g-cond
        data: [{datasourceUid: prometheus, model: {expr: "g_cond > 0 or g_read < 1"}}]
"""

BOX = {
    "uid": "box",
    "title": "Box",
    "panels": [
        {"id": 1, "type": "stat", "title": "A", "targets": [{"expr": "a_read"}]},
        {"id": 2, "type": "alertlist", "title": "Alerts"},
    ],
}

CENSUS = """\
# Census

Generated 2026-01-01: 0 series in Prometheus. Dashboard opens in the last 30 days are \
counted per dashboard from 2026-01-01; 0 opens before then are not attributed to one.

{blocks}
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    obs = tmp_path / "compose/observability"
    (obs / "prometheus").mkdir(parents=True)
    (obs / "prometheus/prometheus.yml").write_text(PROM_YML)
    (obs / "prometheus/rules.yml").write_text("groups: []\n")
    (obs / "grafana/provisioning/alerting").mkdir(parents=True)
    (obs / "grafana/provisioning/alerting/rules.yml").write_text(ALERTS)
    (obs / "grafana/provisioning/dashboards/lifekit").mkdir(parents=True)
    (obs / "grafana/provisioning/dashboards/lifekit/box.json").write_text(
        json.dumps(BOX)
    )
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/runbook.md").write_text("# Runbook\n\n## Census\n")
    (tmp_path / "scripts/lint").mkdir(parents=True)
    (tmp_path / "scripts/lint/metrics-census.py").write_text("")
    (tmp_path / "scripts/gauge.sh").write_text(
        'out=/textfile/g.prom\necho "g_read 1" >"$out"\n[ -e x ] && echo "g_cond 1"\n'
    )
    # a script that sends PromQL for a_read, and one that names g_read only in
    # its docstring and a comment
    (tmp_path / "scripts/reader.py").write_text(
        '"""Report."""\n'
        "URL = 'http://prom/api/v1/query'\n"
        "QUERY = 'sum(rate(a_read[5m]))'\n"
    )
    (tmp_path / "scripts/poller.py").write_text(
        '"""Polls /api/v1/query; g_read is no use here (no rule name)."""\n'
        "def poll():\n"
        '    """g_read again."""\n'
        "    return 'up'  # not g_read\n"
    )
    textfile = tmp_path / "textfile"
    textfile.mkdir()
    (textfile / "g.prom").write_text("# HELP g_read x\ng_read 1\ng_unread 2\n")

    for name, path in {
        "REPO": tmp_path,
        "CENSUS": tmp_path / "docs/metrics-census.md",
        "RUNBOOK": tmp_path / "docs/runbook.md",
        "PROM_YML": obs / "prometheus/prometheus.yml",
        "PROM_RULES": obs / "prometheus/rules.yml",
        "ALERTING": obs / "grafana/provisioning/alerting",
        "DASHBOARDS": obs / "grafana/provisioning/dashboards/lifekit",
        "SCRIPTS": tmp_path / "scripts",
    }.items():
        monkeypatch.setattr(mc, name, path)

    # what Prometheus stores after the trim (g.prom's unread name is dropped)
    stored = {
        ("a_read", "app"): 2,
        ("g_read", "node-exporter"): 1,
        ("grafana_http_request_duration_seconds_count", "grafana"): 4,
    }
    for job in ("app", "quiet", "node-exporter", "grafana"):
        stored[("up", job)] = 1
    exposed = {"app": 40, "quiet": 9, "node-exporter": 12, "grafana": 30}

    # the Loki stream: (time, uid) per dashboard open; Grafana's box-wide counter
    # over the span before the stream's first line, as Prometheus answers the
    # census's query for it
    now = time.time()
    opens = [(now - 3 * 86400, "box"), (now - 86400, "box"), (now - 3600, "gone")]
    counter = {"before": 0.0}
    gap_queries: list[str] = []
    gap_times: list[float | None] = []
    loki_times: list[float] = []

    def loki_get(base, path, params):
        assert base == "http://loki"
        if path == "/loki/api/v1/query_range":
            assert params["query"] == mc.OPENS_LOG and params["direction"] == "forward"
            lo, hi = int(params["start"]) / 1e9, int(params["end"]) / 1e9
            inside = sorted(t for t, _ in opens if lo <= t <= hi)[:1]
            return {
                "result": [
                    {"stream": {}, "values": [[str(int(t * 1e9)), "line"]]}
                    for t in inside
                ]
            }
        assert path == "/loki/api/v1/query" and params["query"] == mc.OPENS_BY_DASHBOARD
        at = int(params["time"]) / 1e9
        loki_times.append(at)
        counts: dict[str, int] = {}
        for t, uid in opens:
            if at - mc.WINDOW <= t <= at:
                counts[uid] = counts.get(uid, 0) + 1
        return {
            "result": [
                {"metric": {"uid": u}, "value": [at, str(c)]} for u, c in counts.items()
            ]
        }

    monkeypatch.setattr(mc, "loki_get", loki_get)

    def prom_query(base, query, at=None):
        if query.startswith("count by (__name__, job)"):
            return [
                {"metric": {"__name__": n, "job": j}, "value": [0, str(c)]}
                for (n, j), c in stored.items()
            ]
        if query.startswith("sum by (job) (scrape_samples_scraped)"):
            return [
                {"metric": {"job": j}, "value": [0, str(c)]} for j, c in exposed.items()
            ]
        m = re.search(r"\[(\d+)s\] offset (\d+)s", query)
        if m and query == mc.gap_opens_query(*map(int, m.groups())):
            gap_queries.append(query)
            gap_times.append(at)
            return [{"metric": {}, "value": [at, str(counter["before"])]}]
        raise AssertionError(query)

    monkeypatch.setattr(mc, "prom_query", prom_query)
    blocks = "\n\n".join(
        f"{mc.BEGIN.format(n)}\n{mc.END.format(n)}"
        for n in ("sources", "names", "panels", "dashboards")
    )
    return {
        "root": tmp_path,
        "textfile": textfile,
        "skeleton": CENSUS.format(blocks=blocks),
        "stored": stored,
        "opens": opens,
        "counter": counter,
        "gap_queries": gap_queries,
        "gap_times": gap_times,
        "loki_times": loki_times,
    }


VERDICTS = {
    "app": "trim",
    "quiet": "drop",
    "node-exporter": "trim",
    "grafana": "trim",
    "g.prom": "trim",
}


def _filled(text: str) -> str:
    """Set every row's verdict and reason and the box dashboard's rule, and point the
    alert list at the runbook."""
    out = []
    for line in text.splitlines():
        m = re.match(r"\| `([^`]+)` \|", line)
        if m and m.group(1) in VERDICTS and line.endswith("| ? |  |"):
            line = line[: -len("| ? |  |")] + f"| {VERDICTS[m.group(1)]} | because |"
        if m and m.group(1) == "box" and line.endswith("| ? |  |"):
            line = line[: -len("| ? |  |")] + "| 30-day |  |"
        if line.startswith("| `box#2` |"):
            line = line[: -len(" |")] + "`runbook:Census` |"
        out.append(line)
    return "\n".join(out) + "\n"


def _live(fake, text: str) -> str:
    return mc.live("http://prom", fake["textfile"], text, "http://loki")


def _census(fake) -> str:
    return _filled(_live(fake, fake["skeleton"]))


def _day(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(t))


def test_live_regeneration_then_verdicts_lint_clean(fake):
    text = _census(fake)
    assert mc.lint(text) == []
    assert ": 11 series in Prometheus. Dashboard opens" in text
    first = fake["opens"][0][0]
    assert (
        f"counted per dashboard from {_day(first)}; 0 opens before then are not "
        "attributed to one." in text
    )
    names = {n.name: n for n in mc.read_names(text)}
    # a conditional series absent from Prometheus is credited to its writer's gauge
    assert names["g_cond"].source == "g.prom" and names["g_cond"].series == "0"
    assert names["a_read"].source == "app"
    rows = mc.read_sources(text)
    assert rows["app"].exposed == "41"  # before relabelling, plus `up`
    assert rows["g.prom"].exposed == "2"  # sample lines in the file
    assert rows["node-exporter"].exposed == "11"  # textfile lines not counted twice
    assert "`alert:target-down`" in rows["quiet"].readers
    # a script is credited with the PromQL it sends, not a name in its docstring
    assert "`script:scripts/reader.py`" in names["a_read"].readers
    assert "script:scripts/poller.py" not in text
    # opens per provisioned dashboard; an open of an unprovisioned uid has no row
    assert mc.read_dashboards(text)["box"].opens == "2"
    assert set(mc.read_dashboards(text)) == {"box"}
    # the gap before the stream's first line went to Grafana's box-wide counter
    assert len(fake["gap_queries"]) == 1
    # a second run keeps the verdicts, the runbook pointer and the dashboard rule
    again = _live(fake, text.replace("| 30-day |  |", "| exempt | the box's own |"))
    assert mc.read_dashboards(again)["box"].rule == "exempt"
    assert mc.read_dashboards(again)["box"].why == "the box's own"
    assert mc.lint(again) == []


def _box_rule(text: str, rule: str, why: str = "") -> str:
    return re.sub(r"(\| `box` \| Box \| [^|]+ \|).*", rf"\1 {rule} | {why} |", text)


def test_unopened_dashboard_fails_under_the_30_day_rule(fake):
    fake["opens"][:] = [(time.time() - 3600, "gone")]
    text = _census(fake)
    assert mc.read_dashboards(text)["box"].opens == "0"
    assert any(
        "dashboard `box` had no open in the 30 days to" in e
        and "remove it from provisioning" in e
        for e in mc.lint(text)
    )
    # exempt (with its reason) keeps it
    assert mc.lint(_box_rule(text, "exempt", "the box's own")) == []


def test_zero_opens_do_not_decide_while_opens_are_unattributed(fake):
    # the stream is empty: the whole window goes to the box-wide counter, which
    # saw opens it cannot attribute to a dashboard
    fake["opens"][:] = []
    fake["counter"]["before"] = 1.4
    text = _census(fake)
    assert (
        f"counted per dashboard from {_day(time.time())}; 2 opens before then are"
        in text
    )
    assert "[2592000s] offset 1s" in fake["gap_queries"][0]
    assert mc.read_dashboards(text)["box"].opens == "0"
    assert mc.lint(text) == []
    fake["counter"]["before"] = 0.6
    assert "; 1 open before then is not attributed" in _census(fake)


def test_gap_ends_where_the_stream_begins(fake):
    # the span is evaluated at the census time, not whenever Prometheus answers,
    # so it ends where the stream's evidence begins
    first = fake["opens"][0][0]
    fake["counter"]["before"] = 1.0
    text = _census(fake)
    assert "; 1 open before then is not attributed" in text
    assert mc.lint(text) == []
    assert fake["gap_times"] == [pytest.approx(fake["loki_times"][-1], abs=1e-6)]
    rng = int(re.search(r"\[(\d+)s\]", fake["gap_queries"][0]).group(1))
    off = int(re.search(r"offset (\d+)s", fake["gap_queries"][0]).group(1))
    assert fake["gap_times"][0] - off < first <= fake["gap_times"][0] - off + 1
    assert rng == int(first - (fake["gap_times"][0] - mc.WINDOW))


@pytest.mark.parametrize(
    "values, opens",
    [
        # Grafana restarted before the span; the series appears at its first open
        ("_x19 1x19", 1),
        # the old process's series reads 1 at the span start; Grafana restarts,
        # the series goes stale and comes back at 1 with the new process's open
        ("1x18 stale 1x19", 1),
        # no open in the span
        ("1x38", 0),
    ],
)
def test_gap_query_counts_opens_across_grafana_restarts(values, opens):
    """The census's gap query, evaluated by Prometheus (promtool) on a 15s scrape.

    The oracle is the scenario: each series is one Grafana process history over
    the span, and the expected value is the opens it saw. `increase` alone reads
    the first two as 0 (a series new in the span, and one back at its old value
    after a restart), which would let the lint remove an opened dashboard.
    """
    yaml = pytest.importorskip("yaml")
    from test_alert_rules import promtool_cmd

    series = mc.OPENS_COUNTER.replace("{", '{job="grafana", ', 1)
    with tempfile.TemporaryDirectory() as tmp:
        workdir = Path(tmp)
        cmd = promtool_cmd(workdir)
        if cmd is None:
            pytest.skip("promtool (or the prom/prometheus image) is not available")
        (workdir / "test.yml").write_text(
            yaml.safe_dump(
                {
                    "rule_files": [],
                    "evaluation_interval": "15s",
                    "tests": [
                        {
                            "interval": f"{mc.SCRAPE_INTERVAL}s",
                            "input_series": [{"series": series, "values": values}],
                            "promql_expr_test": [
                                {
                                    "expr": mc.gap_opens_query(560, 1),
                                    "eval_time": "10m",
                                    "exp_samples": [{"labels": "{}", "value": opens}],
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


def test_dashboard_rows_must_match_the_provisioning(fake):
    text = _census(fake)
    (mc.DASHBOARDS / "new.json").write_text(json.dumps({"uid": "new", "panels": []}))
    assert any("dashboard `new` has no dashboards row" in e for e in mc.lint(text))
    (mc.DASHBOARDS / "new.json").unlink()
    (mc.DASHBOARDS / "box.json").unlink()
    assert any(
        "dashboards row `box`: no such provisioned dashboard" in e
        for e in mc.lint(text)
    )


def test_dashboard_rule_must_be_set_and_reasoned(fake):
    unset = _live(fake, fake["skeleton"])
    assert any("rule `?` is not 30-day, exempt or trial" in e for e in mc.lint(unset))
    text = _census(fake)
    assert any(
        "dashboards row `box`: exempt with no reason" in e
        for e in mc.lint(_box_rule(text, "exempt"))
    )
    assert any(
        "trial until 2999-01-01 with no reason" in e
        for e in mc.lint(_box_rule(text, "trial until 2999-01-01"))
    )
    assert mc.lint(_box_rule(text, "trial until 2999-01-01", "reworked")) == []


def test_ended_trial_fails(fake):
    text = _box_rule(_census(fake), "trial until 2026-01-01", "reworked")
    date = mc.STAMP.search(text)["date"]
    assert any(
        f"the trial ended on 2026-01-01 (this census is {date})" in e
        for e in mc.lint(text)
    )


def test_malformed_stamp_fails(fake):
    text = _census(fake)
    broken = mc.STAMP.sub("Generated sometime.", text)
    assert any("the stamp line" in e for e in mc.lint(broken))


def _rewrite(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new, 1))


def test_new_job_without_a_row_fails(fake):
    text = _census(fake)
    with mc.PROM_YML.open("a") as f:
        f.write("  - job_name: newcomer\n    static_configs: [{targets: ['n:1']}]\n")
    assert "scrape job `newcomer` has no sources row" in mc.lint(text)


def test_new_textfile_gauge_without_a_row_fails(fake):
    text = _census(fake)
    (fake["root"] / "scripts/other.sh").write_text("echo x > /textfile/other.prom\n")
    assert "textfile gauge `other.prom` has no sources row" in mc.lint(text)


def test_keeping_a_name_no_reader_uses_fails(fake):
    text = _census(fake)
    _rewrite(mc.PROM_YML, ";;(?:a_read)", ";;(?:a_read|a_unread)")
    assert any("keeps `a_unread`" in e for e in mc.lint(text))


def test_reading_a_dropped_name_fails(fake):
    text = _census(fake)
    _rewrite(mc.PROM_YML, ";;(?:a_read)", ";;(?:a_other)")
    errors = mc.lint(text)
    assert any("names row `a_read` is read" in e for e in errors)


def test_new_reader_without_a_names_row_fails(fake):
    text = _census(fake)
    _rewrite(
        mc.ALERTING / "rules.yml", 'expr: "a_read > 1"', 'expr: "a_read > new_thing"'
    )
    assert any("reads `new_thing`, which has no names row" in e for e in mc.lint(text))


def test_verdict_must_match_the_relabelling(fake):
    text = _census(fake)
    trimmed_quiet = text.replace("| drop | because |", "| trim | because |")
    assert any(
        "sources row `quiet`: trim, but the job's relabelling keeps nothing" in e
        for e in mc.lint(trimmed_quiet)
    )
    _rewrite(
        mc.PROM_YML,
        'regex: ";"\n        action: drop',
        'regex: "x;"\n        action: drop',
    )
    assert any("drop, but prometheus.yml still stores" in e for e in mc.lint(text))


def test_trim_that_hides_exported_job_fails(fake):
    text = _census(fake)
    _rewrite(
        mc.PROM_YML,
        "[exported_job, exported_instance, __name__]\n"
        '        action: keep\n        regex: "[^;].*|;[^;].*|;;(?:a_read)"',
        '[__name__]\n        action: keep\n        regex: "a_read"',
    )
    assert any(
        "job `app`'s relabelling drops series carrying exported_job" in e
        for e in mc.lint(text)
    )


def test_unset_verdict_fails(fake):
    text = _live(fake, fake["skeleton"])
    assert any("verdict `?` is not keep/trim/drop" in e for e in mc.lint(text))


def test_panel_nothing_points_at_fails(fake):
    text = _census(fake).replace("`runbook:Census` |", " |")
    assert "panel `box#2`: nothing points at it" in mc.lint(text)


def test_cited_reader_must_exist(fake):
    text = _census(fake).replace("`runbook:Census`", "`runbook:No such section`")
    assert any(
        "reader `runbook:No such section` does not exist" in e for e in mc.lint(text)
    )


def test_dropped_source_keeps_its_row_after_the_job_goes(fake):
    text = _census(fake)
    # the job is removed from prometheus.yml; its drop row stays as the record
    yml = mc.PROM_YML.read_text()
    start = yml.index("  - job_name: quiet")
    end = yml.index("  - job_name: node-exporter")
    mc.PROM_YML.write_text(yml[:start] + yml[end:])
    again = _live(fake, text)
    assert "quiet" in mc.read_sources(again)
    assert mc.lint(again) == []


def test_textfile_verdict_matches_its_read_columns(fake):
    text = _census(fake)  # g.prom: 2 sample lines, 1 read -> trim
    kept = text.replace(
        "| `g.prom` | textfile | 2 | 1 | 1 |", "| `g.prom` | textfile | 2 | 2 | 1 |"
    )
    kept = re.sub(r"(\| `g\.prom` \|.*)\| trim \|", r"\1| keep |", kept)
    assert any(
        "`g.prom`: keep, but only 1 of its 2 series are read" in e
        for e in mc.lint(kept)
    )
    all_read = text.replace(
        "| `g.prom` | textfile | 2 | 1 | 1 |", "| `g.prom` | textfile | 2 | 2 | 2 |"
    )
    assert any(
        "`g.prom`: trim, but 2 of its 2 series are read" in e for e in mc.lint(all_read)
    )


def test_script_only_name_keeps_its_row_while_its_target_is_down(fake):
    # a name only a script queries, kept at scrape for it
    _rewrite(mc.PROM_YML, ";;(?:a_read)", ";;(?:a_read|a_journal)")
    (fake["root"] / "scripts/journal.py").write_text(
        "URL = 'http://prom/api/v1/query'\nQUERY = 'sum(a_journal)'\n"
    )
    fake["stored"][("a_journal", "app")] = 3
    text = _census(fake)
    assert mc.lint(text) == []
    # the monthly run fires while the app target is restarting: Prometheus has no
    # a_journal right now, but the script still sends that PromQL
    del fake["stored"][("a_journal", "app")]
    again = _live(fake, text)
    row = {n.name: n for n in mc.read_names(again)}["a_journal"]
    assert (row.source, row.series) == ("app", "0")
    assert "`script:scripts/journal.py`" in row.readers
    assert "`script:scripts/journal.py`" in mc.read_sources(again)["app"].readers
    assert mc.lint(again) == []
