#!/usr/bin/env python3
"""Kit's needs-you ledger: the one writer.

    needs_you.py open --id ID --ask TEXT --option A --option B [--option C ...]
                      --origin main|telegram|a2a:<agent>|subagent
                      [--context URL] [--opened YYYY-MM-DD]
    needs_you.py close --id ID --answer TEXT [--closed YYYY-MM-DD]
    needs_you.py reply [--json OBJECT]
                        one JSON object (the argument, else stdin): opens a
                        mail-reply decision; "followup": true marks a nudge to
                        a thread the owner started
    needs_you.py appointment [--json OBJECT]
                        the same for a calendar-add decision
    needs_you.py answered [--json OBJECT]
                        {"thread_ids": [...]}: closes the open follow-ups
                        whose thread has an answer
    needs_you.py ask-again --id ID
                        puts a decision moved to firstmate's Monday card back
                        in the next digest
    needs_you.py list   the open decisions, as JSON

The ledger is two files in NEEDS_YOU_DIR (default: `needs-you/` in the agent
workspace this skill is installed into): `open.json`, a JSON array of the open
decisions, and `closed.jsonl`, one JSON line per closed decision.

An entry `open` writes carries `opened_at`, the moment it was written (UTC,
YYYY-MM-DDTHH:MM:SSZ): kit-cards' `card.py push` sends another agent's decision
to the owner's Telegram only within an hour of it.

An open entry may carry `asked`, the days (YYYY-MM-DD) a sent digest or a push
listed it, and `moved`, the day the digest filed it for firstmate's Monday card
and stopped listing it. Only `record_digest` (called by kit-cards' `card.py
sent` and `card.py push`) and `ask-again` write them; `close` keeps both on the
closed line.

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

NEEDS_YOU_REFUSALS_EXIT_ZERO=1 makes a refused write print its {ok: false} line
and exit 0. The Lobster digest workflow sets it, so one refused mail does not
stop the rest of the run's mails.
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


def now_utc() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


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
    entry["opened_at"] = now_utc()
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


HEX_RE = re.compile(r"^[0-9a-f]{8,32}$")
ADDR_RE = re.compile(r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


# Local parts of addresses that take no replies, compared with case, dots,
# dashes, underscores and a +tag removed (do-not-reply, Do_Not_Reply, no.reply).
# noreply and donotreply also match inside a longer part (security-noreply).
AUTOMATED_LOCALS = {
    "noreply",
    "donotreply",
    "noreplies",
    "notification",
    "notifications",
    "mailerdaemon",
    "postmaster",
}


def automated_address(address: str) -> bool:
    local = address.rsplit("@", 1)[0].split("+", 1)[0].lower()
    flat = re.sub(r"[._-]", "", local)
    return (
        flat in AUTOMATED_LOCALS
        or flat.startswith("bounce")
        or "noreply" in flat
        or "donotreply" in flat
    )


def _one_line(value, field: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise LedgerError(f"{field} must be a non-empty string")
    return " ".join(value.split())[:limit]


def _read_object(args: argparse.Namespace) -> dict:
    source = "--json" if args.json is not None else "stdin"
    try:
        data = json.loads(sys.stdin.read() if args.json is None else args.json)
    except json.JSONDecodeError as exc:
        raise LedgerError(f"{source} is not valid JSON ({exc.msg})")
    if not isinstance(data, dict):
        raise LedgerError(f"{source} must be one JSON object")
    return data


def _propose_once(entry: dict, op: str) -> dict:
    """Append a mail-derived entry unless its id was ever opened, open or closed.

    The one place that keeps a mail from being proposed twice.
    """
    d = ledger_dir()
    with Locked(d):
        entries = read_open(d / "open.json")
        if any(e.get("id") == entry["id"] for e in entries) or any(
            c.get("id") == entry["id"] for c in closed_lines(d / "closed.jsonl")
        ):
            raise LedgerError(
                f"id '{entry['id']}' was already proposed; nothing was written"
            )
        entries.append(entry)
        write_open(d / "open.json", entries)
        count = len(read_open(d / "open.json"))
    return {"ok": True, "op": op, "id": entry["id"], "open": count, "ledger": str(d)}


def cmd_reply(args: argparse.Namespace) -> dict:
    """Open `reply-<message id>` from one JSON object (--json, else stdin).

    The digest turn builds this from untrusted mail text, so nothing in it
    reaches a shell: the ids and the address are validated here, and the id is
    refused when it was ever opened, open or closed, so a mail is proposed once.
    """
    data = _read_object(args)
    msg = str(data.get("message_id", "")).lower()
    thread = str(data.get("thread_id", "")).lower()
    address = str(data.get("address", ""))
    if not ADDR_RE.match(address):
        raise LedgerError("address must be one email address")
    # Before the id check: a malformed id must not mask the real reason.
    if automated_address(address):
        raise LedgerError(
            f"{address} is an automated sender that takes no replies; "
            "no reply entry was opened, nothing was written"
        )
    if not HEX_RE.match(msg) or not HEX_RE.match(thread):
        raise LedgerError("message_id and thread_id must be hex Gmail ids")
    sender = _one_line(data.get("sender"), "sender", 80)
    subject = _one_line(data.get("subject"), "subject", 120)
    proposed = _one_line(data.get("proposed"), "proposed", 600)
    # A follow-up nudges a thread the owner started: msg is the owner's own sent
    # message and `to` its recipient. The marker lets the main session send to a
    # recipient instead of a sender, and the digest close the entry on an answer.
    followup = " followup=1" if data.get("followup") is True else ""
    return _propose_once(
        {
            "id": f"reply-{msg}",
            # The address goes in the ask for the owner to read; the mail gate's approval names it again at the send.
            "ask": f"Reply to {sender} <{address}> — {subject}? Proposed reply: {proposed}",
            "options": ["Send", "Skip"],
            "origin": "main",
            "context": f"ref: msg={msg} thread={thread} to={address}{followup}",
            "opened": today(),
        },
        "reply",
    )


LOCAL_TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")
# The zone the owner's mail times are read in; the same one the cron prompts use.
APPOINTMENT_TZ = "Europe/Dublin"


def _local_time(value, field: str) -> datetime.datetime:
    text = str(value or "")
    if not LOCAL_TIME_RE.match(text):
        raise LedgerError(f"{field} must be YYYY-MM-DDTHH:MM")
    try:
        return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M")
    except ValueError:
        raise LedgerError(f"{field} is not a real date and time")


def cmd_appointment(args: argparse.Namespace) -> dict:
    """Open `appt-<message id>` from one JSON object (--json, else stdin).

    Like `reply`, built by the digest turn from untrusted mail text, so the
    ids and times are validated here and nothing reaches a shell. The entry
    only asks; the calendar write is Kit's main session after the owner's yes.
    """
    data = _read_object(args)
    msg = str(data.get("message_id", "")).lower()
    if not HEX_RE.match(msg):
        raise LedgerError("message_id must be a hex Gmail id")
    title = _one_line(data.get("title"), "title", 120)
    start = _local_time(data.get("start"), "start")
    end = _local_time(data.get("end"), "end")
    if end <= start or end - start > datetime.timedelta(hours=24):
        raise LedgerError("end must be after start, within 24 hours")
    location = data.get("location")
    place = f", {_one_line(location, 'location', 120)}" if location else ""
    when = f"{start:%a %d %b %Y %H:%M}-{end:%H:%M}"
    if end.date() != start.date():
        when = f"{start:%a %d %b %Y %H:%M} to {end:%a %d %b %H:%M}"
    return _propose_once(
        {
            "id": f"appt-{msg}",
            "ask": f"Add to your calendar: {title}, {when} {APPOINTMENT_TZ}{place}?",
            "options": ["Add", "Skip"],
            "origin": "main",
            "context": (
                f"ref: msg={msg} start={start:%Y-%m-%dT%H:%M} "
                f"end={end:%Y-%m-%dT%H:%M} tz={APPOINTMENT_TZ}"
            ),
            "opened": today(),
        },
        "appointment",
    )


ANSWERED_TEXT = "answered: the thread has a later message"


def _archive(d: Path, entry: dict, answer: str, closed_on: str) -> None:
    """Append the closed line unless this id and opened date is already there.

    The guard is what makes a rerun after a crash between the append and the
    open.json rewrite finish the move without a second line.
    """
    already = any(
        c.get("id") == entry.get("id") and c.get("opened") == entry.get("opened")
        for c in closed_lines(d / "closed.jsonl")
    )
    if not already:
        append_closed(d / "closed.jsonl", dict(entry, answer=answer, closed=closed_on))


def cmd_answered(args: argparse.Namespace) -> dict:
    """Close every open follow-up whose thread has an answer, from {"thread_ids": [...]}.

    The digest turn builds the list from untrusted mail text, so ids are
    matched as plain strings against the entries' own context and a value that
    is not a hex Gmail id is dropped. Only entries marked followup=1 can close
    here: a reply or an appointment entry waits for the owner.
    """
    data = _read_object(args)
    raw = data.get("thread_ids")
    if not isinstance(raw, list):
        raise LedgerError("thread_ids must be a list of hex Gmail thread ids")
    threads = {str(t).lower() for t in raw if HEX_RE.match(str(t).lower())}
    d = ledger_dir()
    closed_ids = []
    with Locked(d):
        entries = read_open(d / "open.json")
        for entry in entries:
            ctx = str(entry.get("context", ""))
            m = re.search(r" thread=([0-9a-f]+) .*followup=1$", ctx)
            if not (m and ctx.startswith("ref: msg=") and m.group(1) in threads):
                continue
            _archive(d, entry, ANSWERED_TEXT, today())
            closed_ids.append(entry["id"])
        if closed_ids:
            write_open(
                d / "open.json", [e for e in entries if e["id"] not in closed_ids]
            )
    return {"ok": True, "op": "answered", "closed": closed_ids, "ledger": str(d)}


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
        _archive(d, entry, args.answer, closed_on)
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


def asked_days(entry: dict) -> list[str]:
    """The days a sent digest listed this entry, oldest first; anything that is
    not a YYYY-MM-DD date is ignored."""
    raw = entry.get("asked")
    if not isinstance(raw, list):
        return []
    return sorted({str(d) for d in raw if DATE_RE.match(str(d))})


def record_digest(
    day: str,
    asked: list[str],
    moved: list[str],
    directory: Path | None = None,
) -> dict:
    """Record a sent digest: `asked` ids were listed on `day`, `moved` ids were
    filed for firstmate's Monday card that day. An id that is no longer open
    (answered between the build and the send) is skipped."""
    if not DATE_RE.match(day):
        raise LedgerError("the digest's day must be YYYY-MM-DD")
    d = directory or ledger_dir()
    asked_ids, moved_ids = set(asked), set(moved)
    with Locked(d):
        entries = read_open(d / "open.json")
        changed = []
        for entry in entries:
            eid = entry.get("id")
            if eid in asked_ids:
                days = sorted({*asked_days(entry), day})
                if entry.get("asked") != days:
                    entry["asked"] = days
                    changed.append(eid)
            if eid in moved_ids and not entry.get("moved"):
                entry["moved"] = day
                changed.append(eid)
        if changed:
            write_open(d / "open.json", entries)
    return {"ok": True, "op": "digest", "changed": sorted(set(changed))}


def cmd_ask_again(args: argparse.Namespace) -> dict:
    """Clear an entry's asked days and its move, so the next digest lists it as
    if it were new, and the digest's own limit moves it again later."""
    d = ledger_dir()
    with Locked(d):
        entries = read_open(d / "open.json")
        entry = next((e for e in entries if e.get("id") == args.id), None)
        if entry is None:
            raise LedgerError(f"id '{args.id}' is not open; nothing was written")
        entry.pop("asked", None)
        entry.pop("moved", None)
        write_open(d / "open.json", entries)
    return {"ok": True, "op": "ask-again", "id": args.id, "ledger": str(d)}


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
    r = sub.add_parser("reply", help="open a mail-reply decision from one JSON object")
    r.add_argument("--json", help="the object; stdin when absent")
    r = sub.add_parser(
        "appointment", help="open a calendar-add decision from one JSON object"
    )
    r.add_argument("--json", help="the object; stdin when absent")
    r = sub.add_parser(
        "answered", help="close the follow-ups whose thread has an answer"
    )
    r.add_argument("--json", help="the object; stdin when absent")
    a = sub.add_parser(
        "ask-again", help="list a moved decision in the next digest once more"
    )
    a.add_argument("--id", required=True)
    sub.add_parser("list", help="print the open decisions as JSON")
    args = p.parse_args(argv)
    try:
        receipt = {
            "open": cmd_open,
            "close": cmd_close,
            "list": cmd_list,
            "reply": cmd_reply,
            "appointment": cmd_appointment,
            "answered": cmd_answered,
            "ask-again": cmd_ask_again,
        }[args.cmd](args)
    except LedgerError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 0 if os.environ.get("NEEDS_YOU_REFUSALS_EXIT_ZERO") == "1" else 1
    print(json.dumps(receipt, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
