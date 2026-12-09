"""queue_truth_alert.py: a `wait` notice through notify-relay once a queue
truth count has been above zero for a day, then one a day (issue 1020)."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
HELPER = REPO / "scripts/fleet-publisher/queue_truth_alert.py"
_SPEC = importlib.util.spec_from_file_location("queue_truth_alert", HELPER)
alert = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(alert)

NOW = 1_800_000_000
DAY = 86400


def side(count, offenders=None):
    if count is None:
        return {
            "read": False,
            "reason": "FLEET_GH is empty",
            "count": None,
            "offenders": None,
        }
    return {"read": True, "reason": None, "count": count, "offenders": offenders or []}


ROW = {"id": "t-1", "home_id": "fm-vps", "issue": "o/alpha#1", "reason": "not-open"}
ISSUE = {"issue": "o/alpha#8", "reason": "no-row", "rows": []}


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A summary file, a state path and a docker stub that logs each envelope."""
    docker = tmp_path / "docker"
    sent = tmp_path / "sent.jsonl"
    docker.write_text(
        "#!/bin/sh\n"
        f'[ -e "{tmp_path}/refuse" ] && {{ echo refused; exit 1; }}\n'
        'case "$1" in ps) echo cid1;; '
        f'exec) cat >> "{sent}"; echo >> "{sent}"; echo "200 ok";; esac\n'
    )
    docker.chmod(0o755)
    monkeypatch.setenv("FLEET_NOTIFY_DOCKER", str(docker))
    summary, state = tmp_path / "home-summary.json", tmp_path / "state/alert.json"

    def run(now, rows, issues=None):
        truth = {"read": True, "rows": rows, "issues": issues or side(0)}
        summary.write_text(json.dumps({"status_page": {"queue_truth": truth}}))
        code = alert.main(
            ["--summary", str(summary), "--state", str(state), "--now", str(now)]
        )
        return code, json.loads(state.read_text())

    def envelopes():
        if not sent.exists():
            return []
        return [json.loads(line) for line in sent.read_text().splitlines() if line]

    return type(
        "World",
        (),
        {
            "run": staticmethod(run),
            "envelopes": staticmethod(envelopes),
            "tmp": tmp_path,
            "summary": summary,
            "state": state,
        },
    )


def test_no_notice_until_a_count_has_been_above_zero_for_a_day(world):
    assert world.run(NOW, side(1, [ROW]))[1]["rows_since"] == NOW
    assert world.run(NOW + DAY - 60, side(1, [ROW]))[0] == 0
    assert world.envelopes() == []
    code, state = world.run(NOW + DAY, side(1, [ROW]), side(1, [ISSUE]))
    assert code == 0
    assert state == {
        "rows_since": NOW,
        "issues_since": NOW + DAY,
        "notified": NOW + DAY,
    }
    [env] = world.envelopes()
    assert env["level"] == "wait"
    assert env["source"] == "fleet" and env["subject"] == "queue-truth"
    assert (
        "1 queued build rows with no ready issue and no hold for 1 day"
        in env["headline"]
    )
    # Offenders are named by row id or issue number.
    assert "- fm-vps/t-1 (o/alpha#1): not-open" in env["detail"]
    assert "- o/alpha#8: no-row" in env["detail"]


def test_one_notice_a_day_while_a_count_stays_above_zero(world):
    world.run(NOW, side(2))
    world.run(NOW + DAY, side(2))
    world.run(NOW + DAY + 60, side(2))
    world.run(NOW + 2 * DAY - 60, side(2))
    assert len(world.envelopes()) == 1
    world.run(NOW + 2 * DAY, side(2))
    assert len(world.envelopes()) == 2


def test_a_zero_count_stops_the_clock_and_a_new_run_waits_a_full_day(world):
    world.run(NOW, side(1))
    world.run(NOW + DAY - 60, side(0))
    world.run(NOW + DAY, side(1))
    assert world.envelopes() == []
    _, state = world.run(NOW + 2 * DAY - 60, side(1))
    assert state["rows_since"] == NOW + DAY
    assert world.envelopes() == []


def test_an_unread_side_leaves_its_clock_as_it_was(world):
    world.run(NOW, side(1, [ROW]))
    _, state = world.run(NOW + 3600, side(None))
    assert state["rows_since"] == NOW  # unread is never a zero
    _, state = world.run(NOW + DAY, side(None))
    assert world.envelopes() == []  # nor a day more of offenders
    assert state == {"rows_since": NOW, "issues_since": None, "notified": None}
    _, state = world.run(NOW + 2 * DAY, side(None), side(None))
    assert state["rows_since"] == NOW and world.envelopes() == []
    # The first run that reads the side again, past the day, sends the notice.
    _, state = world.run(NOW + 2 * DAY + 60, side(1, [ROW]))
    [env] = world.envelopes()
    assert state["notified"] == NOW + 2 * DAY + 60
    assert (
        "1 queued build rows with no ready issue and no hold for 2 days"
        in env["headline"]
    )
    assert "- fm-vps/t-1 (o/alpha#1): not-open" in env["detail"]


def test_no_notice_while_the_side_whose_day_has_run_is_unread(world):
    world.run(NOW, side(1, [ROW]))
    world.run(NOW + DAY, side(None), side(1, [ISSUE]))
    assert world.envelopes() == []


def test_a_refused_notice_fails_keeps_the_clock_and_retries(world, capsys):
    world.run(NOW, side(1))
    (world.tmp / "refuse").touch()
    code, state = world.run(NOW + DAY, side(1))
    assert code == 1
    assert state == {"rows_since": NOW, "issues_since": None, "notified": None}
    assert "not delivered" in capsys.readouterr().err
    (world.tmp / "refuse").unlink()
    code, state = world.run(NOW + DAY + 60, side(1))
    assert code == 0 and state["notified"] == NOW + DAY + 60
    assert len(world.envelopes()) == 1


def test_an_empty_docker_keeps_the_clocks_and_sends_nothing(world, monkeypatch):
    monkeypatch.setenv("FLEET_NOTIFY_DOCKER", "")
    world.run(NOW, side(1))
    code, state = world.run(NOW + DAY, side(1))
    assert code == 0 and state["notified"] is None
    assert world.envelopes() == []


def test_a_summary_without_the_section_changes_nothing(world):
    world.run(NOW, side(1))
    before = world.state.read_text()
    world.summary.write_text(json.dumps({"status_page": None}))
    args = ["--summary", str(world.summary), "--state", str(world.state)]
    assert alert.main([*args, "--now", str(NOW + DAY)]) == 0
    assert world.state.read_text() == before
    assert world.envelopes() == []


def test_long_offender_lists_are_cut_and_counted(world):
    many = [{**ROW, "id": f"t-{i}"} for i in range(alert.NAMED + 3)]
    world.run(NOW, side(len(many), many))
    world.run(NOW + DAY, side(len(many), many))
    [env] = world.envelopes()
    assert env["detail"].count("\n- fm-vps/") == alert.NAMED
    assert "- and 3 more" in env["detail"]


def test_the_helper_is_executable():
    assert os.access(HELPER, os.X_OK)
