"""The unrouted check's Kit message shape pass (scripts/unrouted/shape.py, called by unrouted.py).

Intent: the owner's ask that Kit's messages be short (LIS-473): a Kit message over
10 lines, or one that opens with working notes, is filed to the Infinitary Inbox.
The messages below have the shape of Kit's real needs-you digest of Dec 26 (38
lines, three working-note lines first) and its morning card.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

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


def test_a_cron_run_counts_only_its_final_reply():
    key = "agent:kit:cron:4d30fae7:run:1"
    notes = [
        msg("kit", "Let me read the deadlines.", key=key, ts="2026-12-26T08:30:01Z"),
        msg("kit", CARD, key=key, ts="2026-12-26T08:31:00Z"),
    ]
    assert unrouted.shape.shape_items(notes, "2026-12-26") == []
    bad = [
        msg("kit", CARD, key=key, ts="2026-12-26T08:30:01Z"),
        msg("kit", DIGEST, key=key, ts="2026-12-26T08:31:00Z"),
    ]
    assert len(unrouted.shape.shape_items(bad, "2026-12-26")) == 1


def test_a_deploy_smoke_turn_reaches_no_one():
    smoke = "agent:kit:explicit:deploy-smoke-20261226"
    assert (
        unrouted.shape.shape_items([msg("kit", DIGEST, key=smoke)], "2026-12-26") == []
    )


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
