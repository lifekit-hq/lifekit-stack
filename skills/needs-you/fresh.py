#!/usr/bin/env python3
"""Kit's record of what each card showed, so a card says only what changed.

    fresh.py list     the record, as JSON

The morning brief and the needs-you digest both read and write one file,
`shown.json`, beside the ledger (NEEDS_YOU_DIR, default `needs-you/` in the
agent workspace). Every item has one stable key:

    deadline:<id>@<due>   a deadline of state/deadlines.json
    next:<slug>@<due>     a deadline in the brief's next-7-days list
    mail:<message id>     a mail that needs an action
    line:<hash>           a need-you line of the digest's mail section
    decision:<ledger id>  an open decision of the needs-you ledger

Rules (LIS-496, part fresh-list): an item is shown in full once; again only when
its fingerprint changed, its date is within FRESH_DAYS, or the owner asks (the
cards' Earlier and Show all views list everything). An item a run no longer sees
leaves the record: it is done. An open decision listed on PARK_ASKS cards that
is also PARK_DAYS old is parked: out of the twice-daily card, counted in one
Monday line, never closed or decided here.

Why a script and not OpenClaw's job scratch: scratch_get and scratch_set work on
a managed claude-cli turn (proved on 2026.12.14, docs/runbook.md "Show each item
once"), but scratch is private to one job, and the brief and the digest show the
same decisions in one message; the card scripts also run no tool call.

The record is written only here, under the ledger's own exclusive lock
(needs_you.Locked), replaced whole by a temp file and a rename.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from needs_you import Locked, ledger_dir  # noqa: E402

FRESH_DAYS = 2
PARK_ASKS = 3
PARK_DAYS = 7
FILE = "shown.json"


def fp(*parts: str) -> str:
    """A fingerprint of an item's words: whitespace and case do not change it."""
    text = "\x1f".join(" ".join(str(p).split()).lower() for p in parts)
    return hashlib.sha1(text.encode()).hexdigest()[:12]


def _path(directory: Path) -> Path:
    return directory / FILE


def load(directory: Path | None = None) -> dict:
    directory = directory or ledger_dir()
    try:
        data = json.loads(_path(directory).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        data = {}
    items = data.get("items") if isinstance(data, dict) else None
    return {
        "items": items if isinstance(items, dict) else {},
        "monday": str((data or {}).get("monday") or "")
        if isinstance(data, dict)
        else "",
    }


def _write(directory: Path, rec: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".shown-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(rec, fh, indent=1, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, _path(directory))
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def reason(rec: dict, row: dict, today: str) -> str | None:
    """Why a row is shown in full on this card, or None when it was shown before
    and nothing about it changed. A row is {key, fp, due?}."""
    old = rec["items"].get(row["key"])
    if old is None:
        return "new"
    if old.get("fp") != row["fp"]:
        return "changed"
    due = row.get("due")
    if due:
        try:
            days = (dt.date.fromisoformat(str(due)) - dt.date.fromisoformat(today)).days
        except ValueError:
            return None
        if days <= FRESH_DAYS:
            return "due"
    return None


def select(rows: list[dict], today: str, directory: Path | None = None):
    """Split rows into (shown, held), each in the given order."""
    rec = load(directory)
    shown, held = [], []
    for row in rows:
        (shown if reason(rec, row, today) else held).append(row)
    return shown, held


def first_seen(key: str, directory: Path | None = None) -> str:
    return str(load(directory)["items"].get(key, {}).get("first") or "")


def commit(
    today: str,
    shown: list[dict] | None = None,
    listed: list[str] | None = None,
    present: list[str] | None = None,
    prune: tuple[str, ...] = (),
    monday: bool = False,
    directory: Path | None = None,
) -> None:
    """Record a sent card. `shown` rows were printed in full; `listed` keys
    were on the card in any form (each counts one ask); a key with a `prune`
    prefix that is not in `present` is done and leaves the record."""
    directory = directory or ledger_dir()
    with Locked(directory):
        rec = load(directory)
        items = rec["items"]
        for row in shown or []:
            it = items.setdefault(row["key"], {"first": today, "asks": 0})
            it.update(fp=row["fp"], last=today)
            if row.get("due"):
                it["due"] = row["due"]
            else:
                it.pop("due", None)
        for key in listed or []:
            it = items.setdefault(key, {"first": today, "asks": 0})
            it["asks"] = int(it.get("asks") or 0) + 1
            it["last"] = today
        if present is not None:
            keep = set(present)
            for key in [k for k in items if k.startswith(prune) and k not in keep]:
                del items[key]
        if monday:
            rec["monday"] = today
        _write(directory, rec)


def parked(rows: list[dict], today: str, directory: Path | None = None) -> list[str]:
    """Ids of open ledger rows asked on PARK_ASKS cards and opened PARK_DAYS ago."""
    rec = load(directory)
    cutoff = (dt.date.fromisoformat(today) - dt.timedelta(days=PARK_DAYS)).isoformat()
    out = []
    for r in rows:
        it = rec["items"].get(f"decision:{r['id']}") or {}
        if (
            int(it.get("asks") or 0) >= PARK_ASKS
            and str(r.get("opened") or "9") <= cutoff
        ):
            out.append(str(r["id"]))
    return out


def monday_due(today: str, directory: Path | None = None) -> bool:
    """The Monday line goes once, on the first card of a Monday."""
    return (
        dt.date.fromisoformat(today).weekday() == 0
        and load(directory)["monday"] != today
    )


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args != ["list"]:
        print("usage: fresh.py list", file=sys.stderr)
        return 2
    print(json.dumps(load(), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
