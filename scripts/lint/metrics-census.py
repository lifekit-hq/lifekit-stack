#!/usr/bin/env python3
"""Metrics census: every exporter, textfile gauge and dashboard panel has a named reader.

The census is `docs/metrics-census.md` (issue #802, 2026-11-30: "gather only what we
need"). It holds four generated tables between `<!-- census:... -->` markers:

  sources     one row per Prometheus scrape job and per node-exporter textfile gauge
              (one `.prom` file): samples exposed, series kept after relabelling, series
              a reader names, the readers, and a verdict (keep, trim, drop) with its
              reason.
  names       one row per metric name a reader names: its source, series and readers.
  panels      one row per provisioned Grafana dashboard panel, with what points at it.
  dashboards  one row per provisioned dashboard: its opens in the last 30 days and the
              rule that applies to it (30-day, exempt, or trial until a date) with why.

Readers come from the provisioning files and the repo, never typed by hand:

  rule:<name>        a Prometheus recording rule (compose/observability/prometheus/rules*.yml)
  alert:<uid>        a Grafana alert rule (grafana/provisioning/alerting/*.yml, *.yml.tmpl)
  panel:<uid>#<id>   a dashboard panel (grafana/provisioning/dashboards/lifekit/*.json)
  script:<path>      a repo script that queries Prometheus (`/api/v1/query`, tests excluded):
                     the names in its code's string literals, read as PromQL (comments
                     and docstrings do not count; this script reads Grafana's request
                     counter for the dashboard opens that came before the per-dashboard
                     log in Loki, see "Dashboard opens" below)
  runbook:<heading>  a docs/runbook.md section (panels' `Pointed at by` only)

A metric name counts as read when one of those names it (a histogram's `_bucket`, `_sum`
and `_count` are separate names). `up` and the scrape_* series Prometheus adds to every job
are read by the target-down alert and the platform contract, so every scraped job has a
reader. A series written only under some condition (a drift file, a fallback) is credited
to the textfile whose writer script names it.

Verdicts: keep (everything the source exposes is stored), trim (the job's
metric_relabel_configs keep or drop names on `__name__`; the unread ones go at scrape),
drop (nothing of it is stored: the source is gone, and the row stays as the record of
what was removed, or its job's relabelling drops every name, leaving only `up` and the
scrape_* series for the target-down alert and the platform contract). Every trim keeps
a series carrying exported_job or exported_instance: the platform contract's `labels`
item reads those from stored series.

Dashboard opens: the rule is that a dashboard nobody opened in 30 days is removed from
provisioning. Grafana logs every request (router logging), and the OTel collector moves
each dashboard fetch (GET /api/dashboards/uid/<uid>, status 200: one per view, whether a
page load, an in-app click or an iframe) to its own Loki stream, service_name
grafana-dashboard-opens, kept 31 days. `--live` counts that stream per uid over the last
30 days. For the part of the window before the stream's first line (the log started
less than 30 days ago, or nothing was opened for a while), only Grafana's box-wide
request counter has the opens: the stamp line records that count as unattributed. While
it is zero, a zero in the dashboards table is a zero for the whole 30 days.

Modes:
  default (CI lint, pre-commit)  static checks, no network. Exit 1 when
      - a scrape job or a textfile gauge the repo writes has no sources row, or a row
        names one that no longer exists (a drop row, or kind `textfile (external)`, is
        exempt),
      - a verdict is not keep/trim/drop, a keep/trim row has no reader or no reason, or
        an exporter's verdict disagrees with its relabelling (keep: none, trim: some
        names, drop: every name, or the job is gone), or a textfile row's disagrees with
        its own columns (keep: Read equals Exposed, trim: Read below it),
      - a job's relabelling drops a series carrying exported_job or exported_instance,
      - a rule, alert or panel reads a metric with no names row, a names row's metric
        does not survive its job's metric_relabel_configs, or a job's keep-list keeps a
        name no names row lists,
      - a provisioned panel has no panels row, or its `Pointed at by` is empty,
      - a reader a row cites does not exist,
      - a provisioned dashboard has no dashboards row, or a row names one that is not
        provisioned, its rule is not `30-day`, `exempt` or `trial until <date>`, an
        exempt or trial row has no reason, or a trial ended on or before the census
        date,
      - a dashboard under the 30-day rule had zero opens and the stamp has no
        unattributed opens: it is removed from provisioning in that PR.
  --live  regenerate the tables from Prometheus (`--prometheus`, default
      http://127.0.0.1:9090), Loki (`--loki`, default http://127.0.0.1:3100) and the
      textfile directory (`--textfile-dir`, default /var/lib/node_exporter/textfile),
      keeping each row's verdict and reason, each panel's runbook pointers and each
      dashboard's rule and reason. Prints the document, or rewrites it with --write. A
      new source gets verdict `?` and a new dashboard rule `?`, which the lint fails
      until someone sets them. Run monthly by .github/workflows/metrics-census.yml.
"""

from __future__ import annotations

import argparse
import ast
import datetime as dt
import json
import math
import re
import sys
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
CENSUS = REPO / "docs/metrics-census.md"
RUNBOOK = REPO / "docs/runbook.md"
OBS = REPO / "compose/observability"
PROM_YML = OBS / "prometheus/prometheus.yml"
PROM_RULE_FILES = sorted((OBS / "prometheus").glob("rules*.yml"))
ALERTING = OBS / "grafana/provisioning/alerting"
DASHBOARDS = OBS / "grafana/provisioning/dashboards/lifekit"
SCRIPTS = REPO / "scripts"
THIS = Path(__file__).resolve()
TEXTFILE_JOB = "node-exporter"

VERDICTS = ("keep", "trim", "drop")
KINDS = ("exporter", "textfile", "textfile (external)")
# Series Prometheus adds to every job; read by the target-down alert (`up`) and the
# platform contract's `scraped` item (scrape_samples_scraped).
SYNTHETIC = {
    "up",
    "scrape_duration_seconds",
    "scrape_samples_scraped",
    "scrape_samples_post_metric_relabeling",
    "scrape_series_added",
}

PROMQL_WORDS = {
    # aggregations, modifiers, binary operators
    "sum", "min", "max", "avg", "group", "stddev", "stdvar", "count", "count_values",
    "bottomk", "topk", "quantile", "limitk", "limit_ratio", "by", "without", "on",
    "ignoring", "group_left", "group_right", "and", "or", "unless", "bool", "offset",
    "atan2", "inf", "nan",
}  # fmt: skip
NAME = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*")
TOKEN = re.compile(r"[0-9][0-9a-zA-Z_.:+-]*|[a-zA-Z_:][a-zA-Z0-9_:]*")
BEGIN = "<!-- census:{} begin (generated by scripts/lint/metrics-census.py --live) -->"
END = "<!-- census:{} end -->"
STAMP = re.compile(
    r"Generated (?P<date>\d{4}-\d{2}-\d{2}): \d+ series in Prometheus\. Dashboard "
    r"opens in the last 30 days are counted per dashboard from "
    r"(?P<since>\d{4}-\d{2}-\d{2}); (?P<before>\d+) opens? before then (?:is|are) "
    r"not attributed to one\."
)
WINDOW = 30 * 86400  # the 30-day rule, in seconds
# The census's evidence for the 30-day rule (see the module docstring). Each dashboard
# view fetches GET /api/dashboards/uid/<uid> once; the collector moves that request line
# to this stream (compose/observability/otel-collector/otel-collector-config.yml), which
# Loki keeps 31 days (loki-config.yml retention_stream).
OPENS_LOG = '{service_name="grafana-dashboard-opens"}'
OPENS_BY_DASHBOARD = (
    f"sum by (uid) (count_over_time({OPENS_LOG} "
    "| regexp `path=/api/dashboards/uid/(?P<uid>[^/ ]+) ` [30d]))"
)
# The same requests, counted box-wide by Grafana (`handler` is the route pattern, no
# uid): the opens before the stream's first line. The census script is this series'
# reader, so the grafana job's trim keeps it.
OPENS_COUNTER = (
    "grafana_http_request_duration_seconds_count"
    '{handler="/api/dashboards/uid/:uid", method="GET", status_code="200"}'
)
# Prometheus's scrape interval for the grafana job (prometheus.yml's global one).
SCRAPE_INTERVAL = 15
RULES = ("30-day", "exempt")
TRIAL = re.compile(r"trial until (\d{4}-\d{2}-\d{2})")


# ---------------------------------------------------------------------------
# readers


def promql_names(expr: str) -> set[str]:
    """Metric names an expression selects: identifiers that are not functions,
    keywords, label names, numbers, durations or string contents."""
    s = re.sub(r"#[^\n]*", "", expr)
    s = re.sub(r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'|`[^`]*`', '""', s)
    s = re.sub(r"\{[^}]*\}", "{}", s)  # label matchers
    s = re.sub(r"\[[^\]]*\]", "[]", s)  # ranges and subqueries
    s = re.sub(
        r"\b(by|without|on|ignoring|group_left|group_right)\s*\([^)]*\)", r"\1()", s
    )
    names = set()
    for m in TOKEN.finditer(s):
        word = m.group(0)
        if word[0].isdigit():  # a number or a duration
            continue
        if s[m.end() :].lstrip().startswith("("):  # a function call
            continue
        if word.lower() in PROMQL_WORDS:
            continue
        names.add(word)
    return names


@dataclass
class Reader:
    id: str
    names: set[str]


def _yaml(path: Path) -> dict:
    try:
        return yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError:
        return {}


def _rules() -> list[dict]:
    return [
        r
        for path in PROM_RULE_FILES
        for g in _yaml(path).get("groups", []) or []
        for r in g.get("rules", []) or []
    ]


def prometheus_rule_readers() -> list[Reader]:
    return [
        Reader(f"rule:{r.get('record') or r.get('alert')}", promql_names(r["expr"]))
        for r in _rules()
    ]


def recorded_names() -> set[str]:
    return {r["record"] for r in _rules() if r.get("record")}


def _alert_rules() -> list[dict]:
    paths = sorted(ALERTING.glob("*.yml")) + sorted(ALERTING.glob("*.yml.tmpl"))
    return [
        rule
        for path in paths
        for group in _yaml(path).get("groups", []) or []
        for rule in group.get("rules", []) or []
    ]


def alert_readers() -> list[Reader]:
    out = []
    for rule in _alert_rules():
        exprs = [
            d["model"]["expr"]
            for d in rule.get("data", []) or []
            if d.get("datasourceUid") == "prometheus"
            and isinstance(d.get("model"), dict)
            and d["model"].get("expr")
        ]
        if exprs:
            out.append(
                Reader(f"alert:{rule['uid']}", set().union(*map(promql_names, exprs)))
            )
    return out


@dataclass
class Panel:
    id: str  # <dashboard uid>#<panel id>
    dashboard: str
    title: str
    names: set[str]


def panels() -> list[Panel]:
    out = []
    for path in sorted(DASHBOARDS.glob("*.json")):
        d = json.loads(path.read_text())

        def walk(ps):
            for p in ps:
                yield p
                yield from walk(p.get("panels", []))

        for p in walk(d.get("panels", [])):
            if p.get("type") == "row":
                continue
            exprs = [t["expr"] for t in p.get("targets", []) if t.get("expr")]
            out.append(
                Panel(
                    f"{d['uid']}#{p['id']}",
                    d.get("title", d["uid"]),
                    p.get("title", ""),
                    set().union(*map(promql_names, exprs)) if exprs else set(),
                )
            )
    return out


def dashboards() -> dict[str, str]:
    """Provisioned dashboard uid -> title."""
    out = {}
    for path in sorted(DASHBOARDS.glob("*.json")):
        d = json.loads(path.read_text())
        out[d["uid"]] = d.get("title", d["uid"])
    return out


def panel_readers() -> list[Reader]:
    return [Reader(f"panel:{p.id}", p.names) for p in panels() if p.names]


def _repo_scripts(suffixes: tuple[str, ...]):
    for path in sorted(SCRIPTS.rglob("*")):
        if not path.is_file() or path.suffix not in suffixes:
            continue
        if "tests" in path.relative_to(REPO).parts or path.resolve() == THIS:
            continue
        try:
            yield path, path.read_text()
        except (UnicodeDecodeError, OSError):
            continue


def _code_strings(path: Path, text: str) -> list[str]:
    """The string literals a script's code holds: Python's outside docstrings, the
    shell's quoted words outside comments."""
    if path.suffix == ".sh":
        code = re.sub(r"(?m)(^|\s)#.*$", r"\1", text)
        quoted = re.findall(r"'([^']*)'|\"((?:[^\"\\]|\\.)*)\"", code)
        return [single or double for single, double in quoted]
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    docs = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        )
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docs
    ]


def script_readers(known: set[str]) -> list[Reader]:
    """A repo script that queries Prometheus reads the known metric names its code's
    string literals select as PromQL (known: in Prometheus, a job's keep-list or the
    last census's names rows, so a target down at census time keeps its readers)."""
    out = []
    for path, text in _repo_scripts((".py", ".sh")):
        if "/api/v1/query" not in text:
            continue
        strings = _code_strings(path, text)
        names = set().union(*map(promql_names, strings)) if strings else set()
        out.append(Reader(f"script:{path.relative_to(REPO)}", names & known))
    return out


def census_reader() -> Reader:
    return Reader("script:scripts/lint/metrics-census.py", promql_names(OPENS_COUNTER))


def static_readers() -> list[Reader]:
    """Readers whose metric names are exact (no live data needed)."""
    return (
        prometheus_rule_readers()
        + alert_readers()
        + panel_readers()
        + [census_reader()]
    )


def runbook_headings() -> set[str]:
    return {
        m.group(1).strip()
        for m in re.finditer(r"^#{2,4} (.+)$", RUNBOOK.read_text(), re.M)
    }


# ---------------------------------------------------------------------------
# sources


def scrape_jobs() -> dict[str, list[dict]]:
    """job name -> its metric_relabel_configs."""
    doc = _yaml(PROM_YML)
    return {
        j["job_name"]: j.get("metric_relabel_configs", []) or []
        for j in doc.get("scrape_configs", [])
    }


# Labels a trim may match on: the name, and the renamed `job`/`instance` the platform
# contract's `labels` item looks for in stored series.
TRIM_LABELS = ("exported_job", "exported_instance", "__name__")
CLASHES = ({"exported_job": "x"}, {"exported_instance": "x"})


@dataclass
class Relabel:
    action: str
    labels: list[str]
    separator: str
    regex: re.Pattern

    def passes(self, series: dict[str, str]) -> bool:
        value = self.separator.join(series.get(n, "") for n in self.labels)
        return (self.regex.fullmatch(value) is not None) == (self.action == "keep")


def _name_relabels(configs: list[dict]) -> list[Relabel]:
    return [
        Relabel(
            c["action"],
            c["source_labels"],
            c.get("separator", ";"),
            re.compile(f"(?:{c.get('regex', '(.*)')})"),
        )
        for c in configs
        if c.get("action") in ("keep", "drop")
        and c.get("source_labels")
        and set(c["source_labels"]) <= set(TRIM_LABELS)
    ]


def survives(configs: list[dict], name: str, **labels: str) -> bool:
    """Whether a series survives a job's keep/drop relabelling on its name and its
    exported_job/exported_instance."""
    series = {"__name__": name, **labels}
    return all(r.passes(series) for r in _name_relabels(configs))


def drops_all(configs: list[dict]) -> bool:
    """Whether a job's relabelling drops every name: a rule that does not look at the
    name rejects a series without exported_job/exported_instance."""
    return any(
        "__name__" not in r.labels and not r.passes({}) for r in _name_relabels(configs)
    )


def keeps_clashes(configs: list[dict]) -> bool:
    """Whether a series carrying exported_job or exported_instance survives the trim
    whatever its name (the platform contract's `labels` evidence)."""
    return all(survives(configs, "any_metric", **c) for c in CLASHES)


def kept_names(configs: list[dict]) -> set[str]:
    """The literal names a job's keep-list spells out (`a|b|c`, or `...;;(?:a|b|c)`
    after the exported_job/exported_instance alternatives)."""
    out: set[str] = set()
    for c in configs:
        m = re.fullmatch(
            r"(?:.*\(\?:)?([a-zA-Z0-9_:]+(?:\|[a-zA-Z0-9_:]+)*)\)?",
            str(c.get("regex", "")),
        )
        if c.get("action") == "keep" and "__name__" in c.get("source_labels", []) and m:
            out |= {n for n in m.group(1).split("|") if survives(configs, n)}
    return out


def repo_textfile_writers() -> dict[str, set[str]]:
    """`<name>.prom` the repo's scripts write -> identifiers in the scripts naming it."""
    out: dict[str, set[str]] = {}
    for _, text in _repo_scripts((".sh", ".py", ".service", ".timer")):
        files = set(re.findall(r"\b([a-z][a-z0-9_]*)\.prom\b", text))
        words = set(NAME.findall(text))
        for f in files:
            out.setdefault(f"{f}.prom", set()).update(words)
    return out


def owner_textfile(name: str, writers: dict[str, set[str]]) -> str | None:
    """The textfile whose writer names a metric absent from Prometheus: the candidate
    whose stem shares the longest leading `_` words with the name, if unique."""

    def shared(stem: str) -> int:
        n = 0
        for a, b in zip(stem.split("_"), name.split("_")):
            if a != b:
                break
            n += 1
        return n

    scores = {f: shared(f[: -len(".prom")]) for f, w in writers.items() if name in w}
    best = max(scores.values(), default=0)
    top = [f for f, s in scores.items() if s == best]
    return top[0] if best and len(top) == 1 else None


# ---------------------------------------------------------------------------
# the census document


@dataclass
class Row:
    source: str
    kind: str
    exposed: str = ""
    kept: str = ""
    read: str = ""
    readers: str = ""
    verdict: str = "?"
    why: str = ""


@dataclass
class NameRow:
    name: str
    source: str
    series: str
    readers: str


@dataclass
class PanelRow:
    id: str
    dashboard: str
    title: str
    reads: str
    pointed: str


@dataclass
class DashboardRow:
    uid: str
    title: str
    opens: str
    rule: str
    why: str


HEADS = {
    "sources": "| Source | Kind | Exposed | Kept | Read | Readers | Verdict | Why |",
    "names": "| Metric | Source | Series | Readers |",
    "panels": "| Panel | Dashboard | Title | Reads | Pointed at by |",
    "dashboards": "| Dashboard | Title | Opens | Rule | Why |",
}


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _section(text: str, name: str) -> list[list[str]]:
    b, e = BEGIN.format(name), END.format(name)
    if b not in text or e not in text:
        return []
    body = text.split(b, 1)[1].split(e, 1)[0]
    width = HEADS[name].count("|") - 1
    rows = [_cells(ln) for ln in body.splitlines() if ln.startswith("|")][2:]
    return [c for c in rows if len(c) == width]


def _id(cell: str) -> str:
    return cell.strip("`")


def read_sources(text: str) -> dict[str, Row]:
    return {_id(c[0]): Row(_id(c[0]), *c[1:]) for c in _section(text, "sources")}


def read_names(text: str) -> list[NameRow]:
    return [NameRow(_id(c[0]), _id(c[1]), c[2], c[3]) for c in _section(text, "names")]


def read_panels(text: str) -> dict[str, PanelRow]:
    return {_id(c[0]): PanelRow(_id(c[0]), *c[1:]) for c in _section(text, "panels")}


def read_dashboards(text: str) -> dict[str, DashboardRow]:
    return {
        _id(c[0]): DashboardRow(_id(c[0]), *c[1:]) for c in _section(text, "dashboards")
    }


def _refs(cell: str) -> list[str]:
    return re.findall(r"`([a-z]+:[^`]+)`", cell)


def _cite(refs) -> str:
    return ", ".join(f"`{r}`" for r in refs)


def render(name: str, rows: list[list[str]]) -> str:
    head = HEADS[name]
    sep = "|" + " --- |" * (head.count("|") - 1)
    return "\n".join([head, sep] + ["| " + " | ".join(r) + " |" for r in rows])


def replace_section(text: str, name: str, table: str) -> str:
    b, e = BEGIN.format(name), END.format(name)
    head, rest = text.split(b, 1)
    _, tail = rest.split(e, 1)
    return f"{head}{b}\n{table}\n{e}{tail}"


# ---------------------------------------------------------------------------
# static lint


def lint(text: str) -> list[str]:
    errors = []
    rows = read_sources(text)
    jobs = scrape_jobs()
    files = set(repo_textfile_writers())
    for job, configs in jobs.items():
        if job not in rows:
            errors.append(f"scrape job `{job}` has no sources row")
        if not keeps_clashes(configs):
            errors.append(
                f"job `{job}`'s relabelling drops series carrying exported_job or "
                "exported_instance, which the platform contract's `labels` item reads "
                "(see prometheus.yml's header)"
            )
    for f in sorted(files):
        if f not in rows:
            errors.append(f"textfile gauge `{f}` has no sources row")

    for src, row in rows.items():
        where = f"sources row `{src}`"
        if row.kind not in KINDS:
            errors.append(f"{where}: unknown kind `{row.kind}`")
        if row.verdict not in VERDICTS:
            errors.append(f"{where}: verdict `{row.verdict}` is not keep/trim/drop")
        if not row.why.strip():
            errors.append(f"{where}: no reason for the verdict")
        if row.verdict in ("keep", "trim") and not _refs(row.readers):
            errors.append(f"{where}: {row.verdict} with no reader")
        gone = (row.kind == "exporter" and src not in jobs) or (
            row.kind == "textfile" and src not in files
        )
        if gone and row.verdict != "drop":
            errors.append(f"{where}: no such job or repo gauge (stale row)")
        if row.kind == "exporter" and src in jobs:
            relabelled = bool(_name_relabels(jobs[src]))
            every = drops_all(jobs[src])
            if row.verdict == "keep" and relabelled:
                errors.append(f"{where}: keep, but the job drops names at scrape")
            if row.verdict == "trim" and (not relabelled or every):
                errors.append(
                    f"{where}: trim, but the job's relabelling keeps "
                    + ("nothing" if every else "every name")
                )
            if row.verdict == "drop" and not every:
                errors.append(
                    f"{where}: drop, but prometheus.yml still stores some of its "
                    "series (`metric_relabel_configs: *unread` is the drop)"
                )
        if row.kind.startswith("textfile") and row.exposed.isdigit():
            # a gauge's names share node-exporter's keep-list, so its own columns
            # carry the verdict: every sample line read is keep, some is trim
            exposed, read = int(row.exposed), int(row.read or 0)
            if row.verdict == "keep" and read < exposed:
                errors.append(
                    f"{where}: keep, but only {read} of its {exposed} series are "
                    "read: trim the rest from node-exporter's keep-list"
                )
            if row.verdict == "trim" and read >= exposed:
                errors.append(
                    f"{where}: trim, but {read} of its {exposed} series are read"
                )

    names = read_names(text)
    covered = {n.name for n in names}
    for reader in static_readers():
        for n in sorted(reader.names - covered - SYNTHETIC - recorded_names()):
            errors.append(
                f"{reader.id} reads `{n}`, which has no names row (run --live, or add "
                "the row by hand for a metric not scraped yet)"
            )
    for n in names:
        row = rows.get(n.source)
        if row is None:
            errors.append(f"names row `{n.name}`: source `{n.source}` has no row")
            continue
        if row.verdict == "drop":
            errors.append(f"names row `{n.name}`: its source `{n.source}` is dropped")
        job = n.source if row.kind == "exporter" else TEXTFILE_JOB
        if job in jobs and not survives(jobs[job], n.name):
            errors.append(
                f"names row `{n.name}` is read ({n.readers}), but job `{job}` drops it "
                "at scrape (prometheus.yml metric_relabel_configs)"
            )

    for job, configs in jobs.items():
        for n in sorted(kept_names(configs) - covered - SYNTHETIC):
            errors.append(
                f"job `{job}` keeps `{n}` at scrape, but no reader names it (no names "
                "row): drop it from the keep-list"
            )

    prows = read_panels(text)
    live_panels = {p.id for p in panels()}
    for pid in sorted(live_panels - set(prows)):
        errors.append(f"panel `{pid}` has no panels row")
    for pid, prow in prows.items():
        if pid not in live_panels:
            errors.append(f"panels row `{pid}`: no such provisioned panel (stale row)")
        elif not _refs(prow.pointed):
            errors.append(f"panel `{pid}`: nothing points at it")

    errors += lint_dashboards(text)
    errors += lint_refs(text)
    return errors


def lint_dashboards(text: str) -> list[str]:
    """Every provisioned dashboard has a row and a rule; the 30-day rule removes one
    with zero opens once no open in the window is unattributed."""
    stamp = STAMP.search(text)
    if not stamp:
        return [
            "the stamp line (`Generated <date>: ... not attributed to one.`) is "
            "missing or malformed: run --live"
        ]
    date, before = stamp["date"], int(stamp["before"])
    errors = []
    rows = read_dashboards(text)
    provisioned = dashboards()
    for uid in sorted(set(provisioned) - set(rows)):
        errors.append(
            f"dashboard `{uid}` has no dashboards row (run --live, or add it by hand "
            "with Opens `-` and a rule)"
        )
    for uid, row in rows.items():
        where = f"dashboards row `{uid}`"
        if uid not in provisioned:
            errors.append(f"{where}: no such provisioned dashboard (stale row)")
            continue
        trial = TRIAL.fullmatch(row.rule)
        if row.rule not in RULES and not trial:
            errors.append(
                f"{where}: rule `{row.rule}` is not 30-day, exempt or "
                "trial until <YYYY-MM-DD>"
            )
            continue
        if row.rule != "30-day" and not row.why.strip():
            errors.append(f"{where}: {row.rule} with no reason")
        if not (row.opens.isdigit() or row.opens == "-"):
            errors.append(f"{where}: opens `{row.opens}` is not a count or `-`")
        if trial and trial[1] <= date:
            errors.append(
                f"{where}: the trial ended on {trial[1]} (this census is {date}): set "
                "the rule to `30-day`"
            )
        if row.rule == "30-day" and row.opens == "0" and before == 0:
            errors.append(
                f"dashboard `{uid}` had no open in the 30 days to {date}: remove it "
                "from provisioning, with its dashboards and panels rows (the 30-day "
                'rule, docs/runbook.md "Metrics census")'
            )
    return errors


def lint_refs(text: str) -> list[str]:
    """Every reader a row cites exists (no guessing: the live run wrote them)."""
    ok = {r.id for r in static_readers()}
    ok |= {f"alert:{r['uid']}" for r in _alert_rules()}
    headings = runbook_headings()
    cells = [
        (f"sources row `{r.source}`", r.readers) for r in read_sources(text).values()
    ]
    cells += [(f"names row `{n.name}`", n.readers) for n in read_names(text)]
    cells += [(f"panels row `{p.id}`", p.pointed) for p in read_panels(text).values()]
    errors = []
    for where, cell in cells:
        for ref in _refs(cell):
            kind, _, rest = ref.partition(":")
            exists = (
                ref in ok
                or (kind == "script" and (REPO / rest).is_file())
                or (kind == "runbook" and rest in headings)
            )
            if not exists:
                errors.append(f"{where}: reader `{ref}` does not exist")
    return errors


# ---------------------------------------------------------------------------
# live regeneration


def prom_query(base: str, query: str, at: float | None = None) -> list[dict]:
    params = {"query": query} if at is None else {"query": query, "time": str(at)}
    url = f"{base.rstrip('/')}/api/v1/query?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=30) as resp:  # noqa: S310 (fixed base)
        body = json.load(resp)
    if body.get("status") != "success":
        raise SystemExit(f"metrics-census: query failed: {query}: {body}")
    return body["data"]["result"]


def loki_get(base: str, path: str, params: dict[str, str]) -> dict:
    url = f"{base.rstrip('/')}{path}?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=120) as resp:  # noqa: S310 (fixed base)
        body = json.load(resp)
    if body.get("status") != "success":
        raise SystemExit(f"metrics-census: Loki query failed: {params}: {body}")
    return body["data"]


def gap_opens_query(rng: int, off: int) -> str:
    """Grafana's box-wide dashboard opens in the `rng` seconds that end `off` seconds
    before the evaluation time. `increase` misses the first open of a series that is
    new in the span (Grafana creates it at its first such request after a start) or
    back after going stale across a restart, even at its old value, so each series
    also adds its largest value where it was absent one scrape earlier. Not exact:
    a series that appears more than once in the span adds one appearance (a lower
    bound), and a scrape outage can overcount. What the lint needs holds: above zero
    whenever an open came in the span, unless Grafana restarted and served it between
    two scrapes at the old process's value."""
    fresh = f"{OPENS_COUNTER} unless {OPENS_COUNTER} offset {SCRAPE_INTERVAL}s"
    return (
        f"(sum(increase({OPENS_COUNTER}[{rng}s] offset {off}s)) or vector(0)) + "
        f"(sum(max_over_time(({fresh})[{rng}s:{SCRAPE_INTERVAL // 3}s] offset {off}s))"
        " or vector(0))"
    )


def dashboard_opens(
    loki: str, prom: str, now: float
) -> tuple[dict[str, int], float, int]:
    """Opens per dashboard uid in the 30 days to `now` from the Loki stream; the time
    the stream's evidence starts in that window (its first line, else `now`); and the
    opens before that time, which only Grafana's box-wide counter saw."""
    start = now - WINDOW

    def ns(t: float) -> str:
        return str(int(t * 1e9))

    first = loki_get(
        loki,
        "/loki/api/v1/query_range",
        {
            "query": OPENS_LOG,
            "start": ns(start),
            "end": ns(now),
            "limit": "1",
            "direction": "forward",
        },
    )["result"]
    stamps = [int(v[0]) / 1e9 for s in first for v in s["values"]]
    since = max(start, min(stamps)) if stamps else now
    counts: dict[str, int] = {}
    for r in loki_get(
        loki, "/loki/api/v1/query", {"query": OPENS_BY_DASHBOARD, "time": ns(now)}
    )["result"]:
        uid = r["metric"].get("uid", "")
        counts[uid] = counts.get(uid, 0) + round(float(r["value"][1]))
    before = 0
    if since - start >= 1:
        query = gap_opens_query(int(since - start), int(now - since) + 1)
        total = sum(float(r["value"][1]) for r in prom_query(prom, query, now))
        before = math.ceil(total) if total > 0 else 0
    return counts, since, before


def _samples(path: Path) -> list[str]:
    return [
        ln
        for ln in path.read_text(errors="replace").splitlines()
        if ln.strip() and not ln.startswith("#")
    ]


def textfile_names(directory: Path) -> dict[str, dict[str, int]]:
    """file -> metric name -> sample lines."""
    out: dict[str, dict[str, int]] = {}
    for path in sorted(directory.glob("*.prom")):
        counts: dict[str, int] = {}
        for ln in _samples(path):
            n = re.split(r"[{\s]", ln, maxsplit=1)[0]
            counts[n] = counts.get(n, 0) + 1
        out[path.name] = counts
    return out


def live(
    base: str,
    textfile_dir: Path,
    old_text: str,
    loki: str = "http://127.0.0.1:3100",
) -> str:
    series: dict[tuple[str, str], int] = {}
    for r in prom_query(base, 'count by (__name__, job)({__name__=~".+"})'):
        m = r["metric"]
        series[(m.get("__name__", ""), m.get("job", ""))] = int(float(r["value"][1]))
    exposed_by_job = {
        r["metric"].get("job", ""): int(float(r["value"][1]))
        for r in prom_query(base, "sum by (job) (scrape_samples_scraped)")
    }
    known = {n for n, _ in series}
    files = textfile_names(textfile_dir) if textfile_dir.is_dir() else {}
    textfile_of = {n: f for f, names in files.items() for n in names}
    writers = repo_textfile_writers()

    read_by: dict[str, set[str]] = {}
    candidates = known | {n.name for n in read_names(old_text)}
    for configs in scrape_jobs().values():
        candidates |= kept_names(configs)
    for rd in static_readers() + script_readers(candidates):
        for n in rd.names - SYNTHETIC - recorded_names():
            read_by.setdefault(n, set()).add(rd.id)

    def source_of(name: str, job: str) -> str:
        return textfile_of.get(name, job) if job == TEXTFILE_JOB else job

    kept: dict[str, dict[str, int]] = {}
    for (n, job), c in series.items():
        if job:
            kept.setdefault(source_of(n, job), {})[n] = c
    # read but not in Prometheus (a conditional gauge, or a target down right now) ->
    # the textfile that writes it, else the source the last census gave it
    old_source = {r.name: r.source for r in read_names(old_text)}
    absent = {
        n: owner_textfile(n, writers) or old_source.get(n, "(none)")
        for n in read_by
        if n not in known
    }

    old = read_sources(old_text)

    def row_for(src: str, kind: str, exposed: int) -> list[str]:
        names = kept.get(src, {})
        read_names = [n for n in names if n in read_by]
        read = sum(names[n] for n in read_names)
        read += sum(c for n, c in names.items() if n in SYNTHETIC)
        refs = {rid for n in read_names for rid in read_by[n]}
        refs |= {rid for n, s in absent.items() if s == src for rid in read_by[n]}
        refs = sorted(refs)
        if kind == "exporter":
            refs = ["alert:target-down"] + [r for r in refs if r != "alert:target-down"]
        prev = old.get(src)
        return [
            f"`{src}`",
            kind,
            str(exposed),
            str(sum(names.values())),
            str(read),
            _cite(refs),
            prev.verdict if prev else "?",
            prev.why if prev else "",
        ]

    jobs = scrape_jobs()
    textfile_lines = sum(sum(c.values()) for c in files.values())
    srows = []
    for job in jobs:
        exposed = exposed_by_job.get(job, 0) + len(SYNTHETIC & set(kept.get(job, {})))
        if job == TEXTFILE_JOB:
            exposed -= textfile_lines
        srows.append(row_for(job, "exporter", exposed))
    for f in sorted(set(files) | set(writers)):
        kind = "textfile" if f in writers else "textfile (external)"
        srows.append(row_for(f, kind, sum(files.get(f, {}).values())))
    present = {_id(r[0]) for r in srows}
    for src, prev in old.items():  # a dropped source keeps its row as the record
        if src not in present and prev.verdict == "drop":
            srows.append([f"`{src}`", *list(vars(prev).values())[1:]])

    nrows = []
    for (n, job), c in sorted(series.items()):
        if n in read_by and job:
            src = source_of(n, job)
            nrows.append([f"`{n}`", f"`{src}`", str(c), _cite(sorted(read_by[n]))])
    for n, src in sorted(absent.items()):
        nrows.append([f"`{n}`", f"`{src}`", "0", _cite(sorted(read_by[n]))])

    # panels: the alerts that read a metric the panel shows, plus hand-kept pointers
    alerts = alert_readers()
    old_panels = read_panels(old_text)
    prows = []
    for p in panels():
        refs = sorted(a.id for a in alerts if a.names & p.names)
        prev = old_panels.get(p.id)
        if prev:
            refs += [r for r in _refs(prev.pointed) if not r.startswith("alert:")]
        reads = _cite(sorted(p.names)) or "(alert list)"
        prows.append([f"`{p.id}`", p.dashboard, p.title, reads, _cite(refs)])

    # dashboards: opens from the Loki stream, the rule and reason kept by hand
    now = dt.datetime.now(dt.timezone.utc)
    counts, since, before = dashboard_opens(loki, base, now.timestamp())
    old_dash = read_dashboards(old_text)
    drows = []
    for uid, title in dashboards().items():
        prev = old_dash.get(uid)
        drows.append(
            [
                f"`{uid}`",
                title,
                str(counts.get(uid, 0)),
                prev.rule if prev else "?",
                prev.why if prev else "",
            ]
        )

    total = sum(series.values())
    text = old_text
    for name, rows in (
        ("sources", srows),
        ("names", nrows),
        ("panels", prows),
        ("dashboards", drows),
    ):
        text = replace_section(text, name, render(name, rows))
    day = dt.datetime.fromtimestamp(since, dt.timezone.utc).date().isoformat()
    stamp = (
        f"Generated {now.date().isoformat()}: {total} series in Prometheus. Dashboard "
        f"opens in the last 30 days are counted per dashboard from {day}; {before} "
        + ("open before then is" if before == 1 else "opens before then are")
        + " not attributed to one."
    )
    return STAMP.sub(stamp, text)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--prometheus", default="http://127.0.0.1:9090")
    ap.add_argument("--loki", default="http://127.0.0.1:3100")
    ap.add_argument(
        "--textfile-dir", type=Path, default=Path("/var/lib/node_exporter/textfile")
    )
    ap.add_argument("--census", type=Path, default=CENSUS)
    args = ap.parse_args(argv)
    text = args.census.read_text() if args.census.exists() else ""

    if args.live:
        new = live(args.prometheus, args.textfile_dir, text, args.loki)
        if args.write:
            args.census.write_text(new)
        else:
            sys.stdout.write(new)
        return 0

    errors = lint(text)
    for e in errors:
        print(f"metrics-census: {e}", file=sys.stderr)
    if errors:
        print(
            "metrics-census: fix the row in docs/metrics-census.md (see its header) "
            "or the reader",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
