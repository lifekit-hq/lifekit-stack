"""The shape every Kit message card keeps (docs/message-format.md, "Agent cards").

One module owns the rules: card.py checks a card with it before it is sent, and
the daily unrouted check (scripts/unrouted/unrouted.py) checks what Kit
delivered with it, so the two cannot drift apart.
"""

from __future__ import annotations

import re

MAX_LINES = 10
MAX_CALLBACK_BYTES = 62  # Telegram's 64 minus the 2 bytes OpenClaw keeps
MAX_ROW_BUTTONS = 3

# A reply that starts by narrating the work instead of giving the answer.
WORKING_NOTE = re.compile(
    r"^\W*(let me|let's|i'm going to|i am going to|now (i|let)|first,? (i|let)|"
    r"next,? (i|let)|okay,|alright,|time to|(checking|reading|looking|running|"
    r"fetching|searching)\b)",
    re.IGNORECASE,
)

# A source that failed goes to the crew through Kit's relay; the owner's card
# says only "mail not checked".
FAULT = re.compile(
    r"\b(unavailable|not available|exec denied|denied|failed|failure|error|"
    r"exception|traceback|timed out|timeout|could not|couldn't|cannot)\b|\(assumed\)",
    re.IGNORECASE,
)
ALLOWED_FAULT = re.compile(r"\bmail not checked\b", re.IGNORECASE)


def text_lines(text: str) -> list[str]:
    return [ln for ln in (text or "").splitlines() if ln.strip()]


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
        if FAULT.search(ALLOWED_FAULT.sub("", ln)):
            out.append(f"fault line: {ln.strip()[:60]}")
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
