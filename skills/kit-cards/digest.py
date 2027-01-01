"""The needs-you digest message (docs/message-format.md, "Needs-you digest and the Decide turn").

card.py owns the commands; this module owns the digest's layout. The ledger
(needs-you/open.json, written only by needs-you/needs_you.py) is read here, so no
model copies a decision's words: one line per open decision due an ask, oldest
first, and one button `Decide (N)` with the callback value `ny:decide`. The tap
starts Kit's chat turn, which asks each decision with ask_user
(skills/needs-you/SKILL.md); nothing here redraws a message or answers a tap.

A decision is listed in at most one digest a day and on at most ASK_DAYS days.
The next digest after that leaves it out and prints a file_intake filing for
firstmate's Monday card; the run files it, and from then on the digest and the
Decide turn leave it to that card. The ledger keeps the days each entry was
listed (`asked`) and the day it moved (`moved`).

State (state/ny-card.json): the mail lines the sent message showed and the
decisions it listed and filed, recorded by `card.py sent --card digest` so the
next message leaves the mail lines out and counts the asks.

The push (`card.py push`, the `needs-you-push` cron row) does not wait for a
digest: a decision another agent asked for in an A2A ask (origin `a2a:<agent>`)
goes to the owner's Telegram a minute or two after `needs_you.py open`, with the
same Decide button. It counts as that day's ask, so the evening digest counts it
in its `asked earlier today` line and the decision keeps its ASK_DAYS.
"""

from __future__ import annotations

import datetime as dt
import os
import re
from pathlib import Path

import cardshape

MAX_DECISIONS = 6
MAX_CHECKS = 2
ASK_DAYS = 3
DECIDE_VALUE = "ny:decide"
REPLY_RE = re.compile(
    r"^Reply to (?P<who>.+?) <(?P<addr>[^<>\s]+@[^<>\s]+)> — (?P<subject>.*?)\? Proposed reply: (?P<body>.*)$",
    re.S,
)
NEED_YOU = re.compile(r"(\d+) need you")
# The owner's waking hours in Dublin, start included and end excluded: a decision
# opened outside them waits for the morning brief's Decide button.
PUSH_HOURS = (8, 22)
# A decision older than this when the push first sees it (the row was failing or
# paused) is left to the digest, so a fixed row never sends old news.
PUSH_WINDOW = dt.timedelta(minutes=60)
OPENED_AT = "%Y-%m-%dT%H:%M:%SZ"


def ny_path(core) -> Path:
    return core.state_dir() / "ny-card.json"


def ny_dir(core) -> Path:
    env = os.environ.get("NEEDS_YOU_DIR")
    return Path(env) if env else core.workspace() / "needs-you"


def ledger(core) -> list[dict]:
    path = ny_dir(core) / "open.json"
    rows = core.read_json(path, [])
    rows = [r for r in rows if isinstance(r, dict) and r.get("id") and r.get("ask")]
    return sorted(rows, key=lambda r: str(r.get("opened") or ""))


def title(entry: dict, core) -> str:
    """The one line of a decision: a reply names the sender and subject only (the
    proposed words and the address belong to the Decide turn)."""
    ask = " ".join(str(entry["ask"]).split())
    m = REPLY_RE.match(ask)
    if m:
        return core.short(f"Reply to {m['who']}: {m['subject']}", 70)
    return core.short(ask, 70)


def askable(core) -> list[dict]:
    """The open decisions a Decide tap asks and a Decide button counts: every one
    the digest has not moved to the Monday card."""
    return [e for e in ledger(core) if not e.get("moved")]


def sort_out(core, today: str) -> dict[str, list[dict]]:
    """The askable decisions by what today's digest does with each: `due` are
    listed, `held` were listed in an earlier digest today, `move` were listed on
    ASK_DAYS days and go to the Monday card now. Each list is oldest first."""
    days_of = core.needs_you().asked_days
    out: dict[str, list[dict]] = {"due": [], "held": [], "move": []}
    for entry in askable(core):
        days = days_of(entry)
        if today in days:
            out["held"].append(entry)
        elif len(days) >= ASK_DAYS:
            out["move"].append(entry)
        else:
            out["due"].append(entry)
    return out


def opened_at(entry: dict) -> dt.datetime | None:
    """When `needs_you.py open` wrote the entry; None for an entry written
    before it kept the moment, or by another verb (a mail reply, an appointment)."""
    try:
        return dt.datetime.strptime(str(entry.get("opened_at")), OPENED_AT).replace(
            tzinfo=dt.timezone.utc
        )
    except ValueError:
        return None


def waking(moment: dt.datetime, tz) -> bool:
    return PUSH_HOURS[0] <= moment.astimezone(tz).hour < PUSH_HOURS[1]


def push_due(core, now: dt.datetime, tz) -> list[dict]:
    """The decisions to send the owner now, oldest first: asked for by another
    agent (origin a2a:<agent>), never listed by a digest or a push, opened within
    PUSH_WINDOW, and both opened and pushed in the owner's waking hours."""
    if not waking(now, tz):
        return []
    days_of = core.needs_you().asked_days
    due = []
    for entry in askable(core):
        if not str(entry.get("origin") or "").startswith("a2a:") or days_of(entry):
            continue
        at = opened_at(entry)
        if at is None or not dt.timedelta(0) <= now - at <= PUSH_WINDOW:
            continue
        if waking(at, tz):
            due.append(entry)
    return due


def push_message(core, due: list[dict]) -> dict:
    """The push's text and its Decide button. The button counts what a tap asks:
    every askable decision, the ones waiting from before included."""
    waiting = len(askable(core))
    agents = sorted({str(e["origin"]).split(":", 1)[1] for e in due})
    head = "New decision" if len(due) == 1 else f"{len(due)} new decisions"
    lines = [f"{head} from {', '.join(agents)}"]
    shown = due[:MAX_DECISIONS]
    lines += [f"{n}. {title(e, core)}" for n, e in enumerate(shown, 1)]
    rest = []
    if len(due) > len(shown):
        rest.append(f"{len(due) - len(shown)} more new")
    if waiting > len(due):
        rest.append(f"{waiting - len(due)} waiting from before")
    if rest:
        lines.append("+ " + ", ".join(rest))
    rows = [[core.button(f"Decide ({waiting})", DECIDE_VALUE)]]
    return core.finish("\n".join(lines), rows, ledger_words=True)


def option_labels(entry: dict) -> list[str]:
    raw = entry.get("options") or []
    words = [o.get("label") if isinstance(o, dict) else o for o in raw]
    return [" ".join(str(w).split()) for w in words if w and str(w).strip()]


NY_SCRIPT = "/home/node/.openclaw/agents/kit/workspace/skills/needs-you/needs_you.py"
GATEWAY = "openclaw-openclaw-gateway-1"


def filing(core, entry: dict) -> dict:
    """The file_intake arguments that put one decision on firstmate's Monday card.
    The words are the digest's own line for it, so a reply's address and proposed
    text stay in the ledger."""
    eid = str(entry["id"])
    days = core.needs_you().asked_days(entry)
    origin = str(entry.get("origin") or "")
    if eid.startswith(("reply-", "appt-")):
        kind = "life"
    elif origin == "a2a:finance":
        kind = "finance"
    else:
        kind = "unclear"
    run = f"docker exec {GATEWAY} python3 {NY_SCRIPT}"
    body = [
        f"Kit's needs-you digest listed this decision on {len(days)} days "
        f"({', '.join(days)}) with no answer. It no longer lists it, the Decide "
        "turn no longer asks it, and it stays open in Kit's ledger.",
        f"Decision: {title(entry, core)}",
        f"Options: {' / '.join(option_labels(entry))}",
        f"Opened: {entry.get('opened') or 'unknown'}"
        + (f", from {origin}" if origin else ""),
        f"Ledger entry: {eid}",
        f"To ask it again: `{run} ask-again --id {eid}` lists it in the next "
        "digest, and the owner answers it with Decide. A Send or an Add goes "
        "only this way, through the mail gate's approval or an event's second prompt.",
        f"To close it when no step follows (the owner drops it or picks Skip): "
        f'`{run} close --id {eid} --answer "<the owner\'s words>"`.',
    ]
    return {
        "project": "fleet",
        "title": core.short(
            f"Kit decision for the Monday card: {title(entry, core)}", 120
        ),
        "body": "\n".join(body),
        "fingerprint": f"kit-needs-you-monday-{eid}",
        "envelope": {
            "origin": "kit needs-you digest",
            "owner": "firstmate",
            "class": kind,
            "acceptance": (
                f"The owner answers or drops it on the Monday card, and Kit's "
                f"ledger entry {eid} is asked again or closed with that answer."
            ),
        },
    }


def has_news(core, facts: dict) -> bool:
    """False when the digest would only say that nothing needs the owner."""
    needs = any(
        int(n) > 0 for m in facts.get("mail") or [] for n in NEED_YOU.findall(m)
    )
    return bool(
        ledger(core)
        or needs
        or facts.get("fyi")
        or facts.get("checks")
        or facts.get("watch")
    )


def message(core, facts: dict, today: str) -> tuple[dict, dict]:
    """The digest's text and its one Decide button, and what to record once it
    is sent: the decisions it listed, the ones it moves to the Monday card and
    their filings. Room for the extras is what the ten lines leave after the
    decisions; the mail line, last in line, is the first to go."""
    split = sort_out(core, today)
    due, held = split["due"], split["held"]
    waiting = len(due) + len(held)
    date = facts.get("date") or ""
    if waiting:
        top = f"Needs you ({waiting})"
    elif facts.get("checks"):
        top = "Check yourself"
    elif any(int(n) > 0 for m in facts.get("mail") or [] for n in NEED_YOU.findall(m)):
        top = ""  # all-clear would sit above mail that needs the owner
    else:
        top = "Nothing needs you today."
    lines = [f"{date} · {top}".strip(" ·")]
    shown = due[:MAX_DECISIONS]
    lines += [f"{n}. {title(e, core)}" for n, e in enumerate(shown, 1)]
    rest = []
    if len(due) > len(shown):
        rest.append(f"{len(due) - len(shown)} more")
    if held:
        rest.append(f"{len(held)} asked earlier today")
    if rest:
        lines.append(("+ " if shown else "") + ", ".join(rest))
    extras = [facts.get("fyi")] + list(facts.get("checks") or [])[:MAX_CHECKS]
    extras += ["Watch: " + w for w in list(facts.get("watch") or [])[:1]]
    extras += list(facts.get("mail") or [])[:3]
    # The facts are Kit's own words about sources; a fault phrase in one is dropped,
    # since a failed source goes to the crew, never to the message.
    for x in [x for x in extras if x and not cardshape.FAULT.search(x)]:
        if len(lines) < cardshape.MAX_LINES:
            lines.append(core.short(x, 90))
    rows = [[core.button(f"Decide ({waiting})", DECIDE_VALUE)]] if waiting else []
    card = core.finish("\n".join(lines), rows, ledger_words=True)
    record = {
        "asked": [str(e["id"]) for e in shown],
        "moved": [str(e["id"]) for e in split["move"]],
        "file": [filing(core, e) for e in split["move"]],
    }
    return card, record


MAIL_HEAD = re.compile(r"^(Mail:|No new mail)")


def mail_rows(core, lines: list) -> list[dict]:
    """The need-you lines of the digest's mail section, each keyed by its sender
    and subject (the words before the first colon; the summary is reworded each
    run, so it never counts as a change)."""
    fresh = core.fresh()
    out = []
    for line in lines:
        if MAIL_HEAD.match(line):
            continue
        who = " ".join(str(line).split(": ", 1)[0].split()).lower()
        out.append({"key": "line:" + fresh.fp(who), "fp": "", "line": line})
    return out


def fresh_mail(core, facts: dict, today: str) -> tuple[dict, dict]:
    """The facts with the mail lines the owner saw before left out, and what
    to record once this card is sent."""
    lines = [str(m) for m in facts.get("mail") or []]
    if not lines:
        return facts, {"shown": [], "present": None}
    rows = mail_rows(core, lines)
    shown, held = core.fresh().select(rows, today, ny_dir(core))
    skip = {r["line"] for r in held}
    kept = [m for m in lines if m not in skip]
    return {**facts, "mail": kept}, {
        "shown": [{k: r[k] for k in ("key", "fp")} for r in shown],
        "present": [r["key"] for r in rows],
    }


def urgent_lines(core, lines: list, today: str) -> tuple[list[str], list[dict]]:
    """The urgent-check's lines the record has not shown, keyed like the digest's
    mail lines so a line sent at noon is not repeated in the evening digest, and
    the rows to record once the message is sent."""
    rows = mail_rows(core, [str(m) for m in lines])
    shown, _ = core.fresh().select(rows, today, ny_dir(core))
    return [r["line"] for r in shown], [{k: r[k] for k in ("key", "fp")} for r in shown]


def mark_urgent_sent(core, rows: list[dict], today: str) -> None:
    """Record urgent lines as shown. No prune: only a digest decides which of
    its mail lines are gone."""
    core.fresh().commit(today, shown=rows, directory=ny_dir(core))


def mark_seen(core, ny: dict) -> None:
    """Record a sent digest: the decisions it listed and moved, in the ledger,
    and the mail lines it showed, in the record."""
    core.needs_you().record_digest(
        ny["date"],
        asked=list(ny.get("asked") or []),
        moved=list(ny.get("moved") or []),
        directory=ny_dir(core),
    )
    mail = ny.get("fresh_mail") or {"shown": [], "present": None}
    if mail["present"] is None:
        return
    core.fresh().commit(
        ny["date"],
        shown=mail["shown"],
        present=mail["present"],
        prune=("line:",),
        directory=ny_dir(core),
    )
