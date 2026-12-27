"""kit-relay's `day` verb: Kit's read of the fleet floor for the evening journal.

Intent: the owner asked that the evening journal arrive with its floors filled in
from what Kit can see, the fleet lane from the cards they answered that day
(the lens page's floor: 1 card answered). The relay's other verbs and its
stand-ins are test_kit_relay.py's, and the stand-in infinitary-axi that answers
`api inf:sql:query` with sqlite3 is test_kit_relay_steps.py's. Here the record
also holds the columns of the app's published view v_cards_v1, with the
resolutions the app writes: a button the owner pressed keeps its label, a card
its author closed or a request that ended keeps none.
"""

# ruff: noqa: F401, F811 - the shared fixtures are imported, then named as arguments
import datetime
import json
import sqlite3
import subprocess
import zoneinfo

import pytest
from test_kit_relay import (
    CLIENT,
    CONF,
    FAKE_SSH_FORCED,
    lines,
    recording_ssh,
    write_exec,
)
from test_kit_relay_steps import StepsRelay, ms, work

# v_cards_v1's columns as the Infinitary app publishes the view.
CARD_VIEW_COLUMNS = (
    "card_id task_id key author title status created_at resolved_at chosen_action"
    " action_label replies model"
).split()
DUBLIN = zoneinfo.ZoneInfo("Europe/Dublin")


class DayRelay(StepsRelay):
    def cards(self, rows: list[dict]) -> None:
        """The app's cards as its published view v_cards_v1 shows them."""
        db = sqlite3.connect(self.state / "record.sqlite")
        db.execute(f"CREATE TABLE v_cards_v1 ({', '.join(CARD_VIEW_COLUMNS)})")
        for n, row in enumerate(rows, 1):
            full = {"card_id": f"card-{n:04d}", "status": "ready", "replies": 0, **row}
            db.execute(
                f"INSERT INTO v_cards_v1 ({', '.join(full)}) VALUES"
                f" ({', '.join('?' * len(full))})",
                list(full.values()),
            )
        db.commit()
        db.close()


@pytest.fixture
def relay(tmp_path):
    return DayRelay(tmp_path)


def card(resolved: str | None, action: str | None, label: str | None, **more) -> dict:
    return {
        "author": more.pop("author", "crewmate"),
        "title": "A decision",
        "created_at": ms("2026-12-27T08:00:00+00:00"),
        "resolved_at": None if resolved is None else ms(resolved),
        "chosen_action": action,
        "action_label": label,
        **more,
    }


def day(relay, on: str | None = None, sender: tuple[str, ...] = ()):
    result = relay.run("day" + (f" {on}" if on else ""), sender=sender)
    return result, (lines(result)[0] if result.returncode == 0 else None)


def test_day_counts_the_cards_the_owner_answered_and_the_changes_merged(relay):
    relay.cards(
        [
            # Answered on 27 Dec: three buttons the owner pressed, one of them an
            # integration's own consent card.
            card("2026-12-27T09:24:00+00:00", "merge", "Merge when checks pass"),
            card("2026-12-27T21:40:00+00:00", "leave-as-is", "Leave it"),
            card(
                "2026-12-27T13:05:00+00:00",
                "task",
                "Allow for this task",
                author="host",
            ),
            # Not answers: closed by its author, a secrets request that ended,
            # still open, and answers on the days either side.
            card("2026-12-27T10:00:00+00:00", "close", None),
            card(
                "2026-12-27T11:00:00+00:00",
                "This Secrets request is no longer waiting.",
                None,
                author="host",
            ),
            card(None, None, None),
            card("2026-12-26T23:59:59+00:00", "merge", "Merge when checks pass"),
            card("2026-12-28T00:00:00+00:00", "merge", "Merge when checks pass"),
        ]
    )
    relay.record(
        [
            work("merged", "2026-12-27T00:00:00+00:00"),
            work("merged", "2026-12-27T19:12:00+00:00"),
            # A step closed without a merge, and merges on the days either side.
            work("finished", "2026-12-27T15:00:00+00:00"),
            work("merged", "2026-12-26T23:59:59+00:00"),
            work("merged", "2026-12-28T00:00:00+00:00"),
        ]
    )
    write_exec(relay.bin / "ssh", FAKE_SSH_FORCED)
    # Through Kit's client and the forced command, as lens.py day runs it.
    result = subprocess.run(
        ["sh", str(CLIENT), "day", "2026-12-27"],
        env=relay.env,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert lines(result) == [
        {
            "schema": "kit-relay-day.v1",
            "zone": "Europe/Dublin",
            "day": "2026-12-27",
            "cards_answered": 3,
            "changes_merged": 2,
        }
    ]
    # One read through the app's two published views; the client named only the day.
    [call] = relay.calls()
    assert call["argv"][:2] == ["api", "inf:sql:query"]
    assert json.loads(call["argv"][2])["views"] == ["v_cards_v1", "v_tasks_v1"]
    assert call["env"] == {
        "HOME": relay.env["HOME"],
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
    }
    assert "day day=2026-12-27 exit=0" in relay.logged()


def test_a_day_is_the_owners_calendar_day(relay):
    # Summer time in Dublin is UTC+1: 23:30 UTC on 14 July is 00:30 on 15 July.
    relay.cards(
        [
            card("2026-07-14T22:59:00+00:00", "merge", "Merge when checks pass"),
            card("2026-07-14T23:30:00+00:00", "merge", "Merge when checks pass"),
            card("2026-07-15T22:30:00+00:00", "merge", "Merge when checks pass"),
            card("2026-07-15T23:00:00+00:00", "merge", "Merge when checks pass"),
        ]
    )
    relay.record([work("merged", "2026-07-14T23:10:00+00:00")])
    result, out = day(relay, "2026-07-15")
    assert result.returncode == 0, result.stderr
    assert (out["cards_answered"], out["changes_merged"]) == (2, 1)


def test_day_with_no_date_reads_today(relay):
    relay.cards([])
    relay.record([])
    before = datetime.datetime.now(DUBLIN).date().isoformat()
    result, out = day(relay)
    after = datetime.datetime.now(DUBLIN).date().isoformat()
    assert result.returncode == 0, result.stderr
    # A run across midnight may read either day.
    assert out["day"] in {before, after}
    assert (out["cards_answered"], out["changes_merged"]) == (0, 0)
    assert "day day=today exit=0" in relay.logged()


@pytest.mark.parametrize(
    "sender", [("dashboard",), ("finance-sentry",), ("openclaw",), ("connector",)]
)
def test_day_is_kits_read_alone(relay, sender):
    result, _ = day(relay, "2026-12-27", sender)
    assert result.returncode == 64
    assert result.stderr.decode() == (
        "kit-relay: refused: day is Kit's read; this key has note and receipts\n"
    )
    assert relay.calls() == []


@pytest.mark.parametrize(
    "cmd",
    [
        "day 2026-02-30",
        "day 2026-13-01",
        "day 2026-12-7",
        "day 26-12-27",
        "day today",
        "day 2026-12-27 2026-12-26",
        "day 1999-12-27",
    ],
)
def test_day_takes_one_date_or_none(relay, cmd):
    result = relay.run(cmd)
    assert result.returncode == 64
    assert result.stderr.decode().startswith("kit-relay: refused: ")
    assert relay.calls() == []


@pytest.mark.parametrize(
    "mode, why",
    [
        ("closed", "Infinitary is not open, so infinitary-axi cannot reach it"),
        ("garbage", "unreadable answer from Infinitary"),
        ("sql-refused", "the record refused the count: "),
    ],
)
def test_a_day_that_cannot_be_read_exits_75_and_prints_nothing(relay, mode, why):
    relay.cards([])
    relay.record([])
    relay.set_mode(mode)
    result, _ = day(relay, "2026-12-27")
    assert result.returncode == 75
    assert result.stdout == b""
    err = result.stderr.decode()
    assert err.startswith("kit-relay: refused: day not read from Infinitary (")
    assert why in err


def test_client_day_with_and_without_a_date(recording_ssh):
    result, argv, sent = recording_ssh("day")
    assert result.returncode == 0
    assert argv == ["-F", CONF, "relay", "day"]
    assert sent == b""
    _, argv, _ = recording_ssh("day", "2026-12-26")
    assert argv == ["-F", CONF, "relay", "day", "2026-12-26"]


@pytest.mark.parametrize(
    "args", [["day", "today"], ["day", "2026-12"], ["day", "2026-12-27", "extra"]]
)
def test_client_refuses_a_day_word_that_is_not_one_date(recording_ssh, args):
    result, argv, _ = recording_ssh(*args)
    assert result.returncode == 64
    assert argv is None
