"""The evening journal's prefill (skills/lens-replies/lens.py day).

Intent: the owner's "This sucks" to the evening journal of 27 Dec, which asked
them to type every floor and the day from nothing. Kit fills in what it can see:
each floor lane from its reader (a LeetCode problem solved, a LearnHarness
session, a set in wger, a card answered in Infinitary) and the note's Log lines
for the journal draft, so the owner confirms or edits with one reply. A lane is
y only when its reader saw it, or the owner already kept it y that day.

Each reader is the real one: learnclaw's daily.py over a learning page shaped as
test_leetcode_daily's, an index.json written by learnharness-sync's index.py,
wger.py against test_wger_skill's FakeWger, and Kit's relay.sh through the
forced command and the record of test_kit_relay_day.
"""

# ruff: noqa: F401, F811 - the shared fixtures are imported, then named as arguments
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
from test_kit_relay import CLIENT, FAKE_SSH_FORCED, write_exec
from test_kit_relay_day import DayRelay, card
from test_kit_relay_steps import work
from test_leetcode_daily import DAILY, daily, vault
from test_wger_skill import EXERCISES, TOKEN, WGER, FakeWger, wger

REPO = DAILY.parents[2]
LENS = REPO / "skills/lens-replies/lens.py"
INDEX = REPO / "scripts/learnharness-sync/index.py"
SUNDAY = "2026-12-27"
HACK, BENCH = EXERCISES["Hack Squat"], EXERCISES["Bench Press"]

# Kit's daily note as the morning brief and the day's chat leave it.
NOTE = """## Plan - Sunday 27 Dec
- 10:00-11:00 weekly review
- 15:00-16:30 gym, full body

## Log
- 09:23 Sorted the week's open decisions with the fleet
- 14:10 Booked the dentist for Tuesday 10:30

## Open items
- none
"""


@pytest.fixture
def day(tmp_path, vault, wger):
    notes = tmp_path / "notes"
    notes.mkdir()
    # The last two weeks' Floors lines name the page's lanes, in its order.
    (notes / "2026-12-20.md").write_text(
        "## Floors\n- interview n, learning y, body y, fleet y\n"
    )
    mirror = tmp_path / "mirror"
    (mirror / "chats").mkdir(parents=True)
    relay = DayRelay(tmp_path)
    write_exec(relay.bin / "ssh", FAKE_SSH_FORCED)
    FakeWger.logs = []
    base = wger("check").stdout.splitlines()[0].rsplit(" ", 1)[1]

    class Day:
        def __init__(self):
            self.notes, self.mirror, self.relay = notes, mirror, relay
            self.answered: list[dict] = []
            self.closed: list[dict] = []
            self.note(NOTE)
            self.index()

        def index(self) -> None:
            """The index learnharness-sync writes after a pull from the PC."""
            r = subprocess.run(
                [sys.executable, str(INDEX), str(mirror)],
                capture_output=True,
                text=True,
                check=False,
            )
            assert r.returncode == 0, r.stderr

        def note(self, text: str) -> None:
            (notes / f"{SUNDAY}.md").write_text(text)

        def solve(self, slug: str, on: str = SUNDAY) -> None:
            r = daily(
                vault,
                *("done", slug, "--pattern", "p", "--time", "t", "--space", "s"),
                *("--date", on),
                day=on,
            )
            assert r.returncode == 0, r.stderr

        def session(self, name: str, title: str, updated: str) -> None:
            """A LearnHarness chat as the PC keeps it, then the index the sync writes."""
            (mirror / "chats" / name).write_text(
                json.dumps(
                    {
                        "title": title,
                        "kind": "teach",
                        "updatedAt": updated,
                        "messages": [{"role": "user", "content": "Teach me."}],
                    }
                )
            )
            self.index()

        def synced(self, at: str) -> None:
            (mirror / ".synced-at").write_text(at + "\n")

        def sets(self, exercise: int, *reps: int, on: str = SUNDAY) -> None:
            for n in reps:
                FakeWger.logs.append(
                    {
                        "id": len(FakeWger.logs) + 1,
                        "exercise": exercise,
                        "date": f"{on}T15:20:00+00:00",
                        "repetitions": f"{n}.00",
                        "weight": "80.00",
                        "weight_unit": 1,
                    }
                )

        def run(self, *args: str) -> subprocess.CompletedProcess:
            relay.cards(self.answered)
            relay.record(self.closed)
            env = {
                **relay.env,
                "LENS_NOTES": str(notes),
                "LENS_DAILY": str(DAILY),
                "LEARNING_VAULT": str(vault),
                "LENS_MIRROR": str(mirror),
                "LENS_WGER": str(WGER),
                "WGER_BASE_URL": base,
                "WGER_API_TOKEN": TOKEN,
                "LENS_RELAY": str(CLIENT),
            }
            return subprocess.run(
                [sys.executable, str(LENS), "day", *args],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )

        def lines(self) -> list[str]:
            r = self.run("--date", SUNDAY)
            assert r.returncode == 0, r.stderr
            return r.stdout.splitlines()

    return Day()


def test_each_lane_is_filled_from_what_its_reader_saw(day):
    day.solve("two-sum")
    day.solve("group-anagrams", on="2026-12-24")  # earlier in the week
    day.session("c1.json", "Consistent hashing", "2026-12-27T19:40:12.345Z")
    day.synced("2026-12-27T20:05:00Z")
    day.sets(HACK, 8, 8, 8)
    day.sets(BENCH, 6, 6)
    day.answered = [
        card("2026-12-27T09:24:00+00:00", "merge", "Merge when checks pass"),
        card("2026-12-27T10:00:00+00:00", "close", None),
    ]
    day.closed = [work("merged", "2026-12-27T19:12:00+00:00")]
    assert day.lines() == [
        "Day: Sun 27 Dec",
        "Floors: interview y, learning y, body y, fleet y",
        "Seen: interview solved Two Sum · learning 1 session: Consistent hashing"
        " · body 5 sets in wger · fleet 1 card answered, 1 change merged",
        "Log:",
        "- 09:23 Sorted the week's open decisions with the fleet",
        "- 14:10 Booked the dentist for Tuesday 10:30",
    ]


def test_a_lane_no_reader_saw_is_n_and_says_what_was_read(day):
    day.session("c1.json", "Consistent hashing", "2026-12-20T18:00:00.000Z")
    day.synced("2026-12-27T20:05:00Z")
    day.sets(HACK, 8, 8, on="2026-12-26")
    day.closed = [work("merged", "2026-12-27T19:12:00+00:00")]
    assert day.lines()[1:3] == [
        "Floors: interview n, learning n, body n, fleet n",
        "Seen: interview none solved · learning no session since Sun 20 Dec"
        " · body nothing logged in wger · fleet no card answered, 1 change merged",
    ]


def test_a_mirror_the_pc_has_not_synced_today_says_so(day):
    # The sessions live on the PC: a session done today may not be in the copy yet.
    day.session("c1.json", "Consistent hashing", "2026-12-20T18:00:00.000Z")
    day.synced("2026-12-26T10:05:14Z")
    assert "learning no session synced since Sat 26 Dec" in day.lines()[2]


def test_a_lane_the_owner_kept_y_today_stays_y(day):
    # They said "gym done, floors: b" after a walk wger cannot see.
    day.note(NOTE + "\n## Floors\n- interview n, learning n, body y, fleet n\n")
    day.synced("2026-12-27T20:05:00Z")
    lines = day.lines()
    assert lines[1] == "Floors: interview n, learning n, body y, fleet n"
    assert "body kept today" in lines[2]


def test_a_reader_that_fails_leaves_its_lane_n_and_names_it_for_the_crew(day):
    day.synced("2026-12-27T20:05:00Z")
    FakeWger.mode = "revoked"
    day.relay.set_mode("closed")
    r = day.run("--date", SUNDAY)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert lines[1] == "Floors: interview n, learning n, body n, fleet n"
    assert lines[2] == (
        "Seen: interview none solved · learning no session"
        " · body not read · fleet not read"
    )
    (not_read,) = [ln for ln in lines if ln.startswith("Not read: ")]
    assert not_read.startswith("Not read: body (exit ")
    assert "rejected the token" in not_read
    assert (
        "; fleet (exit 75: kit-relay: refused: day not read from Infinitary" in not_read
    )


def test_the_lanes_are_the_ones_the_notes_floors_lines_name(day):
    # The owner added a lane on the page: lens-replies writes it from then on.
    (day.notes / "2026-12-21.md").write_text(
        "## Floors\n- interview n, learning y, body y, fleet y, home y\n"
    )
    day.synced("2026-12-27T20:05:00Z")
    lines = day.lines()
    assert lines[1] == "Floors: interview n, learning n, body n, fleet n, home n"
    assert lines[2].endswith(" · home no reader")


def test_the_days_journal_lines_are_printed_for_the_draft(day):
    day.note(NOTE + "\n## Journal\n- 18:02 Quiet day, calm.\n")
    day.synced("2026-12-27T20:05:00Z")
    assert day.lines()[-2:] == ["Journal kept today:", "- 18:02 Quiet day, calm."]


def test_a_note_with_no_log_says_none(day):
    day.note("## Plan - Sunday 27 Dec\n- 10:00-11:00 weekly review\n")
    day.synced("2026-12-27T20:05:00Z")
    assert day.lines()[3:] == ["Log: none"]
