#!/usr/bin/env python3
"""The rehearsal's checks of the kept parts that read OpenClaw's undocumented
internals, run on the copy scripts/rehearse-openclaw-bump.sh made. They run in
the candidate image with no network, on the copy's own state, and with no model
turn: nothing here reaches the live gateway or a chat, and no check sends.

    check.py

One line per check on stdout: `<check> ok`, or `<check> failed: <why>`. The
<why> is a fixed phrase, never a value read from the state. A check that prints
no line counts as failed on the host.

  standing-intents   scripts/standing-intents/watch.py and ending.py read every
                     agent's standing_intents table
  unrouted-sessions  scripts/unrouted/chats.mjs reads every agent's session
                     transcript tables (node:sqlite, read-only)
  stop-hook          the Stop hook command the image's managed settings declare
                     runs kit-cards card.py stop on a recorded owner turn: a reply
                     over the line budget is blocked, a short one passes
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

STATE = Path(os.environ.get("OPENCLAW_STATE_DIR", "/home/node/.openclaw"))
STANDING = Path("/checks/standing")
CHATS = Path("/checks/chats.mjs")
FIXTURES = Path("/checks/fixtures")
MANAGED = Path("/etc/claude-code/managed-settings.json")
KIT_WORKSPACE = STATE / "agents/kit/workspace"
WINDOW_MS = 7 * 24 * 3600 * 1000
TIMEOUT = 300


def standing_intents() -> tuple[bool, str]:
    watch = subprocess.run(
        [sys.executable, "-B", str(STANDING / "watch.py")],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
    )
    first = watch.stdout.split("\n", 1)[0].strip()
    if watch.returncode != 0 or first not in ("WATCH none", "WATCH list"):
        return False, "watch.py did not answer with a protocol word"
    ending = subprocess.run(
        [sys.executable, "-B", str(STANDING / "ending.py")],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
    )
    if ending.returncode != 0:
        return False, "ending.py could not read the intents store"
    return True, ""


def unrouted_sessions() -> tuple[bool, str]:
    if not list((STATE / "agents").glob("*/agent/openclaw-agent.sqlite")):
        return False, "no agent store in the copy"
    now = int(time.time() * 1000)
    env = {**os.environ, "SINCE_MS": str(now - WINDOW_MS), "UNTIL_MS": str(now)}
    with CHATS.open("rb") as src:
        r = subprocess.run(
            ["node", "--input-type=module", "-"],
            stdin=src,
            capture_output=True,
            text=True,
            env=env,
            timeout=TIMEOUT,
        )
    if r.returncode != 0:
        return False, f"chats.mjs exited {r.returncode}"
    for line in r.stdout.splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            return False, "chats.mjs printed a line that is not a record"
        if not isinstance(rec, dict) or rec.get("role") not in ("user", "assistant"):
            return False, "chats.mjs printed a record without a role"
    return True, ""


def stop_hook() -> tuple[bool, str]:
    try:
        settings = json.loads(MANAGED.read_text(encoding="utf-8"))
        commands = [
            h["command"]
            for group in settings["hooks"]["Stop"]
            for h in group["hooks"]
            if h.get("type") == "command"
        ]
    except (OSError, ValueError, KeyError, TypeError):
        return False, "managed settings have no readable Stop hook"
    if not commands:
        return False, "managed settings declare no Stop command"
    transcript = FIXTURES / "owner-turn.jsonl"
    prompt_id = next(
        rec["promptId"]
        for rec in (json.loads(ln) for ln in transcript.read_text().splitlines())
        if rec.get("type") == "user"
    )
    hook = json.loads((FIXTURES / "stop-input.json").read_text(encoding="utf-8"))
    hook.update(
        cwd=str(KIT_WORKSPACE), transcript_path=str(transcript), prompt_id=prompt_id
    )
    # The fixture's draft is 14 lines, over the reply budget: the hook must block
    # it. A one-line answer passes, so a hook that blocks everything fails too.
    over = json.dumps(hook)
    short = json.dumps({**hook, "last_assistant_message": "Done."})
    for cmd in commands:
        blocked = subprocess.run(
            ["sh", "-c", cmd],
            input=over,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
        ).stdout
        passed = subprocess.run(
            ["sh", "-c", cmd],
            input=short,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
        ).stdout
        try:
            decision = json.loads(blocked).get("decision")
        except ValueError:
            decision = None
        if decision != "block":
            return False, "the Stop hook did not block a reply over the budget"
        if passed.strip():
            return False, "the Stop hook blocked a one-line reply"
    return True, ""


CHECKS = (
    ("standing-intents", standing_intents),
    ("unrouted-sessions", unrouted_sessions),
    ("stop-hook", stop_hook),
)


def main() -> int:
    failed = 0
    for name, fn in CHECKS:
        try:
            ok, why = fn()
        except Exception as e:  # a crashed check is a failed check, with its type
            ok, why = False, f"crashed with {type(e).__name__}"
        print(f"{name} ok" if ok else f"{name} failed: {why}", flush=True)
        failed += not ok
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
