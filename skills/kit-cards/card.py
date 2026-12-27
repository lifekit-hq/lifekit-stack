#!/usr/bin/env python3
"""card.py - Kit's brief facts, the needs-you digest card and the message shape check.

  card.py brief [--json '{"mail":[...],"mail_checked":true}'] [--today D]
                                           the morning brief's filtered facts, once per
                                           run: do (today's and overdue deadlines, then
                                           the mail that needs an action; best 3), next
                                           (the next 7 days; 3) and held (what an earlier
                                           brief showed in full, unchanged, not due within
                                           2 days), minus ticked and snoozed ones; it
                                           records what the brief will show (LIS-500)
  card.py check --text '<message>'         the shape faults of any Kit message
  card.py fault '<source>' '<error line>' [--label L]
                                           writes the one-line relay note of a failed
                                           source (secondmate-relay/body.txt)
  card.py intake '<source>' '<error line>' [--card digest] [--label L]
                                           the file_intake arguments of a failed
                                           source, which the run files and leaves
                                           off the message
  card.py digest --json '<facts>' [--hour H]
                                           the needs-you digest card from the ledger
                                           (digest.py)
  card.py sent <chat_id> <message_id> --card digest
                                           saves the sent digest card's message id
  card.py tap 'ny:...'                     applies a digest tap and prints the
                                           editMessage arguments of the redrawn card;
                                           ny:open sends the digest card on request
  card.py redraw                           the digest card as it stands now
  card.py urgent --json '{"lines":[...]}' [--record]
                                           the urgent check's lines not sent before
                                           (digest.py urgent_lines); --record, once
                                           the message has gone, keeps them as shown

Input of `brief`: mail is [{id, text}] (a mail's id is "m-" and its whole Gmail
message id); mail_checked is false only when the Gmail call failed.

`brief` also writes state/brief-do.json, the Do items it printed.

The owner's "done <item>" and "snooze <item>" are Kit's own file edits (SKILL.md):
state/deadlines.json loses a ticked deadline and state/brief-ticked.json keeps the
tick by id and due date for 90 days, a snooze until tomorrow. KIT_WORKSPACE moves
the state for tests.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cardshape  # noqa: E402
import digest  # noqa: E402

HERE = Path(__file__).resolve().parent
SAFE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,36}$")
MAX_DO = 3
MAX_NEXT = 3
TICK_KEEP_DAYS = 90
URGENT_MAX = 3


class _Core:
    """This module's own names for digest.py, read at call time so a module
    loaded by path (the tests do) works the same as the script."""

    def __getattr__(self, name):
        return globals()[name]


CORE = _Core()


def fresh():
    """needs-you/fresh.py, the record of what each card showed, loaded by path
    (the skills are installed side by side, not as a package)."""
    spec = importlib.util.spec_from_file_location(
        "kit_fresh", HERE.parent / "needs-you" / "fresh.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def workspace() -> Path:
    env = os.environ.get("KIT_WORKSPACE")
    return Path(env) if env else HERE.parent.parent


def state_dir() -> Path:
    return workspace() / "state"


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(value, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    tmp.replace(path)


def today_str(arg: str | None = None) -> str:
    if arg:
        return dt.date.fromisoformat(arg).isoformat()
    try:
        from zoneinfo import ZoneInfo

        return dt.datetime.now(ZoneInfo("Europe/Dublin")).date().isoformat()
    except Exception:  # noqa: BLE001 - no tz database: the host's date
        return dt.date.today().isoformat()


def callback_id(raw: str) -> str:
    """A callback-safe id: the item's own id when it is short and plain, else a hash."""
    return (
        raw if SAFE_ID.match(raw) else "h" + hashlib.sha1(raw.encode()).hexdigest()[:12]
    )


def ticked_path() -> Path:
    return state_dir() / "brief-ticked.json"


def tick_key(cid: str, due: str | None) -> str:
    """A deadline is ticked for its due date only, so a recurring one that keeps
    its id comes back next month; a mail has no due date and is ticked by id."""
    return f"{cid}@{due}" if due else cid


def hidden_keys(today: str) -> set[str]:
    """Keys ticked (kept TICK_KEEP_DAYS) plus those snoozed to a day after today."""
    t = read_json(ticked_path(), {})
    ticked = t.get("ticked")
    snoozed = {k for k, until in (t.get("snoozed") or {}).items() if str(until) > today}
    return (set(ticked) if isinstance(ticked, dict) else set()) | snoozed


short = cardshape.short
button = cardshape.button


def pretty_due(due: str) -> str:
    try:
        d = dt.date.fromisoformat(due)
    except ValueError:
        return due
    return f"{d.strftime('%a')} {d.day} {d.strftime('%b')}"


def is_hidden(cid: str, due: str | None, hide: set[str]) -> bool:
    """A tick or snooze Kit wrote with the item's own id or its callback-safe form."""
    return tick_key(cid, due) in hide or tick_key(callback_id(cid), due) in hide


def prune_ticks(today: str) -> None:
    """Drop ticks older than TICK_KEEP_DAYS and snoozes already over; Kit's own
    file edits add them and nothing else removes them."""
    t = read_json(ticked_path(), None)
    if not isinstance(t, dict):
        return
    cutoff = (
        dt.date.fromisoformat(today) - dt.timedelta(days=TICK_KEEP_DAYS)
    ).isoformat()
    ticked = t.get("ticked") if isinstance(t.get("ticked"), dict) else {}
    ticked = {k: d for k, d in ticked.items() if str(d) >= cutoff}
    snoozed = t.get("snoozed") if isinstance(t.get("snoozed"), dict) else {}
    snoozed = {k: u for k, u in snoozed.items() if str(u) >= today}
    if (ticked, snoozed) != (t.get("ticked"), t.get("snoozed")):
        write_json(ticked_path(), {"ticked": ticked, "snoozed": snoozed})


def deadlines(today: str, hide: set[str]) -> dict:
    """state/deadlines.json as the brief's lists: do (due today or overdue) and
    next (the next 7 days), each oldest due first, ticked and snoozed ones left out."""
    items = read_json(state_dir() / "deadlines.json", {}).get("items", [])
    t = dt.date.fromisoformat(today)
    do, nxt = [], []
    for it in items:
        if (
            not isinstance(it, dict)
            or not it.get("due")
            or is_hidden(str(it.get("id")), str(it["due"]), hide)
        ):
            continue
        try:
            due = dt.date.fromisoformat(str(it["due"]))
        except ValueError:
            continue
        days = (due - t).days
        row = {
            "id": str(it["id"]),
            "text": str(it.get("what") or it["id"]),
            "due": str(it["due"]),
        }
        if days <= 0:
            row["overdue"] = days < 0
            do.append(row)
        elif days <= 7:
            nxt.append(row)
    key = lambda r: r["due"]  # noqa: E731
    return {"do": sorted(do, key=key), "next": sorted(nxt, key=key)}


def finish(text: str, rows: list[list[dict]], ledger_words: bool = False) -> dict:
    """ledger_words: the lines are the owner's own decisions and mail words, which
    may say "unavailable"; only the card's fault-line rule is waived for them."""
    presentation = (
        {"blocks": [{"type": "buttons", "buttons": r} for r in rows]} if rows else None
    )
    check = cardshape.message_faults if ledger_words else cardshape.card_faults
    faults = check(text) + cardshape.presentation_faults(presentation)
    if faults:
        print(f"card refused: {'; '.join(faults)}", file=sys.stderr)
        raise SystemExit(2)
    return {"content": text, **({"presentation": presentation} if presentation else {})}


def ny_state() -> dict | None:
    return read_json(digest.ny_path(CORE), None)


def render(state: dict) -> dict:
    return digest.render(CORE, state)


def do_row(it: dict) -> dict:
    """The record's row of a Do item: a mail by its Gmail message id (its words
    are reworded by every run, so only a new mail changes it), a deadline by id
    and due date, whose words and date are the file's own."""
    raw = str(it.get("id", ""))
    if raw.startswith("m-"):
        return {"key": f"mail:{raw[2:]}", "fp": "", "due": None}
    return {
        "key": f"deadline:{raw}@{it.get('due') or ''}",
        "fp": fresh().fp(str(it.get("text", "")), str(it.get("due") or "")),
        "due": it.get("due"),
    }


def next_row(it: dict) -> dict:
    slug = re.sub(r"[^a-z0-9]+", "-", str(it.get("text", "")).lower()).strip("-")
    return {
        "key": f"next:{slug}@{it.get('due') or ''}",
        "fp": fresh().fp(str(it.get("text", "")), str(it.get("due") or "")),
        "due": it.get("due"),
    }


def keep_fresh(items: dict, today: str) -> tuple[dict, dict]:
    """The brief's items less those an earlier brief showed in full and nothing
    changed (fresh.py's rules), and the record to save once the card is sent."""
    mod = fresh()
    out = dict(items)
    held, rows = [], []
    for field, row_of in (("do", do_row), ("next", next_row)):
        both = [(it, row_of(it)) for it in items.get(field) or [] if it.get("text")]
        shown, _ = mod.select([r for _, r in both], today, mod_dir())
        keys = {r["key"] for r in shown}
        out[field] = [it for it, r in both if r["key"] in keys]
        held += [(field, it, r) for it, r in both if r["key"] not in keys]
        rows += [r for _, r in both]
    earlier = [
        {
            "text": str(it["text"]),
            "due": it.get("due"),
            "since": mod.first_seen(r["key"], mod_dir()),
        }
        for _, it, r in held
    ]
    return out, {"earlier": earlier, "present": [r["key"] for r in rows]}


def mod_dir() -> Path:
    return digest.ny_dir(CORE)


def cmd_brief(args) -> int:
    """The brief's facts, filtered once: what the message may print, and the
    record of what it shows. The record is written here, before the send, so a
    brief that never went out still counts as shown."""
    given = json.loads(args.json) if args.json else {}
    today = today_str(args.today)
    mail_checked = given.get("mail_checked") is not False
    prune_ticks(today)
    hide = hidden_keys(today)
    lists = deadlines(today, hide)
    mail = [
        {"id": str(m["id"]), "text": str(m["text"])}
        for m in given.get("mail") or []
        if isinstance(m, dict)
        and m.get("id")
        and m.get("text")
        and not is_hidden(str(m["id"]), None, hide)
    ]
    items, saved = keep_fresh({"do": lists["do"] + mail, "next": lists["next"]}, today)
    # The "mail not checked" line takes one of the Do lines.
    shown_do = items["do"][: MAX_DO - (0 if mail_checked else 1)]
    shown_next = items["next"][:MAX_NEXT]
    # A mail the run did not read (Gmail failed) is not a mail seen done.
    prune = ("deadline:", "next:") + (("mail:",) if mail_checked else ())
    fresh().commit(
        today,
        shown=[do_row(i) for i in shown_do] + [next_row(n) for n in shown_next],
        present=saved["present"],
        prune=prune,
        directory=mod_dir(),
    )
    # What the owner can answer "done" or "snooze" to: Kit's chat turn reads it to
    # find an item's id (a mail's Gmail id is on no Do line).
    write_json(state_dir() / "brief-do.json", {"date": today, "items": shown_do})
    d = dt.date.fromisoformat(today)
    parked = digest.plan(CORE, today)["parked"]
    out = {
        "date": f"{d.strftime('%a')} {d.day} {d.strftime('%b')}",
        "do": shown_do,
        "next": [{**n, "when": pretty_due(n["due"])} for n in shown_next],
        "held": [
            {
                "text": e["text"],
                "due": e.get("due"),
                "since": pretty_due(e["since"]) if e.get("since") else None,
            }
            for e in saved["earlier"]
        ],
        "decisions": len(digest.live(CORE, {"parked": parked})),
    }
    if out["decisions"]:
        out["presentation"] = {
            "blocks": [
                {
                    "type": "buttons",
                    "buttons": [
                        button(f"Decisions ({out['decisions']})", "ny:open"),
                    ],
                }
            ]
        }
    print(json.dumps(out, ensure_ascii=False))
    return 0


def ny_edit(ny: dict, answer: str, **extra) -> dict:
    """The redrawn message of a digest tap."""
    return cardshape.edit_call(ny, digest.render(CORE, ny), answer, **extra)


def cmd_ny_open(today: str) -> int:
    """The owner's tap on the brief's Decisions button: the digest card with
    every open decision in full, to be sent as its own message."""
    d = dt.date.fromisoformat(today)
    plan = digest.plan(CORE, today)
    entries = digest.live(CORE, plan)
    if not entries:
        print(json.dumps({"unchanged": True, "answer": "No decisions are waiting."}))
        return 0
    ny = {
        "date": today,
        "host": "digest",
        "chat_id": None,
        "message_id": None,
        "facts": {"date": f"{d.strftime('%a')} {d.day} {d.strftime('%b')}"},
        "fresh_mail": {"shown": [], "present": None},
        **plan,
        "new_ids": [str(e["id"]) for e in entries][: digest.MAX_NEW],
        "view": "main",
    }
    write_json(digest.ny_path(CORE), ny)
    print(json.dumps({"send": True, **render(ny)}, ensure_ascii=False))
    return 0


def cmd_ny_tap(parts: list[str], today: str) -> int:
    if parts[1] == "open" and len(parts) == 2:
        return cmd_ny_open(today)
    ny = ny_state()
    if not ny or not ny.get("message_id"):
        print("no sent digest card is saved", file=sys.stderr)
        return 1
    if ny.get("date") != today:
        print(
            json.dumps({"stale": True, "answer": "That card is from an earlier day."})
        )
        return 0
    answer, extra = "", {}
    if parts[1] == "all" and len(parts) == 2:
        ny["view"] = "all"
    elif parts[1] == "back" and len(parts) == 2:
        ny["view"] = "main"
    elif len(parts) == 3 and len(parts[2]) == 1:
        cid, pick = parts[1], parts[2]
        entry = next(
            (e for e in digest.ledger(CORE) if callback_id(str(e["id"])) == cid), None
        )
        opts = digest.options(entry) if entry else []
        if not entry:
            answer, ny["view"] = "That decision is already closed.", "main"
        elif pick == "t":
            ny["view"] = f"text:{cid}"
        elif not ("A" <= pick <= "Z") or ord(pick) - 65 >= len(opts):
            print(f"no option {pick} on that decision", file=sys.stderr)
            return 1
        else:
            chosen = opts[ord(pick) - 65]
            kind = digest.confirm_kind(entry, chosen)
            if kind:
                # Nothing closes and nothing sends yet: the owner's Send answers a
                # second prompt that names the address (the mail gate's rule).
                try:
                    ask = digest.confirm_prompt(entry, kind)
                except ValueError as err:
                    print(str(err), file=sys.stderr)
                    return 1
                print(
                    json.dumps(
                        {"ask": ask, "entry": entry["id"], "chosen": chosen},
                        ensure_ascii=False,
                    )
                )
                return 0
            failed = digest.close_entry(CORE, str(entry["id"]), chosen)
            if failed:
                print(failed, file=sys.stderr)
                return 1
            answer, ny["view"] = f"{chosen}: {digest.title(entry, CORE)}", "main"
            # A skipped mail reply or calendar add has nothing to carry out; any other
            # answer goes back to whoever asked (the needs-you skill).
            skipped = chosen.strip().lower() == "skip"
            if not (skipped and str(entry["id"]).startswith(tuple(digest.CONFIRMS))):
                extra = {"act": {"id": entry["id"], "answer": chosen}}
    else:
        print(f"unknown digest tap: {':'.join(parts)[:40]}", file=sys.stderr)
        return 1
    write_json(digest.ny_path(CORE), ny)
    try:
        out = ny_edit(ny, answer, **extra)
    except SystemExit:
        # The entry is closed already: the answer and its act still go out, so a
        # card that cannot be redrawn never loses the owner's decision.
        out = {"redrawn": False, "answer": answer, **extra}
    print(json.dumps(out, ensure_ascii=False))
    return 0


def cmd_redraw(args) -> int:
    ny = ny_state()
    if not ny or not ny.get("message_id"):
        print("no sent digest card is saved", file=sys.stderr)
        return 1
    ny["view"] = "main"
    write_json(digest.ny_path(CORE), ny)
    print(json.dumps(ny_edit(ny, ""), ensure_ascii=False))
    return 0


def cmd_sent(args) -> int:
    ny = ny_state()
    if not ny:
        print("no digest card built", file=sys.stderr)
        return 1
    ny["chat_id"], ny["message_id"] = args.chat_id, args.message_id
    write_json(digest.ny_path(CORE), ny)
    digest.mark_seen(CORE, ny)
    print("saved")
    return 0


def dublin_hour() -> int:
    try:
        from zoneinfo import ZoneInfo

        return dt.datetime.now(ZoneInfo("Europe/Dublin")).hour
    except Exception:  # noqa: BLE001 - no tz database: the host's hour
        return dt.datetime.now().hour


def dublin_hour() -> int:
    try:
        from zoneinfo import ZoneInfo

        return dt.datetime.now(ZoneInfo("Europe/Dublin")).hour
    except Exception:  # noqa: BLE001 - no tz database: the host's hour
        return dt.datetime.now().hour


def cmd_digest(args) -> int:
    facts = json.loads(args.json)
    today = today_str(args.today)
    facts, mail = digest.fresh_mail(CORE, facts, today)
    ny = {
        "date": today,
        "host": "digest",
        "chat_id": None,
        "message_id": None,
        "facts": facts,
        "fresh_mail": mail,
        **digest.plan(CORE, today),
        "view": "main",
    }
    hour = dublin_hour() if args.hour is None else args.hour
    # Nothing to decide in the morning: no message (the brief has no button then).
    if hour < 12 and not digest.live(CORE, ny) and not ny["monday_line"]:
        print(json.dumps({"send": False}))
        return 0
    card = digest.message(CORE, facts)
    write_json(
        digest.ny_path(CORE),
        {"date": today, "chat_id": None, "message_id": None, "fresh_mail": mail},
    )
    print(json.dumps({"send": True, **card}, ensure_ascii=False))
    return 0


def cmd_urgent(args) -> int:
    """The urgent check's lines not sent before, as the one message's text. With
    --record the lines are written to the record, once the message has gone."""
    lines = [str(m) for m in json.loads(args.json).get("lines") or []]
    today = today_str(args.today)
    kept, rows = digest.urgent_lines(CORE, lines, today)
    kept, rows = kept[:URGENT_MAX], rows[:URGENT_MAX]
    if args.record:
        digest.mark_urgent_sent(CORE, rows, today)
    print(
        json.dumps({"send": bool(kept), "content": "\n".join(kept)}, ensure_ascii=False)
    )
    return 0


def cmd_tap(args) -> int:
    value = args.value.strip().removeprefix("callback_data:").strip()
    parts = value.split(":")
    if parts[0] == "ny" and len(parts) >= 2:
        return cmd_ny_tap(parts, today_str(args.today))
    print("not a digest tap", file=sys.stderr)
    return 1


def cmd_fault(args) -> int:
    name = "Needs-you digest" if args.card == "digest" else args.label
    line = " ".join(f"{name}: {args.source} failed: {args.error}".split())[:300]
    body = workspace() / "secondmate-relay" / "body.txt"
    body.parent.mkdir(parents=True, exist_ok=True)
    body.write_text(line + "\n", encoding="utf-8")
    print(line)
    return 0


def cmd_intake(args) -> int:
    """The file_intake call of a failed source (the dev-problems rule): the run
    files it and leaves the line out, so a tool failure never reaches the owner."""
    name = "Needs-you digest" if args.card == "digest" else args.label
    slug = re.sub(r"[^a-z0-9]+", "-", f"{name} {args.source}".lower()).strip("-")
    error = " ".join(args.error.split())[:300]
    print(
        json.dumps(
            {
                "project": "fleet",
                "title": f"{name}: {args.source} failed",
                "body": f"{name} run, {args.source}: {error}",
                "fingerprint": f"kit-{slug}",
            },
            ensure_ascii=False,
        )
    )
    return 0


def cmd_check(args) -> int:
    faults = cardshape.card_faults(args.text)
    for f in faults:
        print(f)
    return 1 if faults else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="card.py")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("brief")
    b.add_argument("--json")
    b.add_argument("--today")
    s = sub.add_parser("sent")
    s.add_argument("chat_id")
    s.add_argument("message_id")
    s.add_argument("--card", choices=["digest"], required=True)
    t = sub.add_parser("tap")
    t.add_argument("value")
    t.add_argument("--today")
    f = sub.add_parser("fault")
    f.add_argument("--card", choices=["brief", "digest"], default="brief")
    f.add_argument("source")
    f.add_argument("error")
    f.add_argument("--label", default="Today brief")
    g = sub.add_parser("digest")
    g.add_argument("--json", required=True)
    g.add_argument("--today")
    g.add_argument("--hour", type=int)
    u = sub.add_parser("urgent")
    u.add_argument("--json", required=True)
    u.add_argument("--today")
    u.add_argument("--record", action="store_true")
    sub.add_parser("redraw")
    i = sub.add_parser("intake")
    i.add_argument("--card", choices=["brief", "digest"], default="brief")
    i.add_argument("--label", default="Today brief")
    i.add_argument("source")
    i.add_argument("error")
    c = sub.add_parser("check")
    c.add_argument("--text", required=True)
    args = p.parse_args(argv)
    return {
        "brief": cmd_brief,
        "sent": cmd_sent,
        "tap": cmd_tap,
        "fault": cmd_fault,
        "intake": cmd_intake,
        "check": cmd_check,
        "digest": cmd_digest,
        "urgent": cmd_urgent,
    }[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
