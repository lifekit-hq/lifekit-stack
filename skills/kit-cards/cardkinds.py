"""The Sunday review, goal check-in, evening journal and AI brief cards.

Same shape as the morning brief (cardshape.py): at most 10 lines in a fixed
order, details behind buttons, every tap redrawing the same Telegram message.
card.py builds them (`build <kind>`), saves the sent message id (`sent --kind`)
and redraws on a tap; this module owns each kind's layout.

State: state/card-<kind>.json holds the facts, the sent message id and a
4-character token. Every callback value ends in that token, so a tap on an
older card of the same kind is answered "stale" instead of redrawing a newer
message with the wrong content.

Callback values (at most 62 bytes): `<prefix>:main:<tok>`,
`<prefix>:v:<view>.<page>:<tok>` and `<prefix>:a:<action>:<tok>`.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import cardshape
from cardshape import button, short

LINE_CUT = 110


class Refused(Exception):
    """The card breaks the shape; the message names each fault."""


# Fixed order of the one-line facts under the head. A fact is a string or a
# list of strings; an absent or empty one is left out. views: (fact key whose
# list is the detail, button label, title). actions: (name, button label, line
# the card shows once pressed).
KINDS = {
    "sunday": {
        "prefix": "sun",
        "head": "Sunday review",
        "lines": ["gym", "food", "floors", "body", "meals", "week", "intents"],
        "views": [
            ("shopping", "🛒 Shopping list", "Shopping list"),
            ("journal", "📓 Journal", "Journal"),
            ("experiments", "🧪 Experiments", "Experiments"),
        ],
        "actions": [],
    },
    "checkin": {
        "prefix": "chk",
        "head": "Goal check-in",
        "lines": ["goal", "days_left", "last_week", "ask"],
        "views": [("history", "📈 Past weeks", "Past weeks")],
        "actions": [],
    },
    "journal": {
        "prefix": "jrn",
        "head": "Evening journal",
        "lines": ["prompt"],
        "views": [],
        "actions": [("skip", "Skip tonight", "Skipped tonight.")],
    },
    "aibrief": {
        "prefix": "ai",
        "head": "AI brief",
        "lines": [],
        "views": [],  # one per topic, from the facts
        "actions": [],
    },
}
PREFIXES = {k["prefix"]: name for name, k in KINDS.items()}


def state_path(state_dir: Path, kind: str) -> Path:
    return state_dir / f"card-{kind}.json"


def token(facts: dict) -> str:
    raw = json.dumps(facts, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(raw.encode()).hexdigest()[:4]


def as_list(value) -> list[str]:
    if value is None:
        return []
    items = value if isinstance(value, list) else [value]
    return [short(x, LINE_CUT) for x in items if str(x).strip()]


def head_line(kind: str, facts: dict) -> str:
    date = str(facts.get("date") or "").strip()
    name = KINDS[kind]["head"]
    return f"{name} · {date}" if date else name


def topic_views(facts: dict) -> list[tuple[str, str, str, list[list[str]]]]:
    """The AI brief's detail views, one per topic: each item is a group of
    lines (the bullet, its own link, an optional Proposal) that paging never
    splits."""
    out = []
    for i, t in enumerate(facts.get("topics") or []):
        groups = []
        for it in t.get("items") or []:
            g = [f"• {short(it.get('text', ''), 150)}"]
            if it.get("link"):
                g.append(str(it["link"]).strip())
            if it.get("proposal"):
                g.append(f"  Proposal: {short(it['proposal'], 150)}")
            groups.append(g)
        if groups:
            out.append(
                (
                    f"t{i}",
                    f"{short(t.get('name', ''), 14)} ({len(groups)})",
                    str(t.get("name", "")),
                    groups,
                )
            )
    return out


def views_of(kind: str, facts: dict) -> list[tuple[str, str, str, list[list[str]]]]:
    if kind == "aibrief":
        return topic_views(facts)
    out = []
    for key, label, title in KINDS[kind]["views"]:
        lines = as_list(facts.get(key))
        if lines:
            out.append((key, label, title, [[x] for x in lines]))
    return out


def main_lines(kind: str, facts: dict) -> list[str]:
    lines = [head_line(kind, facts)]
    if kind == "aibrief":
        for _, _, name, groups in topic_views(facts):
            lines.append(
                f"{short(name, 30)} ({len(groups)}): {short(groups[0][0].lstrip('• '), 70)}"
            )
    else:
        for key in KINDS[kind]["lines"]:
            lines += as_list(facts.get(key))
    return lines[: cardshape.MAX_LINES]


def page_of(
    kind: str, facts: dict, view: str, page: int
) -> tuple[list[str], bool] | None:
    """The detail page's lines (head, title, whole groups up to the line cap)
    and whether another page follows."""
    found = next((v for v in views_of(kind, facts) if v[0] == view), None)
    if not found:
        return None
    _, _, title, groups = found
    pages: list[list[str]] = [[]]
    for g in groups:
        if len(pages[-1]) + len(g) > cardshape.MAX_LINES - 2 and pages[-1]:
            pages.append([])
        pages[-1] += g[: cardshape.MAX_LINES - 2]
    if page >= len(pages):
        return None
    return [head_line(kind, facts), title, *pages[page]], page + 1 < len(pages)


def finish(text: str, rows: list[list[dict]], ledger_words: bool = False) -> dict:
    presentation = (
        {"blocks": [{"type": "buttons", "buttons": r} for r in rows]} if rows else None
    )
    check = cardshape.message_faults if ledger_words else cardshape.card_faults
    faults = check(text) + cardshape.presentation_faults(presentation)
    if faults:
        raise Refused("; ".join(faults))
    out = {"content": text}
    if presentation:
        out["presentation"] = presentation
    return out


def render(kind: str, state: dict) -> dict:
    facts, tok, prefix = state["facts"], state["tok"], KINDS[kind]["prefix"]
    view = state.get("view") or "main"
    if view.startswith("done:"):
        shown = next(a[2] for a in KINDS[kind]["actions"] if a[0] == view[5:])
        return finish("\n".join([head_line(kind, facts), shown]), [])
    if view != "main":
        name, _, page = view.partition(".")
        got = page_of(kind, facts, name, int(page or 0))
        if got:
            lines, more = got
            n = int(page or 0)
            row = []
            if n:
                row.append(button("‹ Prev", f"{prefix}:v:{name}.{n - 1}:{tok}"))
            row.append(button("Back", f"{prefix}:main:{tok}"))
            if more:
                row.append(button("Next ›", f"{prefix}:v:{name}.{n + 1}:{tok}"))
            return finish("\n".join(lines), [row])
    buttons = [
        button(label, f"{prefix}:v:{name}.0:{tok}")
        for name, label, _, _ in views_of(kind, facts)
    ] + [
        button(label, f"{prefix}:a:{name}:{tok}")
        for name, label, _ in KINDS[kind]["actions"]
    ]
    return finish("\n".join(main_lines(kind, facts)), cardshape.rows_of(buttons))


def all_views(kind: str, state: dict):
    """Every state the card can show: the main view, each detail page and each
    closed state, so a fault in a detail refuses at build time, while Kit can
    still shorten the facts, and never on the owner's tap."""
    yield "main"
    for name, _, _, _ in views_of(kind, state["facts"]):
        page = 0
        while True:
            yield f"{name}.{page}"
            got = page_of(kind, state["facts"], name, page)
            if not got or not got[1]:
                break
            page += 1
    for name, _, _ in KINDS[kind]["actions"]:
        yield f"done:{name}"


def build(kind: str, facts: dict, state_dir: Path, write_json) -> dict:
    state = {
        "facts": facts,
        "tok": token(facts),
        "view": "main",
        "chat_id": None,
        "message_id": None,
    }
    card = render(kind, state)
    for view in all_views(kind, state):
        render(kind, {**state, "view": view})
    write_json(state_path(state_dir, kind), state)
    return card


def tap(kind: str, parts: list[str], state_dir: Path, read_json, write_json) -> dict:
    """The edit arguments a tap on a `<prefix>:...` callback means, or a
    `stale`/`unchanged` answer. Raises ValueError for a value it does not know."""
    state = read_json(state_path(state_dir, kind), None)
    if not state or not state.get("message_id"):
        raise ValueError("no sent card is saved")
    if parts[-1] != state["tok"]:
        return {"stale": True, "answer": "That card is from an earlier message."}
    verb = parts[1]
    if verb == "main" and len(parts) == 3:
        state["view"] = "main"
    elif verb == "v" and len(parts) == 4:
        name, _, page = parts[2].partition(".")
        if not page_of(kind, state["facts"], name, int(page or 0)):
            return {"unchanged": True, "answer": "Nothing more on this card."}
        state["view"] = parts[2]
    elif (
        verb == "a"
        and len(parts) == 4
        and any(a[0] == parts[2] for a in KINDS[kind]["actions"])
    ):
        state["view"] = f"done:{parts[2]}"
    else:
        raise ValueError(f"unknown {parts[0]} tap: {':'.join(parts)[:40]}")
    write_json(state_path(state_dir, kind), state)
    card = render(kind, state)
    return {
        "action": "edit",
        "chatId": state["chat_id"],
        "messageId": state["message_id"],
        **card,
        "answer": "",
    }
