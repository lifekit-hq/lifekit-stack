#!/usr/bin/env python3
"""Fail when an OpenClaw workspace's AGENTS.md or SOUL.md holds more than rules.

The memory layers (the vault README's "Memory layers") keep rules, profile,
knowledge and state apart. An agent's AGENTS.md and SOUL.md are the rules layer,
so each must be under LIMIT bytes and carry no date, no state word and no
personal identifier. Any email address is one. The others are read from the
vault's profile page at run time (the words of the owner's name and place, and
the handles), so none is written in this repository.

A file named in ALLOWED_OVERSIZE only warns while it is still over the limit.

It reads only. It prints one line per violation with the file, the line and the
kind, and never the matched date or identifier: the deploy log is public.
Without a readable profile page or without any workspace file it fails, rather
than pass a check it could not run.

Env overrides (tests): LIFEKIT_AGENTS_DIR (default /srv/openclaw/config/agents),
LIFEKIT_LIFE_DIR (the vault, default /srv/memory).
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

FILES = ("AGENTS.md", "SOUL.md")
LIMIT = 8192  # bytes; a file must be under it
# agent/FILE whose violations only warn while the file is still LIMIT or more.
ALLOWED_OVERSIZE = {
    # Ledger's AGENTS.md is composed from finance-sentry. Remove this entry once
    # https://github.com/lifekit-hq/finance-sentry/issues/1609 (cut Ledger's
    # AGENTS.md) is merged and the ledger-persona PIN is bumped past it.
    "finance/AGENTS.md",
}
MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
DATE = re.compile(
    rf"\b(?:19|20)\d\d-\d\d(?:-\d\d)?\b"
    rf"|\b\d{{1,2}}(?:st|nd|rd|th)? {MONTH}\b"
    rf"|\b{MONTH} (?:\d{{1,2}}(?:st|nd|rd|th)?|(?:19|20)\d\d)\b"
)
STATE_WORD = re.compile(
    r"\b(?:retired|revived|deprecated|decommissioned|currently|temporarily|"
    r"as of|for now|no longer|at the moment)\b",
    re.IGNORECASE,
)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def identifiers(profile: str) -> set[str]:
    """What names the owner on the profile page."""
    found: set[str] = set()
    for line in profile.splitlines():
        label, _, value = line.partition(":**")
        if label.endswith("**Name"):
            found.update(re.findall(r"[^\W\d_]{3,}", value))
        elif label.endswith("**Place and time"):
            # City and country; what follows the first ";" is the timezone.
            found.update(re.findall(r"\b[A-Z][^\W\d_]{2,}", value.split(";")[0]))
        elif label.endswith("**Handles"):
            found.update(re.findall(r"`([^`]+)`", value))
    return found


def violations(text: str, personal: re.Pattern[str]) -> list[str]:
    size = len(text.encode())
    found = [f"size {size} bytes, must be under {LIMIT}"] if size >= LIMIT else []
    for number, line in enumerate(text.splitlines(), 1):
        if DATE.search(line):
            found.append(f"line {number}: date")
        if personal.search(line) or EMAIL.search(line):
            found.append(f"line {number}: personal identifier")
        if word := STATE_WORD.search(line):
            found.append(f'line {number}: state word "{word.group(0).lower()}"')
    return found


def main() -> int:
    agents = Path(os.environ.get("LIFEKIT_AGENTS_DIR", "/srv/openclaw/config/agents"))
    profile = (
        Path(os.environ.get("LIFEKIT_LIFE_DIR", "/srv/memory")) / "domains/profile.md"
    )
    try:
        names = identifiers(profile.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as err:
        print(f"persona layers: cannot read {profile}: {err}", file=sys.stderr)
        return 1
    if not names:
        print(f"persona layers: {profile} names no one", file=sys.stderr)
        return 1
    personal = re.compile(
        r"(?<![^\W_])(?:" + "|".join(map(re.escape, sorted(names))) + r")(?![^\W_])",
        re.IGNORECASE,
    )
    paths = sorted(p for name in FILES for p in agents.glob(f"*/workspace/{name}"))
    if not paths:
        print(f"persona layers: no workspace file under {agents}", file=sys.stderr)
        return 1
    failed = warned = 0
    for path in paths:
        label = f"{path.parent.parent.name}/{path.name}"
        allowed = False
        try:
            text = path.read_text(encoding="utf-8")
            found = violations(text, personal)
            allowed = label in ALLOWED_OVERSIZE and len(text.encode()) >= LIMIT
        except (OSError, UnicodeDecodeError) as err:
            found = [f"unreadable: {type(err).__name__}"]
        warned += bool(found) and allowed
        failed += bool(found) and not allowed
        mark = "warning (allowlisted): " if allowed else ""
        for violation in found:
            print(f"persona layers: {mark}{label}: {violation}")
    print(
        f"persona layers: {len(paths)} files checked, {failed} with violations, "
        f"{warned} allowlisted with warnings"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
