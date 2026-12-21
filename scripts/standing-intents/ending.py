#!/usr/bin/env python3
"""Print one line naming the live standing intents that end within N days.

Read by the Sunday review (scripts/cron/messages/sunday-review-intents-block.md)
so the owner can say "renew". The `intent` tool is closed to a scheduled run (it
needs the owner's chat authority) and OpenClaw ships no CLI or gateway method
that lists intents, so this reads each agent's own SQLite store read-only.

    ending.py [--days 7] [--now <epoch ms>] [store.sqlite ...]

Without stores it reads Kit's and Ledger's in the gateway state dir. Prints
nothing when no live intent ends in the window; exits 1 when a store cannot be
read, so the review skips the line instead of saying there are none.
"""

import argparse
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

STATE = Path("/home/node/.openclaw/agents")
DEFAULT_STORES = [STATE / a / "agent/openclaw-agent.sqlite" for a in ("kit", "finance")]
NAMES = {"kit": "Kit", "finance": "Ledger"}
# Statuses that can still fire; `fired` waits out its cooldown, then re-arms.
LIVE = ("pending", "armed", "fired")
TZ = ZoneInfo("Europe/Dublin")


def agent_of(store: Path) -> str:
    """The agent id from .../agents/<id>/agent/openclaw-agent.sqlite."""
    return store.parent.parent.name


def ending(store: Path, now_ms: int, until_ms: int) -> list[tuple[int, str, str]]:
    db = sqlite3.connect(f"file:{store}?mode=ro", uri=True)
    try:
        rows = db.execute(
            "SELECT expires_at, description FROM standing_intents "
            f"WHERE status IN ({','.join('?' * len(LIVE))}) "
            "AND expires_at > ? AND expires_at <= ? ORDER BY expires_at",
            (*LIVE, now_ms, until_ms),
        ).fetchall()
    finally:
        db.close()
    who = NAMES.get(agent_of(store), agent_of(store))
    return [(at, who, text) for at, text in rows]


def short(text: str, limit: int = 80) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--now", type=int, default=None, help="epoch ms, for tests")
    ap.add_argument("stores", nargs="*", type=Path)
    args = ap.parse_args()
    now_ms = args.now if args.now is not None else int(time.time() * 1000)
    until_ms = now_ms + args.days * 86_400_000
    found = []
    try:
        for store in args.stores or DEFAULT_STORES:
            found += ending(store, now_ms, until_ms)
    except sqlite3.Error as e:
        print(f"cannot read the intents store: {e}", file=sys.stderr)
        return 1
    if not found:
        return 0
    found.sort()
    parts = [
        f"{short(text)} ({who}, until {datetime.fromtimestamp(at / 1000, TZ):%a %d %b})"
        for at, who, text in found
    ]
    print(f"Intents ending this week: {'; '.join(parts)}. Say 'renew' to keep one.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
