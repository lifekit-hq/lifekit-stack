"""A scheduled check on the host whose run fails pages like one that never ran.

Intent (a failed host check pages): the daily unrouted check's run on the box
on 2026-12-28 exited 1 on "extraction failed (model exit 1)", moved ran_at, and
so kept its 26-hour dead-man quiet, while its failed unit raised only a muted
warning. Two things page now: the dead-man counts only a run that exited 0
(`ok_at`), and host-timer-failed pages a watched timer whose last run failed,
or whose .timer stopped, for 2 hours. How the gauge publishes both is in
test_owner_capture_gauges.py and test_unit_gauge.py; the routes to Telegram are
test_alert_rules.py's DECAY rules.
"""

from __future__ import annotations

import json
import sys

import pytest
import test_unrouted
from test_alert_rules import decay_fires
from test_unrouted import DAY_24, DAY_25, FAKE_MODEL, unrouted

# pytest finds a fixture by its name in the module: the unrouted check's own.
env = test_unrouted.env


def test_a_run_that_exits_1_ages_the_dead_man_like_a_run_that_never_happened(
    env, monkeypatch, capsys
):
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
    assert env.doc()["ran_at"] == DAY_24 and env.doc()["ok_at"] is None
    capsys.readouterr()
    check = ["--check", "--state", str(env.state), "--now", str(DAY_24)]
    assert unrouted.main(check) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["stale"] is True and out["missed_day"] == "2026-11-24"


# A watched host timer as scripts/host-gauge publishes it (test_unit_gauge.py):
# host_unit_failed is its service's last Result, host_unit_active its .timer.
TIMER_FAILED = 'host_unit_failed{unit="lifekit-unrouted",kind="timer"}'
TIMER_ACTIVE = 'host_unit_active{unit="lifekit-unrouted",kind="timer"}'


# One sample a minute; the job runs fine for an hour first.
@pytest.mark.parametrize(
    ("failed", "active", "eval_time", "hold", "fires"),
    [
        # A daily job's run failed at 61m and nothing has run since.
        ("0x60 1x240", "1x300", "2h55m", False, False),
        ("0x60 1x240", "1x300", "3h5m", False, True),
        ("0x60 1x240", "1x300", "3h10m", True, True),  # with the rule's for
        # An hourly job's failed run that the next run repaired.
        ("0x60 1x60 0x180", "1x300", "3h", False, False),
        # A job that fails each hour; each rerun reads Result success for 5
        # minutes while it runs.
        ("0x59 1x54 0x4 1x54 0x4 1x54 0x4 1x60", "1x300", "3h5m", False, True),
        # The timer was stopped: no further run is scheduled.
        ("0x300", "1x60 0x240", "2h55m", False, False),
        ("0x300", "1x60 0x240", "3h5m", False, True),
        # The cause was fixed and a clean run followed at 4h01m.
        ("0x60 1x180 0x60", "1x300", "4h", False, True),
        ("0x60 1x180 0x60", "1x300", "4h20m", False, False),
        # A gauge reinstalled with an already failed timer gives it 2 hours.
        ("_x60 1x240", "_x60 1x240", "2h30m", False, False),
        ("_x60 1x240", "_x60 1x240", "3h5m", False, True),
    ],
)
def test_a_failed_or_stopped_host_timer_pages_after_2_hours(
    failed, active, eval_time, hold, fires
):
    series = [(TIMER_FAILED, failed), (TIMER_ACTIVE, active)]
    assert decay_fires("host-timer-failed", series, eval_time, hold) is fires
