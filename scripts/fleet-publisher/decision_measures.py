#!/usr/bin/env python3
"""decision-measures - the owner's decision measures, for fleet_status.py.

Prints one JSON object, the status page's `decision_measures` key (contract:
README.md "Decision measures"): the 0017 measures for this week and the last
completed one - calls that reached the owner (and by whom and from where they
came), how often the recommendation was picked, the owner's reversals - and the
target with its date. Read-only: it runs fleet-policy's `register --json`
(fleet-register.v1, its `numbers`; docs/register.md in fleet-policy) once per
week and publishes a fixed set of its counts, never an item, a subject or an
answer. Without `--out` that command writes nothing.

Usage: decision_measures.py

Env: FLEET_POLICY_BIN (the fleet-policy command, default
~/.local/bin/fleet-policy). A week whose read fails is `{"read": false,
"reason": ...}` with no counts; a week no decision record reaches back to is
`read: true, recorded: false` with every count null. Neither is ever a zero.
The helper exits 0 with the object whatever was readable.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

REGISTER_SCHEMA = "fleet-register.v1"
READ_TIMEOUT = 10
# Decision 0017 "Measures" (and 0019): calls reaching the owner, under 10 a week
# by 2026-12-21. Decision text, not host config, so it is code.
TARGET = {
    "measure": "reached_him",
    "under_per_week": 10,
    "by": "2026-12-21",
    "decision": "0017",
}
# This week is the running ISO week (`--week current`, so far); last week is
# fleet-policy's default, the last completed one.
WEEKS = (("this_week", ["--week", "current"]), ("last_week", []))
COUNTS = ("reached_him", "answered", "picked_recommendation", "reversals")
BREAKDOWNS = ("reached_him_by_actor", "reached_him_by_home")
KEY_MAX = 64
WEEK_RE = re.compile(r"^\d{4}-W\d{2}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def count(value: Any) -> int | None:
    return (
        value
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0
        else None
    )


def breakdown(value: Any) -> dict[str, int] | None:
    """{origin: calls}, or None when the source gave no such object."""
    if not isinstance(value, dict):
        return None
    return {
        " ".join(str(k).split())[:KEY_MAX]: n
        for k, v in sorted(value.items())
        if (n := count(v)) is not None
    }


def rate(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if 0 <= value <= 1 else None


def week_of(doc: Any) -> dict[str, Any]:
    """One week's published measures from a fleet-register.v1 document."""
    numbers = doc.get("numbers") if isinstance(doc, dict) else None
    if (
        not isinstance(doc, dict)
        or doc.get("schema") != REGISTER_SCHEMA
        or not isinstance(numbers, dict)
        or not WEEK_RE.match(str(numbers.get("week")))
    ):
        return {"read": False, "reason": "fleet-policy register output not understood"}
    # `recorded: false` is fleet-policy's word for a week no record reaches
    # back to: its counts are null already and stay null here.
    recorded = numbers.get("recorded") is True
    week: dict[str, Any] = {
        "read": True,
        "reason": None,
        "week": numbers["week"],
        "from": numbers["from"] if DATE_RE.match(str(numbers.get("from"))) else None,
        "to": numbers["to"] if DATE_RE.match(str(numbers.get("to"))) else None,
        "complete": numbers.get("complete") is True,
        "recorded": recorded,
    }
    for key in COUNTS:
        week[key] = count(numbers.get(key)) if recorded else None
    for key in BREAKDOWNS:
        week[key] = breakdown(numbers.get(key)) if recorded else None
    week["recommendation_pick_rate"] = (
        rate(numbers.get("recommendation_pick_rate")) if recorded else None
    )
    return week


def read_week(binary: str, extra: list[str]) -> dict[str, Any]:
    try:
        out = subprocess.run(
            [binary, "register", "--json", *extra],
            capture_output=True,
            text=True,
            timeout=READ_TIMEOUT,
            check=True,
        ).stdout
        return week_of(json.loads(out))
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError) as exc:
        return {
            "read": False,
            "reason": f"fleet-policy register unreadable ({exc.__class__.__name__})",
        }


def build(binary: str) -> dict[str, Any]:
    weeks = {name: read_week(binary, extra) for name, extra in WEEKS}
    missing = [n for n, w in weeks.items() if not w["read"]]
    return {
        "read": not missing,
        "reason": None if not missing else "unread: " + ", ".join(missing),
        "source": "fleet-policy register --json",
        "target": TARGET,
        **weeks,
    }


def main(argv: list[str]) -> int:
    if argv:
        print(__doc__.splitlines()[0], file=sys.stderr)
        return 2
    binary = os.environ.get("FLEET_POLICY_BIN") or str(
        Path.home() / ".local/bin/fleet-policy"
    )
    json.dump(build(binary), sys.stdout, ensure_ascii=False, separators=(",", ":"))
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
