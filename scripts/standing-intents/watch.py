#!/usr/bin/env python3
"""Print the owner's live standing intents as a watch list for a scheduled run.

OpenClaw matches a standing intent only on a user chat turn (memory-core's
prompt hook returns early for any other trigger), so new mail, a calendar entry
or a finance event found by a scheduled run never reaches it. The runs that read
those (Kit's today brief, the needs-you digest, the ledger-pulse gate) get this
list instead and name a match in what they already deliver (docs/runbook.md,
"The watch list: standing intents in scheduled runs").

    watch.py

First line of the answer, the protocol its three callers read:
  WATCH none           no intent is live
  WATCH list           the watch list follows, ready to add to a run's message
  WATCH fault: <why>   a store could not be read, or none has the table (exit 1)

Read-only: it opens every agent's own store (agents/<id>/agent/
openclaw-agent.sqlite under OPENCLAW_STATE_DIR) read-only and never spends a
fire, so the chat matcher's budget and cooldown stay as they are. Stdlib only.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

STATE = Path(os.environ.get("OPENCLAW_STATE_DIR", "/home/node/.openclaw"))
# OpenClaw's lifecycle states that can still fire; `fired` waits out its
# cooldown and arms again. `done`, `cancelled` and `expired` never fire.
LIVE = ("pending", "armed", "fired")
NAMES = {"kit": "Kit", "finance": "Ledger"}
TZ = ZoneInfo("Europe/Dublin")
MAX_ITEMS = 20
MAX_TEXT = 200
HEADER = (
    "Watch list: standing intents the owner set. Check everything this run read,"
    " not only what it reports, against each item. An item matches when one thing"
    " read (a mail, an event, a finding) holds every word of one of its triggers,"
    " in any letter case, as whole words. Name each match once, as one line"
    " 'Watch: <the item's text> (<what matched, in a few words>)', at most 3 such"
    " lines in all, and take no other step for it."
)


class Fault(RuntimeError):
    pass


def short(text: str, limit: int = MAX_TEXT) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def triggers(raw: str) -> list[str]:
    """The trigger entries as OpenClaw stores them: a JSON array of strings."""
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(value, list):
        return []
    return [short(t, 60) for t in value if isinstance(t, str) and t.strip()]


def live_intents(state: Path, now_ms: int) -> list[dict]:
    """Every agent's intents that can still fire, soonest-ending first."""
    agents = state / "agents"
    if not agents.is_dir():
        raise Fault(f"no agents directory in {state}")
    found, tables = [], 0
    for store in sorted(agents.glob("*/agent/openclaw-agent.sqlite")):
        agent = store.parent.parent.name
        try:
            db = sqlite3.connect(
                f"{store.resolve().as_uri()}?mode=ro", uri=True, timeout=1
            )
        except sqlite3.Error as e:
            raise Fault(f"{agent}: {e}") from e
        try:
            has = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table'"
                " AND name = 'standing_intents'"
            ).fetchone()
            if not has:
                continue
            tables += 1
            rows = db.execute(
                "SELECT description, trigger_keywords, expires_at"
                " FROM standing_intents"
                f" WHERE status IN ({','.join('?' * len(LIVE))}) AND expires_at > ?",
                (*LIVE, now_ms),
            ).fetchall()
        except sqlite3.Error as e:
            raise Fault(f"{agent}: {e}") from e
        finally:
            db.close()
        for description, keywords, expires_at in rows:
            words = triggers(keywords)
            if words:
                found.append(
                    {
                        "agent": NAMES.get(agent, agent),
                        "text": short(description),
                        "triggers": words,
                        "until": expires_at,
                    }
                )
    if not tables:
        # Every store lacking the table is a renamed table, not an empty list.
        raise Fault("no agent store has a standing_intents table")
    return sorted(found, key=lambda i: i["until"])


def render(items: list[dict]) -> str:
    lines = ["WATCH list", HEADER]
    for n, item in enumerate(items[:MAX_ITEMS], 1):
        when = " or ".join(f'"{t}"' for t in item["triggers"])
        until = datetime.fromtimestamp(item["until"] / 1000, TZ)
        lines.append(
            f"{n}. When {when} comes up: {item['text']}"
            f" ({item['agent']}, until {until:%a %d %b})"
        )
    if len(items) > MAX_ITEMS:
        lines.append(f"+{len(items) - MAX_ITEMS} more, ending later, not listed")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    if argv:
        print("usage: watch.py", file=sys.stderr)
        return 2
    try:
        items = live_intents(STATE, int(time.time() * 1000))
    except Fault as e:
        print(f"WATCH fault: {short(e, 160)}")
        return 1
    print(render(items) if items else "WATCH none")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
