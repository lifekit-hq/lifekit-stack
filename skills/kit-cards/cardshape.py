"""The shape every Kit message card keeps (docs/message-format.md, "Agent cards").

One module owns the rules: card.py checks a card with it before it is sent,
card.py stop checks each of Kit's chat replies with it before it leaves
(reply_faults), and the daily unrouted check (scripts/unrouted/shape.py) checks
what Kit delivered with it, so they cannot drift apart. It also owns the message
tool arguments of every redraw (edit_call), so each card's edit names its chat
the same way.
"""

from __future__ import annotations

import re

MAX_LINES = 10
# A reply's word budget, Kit's SOUL.md "Answer shape" rule 2 (the reply-shape
# block, defaults/agents/shared/reply-shape.md).
MAX_WORDS = 75
MAX_CALLBACK_BYTES = 62  # Telegram's 64 minus the 2 bytes OpenClaw keeps
MAX_ROW_BUTTONS = 3

# A reply that starts by narrating the work instead of giving the answer.
WORKING_NOTE = re.compile(
    r"^\W*(let me|let's|i'm going to|i am going to|now (i|let)|first,? (i|let)|"
    r"next,? (i|let)|okay,|alright,|time to|(checking|reading|looking|running|"
    r"fetching|searching)\b)",
    re.IGNORECASE,
)

# The brief's own failure phrases. A source that failed goes to the crew through
# Kit's relay; the owner's card says only "mail not checked". Words such as
# "failed" or "error" are not here: a real mail ("Bank: payment failed") needs them.
FAULT = re.compile(
    r"\b(unavailable|not available|exec denied|sign-in expired|traceback)\b|\(assumed\)",
    re.IGNORECASE,
)


# A Telegram rich message folds a <details> body shut: only its <summary> is
# read until the owner opens it, so the body does not count toward MAX_LINES.
DETAILS = re.compile(r"<details>(.*?)</details>", re.IGNORECASE | re.DOTALL)
SUMMARY = re.compile(r"<summary>(.*?)</summary>", re.IGNORECASE | re.DOTALL)


def visible_text(text: str) -> str:
    def folded(m: re.Match) -> str:
        found = SUMMARY.search(m.group(1))
        return found.group(1) if found else ""

    return DETAILS.sub(folded, text or "")


def text_lines(text: str) -> list[str]:
    return [ln for ln in visible_text(text).splitlines() if ln.strip()]


def message_faults(text: str) -> list[str]:
    """What any Kit message must not do: run past the line cap or open with
    working notes."""
    out = []
    lines = text_lines(text)
    if len(lines) > MAX_LINES:
        out.append(f"{len(lines)} lines, at most {MAX_LINES}")
    if lines and WORKING_NOTE.match(lines[0]):
        out.append("opens with working notes")
    return out


def card_faults(text: str) -> list[str]:
    """A card's own rules on top of the message rules: no fault lines."""
    out = message_faults(text)
    for ln in text_lines(text):
        if FAULT.search(ln):
            out.append(f"fault line: {ln.strip()[:60]}")
    return out


# The owner's words that lift the word budget (SOUL.md rule 2: more words "only
# when the owner asks").
DEPTH_ASK = re.compile(r"\b(details?|deep[- ]?dive|why)\b", re.IGNORECASE)
TAG = re.compile(r"</?[a-z][^>]*>", re.IGNORECASE)


def word_count(text: str) -> int:
    """Words the owner can read, a folded <details> body included: folding a
    long reply shut does not make it short. A token with no letter or digit,
    such as a bullet's "-", is not a word."""
    return sum(1 for tok in TAG.sub(" ", text or "").split() if re.search(r"\w", tok))


def reply_faults(text: str, asked: str = "") -> list[str]:
    """card.py check's faults plus the word budget, which the owner's own
    words (`asked`) lift when they ask for depth."""
    out = card_faults(text)
    words = word_count(text)
    if words > MAX_WORDS and not DEPTH_ASK.search(asked or ""):
        out.append(f"{words} words, at most {MAX_WORDS}")
    return out


def presentation_faults(presentation: dict | None) -> list[str]:
    """Button rows: one `buttons` block per row, at most 3 buttons, each
    callback value at most 62 bytes."""
    out = []
    for block in (presentation or {}).get("blocks", []):
        buttons = block.get("buttons", [])
        if len(buttons) > MAX_ROW_BUTTONS:
            out.append(f"{len(buttons)} buttons in a row, at most {MAX_ROW_BUTTONS}")
        for b in buttons:
            value = (b.get("action") or {}).get("value", "")
            if len(value.encode("utf-8")) > MAX_CALLBACK_BYTES:
                out.append(
                    f"callback value over {MAX_CALLBACK_BYTES} bytes: {value[:30]}"
                )
    return out


LABEL_CUT = 22


def short(text: str, n: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def button(label: str, value: str) -> dict:
    return {
        "label": short(label, LABEL_CUT),
        "action": {"type": "callback", "value": value},
    }


def edit_call(state: dict, card: dict, answer: str, **extra) -> dict:
    """The message tool's arguments that redraw a sent card in place.

    target names the card's chat: in a cron run OpenClaw (2026.12.14) refuses a
    message edit with no target ("Explicit message target required for this
    run"), and chatId does not count as one. chatId stays because Telegram's
    edit reads it first; the two always name the same chat.
    """
    return {
        "action": "edit",
        "target": state["chat_id"],
        "chatId": state["chat_id"],
        "messageId": state["message_id"],
        "content": card["content"],
        **({"presentation": card["presentation"]} if "presentation" in card else {}),
        "answer": answer,
        **extra,
    }


def rows_of(buttons: list[dict]) -> list[list[dict]]:
    return [
        buttons[i : i + MAX_ROW_BUTTONS]
        for i in range(0, len(buttons), MAX_ROW_BUTTONS)
    ]
