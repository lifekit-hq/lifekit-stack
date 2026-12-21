#!/usr/bin/env python3
"""Verdict for the deploy's secrets audit: `openclaw secrets audit --allow-exec --json` on stdin.

Prints one line per finding, marked `accepted` or `NOT ACCEPTED`, and exits 0
only when every finding is one of ACCEPTED below; scripts/deploy-openclaw.sh
turns exit 1 into fail_later. Exit 2: stdin holds no audit report.

The audit itself exits 0 on plaintext findings, so while the deploy only ran it
as a report a removed plaintext profile could come back unseen: anthropic:default
was removed from the agent stores on 2026-09-30, was back by 2026-10-22, and
two more copies (claude-cli:default, anthropic:cli-default) joined it by
2026-12-16 (docs/secrets-runbook.md "Gate"). ACCEPTED is that section's list of
what remains; a finding off it fails the deploy, so the list and the box cannot
drift apart again.

A finding is matched on its code, its file relative to OpenClaw's state dir and
either its exact jsonPath or, for an OAuth profile named after its account, its
provider: the account id is personal and stays out of this public repository.
The same account id is masked in the printed lines.
"""

from __future__ import annotations

import json
import re
import sys

STATE_DIR = "/home/node/.openclaw/"

# Each entry: what it matches, then why it stays (shown in the deploy log).
ACCEPTED = (
    {
        "code": "PLAINTEXT_FOUND",
        "file": "state/openclaw.sqlite",
        "jsonPath": "profiles.anthropic:setup-token.token",
        "why": "shared-store setup token; OpenClaw cannot point the shared store at a SecretRef yet (#815)",
    },
    {
        "code": "LEGACY_RESIDUE",
        "file": "state/openclaw.sqlite",
        "provider": "openai",
        "why": "Codex OAuth sign-in's legacy row; OAuth credentials are outside SecretRef migration",
    },
)

# An address in a profile id (openai:<email>); a field suffix after it is masked too.
ADDRESS = re.compile(r"[^\s:\"/]+@[^\s\"/]+")


def mask(text: str) -> str:
    return ADDRESS.sub("<account>", text)


def relative(path: str) -> str:
    return path[len(STATE_DIR) :] if path.startswith(STATE_DIR) else path


def accepted_by(finding: dict) -> dict | None:
    file = relative(str(finding.get("file", "")))
    for entry in ACCEPTED:
        if entry["code"] != finding.get("code") or entry["file"] != file:
            continue
        if "jsonPath" in entry and entry["jsonPath"] != finding.get("jsonPath"):
            continue
        if "provider" in entry and entry["provider"] != finding.get("provider"):
            continue
        return entry
    return None


def read_report(raw: str) -> dict | None:
    decoder = json.JSONDecoder()
    pos = raw.find("{")
    while pos != -1:
        try:
            obj, end = decoder.raw_decode(raw, pos)
        except json.JSONDecodeError:
            pos = raw.find("{", pos + 1)
            continue
        if isinstance(obj, dict) and isinstance(obj.get("findings"), list):
            return obj
        pos = raw.find("{", end)
    return None


def main() -> int:
    report = read_report(sys.stdin.read())
    if report is None:
        print("secrets audit: no audit report on stdin")
        return 2
    rejected = 0
    for finding in report["findings"]:
        entry = accepted_by(finding)
        where = mask(
            f"{relative(str(finding.get('file', '')))}:{finding.get('jsonPath', '')}"
        )
        line = f"- [{finding.get('code')}] {where}"
        if entry:
            print(f"{line} accepted: {entry['why']}")
        else:
            rejected += 1
            print(f"{line} NOT ACCEPTED")
    print(
        f"secrets audit: {len(report['findings'])} finding(s), {rejected} not accepted"
        f" (status {report.get('status')})"
    )
    return 1 if rejected else 0


if __name__ == "__main__":
    sys.exit(main())
