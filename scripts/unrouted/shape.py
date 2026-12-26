"""The unrouted check's Kit message shape pass: Kit messages over
cardshape.MAX_LINES lines or opening with working notes. Its own module because
unrouted.py may not grow (the file-size exceptions in .github/workflows/ci.yml).
"""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path
from typing import Any

# The one owner of the card shape rules (skills/kit-cards/cardshape.py), so what
# Kit's card script refuses and what this check flags cannot drift apart.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "kit-cards"))
import cardshape  # noqa: E402

SMOKE_SESSION_RE = re.compile(r":explicit:deploy-smoke-")
CRON_SESSION_RE = re.compile(r":cron:")
# A button tap reaches the agent as an owner message; it is not an ask.
TAP_RE = re.compile(r"^\s*callback_data:")


def _fingerprint(day: str, session_key: str) -> str:
    """One filing per Kit session and day, built from the session and the day, never the words."""
    h = hashlib.sha256(f"kit|{day}|{session_key}|shape".encode()).hexdigest()
    return f"unrouted-kit-{day}-{h[:10]}"


def is_tap(m: dict[str, Any]) -> bool:
    return m.get("role") == "user" and bool(TAP_RE.match(str(m.get("text") or "")))


def shape_items(messages: list[dict[str, Any]], day: str) -> list[dict[str, Any]]:
    """Kit's messages of the day that break the message shape: more than
    cardshape.MAX_LINES lines, or opening with working notes. Cron runs count
    (the morning brief is one); the owner's own messages and other agents do not.
    A scheduled run delivers only its final reply, so only its last text counts,
    and a deploy smoke turn reaches no one. One item per Kit session and day, so a
    chatty session is filed once; its fingerprint is built from the session and
    the day, never from the words."""
    by_session: dict[str, list[tuple[str, str]]] = {}
    chan: dict[str, str] = {}
    last_cron: dict[str, dict[str, Any]] = {}
    for m in sorted(messages, key=lambda m: str(m.get("ts") or "")):
        if m.get("agent") != "kit" or m.get("role") != "assistant":
            continue
        key = str(m.get("session_key") or "")
        if SMOKE_SESSION_RE.search(key):
            continue
        if CRON_SESSION_RE.search(key):
            last_cron[key] = m
    for m in messages:
        if m.get("agent") != "kit" or m.get("role") != "assistant":
            continue
        key = str(m.get("session_key") or "")
        if SMOKE_SESSION_RE.search(key) or (
            CRON_SESSION_RE.search(key) and last_cron.get(key) is not m
        ):
            continue
        faults = cardshape.message_faults(str(m.get("text") or ""))
        if not faults:
            continue
        chan.setdefault(key, str(m.get("channel") or ""))
        by_session.setdefault(key, []).append((str(m.get("ts") or ""), faults[0]))
    out = []
    for key, hits in sorted(by_session.items()):
        hits.sort()
        out.append(
            {
                "agent": "kit",
                "channel": chan[key],
                "day": day,
                "at": hits[0][0],
                "ask_at": hits[0][0],
                "kind": "shape",
                "quote": f"{len(hits)} message(s): {hits[0][1]}",
                "receipt": None,
                "receipt_cited": None,
                "routed": False,
                "fingerprint": _fingerprint(day, key),
            }
        )
    return out


def door_item(item: dict[str, Any], thread: str, where: str) -> dict[str, Any]:
    """The Inbox filing of a shape item: names the agent, the day and the thread,
    never the words or the session key, which carries the owner's chat id."""
    return {
        "project": "fleet",
        "title": f"Kit message too long or opening with working notes ({item['day']}):"
        " read the thread on the host",
        "body": "\n".join(
            [
                "The daily unrouted check found Kit messages over"
                f" {cardshape.MAX_LINES} lines or opening with working notes"
                " (docs/message-format.md, Agent cards).",
                f"The words stay on the host: read the thread, or {where}.",
                "",
                f"- agent: {item['agent']}",
                f"- day: {item['day']}",
                f"- thread: {thread}",
            ]
        ),
        "fingerprint": item["fingerprint"],
        "envelope": {
            "origin": f"unrouted-check/{item['agent']}",
            "owner": "firstmate",
            "class": "unclear",
            "acceptance": "Kit's message keeps the card shape: at most"
            f" {cardshape.MAX_LINES} lines, the answer first",
            "thread": thread,
        },
    }
