#!/usr/bin/env python3
"""Kit's needs-you ledger: the one writer.

    needs_you.py open --id ID --ask TEXT --option A --option B [--option C ...]
                      --origin main|telegram|a2a:<agent>|subagent
                      [--context URL] [--opened YYYY-MM-DD]
    needs_you.py close --id ID --answer TEXT [--closed YYYY-MM-DD]
    needs_you.py list   the open decisions, as JSON

The ledger is two files in NEEDS_YOU_DIR (default: `needs-you/` in the agent
workspace this skill is installed into): `open.json`, a JSON array of the open
decisions, and `closed.jsonl`, one JSON line per closed decision. The fleet
publisher reads open.json (scripts/fleet-publisher), so its shape never changes.

Every write holds an exclusive flock on `.lock` in that directory, so two
writers (a main session and a scheduled run) queue instead of overwriting each
other. `open.json` is replaced whole (temp file, fsync, rename), so a reader
never sees half a file. `closed.jsonl` is only ever opened in append mode, one
line per write, and `close` appends before it removes the entry from open.json:
a crash between the two leaves the decision in both files, and running `close`
again finishes the move without a second line. That recovery matches on `id`
and `opened`, so `open` refuses an id already closed with the same `opened`
date. Each write prints a receipt, a
one-line JSON object, read back from the files after the write.
"""

from __future__ import annotations

import argparse
import datetime
import fcntl
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ID_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ORIGIN_RE = re.compile(r"^(main|telegram|subagent|a2a:[a-z0-9][a-z0-9_-]*)$")


def ledger_dir() -> Path:
    env = os.environ.get("NEEDS_YOU_DIR")
    if env:
        return Path(env)
    # <workspace>/skills/needs-you/needs_you.py -> <workspace>/needs-you
    return Path(__file__).resolve().parents[2] / "needs-you"


class LedgerError(Exception):
    pass


def today() -> str:
    return datetime.date.today().isoformat()


def read_open(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text() or "[]")
    except json.JSONDecodeError as exc:
        raise LedgerError(
            f"open.json is not valid JSON ({exc.msg}); fix it by hand, nothing was written"
        )
    if not isinstance(data, list) or not all(isinstance(e, dict) for e in data):
        raise LedgerError(
            "open.json is not a JSON array of entries; nothing was written"
        )
    return data


def write_open(path: Path, entries: list[dict]) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".open-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(entries, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def closed_lines(path: Path) -> list[dict]:
    out = []
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip():
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return out


def append_closed(path: Path, entry: dict) -> None:
    """Append one line. The only way this script touches closed.jsonl."""
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        # A file whose last line lost its newline would glue two entries.
        size = os.fstat(fd).st_size
        if size:
            with open(path, "rb") as rd:
                rd.seek(size - 1)
                if rd.read(1) != b"\n":
                    line = "\n" + line
        os.write(fd, line.encode())
        os.fsync(fd)
    finally:
        os.close(fd)


class Locked:
    def __init__(self, directory: Path):
        self.dir = directory

    def __enter__(self) -> "Locked":
        self.dir.mkdir(parents=True, exist_ok=True)
        self.fh = open(self.dir / ".lock", "a")
        fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc) -> None:
        fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


def cmd_open(args: argparse.Namespace) -> dict:
    if not ID_RE.match(args.id):
        raise LedgerError("--id must be a short kebab slug (a-z, 0-9, dashes)")
    if not args.ask.strip():
        raise LedgerError("--ask must not be empty")
    if not 2 <= len(args.option) <= 4 or not all(o.strip() for o in args.option):
        raise LedgerError("give 2 to 4 non-empty --option labels, recommended first")
    if not ORIGIN_RE.match(args.origin):
        raise LedgerError("--origin must be main, telegram, subagent or a2a:<agent>")
    opened = args.opened or today()
    if not DATE_RE.match(opened):
        raise LedgerError("--opened must be YYYY-MM-DD")
    entry = {
        "id": args.id,
        "ask": args.ask,
        "options": args.option,
        "origin": args.origin,
    }
    if args.context:
        entry["context"] = args.context
    entry["opened"] = opened
    d = ledger_dir()
    with Locked(d):
        entries = read_open(d / "open.json")
        if any(e.get("id") == args.id for e in entries):
            raise LedgerError(f"id '{args.id}' is already open; pick another id")
        if any(
            c.get("id") == args.id and c.get("opened") == opened
            for c in closed_lines(d / "closed.jsonl")
        ):
            raise LedgerError(
                f"id '{args.id}' was already opened and closed on {opened}; pick another id"
            )
        entries.append(entry)
        write_open(d / "open.json", entries)
        count = len(read_open(d / "open.json"))
    return {"ok": True, "op": "open", "id": args.id, "open": count, "ledger": str(d)}


def cmd_close(args: argparse.Namespace) -> dict:
    if not args.answer.strip():
        raise LedgerError("--answer must not be empty")
    closed_on = args.closed or today()
    if not DATE_RE.match(closed_on):
        raise LedgerError("--closed must be YYYY-MM-DD")
    d = ledger_dir()
    with Locked(d):
        entries = read_open(d / "open.json")
        entry = next((e for e in entries if e.get("id") == args.id), None)
        if entry is None:
            raise LedgerError(f"id '{args.id}' is not open; nothing was written")
        done = dict(entry, answer=args.answer, closed=closed_on)
        already = any(
            c.get("id") == args.id and c.get("opened") == entry.get("opened")
            for c in closed_lines(d / "closed.jsonl")
        )
        if not already:
            append_closed(d / "closed.jsonl", done)
        write_open(d / "open.json", [e for e in entries if e is not entry])
        remaining = len(read_open(d / "open.json"))
        total = len(closed_lines(d / "closed.jsonl"))
    return {
        "ok": True,
        "op": "close",
        "id": args.id,
        "open": remaining,
        "closed": total,
        "ledger": str(d),
    }


def cmd_list(_: argparse.Namespace) -> dict:
    d = ledger_dir()
    with Locked(d):
        return {"ok": True, "op": "list", "open": read_open(d / "open.json")}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Kit's needs-you ledger writer")
    sub = p.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("open", help="record an open decision")
    o.add_argument("--id", required=True)
    o.add_argument("--ask", required=True)
    o.add_argument("--option", action="append", default=[])
    o.add_argument("--origin", required=True)
    o.add_argument("--context")
    o.add_argument("--opened")
    c = sub.add_parser("close", help="move a decision to closed.jsonl with its answer")
    c.add_argument("--id", required=True)
    c.add_argument("--answer", required=True)
    c.add_argument("--closed")
    sub.add_parser("list", help="print the open decisions as JSON")
    args = p.parse_args(argv)
    try:
        receipt = {"open": cmd_open, "close": cmd_close, "list": cmd_list}[args.cmd](
            args
        )
    except LedgerError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps(receipt, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
