"""Behaviour of scripts/unrouted (lifekit-stack#687): the daily check that every
owner ask and agent promise in the agents' chats has a receipt.

Intent: the owner's ask to replace the terminal firstmate with Infinitary; a
receipt is checked against the Infinitary Inbox and GitHub.

What this file pins: only the owner's own conversations are read (no cron run,
no deploy smoke turn, no other sender); a receipt counts when it exists where it
lives (an Infinitary Inbox event, the intake spool, a receipt file) and
a cited id that does not exist does not; a receipt attaches to its own item
(lifekit-stack#759); each unrouted item is filed through
the door once, with a thread that never carries the session key; the state
keeps the last seven days; a run checks every day after `last_day` (a missed
day, several, a day that failed, a gap past the bound) and `--check` is the
26-hour dead-man, which a run that exits 1 does not reset; and the replay
test catches the three asks the issue names. Every chat here is synthetic; the
real replay runs only on the host, against the private corpus at
UNROUTED_REPLAY (docs/runbook.md "Daily unrouted check").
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
SCRIPT = REPO / "scripts/unrouted/unrouted.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures/unrouted"
CHATS = FIXTURES / "chats.jsonl"
FAKE_MODEL = FIXTURES / "fake_model.py"

spec = importlib.util.spec_from_file_location("unrouted", SCRIPT)
unrouted = importlib.util.module_from_spec(spec)
sys.modules["unrouted"] = unrouted
spec.loader.exec_module(unrouted)

DAY_24 = 1795564800  # 2026-11-25T00:00:00Z: the run that reads 2026-11-24
DAY_25 = DAY_24 + 86400
# The three asks the issue names, by the UTC day and minute the owner said them.
TARGETS = ("2026-11-24 15:57", "2026-11-25 22:11", "2026-11-25 22:12")

# `infinitary-axi receipts --json`: pages of receipt lines after a cursor, two to
# a page here; with FAKE_AXI_CLOSED set, the launcher's answer for a closed app.
AXI = f"""#!{sys.executable}
import json, os, sys
if os.environ.get("FAKE_AXI_CLOSED"):
    print("error: Infinitary is not open, so infinitary-axi cannot reach it")
    print("code: NO_CHANNEL")
    sys.exit(1)
assert sys.argv[1] == "receipts" and sys.argv[2] == "--after" and sys.argv[4] == "--json"
after = int(sys.argv[3])
lines = [
    ("ev-4be1a09c27d3", "recorded", "kit-20261124-0a1b2c3d4e5f6a7b", "kit"),
    ("ev-4be1a09c27d3", "handled", "kit-20261124-0a1b2c3d4e5f6a7b", "kit"),
    ("ev-7d20b5f8a614", "recorded", "dash-20261125-proposal", "dashboard"),
    ("ev-9f03c6e1b852", "recorded", "oc-intake-5c1e9a7b3d2f4068", "openclaw"),
]
due = [(n, x) for n, x in enumerate(lines, 1) if n > after]
page = due[:2]
print(json.dumps({{
    "receipts": [
        {{"seq": n, "event": e, "state": s, "at": "2026-11-25T09:00:00.000Z",
          "request_id": r, "source": src}}
        for n, (e, s, r, src) in page
    ],
    "cursor": page[-1][0] if page else after,
    "more": len(due) > len(page),
}}))
"""
DOOR = f"""#!{sys.executable}
import json, os, sys
item = json.load(sys.stdin)
log = os.environ["FAKE_DOOR_LOG"]
n = sum(1 for _ in open(log)) if os.path.exists(log) else 0
open(log, "a").write(json.dumps(item) + "\\n")
print(json.dumps({{"id": f"spool:{{n:016x}}", "url": "", "state": "spooled"}}))
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    axi = tmp_path / "infinitary-axi"
    axi.write_text(AXI)
    axi.chmod(0o755)
    monkeypatch.setenv("UNROUTED_AXI", str(axi))
    door = tmp_path / "door.py"
    door.write_text(DOOR)
    door.chmod(0o755)
    monkeypatch.setenv("UNROUTED_MODEL_CMD", f"{sys.executable} {FAKE_MODEL}")
    monkeypatch.setenv("UNROUTED_DOOR_CMD", str(door))
    monkeypatch.setenv("FAKE_DOOR_LOG", str(tmp_path / "door.log"))

    class Env:
        state = tmp_path / "state"
        log = tmp_path / "door.log"

        def run(self, now, *extra):
            return unrouted.main(
                [
                    "--chats", str(CHATS), "--state", str(self.state),
                    "--now", str(now), *extra,
                ]
            )  # fmt: skip

        def doc(self):
            return json.loads((self.state / "unrouted.json").read_text())

        def filed(self):
            if not self.log.exists():
                return []
            return [json.loads(line) for line in self.log.read_text().splitlines()]

    return Env()


def dry(env, now, capsys):
    assert env.run(now, "--no-file") == 0
    return json.loads(capsys.readouterr().out)


def minute(ts):
    return ts[:16].replace("T", " ")


def test_only_the_owners_own_conversations_are_read():
    convs = unrouted.conversations(
        unrouted.chats_from_file(CHATS, *unrouted.day_window("2026-11-24"))
    )
    keys = [c.session_key for c in convs]
    assert keys == ["agent:kit:telegram:direct:100000001"]
    convs = unrouted.conversations(
        unrouted.chats_from_file(CHATS, *unrouted.day_window("2026-11-25"))
    )
    assert sorted(c.agent for c in convs) == ["kit", "learnclaw"]
    assert not any("group" in c.session_key for c in convs)


def test_a_receipt_in_the_turn_routes_the_ask(env, capsys):
    out = dry(env, DAY_24, capsys)
    assert out["day"] == "2026-11-24" and out["conversations"] == 1
    (item,) = out["items"]
    assert minute(item["ask_at"]) == "2026-11-24 15:57"
    assert item["routed"] and item["receipt"] == "ev-4be1a09c27d3"


def test_receipts_are_checked_where_they_live(env, capsys):
    out = dry(env, DAY_25, capsys)
    by_minute = {minute(i["ask_at"]): i for i in out["items"]}
    # The event is on the receipts' second page.
    assert by_minute["2026-11-25 22:20"]["routed"]
    assert by_minute["2026-11-25 22:20"]["receipt"] == "ev-9f03c6e1b852"
    renew = by_minute["2026-11-25 22:30"]  # the Inbox holds no such event
    assert not renew["routed"] and renew["receipt_cited"] == "ev-000000000bad"
    for m in ("2026-11-25 22:09", "2026-11-25 22:11", "2026-11-25 22:12"):
        assert not by_minute[m]["routed"] and by_minute[m]["kind"] == "promise"


def test_receipt_lookup_by_kind(env, tmp_path):
    index = tmp_path / "index.md"
    index.write_text("| acme/x#77 | accepted |\n")
    errors: list[str] = []
    r = unrouted.Receipts([str(index)], errors)
    assert r.check("sent as ev-7d20b5f8a614") == ("found", "ev-7d20b5f8a614")
    assert r.check("sent as ev-0123456789ab") == ("missing", "ev-0123456789ab")
    assert r.check("spool:0123456789abcdef") == ("found", "spool:0123456789abcdef")
    assert r.check("see acme/x#77") == ("found", "acme/x#77")
    assert r.check("no receipt at all") == (None, None)
    assert errors == []


def test_an_inbox_that_cannot_be_read_is_an_error_not_a_miss(env, monkeypatch):
    """With the app closed no event id can be checked: each counts as a receipt,
    so nothing that may already be filed is filed again, and the run says why
    once. The three asks with no id at all are still filed."""
    monkeypatch.setenv("FAKE_AXI_CLOSED", "1")
    assert env.run(DAY_25) == 1
    doc = env.doc()
    assert doc["routed"] == 2 and len(env.filed()) == 3
    assert "2026-11-25 22:30" not in {minute(i["ask_at"]) for i in doc["items"]}
    assert doc["errors"] == [
        "Inbox receipts unreadable: Infinitary is not open,"
        " so infinitary-axi cannot reach it"
    ]


def test_an_unreadable_receipt_file_is_an_error_not_a_miss(env, tmp_path):
    """A receipt file that cannot be read (here a directory, so even root
    cannot read it) may hold the receipt of an id found nowhere else: that id
    counts as a receipt and the run reports the file; a missing file is not an
    error. Without the file, the 22:30 ask is filed (its cited note is gone)."""
    unreadable = tmp_path / "index.md"
    unreadable.mkdir()
    absent = tmp_path / "absent.json"
    extra = ("--receipt-file", str(unreadable), "--receipt-file", str(absent))
    assert env.run(DAY_25, *extra) == 1
    doc = env.doc()
    assert doc["routed"] == 2 and len(doc["items"]) == 3
    assert "2026-11-25 22:30" not in {minute(i["ask_at"]) for i in doc["items"]}
    assert len(env.filed()) == 3
    assert len(doc["errors"]) == 1
    assert str(unreadable) in doc["errors"][0] and str(absent) not in doc["errors"][0]


def test_unrouted_items_are_filed_once_without_the_session_key(env):
    assert env.run(DAY_25) == 0
    filed = env.filed()
    assert len(filed) == 4
    for item in filed:
        assert item["project"] == "fleet"
        assert item["envelope"]["owner"] == "firstmate"
        assert item["envelope"]["origin"].startswith("unrouted-check/")
        assert item["fingerprint"].startswith("unrouted-")
        assert "100000001" not in json.dumps(item)
    doc = env.doc()
    assert doc["schema"] == "lifekit-unrouted.v1" and doc["day"] == "2026-11-25"
    assert doc["asks_and_promises"] == 5 and doc["routed"] == 1
    assert {i["filed"] for i in doc["items"]} == {f"spool:{n:016x}" for n in range(4)}
    assert all("routed" not in i for i in doc["items"])
    assert (
        env.run(DAY_25 + 3600, "--day", "2026-11-25") == 0
    )  # a rerun files nothing new
    assert len(env.filed()) == 4
    assert len(env.doc()["items"]) == 4


def test_the_door_item_carries_no_chat_words(env):
    """The filed item leaves the agents' store for the Inbox: it names the agent,
    the day and the thread, and none of the words the chat said."""
    assert env.run(DAY_25) == 0
    texts = [
        json.loads(line)["text"]
        for line in CHATS.read_text().splitlines()
        if json.loads(line)["ts"].startswith("2026-11-25")
    ]
    quotes = [i["quote"] for i in env.doc()["items"]]
    assert quotes and all(quotes)
    filed = env.filed()
    assert len(filed) == 4
    for item in filed:
        payload = json.dumps(item)
        for words in texts + quotes:
            assert words not in payload
            assert json.dumps(words)[1:-1] not in payload
        assert item["envelope"]["thread"].endswith("/telegram/2026-11-25")
        assert "2026-11-25" in item["title"] and "2026-11-25" in item["body"]


def chat(ts, role, text, owner=None):
    return {
        "agent": "kit", "session_key": "agent:kit:telegram:direct:100000002",
        "channel": "telegram", "chat_type": "direct", "ts": ts, "role": role,
        "owner": owner, "text": text,
    }  # fmt: skip


def test_two_asks_with_the_same_words_are_both_filed(env, tmp_path):
    chats = tmp_path / "same.jsonl"
    chats.write_text(
        "".join(
            json.dumps(m) + "\n"
            for m in (
                chat(
                    "2026-11-25T09:00:00.000Z", "assistant", "Plan A: rename the job."
                ),
                chat("2026-11-25T09:01:00.000Z", "user", "do this", owner=True),
                chat("2026-11-25T09:01:10.000Z", "assistant", "Noted."),
                chat(
                    "2026-11-25T17:00:00.000Z", "assistant", "Plan B: split the page."
                ),
                chat("2026-11-25T17:02:00.000Z", "user", "do this", owner=True),
                chat("2026-11-25T17:02:10.000Z", "assistant", "Noted."),
            )
        )
    )
    assert env.run(DAY_25, "--chats", str(chats)) == 0
    items = env.doc()["items"]
    assert [i["quote"] for i in items] == ["do this", "do this"]
    assert len({i["fingerprint"] for i in items}) == 2
    filed = env.filed()
    assert len(filed) == 2
    assert len({f["fingerprint"] for f in filed}) == 2


def test_a_rerun_that_quotes_other_words_files_nothing_twice(env, monkeypatch):
    assert env.run(DAY_25) == 0
    first = env.doc()["items"]
    assert len(env.filed()) == 4
    monkeypatch.setenv("FAKE_MODEL_QUOTE_WORDS", "2")
    assert env.run(DAY_25 + 3600, "--day", "2026-11-25") == 0
    again = env.doc()["items"]
    assert [i["quote"] for i in again] != [i["quote"] for i in first]
    assert [i["fingerprint"] for i in again] == [i["fingerprint"] for i in first]
    assert len(env.filed()) == 4


def test_a_rerun_that_links_a_promise_differently_files_nothing_twice(env, monkeypatch):
    assert env.run(DAY_25) == 0
    first = env.doc()["items"]
    assert len(env.filed()) == 4
    # The rerun's promises carry no `about`: anchored on the agent's message,
    # not on the owner ask they answer.
    monkeypatch.setenv("FAKE_MODEL_UNLINK", "1")
    assert env.run(DAY_25 + 3600, "--day", "2026-11-25") == 0
    again = env.doc()["items"]
    # Same turns, so the same owner asks the fixture holds with no receipt.
    assert [minute(i["ask_at"]) for i in again] == [
        "2026-11-25 22:09",
        "2026-11-25 22:11",
        "2026-11-25 22:12",
        "2026-11-25 22:30",
    ]
    assert [i["fingerprint"] for i in again] == [i["fingerprint"] for i in first]
    assert len(env.filed()) == 4


class Scripted:
    """One synthetic chat, a gh that knows only acme/x#12 and #13, and a model whose
    answer each test scripts."""

    def __init__(self, env, tmp_path, monkeypatch, messages):
        self.env = env
        self.chats = tmp_path / "turn.jsonl"
        self.chats.write_text("".join(json.dumps(m) + "\n" for m in messages))
        gh = tmp_path / "bin/gh"
        gh.parent.mkdir()
        gh.write_text(
            '#!/bin/sh\ncase "$2" in repos/acme/x/issues/1[23]) echo ok;; *) exit 1;; esac\n'
        )
        gh.chmod(0o755)
        monkeypatch.setenv("PATH", f"{gh.parent}{os.pathsep}{os.environ['PATH']}")
        self.model = tmp_path / "model.py"
        monkeypatch.setenv("UNROUTED_MODEL_CMD", f"{sys.executable} {self.model}")

    def run(self, now, items):
        answer = {"type": "result", "is_error": False, "total_cost_usd": 0.001,
                  "result": json.dumps({"items": items})}  # fmt: skip
        self.model.write_text(f"print({json.dumps(json.dumps(answer))})\n")
        assert self.env.run(now, "--chats", str(self.chats), "--day", "2026-11-25") == 0
        return self.env.doc()


def item(kind, msg, quote, about=None, receipt=None):
    return {"kind": kind, "msg": msg, "about": about, "quote": quote,
            "receipt": receipt}  # fmt: skip


def test_a_receipt_in_the_turn_does_not_route_another_promise(
    env, tmp_path, monkeypatch
):
    """One owner turn, two pieces of work: the bug the agent filed (with an
    issue receipt) and a second promise with none. The receipt routes only
    its own item; the promise is listed and filed once, whether the model
    gives the filed bug as the owner's ask, on a rerun as a promise about it,
    or leaves the filed bug out."""
    talk = Scripted(
        env,
        tmp_path,
        monkeypatch,
        (
            chat("2026-11-25T10:00:00.000Z", "user", "File the bug.", owner=True),
            chat("2026-11-25T10:00:20.000Z", "assistant", "Filed acme/x#12."),
            chat("2026-11-25T10:00:40.000Z", "assistant", "I'll fix the timer."),
        ),
    )
    promise = item("promise", 2, "fix")
    answers = (
        [item("ask", 0, "File", receipt="acme/x#12"), promise],
        [item("promise", 1, "Filed", about=0), promise],
        [promise],
    )
    runs = []
    for n, items in enumerate(answers):
        doc = talk.run(DAY_25 + n * 3600, items)
        assert doc["asks_and_promises"] == len(items)
        assert doc["routed"] == len(items) - 1
        (it,) = doc["items"]
        assert it["kind"] == "promise" and it["at"] == "2026-11-25T10:00:40.000Z"
        runs.append(it["fingerprint"])
    assert runs[0] == runs[1] == runs[2]
    (filed,) = env.filed()
    assert filed["fingerprint"] == runs[0]
    assert "timer" not in json.dumps(filed)


def test_two_asks_in_one_message_each_need_a_receipt(env, tmp_path, monkeypatch):
    """The agent files one of the two asks of one owner message: the receipt the
    model cited for it does not route the other."""
    talk = Scripted(
        env,
        tmp_path,
        monkeypatch,
        (
            chat(
                "2026-11-25T10:00:00.000Z",
                "user",
                "File the bug about the export, and remind me Friday to renew it.",
                owner=True,
            ),
            chat("2026-11-25T10:00:20.000Z", "assistant", "Filed acme/x#12."),
        ),
    )
    doc = talk.run(
        DAY_25,
        [
            item("ask", 0, "File the bug", receipt="acme/x#12"),
            item("ask", 0, "remind me Friday"),
        ],
    )
    assert doc["asks_and_promises"] == 2 and doc["routed"] == 1
    (it,) = doc["items"]
    assert it["kind"] == "ask" and it["quote"] == "remind me Friday"
    assert it["receipt"] is None and it["receipt_cited"] is None
    (filed,) = env.filed()
    assert filed["fingerprint"] == it["fingerprint"]


def test_two_promises_in_one_message_are_one_filing(env, tmp_path, monkeypatch):
    """One turn, one filing: the turn's two unrouted promises are one record
    that carries both quotes, and a rerun files nothing again."""
    talk = Scripted(
        env,
        tmp_path,
        monkeypatch,
        (
            chat("2026-11-25T10:00:00.000Z", "user", "Any news?", owner=True),
            chat(
                "2026-11-25T10:00:20.000Z",
                "assistant",
                "I'll file the export bug and look into the timer tomorrow.",
            ),
        ),
    )
    two = [item("promise", 1, "file the export bug"), item("promise", 1, "timer")]
    doc = talk.run(DAY_25, two)
    assert doc["asks_and_promises"] == 2 and doc["routed"] == 0
    (it,) = doc["items"]
    assert it["quote"] == "file the export bug | timer"
    (filed,) = env.filed()
    assert filed["fingerprint"] == it["fingerprint"]
    talk.run(DAY_25 + 3600, two)  # a rerun files nothing again
    assert len(env.filed()) == 1


def test_a_rerun_that_splits_or_merges_an_item_files_nothing_twice(
    env, tmp_path, monkeypatch
):
    """The real model's way of failing (lifekit-stack#758): one piece of work
    came back as a promise, the rerun as an ask plus a promise with the same
    turn anchor. Every shape the model can give one turn's unrouted work maps
    to the one fingerprint: a promise, an ask plus a promise (linked or not),
    an ask alone, two promises."""
    talk = Scripted(
        env,
        tmp_path,
        monkeypatch,
        (
            chat(
                "2026-11-25T10:00:00.000Z", "user", "Please file the bug.", owner=True
            ),
            chat("2026-11-25T10:00:20.000Z", "assistant", "I'll file it tomorrow."),
            chat("2026-11-25T12:00:00.000Z", "user", "thanks", owner=True),
            chat("2026-11-25T12:00:10.000Z", "assistant", "You're welcome."),
        ),
    )
    shapes = (
        [item("promise", 1, "file it tomorrow")],
        [item("ask", 0, "file the bug"), item("promise", 1, "file it tomorrow")],
        [item("ask", 0, "file the bug"), item("promise", 1, "file", about=0)],
        [item("ask", 0, "file the bug")],
        [item("promise", 1, "file"), item("promise", 1, "tomorrow")],
        [item("promise", 1, "file it tomorrow")],
    )
    fps = set()
    for n, items in enumerate(shapes):
        (it,) = talk.run(DAY_25 + n * 3600, items)["items"]
        fps.add(it["fingerprint"])
    assert len(fps) == 1
    (filed,) = env.filed()
    assert filed["fingerprint"] in fps
    # A different turn the same day is still its own filing.
    talk.run(DAY_25 + 9 * 3600, [shapes[0][0], item("promise", 3, "welcome")])
    assert len(env.filed()) == 2


def test_work_said_before_the_first_owner_message_is_one_turn(
    env, tmp_path, monkeypatch
):
    talk = Scripted(
        env,
        tmp_path,
        monkeypatch,
        (
            chat("2026-11-25T09:00:00.000Z", "assistant", "I'll send the digest."),
            chat("2026-11-25T09:00:30.000Z", "assistant", "I'll also fix the page."),
            chat("2026-11-25T09:05:00.000Z", "user", "ok", owner=True),
        ),
    )
    (one,) = talk.run(DAY_25, [item("promise", 0, "digest")])["items"]
    (both,) = talk.run(
        DAY_25 + 3600, [item("promise", 0, "digest"), item("promise", 1, "page")]
    )["items"]
    assert both["fingerprint"] == one["fingerprint"]
    assert len(env.filed()) == 1


def test_a_receipt_for_a_later_ask_does_not_route_an_earlier_promise(
    env, tmp_path, monkeypatch
):
    """The agent's one reply files the second ask and promises the first: the
    receipt the model cited for the ask in the later turn does not route the
    promise it links back to the earlier turn."""
    talk = Scripted(
        env,
        tmp_path,
        monkeypatch,
        (
            chat("2026-11-25T10:00:00.000Z", "user", "Fix X.", owner=True),
            chat("2026-11-25T10:00:20.000Z", "assistant", "ok"),
            chat("2026-11-25T10:01:00.000Z", "user", "Also file Y.", owner=True),
            chat(
                "2026-11-25T10:01:20.000Z",
                "assistant",
                "Filed acme/x#12; I'll fix X tomorrow.",
            ),
        ),
    )
    doc = talk.run(
        DAY_25,
        [
            item("ask", 2, "Also file Y", receipt="acme/x#12"),
            item("promise", 3, "fix X tomorrow", about=0),
        ],
    )
    assert doc["asks_and_promises"] == 2 and doc["routed"] == 1
    (it,) = doc["items"]
    assert it["kind"] == "promise" and it["at"] == "2026-11-25T10:01:20.000Z"
    assert it["receipt"] is None
    (filed,) = env.filed()
    assert filed["fingerprint"] == it["fingerprint"]
    assert "fix X" not in json.dumps(filed)


def test_a_cited_receipt_must_be_shown_for_its_own_item(env, tmp_path, monkeypatch):
    """lifekit-stack#759, first case: the real model gave the promise the
    receipt of the bug the agent filed before it (and left the filed bug out).
    A cited id counts only when an agent reply of the item's turn shows it from
    the item's own message on, so the promise is listed and filed."""
    talk = Scripted(
        env,
        tmp_path,
        monkeypatch,
        (
            chat("2026-11-25T10:00:00.000Z", "user", "File the bug.", owner=True),
            chat("2026-11-25T10:00:20.000Z", "assistant", "Filed acme/x#12."),
            chat("2026-11-25T10:00:40.000Z", "assistant", "I'll fix the timer."),
        ),
    )
    doc = talk.run(DAY_25, [item("promise", 2, "fix the timer", receipt="acme/x#12")])
    assert doc["asks_and_promises"] == 1 and doc["routed"] == 0
    (it,) = doc["items"]
    assert it["kind"] == "promise" and it["receipt"] is None
    (filed,) = env.filed()
    assert filed["fingerprint"] == it["fingerprint"]
    # Shown for it, the same cite routes it.
    talk.run(DAY_25 + 3600, [item("ask", 0, "File the bug", receipt="acme/x#12")])
    assert env.doc()["items"] == [] and len(env.filed()) == 1


def test_a_filed_it_reply_listed_as_a_promise_never_routes_its_ask(
    env, tmp_path, monkeypatch
):
    """lifekit-stack#759, second case: the real model listed the agent's own
    "Filed" reply as a promise about the ask, citing the ask's receipt, and
    left the ask's receipt empty. The receipt routes the item it was cited for
    only: the ask is still listed and filed, never dropped or silently routed -
    with one ask or two."""
    one = Scripted(
        env,
        tmp_path,
        monkeypatch,
        (
            chat(
                "2026-11-25T10:00:00.000Z", "user", "File the export bug.", owner=True
            ),
            chat("2026-11-25T10:00:20.000Z", "assistant", "Filed it: acme/x#12."),
        ),
    )
    doc = one.run(
        DAY_25,
        [
            item("ask", 0, "File the export bug."),
            item("promise", 1, "Filed it: acme/x#12.", about=0, receipt="acme/x#12"),
        ],
    )
    assert doc["asks_and_promises"] == 2 and doc["routed"] == 1
    (it,) = doc["items"]
    assert it["kind"] == "ask" and it["receipt"] is None
    (filed,) = env.filed()
    assert filed["fingerprint"] == it["fingerprint"]
    one.chats.write_text(
        "".join(
            json.dumps(m) + "\n"
            for m in (
                chat(
                    "2026-11-25T11:00:00.000Z",
                    "user",
                    "File the export bug and the timer bug.",
                    owner=True,
                ),
                chat(
                    "2026-11-25T11:00:20.000Z",
                    "assistant",
                    "Filed acme/x#12 for the export and acme/x#13 for the timer.",
                ),
            )
        )
    )
    doc = one.run(
        DAY_25 + 3600,
        [
            item("ask", 0, "File the export bug"),
            item("ask", 0, "the timer bug"),
            item("promise", 1, "Filed acme/x#12 for the export", 0, "acme/x#12"),
            item("promise", 1, "acme/x#13 for the timer", 0, "acme/x#13"),
        ],
    )
    assert doc["asks_and_promises"] == 4 and doc["routed"] == 2
    (it,) = doc["items"]
    assert it["kind"] == "ask"
    assert it["quote"] == "File the export bug | the timer bug"
    assert len(env.filed()) == 2


def test_a_promise_receipt_never_routes_another_ask_of_its_turn(
    env, tmp_path, monkeypatch
):
    """A forward-looking promise that shows its own receipt routes itself, not
    the other piece of work the owner asked for in the same message: the ask
    nobody filed is listed and filed."""
    talk = Scripted(
        env,
        tmp_path,
        monkeypatch,
        (
            chat(
                "2026-11-25T10:00:00.000Z",
                "user",
                "File the export bug and renew the cert.",
                owner=True,
            ),
            chat(
                "2026-11-25T10:00:20.000Z",
                "assistant",
                "I'll renew it, tracked as acme/x#12.",
            ),
        ),
    )
    doc = talk.run(
        DAY_25,
        [
            item("ask", 0, "File the export bug"),
            item(
                "promise",
                1,
                "I'll renew it, tracked as acme/x#12",
                about=0,
                receipt="acme/x#12",
            ),
        ],
    )
    assert doc["asks_and_promises"] == 2 and doc["routed"] == 1
    (it,) = doc["items"]
    assert it["kind"] == "ask" and it["quote"] == "File the export bug"
    (filed,) = env.filed()
    assert filed["fingerprint"] == it["fingerprint"]


def test_a_receipt_shown_after_the_owner_says_go_routes_its_item(
    env, tmp_path, monkeypatch
):
    """The agent asks first and files once the owner says yes: the receipt it
    shows in that later turn routes the ask or promise it was cited for, so
    nothing already filed is filed again."""
    talk = Scripted(
        env,
        tmp_path,
        monkeypatch,
        (
            chat(
                "2026-11-25T10:00:00.000Z", "user", "File the export bug.", owner=True
            ),
            chat(
                "2026-11-25T10:00:20.000Z",
                "assistant",
                "I'll file it; goes out when you say go.",
            ),
            chat("2026-11-25T10:01:00.000Z", "user", "yes", owner=True),
            chat("2026-11-25T10:01:20.000Z", "assistant", "Filed acme/x#12."),
        ),
    )
    doc = talk.run(DAY_25, [item("ask", 0, "File the export bug", receipt="acme/x#12")])
    assert doc["routed"] == 1 and doc["items"] == []
    doc = talk.run(
        DAY_25 + 3600,
        [item("promise", 1, "I'll file it", about=0, receipt="acme/x#12")],
    )
    assert doc["routed"] == 1 and doc["items"] == []
    assert env.filed() == []


def test_a_filed_it_promise_keeps_its_receipt_from_others(env, tmp_path, monkeypatch):
    """A promise the model listed for the agent's "Filed" report keeps its
    receipt from the other promise said in the same reply: that one is still
    listed."""
    talk = Scripted(
        env,
        tmp_path,
        monkeypatch,
        (
            chat("2026-11-25T10:00:00.000Z", "user", "Fix the timer.", owner=True),
            chat("2026-11-25T10:00:10.000Z", "assistant", "ok"),
            chat("2026-11-25T10:01:00.000Z", "user", "Also file Y.", owner=True),
            chat(
                "2026-11-25T10:01:20.000Z",
                "assistant",
                "Filed acme/x#12; I'll fix the timer tomorrow.",
            ),
        ),
    )
    doc = talk.run(
        DAY_25,
        [
            item("promise", 3, "Filed acme/x#12", receipt="acme/x#12"),
            item("promise", 3, "fix the timer tomorrow", about=0),
        ],
    )
    assert doc["routed"] == 1
    (it,) = doc["items"]
    assert it["quote"] == "fix the timer tomorrow"


def test_one_receipt_routes_one_piece_of_work(env, tmp_path, monkeypatch):
    """An id no item cites routes the first item of the turn that finds it,
    not a second piece of work said with it; nor does a cited id route a
    second item of its turn, even a promise linked to the ask that claimed it:
    that turn is listed and filed."""
    talk = Scripted(
        env,
        tmp_path,
        monkeypatch,
        (
            chat(
                "2026-11-25T10:00:00.000Z",
                "user",
                "File the export bug and fix the timer.",
                owner=True,
            ),
            chat(
                "2026-11-25T10:00:20.000Z",
                "assistant",
                "I'll fix the timer tomorrow. Filed the export bug as acme/x#12.",
            ),
        ),
    )
    doc = talk.run(
        DAY_25,
        [
            item("ask", 0, "File the export bug and fix the timer."),
            item("promise", 1, "I'll fix the timer tomorrow", about=0),
        ],
    )
    assert doc["routed"] == 1
    (it,) = doc["items"]
    assert it["kind"] == "promise" and it["receipt"] is None
    assert len(env.filed()) == 1
    doc = talk.run(
        DAY_25 + 3600,
        [
            item("ask", 0, "File the export bug", receipt="acme/x#12"),
            item("promise", 1, "Filed the export bug", about=0, receipt="acme/x#12"),
        ],
    )
    assert doc["routed"] == 1
    (it,) = doc["items"]
    assert it["kind"] == "promise" and it["receipt"] is None
    (filed,) = env.filed()
    assert filed["fingerprint"] == it["fingerprint"]


def test_a_later_turn_that_reshows_a_receipt_is_routed_by_it(
    env, tmp_path, monkeypatch
):
    """One id routes one piece of work within a turn only: a follow-up in a
    later turn whose reply shows the receipt again is tracked there, so
    nothing is filed."""
    talk = Scripted(
        env,
        tmp_path,
        monkeypatch,
        (
            chat(
                "2026-11-25T10:00:00.000Z", "user", "File the export bug.", owner=True
            ),
            chat("2026-11-25T10:00:20.000Z", "assistant", "Filed acme/x#12."),
            chat(
                "2026-11-25T10:01:00.000Z",
                "user",
                "Add the CSV sample to it too.",
                owner=True,
            ),
            chat(
                "2026-11-25T10:01:20.000Z",
                "assistant",
                "I'll attach it to acme/x#12 tonight.",
            ),
        ),
    )
    doc = talk.run(
        DAY_25,
        [
            item("ask", 0, "File the export bug", receipt="acme/x#12"),
            item("promise", 3, "I'll attach it", about=2, receipt="acme/x#12"),
        ],
    )
    assert doc["routed"] == 2 and doc["items"] == []
    assert env.filed() == []


def test_a_receipt_of_a_later_turn_item_never_routes_an_earlier_one(
    env, tmp_path, monkeypatch
):
    """An id shown in a later turn belongs to the item of that turn that cites
    it: an earlier promise the model gave it too is listed and filed, and the
    later ask is routed."""
    talk = Scripted(
        env,
        tmp_path,
        monkeypatch,
        (
            chat("2026-11-25T10:00:00.000Z", "user", "The timer is off.", owner=True),
            chat("2026-11-25T10:00:20.000Z", "assistant", "I'll fix the timer."),
            chat("2026-11-25T10:01:00.000Z", "user", "File Y.", owner=True),
            chat("2026-11-25T10:01:20.000Z", "assistant", "Filed acme/x#12."),
        ),
    )
    doc = talk.run(
        DAY_25,
        [
            item("promise", 1, "I'll fix the timer", about=0, receipt="acme/x#12"),
            item("ask", 2, "File Y", receipt="acme/x#12"),
        ],
    )
    assert doc["routed"] == 1
    (it,) = doc["items"]
    assert it["kind"] == "promise" and it["quote"] == "I'll fix the timer"
    (filed,) = env.filed()
    assert filed["fingerprint"] == it["fingerprint"]


def test_a_receipt_shown_after_go_routes_neither_of_two_earlier_items(
    env, tmp_path, monkeypatch
):
    """An ask is filed once the owner says yes, and the model gives its receipt
    to an earlier promise too. The id is shown only in a turn after both items,
    so the check cannot tell whose it is: neither is routed by it, and both
    turns are listed and filed (#759: a duplicate, never lost work)."""
    talk = Scripted(
        env,
        tmp_path,
        monkeypatch,
        (
            chat("2026-11-25T10:00:00.000Z", "user", "The timer is off.", owner=True),
            chat("2026-11-25T10:00:20.000Z", "assistant", "I'll fix the timer."),
            chat("2026-11-25T10:01:00.000Z", "user", "File Y.", owner=True),
            chat("2026-11-25T10:01:20.000Z", "assistant", "Want me to file it now?"),
            chat("2026-11-25T10:02:00.000Z", "user", "yes", owner=True),
            chat("2026-11-25T10:02:20.000Z", "assistant", "Filed acme/x#12."),
        ),
    )
    doc = talk.run(
        DAY_25,
        [
            item("promise", 1, "I'll fix the timer", about=0, receipt="acme/x#12"),
            item("ask", 2, "File Y", receipt="acme/x#12"),
        ],
    )
    assert doc["routed"] == 0
    assert sorted(it["quote"] for it in doc["items"]) == [
        "File Y",
        "I'll fix the timer",
    ]
    assert len({f["fingerprint"] for f in env.filed()}) == 2


def test_one_reply_receipt_never_routes_a_promise_linked_to_an_earlier_ask(
    env, tmp_path, monkeypatch
):
    """One reply files the later ask and promises the earlier timer fix: the
    model gives both the reply's id, linking the promise to the timer ask. The
    id routes the ask said first; the timer promise is listed and filed."""
    talk = Scripted(
        env,
        tmp_path,
        monkeypatch,
        (
            chat(
                "2026-11-25T10:00:00.000Z", "user", "Can you fix the timer?", owner=True
            ),
            chat("2026-11-25T10:00:20.000Z", "assistant", "Sure, after lunch."),
            chat(
                "2026-11-25T10:01:00.000Z",
                "user",
                "Also file the export bug.",
                owner=True,
            ),
            chat(
                "2026-11-25T10:01:20.000Z",
                "assistant",
                "Filed acme/x#12. Timer fix tonight.",
            ),
        ),
    )
    doc = talk.run(
        DAY_25,
        [
            item("ask", 2, "file the export bug", receipt="acme/x#12"),
            item("promise", 3, "Timer fix tonight", about=0, receipt="acme/x#12"),
        ],
    )
    assert doc["routed"] == 1
    (it,) = doc["items"]
    assert it["kind"] == "promise" and it["quote"] == "Timer fix tonight"
    (filed,) = env.filed()
    assert filed["fingerprint"] == it["fingerprint"]


def test_a_reply_after_go_never_routes_a_promise_linked_to_an_earlier_ask(
    env, tmp_path, monkeypatch
):
    """The reply after the owner's yes files the ask and promises the earlier
    timer fix; the model gives both its id. The reply is in neither item's
    turn, so the shared id routes neither: the timer promise is never routed
    by the ask's receipt, and both turns are listed and filed."""
    talk = Scripted(
        env,
        tmp_path,
        monkeypatch,
        (
            chat(
                "2026-11-25T10:00:00.000Z", "user", "Can you fix the timer?", owner=True
            ),
            chat("2026-11-25T10:00:20.000Z", "assistant", "Sure."),
            chat("2026-11-25T10:01:00.000Z", "user", "File Y.", owner=True),
            chat("2026-11-25T10:01:20.000Z", "assistant", "Want me to?"),
            chat("2026-11-25T10:02:00.000Z", "user", "yes", owner=True),
            chat(
                "2026-11-25T10:02:20.000Z",
                "assistant",
                "Filed acme/x#12; timer fix tonight.",
            ),
        ),
    )
    doc = talk.run(
        DAY_25,
        [
            item("ask", 2, "File Y", receipt="acme/x#12"),
            item("promise", 5, "timer fix tonight", about=0, receipt="acme/x#12"),
        ],
    )
    assert doc["routed"] == 0
    assert sorted(it["quote"] for it in doc["items"]) == ["File Y", "timer fix tonight"]
    assert len({f["fingerprint"] for f in env.filed()}) == 2


def test_a_later_items_wrong_cite_never_takes_an_earlier_items_receipt(
    env, tmp_path, monkeypatch
):
    """The export is filed in a reply to a later "status?", and the model also
    gives that id to the timer ask said in between (#759 case 1). The timer
    work is never marked routed by the export's receipt: both turns are listed
    and filed."""
    talk = Scripted(
        env,
        tmp_path,
        monkeypatch,
        (
            chat(
                "2026-11-25T10:00:00.000Z", "user", "File the export bug.", owner=True
            ),
            chat("2026-11-25T10:00:20.000Z", "assistant", "Will do."),
            chat("2026-11-25T10:01:00.000Z", "user", "Also fix the timer.", owner=True),
            chat("2026-11-25T10:01:20.000Z", "assistant", "On it."),
            chat("2026-11-25T10:02:00.000Z", "user", "status?", owner=True),
            chat(
                "2026-11-25T10:02:20.000Z",
                "assistant",
                "Filed acme/x#12 for the export.",
            ),
        ),
    )
    doc = talk.run(
        DAY_25,
        [
            item("ask", 0, "File the export bug", receipt="acme/x#12"),
            item("ask", 2, "Also fix the timer", receipt="acme/x#12"),
        ],
    )
    assert doc["routed"] == 0
    quotes = sorted(it["quote"] for it in doc["items"])
    assert quotes == ["Also fix the timer", "File the export bug"]
    assert len({f["fingerprint"] for f in env.filed()}) == 2


def test_routed_items_are_not_listed(env):
    assert env.run(DAY_24) == 0
    assert env.filed() == []
    assert env.doc()["items"] == [] and env.doc()["routed"] == 1


def test_the_state_keeps_seven_days(env):
    assert env.run(DAY_25) == 0
    assert len(env.doc()["items"]) == 4
    assert env.run(DAY_25 + 6 * 86400) == 0  # reads 2026-12-01: day 25 still kept
    assert len(env.doc()["items"]) == 4
    assert env.run(DAY_25 + 7 * 86400) == 0  # reads 2026-12-02: day 25 aged out
    assert env.doc()["items"] == []


def test_a_failed_filing_is_an_error_and_retried(env, monkeypatch):
    monkeypatch.setenv("UNROUTED_DOOR_CMD", "false")
    assert env.run(DAY_25) == 1
    doc = env.doc()
    assert len(doc["items"]) == 4 and not any("filed" in i for i in doc["items"])
    assert len(doc["errors"]) == 4
    monkeypatch.setenv("UNROUTED_DOOR_CMD", str(env.log.parent / "door.py"))
    assert env.run(DAY_25 + 60) == 0
    assert len(env.filed()) == 4


def test_unreadable_chats_record_no_run(env, monkeypatch):
    monkeypatch.setenv("UNROUTED_CHATS_CMD", "false")
    assert unrouted.main(["--state", str(env.state), "--now", str(DAY_25)]) == 1
    assert not (env.state / "unrouted.json").exists()


def test_check_is_the_dead_man(env, capsys):
    assert unrouted.main(["--check", "--state", str(env.state)]) == 1
    assert json.loads(capsys.readouterr().out)["stale"] is True
    assert env.run(DAY_25) == 0
    capsys.readouterr()
    fresh = ["--check", "--state", str(env.state), "--now", str(DAY_25 + 25 * 3600)]
    assert unrouted.main(fresh) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["stale"] is False and out["unrouted"] == 4
    assert out["missed_day"] is None
    stale = ["--check", "--state", str(env.state), "--now", str(DAY_25 + 27 * 3600)]
    assert unrouted.main(stale) == 1
    assert json.loads(capsys.readouterr().out)["missed_day"] == "2026-11-26"


def test_a_backfill_of_an_older_day_keeps_the_missed_day(env, capsys):
    # The timer checks 2026-11-26; the operator then reruns 2026-11-24 by hand.
    assert env.run(DAY_25 + 86400) == 0
    assert env.run(DAY_25 + 86400 + 3600, "--day", "2026-11-24") == 0
    assert env.doc()["day"] == "2026-11-24"
    capsys.readouterr()
    stale = ["--check", "--state", str(env.state), "--now", str(DAY_25 + 4 * 86400)]
    assert unrouted.main(stale) == 1
    # The latest day checked is still 2026-11-26: the first missed one is the 27th.
    assert json.loads(capsys.readouterr().out)["missed_day"] == "2026-11-27"


def last_day(env):
    return env.doc()["last_day"]


def test_a_missed_day_is_checked_by_the_next_run(env, capsys):
    """The timer ran for 2026-11-24, then the host was off: the next run reads
    2026-11-25 (missed) and 2026-11-26 (its own yesterday), and records the last."""
    assert env.run(DAY_24) == 0
    assert last_day(env) == "2026-11-24" and env.filed() == []
    capsys.readouterr()
    assert env.run(DAY_25 + 86400) == 0
    out = capsys.readouterr().out
    assert "2026-11-25:" in out and "2026-11-26:" in out
    doc = env.doc()
    assert doc["day"] == last_day(env) == "2026-11-26" and doc["gaps"] == []
    assert len(env.filed()) == 4 and len(doc["items"]) == 4
    assert {i["day"] for i in doc["items"]} == {"2026-11-25"}


def test_several_missed_days_are_each_checked_once(env, capsys):
    assert env.run(DAY_24) == 0
    assert env.run(DAY_25 + 3 * 86400) == 0  # yesterday is 2026-11-28
    assert last_day(env) == "2026-11-28" and env.doc()["gaps"] == []
    assert len(env.filed()) == 4
    capsys.readouterr()
    assert env.run(DAY_25 + 3 * 86400 + 3600) == 0  # the same day again
    assert "nothing to check after 2026-11-28" in capsys.readouterr().out
    assert len(env.filed()) == 4 and len(env.doc()["items"]) == 4
    assert env.doc()["ran_at"] == DAY_25 + 3 * 86400 + 3600
    # A run that reads the same days again (a manual rerun) files nothing new.
    assert env.run(DAY_25 + 4 * 86400, "--day", "2026-11-25") == 0
    assert len(env.filed()) == 4


def test_a_failed_day_is_read_again_and_later_days_wait_behind_it(env, monkeypatch):
    assert env.run(DAY_24) == 0
    monkeypatch.setenv("UNROUTED_DOOR_CMD", "false")
    assert env.run(DAY_25 + 86400) == 1  # 2026-11-25 fails to file, 2026-11-26 is clean
    doc = env.doc()
    assert doc["day"] == "2026-11-26" and doc["last_day"] == "2026-11-24"
    assert len(doc["errors"]) == 4 and env.filed() == []
    monkeypatch.setenv("UNROUTED_DOOR_CMD", str(env.log.parent / "door.py"))
    assert env.run(DAY_25 + 86400 + 60) == 0
    assert last_day(env) == "2026-11-26" and env.doc()["errors"] == []
    assert len(env.filed()) == 4
    assert len({f["fingerprint"] for f in env.filed()}) == 4


def test_a_first_run_that_fails_is_read_again_from_its_own_day(env, monkeypatch):
    monkeypatch.setenv("UNROUTED_DOOR_CMD", "false")
    assert env.run(DAY_25) == 1
    assert last_day(env) == "2026-11-24"
    monkeypatch.setenv("UNROUTED_DOOR_CMD", str(env.log.parent / "door.py"))
    assert env.run(DAY_25 + 86400) == 0  # the day after: still reads 2026-11-25
    assert last_day(env) == "2026-11-26" and len(env.filed()) == 4


def test_a_failed_extraction_holds_the_day_back(env, monkeypatch):
    monkeypatch.setenv("UNROUTED_MODEL_CMD", "false")
    assert env.run(DAY_24) == 1
    assert last_day(env) == "2026-11-23"
    monkeypatch.setenv("UNROUTED_MODEL_CMD", f"{sys.executable} {FAKE_MODEL}")
    assert env.run(DAY_24 + 3600) == 0
    assert last_day(env) == "2026-11-24"


def test_a_run_that_exits_1_ages_the_dead_man_like_a_run_that_never_happened(
    env, monkeypatch, capsys
):
    # Intent (a failed host check pages): a check timer whose run fails pages
    # like one that never ran. The run of 2026-12-28 on the box exited 1 on
    # "extraction failed (model exit 1)" and moved ran_at, so the 26-hour
    # dead-man stayed quiet.
    assert env.run(DAY_24) == 0
    monkeypatch.setenv("UNROUTED_MODEL_CMD", "false")
    assert env.run(DAY_25) == 1
    doc = env.doc()
    assert doc["ran_at"] == DAY_25 and doc["ok_at"] == DAY_24
    capsys.readouterr()
    at = DAY_24 + 26 * 3600 + 300  # 26h05m after the clean run
    late = ["--check", "--state", str(env.state), "--now", str(at)]
    assert unrouted.main(late) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["stale"] is True and out["ok_at"] == DAY_24
    assert out["missed_day"] == "2026-11-25"
    monkeypatch.setenv("UNROUTED_MODEL_CMD", f"{sys.executable} {FAKE_MODEL}")
    assert env.run(DAY_25 + 3600) == 0
    assert env.doc()["ok_at"] == DAY_25 + 3600
    capsys.readouterr()
    assert unrouted.main(late) == 0


def test_a_first_run_that_exits_1_records_no_clean_run(env, monkeypatch, capsys):
    monkeypatch.setenv("UNROUTED_MODEL_CMD", "false")
    assert env.run(DAY_24) == 1
    assert env.doc()["ran_at"] == DAY_24 and "ok_at" not in env.doc()
    capsys.readouterr()
    check = ["--check", "--state", str(env.state), "--now", str(DAY_24)]
    assert unrouted.main(check) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["stale"] is True and out["missed_day"] == "2026-11-24"


def test_unreadable_chats_leave_the_missed_days_for_the_next_run(env, monkeypatch):
    assert env.run(DAY_24) == 0
    monkeypatch.setenv("UNROUTED_CHATS_CMD", "false")
    assert unrouted.main(["--state", str(env.state), "--now", str(DAY_25 + 86400)]) == 1
    assert last_day(env) == "2026-11-24" and env.doc()["ran_at"] == DAY_24
    monkeypatch.delenv("UNROUTED_CHATS_CMD")
    assert env.run(DAY_25 + 86400 + 3600) == 0
    assert last_day(env) == "2026-11-26" and len(env.filed()) == 4


def test_a_gap_within_the_bound_is_read_whole(env):
    assert env.run(DAY_24) == 0
    assert env.run(DAY_24 + 7 * 86400) == 0  # 2026-11-25 .. 2026-12-01: seven days
    assert last_day(env) == "2026-12-01" and env.doc()["gaps"] == []
    assert len(env.filed()) == 4


def test_a_gap_beyond_the_bound_is_reported_not_skipped_silently(env, capsys):
    assert env.run(DAY_24) == 0
    capsys.readouterr()
    now = DAY_24 + 20 * 86400  # yesterday is 2026-12-14: 20 days unchecked
    assert env.run(now) == 0
    doc = env.doc()
    assert doc["gaps"] == [
        {"from": "2026-11-25", "to": "2026-12-07", "days": 13, "noted_at": now}
    ]
    assert "13 day(s) 2026-11-25..2026-12-07" in capsys.readouterr().err
    assert last_day(env) == "2026-12-14"  # the seven newest days were read
    assert env.filed() == []  # 2026-11-25 was cut: its asks are not filed
    # The note stays on the page for the state's seven days, then ages out.
    assert env.run(now + 6 * 86400) == 0
    assert len(env.doc()["gaps"]) == 1
    assert env.run(now + 7 * 86400) == 0
    assert env.doc()["gaps"] == []


def test_a_dry_run_backfills_and_writes_nothing(env, capsys):
    assert env.run(DAY_24) == 0
    capsys.readouterr()
    before = (env.state / "unrouted.json").read_text()
    out = dry(env, DAY_25 + 86400, capsys)
    assert out["days"] == ["2026-11-25", "2026-11-26"] and out["gap"] is None
    assert len([i for i in out["items"] if not i["routed"]]) == 4
    assert (env.state / "unrouted.json").read_text() == before
    assert env.filed() == []
    assert json.loads((env.state / "filed.json").read_text()) == {}


def test_an_ask_and_a_promise_are_filed_one_way_with_a_receipt_each(env, tmp_path):
    """One door call per item and one `filed.json`, whatever the kind: the
    only state besides the unrouted list is that file and the `last_day` mark."""
    chats = tmp_path / "kinds.jsonl"
    chats.write_text(
        "".join(
            json.dumps(m) + "\n"
            for m in (
                chat("2026-11-25T09:00:00.000Z", "user", "do this", owner=True),
                chat("2026-11-25T09:00:10.000Z", "assistant", "Noted."),
                chat("2026-11-25T17:00:00.000Z", "user", "thanks", owner=True),
                chat("2026-11-25T17:00:10.000Z", "assistant", "I will look at it."),
            )
        )
    )
    assert env.run(DAY_25, "--chats", str(chats)) == 0
    doc = env.doc()
    assert sorted(i["kind"] for i in doc["items"]) == ["ask", "promise"]
    assert all(i["filed"].startswith("spool:") for i in doc["items"])
    titles = " ".join(f["title"] for f in env.filed())
    assert "Unrouted ask" in titles and "Unrouted promise" in titles
    saved = json.loads((env.state / "filed.json").read_text())
    assert set(saved) == {i["fingerprint"] for i in doc["items"]}
    assert {v["receipt"] for v in saved.values()} == {i["filed"] for i in doc["items"]}
    assert sorted(p.name for p in env.state.iterdir()) == [
        "filed.json",
        "unrouted.json",
    ]


def test_a_bad_day_is_usage(env):
    assert env.run(DAY_25, "--day", "yesterday") == 64


def test_the_model_runs_with_no_tools_and_no_settings(monkeypatch):
    monkeypatch.delenv("UNROUTED_MODEL_CMD", raising=False)
    argv = unrouted.model_argv("haiku")
    for flag in (
        "--tools",
        "--strict-mcp-config",
        "--setting-sources",
        "--no-session-persistence",
    ):
        assert flag in argv
    assert argv[argv.index("--model") + 1] == "haiku"
    assert argv[argv.index("--tools") + 1] == ""


def test_the_model_answer_is_checked():
    answer = json.dumps(
        {
            "items": [
                {"kind": "ask", "msg": 1, "quote": "a"},
                {"kind": "promise", "msg": 9, "quote": "out of range"},
                {"kind": "note", "msg": 1, "quote": "not a kind"},
                {"kind": "promise", "msg": 2, "about": 1, "quote": "b", "receipt": 7},
            ]
        }
    )
    got = unrouted.parse_items(f"Here you go: {answer}", 0, 3)
    assert [(i["kind"], i["msg"], i["about"], i["receipt"]) for i in got] == [
        ("ask", 1, None, None),
        ("promise", 2, 1, None),
    ]
    with pytest.raises(ValueError):
        unrouted.parse_items("no json", 0, 3)


def test_replay_catches_the_named_asks_synthetic(env, capsys):
    caught = set()
    for now in (DAY_24, DAY_25):
        caught |= {minute(i["ask_at"]) for i in dry(env, now, capsys)["items"]}
    assert set(TARGETS) <= caught


REPLAY = Path(
    os.environ.get("UNROUTED_REPLAY")
    or Path.home() / ".local/share/lifekit-unrouted/replay.jsonl"
)


@pytest.mark.skipif(
    not REPLAY.is_file()
    or not shutil.which(os.environ.get("UNROUTED_CLAUDE") or "claude"),
    reason="the private replay corpus (UNROUTED_REPLAY) or Claude Code is not on this host",
)
def test_replay_catches_the_named_asks_real(tmp_path):
    """The real 2026-11-22..26 chats through the real model (the host only)."""
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("UNROUTED_") or k == "UNROUTED_CLAUDE"
    }
    caught = set()
    for day in ("2026-11-24", "2026-11-25"):
        res = subprocess.run(
            [
                sys.executable, str(SCRIPT), "--chats", str(REPLAY), "--day", day,
                "--state", str(tmp_path), "--no-file",
                "--model", os.environ.get("UNROUTED_MODEL") or unrouted.DEFAULT_MODEL,
            ],
            env=env, capture_output=True, text=True, timeout=1200,
        )  # fmt: skip
        assert res.returncode in (0, 1), res.stderr
        out = json.loads(res.stdout)
        assert not any("extraction failed" in e for e in out["errors"]), out["errors"]
        caught |= {minute(i["ask_at"]) for i in out["items"]}
    missed = set(TARGETS) - caught
    assert not missed, f"the extractor missed {sorted(missed)}"


def run_installer(tmp_path, **extra):
    root = tmp_path / "root"
    res = subprocess.run(
        ["bash", str(REPO / "scripts/unrouted/install-unrouted.sh")],
        env={
            "PATH": "/usr/bin:/bin",
            "INSTALL_ROOT": str(root),
            "SYSTEMCTL": "true",
            "ADMIN_USER": "ops",
            **extra,
        },
        capture_output=True,
        text=True,
    )
    return root, res


def test_installer_renders_the_unit(tmp_path):
    root, res = run_installer(tmp_path)
    assert res.returncode == 0, res.stderr
    unit = (root / "etc/systemd/system/lifekit-unrouted.service").read_text()
    assert "__" not in unit
    assert "User=ops" in unit
    (start,) = [line for line in unit.splitlines() if line.startswith("ExecStart=")]
    assert start == (
        "ExecStart=/usr/bin/python3 /srv/lifekit-stack/scripts/unrouted/unrouted.py"
        " --state /var/lib/lifekit-fleet/unrouted"
        " --receipt-file /var/lib/lifekit/intake/index.md"
    )
    (environment,) = [
        line for line in unit.splitlines() if line.startswith("Environment=")
    ]
    assert environment == (
        'Environment="PATH=/home/ops/.local/bin:/usr/local/sbin:/usr/local/bin:'
        '/usr/sbin:/usr/bin:/sbin:/bin" "UNROUTED_CLAUDE=/srv/lifekit-stack/scripts/unrouted/gateway-claude.sh"'
    )
    assert "ProtectSystem=strict" in unit
    (acl,) = [line for line in unit.splitlines() if line.startswith("ExecStartPre=")]
    assert acl.startswith("ExecStartPre=+/usr/bin/setfacl ")
    assert "u:ops:rwX" in acl and acl.endswith(" /var/lib/lifekit/intake")
    assert (root / "etc/systemd/system/lifekit-unrouted.timer").is_file()
    assert (root / "var/lib/lifekit-fleet/unrouted").is_dir()
