"""The unrouted check's Kit message shape pass (scripts/unrouted/shape.py, called by unrouted.py).

Intent: the owner's ask that Kit's messages be short (LIS-473): a Kit message over
10 lines, or one that opens with working notes, is filed to the Infinitary Inbox.
The messages below have the shape of Kit's real needs-you digest of Dec 26 (38
lines, three working-note lines first) and its morning card.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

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
# sessions_send starts a turn in Kit's main session, whose reply goes back to that
# agent and is posted to no chat. The records have the shape chats.mjs printed for
# Kit's main session on 30 Dec, when Ledger asked from its chat with the owner and
# Kit answered in 11 lines; the words are stand-ins.
PEER = (
    "[Inter-session message] sourceSession=agent:finance:telegram:direct:4242"
    " sourceChannel=telegram sourceTool=sessions_send isUser=false\n"
    "Ledger asks: is the rent split already filed?\n"
    "Reply with what you know."
)
ANSWER = "**Rent split: filed, waiting on the landlord.**\n" + "\n".join(
    f"- Point {n}" for n in range(1, 11)
)


def peer_turn(key, run="run-748"):
    prompt = msg("kit", PEER, key=key, role="user", ts="2026-12-30T17:27:56Z")
    prompt["owner"] = False
    return [
        prompt,
        segment("Checking the intake index.", run, key=key, ts="2026-12-30T17:28:49Z"),
        segment(ANSWER, run, key=key, ts="2026-12-30T17:28:50Z"),
    ]


def test_kits_answer_to_another_agent_in_its_main_session_is_no_shape_breach():
    assert unrouted.shape.shape_items(peer_turn("agent:kit:main"), "2026-12-30") == []
    # In the owner's chat a peer message can join the owner's running turn, whose
    # reply does reach the owner, so the same records there still count.
    (item,) = unrouted.shape.shape_items(peer_turn(TG), "2026-12-30")
    assert item["quote"] == "1 message(s): 11 lines, at most 10"


def test_kits_answer_to_another_agent_is_not_read_as_the_owners_chat():
    # On 15 Dec the owner asked in Kit's main session, and minutes later another
    # agent's message started a turn there; the same order here.
    main = "agent:kit:main"
    ask = msg("kit", "Please file the tax form", role="user", ts="2026-12-30T17:20:00Z")
    ask["owner"] = True
    reply = segment(
        "Filed as ev-1a2b3c4d5e6f.", "r", key=main, ts="2026-12-30T17:20:40Z"
    )
    (conv,) = unrouted.conversations([ask, reply] + peer_turn(main))
    assert [m["text"] for m in conv.messages] == [
        "Please file the tax form",
        "Filed as ev-1a2b3c4d5e6f.",
    ]
