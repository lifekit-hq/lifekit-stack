#!/usr/bin/env python3
"""a2a_threads.py - print the open A2A threads for the fleet publisher.

The publisher's FLEET_A2A_CMD (README "Stalled items"): a JSON list of
`{thread, owner, deadline, last_turn, state}`, one per open thread. The threads
are the shared A2A envelopes (defaults/agents/shared/a2a-envelope.md) agents
send each other with `sessions_send`; they live only in the gateway's session
records, so this reads them through the openclaw CLI inside the production
gateway container (found by its compose labels): `openclaw sessions list` for
the sessions, `openclaw gateway call sessions.get` for each one's messages.
Both are reads. It never opens the config file or a session file, and writes
nothing but its own cache.

Each CLI call takes seconds (the installed CLI measured 7 s to start, about
12 s per `sessions.get`, 17-19 s for `sessions list`), far beyond what the
publisher's 50 s status build can spend, so the work is split in two. `--refresh`
(run by lifekit-fleet-a2a.timer every 10 minutes) does the CLI reads: it lists the
sessions, then re-reads the ones that are new or changed, newest first, until
--budget seconds are spent, keeping each session's envelopes beside its
`updatedAt` in the cache (--cache, saved after every session so a killed run
keeps its progress). Without `--refresh` (what FLEET_A2A_CMD runs) the command
only reads that cache, and never touches the gateway. A thread's fields
come from its envelopes in time order: `owner` and `deadline` from the latest
that carry one, `last_turn` from the latest envelope of any kind, `state` from
the latest status an envelope carries (an ack's `state`, or a `type` that is an
A2A state name), else `submitted`. Closed threads (completed, failed, canceled,
rejected) are not printed.

A session whose read fails counts as attempted: the cache records it as skipped
with its reason and the time, keeps its earlier turns, and retries it only after
an hour, behind the sessions that were not skipped. Until a refresh has attempted
every session in the window once, the cache is not filled: reading exits nonzero
with a one-line reason on stderr and prints nothing, so the publisher reports the
source unreadable rather than empty. So does a cache in which more than a quarter
of the sessions are skipped (SKIPPED_MAX_SHARE): one bad session reads on, a
systemic read failure does not pass as no open threads. Every refresh that finishes stamps the cache
with its time, and reading a cache not refreshed in the last hour does the same
(stale): frozen threads are never served as current. A failed refresh with no
filled cache leaves it unfilled, and one with a filled cache leaves it answering
until it goes stale.

  python3 a2a_threads.py --cache <file> [--refresh [--budget 420] [--window-days 30]]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Iterator

GATEWAY_LABELS = (
    "label=com.docker.compose.project=openclaw",
    "label=com.docker.compose.service=openclaw-gateway",
    "label=com.docker.compose.oneoff=False",
    "label=com.docker.compose.project.working_dir="
    + os.environ.get("OPENCLAW_GATEWAY_WORKDIR", "/srv/lifekit-stack/compose/openclaw"),
)
STATES = (
    "submitted",
    "working",
    "input-required",
    "auth-required",
    "completed",
    "failed",
    "canceled",
    "rejected",
)
CLOSED = ("completed", "failed", "canceled", "rejected")
MESSAGES = 200
LIST_TIMEOUT = 40
CALL_TIMEOUT = 20
MAX_DEPTH = 6
CACHE_VERSION = 1
RETRY_AFTER = 3600
STALE_AFTER = 3600
SKIPPED_MAX_SHARE = 0.25


def gateway() -> str:
    found = subprocess.run(
        ["docker", "ps", "-q", *(a for f in GATEWAY_LABELS for a in ("--filter", f))],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    ).stdout.split()
    if len(found) != 1:
        raise RuntimeError(f"{len(found)} openclaw gateway containers running")
    return found[0]


def openclaw(container: str, *args: str, timeout: float = CALL_TIMEOUT) -> Any:
    out = subprocess.run(
        ["docker", "exec", container, "openclaw", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
    ).stdout
    return json.loads(out)


def list_sessions(container: str, window_days: int) -> list[dict[str, Any]]:
    doc = openclaw(
        container,
        "sessions",
        "list",
        "--all-agents",
        "--json",
        "--limit",
        "all",
        "--active",
        str(window_days * 24 * 60),
        timeout=LIST_TIMEOUT,
    )
    sessions = doc.get("sessions") if isinstance(doc, dict) else None
    if not isinstance(sessions, list):
        raise ValueError("sessions list has no sessions")
    return [
        s
        for s in sessions
        if isinstance(s, dict)
        and isinstance(s.get("key"), str)
        and isinstance(s.get("updatedAt"), (int, float))
    ]


def session_messages(container: str, key: str, timeout: float) -> list[Any]:
    doc = openclaw(
        container,
        "gateway",
        "call",
        "sessions.get",
        "--json",
        "--params",
        json.dumps({"key": key, "limit": MESSAGES}),
        timeout=timeout,
    )
    messages = doc.get("messages") if isinstance(doc, dict) else None
    if not isinstance(messages, list):
        raise ValueError("sessions.get has no messages")
    return messages


def strings(node: Any, depth: int = 0) -> Iterator[str]:
    """Every string leaf of a message: its text, or a tool call's arguments."""
    if isinstance(node, str):
        yield node
    elif depth < MAX_DEPTH and isinstance(node, dict):
        for value in node.values():
            yield from strings(value, depth + 1)
    elif depth < MAX_DEPTH and isinstance(node, list):
        for value in node:
            yield from strings(value, depth + 1)


def envelopes_in(text: str, depth: int = 0) -> Iterator[dict[str, Any]]:
    """The A2A envelopes embedded in one string: JSON objects carrying
    `"a2a"` and a thread id, found by decoding from each `{`, and one level of
    a string that is itself JSON (a tool call's arguments)."""
    if "a2a" not in text:
        return
    decoder = json.JSONDecoder()
    at = text.find("{")
    while at != -1:
        try:
            obj, end = decoder.raw_decode(text, at)
        except ValueError:
            at = text.find("{", at + 1)
            continue
        if (
            isinstance(obj, dict)
            and obj.get("a2a")
            and isinstance(obj.get("thread"), str)
        ):
            yield obj
        elif depth < MAX_DEPTH:
            for leaf in strings(obj):
                yield from envelopes_in(leaf, depth + 1)
        at = text.find("{", end)


def epoch(value: Any) -> int | None:
    """An epoch in seconds from seconds, milliseconds or an ISO 8601 time."""
    from datetime import datetime, timezone

    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value / 1000 if value > 10**11 else value)
    if isinstance(value, str) and value:
        try:
            when = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return int(when.timestamp())
    return None


def session_turns(messages: list[Any]) -> list[dict[str, Any]]:
    """One record per envelope in a session: `{thread, at, owner, deadline,
    state}`, the envelope's own time falling back to its message's."""
    turns = []
    for message in messages:
        stamp = message.get("timestamp") if isinstance(message, dict) else None
        for leaf in strings(message):
            for env in envelopes_in(leaf):
                state = env.get("state")
                if state not in STATES:
                    state = env.get("type") if env.get("type") in STATES else None
                at = epoch(env.get("at") or env.get("ts")) or epoch(stamp)
                turns.append(
                    {
                        "thread": env["thread"],
                        "at": at,
                        "owner": env.get("owner")
                        if isinstance(env.get("owner"), str)
                        else None,
                        "deadline": epoch(env.get("deadline")),
                        "state": state,
                    }
                )
    return turns


def fold(sessions: dict[str, Any]) -> list[dict[str, Any]]:
    """The open threads over every cached session's envelopes."""
    turns = [t for s in sessions.values() for t in s.get("turns", [])]
    turns.sort(key=lambda t: t["at"] or 0)
    threads: dict[str, dict[str, Any]] = {}
    for t in turns:
        row = threads.setdefault(
            t["thread"],
            {
                "thread": t["thread"],
                "owner": None,
                "deadline": None,
                "last_turn": None,
                "state": "submitted",
            },
        )
        if t["owner"]:
            row["owner"] = t["owner"]
        if t["deadline"] is not None:
            row["deadline"] = t["deadline"]
        if t["at"] is not None:
            row["last_turn"] = t["at"]
        if t["state"]:
            row["state"] = t["state"]
    return [r for _, r in sorted(threads.items()) if r["state"] not in CLOSED]


def load_cache(path: Path) -> dict[str, Any]:
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(doc, dict) or doc.get("version") != CACHE_VERSION:
        return {}
    if not isinstance(doc.get("sessions"), dict):
        return {}
    return doc


def save_cache(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    with os.fdopen(fd, "w") as handle:
        json.dump(doc, handle)
    os.replace(tmp, path)


def refresh(
    cache: dict[str, Any],
    container: str,
    window_days: int,
    budget: float,
    checkpoint: Callable[[dict[str, Any]], None],
) -> dict[str, Any]:
    """The cache with every new or changed session re-read, newest first, until
    the budget (counted from after the session list) is spent; sessions that left
    the window are dropped. A session whose read failed is kept with its earlier
    turns and a `skipped` record, and is not retried for RETRY_AFTER seconds
    (then last). `filled` turns true once a pass has attempted every session and
    stays true; `refreshed` is the time the pass finished. `checkpoint` gets the
    cache after each session, so a run killed mid-pass keeps its progress."""
    listed = sorted(
        list_sessions(container, window_days),
        key=lambda s: -s["updatedAt"],
    )
    deadline = time.monotonic() + budget
    now = int(time.time())
    old = cache.get("sessions", {})
    kept: dict[str, Any] = {}
    stale = []
    retries = []
    for s in listed:
        have = old.get(s["key"])
        skipped = (have or {}).get("skipped")
        failed = (
            isinstance(skipped, dict)
            and skipped.get("updatedAt") == s["updatedAt"]
            and isinstance(skipped.get("at"), int)
        )
        if have and have.get("updatedAt") == s["updatedAt"]:
            kept[s["key"]] = have
        elif failed and now - skipped["at"] < RETRY_AFTER:
            kept[s["key"]] = have
        else:
            (retries if failed else stale).append(s)
            if have:
                kept[s["key"]] = have  # the old turns stand until it is re-read

    def doc(complete: bool, refreshed: Any) -> dict[str, Any]:
        filled = bool(cache.get("filled")) or complete
        return {
            "version": CACHE_VERSION,
            "filled": filled,
            "refreshed": refreshed,
            "sessions": kept,
        }

    complete = True
    for s in stale + retries:
        if deadline - time.monotonic() < CALL_TIMEOUT:
            complete = False
            break
        have = old.get(s["key"])
        try:
            messages = session_messages(container, s["key"], CALL_TIMEOUT)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            kept[s["key"]] = {
                "updatedAt": (have or {}).get("updatedAt"),
                "turns": (have or {}).get("turns", []),
                "skipped": {
                    "updatedAt": s["updatedAt"],
                    "at": now,
                    "reason": exc.__class__.__name__,
                },
            }
            checkpoint(doc(False, cache.get("refreshed")))
            continue
        seen = {tuple(t.values()) for t in (have or {}).get("turns", [])}
        turns = list((have or {}).get("turns", []))
        for t in session_turns(messages):
            if tuple(t.values()) not in seen:
                seen.add(tuple(t.values()))
                turns.append(t)
        kept[s["key"]] = {"updatedAt": s["updatedAt"], "turns": turns}
        checkpoint(doc(False, cache.get("refreshed")))
    return doc(complete, now)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="a2a_threads.py")
    ap.add_argument("--cache", required=True, type=Path)
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--budget", type=float, default=420)
    ap.add_argument("--window-days", type=int, default=30)
    args = ap.parse_args(argv)
    cache = load_cache(args.cache)
    if args.refresh:
        try:
            cache = refresh(
                cache,
                gateway(),
                args.window_days,
                args.budget,
                lambda doc: save_cache(args.cache, doc),
            )
            save_cache(args.cache, cache)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f"A2A refresh failed: {exc.__class__.__name__}", file=sys.stderr)
            return 1
        return 0
    if not cache.get("filled"):
        print(
            "A2A threads unread: the cache is not filled yet (lifekit-fleet-a2a.timer fills it)",
            file=sys.stderr,
        )
        return 1
    refreshed = cache.get("refreshed")
    if not isinstance(refreshed, int) or time.time() - refreshed > STALE_AFTER:
        print(
            "A2A threads unread: the cache is stale (lifekit-fleet-a2a.timer has not refreshed it in an hour)",
            file=sys.stderr,
        )
        return 1
    sessions = cache["sessions"]
    skipped = sum(
        1 for s in sessions.values() if isinstance(s, dict) and s.get("skipped")
    )
    if skipped > SKIPPED_MAX_SHARE * len(sessions):
        print(
            f"A2A threads unread: too many sessions unread ({skipped} of {len(sessions)} failed to read)",
            file=sys.stderr,
        )
        return 1
    json.dump(fold(sessions), sys.stdout)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
