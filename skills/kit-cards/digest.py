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


def seen_path(core) -> Path:
    return core.state_dir() / "ny-seen.json"


def ledger(core) -> list[dict]:
    import os

    env = os.environ.get("NEEDS_YOU_DIR")
    path = (Path(env) if env else core.workspace() / "needs-you") / "open.json"
    rows = core.read_json(path, [])
    rows = [r for r in rows if isinstance(r, dict) and r.get("id") and r.get("ask")]
    return sorted(rows, key=lambda r: str(r.get("opened") or ""))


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


def main_view(core, facts: dict, new_ids: list, back: str | None) -> dict:
    entries = list(enumerate(ledger(core), 1))
    shown = [(n, e) for n, e in entries if str(e["id"]) in new_ids]
    earlier = len(entries) - len(shown)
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
    lines += [f"{n}. {title(e, core)}" for n, e in shown]
    if earlier:
        word = "decision" if earlier == 1 else "decisions"
        lines.append(f"+ {earlier} earlier {word}")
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
    if earlier:
        rows.append([core.button(f"Show all ({len(entries)})", "ny:all")])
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
        return main_view(core, facts, [], None)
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
    return main_view(core, facts, state.get("new_ids") or [], back_to_brief)


def mark_seen(core, ids: list, today: str) -> None:
    seen = core.read_json(seen_path(core), {})
    open_ids = {str(e["id"]) for e in ledger(core)}
    seen = {k: d for k, d in seen.items() if k in open_ids}
    for i in ids:
        seen.setdefault(str(i), today)
    core.write_json(seen_path(core), seen)


def new_ids(core) -> list[str]:
    """The decisions no card has shown yet, oldest first, as many as a card
    shows in full; the rest of the ledger is counted as earlier."""
    seen = core.read_json(seen_path(core), {})
    return [str(e["id"]) for e in ledger(core) if str(e["id"]) not in seen][:MAX_NEW]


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
