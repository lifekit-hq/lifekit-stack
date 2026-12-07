"""Behaviour of scripts/fleet-publisher/ledger-rotate.sh against fixture fleet homes."""

from __future__ import annotations

import datetime as dt
import gzip
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DIR = REPO / "scripts/fleet-publisher"
SCRIPT = DIR / "ledger-rotate.sh"
PUBLISHER = DIR / "fleet-publisher.sh"
DAY = 86400
# 2027-01-01 00:00:30 UTC: the first publisher run of a new month.
NOW = int(dt.datetime(2027, 1, 1, 0, 0, 30, tzinfo=dt.timezone.utc).timestamp())

# A stand-in for firstmate's bin/fm-wake-lib.sh: the same two lock calls the
# helper makes, on the same lock directory, logging each one.
WAKE_LIB = r"""
FM_ROOT="${FM_ROOT_OVERRIDE:-${FM_ROOT:-}}"
FM_HOME="${FM_HOME:-${FM_ROOT_OVERRIDE:-$FM_ROOT}}"
STATE="${FM_STATE_OVERRIDE:-${STATE:-$FM_HOME/state}}"
fm_lock_acquire_wait_bounded() {
  local i=0
  until mkdir "$1" 2>/dev/null; do
    i=$((i + 1)); [ "$i" -lt "$(($2 * 10))" ] || return 1; sleep 0.1
  done
  echo "acquire $1 $STATE" >> "$FM_ROOT/lock.log"
}
fm_lock_release() { rmdir "$1" && echo "release $1" >> "$FM_ROOT/lock.log"; }
"""


def record(ts, event="task.status", task="t", **extra):
    return {"v": 1, "ts": ts, "event": event, "task": task, **extra}


def make_home(root, name, ledger=(), raw=None, lib=True):
    home = root / name
    (home / "state").mkdir(parents=True)
    (home / "data").mkdir()
    text = raw if raw is not None else "".join(json.dumps(e) + "\n" for e in ledger)
    (home / "state/fleet-ledger.jsonl").write_text(text)
    (home / "state/fleet-ledger.jsonl").chmod(0o644)
    if lib:
        (home / "bin").mkdir()
        (home / "bin/fm-wake-lib.sh").write_text(WAKE_LIB)
    return home


def rotate(*homes, now=NOW, **env):
    return subprocess.run(
        ["bash", str(SCRIPT), "--now", str(now), *(str(h) for h in homes)],
        env={**os.environ, "LOCK_WAIT": "1", **env},
        capture_output=True,
        text=True,
        check=False,
    )


def archives(home):
    return sorted((home / "state/fleet-ledger-archive").glob("*.jsonl.gz"))


def history(home):
    lines = []
    for path in archives(home):
        lines += gzip.decompress(path.read_bytes()).decode().splitlines()
    return lines + (home / "state/fleet-ledger.jsonl").read_text().splitlines()


MIXED = [
    record(NOW - 90 * DAY, "task.dispatched", "old"),
    record(NOW - 40 * DAY, text="x" * 2000),
    record(
        NOW - 35 * DAY - 1, "task.merged", "old", pr="https://github.com/o/r/pull/1"
    ),
    record(NOW - 35 * DAY, "task.dispatched", "new"),
    record(NOW - 3 * DAY, "task.merged", "new", pr="https://github.com/o/r/pull/2"),
    record(NOW - 60, state="needs-decision", key="k1"),
]


def test_old_records_are_archived_and_the_last_35_days_stay(tmp_path):
    home = make_home(tmp_path, "fm-vps", MIXED)
    before = (home / "state/fleet-ledger.jsonl").read_text().splitlines()

    result = rotate(home)

    assert result.returncode == 0, result.stderr
    [archive] = archives(home)
    assert archive.name == "fleet-ledger.2027-01-01.jsonl.gz"
    archived = gzip.decompress(archive.read_bytes()).decode().splitlines()
    kept = (home / "state/fleet-ledger.jsonl").read_text().splitlines()
    assert archived == before[:3]
    assert kept == before[3:]
    # Together they are the whole history, in order, with nothing twice.
    assert history(home) == before
    assert (home / "state/fleet-ledger.jsonl").stat().st_mode & 0o777 == 0o644
    assert "fm-vps: archived 3 lines" in result.stderr
    # The writer lock was held for the rewrite, the home's own state as its STATE.
    assert (home / "lock.log").read_text().splitlines() == [
        f"acquire {home}/state/.fleet-ledger.lock {home}/state",
        f"release {home}/state/.fleet-ledger.lock",
    ]
    assert not list((home / "state").glob(".fleet-ledger.rotate.*"))


def test_one_rotation_per_month_and_the_next_month_rotates_again(tmp_path):
    home = make_home(tmp_path, "fm-vps", MIXED)
    assert rotate(home).returncode == 0
    after_first = (home / "state/fleet-ledger.jsonl").read_text()

    again = rotate(home, now=NOW + 20 * DAY)
    assert again.returncode == 0 and again.stderr == ""
    assert (home / "state/fleet-ledger.jsonl").read_text() == after_first
    assert len(archives(home)) == 1

    # Early February: the records that aged past 35 days since move out.
    assert rotate(home, now=NOW + 33 * DAY).returncode == 0
    assert [a.name for a in archives(home)] == [
        "fleet-ledger.2027-01-01.jsonl.gz",
        "fleet-ledger.2027-02-03.jsonl.gz",
    ]
    assert history(home) == [json.dumps(e) for e in MIXED]
    kept = [
        json.loads(x)
        for x in (home / "state/fleet-ledger.jsonl").read_text().splitlines()
    ]
    assert all(e["ts"] >= NOW + 33 * DAY - 35 * DAY for e in kept)


def test_task_offsets_are_left_alone(tmp_path):
    home = make_home(tmp_path, "firstmate", MIXED)
    offset = home / "state/.pc.fleet-ledger-offset"
    offset.write_text("494869\n")
    assert rotate(home).returncode == 0
    assert offset.read_text() == "494869\n"


def test_missing_or_empty_ledger_is_skipped(tmp_path):
    empty = make_home(tmp_path, "empty", raw="")
    absent = make_home(tmp_path, "absent")
    (absent / "state/fleet-ledger.jsonl").unlink()

    result = rotate(empty, absent)

    assert result.returncode == 0 and result.stderr == ""
    assert not (empty / "state/fleet-ledger-archive").exists()
    assert not (absent / "state/fleet-ledger.jsonl").exists()


def test_garbage_and_a_torn_last_line_go_to_the_archive_whole(tmp_path):
    recent = json.dumps(record(NOW - 60))
    home = make_home(
        tmp_path, "h", raw=f'not json\n{{"ts": true}}\n{recent}\n{{"v": 1, "ts'
    )

    assert rotate(home).returncode == 0

    archived = gzip.decompress(archives(home)[0].read_bytes()).decode()
    assert archived == 'not json\n{"ts": true}\n{"v": 1, "ts\n'
    assert (home / "state/fleet-ledger.jsonl").read_text() == recent + "\n"


def test_a_held_lock_leaves_the_ledger_and_is_retried(tmp_path):
    home = make_home(tmp_path, "h", MIXED)
    before = (home / "state/fleet-ledger.jsonl").read_text()
    (home / "state/.fleet-ledger.lock").mkdir()

    result = rotate(home)

    assert result.returncode == 1
    assert "lock was not free" in result.stderr
    assert (home / "state/fleet-ledger.jsonl").read_text() == before
    assert not archives(home)

    (home / "state/.fleet-ledger.lock").rmdir()
    assert rotate(home).returncode == 0
    assert len(archives(home)) == 1


def test_a_home_without_firstmates_lock_library_is_not_rotated(tmp_path):
    bare = make_home(tmp_path, "bare", MIXED, lib=False)
    other = make_home(tmp_path, "other", MIXED)
    before = (bare / "state/fleet-ledger.jsonl").read_text()

    result = rotate(bare, other)

    assert result.returncode == 1
    assert "bare: no bin/fm-wake-lib.sh" in result.stderr
    assert (bare / "state/fleet-ledger.jsonl").read_text() == before
    # The other home still rotates.
    assert len(archives(other)) == 1


@pytest.mark.parametrize("args", [[], ["--now", "x", "/h"], ["--bogus", "/h"]])
def test_usage_errors(args):
    result = subprocess.run(
        ["bash", str(SCRIPT), *args], capture_output=True, text=True, check=False
    )
    assert result.returncode == 2


def load_journal():
    spec = importlib.util.spec_from_file_location(
        "journal", DIR / "activity_journal.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_journal_and_weekly_windows_compute_the_same_after_a_rotation(tmp_path):
    """Every day the activity journal can still write (14 days of catch-up,
    each looking 14 days back for its repos) reads the same records."""
    journal = load_journal()
    events = []
    for d in range(1, 80):
        ts = NOW - d * DAY
        events += [
            record(
                ts, "task.merged", f"t{d}", pr=f"https://github.com/o/r{d % 3}/pull/{d}"
            ),
            record(ts + 5, state="failed", text="gave up"),
            record(ts + 9, task=f"t{d}", state="needs-decision", key=f"k{d}"),
        ]
    home = make_home(tmp_path, "firstmate", events)
    original = tmp_path / "original.jsonl"
    original.write_text((home / "state/fleet-ledger.jsonl").read_text())

    assert rotate(home).returncode == 0

    before = journal.Ledgers([str(original)])
    after = journal.Ledgers([str(home / "state/fleet-ledger.jsonl")])
    for d in range(1, 29):
        start, end = NOW - d * DAY, NOW - (d - 1) * DAY
        for fn in (
            journal.merged_by_repo,
            journal.failed_tasks,
            journal.decisions_owner,
        ):
            assert fn(after, start, end) == fn(before, start, end)
    # The 7-day windows of the dashboard and the weekly numbers too.
    week = NOW - 7 * DAY
    assert [e for e in after.events if e["ts"] >= week] == [
        e for e in before.events if e["ts"] >= week
    ]


def test_each_calls_first_needs_decision_record_stays_whatever_its_age(tmp_path):
    def ask(days, task, key, note):
        return record(
            NOW - days * DAY, task=task, state="needs-decision", key=key, note=note
        )

    ledger = [
        record(NOW - 70 * DAY, task="c", state="working", key="k", note="not an ask"),
        ask(50, "c", "k", "first ask of c/k"),
        ask(45, "c", "k", "c/k asked again"),
        ask(40, "c", "k2", "first ask of c/k2"),
        ask(40, "c", "k2", "c/k2 again, same second"),
        ask(60, "c", None, "an ask with no key"),
        ask(55, "e", "k", "first ask of e/k"),
        ask(38, "z", "k", "z/k, not its first"),
        ask(80, "z", "k", "first ask of z/k, later in the file"),
        ask(0, "c", "k", "c/k asked today"),
    ]
    home = make_home(tmp_path, "fm-vps", ledger)
    before = (home / "state/fleet-ledger.jsonl").read_text().splitlines()

    assert rotate(home).returncode == 0

    kept = [
        json.loads(x)["note"]
        for x in (home / "state/fleet-ledger.jsonl").read_text().splitlines()
    ]
    assert kept == [
        "first ask of c/k",
        "first ask of c/k2",
        "first ask of e/k",
        "first ask of z/k, later in the file",
        "c/k asked today",
    ]
    assert sorted(history(home)) == sorted(before)
    assert len(history(home)) == len(before)

    # The next month's rotation keeps them too.
    assert rotate(home, now=NOW + 33 * DAY).returncode == 0
    kept = [
        json.loads(x)["note"]
        for x in (home / "state/fleet-ledger.jsonl").read_text().splitlines()
    ]
    assert kept[:4] == [
        "first ask of c/k",
        "first ask of c/k2",
        "first ask of e/k",
        "first ask of z/k, later in the file",
    ]
    assert sorted(history(home)) == sorted(before)


def publisher(tmp_path, home, rotate_with=SCRIPT):
    out, prom = tmp_path / "out", tmp_path / "prom"
    out.mkdir(exist_ok=True)
    prom.mkdir(exist_ok=True)
    env = {
        **{
            k: v
            for k, v in os.environ.items()
            if k not in ("FM_HOME", "SUMMARY_FILE", "LEDGER_FILE", "DATA_DIR")
        },
        "HOME": str(tmp_path / "account"),
        "FM_HOMES": str(home),
        "FLEET_STATE_DIR": str(tmp_path / "pstate"),
        "LAVISH_STATE": str(tmp_path / "lavish.json"),
        "FLEET_STATUS": "/nonexistent",
        "FLEET_SCHEDULED_MANIFEST": "/nonexistent",
        "FLEET_SCREEN_REPOS": "",
        "FLEET_GH": "",
        "LOCK_WAIT": "1",
    }

    def run(now, rotate=True):
        result = subprocess.run(
            ["bash", str(PUBLISHER), str(out), str(prom)],
            env={
                **env,
                "FLEET_NOW": str(now),
                **({"FLEET_LEDGER_ROTATE": str(rotate_with)} if rotate else {}),
            },
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        metrics = {}
        for line in (prom / "fleet.prom").read_text().splitlines():
            if line and not line.startswith("#"):
                name, value = line.rsplit(" ", 1)
                metrics[name] = int(value)
        return result, json.loads((out / "home-summary.json").read_text()), metrics

    return run


def summary(**extra):
    return {
        "schema": "fm-secondmate-home-summary.v1",
        "generated_epoch": NOW - 30,
        "valid": True,
        "active_children": [],
        "decisions_open": [],
        **extra,
    }


def test_the_publisher_rotates_first_and_its_next_run_reads_cleanly(tmp_path):
    home = make_home(tmp_path, "fm-vps", MIXED)
    (home / "state/home-summary.json").write_text(
        json.dumps(summary(active_children=[{"id": "new", "state": "working"}]))
    )
    run = publisher(tmp_path, home)

    first, published, _ = run(NOW)
    assert "fm-vps: archived 3 lines" in first.stderr
    [child] = published["active_children"]
    assert child["started_at"] == NOW - 35 * DAY

    second, _, _ = run(NOW + 60)
    assert "ledger-rotate" not in second.stderr
    assert "not rotated" not in second.stderr
    assert len(archives(home)) == 1


def test_a_call_asked_40_days_ago_keeps_its_wait_after_a_rotation(tmp_path):
    ledger = [
        record(NOW - 40 * DAY, task="call", state="needs-decision", key="k"),
        record(NOW - 39 * DAY, task="call", state="working", key="k", text="x" * 2000),
        record(NOW - 10 * DAY, task="call", state="needs-decision", key="k"),
    ]
    home = make_home(tmp_path, "fm-vps", ledger)
    (home / "state/home-summary.json").write_text(
        json.dumps(
            summary(decisions_open=[{"id": "call", "key": "k", "hold_age_days": 3}])
        )
    )
    run = publisher(tmp_path, home)

    _, unrotated, unrotated_metrics = run(NOW, rotate=False)
    assert not archives(home)
    rotation, rotated, rotated_metrics = run(NOW)
    assert "fm-vps: archived 1 lines" in rotation.stderr

    for published, metrics in (
        (unrotated, unrotated_metrics),
        (rotated, rotated_metrics),
    ):
        assert [(d["id"], d["days_waited"]) for d in published["decisions_open"]] == [
            ("call", 40)
        ]
        assert metrics["fleet_oldest_decision_age_seconds"] == 40 * DAY
