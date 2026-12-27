"""The needs-you digest message (docs/message-format.md, "Needs-you digest and the Decide turn").

card.py owns the commands; this module owns the digest's layout. The ledger
(needs-you/open.json, written only by needs-you/needs_you.py) is read here, so no
model copies a decision's words: one line per open decision, oldest first, and one
button `Decide (N)` with the callback value `ny:decide`. The tap starts Kit's chat
turn, which asks each decision with ask_user (skills/needs-you/SKILL.md); nothing
here redraws a message or answers a tap.

State (state/ny-card.json): the card a tap redraws, the digest's own message. The
brief's Decisions button (`ny:open`) asks for that message when the owner wants it.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import cardshape

MAX_DECISIONS = 6
MAX_CHECKS = 2
DECIDE_VALUE = "ny:decide"
REPLY_RE = re.compile(
    r"^Reply to (?P<who>.+?) <(?P<addr>[^<>\s]+@[^<>\s]+)> — (?P<subject>.*?)\? Proposed reply: (?P<body>.*)$",
    re.S,
)
NEED_YOU = re.compile(r"(\d+) need you")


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


def message(core, facts: dict) -> dict:
    """The digest's text and its one Decide button. Room for the extras is what
    the ten lines leave after the decisions; the mail line, last in line, is the
    first to go."""
    entries = ledger(core)
    date = facts.get("date") or ""
    if entries:
        top = f"Needs you ({len(entries)})"
    elif facts.get("checks"):
        top = "Check yourself"
    elif any(int(n) > 0 for m in facts.get("mail") or [] for n in NEED_YOU.findall(m)):
        top = ""  # all-clear would sit above mail that needs the owner
    else:
        top = "Nothing needs you today."
    lines = [f"{date} · {top}".strip(" ·")]
    shown = entries[:MAX_DECISIONS]
    lines += [f"{n}. {title(e, core)}" for n, e in enumerate(shown, 1)]
    if len(entries) > len(shown):
        lines.append(f"+ {len(entries) - len(shown)} more")
    extras = [facts.get("fyi")] + list(facts.get("checks") or [])[:MAX_CHECKS]
    extras += ["Watch: " + w for w in list(facts.get("watch") or [])[:1]]
    extras += list(facts.get("mail") or [])[:3]
    # The facts are Kit's own words about sources; a fault phrase in one is dropped,
    # since a failed source goes to the crew, never to the message.
    for x in [x for x in extras if x and not cardshape.FAULT.search(x)]:
        if len(lines) < cardshape.MAX_LINES:
            lines.append(core.short(x, 90))
    rows = [[core.button(f"Decide ({len(entries)})", DECIDE_VALUE)]] if entries else []
    return core.finish("\n".join(lines), rows, ledger_words=True)


def render(core, state: dict) -> dict:
    """The card for the saved view."""
    facts = state.get("facts") or {}
    view = state.get("view", "main")
    back_main = "ny:back"
    if view == "all":
        return all_view(core, facts, back_main)
    if view.startswith("text:"):
        cid = view[5:]
        for n, e in enumerate(ledger(core), 1):
            if core.callback_id(str(e["id"])) == cid:
                return text_view(core, facts, e, n, back_main)
    return main_view(core, facts, state.get("new_ids") or [], None, state)


def plan(core, today: str) -> dict:
    """What the next card shows of the ledger and the record: the decisions
    printed in full (new, or changed since a card showed them; at most MAX_NEW,
    oldest first), those parked, and whether the Monday line is due."""
    fresh = core.fresh()
    rows = ledger(core)
    parked = fresh.parked(rows, today, ny_dir(core))
    open_rows = [decision_row(core, e) for e in rows if str(e["id"]) not in parked]
    shown, _ = fresh.select(open_rows, today, ny_dir(core))
    return {
        "new_ids": [r["key"].split(":", 1)[1] for r in shown][:MAX_NEW],
        "parked": parked,
        "monday_line": bool(parked) and fresh.monday_due(today, ny_dir(core)),
    }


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
    """Record a sent digest: the mail lines it showed. The decisions are not
    recorded; every digest lists all of them."""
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
