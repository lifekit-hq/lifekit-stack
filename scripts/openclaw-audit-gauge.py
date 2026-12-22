#!/usr/bin/env python3
"""Textfile gauge from OpenClaw's own audits: lifekit_openclaw_audit.prom on stdout.

usage: openclaw-audit-gauge.py SECURITY_JSON SECRETS_JSON

SECURITY_JSON is `openclaw security audit --deep --json`, SECRETS_JSON is
`openclaw secrets audit --allow-exec --json`, both run in the production gateway
(docs/runbook.md "OpenClaw audit gauge"). Exit 2 when either file holds no audit
report, so the section keeps its previous file: an audit that was not read is never
written as clean.

The security audit exits 0 whatever it finds, so the report is read by severity
and check id. Findings accepted with security.audit.suppressions
(compose/openclaw-gateway/platform.patch.json) are already out of its `findings`
list; they are counted from `suppressedFindings`, so a suppression stays visible.
The secrets findings are judged by the deploy's own list of accepted ones,
scripts/openclaw-secrets-audit.py, so the two cannot disagree.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path


def load_secrets_verdict():
    path = Path(__file__).resolve().with_name("openclaw-secrets-audit.py")
    spec = importlib.util.spec_from_file_location("openclaw_secrets_audit", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_report(path: str, key: str) -> dict | None:
    # The CLI may print log lines before its JSON object.
    text = Path(path).read_text()
    for start in [i for i, ch in enumerate(text) if ch == "{"]:
        try:
            obj, _ = json.JSONDecoder().raw_decode(text[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get(key), list):
            return obj
    return None


def label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")[:120]


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    security = read_report(argv[1], "findings")
    store_audit = read_report(argv[2], "findings")
    if security is None or store_audit is None or "summary" not in security:
        print("openclaw-audit-gauge: an audit report is missing", file=sys.stderr)
        return 2
    verdict = load_secrets_verdict()
    critical = [f for f in security["findings"] if f.get("severity") == "critical"]
    suppressed = [
        f
        for f in security.get("suppressedFindings", [])
        if f.get("severity") == "critical"
    ]
    accepted = [f for f in store_audit["findings"] if verdict.accepted_by(f)]
    unaccepted = [f for f in store_audit["findings"] if not verdict.accepted_by(f)]

    out = [
        "# HELP lifekit_openclaw_audit_critical One unsuppressed critical finding of openclaw security audit --deep.",
        "# TYPE lifekit_openclaw_audit_critical gauge",
    ]
    for f in critical:
        out.append(
            f'lifekit_openclaw_audit_critical{{check_id="{label(str(f.get("checkId")))}",'
            f'title="{label(verdict.mask(str(f.get("title", ""))))}"}} 1'
        )
    out += [
        "# HELP lifekit_openclaw_audit_critical_count Unsuppressed critical findings of the deep security audit.",
        "# TYPE lifekit_openclaw_audit_critical_count gauge",
        f"lifekit_openclaw_audit_critical_count {len(critical)}",
        "# HELP lifekit_openclaw_audit_suppressed_critical_count Critical findings accepted with security.audit.suppressions.",
        "# TYPE lifekit_openclaw_audit_suppressed_critical_count gauge",
        f"lifekit_openclaw_audit_suppressed_critical_count {len(suppressed)}",
        "# HELP lifekit_openclaw_audit_secrets_unaccepted_count Secrets audit findings docs/secrets-runbook.md Gate does not accept.",
        "# TYPE lifekit_openclaw_audit_secrets_unaccepted_count gauge",
        f"lifekit_openclaw_audit_secrets_unaccepted_count {len(unaccepted)}",
        "# HELP lifekit_openclaw_audit_secrets_accepted_count Secrets audit findings still accepted, owned by the tasks that clear them.",
        "# TYPE lifekit_openclaw_audit_secrets_accepted_count gauge",
        f"lifekit_openclaw_audit_secrets_accepted_count {len(accepted)}",
        "# HELP lifekit_openclaw_audit_last_run_timestamp_seconds When both audits last ran.",
        "# TYPE lifekit_openclaw_audit_last_run_timestamp_seconds gauge",
        f"lifekit_openclaw_audit_last_run_timestamp_seconds {int(time.time())}",
    ]
    for f in unaccepted:
        where = verdict.mask(
            f"{verdict.relative(str(f.get('file', '')))}:{f.get('jsonPath', '')}"
        )
        print(
            f"openclaw-audit-gauge: not accepted: [{f.get('code')}] {where}",
            file=sys.stderr,
        )
    for f in accepted:
        where = verdict.mask(
            f"{verdict.relative(str(f.get('file', '')))}:{f.get('jsonPath', '')}"
        )
        print(
            f"openclaw-audit-gauge: accepted: [{f.get('code')}] {where}",
            file=sys.stderr,
        )
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
