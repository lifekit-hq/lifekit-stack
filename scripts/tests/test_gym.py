"""Kit's gym-day plan line and weekly session count (skills/workout-log/gym.py).

Intent (the owner, 2026-12-21): the gym line progresses from the last wger session,
the health page's split is the one routine source, and the Sunday review says how
many of the week's sessions were done. wger is test_wger_skill's stand-in.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest
from test_wger_skill import (  # noqa: F401 - wger is a fixture
    EXERCISES,
    TOKEN,
    WGER,
    FakeWger,
    wger,
)

GYM = WGER.parent / "gym.py"
# The Split section as the owner's health page lays it out.
PAGE = """## Exercise schedule
**Gym 3pm-5pm, Mon/Wed/Fri.**

### Split
- **Monday / Wednesday / Friday — full body** (hack squat, bench, incline walk)

All sessions are full body.

## Biometrics
- **Height:** (not an exercise list)
"""
MONDAY = "2026-12-28"


@pytest.fixture
def gym(wger, tmp_path):  # noqa: F811
    page = tmp_path / "health.md"
    page.write_text(PAGE, encoding="utf-8")
    FakeWger.logs = []

    def run(*args: str):
        base = wger("check").stdout.splitlines()[0].rsplit(" ", 1)[1]
        env = {
            "PATH": os.environ["PATH"],
            "WGER_BASE_URL": base,
            "WGER_API_TOKEN": TOKEN,
            "LIFEKIT_HEALTH_PAGE": str(page),
        }
        return subprocess.run(
            [sys.executable, str(GYM), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    return run


def session(exercise: int, day: str, weight: str, *reps: int) -> None:
    """Sets as wger answers them: decimal strings, one log per set."""
    for n in reps:
        FakeWger.logs.append(
            {
                "id": len(FakeWger.logs) + 1,
                "exercise": exercise,
                "date": f"{day}T12:00:00+00:00",
                "repetitions": f"{n}.00",
                "weight": weight,
                "weight_unit": 1,
            }
        )


HACK, BENCH = 300, 192


def plan(gym, on: str = MONDAY) -> str:
    r = gym("plan", "--date", on)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_each_lift_progresses_from_its_last_session(gym):
    session(HACK, "2026-12-21", "80.00", 8, 8, 8)
    session(HACK, "2026-12-23", "80.00", 9, 9, 9)
    session(BENCH, "2026-12-23", "60.00", 12, 12, 12)
    assert plan(gym) == (
        "Mon full body (from wger, last session 23 Dec): "
        "hack squat 3x10@80kg, bench 3x8@62.5kg, incline walk"
    )


def test_a_split_with_no_logs_is_planned_without_weights(gym):
    assert plan(gym) == (
        "Mon full body (no wger session for these yet): "
        "hack squat 3x8-12, bench 3x8-12, incline walk"
    )


@pytest.mark.parametrize(
    ("logged", "wanted"),
    [
        # Three sessions with no more work than the first: deload 10%.
        (["2026-12-18", "2026-12-21", "2026-12-23"], "bench 3x8@55kg"),
        # Over four weeks off: restart 10% lighter.
        (["2026-11-25"], "bench 3x8@55kg"),
    ],
)
def test_a_stall_or_a_long_break_lightens_the_lift(gym, logged, wanted):
    for day in logged:
        session(BENCH, day, "60.00", 9, 9, 9)
    assert wanted in plan(gym)


def test_the_week_counts_the_days_with_a_log_out_of_the_split(gym):
    session(HACK, "2026-12-20", "80.00", 8)  # the day before the window
    session(HACK, "2026-12-21", "80.00", 8, 8, 8)
    session(BENCH, "2026-12-21", "60.00", 8, 8, 8)
    session(HACK, "2026-12-25", "80.00", 9, 9, 9)
    r = gym("week", "--to", "2026-12-27")
    assert r.returncode == 0, r.stderr
    assert r.stdout == "Gym: 2/3 sessions logged in wger (Mon 21 Dec, Fri 25 Dec)\n"


def test_the_split_is_the_routine_wger_is_given(gym, wger, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setitem(EXERCISES, "Walking", 1104)
    # --out, as the skill runs it: a `> FILE` redirect would ask the owner first.
    definition = tmp_path / "routine.json"
    r = gym("routine", "--out", str(definition))
    assert (r.returncode, r.stdout) == (0, ""), r.stderr
    r = wger("routine", str(definition), "--dry-run")
    assert r.returncode == 0, r.stderr
    days = r.stdout.splitlines()[1:]
    assert days == [
        f"  {day} - Full body: hack squat 3x8-12, bench 3x8-12, incline walk 1x15-15"
        for day in ("Mon", "Wed", "Fri")
    ]


def test_a_page_without_a_split_says_so(gym, tmp_path):
    (tmp_path / "health.md").write_text("## Exercise schedule\n", encoding="utf-8")
    r = gym("plan", "--date", MONDAY)
    assert r.returncode == 1
    assert "no '### Split' bullet" in r.stderr


def test_an_unlogged_week_prints_no_count_at_all(gym):
    # Intent (LIS-496 tracking, Dec 26): the Sunday review said "Gym: 0/3 sessions logged"
    # when nothing was logged; an unlogged week shows no zero count.
    session(HACK, "2026-12-14", "80.00", 8)  # the week before the window
    r = gym("week", "--to", "2026-12-27")
    assert (r.returncode, r.stdout) == (0, "")


def test_the_month_counts_logged_days_and_is_silent_when_there_were_none(gym):
    session(HACK, "2026-11-30", "80.00", 8)
    session(HACK, "2026-12-02", "80.00", 8)
    session(BENCH, "2026-12-02", "60.00", 8)  # one day, two exercises
    session(HACK, "2026-12-04", "80.00", 8)
    session(HACK, "2027-01-01", "80.00", 8)
    assert (
        gym("month", "--of", "2026-12").stdout
        == "Gym: 2 sessions logged in wger in December\n"
    )
    r = gym("month", "--of", "2026-10")
    assert (r.returncode, r.stdout) == (0, "")
