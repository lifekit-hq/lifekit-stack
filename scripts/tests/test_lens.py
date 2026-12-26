"""The lens reviews' counts (skills/lens-replies/lens.py).

Intent (the owner's lens-loop spec, Dec 25, 2026): the Sunday review shows each
lane's floors as x/7 against the week before, the week's journal and the
experiments due; the first-Sunday monthly review sets last month's floors and its
first and last journal line against the month before. The notes are laid out as
Kit's daily notes are, with the lines the lens-replies skill writes.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

LENS = Path(__file__).resolve().parents[2] / "skills/lens-replies/lens.py"

WEEK = {
    "2026-12-14": {"floors": ["study y, body y, craft y, home y"]},
    "2026-12-16": {"floors": ["study y, body n, craft y, home y"]},
    "2026-12-18": {"floors": ["study n, body y, craft n, home y"]},
    "2026-12-20": {
        "journal": ["21:47 Slow Sunday, cleaned up and cooked for the week. Calm."],
        "floors": ["study n, body y, craft n, home y"],
    },
    "2026-12-21": {
        "journal": ["21:52 Finished the chapter I was stuck on. Tired but pleased."],
        "floors": ["study y, body y, craft n, home y"],
    },
    # 2026-12-22 has no note; 2026-12-23 has its plan and nothing else.
    "2026-12-23": {},
    "2026-12-24": {
        "journal": ["22:31 Family call ran long, no time for the gym. Fine anyway."],
        # A second line the same evening corrects the first.
        "floors": [
            "study n, body n, craft n, home n",
            "study y, body n, craft n, home y",
        ],
    },
    "2026-12-25": {
        "journal": [
            "22:53 Walked two hours since nothing was open. Legs done, mood good.",
            "23:40 Forgot: played guitar for twenty minutes.",
        ],
        "floors": ["study n, body y, craft y, home n"],
    },
    "2026-12-26": {"floors": ["study y, body y, craft n, home y"]},
}

EXPERIMENTS = """# Experiments

- 2026-11-28 | no phone in bed | watch: journal | review: 2026-12-19
- 2026-12-05 | creatine 5 g a day | watch: energy | review: 2026-12-26
- 2026-12-12 | cold shower after the gym | watch: journal | review: 2027-01-02
- 2026-11-01 | earlier bedtime | watch: journal | review: 2026-11-22 | keep 2026-11-22
- 2026-12-20 | stretch before bed watch journal
"""


def write_notes(folder: Path, notes: dict[str, dict]) -> None:
    for day, parts in notes.items():
        text = (
            f"## Plan - {day}\n- 07:30-08:15 study (assumed)\n\n## Open items\n- none\n"
        )
        if "journal" in parts:
            text += "\n## Journal\n" + "".join(f"- {j}\n" for j in parts["journal"])
        if "floors" in parts:
            text += "\n## Floors\n" + "".join(f"- {f}\n" for f in parts["floors"])
        (folder / f"{day}.md").write_text(text)


def lens(folder: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(LENS), *args],
        env={**os.environ, "LENS_NOTES": str(folder)},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def notes(tmp_path):
    write_notes(tmp_path, WEEK)
    (tmp_path / "experiments.md").write_text(EXPERIMENTS)
    return tmp_path


def test_the_week_counts_each_lane_out_of_seven_days_against_the_week_before(notes):
    r = lens(notes, "week", "--to", "2026-12-26")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines()[:8] == [
        "Week: Sun 20 Dec to Sat 26 Dec",
        "Floors (recorded on 5 of 7 days): study 3/7 (week before 2/7),"
        " body 4/7 (week before 2/7), craft 1/7 (week before 2/7),"
        " home 4/7 (week before 3/7)",
        "Journal (5 entries on 4 of 7 days):",
        "- Sun 20 Dec 21:47 Slow Sunday, cleaned up and cooked for the week. Calm.",
        "- Mon 21 Dec 21:52 Finished the chapter I was stuck on. Tired but pleased.",
        "- Thu 24 Dec 22:31 Family call ran long, no time for the gym. Fine anyway.",
        "- Fri 25 Dec 22:53 Walked two hours since nothing was open. Legs done, mood good.",
        "- Fri 25 Dec 23:40 Forgot: played guitar for twenty minutes.",
    ]


def test_the_week_names_the_experiments_due_and_running_and_leaves_closed_ones_out(
    notes,
):
    r = lens(notes, "week", "--to", "2026-12-26")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines()[8:] == [
        "Experiments due: no phone in bed (since 2026-11-28, watch: journal,"
        " review 2026-12-19); creatine 5 g a day (since 2026-12-05, watch: energy,"
        " review 2026-12-26)",
        "Experiments running: cold shower after the gym (since 2026-12-12,"
        " watch: journal, review 2027-01-02)",
        "Experiments: line 7 of experiments.md does not parse and is left out",
    ]


def test_a_week_with_no_lines_says_so(tmp_path):
    r = lens(tmp_path, "week", "--to", "2026-12-26")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [
        "Week: Sun 20 Dec to Sat 26 Dec",
        "Floors: none recorded",
        "Journal: no entries",
        "Experiments: none open",
    ]


NOVEMBER = {
    "2026-11-20": {
        "journal": ["21:05 Started the new routine. Nervous."],
        "floors": ["study y, body y, craft y, home y"],
    },
    "2026-11-30": {"floors": ["study n, body y, craft n, home y"]},
}
FIRST_OF_DECEMBER = {
    "2026-12-01": {
        "journal": ["21:15 First day back after the trip. Unpacked, early night."],
        "floors": ["study y, body n, craft n, home y"],
    },
}


def test_the_month_sets_floors_and_journal_against_the_month_before(notes):
    write_notes(notes, {**NOVEMBER, **FIRST_OF_DECEMBER})
    r = lens(notes, "month", "--month", "2026-12")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [
        "Month: December 2026 (31 days) against November 2026 (30 days)",
        "Floors (recorded on 9 of 31 days): study 6/31 (November 1/30),"
        " body 6/31 (November 2/30), craft 3/31 (November 1/30),"
        " home 8/31 (November 2/30)",
        "Journal December: 6 entries on 5 of 31 days",
        "Journal November: 1 entry on 1 of 30 days",
        "First line: Tue 1 Dec 21:15 First day back after the trip. Unpacked, early night.",
        "Last line: Fri 25 Dec 23:40 Forgot: played guitar for twenty minutes.",
    ]


def test_january_is_set_against_the_december_before_it(notes):
    write_notes(
        notes,
        {
            "2027-01-02": {
                "journal": ["21:30 New year, slow start. Ok."],
                "floors": ["study y, body y, craft n, home y"],
            }
        },
    )
    r = lens(notes, "month", "--month", "2027-01")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines()[:2] == [
        "Month: January 2027 (31 days) against December 2026 (31 days)",
        "Floors (recorded on 1 of 31 days): study 1/31 (December 5/31),"
        " body 1/31 (December 6/31), craft 0/31 (December 3/31),"
        " home 1/31 (December 7/31)",
    ]


def test_a_missing_notes_folder_fails_with_one_line(tmp_path):
    r = lens(tmp_path / "gone", "week")
    assert r.returncode == 1
    assert r.stdout == ""
    assert r.stderr == f"lens: no notes folder at {tmp_path / 'gone'}\n"
