#!/usr/bin/env python3
"""card.py - builds, checks and redraws Kit's Telegram cards.

One script owns every card's shape (cardshape.py) and the morning brief's state:

  card.py deadlines [--today D]            deadlines for the card: do (today and
                                           overdue) and next (the next 7 days),
                                           minus ticked and snoozed ones
  card.py build brief --json '<items>'     the card as message-tool arguments
                                           (content + presentation); saves the
                                           items for the taps; exit 2 names why
                                           the card cannot be built
  card.py build sunday|checkin|journal|aibrief --json '<facts>'
                                           the same for the other cards (cardkinds.py)
  card.py sent <chat_id> <message_id> [--kind K]
                                           saves the sent card's message id
  card.py tap '<callback_data>'            applies a brief:*, sun:*, chk:*, jrn:* or ai:* tap
                                           and prints the editMessage arguments of the
                                           redrawn card
  card.py fault '<source>' '<error line>' [--label L]
                                           writes the one-line relay note of a failed
                                           source (secondmate-relay/body.txt)
  card.py intake '<source>' '<error line>' [--card digest] [--label L]
                                           the file_intake arguments of a failed
                                           source, which the run files and leaves
                                           off the card
  card.py check --text '<message>'         the shape faults of any Kit message
  card.py digest --json '<facts>' [--hour H]
                                           the needs-you digest card from the ledger
                                           (digest.py); before noon it joins today's
                                           sent brief card as its decisions view
  card.py urgent --json '{"lines":[...]}' [--record]
                                           the urgent check's lines not sent before
                                           (digest.py urgent_lines); --record, once
                                           the message has gone, keeps them as shown
  card.py redraw                           the digest card as it stands now

Items JSON of `build brief`: {date, gym, floor, calendar:[{time,what,clash}],
do:[{id,text,due?}], next:[{text,due}], watch:[text], plan:[text], gym_lines:[text],
mail_checked, prs}. `do` and `next` come from `deadlines` and the mail Kit reads;
the script caps every section, so the model sends all it found.

State lives in the workspace (state/brief-card.json, state/brief-ticked.json: ticks
keyed by id and due date, kept 90 days);
KIT_WORKSPACE moves it for tests.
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
import cardkinds  # noqa: E402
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


def deadlines(today: str) -> dict:
    items = read_json(state_dir() / "deadlines.json", {}).get("items", [])
    hide = hidden_keys(today)
    t = dt.date.fromisoformat(today)
    do, nxt = [], []
    for it in items:
        if (
            not isinstance(it, dict)
            or not it.get("due")
            or tick_key(callback_id(str(it.get("id"))), str(it["due"])) in hide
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


short = cardshape.short
button = cardshape.button


def pretty_due(due: str) -> str:
    try:
        d = dt.date.fromisoformat(due)
    except ValueError:
        return due
    return f"{d.strftime('%a')} {d.day} {d.strftime('%b')}"


def head(items: dict) -> str:
    return f"{items.get('date', '')} · {items.get('gym') or 'rest day'}"


def item_key(it: dict) -> str:
    return tick_key(callback_id(str(it.get("id", ""))), it.get("due"))


def do_items(items: dict, hide: set[str]) -> list[dict]:
    """The visible Do items: ticked or snoozed ones skipped, at most 3 lines
    with the "mail not checked" line one of them."""
    shown = [
        it
        for it in items.get("do") or []
        if it.get("text") and item_key(it) not in hide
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
        f"{n}. {short(it['text'], 70)}" + (" (overdue)" if it.get("overdue") else "")
        for n, it in enumerate(shown, 1)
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


def main_card(items: dict, today: str, earlier: list | None = None) -> dict:
    cfg = settings()
    hide = hidden_keys(today)
    for squeeze in (0, 1, 2, 3):
        lines, shown = main_lines(items, hide, cfg, squeeze)
        if len(lines) <= cardshape.MAX_LINES:
            break
    done = [
        button(f"✓ {n}", f"brief:done:{callback_id(str(it['id']))}")
        for n, it in enumerate(shown, 1)
    ]
    later = [
        (n, it)
        for n, it in enumerate(shown, 1)
        if it.get("due") and str(it["due"]) <= today
    ]
    tomorrow = [
        button(
            "⏰ Tomorrow" if len(later) == 1 else f"⏰ {n}",
            f"brief:snooze:{callback_id(str(it['id']))}",
        )
        for n, it in later
    ]
    last = []
    if items.get("gym") and items.get("gym_lines"):
        last.append(button("🏋 Workout", "brief:gym"))
    if cfg["plan_blocks"] == "button" and items.get("plan"):
        last.append(button("🗓 Day plan", "brief:plan"))
    waiting = ny_open_in_brief(today)
    if waiting:
        last.append(button(f"📥 Needs you ({waiting})", "brief:ny"))
    if earlier:
        last.append(button(f"Earlier ({len(earlier)})", "brief:earlier"))
    rows = [done, tomorrow] + [
        last[i : i + cardshape.MAX_ROW_BUTTONS]
        for i in range(0, len(last), cardshape.MAX_ROW_BUTTONS)
    ]
    return finish("\n".join(lines), [r for r in rows if r])


def detail_card(items: dict, view: str) -> dict:
    body = items.get("gym_lines" if view == "gym" else "plan") or []
    lines = [head(items), "Workout" if view == "gym" else "Plan"]
    lines += [f"• {short(x, 80)}" for x in body[: cardshape.MAX_LINES - 2]]
    return finish("\n".join(lines), [[button("Back", "brief:back")]])


def earlier_card(items: dict, earlier: list) -> dict:
    """What the brief held back because an earlier brief showed it: the owner's
    own ask for it."""
    lines = [head(items), f"Earlier ({len(earlier)})"]
    for e in earlier[: cardshape.MAX_LINES - 2]:
        due = f" ({pretty_due(e['due'])})" if e.get("due") else ""
        seen = f", first shown {pretty_due(e['since'])}" if e.get("since") else ""
        lines.append(f"• {short(e['text'], 60)}{due}{seen}")
    return finish("\n".join(lines), [[button("Back", "brief:back")]])


def finish(text: str, rows: list[list[dict]], ledger_words: bool = False) -> dict:
    """ledger_words: the lines are the owner's own decisions and mail words, which
    may say "unavailable"; only the card's fault-line rule is waived for them."""
    try:
        return cardkinds.finish(text, rows, ledger_words)
    except cardkinds.Refused as e:
        print(f"card refused: {e}", file=sys.stderr)
        raise SystemExit(2) from None


def ny_state() -> dict | None:
    return read_json(digest.ny_path(CORE), None)


def ny_open_in_brief(today: str) -> int:
    """How many decisions wait behind the brief's own 📥 button: those the
    morning digest joined to today's brief message."""
    ny = ny_state()
    if ny and ny.get("host") == "brief" and ny.get("date") == today:
        waiting = len(digest.live(CORE, ny))
        return waiting or (len(ny.get("parked") or []) if ny.get("monday_line") else 0)
    return 0


def render(state: dict) -> dict:
    items, today = state["items"], state["date"]
    if state.get("view") == "ny":
        return digest.render(CORE, ny_state() or {}, back_to_brief="brief:back")
    if state.get("view") in ("gym", "plan"):
        return detail_card(items, state["view"])
    if state.get("view") == "earlier":
        return earlier_card(items, state.get("earlier") or [])
    return main_card(items, today, state.get("earlier"))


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


def cmd_build(args) -> int:
    items = json.loads(args.json)
    if args.kind != "brief":
        try:
            card = cardkinds.build(args.kind, items, state_dir(), write_json)
        except cardkinds.Refused as e:
            print(f"card refused: {e}", file=sys.stderr)
            return 2
        print(json.dumps(card, ensure_ascii=False))
        return 0
    today = today_str(args.today)
    items, saved = keep_fresh(items, today)
    state = {
        "date": today,
        "items": items,
        "view": "main",
        "chat_id": None,
        "message_id": None,
        "earlier": saved["earlier"],
        "present": saved["present"],
        "mail_checked": items.get("mail_checked") is not False,
    }
    card = render(state)
    state["shown"] = shown_rows(state, today)
    write_json(card_path(), state)
    print(json.dumps(card, ensure_ascii=False))
    return 0


def shown_rows(state: dict, today: str) -> list[dict]:
    """The record's rows of what the card prints: the Do lines past the cap are
    not shown, so they stay new for the next brief."""
    items = state["items"]
    hide = hidden_keys(today)
    do = do_items(items, hide)
    nxt = [n for n in items.get("next") or [] if n.get("text")][:MAX_NEXT]
    return [do_row(i) for i in do] + [next_row(n) for n in nxt]


def cmd_sent(args) -> int:
    if args.card == "digest":
        ny = ny_state()
        if not ny:
            print("no digest card built", file=sys.stderr)
            return 1
        ny["chat_id"], ny["message_id"] = args.chat_id, args.message_id
        write_json(digest.ny_path(CORE), ny)
        digest.mark_seen(CORE, ny)
        print("saved")
        return 0
    path = (
        card_path()
        if args.kind == "brief"
        else cardkinds.state_path(state_dir(), args.kind)
    )
    state = read_json(path, None)
    if not state:
        print("no card built", file=sys.stderr)
        return 1
    state["chat_id"], state["message_id"] = args.chat_id, args.message_id
    write_json(path, state)
    if args.kind == "brief":
        # A mail the run did not read (Gmail failed) is not a mail seen done.
        prune = ("deadline:", "next:") + (
            ("mail:",) if state.get("mail_checked") else ()
        )
        fresh().commit(
            state["date"],
            shown=state.get("shown") or [],
            present=state.get("present") or [],
            prune=prune,
            directory=mod_dir(),
        )
    print("saved")
    return 0


def deadline_entry(data, cid: str, hit, today: str):
    """The deadlines.json entry a tap on cid means: the one due as the card said,
    else the earliest one due on or before today."""
    if not isinstance(data, dict):
        return None
    own = [
        i
        for i in data.get("items", [])
        if isinstance(i, dict) and i.get("due") and callback_id(str(i.get("id"))) == cid
    ]
    said = str((hit or {}).get("due") or "")
    exact = [i for i in own if str(i["due"]) == said]
    due = sorted(
        (i for i in own if str(i["due"]) <= today), key=lambda i: str(i["due"])
    )
    return (exact or due or [None])[0]


def tick(cid: str, kind: str, today: str, state: dict) -> str:
    hit = next(
        (i for i in state["items"].get("do") or [] if callback_id(str(i["id"])) == cid),
        None,
    )
    dl = state_dir() / "deadlines.json"
    data = read_json(dl, None)
    entry = deadline_entry(data, cid, hit, today)
    # The key comes from the file's own entry: Kit's card facts may word the date differently.
    key = tick_key(cid, str(entry["due"])) if entry else (item_key(hit) if hit else cid)
    # The redraw hides Do lines by the card facts' own key; hold that one only until
    # tomorrow so a recurring deadline the facts leave undated returns next month.
    facts_key = item_key(hit) if hit else key
    t = read_json(ticked_path(), {})
    ticked = t.get("ticked") if isinstance(t.get("ticked"), dict) else {}
    cutoff = (
        dt.date.fromisoformat(today) - dt.timedelta(days=TICK_KEEP_DAYS)
    ).isoformat()
    ticked = {k: d for k, d in ticked.items() if str(d) >= cutoff}
    snoozed = {k: u for k, u in (t.get("snoozed") or {}).items() if str(u) >= today}
    tomorrow = (dt.date.fromisoformat(today) + dt.timedelta(days=1)).isoformat()
    if kind == "done":
        ticked[key] = today
        if entry:
            data["items"] = [i for i in data["items"] if i is not entry]
            write_json(dl, data)
    else:
        snoozed[key] = tomorrow
    if facts_key != key:
        snoozed[facts_key] = tomorrow
    write_json(ticked_path(), {"ticked": ticked, "snoozed": snoozed})
    return short(hit["text"], 50) if hit else cid


def edit_args(state: dict, card: dict, answer: str, **extra) -> dict:
    return {
        "action": "edit",
        "chatId": state["chat_id"],
        "messageId": state["message_id"],
        "content": card["content"],
        **({"presentation": card["presentation"]} if "presentation" in card else {}),
        "answer": answer,
        **extra,
    }


def ny_edit(ny: dict, answer: str, **extra) -> dict:
    """The redrawn message of a digest tap: the brief's own message when the
    decisions joined it (back to the brief once none is left), else the digest's."""
    if ny.get("host") == "brief":
        brief = read_json(card_path(), None)
        if not brief:
            print("no brief card is saved", file=sys.stderr)
            raise SystemExit(1)
        brief["view"] = "ny" if digest.live(CORE, ny) else "main"
        write_json(card_path(), brief)
        return edit_args(ny, render(brief), answer, **extra)
    return edit_args(ny, digest.render(CORE, ny), answer, **extra)


def cmd_ny_tap(parts: list[str], today: str) -> int:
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


def dublin_hour() -> int:
    try:
        from zoneinfo import ZoneInfo

        return dt.datetime.now(ZoneInfo("Europe/Dublin")).hour
    except Exception:  # noqa: BLE001 - no tz database: the host's hour
        return dt.datetime.now().hour


def cmd_digest(args) -> int:
    facts = json.loads(args.json)
    today = today_str(args.today)
    hour = dublin_hour() if args.hour is None else args.hour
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
    brief = read_json(card_path(), None)
    joins = (
        hour < 12 and brief and brief.get("date") == today and brief.get("message_id")
    )
    if joins:
        # One morning message: with nothing to decide the brief stays as sent.
        if not digest.live(CORE, ny) and not ny["monday_line"]:
            print(json.dumps({"send": False}))
            return 0
        ny.update(
            host="brief", chat_id=brief["chat_id"], message_id=brief["message_id"]
        )
        write_json(digest.ny_path(CORE), ny)
        digest.mark_seen(CORE, ny)
        brief["view"] = "main"
        write_json(card_path(), brief)
        print(
            json.dumps(
                edit_args(ny, render(brief), "", joined=True), ensure_ascii=False
            )
        )
        return 0
    card = digest.render(CORE, ny)
    write_json(digest.ny_path(CORE), ny)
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
    value = args.value.strip()
    value = value.removeprefix("callback_data:").strip()
    parts = value.split(":")
    if parts[0] == "ny" and len(parts) >= 2:
        return cmd_ny_tap(parts, today_str(args.today))
    if parts[0] in cardkinds.PREFIXES and len(parts) >= 3:
        try:
            out = cardkinds.tap(
                cardkinds.PREFIXES[parts[0]], parts, state_dir(), read_json, write_json
            )
        except (ValueError, cardkinds.Refused) as e:
            print(e, file=sys.stderr)
            return 1
        print(json.dumps(out, ensure_ascii=False))
        return 0
    state = read_json(card_path(), None)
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
    elif verb in ("gym", "plan"):
        shows = state["items"].get("gym_lines" if verb == "gym" else "plan")
        if not shows:
            # A button is drawn only when its view has content, so this tap is stale
            # or typed by hand: answer it, change nothing, and exit 0 so Kit does not
            # report a failure for a verb it knows.
            what = "workout" if verb == "gym" else "day plan"
            print(json.dumps({"unchanged": True, "answer": f"No {what} on this card."}))
            return 0
        state["view"] = verb
    elif verb == "ny" and len(parts) == 2:
        if not ny_open_in_brief(today):
            print(
                json.dumps({"unchanged": True, "answer": "No decisions are waiting."})
            )
            return 0
        ny = ny_state()
        ny["view"] = "main"
        write_json(digest.ny_path(CORE), ny)
        state["view"] = "ny"
    elif verb == "earlier" and len(parts) == 2:
        if not state.get("earlier"):
            print(json.dumps({"unchanged": True, "answer": "Nothing is held back."}))
            return 0
        state["view"] = "earlier"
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
                "content": card["content"],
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
    d = sub.add_parser("deadlines")
    d.add_argument("--today")
    b = sub.add_parser("build")
    b.add_argument("kind", choices=["brief", *cardkinds.KINDS])
    b.add_argument("--json", required=True)
    b.add_argument("--today")
    s = sub.add_parser("sent")
    s.add_argument("chat_id")
    s.add_argument("message_id")
    s.add_argument("--card", choices=["brief", "digest"], default="brief")
    s.add_argument("--kind", default="brief", choices=["brief", *cardkinds.KINDS])
    t = sub.add_parser("tap")
    t.add_argument("value")
    t.add_argument("--today")
    f = sub.add_parser("fault")
    f.add_argument("--card", choices=["brief", "digest"], default="brief")
    f.add_argument("source")
    f.add_argument("error")
    g = sub.add_parser("digest")
    g.add_argument("--json", required=True)
    g.add_argument("--today")
    g.add_argument("--hour", type=int)
    u = sub.add_parser("urgent")
    u.add_argument("--json", required=True)
    u.add_argument("--today")
    u.add_argument("--record", action="store_true")
    sub.add_parser("redraw")
    f.add_argument("--label", default="Today brief")
    i = sub.add_parser("intake")
    i.add_argument("--card", choices=["brief", "digest"], default="brief")
    i.add_argument("--label", default="Today brief")
    i.add_argument("source")
    i.add_argument("error")
    c = sub.add_parser("check")
    c.add_argument("--text", required=True)
    args = p.parse_args(argv)
    if args.cmd == "deadlines":
        print(json.dumps(deadlines(today_str(args.today)), ensure_ascii=False))
        return 0
    return {
        "build": cmd_build,
        "sent": cmd_sent,
        "tap": cmd_tap,
        "fault": cmd_fault,
        "intake": cmd_intake,
        "check": cmd_check,
        "digest": cmd_digest,
        "urgent": cmd_urgent,
        "redraw": cmd_redraw,
    }[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
