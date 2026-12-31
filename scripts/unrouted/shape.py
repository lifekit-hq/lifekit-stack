"""The unrouted check's Kit message shape pass: Kit messages over
cardshape.MAX_LINES lines or opening with working notes. Its own module because
unrouted.py may not grow (the file-size exceptions in .github/workflows/ci.yml).
"""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path
from typing import Any, Callable

# The one owner of the card shape rules (skills/kit-cards/cardshape.py), so what
# Kit's card script refuses and what this check flags cannot drift apart.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "kit-cards"))
import cardshape  # noqa: E402

# The sessions whose every delivery the gateway's proof rule holds back: the turns
# of scripts/openclaw-proof.sh, the runbook's probe turns and deploy-openclaw.sh's
# smoke turn. PROOF_SESSION in compose/openclaw-gateway/plugins/intake-door/proof-run.js
# owns the rule; test_unrouted_shape.py holds this copy to it.
PROOF_SESSION_RE = re.compile(
    r"^agent:[^:]+:(?:explicit:)?(?:proof|probe|deploy-smoke)(?=$|[-_.:])"
)
CRON_SESSION_RE = re.compile(r":cron:")
# A subagent's session (OpenClaw's isSubagentSessionKey). Its task prompt carries
# the requester's owner mark, but the child's result is handed to the requester,
# which decides what the owner is told (OpenClaw's docs/tools/subagents/announce.md):
# on 29 Dec three LearnClaw subagents Kit started from the owner's chat were read
# as the owner's chat.
SUBAGENT_SESSION_RE = re.compile(r"^agent:[^:]+:subagent:")
# The sessions whose own texts reach no one, so neither pass reads them as the
# owner's chat: a scheduled run counts only by the copy the owner's chat keeps.
NOT_OWNER_SESSION_RE = re.compile(
    "|".join(
        r.pattern for r in (CRON_SESSION_RE, PROOF_SESSION_RE, SUBAGENT_SESSION_RE)
    )
)
# A scheduled turn's prompt as the gateway stores it: "[cron:<job id> <name>] ...".
CRON_PROMPT_RE = re.compile(r"^\[cron:[^\]\s]+[\s\]]")
# OpenClaw's mark on a prompt another session sent with sessions_send. A subagent's
# report is marked otherwise, and the reply to it does reach the chat.
PEER_PROMPT_RE = re.compile(r"^\[Inter-session message\]")
# A button tap reaches the agent as an owner message; it is not an ask.
TAP_RE = re.compile(r"^\s*callback_data:")


def _fingerprint(day: str, session_key: str) -> str:
    """One filing per Kit session and day, built from the session and the day, never the words."""
    h = hashlib.sha256(f"kit|{day}|{session_key}|shape".encode()).hexdigest()
    return f"unrouted-kit-{day}-{h[:10]}"


def is_tap(m: dict[str, Any]) -> bool:
    return m.get("role") == "user" and bool(TAP_RE.match(str(m.get("text") or "")))


def _text(m: dict[str, Any]) -> str:
    return str(m.get("text") or "").strip()


def _peer_runs(messages: list[dict[str, Any]]) -> set[tuple[str, str]]:
    """(session, run) of each turn another agent's sessions_send started. A peer
    prompt that joined no active run starts its own (prompt_run_id), whose reply
    goes back inline to the sender and is posted to no chat (OpenClaw's
    docs/concepts/session-tool.md, sessions_send). One steered into an active run
    (steer_run_id) leaves the reply with that run's owner, and one with no run id
    cannot be told from the owner's turn, so neither starts a peer turn."""
    return {
        (str(m.get("session_key") or ""), str(m["prompt_run_id"]))
        for m in messages
        if m.get("role") == "user"
        and m.get("owner") is not True
        and m.get("prompt_run_id")
        and not m.get("steer_run_id")
        and PEER_PROMPT_RE.match(str(m.get("text") or ""))
    }


def _in_peer_turn(m: dict[str, Any], runs: set[tuple[str, str]]) -> bool:
    """`m` is a peer turn's prompt, a message steered into that turn or one of its
    texts, matched by run id, never by order: a Claude CLI turn stores its texts
    when it ends, after any message that arrived meanwhile. The owner's own
    message and a record with no run id (what the gateway sent) never are."""
    if m.get("owner") is True:
        return False
    if m.get("role") == "user":
        run = m.get("steer_run_id") or m.get("prompt_run_id")
    else:
        run = m.get("run_id")
    return bool(run) and (str(m.get("session_key") or ""), str(run)) in runs


def _turns(
    messages: list[dict[str, Any]], opens: Callable[[dict[str, Any]], object]
) -> set[int]:
    """Each message, in each session, from a user message that `opens` accepts up
    to the next user message."""
    out: set[int] = set()
    in_turn: dict[str, bool] = {}
    for m in sorted(messages, key=lambda m: str(m.get("ts") or "")):
        key = str(m.get("session_key") or "")
        if m.get("role") == "user":
            in_turn[key] = bool(opens(m))
        if in_turn.get(key):
            out.add(id(m))
    return out


def owner_chat(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The messages the asks pass reads: no button tap, and nothing of a turn
    another agent's sessions_send started (_peer_runs), its prompt included,
    since that turn answered the agent, not the owner."""
    runs = _peer_runs(messages)
    return [m for m in messages if not _in_peer_turn(m, runs) and not is_tap(m)]


def _not_owner_turns(messages: list[dict[str, Any]]) -> set[int]:
    """Kit's texts of turns the owner did not start: every text of a turn another
    agent's message started (_peer_runs), and in a pinned session (the needs-you
    digest runs in Kit's main session) each text from a cron prompt up to the next
    user message, a peer turn's messages left out of that order."""
    runs = _peer_runs(messages)
    peer = {id(m) for m in messages if _in_peer_turn(m, runs)}
    cron = _turns(
        [m for m in messages if id(m) not in peer],
        lambda m: CRON_PROMPT_RE.match(str(m.get("text") or "")),
    )
    return {id(m) for m in messages if m.get("role") == "assistant"} & (peer | cron)


def delivered(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Kit's messages of the day as the owner's chat kept them, oldest first.

    The transcript holds more than was sent: a Claude CLI turn is stored as one
    record per text segment (each carries the turn's run id), and in Telegram's
    progress mode (pinned in compose/openclaw-gateway/platform.patch.json) every
    segment before the last was the status line of a draft the gateway deletes
    once the reply lands, so a turn counts its final text once. A turn
    that failed sent the gateway's error notice, not its text. The gateway's
    own record of a turn's delivery (no run id) joins the turn's texts and
    stands for its final; the same answer mirrored into a second session (the
    main session's record and its Telegram copy) counts once, under the later
    session, the thread the owner read, and a proof or subagent session
    (NOT_OWNER_SESSION_RE) reaches no one. A scheduled turn reaches the owner
    only through the gateway, its cron announce or its message tool's sends, and
    a turn another agent's message started, in any session, only through its
    message tool's sends, and the owner's chat keeps a record of each, with no
    run id. So only those records count, never the turn's own texts
    (_not_owner_turns): a message counts as the intake-door plugin changed it on
    the way out, and a last text the gateway never sent does not count. On
    27 Dec the evening digest sent its list with the message tool, so OpenClaw
    skipped the announce of the turn's last text, "Running the digest workflow.".
    On 30 Dec Kit answered Ledger's message in its main session in 11 lines that
    went back to Ledger and reached no chat."""
    not_owner = _not_owner_turns([m for m in messages if m.get("agent") == "kit"])
    kit = sorted(
        (
            m
            for m in messages
            if m.get("agent") == "kit"
            and m.get("role") == "assistant"
            and id(m) not in not_owner
            and not NOT_OWNER_SESSION_RE.search(str(m.get("session_key") or ""))
            and m.get("stop") != "error"
        ),
        key=lambda m: str(m.get("ts") or ""),
    )
    kept: list[dict[str, Any]] = []
    dropped: set[int] = set()
    finals: dict[tuple[str, str], dict[str, Any]] = {}
    for m in kit:
        key = str(m.get("session_key") or "")
        run = m.get("run_id")
        if m.get("imported") and run:
            earlier = finals.get((key, run))
            if earlier is not None:
                dropped.add(id(earlier))
            finals[(key, run)] = m
        elif not m.get("imported"):
            for (k, _), final in reversed(finals.items()):
                if (
                    k == key
                    and id(final) not in dropped
                    and _text(m).endswith(_text(final))
                ):
                    dropped.add(id(final))
                    break
        kept.append(m)
    kept = [m for m in kept if id(m) not in dropped]
    latest_session = {_text(m): str(m.get("session_key") or "") for m in kept}
    return [
        m for m in kept if latest_session[_text(m)] == str(m.get("session_key") or "")
    ]


def shape_items(messages: list[dict[str, Any]], day: str) -> list[dict[str, Any]]:
    """Kit's messages of the day that break the message shape: more than
    cardshape.MAX_LINES lines, or opening with working notes. Only what reached
    the owner counts (delivered); cron runs count (the morning brief is one),
    the owner's own messages and other agents do not. One item per Kit session
    and day, so a chatty session is filed once; its fingerprint is built from
    the session and the day, never from the words."""
    by_session: dict[str, list[tuple[str, str]]] = {}
    chan: dict[str, str] = {}
    for m in delivered(messages):
        key = str(m.get("session_key") or "")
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
