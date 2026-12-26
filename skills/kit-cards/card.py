#!/usr/bin/env python3
"""card.py - builds, checks and redraws Kit's Telegram cards.

One script owns every card's shape (cardshape.py) and the morning brief's state:

  card.py settings                         the owner's morning_card picks
  card.py deadlines [--today D]            deadlines for the card: do (today and
                                           overdue) and next (the next 7 days),
                                           minus ticked and snoozed ones
  card.py build brief --json '<items>'     the card as message-tool arguments
                                           (content + presentation); saves the
                                           items for the taps; exit 2 names why
                                           the card cannot be built
  card.py sent <chat_id> <message_id>      saves the sent card's message id
  card.py tap '<callback_data>'            applies a brief:* tap and prints the
                                           editMessage arguments of the redrawn card
  card.py check --text '<message>'         the shape faults of any Kit message

Items JSON of `build brief`: {date, gym, floor, calendar:[{time,what,clash}],
do:[{id,text}], next:[{text,due}], watch:[text], plan:[text], gym_lines:[text],
mail_checked, prs}. `do` and `next` come from `deadlines` and the mail Kit reads;
the script caps every section, so the model sends all it found.

State lives in the workspace (state/brief-card.json, state/brief-ticked.json);
KIT_WORKSPACE moves it for tests.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cardshape  # noqa: E402

HERE = Path(__file__).resolve().parent
SAFE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,36}$")
MAX_DO = 3
MAX_NEXT = 3
LABEL_CUT = 22
VIEWS = ("main", "gym", "plan")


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


def settings() -> dict:
    got = read_json(HERE / "settings.json", {}).get("morning_card", {})
    plan = (
        got.get("plan_blocks")
        if got.get("plan_blocks") in ("button", "inline", "off")
        else "button"
    )
    prs = got.get("pr_count") if got.get("pr_count") in ("off", "on") else "off"
    return {"plan_blocks": plan, "pr_count": prs}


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


def card_path() -> Path:
    return state_dir() / "brief-card.json"


def hidden_ids(today: str) -> set[str]:
    """Ids ticked for good, plus those snoozed to a day after today."""
    t = read_json(ticked_path(), {})
    snoozed = {k for k, until in (t.get("snoozed") or {}).items() if str(until) > today}
    return set(t.get("ticked") or []) | snoozed


def deadlines(today: str) -> dict:
    items = read_json(state_dir() / "deadlines.json", {}).get("items", [])
    hide = hidden_ids(today)
    t = dt.date.fromisoformat(today)
    do, nxt = [], []
    for it in items:
        if (
            not isinstance(it, dict)
            or not it.get("due")
            or callback_id(str(it.get("id"))) in hide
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


def short(text: str, n: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def pretty_due(due: str) -> str:
    try:
        d = dt.date.fromisoformat(due)
    except ValueError:
        return due
    return f"{d.strftime('%a')} {d.day} {d.strftime('%b')}"


def button(label: str, value: str) -> dict:
    return {
        "label": short(label, LABEL_CUT),
        "action": {"type": "callback", "value": value},
    }


def head(items: dict) -> str:
    return f"{items.get('date', '')} · {items.get('gym') or 'rest day'}"


def do_items(items: dict, hide: set[str]) -> list[dict]:
    """The visible Do items: ticked or snoozed ones skipped, at most 3 lines
    with the "mail not checked" line one of them."""
    shown = [
        it
        for it in items.get("do") or []
        if it.get("text") and callback_id(str(it.get("id", ""))) not in hide
    ]
    return shown[: MAX_DO - (1 if items.get("mail_checked") is False else 0)]


def main_lines(
    items: dict, hide: set[str], cfg: dict, squeeze: int
) -> tuple[list[str], list[dict]]:
    """The card's lines at one squeeze level (0 full; 1 Next on one line; 2
    Calendar and Plan too; 3 Watch too) and the Do items they show."""
    out = [head(items)]
    if items.get("floor"):
        out.append(str(items["floor"]).strip())
    cal = [e for e in items.get("calendar") or [] if e.get("what")]
    if cal:

        def ev(e):
            note = f" ({e['clash']})" if e.get("clash") else ""
            return f"{e.get('time', '')} {short(e['what'], 40)}{note}".strip()

        if squeeze >= 2:
            out.append("Calendar: " + "; ".join(ev(e) for e in cal[:3]))
        else:
            out.append("Calendar")
            out += [f"• {ev(e)}" for e in cal[:3]]
    shown = do_items(items, hide)
    dolines = [
        f"• {short(it['text'], 70)}" + (" (overdue)" if it.get("overdue") else "")
        for it in shown
    ]
    if items.get("mail_checked") is False:
        dolines.insert(0, "• mail not checked")
    if cfg["pr_count"] == "on" and items.get("prs") is not None:
        dolines.append(f"• PRs: {items['prs']} open")
    if dolines:
        out.append("Do")
        out += dolines
    nxt = [n for n in items.get("next") or [] if n.get("text")][:MAX_NEXT]
    if nxt:

        def line(n: dict) -> str:
            text = short(n["text"], 50)
            return f"{text} ({pretty_due(n['due'])})" if n.get("due") else text

        if squeeze >= 1:
            out.append("Next 7 days: " + "; ".join(line(n) for n in nxt))
        else:
            out.append("Next 7 days")
            out += [f"• {line(n)}" for n in nxt]
    if cfg["plan_blocks"] == "inline" and items.get("plan"):
        plan = [short(p, 60) for p in items["plan"]]
        out.append("Plan: " + "; ".join(plan[:4]) if squeeze >= 2 else "Plan")
        if squeeze < 2:
            out += [f"• {p}" for p in plan[:3]]
    watch = [w for w in items.get("watch") or [] if w]
    if watch:
        if squeeze >= 3:
            out.append("Watch: " + "; ".join(short(w, 60) for w in watch[:2]))
        else:
            out.append("Watch")
            out += [f"• {short(w, 80)}" for w in watch[:2]]
    return out, shown


def main_card(items: dict, today: str) -> dict:
    cfg = settings()
    hide = hidden_ids(today)
    for squeeze in (0, 1, 2, 3):
        lines, shown = main_lines(items, hide, cfg, squeeze)
        if len(lines) <= cardshape.MAX_LINES:
            break
    rows = []
    for it in shown:
        cid = callback_id(str(it["id"]))
        rows.append(
            [
                button(f"Done: {it['text']}", f"brief:done:{cid}"),
                button("Snooze", f"brief:snooze:{cid}"),
            ]
        )
    last = []
    if items.get("gym_lines"):
        last.append(button("Workout", "brief:gym"))
    if cfg["plan_blocks"] == "button" and items.get("plan"):
        last.append(button("Plan", "brief:plan"))
    if last:
        rows.append(last)
    return finish("\n".join(lines), rows)


def detail_card(items: dict, view: str) -> dict:
    body = items.get("gym_lines" if view == "gym" else "plan") or []
    lines = [head(items), "Workout" if view == "gym" else "Plan"]
    lines += [f"• {short(x, 80)}" for x in body[: cardshape.MAX_LINES - 2]]
    return finish("\n".join(lines), [[button("Back", "brief:back")]])


def finish(text: str, rows: list[list[dict]]) -> dict:
    presentation = (
        {"blocks": [{"type": "buttons", "buttons": r} for r in rows]} if rows else None
    )
    faults = cardshape.card_faults(text) + cardshape.presentation_faults(presentation)
    if faults:
        print("card refused: " + "; ".join(faults), file=sys.stderr)
        raise SystemExit(2)
    out = {"content": text}
    if presentation:
        out["presentation"] = presentation
    return out


def render(state: dict) -> dict:
    items, today = state["items"], state["date"]
    if state.get("view") in ("gym", "plan"):
        return detail_card(items, state["view"])
    return main_card(items, today)


def cmd_build(args) -> int:
    items = json.loads(args.json)
    today = today_str(args.today)
    state = {
        "date": today,
        "items": items,
        "view": "main",
        "chat_id": None,
        "message_id": None,
    }
    card = render(state)
    write_json(card_path(), state)
    print(json.dumps(card, ensure_ascii=False))
    return 0


def cmd_sent(args) -> int:
    state = read_json(card_path(), None)
    if not state:
        print("no card built", file=sys.stderr)
        return 1
    state["chat_id"], state["message_id"] = args.chat_id, args.message_id
    write_json(card_path(), state)
    print("saved")
    return 0


def tick(raw_id: str, kind: str, today: str, state: dict) -> str:
    items = state["items"]
    hit = next(
        (i for i in items.get("do") or [] if callback_id(str(i["id"])) == raw_id), None
    )
    t = read_json(ticked_path(), {})
    if kind == "done":
        t.setdefault("ticked", [])
        if raw_id not in t["ticked"]:
            t["ticked"].append(raw_id)
        dl = state_dir() / "deadlines.json"
        data = read_json(dl, None)
        if data and hit:
            data["items"] = [
                i
                for i in data.get("items", [])
                if callback_id(str(i.get("id"))) != raw_id
            ]
            write_json(dl, data)
    else:
        tomorrow = (dt.date.fromisoformat(today) + dt.timedelta(days=1)).isoformat()
        t.setdefault("snoozed", {})[raw_id] = tomorrow
    write_json(ticked_path(), t)
    return short(hit["text"], 50) if hit else raw_id


def cmd_tap(args) -> int:
    value = args.value.strip()
    value = value.removeprefix("callback_data:").strip()
    state = read_json(card_path(), None)
    parts = value.split(":")
    if parts[0] != "brief" or len(parts) < 2:
        print("not a brief tap", file=sys.stderr)
        return 1
    if not state or not state.get("message_id"):
        print("no sent card is saved", file=sys.stderr)
        return 1
    today = today_str(args.today)
    if state["date"] != today:
        print(
            json.dumps({"stale": True, "answer": "That card is from an earlier day."})
        )
        return 0
    verb = parts[1]
    answer = ""
    if verb in ("done", "snooze") and len(parts) == 3:
        what = tick(parts[2], verb, today, state)
        answer = ("Done: " if verb == "done" else "Snoozed to tomorrow: ") + what
    elif verb == "gym" and state["items"].get("gym_lines"):
        state["view"] = "gym"
    elif verb == "plan" and state["items"].get("plan"):
        state["view"] = "plan"
    elif verb == "back":
        state["view"] = "main"
    else:
        print(f"unknown brief tap: {value[:40]}", file=sys.stderr)
        return 1
    if verb in ("done", "snooze"):
        state["view"] = "main"
    write_json(card_path(), state)
    card = render(state)
    print(
        json.dumps(
            {
                "action": "edit",
                "chatId": state["chat_id"],
                "messageId": state["message_id"],
                **{"message": card["content"]},
                **(
                    {"presentation": card["presentation"]}
                    if "presentation" in card
                    else {}
                ),
                "answer": answer,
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
    sub.add_parser("settings")
    d = sub.add_parser("deadlines")
    d.add_argument("--today")
    b = sub.add_parser("build")
    b.add_argument("kind", choices=["brief"])
    b.add_argument("--json", required=True)
    b.add_argument("--today")
    s = sub.add_parser("sent")
    s.add_argument("chat_id")
    s.add_argument("message_id")
    t = sub.add_parser("tap")
    t.add_argument("value")
    t.add_argument("--today")
    c = sub.add_parser("check")
    c.add_argument("--text", required=True)
    args = p.parse_args(argv)
    if args.cmd == "settings":
        print(json.dumps(settings()))
        return 0
    if args.cmd == "deadlines":
        print(json.dumps(deadlines(today_str(args.today)), ensure_ascii=False))
        return 0
    return {"build": cmd_build, "sent": cmd_sent, "tap": cmd_tap, "check": cmd_check}[
        args.cmd
    ](args)


if __name__ == "__main__":
    sys.exit(main())
