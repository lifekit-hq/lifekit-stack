"""Behaviour of scripts/fleet-publisher/activity_journal.py against fixture sources."""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/fleet-publisher/activity_journal.py"
DAY = dt.date(2026, 11, 10)
START = int(dt.datetime(2026, 11, 10, tzinfo=dt.timezone.utc).timestamp())
NOW = START + 86400 + 3 * 3600  # 03:00 UTC the next day, past the 2h delay
OFF = {"FLEET_PROM_URL": "", "FLEET_GH": ""}


def write_jsonl(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


@pytest.fixture
def box(tmp_path):
    out = tmp_path / "out"
    (out / "metrics").mkdir(parents=True)
    ledger = tmp_path / "ledger.jsonl"
    write_jsonl(
        ledger,
        [
            {
                "ts": START + 10,
                "event": "task.merged",
                "task": "a",
                "pr": "https://github.com/o/r1/pull/1",
            },
            {
                "ts": START + 20,
                "event": "task.merged",
                "task": "b",
                "pr": "https://github.com/o/r1/pull/2",
            },
            {
                "ts": START + 30,
                "event": "task.merged",
                "task": "c",
                "pr": "https://github.com/o/r2/pull/3",
            },
            {
                "ts": START - 5,
                "event": "task.merged",
                "task": "z",
                "pr": "https://github.com/o/r2/pull/9",
            },
            {
                "ts": START + 40,
                "event": "task.status",
                "task": "a",
                "state": "failed",
                "text": "secret words",
            },
            {
                "ts": START + 50,
                "event": "task.status",
                "task": "b",
                "state": "resolved",
                "key": "k1",
            },
        ],
    )

    def run(now=NOW, ledgers=(), homes=(), **env):
        args = [
            sys.executable,
            "-I",
            str(SCRIPT),
            "--now",
            str(now),
            "--out-dir",
            str(out),
            "--daily",
            str(out / "metrics/daily.jsonl"),
        ]
        for item in ledgers or [ledger]:
            args += ["--ledger", str(item)]
        for home in homes:
            args += ["--home", home]
        return subprocess.run(
            args,
            env={**os.environ, **OFF, **env},
            capture_output=True,
            text=True,
            check=False,
        )

    def rows():
        path = out / "journal/activity.jsonl"
        return (
            [json.loads(x) for x in path.read_text().splitlines()]
            if path.exists()
            else []
        )

    return type(
        "Box",
        (),
        {
            "out": out,
            "ledger": ledger,
            "run": staticmethod(run),
            "rows": staticmethod(rows),
            "tmp": tmp_path,
        },
    )


def test_appends_one_row_and_a_rerun_the_same_day_adds_nothing(box):
    assert box.run().returncode == 0
    rows = box.rows()
    assert [r["date"] for r in rows] == [DAY.isoformat()]
    assert rows[0]["merged_prs_by_repo"] == {"o/r1": 2, "o/r2": 1}
    assert rows[0]["failed_tasks"] == 1
    assert rows[0]["decisions_owner"] == 1
    before = (box.out / "journal/activity.jsonl").read_text()
    assert box.run(now=NOW + 600).returncode == 0
    assert (box.out / "journal/activity.jsonl").read_text() == before


def test_every_field_is_present_and_unreadable_sources_say_unavailable(box):
    # Blocked case: no taken feed, no daily metrics, Prometheus and gh off.
    result = box.run(ledgers=[box.tmp / "missing.jsonl"])
    assert result.returncode == 0, result.stderr
    (row,) = box.rows()
    fields = (
        "merged_prs_by_repo decisions_owner decisions_taken_for_owner failed_tasks red_ci_runs "
        "stalled_task_hours devclaw_sessions openclaw_runs openclaw_errors fleet_weighted_tokens"
    ).split()
    assert all(row[f] == "unavailable" for f in fields)
    # Allowed case: the same day again appends nothing.
    box.run(now=NOW + 60, ledgers=[box.tmp / "missing.jsonl"])
    assert len(box.rows()) == 1


def test_one_failing_source_does_not_hide_the_others(box):
    box.run()
    (row,) = box.rows()
    assert row["merged_prs_by_repo"] == {"o/r1": 2, "o/r2": 1}
    assert row["red_ci_runs"] == "unavailable"
    assert row["openclaw_runs"] == "unavailable"


def test_taken_feed_and_daily_metrics_feed_the_row_without_free_text(box):
    (box.out / "taken-for-you.json").write_text(
        json.dumps(
            {
                "items": [
                    {
                        "ts": START + 5,
                        "ruling": "agent-behavior.md#P16",
                        "subject": "private words",
                    },
                    {
                        "ts": START + 6,
                        "ruling": "agent-behavior.md#P16",
                        "subject": "more",
                    },
                    {
                        "ts": START - 9,
                        "ruling": "agent-behavior.md#P6",
                        "subject": "other day",
                    },
                ]
            }
        )
    )
    write_jsonl(
        box.out / "metrics/daily.jsonl",
        [
            {
                "date": DAY.isoformat(),
                "home": "h1",
                "partial": False,
                "stall_task_hours": 1.5,
                "weighted_tokens": 1000,
            },
        ],
    )
    box.run()
    text = (box.out / "journal/activity.jsonl").read_text()
    (row,) = box.rows()
    assert row["decisions_taken_for_owner"] == {
        "total": 2,
        "by_ruling": {"agent-behavior.md#P16": 2},
    }
    assert row["stalled_task_hours"] == 1.5 and row["fleet_weighted_tokens"] == 1000
    assert "private words" not in text and "secret words" not in text


def test_survives_restart_and_catches_up_missed_days(box):
    box.run()
    box.run(now=NOW + 3 * 86400)
    assert [r["date"] for r in box.rows()] == [
        "2026-11-10",
        "2026-11-11",
        "2026-11-12",
        "2026-11-13",
    ]


def test_no_clip_stats_field_is_written_even_with_the_old_feed_set(box, tmp_path):
    # Issue 836: the clip stats reader is gone; the old variable reads nothing.
    feed = tmp_path / "clip.json"
    feed.write_text(json.dumps({"views": 12, "subs": 3.5}))
    box.run(FLEET_CLIP_STATS=str(feed))
    assert "clip_stats" not in box.rows()[0]


def test_retro_board_after_14_days_has_four_parts_and_three_changes(box):
    rows = []
    for n in range(14):
        day = DAY + dt.timedelta(days=n)
        t = int(
            dt.datetime(
                day.year, day.month, day.day, tzinfo=dt.timezone.utc
            ).timestamp()
        )
        rows.append(
            {
                "ts": t + 5,
                "event": "task.merged",
                "task": f"m{n}",
                "pr": "https://github.com/o/r1/pull/1",
            }
        )
        if n % 2 == 0:
            rows.append(
                {
                    "ts": t + 6,
                    "event": "task.status",
                    "task": f"f{n}",
                    "state": "failed",
                }
            )
    write_jsonl(box.ledger, rows)
    for n in range(14):  # the publisher's daily cadence, one finished day at a time
        assert box.run(now=NOW + n * 86400).returncode == 0
    assert len(box.rows()) == 14
    boards = sorted((box.out / "journal/retro").glob("*.json"))
    assert [b.name for b in boards] == ["2026-11-10_2026-11-23.json"]
    board = json.loads(boards[0].read_text())
    assert board["went_well"] and board["went_wrong"]
    assert any(
        r["problem"] == "failed-tasks" and r["days"] == 7
        for r in board["recurring_problems"]
    )
    changes = board["proposed_changes"]
    assert len(changes) == 3 and changes[0]["basis"] == "failed-tasks"
    assert "## Proposed changes" in boards[0].with_suffix(".md").read_text()
    before = boards[0].read_text()
    box.run(now=NOW + 13 * 86400 + 60)
    assert boards[0].read_text() == before
    assert len(list((box.out / "journal/retro").glob("*.json"))) == 1


def test_no_board_before_14_days(box):
    box.run()
    assert not (box.out / "journal/retro").exists()


def test_a_missing_ledger_makes_every_ledger_field_unavailable(box):
    # Invariant: a field is a number only when every source feeding it was read.
    box.run(ledgers=[box.ledger, box.tmp / "missing.jsonl"])
    (row,) = box.rows()
    for field in ("merged_prs_by_repo", "decisions_owner", "failed_tasks"):
        assert row[field] == "unavailable"


def test_fleet_metrics_need_a_final_row_from_every_home(box):
    def metric(home, partial, hours, tokens):
        return {
            "date": DAY.isoformat(),
            "home": home,
            "partial": partial,
            "stall_task_hours": hours,
            "weighted_tokens": tokens,
        }

    daily = box.out / "metrics/daily.jsonl"
    write_jsonl(daily, [metric("a", False, 1.5, 100), metric("b", True, 9, 900)])
    box.run(homes=["a", "b"])
    (row,) = box.rows()
    assert row["stalled_task_hours"] == "unavailable"
    assert row["fleet_weighted_tokens"] == "unavailable"

    (box.out / "journal/activity.jsonl").unlink()
    write_jsonl(daily, [metric("a", False, 1.5, 100), metric("b", False, 2, 250)])
    box.run(homes=["a", "b"])
    (row,) = box.rows()
    assert row["stalled_task_hours"] == 3.5
    assert row["fleet_weighted_tokens"] == 350


def fortnight(box, **kwargs):
    for n in range(14):
        assert box.run(now=NOW + n * 86400, **kwargs).returncode == 0
    (path,) = (box.out / "journal/retro").glob("*.json")
    return json.loads(path.read_text()), path.with_suffix(".md").read_text()


def test_unreadable_problem_fields_do_not_make_a_clean_day(box):
    board, _ = fortnight(box, ledgers=[box.tmp / "missing.jsonl"])
    assert not any("no failed task" in line for line in board["went_well"])


def test_old_rows_with_an_unavailable_clip_stats_field_are_not_a_problem(box):
    # Issue 836: rows written before the reader went carry clip_stats
    # "unavailable"; the board ignores the field and has no not_configured list.
    journal = box.out / "journal/activity.jsonl"
    journal.parent.mkdir(parents=True)
    write_jsonl(
        journal,
        [
            {
                "schema": "fleet-activity-journal.v1",
                "date": (DAY - dt.timedelta(days=13 - n)).isoformat(),
                "recorded_epoch": NOW,
                "clip_stats": "unavailable",
            }
            for n in range(13)
        ],
    )
    assert box.run().returncode == 0
    (path,) = (box.out / "journal/retro").glob("*.json")
    board = json.loads(path.read_text())
    assert "not_configured" not in board
    assert "Not configured" not in path.with_suffix(".md").read_text()
    assert all("clip_stats" not in r["problem"] for r in board["recurring_problems"])
    assert all("clip_stats" not in c["basis"] for c in board["proposed_changes"])
