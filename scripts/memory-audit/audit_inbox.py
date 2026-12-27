#!/usr/bin/env python3
"""Send the weekly vault audit's judgment items to the Infinitary Inbox.

Run by lifekit-vault-audit-inbox.service as the admin account, started when
lifekit-vault-audit.service succeeds (docs/runbook.md "Weekly vault audit (host
timer)"). It reads the report the audit just wrote, `audits/latest.md`, and sends
one note through kit-relay's `vault-audit` sender when the week has something a
person has to judge, so the first mate starts one memory task that runs the
vault's memory-audit skill on it. A quiet week sends nothing.

A week has something to judge when the report lists new findings, a rotation
item, a stale row or a store with no row in the data-flow drift section, or a
lint finding whose rule is a review one (a page past its review date).

The request id is `va-<report date>`, and the Inbox records a request id once:
a re-run of the same report is a replay, never a second note, so there is at
most one note a week and no state kept here. kit-relay answers 75 when the
Infinitary app is closed or its Inbox is off; this script then exits 75, which
the unit retries, and any other failure exits 1.

--dry-run prints the request id and the note and sends nothing (the rehearsal
on a copy of the vault in the runbook). Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

RELAY = "/usr/local/libexec/kit-relay"
RELAY_TIMEOUT_S = 60
TRY_LATER = 75
DATE = re.compile(r"^# Vault audit - (\d{4}-\d{2}-\d{2})\s*$", re.M)
NEW = re.compile(r"^- new findings: (\d+)\s*$", re.M)
DRIFT = re.compile(r"^### (Stores with no row|Stale rows) \((\d+)\)\s*$", re.M)
ROTATION_ITEM = re.compile(r"^- \[[a-z-]+\] ", re.M)


def section(report: str, heading: str) -> str:
    """The text under `## <heading>...` up to the next `## `."""
    match = re.search(
        rf"^## {re.escape(heading)}.*?$(.*?)(?=^## |\Z)", report, re.M | re.S
    )
    return match.group(1) if match else ""


def judgment_items(vault: Path) -> tuple[str, list[str]]:
    """(report date, the phrases that say what is waiting; empty on a quiet week)."""
    report = (vault / "audits" / "latest.md").read_text(encoding="utf-8")
    date = DATE.search(report)
    if not date:
        raise ValueError("audits/latest.md has no '# Vault audit - <date>' heading")
    items = []
    new = NEW.search(report)
    if new and int(new.group(1)) > 0:
        items.append(f"{new.group(1)} new finding(s)")
    rotation = len(ROTATION_ITEM.findall(section(report, "Rotation")))
    if rotation:
        items.append(f"{rotation} rotation item(s)")
    for what, count in DRIFT.findall(section(report, "Data flow drift")):
        if int(count):
            items.append(f"data flow drift: {count} {what.lower()}")
    try:
        findings = json.loads((vault / "audits" / "findings.json").read_text())[
            "findings"
        ]
    except (OSError, ValueError, KeyError):
        findings = []
    overdue = sum(1 for f in findings if "review" in str(f.get("rule", "")))
    if overdue:
        items.append(f"{overdue} page(s) past their review date")
    return date.group(1), items


def note(date: str, items: list[str]) -> tuple[str, str]:
    rid = f"va-{date}"
    body = (
        f"The weekly vault audit of {date} has items to judge: {', '.join(items)}.\n"
        "Start one memory task that runs the vault's memory-audit skill on "
        "audits/latest.md in the memory vault, and settles each item.\n"
        "Report: audits/latest.md in the vault (dsdevq/memory).\n"
    )
    return rid, body


def send(relay: str, rid: str, body: str) -> int:
    env = {
        "HOME": os.environ["HOME"],
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "SSH_ORIGINAL_COMMAND": f"note {rid}",
    }
    proc = subprocess.run(
        [relay, "vault-audit"],
        input=body.encode(),
        env=env,
        stdout=subprocess.DEVNULL,
        timeout=RELAY_TIMEOUT_S,
        check=False,
    )
    return proc.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--vault",
        type=Path,
        default=Path(os.environ.get("MEMORY_VAULT", "/srv/memory")),
    )
    parser.add_argument("--relay", default=RELAY)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        date, items = judgment_items(args.vault)
    except (OSError, ValueError) as err:
        print(f"vault audit inbox: cannot read the report: {err}", file=sys.stderr)
        return 1
    if not items:
        print(f"quiet week ({date}): nothing sent")
        return 0
    rid, body = note(date, items)
    if args.dry_run:
        print(f"dry run, nothing sent\nrequest id: {rid}\n---\n{body}", end="")
        return 0
    status = send(args.relay, rid, body)
    if status == 0:
        print(f"in the Inbox: {rid}")
        return 0
    print(f"not sent ({status}): {rid}", file=sys.stderr)
    return TRY_LATER if status == TRY_LATER else 1


if __name__ == "__main__":
    sys.exit(main())
