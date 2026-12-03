#!/usr/bin/env python3
"""alert-inbox - pull firing Grafana alerts into an fm-inbox note, on transitions only.

Why this exists (2026-09-29 monitoring read): every Grafana alert routes to
exactly one Telegram chat on the owner's phone, so nothing reaches an agent.
Grafana's HTTP API needs admin credentials this account cannot read and must
not use. Prometheus's query API (http://127.0.0.1:9090, loopback-bound,
unauthenticated) already scrapes Grafana's own alerting metrics, but those
are counts only (`grafana_alerting_alerts{state=...}` has no rule name -
confirmed live, 2026-09-29). So this evaluates the provisioned rules' own
PromQL directly against Prometheus, rather than hand-copying thresholds into
a second place they can drift from rules.yml.

Every rule in rules.yml has the same shape (checked, 2026-09-29, all 20
current rules): refId A is a raw instant PromQL query on the `prometheus`
datasource, refId B reduces it with `last`/`dropNN`, refId C is a single
`lt`/`gt` threshold against one param. This script reproduces exactly that:
query A, drop non-numeric samples, apply the rule's own threshold - it does
not reimplement Grafana's wider expression language (math, multi-step
reduce, classic conditions), so a future rule that uses those will be
skipped with a warning rather than silently misjudged.

The rules in rules-agent-mail.yml have the same shape with a LogQL metric
query on the `loki` datasource; Loki's loopback query API
(http://127.0.0.1:3100/loki/api/v1/query) answers an instant query in the
same vector form as Prometheus, so those rules take the same path against
Loki. Each backend has its own outage transition; one being unreachable
leaves the other's rules evaluated and its own rules' state untouched.

State entries for rule uids that are no longer in any provisioning file (a
retired rule never reads true again, so it would stay "alerting" forever) are
dropped on each run.

`for` is approximated as wall-clock elapsed since the condition first read
true, using this poller's own state file - coarser than Grafana's continuous
evaluation, quantized to how often this script runs (the documented install
is every 5 minutes), but it reuses the rule's own `for:` duration rather than
inventing a new one.

Retiring (lifekit-stack#827): a rule starting to fire or resolving now
reaches an agent through the ops door (Grafana's webhook contact point, one
`alert` item per fingerprint in the fleet store, docs/runbook.md "Ops door"),
so this poller no longer notes them - the same alert would arrive twice. It
still tracks state, and still notes a backend outage (a Prometheus connection
failure is its own transition, "prometheus-unreachable" starting/resolving;
likewise "loki-unreachable", reported once, not every poll), which Grafana
cannot report about itself. `--rule-notes` turns the per-rule notes back on
(`fm-inbox.sh note`, one line per transition). The poller, its timer and the
alert half of the fm-inbox are removed in a follow-up issue.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RULES_FILE = (
    REPO_ROOT / "compose/observability/grafana/provisioning/alerting/rules.yml"
)
DEFAULT_RULES_FILES = (
    DEFAULT_RULES_FILE,
    REPO_ROOT
    / "compose/observability/grafana/provisioning/alerting/rules-agent-mail.yml",
)
DEFAULT_PROMETHEUS_URL = "http://127.0.0.1:9090"
DEFAULT_LOKI_URL = "http://127.0.0.1:3100"
DEFAULT_STATE_FILE = Path.home() / ".local/state/lifekit-alert-inbox/state.json"
OUTAGE_UID = "prometheus-unreachable"
# datasourceUid in a rule's query -> (backend label, state key of its outage entry)
BACKENDS = {
    "prometheus": ("Prometheus", "outage"),
    "loki": ("Loki", "outage_loki"),
}

STATE_NORMAL = "normal"
STATE_PENDING = "pending"
STATE_ALERTING = "alerting"


class Rule:
    def __init__(
        self,
        uid: str,
        title: str,
        severity: str,
        expr: str,
        evaluator_type: str,
        evaluator_param: float,
        for_seconds: float,
        no_data_state: str,
        datasource: str = "prometheus",
    ) -> None:
        self.uid = uid
        self.title = title
        self.severity = severity
        self.expr = expr
        self.evaluator_type = evaluator_type
        self.evaluator_param = evaluator_param
        self.for_seconds = for_seconds
        self.no_data_state = no_data_state
        self.datasource = datasource


_FOR_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration(text: str) -> float:
    """Parse a Grafana-style duration like '5m' or '0s' into seconds."""
    text = text.strip()
    if not text:
        return 0.0
    unit = text[-1]
    if unit not in _FOR_UNITS:
        raise ValueError(f"unrecognized duration unit in {text!r}")
    return float(text[:-1]) * _FOR_UNITS[unit]


def parse_rules(doc: dict[str, Any]) -> tuple[list[Rule], list[str]]:
    """Parse the standard-shape rules out of a rules.yml document.

    Returns (rules, warnings) - a rule using a data-flow this script does not
    model (anything other than one PromQL/LogQL query -> reduce last/dropNN ->
    single lt/gt threshold) is skipped and named in warnings, never guessed at.
    """
    rules: list[Rule] = []
    warnings: list[str] = []
    for group in doc.get("groups", []):
        for rule in group.get("rules", []):
            uid = rule.get("uid", "<unknown>")
            if rule.get("isPaused"):
                continue
            try:
                by_ref = {d["refId"]: d for d in rule["data"]}
                cond_ref = rule["condition"]
                cond = by_ref[cond_ref]
                cond_model = cond["model"]
                if cond_model.get("type") != "threshold":
                    raise ValueError("condition is not a threshold expression")
                (evaluator,) = cond_model["conditions"]
                ev = evaluator["evaluator"]
                if ev["type"] not in ("lt", "gt"):
                    raise ValueError(f"unsupported evaluator type {ev['type']!r}")
                (param,) = ev["params"]
                reduce_ref = cond_model["expression"]
                reduce_d = by_ref[reduce_ref]
                reduce_model = reduce_d["model"]
                if reduce_model.get("type") != "reduce":
                    raise ValueError("threshold does not feed from a reduce step")
                if reduce_model.get("reducer") != "last":
                    raise ValueError(
                        f"unsupported reducer {reduce_model.get('reducer')!r}"
                    )
                query_ref = reduce_model["expression"]
                query_d = by_ref[query_ref]
                datasource = query_d.get("datasourceUid")
                if datasource not in BACKENDS:
                    raise ValueError(
                        "reduce does not feed from a prometheus or loki query"
                    )
                expr = query_d["model"]["expr"]
                for_seconds = parse_duration(str(rule.get("for", "0s")))
            except (KeyError, ValueError) as exc:
                warnings.append(f"{uid}: cannot evaluate ({exc})")
                continue
            rules.append(
                Rule(
                    uid=uid,
                    title=rule.get("title", uid),
                    severity=rule.get("labels", {}).get("severity", "unknown"),
                    expr=expr,
                    evaluator_type=ev["type"],
                    evaluator_param=float(param),
                    for_seconds=for_seconds,
                    no_data_state=rule.get("noDataState", "OK"),
                    datasource=datasource,
                )
            )
    return rules, warnings


def provisioned_uids(doc: dict[str, Any]) -> set[str]:
    """Every rule uid in a rules document, parseable or not."""
    return {
        rule["uid"]
        for group in doc.get("groups", [])
        for rule in group.get("rules", [])
        if "uid" in rule
    }


def evaluate_condition(value: float, evaluator_type: str, param: float) -> bool:
    if evaluator_type == "lt":
        return value < param
    if evaluator_type == "gt":
        return value > param
    raise ValueError(f"unsupported evaluator type {evaluator_type!r}")


def series_fingerprint(metric: dict[str, str]) -> str:
    labels = {k: v for k, v in metric.items() if k != "__name__"}
    return json.dumps(labels, sort_keys=True)


class PrometheusError(Exception):
    pass


def _instant_query(base_url: str, path: str, expr: str, timeout: float) -> list[dict]:
    url = f"{base_url}{path}?{urllib.parse.urlencode({'query': expr})}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            payload = json.load(response)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise PrometheusError(str(exc)) from exc
    if payload.get("status") != "success":
        raise PrometheusError(payload.get("error", "query did not succeed"))
    return payload.get("data", {}).get("result", [])


def query_instant(prometheus_url: str, expr: str, timeout: float = 10.0) -> list[dict]:
    return _instant_query(prometheus_url, "/api/v1/query", expr, timeout)


def query_loki_instant(loki_url: str, expr: str, timeout: float = 10.0) -> list[dict]:
    return _instant_query(loki_url, "/loki/api/v1/query", expr, timeout)


def load_state(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True))
    tmp.replace(path)


def advance_state(
    entry: dict[str, Any] | None, condition_true: bool, now: float, for_seconds: float
) -> tuple[dict[str, Any] | None, str | None]:
    """Advance one series' state machine by one poll.

    Returns (new_entry, transition) where transition is "start", "resolve",
    or None. new_entry of None means "drop this series from the state file"
    (it is back to normal and was never reported firing).
    """
    state = (entry or {}).get("state", STATE_NORMAL)
    since = (entry or {}).get("since", now)

    if condition_true:
        if state == STATE_NORMAL:
            since = now
            if now - since >= for_seconds:
                return {"state": STATE_ALERTING, "since": since}, "start"
            return {"state": STATE_PENDING, "since": since}, None
        if state == STATE_PENDING:
            if now - since >= for_seconds:
                return {"state": STATE_ALERTING, "since": since}, "start"
            return {"state": STATE_PENDING, "since": since}, None
        return {"state": STATE_ALERTING, "since": since}, None

    if state == STATE_ALERTING:
        return None, "resolve"
    return None, None


def format_started(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(epoch))


def notify(fm_inbox_bin: str, fm_home: str | None, text: str, dry_run: bool) -> None:
    if dry_run:
        print(f"[dry-run] would notify: {text}")
        return
    env = dict(os.environ)
    if fm_home:
        env["FM_HOME"] = fm_home
    subprocess.run([fm_inbox_bin, "note", "--", text], check=True, env=env)


def notify_resolved(
    fm_inbox_bin: str, fm_home: str | None, rule: "Rule", text: str, dry_run: bool
) -> None:
    # A warning clearing needs no one: its firing note was the signal, and every
    # note wakes firstmate. Other severities still say when they are over.
    if rule.severity == "warning":
        return
    notify(fm_inbox_bin, fm_home, text, dry_run)


def poll(
    rules_files: Sequence[Path],
    prometheus_url: str,
    state_file: Path,
    fm_inbox_bin: str,
    fm_home: str | None,
    dry_run: bool,
    now: float | None = None,
    loki_url: str = DEFAULT_LOKI_URL,
    rule_notes: bool = False,
) -> int:
    """One poll. `rule_notes` is off by default: a rule starting to fire or
    resolving reaches an agent through the ops door (Grafana's webhook, one
    `alert` item per fingerprint, docs/runbook.md "Ops door"), so a note from
    here would be the same alert twice. The state machine still runs, so
    turning it back on (`--rule-notes`) does not replay what already fired. A
    backend outage is not a rule and stays a note."""
    import yaml

    now = time.time() if now is None else now
    state = load_state(state_file)
    rules_state: dict[str, dict] = state.setdefault("rules", {})

    rules: list[Rule] = []
    known_uids: set[str] = set()
    for rules_file in rules_files:
        doc = yaml.safe_load(rules_file.read_text())
        file_rules, warnings = parse_rules(doc)
        rules.extend(file_rules)
        known_uids |= provisioned_uids(doc)
        for warning in warnings:
            print(f"alert-inbox: skipping {warning}", file=sys.stderr)

    # A rule retired from the provisioning files never reads true again, so its
    # "alerting" entry would never resolve. Skipped for an empty rule set: that
    # is a broken read of the files, not a retirement of every rule.
    if known_uids:
        for uid in [u for u in rules_state if u not in known_uids]:
            print(f"alert-inbox: dropping state of retired rule {uid}", file=sys.stderr)
            del rules_state[uid]

    def rule_firing(text: str) -> None:
        if rule_notes:
            notify(fm_inbox_bin, fm_home, text, dry_run)

    def rule_resolved(rule: Rule, text: str) -> None:
        if rule_notes:
            notify_resolved(fm_inbox_bin, fm_home, rule, text, dry_run)

    urls = {"prometheus": prometheus_url, "loki": loki_url}
    queries = {"prometheus": query_instant, "loki": query_loki_instant}
    results_by_uid: dict[str, list[dict]] = {}
    failed: dict[str, PrometheusError] = {}
    for rule in rules:
        if rule.datasource in failed:
            continue
        try:
            results_by_uid[rule.uid] = queries[rule.datasource](
                urls[rule.datasource], rule.expr
            )
        except PrometheusError as exc:
            failed[rule.datasource] = exc

    # A backend that cannot be reached is its own transition, reported once; its
    # rules keep their state for the next poll rather than reading as resolved.
    for datasource, (label, outage_key) in BACKENDS.items():
        outage_state: dict | None = state.get(outage_key)
        if datasource in failed:
            new_entry, transition = advance_state(outage_state, True, now, 0.0)
            state[outage_key] = new_entry
            if transition == "start":
                notify(
                    fm_inbox_bin,
                    fm_home,
                    f"alert-inbox: cannot reach {label} at {urls[datasource]}"
                    f" since {format_started(now)}: {failed[datasource]}",
                    dry_run,
                )
        elif outage_state is not None:
            new_entry, transition = advance_state(outage_state, False, now, 0.0)
            state[outage_key] = new_entry
            if transition == "resolve":
                notify(
                    fm_inbox_bin,
                    fm_home,
                    f"alert-inbox: {label} is reachable again",
                    dry_run,
                )

    for rule in rules:
        if rule.datasource in failed:
            continue
        rule_state: dict[str, dict] = rules_state.setdefault(rule.uid, {})
        results = results_by_uid[rule.uid]
        seen_fingerprints: set[str] = set()

        for series in results:
            try:
                value = float(series["value"][1])
            except (KeyError, IndexError, ValueError, TypeError):
                continue
            fp = series_fingerprint(series.get("metric", {}))
            seen_fingerprints.add(fp)
            condition_true = evaluate_condition(
                value, rule.evaluator_type, rule.evaluator_param
            )
            new_entry, transition = advance_state(
                rule_state.get(fp), condition_true, now, rule.for_seconds
            )
            if new_entry is None:
                rule_state.pop(fp, None)
            else:
                rule_state[fp] = new_entry
            if transition:
                labels = {
                    k: v for k, v in series.get("metric", {}).items() if k != "__name__"
                }
                label_text = ", ".join(f"{k}={v}" for k, v in sorted(labels.items()))
                if transition == "start":
                    rule_firing(
                        f"alert firing: {rule.title} [{rule.severity}]"
                        f" ({label_text}) since {format_started(new_entry['since'])}"
                    )
                else:
                    rule_resolved(
                        rule,
                        f"alert resolved: {rule.title} [{rule.severity}]"
                        f" ({label_text})",
                    )

        if not results and rule.no_data_state == "Alerting":
            fp = "__no_data__"
            new_entry, transition = advance_state(
                rule_state.get(fp), True, now, rule.for_seconds
            )
            rule_state[fp] = new_entry
            if transition == "start":
                rule_firing(
                    f"alert firing: {rule.title} [{rule.severity}]"
                    f" (no data) since {format_started(new_entry['since'])}"
                )
        else:
            for fp in list(rule_state.keys()):
                if fp == "__no_data__" and results and rule.no_data_state == "Alerting":
                    entry = rule_state[fp]
                    new_entry, transition = advance_state(entry, False, now, 0.0)
                    if new_entry is None:
                        rule_state.pop(fp, None)
                    if transition == "resolve":
                        rule_resolved(
                            rule,
                            f"alert resolved: {rule.title} [{rule.severity}] (no data)",
                        )
                elif fp not in seen_fingerprints and fp != "__no_data__":
                    entry = rule_state[fp]
                    new_entry, transition = advance_state(entry, False, now, 0.0)
                    if new_entry is None:
                        rule_state.pop(fp, None)
                    if transition == "resolve":
                        labels = json.loads(fp)
                        label_text = ", ".join(
                            f"{k}={v}" for k, v in sorted(labels.items())
                        )
                        rule_resolved(
                            rule,
                            f"alert resolved: {rule.title} [{rule.severity}]"
                            f" ({label_text})",
                        )

        if not rule_state:
            rules_state.pop(rule.uid, None)

    save_state(state_file, state)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--rules-file",
        type=Path,
        action="append",
        help="rules file to evaluate, repeatable "
        "(default: rules.yml and rules-agent-mail.yml)",
    )
    parser.add_argument("--prometheus-url", default=DEFAULT_PROMETHEUS_URL)
    parser.add_argument(
        "--loki-url",
        default=os.environ.get("ALERT_INBOX_LOKI_URL", DEFAULT_LOKI_URL),
        help="Loki base URL (or set ALERT_INBOX_LOKI_URL); loopback by default",
    )
    parser.add_argument("--state-file", type=Path, default=DEFAULT_STATE_FILE)
    parser.add_argument(
        "--fm-inbox-bin",
        default=os.environ.get("FM_INBOX_BIN", ""),
        help="path to fm-inbox.sh (or set FM_INBOX_BIN); required unless --dry-run",
    )
    parser.add_argument(
        "--fm-home",
        default=os.environ.get("FM_INBOX_HOME"),
        help="FM_HOME to pass to fm-inbox.sh (or set FM_INBOX_HOME); "
        "defaults to fm-inbox.sh's own home",
    )
    parser.add_argument(
        "--rule-notes",
        action="store_true",
        help="also note a rule starting to fire or resolving; off by default, "
        "the ops door carries those (docs/runbook.md 'Ops door')",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print notifications instead of calling fm-inbox.sh",
    )
    args = parser.parse_args(argv)

    if not args.dry_run and not args.fm_inbox_bin:
        parser.error("--fm-inbox-bin (or FM_INBOX_BIN) is required unless --dry-run")

    return poll(
        rules_files=args.rules_file or DEFAULT_RULES_FILES,
        prometheus_url=args.prometheus_url,
        loki_url=args.loki_url,
        state_file=args.state_file,
        fm_inbox_bin=args.fm_inbox_bin,
        fm_home=args.fm_home,
        dry_run=args.dry_run,
        rule_notes=args.rule_notes,
    )


if __name__ == "__main__":
    sys.exit(main())
