"""The unrouted check's Kit message shape pass (scripts/unrouted/shape.py, called by unrouted.py).

Intent: the owner's ask that Kit's messages be short (LIS-473): a Kit message over
10 lines, or one that opens with working notes, is filed to the Infinitary Inbox.
The messages below have the shape of Kit's real needs-you digest of Dec 26 (38
lines, three working-note lines first) and its morning card.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from ci_tools import tool_missing

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "unrouted_shape", REPO / "scripts/unrouted/unrouted.py"
)
unrouted = importlib.util.module_from_spec(spec)
sys.modules["unrouted_shape"] = unrouted
spec.loader.exec_module(unrouted)

DIGEST = "Let me read the ledger.\nChecking open entries.\nNow the mail.\n" + "\n".join(
    f"{n}. Entry {n}" for n in range(1, 36)
)
CARD = "Sat 26 Dec · rest day\nDo\n• Rent due today"


def msg(agent, text, key="agent:kit:main", role="assistant", ts="2026-12-26T09:00:00Z"):
    return {
        "agent": agent,
        "session_key": key,
        "channel": "telegram",
        "ts": ts,
        "role": role,
        "owner": None,
        "text": text,
    }


def test_a_long_digest_is_one_item_and_a_good_card_is_none():
    items = unrouted.shape.shape_items(
        [
            msg("kit", DIGEST),
            msg("kit", DIGEST, ts="2026-12-26T09:01:00Z"),
            msg("kit", CARD, key="agent:kit:cron:brief"),
        ],
        "2026-12-26",
    )
    assert [(i["kind"], i["quote"], i["routed"]) for i in items] == [
        ("shape", "2 message(s): 38 lines, at most 10", False)
    ]


def test_only_kits_own_messages_count():
    assert (
        unrouted.shape.shape_items(
            [msg("kit", DIGEST, role="user"), msg("finance", DIGEST)], "2026-12-26"
        )
        == []
    )


def test_the_filing_names_no_words_and_the_shape_rule():
    (item,) = unrouted.shape.shape_items([msg("kit", DIGEST)], "2026-12-26")
    filed = unrouted.door_item(item)
    assert filed["title"].startswith(
        "Kit message too long or opening with working notes"
    )
    assert "Entry" not in filed["body"] and "Let me" not in filed["body"]
    assert filed["fingerprint"] == item["fingerprint"]


def test_a_cron_run_counts_only_what_reached_the_owners_chat():
    key = "agent:kit:cron:4d30fae7:run:1"
    chat = "agent:kit:telegram:direct:4242"
    notes = [
        msg("kit", "Let me read the deadlines.", key=key, ts="2026-12-26T08:30:01Z"),
        msg("kit", CARD, key=key, ts="2026-12-26T08:31:00Z"),
        msg("kit", CARD, key=chat, ts="2026-12-26T08:31:02Z"),
    ]
    assert unrouted.shape.shape_items(notes, "2026-12-26") == []
    bad = [
        msg("kit", CARD, key=key, ts="2026-12-26T08:30:01Z"),
        msg("kit", DIGEST, key=key, ts="2026-12-26T08:31:00Z"),
        msg("kit", DIGEST, key=chat, ts="2026-12-26T08:31:02Z"),
    ]
    (item,) = unrouted.shape.shape_items(bad, "2026-12-26")
    assert item == unrouted.shape.shape_items([bad[2]], "2026-12-26")[0]
    # A run whose chat holds no copy sent nothing (it ended NO_REPLY, or its
    # message tool sent elsewhere), whatever its own texts say.
    assert unrouted.shape.shape_items(bad[:2], "2026-12-26") == []


# Intent for the proof tests below: the unrouted check files only what reached the
# owner. The gateway holds back every delivery of a proof session, and the CLI
# marks a proof turn's prompt as the owner's (senderIsOwner true in every proof
# session of December), so both passes read proofs as the owner's chat: on 29 Dec
# seven Kit ask and promise filings and on 30 Dec a shape filing came from
# proof-kit sessions. The keys are the ones the gateway gave those turns.
PROOF_KEYS = [
    "agent:kit:explicit:proof-kit-20261230t215552z",  # openclaw-proof.sh turn
    "agent:kit:explicit:deploy-smoke-kit-20261228t091500z",  # the deploy smoke
    "agent:kit:probe",  # the runbook's probe turn
]


@pytest.mark.parametrize("key", PROOF_KEYS)
def test_a_proof_session_is_neither_a_shape_breach_nor_an_owner_ask(key):
    ask = msg(
        "kit",
        "Draft a long answer on the tax form",
        key=key,
        role="user",
        ts="2026-12-30T21:55:52Z",
    )
    ask["owner"] = True
    answer = segment(DIGEST, "run-1", key=key, ts="2026-12-30T21:56:57Z")
    assert unrouted.shape.shape_items([ask, answer], "2026-12-30") == []
    assert unrouted.conversations([ask, answer]) == []


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_check_skips_the_sessions_the_gateways_proof_rule_holds_back():
    keys = PROOF_KEYS + [
        "agent:kit:proof-row-x",  # a job's session:proof-row-x target
        TG,
        "agent:kit:main",
        "agent:kit:explicit:ctl-1",
        "agent:kit:explicit:proofreader-notes",
    ]
    rule = REPO / "compose/openclaw-gateway/plugins/intake-door/proof-run.js"
    r = subprocess.run(
        ["node", "--input-type=module", "-e", HELD_BACK],
        input=json.dumps(keys),
        env={**os.environ, "PROOF_RUN": rule.as_uri()},
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    gateway = json.loads(r.stdout)
    assert True in gateway and False in gateway
    assert [bool(unrouted.shape.PROOF_SESSION_RE.search(k)) for k in keys] == gateway


HELD_BACK = r"""
import { readFileSync } from "node:fs";
const { isProofSessionName } = await import(process.env.PROOF_RUN);
const keys = JSON.parse(readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(keys.map((k) => isProofSessionName(k))));
"""


def test_a_button_tap_is_not_an_owner_ask():
    tap = msg("kit", "callback_data: brief:done:rent", role="user")
    tap["owner"] = True
    ask = msg("kit", "Please file the tax form", role="user", ts="2026-12-26T10:00:00Z")
    ask["owner"] = True
    (conv,) = unrouted.conversations(
        [tap, ask, msg("kit", "NO_REPLY", ts="2026-12-26T10:00:05Z")]
    )
    assert [m["text"] for m in conv.messages] == [
        "Please file the tax form",
        "NO_REPLY",
    ]


# Intent for the tests below: the owner's ask that Kit's chat replies keep the
# card's rule (answer first, at most 10 lines), checked by what reached the chat.
# The records have the shape chats.mjs printed for a scratch gateway (OpenClaw
# 2026.12.14, Claude CLI runtime) and for Kit's Dec 26 sessions: one record per
# text segment of a turn, carrying the turn's run id.
TG = "agent:kit:telegram:direct:4242"
NOTE = "Reading the ledger first."


def segment(text, run, key=TG, ts="2026-12-26T12:26:09Z", stop="stop"):
    return {
        **msg("kit", text, key=key, ts=ts),
        "run_id": run,
        "imported": True,
        "stop": stop,
    }


def test_a_chat_turn_counts_its_final_text_once():
    # The status line before a tool call was a draft the gateway deleted.
    short = [
        segment(NOTE, "run-1"),
        segment("Rent is paid.\nNext: the tax form.", "run-1"),
    ]
    assert unrouted.shape.shape_items(short, "2026-12-26") == []
    long = "\n".join(f"{n}. Entry {n}" for n in range(1, 13))
    (item,) = unrouted.shape.shape_items(
        short
        + [
            segment(NOTE, "run-2", ts="2026-12-26T13:00:00Z"),
            segment(long, "run-2", ts="2026-12-26T13:00:01Z"),
        ],
        "2026-12-26",
    )
    assert item["quote"] == "1 message(s): 12 lines, at most 10"


def test_a_failed_turn_sent_no_text():
    # The owner got the gateway's error notice; the draft with the note was deleted.
    failed = [segment(NOTE, "run-1", stop="error")]
    assert unrouted.shape.shape_items(failed, "2026-12-26") == []


def test_the_same_answer_in_two_sessions_counts_once_under_the_chat():
    notes = ["Running step 1 of the digest.", "Reading the ledger."]
    partial = "\n".join(f"{n}. Entry {n}" for n in range(1, 25))
    run = [
        segment(t, "run-9", key="agent:kit:main", ts=f"2026-12-26T09:01:0{i}Z")
        for i, t in enumerate(notes + [partial])
    ]
    joined = "\n\n".join(notes + [partial])
    sent = msg("kit", joined, key="agent:kit:main", ts="2026-12-26T09:01:05Z")
    mirror = msg("kit", joined, key=TG, ts="2026-12-26T09:01:07Z")
    items = unrouted.shape.shape_items(run + [sent, mirror], "2026-12-26")
    assert [i["quote"] for i in items] == ["1 message(s): 26 lines, at most 10"]
    assert items == unrouted.shape.shape_items([mirror], "2026-12-26")


def test_a_scheduled_reply_the_gateway_shortened_counts_as_its_chat_copy():
    # Intent: the owner's ask of 27 Dec that no scheduled message carry working
    # notes. The intake-door plugin drops them on the way out, so the owner's
    # chat keeps the shortened copy; the stored reply still holds the note.
    note = "Reading the mail is done; I'm writing up the section now."
    key = "agent:kit:cron:64e7272e:run:1"
    stored = segment(f"{note}\n\n{CARD}", "run-1", key=key, ts="2026-12-17T16:45:10Z")
    copy = msg("kit", CARD, key=TG, ts="2026-12-17T16:45:12Z")
    assert unrouted.shape.shape_items([stored, copy], "2026-12-17") == []
    # A copy that still holds the note is what the owner read, and it counts.
    unchanged = msg("kit", stored["text"], key=TG, ts="2026-12-17T16:45:12Z")
    (item,) = unrouted.shape.shape_items([stored, unchanged], "2026-12-17")
    assert item["quote"] == "1 message(s): opens with working notes"


# Intent: the unrouted check's acceptance for Kit's messages of 27 Dec ("at most
# 10 lines, the answer first"), counted by what reached the owner. The records
# have the shape chats.mjs printed for Kit's main session, where the needs-you
# digest runs, and for its Telegram chat on 26 and 27 Dec; the cron job id is a
# stand-in of the same shape and the decision line's words are stand-ins.
PROMPT = "[cron:e637f6ff-1111-4222-8333-944455556666 needs-you-digest] Needs-you digest. Five steps and nothing else."
LIST = "\n".join(
    [
        "Sun 27 Dec · Needs you (1)",
        "1. Send the revised follow-up to the recruiter",
        "Mail: 16 new — 0 need you, 3 can wait, 13 noise (ranked by sender first)",
    ]
)


def prompt(ts):
    return msg("kit", PROMPT, role="user", ts=ts)


def test_a_digest_turns_last_text_the_gateway_never_sent_does_not_count():
    # 27 Dec, the evening digest: the message tool sent the list to the owner's chat, so
    # OpenClaw skipped the announce of the turn's last text.
    day = [
        prompt("2026-12-27T17:00:09Z"),
        msg("kit", LIST, key=TG, ts="2026-12-27T17:00:33Z"),
        segment(
            "Running the digest workflow.",
            "run-7",
            key="agent:kit:main",
            ts="2026-12-27T17:00:36Z",
        ),
    ]
    assert unrouted.shape.shape_items(day, "2026-12-27") == []
    # The owner's own words in the same session later are a chat turn again.
    later = day + [
        msg("kit", "What is open?", role="user", ts="2026-12-27T19:00:00Z"),
        segment(
            "Checking the ledger.",
            "run-8",
            key="agent:kit:main",
            ts="2026-12-27T19:00:05Z",
        ),
    ]
    (item,) = unrouted.shape.shape_items(later, "2026-12-27")
    assert item["quote"] == "1 message(s): opens with working notes"


def test_a_digest_turn_the_gateway_announced_counts_as_its_chat_copy():
    # 26 Dec, the morning digest: no message-tool send, so the announce sent every text of
    # the turn joined, its narration first.
    notes = [
        "Running step 1: the latest mail-reader run.",
        "The combined command was denied. I'll run each part on its own.",
    ]
    joined = "\n\n".join(notes + [LIST])
    day = [
        prompt("2026-12-26T09:00:13Z"),
        *[
            segment(t, "run-3", key="agent:kit:main", ts=f"2026-12-26T09:00:5{i}Z")
            for i, t in enumerate(notes + [LIST])
        ],
        msg("kit", joined, key="agent:kit:main", ts="2026-12-26T09:01:03Z"),
        msg("kit", joined, key=TG, ts="2026-12-26T09:01:04Z"),
    ]
    (item,) = unrouted.shape.shape_items(day, "2026-12-26")
    assert item["quote"] == "1 message(s): opens with working notes"
    assert item == unrouted.shape.shape_items(day[-1:], "2026-12-26")[0]


# Intent: the unrouted check files only what reached the owner. Another agent's
# sessions_send starts a turn of its own in the session it names, whose reply goes
# back to that agent and is posted to no chat, unless it joins the owner's running
# turn, whose reply does reach the owner (left open by lifekit-stack#1456). The
# records have the shape chats.mjs printed for Kit's main session on 30 Dec, when
# Ledger asked from its chat with the owner and Kit answered in 11 lines, and for
# Kit's Telegram chat on 22 Dec, where three such prompts each got a turn of their
# own; the words are stand-ins.
PEER = (
    "[Inter-session message] sourceSession=agent:finance:telegram:direct:4242"
    " sourceChannel=telegram sourceTool=sessions_send isUser=false\n"
    "Ledger asks: is the rent split already filed?\n"
    "Reply with what you know."
)
ANSWER = "**Rent split: filed, waiting on the landlord.**\n" + "\n".join(
    f"- Point {n}" for n in range(1, 11)
)


def peer_prompt(key, ts="2026-12-30T17:27:56Z", run="run-748", steer=None):
    prompt = msg("kit", PEER, key=key, role="user", ts=ts)
    prompt.update(owner=False, prompt_run_id=run, steer_run_id=steer)
    return prompt


def peer_turn(key, run="run-748"):
    return [
        peer_prompt(key, run=run),
        segment("Checking the intake index.", run, key=key, ts="2026-12-30T17:28:49Z"),
        segment(ANSWER, run, key=key, ts="2026-12-30T17:28:50Z"),
    ]


def owner_ask(ts, key=TG):
    ask = msg("kit", "Please file the tax form", key=key, role="user", ts=ts)
    ask["owner"] = True
    return ask


@pytest.mark.parametrize("key", ["agent:kit:main", TG])
def test_kits_answer_to_another_agent_is_no_shape_breach(key):
    assert unrouted.shape.shape_items(peer_turn(key), "2026-12-30") == []


def test_kits_answer_to_another_agent_is_not_read_as_the_owners_chat():
    # On 15 Dec the owner asked in Kit's main session, and minutes later another
    # agent's message started a turn there; the same order here.
    main = "agent:kit:main"
    reply = segment(
        "Filed as ev-1a2b3c4d5e6f.", "r", key=main, ts="2026-12-30T17:20:40Z"
    )
    (conv,) = unrouted.conversations(
        [owner_ask("2026-12-30T17:20:00Z", key=main), reply] + peer_turn(main)
    )
    assert [m["text"] for m in conv.messages] == [
        "Please file the tax form",
        "Filed as ev-1a2b3c4d5e6f.",
    ]


def test_a_peer_message_that_joined_the_owners_turn_leaves_its_reply_counted():
    # The peer message was steered into the owner's running turn (run-750), so
    # that turn's 11-line reply reached the owner's chat.
    day = [
        owner_ask("2026-12-30T17:27:40Z"),
        peer_prompt(TG, run="run-751", steer="run-750"),
        segment(ANSWER, "run-750", ts="2026-12-30T17:28:50Z"),
    ]
    (item,) = unrouted.shape.shape_items(day, "2026-12-30")
    assert item["quote"] == "1 message(s): 11 lines, at most 10"
    (conv,) = unrouted.conversations(day)
    assert [conv.who(i) for i in range(3)] == ["owner", "other", "agent"]


def test_the_owners_message_that_joined_a_peer_turn_is_still_an_ask():
    # The owner wrote while Kit was answering another agent in the owner's chat;
    # owner messages steered into a running turn are in Kit's chat on 27 and 29 Dec.
    ask = owner_ask("2026-12-30T17:28:00Z")
    ask["steer_run_id"] = "run-748"
    (conv,) = unrouted.conversations(peer_turn(TG) + [ask])
    assert [m["text"] for m in conv.messages] == ["Please file the tax form"]


def test_a_peer_turn_is_told_from_the_owners_by_run_id_not_by_order():
    # A Claude CLI turn stores its texts when it ends, after a message that came
    # meanwhile: on 22 Dec a peer prompt reached Kit's main session at 13:06,
    # another joined that turn at 13:21 and the turn's texts were stored at 13:37.
    # Here the owner's turn (run-750) ends after a peer prompt that got its own
    # turn (run-751); the owner's reply counts and the peer's does not.
    day = [
        owner_ask("2026-12-30T17:27:40Z"),
        peer_prompt(TG, run="run-751"),
        segment(ANSWER, "run-750", ts="2026-12-30T17:28:50Z"),
        segment("NO_REPLY", "run-751", ts="2026-12-30T17:28:58Z"),
    ]
    (item,) = unrouted.shape.shape_items(day, "2026-12-30")
    assert item["quote"] == "1 message(s): 11 lines, at most 10"
    (conv,) = unrouted.conversations(day)
    assert [m["text"] for m in conv.messages] == ["Please file the tax form", ANSWER]
    main = "agent:kit:main"
    joined = [
        peer_prompt(main, ts="2026-12-22T13:06:36Z", run="run-6"),
        peer_prompt(main, ts="2026-12-22T13:21:54Z", run="run-9", steer="run-6"),
        segment(ANSWER, "run-6", key=main, ts="2026-12-22T13:37:28Z"),
    ]
    assert unrouted.shape.shape_items(joined, "2026-12-22") == []
    assert unrouted.shape.owner_chat(joined) == []


# Intent: the unrouted check files only what reached the owner (left open by
# lifekit-stack#1456). A subagent's task prompt carries its requester's owner
# mark, but its result goes to the requester, which tells the owner: on 29 Dec
# three LearnClaw subagents that Kit started from the owner's chat were filed as
# owner asks. The key has the shape OpenClaw gave them; the words are stand-ins.
@pytest.mark.parametrize("agent", ["learnclaw", "kit"])
def test_a_subagent_session_is_neither_an_owner_ask_nor_a_shape_breach(agent):
    key = f"agent:{agent}:subagent:5cbb1f73-cbba-4d6e-a57a-4f0d2b06a5e1"
    task = msg(agent, "Write the first goal page", key=key, role="user")
    task.update(owner=True, prompt_run_id="run-12")
    result = {**segment(DIGEST, "run-12", key=key), "agent": agent}
    assert unrouted.conversations([task, result]) == []
    assert unrouted.shape.shape_items([task, result], "2026-12-29") == []


# Intent: chats.mjs prints the run a user message started and the active run it
# joined instead (left open by lifekit-stack#1456), read from a store laid out as
# the gateway's: the columns and the event keys of Kit's records of 22 Dec, the
# words stand-ins.
def store(state, events):
    agent = state / "agents" / "kit" / "agent"
    agent.mkdir(parents=True)
    db = sqlite3.connect(agent / "openclaw-agent.sqlite")
    db.execute(
        "CREATE TABLE session_windows (session_id TEXT PRIMARY KEY, session_key TEXT,"
        " channel TEXT, chat_type TEXT)"
    )
    db.execute(
        "CREATE TABLE transcript_events (session_id TEXT, seq INTEGER,"
        " event_json TEXT, created_at INTEGER, event_zstd BLOB, message_role TEXT)"
    )
    db.execute(
        "INSERT INTO session_windows VALUES ('s1', ?, 'telegram', 'direct')", (TG,)
    )
    for seq, (at, message) in enumerate(events):
        event = {"type": "message", "timestamp": at, "message": message}
        db.execute(
            "INSERT INTO transcript_events VALUES ('s1', ?, ?, ?, NULL, ?)",
            (seq, json.dumps(event), epoch_ms(at), message["role"]),
        )
    db.commit()
    db.close()


def epoch_ms(at):
    return int(dt.datetime.fromisoformat(at).timestamp() * 1000)


RUN = "6f1e2d3c-4b5a-4e9f-8d7c-1a2b3c4d5e6f"
JOINED = "0a9b8c7d-6e5f-4a3b-9c2d-1e0f9a8b7c6d"


def test_chats_mjs_prints_the_run_a_message_started_and_the_run_it_joined(tmp_path):
    peer = {"kind": "inter_session", "sourceTool": "sessions_send"}
    store(
        tmp_path,
        [
            ("2026-12-22T13:04:36.639Z", {
                "role": "user", "content": "Please file the tax form",
                "idempotencyKey": "channel-user:v1:" + "5e" * 32,
                "__openclaw": {"senderIsOwner": True},
            }),
            ("2026-12-22T13:06:54.045Z", {
                "role": "user", "content": PEER, "provenance": peer,
                "idempotencyKey": f"{RUN}:user",
                "__openclaw": {"senderIsOwner": False},
            }),
            ("2026-12-22T13:21:54.334Z", {
                "role": "user", "content": PEER, "provenance": peer,
                "idempotencyKey": f"{JOINED}:user",
                "__openclaw": {"steerTargetRunId": RUN},
            }),
            ("2026-12-22T13:22:21.563Z", {
                "role": "assistant", "content": [{"type": "text", "text": "NO_REPLY"}],
                "stopReason": "stop", "idempotencyKey": f"cli-assistant:{RUN}",
                "__openclaw": {"importedFrom": "claude-cli", "runId": RUN},
            }),
        ],
    )  # fmt: skip
    if (
        not shutil.which("node")
        or subprocess.run(
            ["node", "--input-type=module", "-e", 'await import("node:sqlite")'],
            capture_output=True,
        ).returncode
    ):
        tool_missing("node", "chats.mjs needs node with node:sqlite")
    r = subprocess.run(
        ["node", "--input-type=module", "-"],
        input=(REPO / "scripts/unrouted/chats.mjs").read_text(encoding="utf-8"),
        env={
            **os.environ,
            "OPENCLAW_STATE_DIR": str(tmp_path),
            "SINCE_MS": str(epoch_ms("2026-12-22T00:00:00Z")),
            "UNTIL_MS": str(epoch_ms("2026-12-23T00:00:00Z")),
        },
        capture_output=True, text=True, check=True, timeout=30,
    )  # fmt: skip
    rows = [json.loads(line) for line in r.stdout.splitlines()]
    assert [
        (m["role"], m["owner"], m["run_id"], m["prompt_run_id"], m["steer_run_id"])
        for m in rows
    ] == [
        ("user", True, None, None, None),
        ("user", False, None, RUN, None),
        ("user", None, None, JOINED, RUN),
        ("assistant", None, RUN, None, None),
    ]
