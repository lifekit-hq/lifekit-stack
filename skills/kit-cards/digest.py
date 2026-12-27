"""The needs-you digest as a card (docs/message-format.md, "Agent cards").

card.py owns the commands; this module owns the digest's layout and its taps.
The ledger (needs-you/open.json, written only by needs-you/needs_you.py) is
read here, so no model copies a decision's words: one line per open decision,
its options as buttons `ny:<entry>:<letter>`, a decision already shown once
counted behind a Show all button, and a mail reply's proposed text kept word for
word in a quote on its own view.

State (state/ny-card.json): the card a tap redraws. `host` is "digest" (its own
message) or "brief" (the 08:30 brief's message, switched to the decisions view
by its 📥 button, so the owner gets one morning message).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import cardshape

MAX_NEW = 4
MAX_ALL = 8
MAX_CHECKS = 2
OPTION_CUT = 14
REPLY_RE = re.compile(
    r"^Reply to (?P<who>.+?) <(?P<addr>[^<>\s]+@[^<>\s]+)> — (?P<subject>.*?)\? Proposed reply: (?P<body>.*)$",
    re.S,
)
NEED_YOU = re.compile(r"(\d+) need you")
# A reply or appointment entry confirms in a second native prompt before any
# mail or calendar write: its Send / Add option does not close the entry.
CONFIRMS = {"reply-": "Send", "appt-": "Add"}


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


def live(core, state: dict | None = None) -> list[dict]:
    """The decisions on the twice-daily card: the ledger less those parked."""
    gone = set((state or {}).get("parked") or [])
    return [e for e in ledger(core) if str(e["id"]) not in gone]


def decision_row(core, entry: dict) -> dict:
    return {
        "key": f"decision:{entry['id']}",
        "fp": core.fresh().fp(str(entry["ask"]), *options(entry)),
    }


def options(entry: dict) -> list[str]:
    return [str(o) for o in entry.get("options") or [] if str(o).strip()]


def label(option: str) -> str:
    """An option's button words: the ledger's "(Recommended)" note is for the app's ask."""
    return re.sub(r"\s*\(Recommended\)\s*$", "", option)


def letter(i: int) -> str:
    return chr(65 + i)


def title(entry: dict, core) -> str:
    """The one line of a decision: a reply names the sender and subject only (the
    proposed words are on the quote view, the address in the Send prompt)."""
    ask = " ".join(str(entry["ask"]).split())
    m = REPLY_RE.match(ask)
    if m:
        return core.short(f"Reply to {m['who']}: {m['subject']}", 70)
    return core.short(ask, 70)


def confirm_kind(entry: dict, chosen: str) -> str | None:
    for prefix, word in CONFIRMS.items():
        if (
            str(entry["id"]).startswith(prefix)
            and chosen.strip().lower() == word.lower()
        ):
            return prefix
    return None


def entry_rows(core, entries: list[tuple[int, dict]]) -> list[list[dict]]:
    rows = []
    for n, e in entries:
        cid = core.callback_id(str(e["id"]))
        row = [
            core.button(
                f"{n} {core.short(label(o), OPTION_CUT)}", f"ny:{cid}:{letter(i)}"
            )
            for i, o in enumerate(options(e)[:6])
        ]
        if REPLY_RE.match(" ".join(str(e["ask"]).split())) and len(row) <= 2:
            row.append(core.button(f"{n} 📄 Text", f"ny:{cid}:t"))
        rows += [row[i : i + 3] for i in range(0, len(row), 3)]
    return rows


def split_rows(rows: list[list[dict]]) -> list[list[dict]]:
    return [r for r in rows if r]


def main_view(
    core, facts: dict, new_ids: list, back: str | None, state: dict | None = None
) -> dict:
    gone = set((state or {}).get("parked") or [])
    all_entries = list(enumerate(ledger(core), 1))
    entries = [(n, e) for n, e in all_entries if str(e["id"]) not in gone]
    shown = [(n, e) for n, e in entries if str(e["id"]) in new_ids]
    earlier = len(entries) - len(shown)
    waiting = [e for _, e in all_entries if str(e["id"]) in gone]
    date = facts.get("date") or ""
    monday = (state or {}).get("monday_line") and waiting
    if entries:
        top = f"Needs you ({len(entries)})"
    elif facts.get("checks"):
        top = "Check yourself"
    elif any(int(n) > 0 for m in facts.get("mail") or [] for n in NEED_YOU.findall(m)):
        top = ""  # all-clear would sit above mail that needs the owner
    else:
        top = "Nothing needs you today."
    lines = [f"{date} · {top}".strip(" ·")]
    lines += [f"{n}. {title(e, core)}" for n, e in shown]
    if earlier:
        word = "decision" if earlier == 1 else "decisions"
        lines.append(f"+ {earlier} earlier {word}")
    if monday:
        k = len(waiting)
        lines.append(f"{k} {'decision' if k == 1 else 'decisions'} waiting over a week")
    # Room for the extras is what the ten lines leave after the decisions; the
    # mail line, last in line, is the first to go.
    extras = [facts.get("fyi")] + list(facts.get("checks") or [])[:MAX_CHECKS]
    extras += ["Watch: " + w for w in list(facts.get("watch") or [])[:1]]
    extras += list(facts.get("mail") or [])[:3]
    # The facts are Kit's own words about sources; a fault phrase in one is dropped,
    # since a failed source goes to the crew, never to the card.
    for x in [x for x in extras if x and not cardshape.FAULT.search(x)]:
        if len(lines) < cardshape.MAX_LINES:
            lines.append(core.short(x, 90))
    rows = entry_rows(core, shown)
    if earlier or monday:
        rows.append([core.button(f"Show all ({len(all_entries)})", "ny:all")])
    if back:
        rows.append([core.button("Back", back)])
    return core.finish("\n".join(lines), split_rows(rows), ledger_words=True)


def all_view(core, facts: dict, back: str) -> dict:
    entries = list(enumerate(ledger(core), 1))
    shown = entries[:MAX_ALL]
    lines = [f"{facts.get('date') or ''} · All decisions ({len(entries)})".strip(" ·")]
    lines += [f"{n}. {title(e, core)}" for n, e in shown]
    rows = entry_rows(core, shown)
    rows.append([core.button("Back", back)])
    return core.finish("\n".join(lines), split_rows(rows), ledger_words=True)


def reply_parts(entry: dict) -> dict | None:
    m = REPLY_RE.match(" ".join(str(entry["ask"]).split()))
    return m.groupdict() if m else None


def text_view(core, facts: dict, entry: dict, n: int, back: str) -> dict:
    """The proposed reply word for word, one quote line per `//` part, so the
    owner's Send covers exactly these words. Past the line cap the parts join
    on one line rather than being cut."""
    parts = reply_parts(entry)
    cid = core.callback_id(str(entry["id"]))
    if not parts:
        return main_view(core, facts, [], None, None)
    body = [p.strip() for p in parts["body"].split(" // ") if p.strip()]
    head = [
        f"{n}. Reply to {parts['who']} <{parts['addr']}>",
        f"Re: {parts['subject']}",
    ]
    if len(head) + len(body) > cardshape.MAX_LINES:
        body = [" ".join(body)]
    lines = head + [f"> {p}" for p in body]
    rows = [
        [
            core.button(
                f"{n} {core.short(label(o), OPTION_CUT)}", f"ny:{cid}:{letter(i)}"
            )
            for i, o in enumerate(options(entry)[:3])
        ],
        [core.button("Back", back)],
    ]
    return core.finish("\n".join(lines), rows, ledger_words=True)


def render(core, state: dict, back_to_brief: str | None = None) -> dict:
    """The card for the saved view. `back_to_brief` is the brief's own back
    value when the digest lives in the brief's message."""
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
    return main_view(core, facts, state.get("new_ids") or [], back_to_brief, state)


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
    """Record a sent digest: the decisions printed in full, one ask for every
    decision the card listed, the mail lines shown, and the Monday line."""
    fresh = core.fresh()
    today = ny["date"]
    open_rows = {str(e["id"]): e for e in ledger(core)}
    parked = set(ny.get("parked") or [])
    listed_ids = [i for i in open_rows if i not in parked]
    shown = [
        decision_row(core, open_rows[i])
        for i in ny.get("new_ids") or []
        if i in open_rows
    ]
    mail = ny.get("fresh_mail") or {"shown": [], "present": None}
    present = [f"decision:{i}" for i in open_rows]
    prune = ("decision:",)
    if mail["present"] is not None:
        present += mail["present"]
        prune += ("line:",)
    fresh.commit(
        today,
        shown=shown + mail["shown"],
        listed=[f"decision:{i}" for i in listed_ids],
        present=present,
        prune=prune,
        monday=bool(ny.get("monday_line")),
        directory=ny_dir(core),
    )


def needs_you_script(core) -> Path:
    return core.HERE.parent / "needs-you" / "needs_you.py"


def close_entry(core, entry_id: str, answer: str) -> str | None:
    """Close through the one ledger writer; its error line, or None."""
    res = subprocess.run(
        [
            sys.executable,
            str(needs_you_script(core)),
            "close",
            "--id",
            entry_id,
            "--answer",
            answer,
        ],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return (res.stdout.strip() or res.stderr.strip() or "close failed")[:200]
    return None


def confirm_prompt(entry: dict, kind: str) -> dict:
    """The second prompt's arguments: the mail gate keeps a Send answer only
    when its question names every address the mail goes to."""
    ask = " ".join(str(entry["ask"]).split())
    call = f"(call {entry['id']})"
    if kind == "reply-":
        parts = reply_parts(entry)
        if not parts:
            raise ValueError("the reply entry's ask does not name its address")
        body = "\n".join(p.strip() for p in parts["body"].split(" // ") if p.strip())
        question = f"Send this reply to {parts['addr']}?\n{body}\n{call}"
        return {
            "question": question,
            "options": ["Send", "Skip"],
            "header": "Send mail",
        }
    return {
        "question": f"{ask} {call}",
        "options": ["Add", "Skip"],
        "header": "Add event",
    }
