"""queue_runway.py: the queue runway block fleet-publisher.sh publishes (README "Queue runway")."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

DIR = Path(__file__).resolve().parents[1] / "fleet-publisher"
HELPER = DIR / "queue_runway.py"
_SPEC = importlib.util.spec_from_file_location("queue_runway", HELPER)
runway = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(runway)

NOW = 1_800_000_000
DAY = 86400
WEEK = 7 * DAY
START = NOW - WEEK
TODAY = dt.datetime.fromtimestamp(NOW, dt.timezone.utc).date()


def day(offset: int) -> str:
    return (TODAY + dt.timedelta(days=offset)).isoformat()


def iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).isoformat()


def record(
    kind: str, state: str, hold: str | None = None, created: str | None = None
) -> dict:
    return {"kind": kind, "state": state, "hold": hold, "created": created or day(-30)}


# W = 4: three queued ships and one in-flight task. The held ship (a date gate),
# the held task (the parked clip freeze), the captain call, the scout and the
# done ship are not queue work. Host steps = 2: the queued, unheld ops records.
# Intake = 7: the ship and task records with no hold created today or in the
# six days before, open or done.
RECORDS = [
    record("ship", "queued", created=day(0)),
    record("ship", "queued", created=day(-6)),
    record("ship", "queued", created=day(-7)),
    record("task", "in_flight", created=day(-2)),
    record("ship", "held", hold="future", created=day(-1)),
    record("task", "held", hold="parked", created=day(-1)),
    record("captain", "queued", created=day(-1)),
    record("scout", "queued", created=day(-1)),
    record("ops", "queued", created=day(-1)),
    record("ops", "queued"),
    record("ops", "held", hold="captain"),
    record("ops", "in_flight"),
    *[record("ship", "done", created=day(-k)) for k in range(4)],
]
STATUS = [{"schema": "fleet-status-page.v1", "records": RECORDS}]


def merged(task: str, ts: int) -> str:
    return json.dumps({"ts": ts, "event": "task.merged", "task": task})


@pytest.fixture
def inputs(tmp_path):
    """Fixed inputs: 14 merges and 10 percent used in the last 7 days (r = 1.4),
    50 percent left (C = 70), resetting in 5 days with no projected exhaustion."""
    main = tmp_path / "main.jsonl"
    main.write_text(
        "\n".join(
            [
                *(merged(f"main-{k}", NOW - k * 3600) for k in range(10)),
                merged(
                    "main-0", NOW - 100
                ),  # a second merge of the same task counts once
                merged("main-old", START - 1),  # before the window
                merged("main-future", NOW + 1),  # after now
                json.dumps({"ts": NOW, "event": "task.done", "task": "main-x"}),
                "not json, mentions task.merged",
            ]
        )
        + "\n"
    )
    server = tmp_path / "server.jsonl"
    # The same task id in another home is another merge.
    server.write_text(
        "\n".join(merged(f"main-{k}", NOW - DAY) for k in range(4)) + "\n"
    )
    resets = NOW + 5 * DAY
    history = tmp_path / "quota.jsonl"
    rows = [
        # The baseline: the last sample at or before the window's start.
        (START - 3600, 40, resets - WEEK),
        (START + DAY, 44, resets - WEEK),  # +4
        (START + 2 * DAY, 47, resets - WEEK),  # +3
        (
            resets - WEEK + 60,
            1,
            resets,
        ),  # the reset: the new window's whole reading, +1
        (NOW - 3600, 3, resets),  # +2
    ]
    history.write_text(
        "\n".join(
            json.dumps(
                {
                    "ts": ts,
                    "slot": 1,
                    "seven_day": {"percent_used": pct, "resets_at": iso(r)},
                }
            )
            for ts, pct, r in rows
        )
        + "\n"
    )
    snapshot = tmp_path / "quota-snapshot.json"
    snapshot.write_text(
        json.dumps(
            {
                "schema": "fleet-quota-snapshot.v1",
                "generated_epoch": NOW - 120,
                "windows": {
                    "seven_day": {"percent_remaining": 50, "resets_at": resets}
                },
                "limiting_window": "five_hour",
                "projected_exhausted_at": NOW + DAY,
            }
        )
    )
    status = tmp_path / "status.json"
    status.write_text(json.dumps(STATUS))
    return {
        "status": status,
        "ledgers": [("main", main), ("server", server)],
        "snapshot": snapshot,
        "history": history,
        "resets": resets,
    }


def build(inputs, **override):
    args = {**inputs, **override}
    status = args["status"]
    return runway.build(
        NOW,
        json.loads(status.read_text()) if isinstance(status, Path) else status,
        args["ledgers"],
        args["snapshot"],
        args["history"],
    )


def test_the_block_shows_its_arithmetic(inputs):
    block = build(inputs)
    assert block["unknown"] == {}
    assert block["schema"] == "fleet-queue-runway.v1"
    assert block["computed_epoch"] == NOW
    assert block["workable_queue"] == 4
    assert block["host_steps_waiting"] == 2
    assert block["inputs"]["merges_7d"] == 14
    assert block["inputs"]["quota_used_percent_7d"] == 10.0
    assert block["yield_per_percent"] == 1.4  # 14 merges / 10 percent
    assert block["inputs"]["weekly_percent_left"] == 50
    assert block["capacity"] == 70.0  # 50 percent x 1.4
    assert block["balance"] == 66.0  # 70 - 4
    assert block["inputs"]["merges_per_day"] == 2.0
    assert block["inputs"]["intake_7d"] == 7
    assert block["inputs"]["intake_per_day"] == 1.0
    # Draining 2 a day against 1 new a day, 4 items clear in 4 days, before the
    # reset and well inside the 70 merges the quota buys.
    assert block["clear_by_state"] == "forecast"
    assert block["clear_by_epoch"] == NOW + 4 * DAY
    assert block["inputs"]["weekly_resets_at"] == inputs["resets"]
    # The projection is for the five-hour window, so the weekly one has none.
    assert block["inputs"]["quota_exhausted_at"] is None


def test_the_cli_prints_the_same_block(inputs):
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            str(HELPER),
            "--now",
            str(NOW),
            "--status",
            str(inputs["status"]),
            *(
                a
                for home, path in inputs["ledgers"]
                for a in ("--ledger", f"{home}={path}")
            ),
            "--quota-snapshot",
            str(inputs["snapshot"]),
            "--quota-history",
            str(inputs["history"]),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout) == build(inputs)


def test_a_negative_balance_carries_items_into_next_week(inputs):
    many = [record("task", "queued") for _ in range(100)]
    block = build(inputs, status={"records": many})
    assert block["workable_queue"] == 100
    assert block["balance"] == -30.0  # 70 - 100
    assert block["inputs"]["intake_7d"] == 0


def test_clear_by_counts_the_stall_from_exhaustion_to_the_reset():
    # 10 items, 2 merges a day, the week's quota (C = 2) spent by tomorrow and
    # reset the day after: 2 merges, a day of stall with 1 new item a day in
    # both days, then 100 x r = 100 merges a week at the 2-a-day pace.
    window = {"left": 2.0, "resets": NOW + 2 * DAY, "exhausted": NOW + DAY}
    when, state = runway.clear_by(10, NOW, 2.0, 1.0, 2 / DAY, 1 / DAY, window)
    # Day 0-1: 2 merged, 1 new -> 9; stall day: 1 new -> 10. Week from day 2:
    # net 1 a day for 7 days -> 3 at day 9. Next week: 3 more days -> day 12.
    assert state == "forecast"
    assert when == pytest.approx(NOW + 12 * DAY)


def test_clear_by_stalls_when_the_pace_spends_the_budget_early():
    # No projection: 2 a day spends a budget of 2 in a day, then nothing merges
    # until the reset 3 days out.
    window = {"left": 2.0, "resets": NOW + 3 * DAY}
    when, state = runway.clear_by(6, NOW, 2.0, 1.0, 2 / DAY, 0.0, window)
    # 2 merged by day 1; 4 left clear 2 days into the next week, day 5.
    assert state == "forecast"
    assert when == pytest.approx(NOW + 5 * DAY)


def test_a_queue_growing_as_fast_as_it_drains_never_clears():
    window = {"left": 50.0, "resets": NOW + 3 * DAY}
    assert runway.clear_by(5, NOW, 70.0, 1.4, 2 / DAY, 2 / DAY, window) == (
        None,
        "not_within_horizon",
    )


def test_an_empty_queue_is_clear_now(inputs):
    block = build(inputs, status={"records": [record("ops", "queued")]})
    assert block["workable_queue"] == 0
    assert block["host_steps_waiting"] == 1
    assert (block["clear_by_state"], block["clear_by_epoch"]) == ("clear", NOW)


def test_no_status_page_leaves_the_queue_unknown(inputs):
    block = build(inputs, status=[])
    assert block["workable_queue"] is None
    assert block["host_steps_waiting"] is None
    assert block["balance"] is None
    assert block["clear_by_epoch"] is None
    assert block["clear_by_state"] == "unknown"
    # The quota side still stands on its own.
    assert block["capacity"] == 70.0
    assert set(block["unknown"]) == {
        "workable_queue",
        "host_steps_waiting",
        "balance",
        "clear_by_epoch",
    }
    assert block["unknown"]["balance"] == "the status page was not built"


def test_a_partial_backlog_leaves_the_queue_unknown(inputs):
    # fleet_status.py drops a home whose backlog read fails and still prints
    # the other homes' records, marking stalled_sources.backlog read: false.
    page = {
        "records": RECORDS,
        "stalled_sources": {
            "backlog": {"read": False, "reason": "a home's backlog is unreadable"}
        },
    }
    block = build(inputs, status=[page])
    for field in ("workable_queue", "host_steps_waiting", "balance", "clear_by_epoch"):
        assert block[field] is None
        assert block["unknown"][field] == "a home's backlog is unreadable"
    assert block["inputs"]["intake_7d"] is None
    assert block["inputs"]["intake_per_day"] is None
    assert block["clear_by_state"] == "unknown"
    # The quota side still stands on its own.
    assert block["yield_per_percent"] == 1.4
    assert block["capacity"] == 70.0
    assert set(block["unknown"]) == {
        "workable_queue",
        "host_steps_waiting",
        "balance",
        "clear_by_epoch",
    }


def test_a_whole_backlog_read_counts_the_queue(inputs):
    page = {"records": RECORDS, "stalled_sources": {"backlog": {"read": True}}}
    block = build(inputs, status=[page])
    assert block["workable_queue"] == 4
    assert block["unknown"] == {}


def test_an_unreadable_ledger_is_unknown_not_a_slow_week(inputs, tmp_path):
    ledgers = [inputs["ledgers"][0], ("server", tmp_path / "missing.jsonl")]
    block = build(inputs, ledgers=ledgers)
    assert block["inputs"]["merges_7d"] is None
    assert block["inputs"]["merges_per_day"] is None
    for field in ("yield_per_percent", "capacity", "balance", "clear_by_epoch"):
        assert block[field] is None
        assert block["unknown"][field] == "the server fleet ledger is unreadable"
    assert block["workable_queue"] == 4
    assert block["host_steps_waiting"] == 2


def test_no_ledger_is_unknown(inputs):
    block = build(inputs, ledgers=[])
    assert block["unknown"]["yield_per_percent"] == "no fleet ledger given"


def test_an_empty_ledger_is_a_real_zero(inputs, tmp_path):
    empty = tmp_path / "empty.jsonl"
    empty.write_text("")
    block = build(inputs, ledgers=[("main", empty)])
    assert block["inputs"]["merges_7d"] == 0
    assert block["yield_per_percent"] == 0.0
    assert block["capacity"] == 0.0
    assert block["clear_by_state"] == "not_within_horizon"


@pytest.mark.parametrize(
    "snapshot, why",
    [
        (None, "the quota snapshot is missing or unreadable"),
        (
            {
                "generated_epoch": NOW - 3601,
                "windows": {
                    "seven_day": {"percent_remaining": 50, "resets_at": NOW + DAY}
                },
            },
            "the quota snapshot is older than an hour",
        ),
        (
            {"generated_epoch": NOW, "windows": {}},
            "the quota snapshot has no seven_day window",
        ),
        (
            {
                "generated_epoch": NOW,
                "windows": {"seven_day": {"percent_remaining": 50, "resets_at": NOW}},
            },
            "the quota snapshot's seven_day reset has passed",
        ),
    ],
)
def test_an_unusable_snapshot_leaves_capacity_unknown(inputs, tmp_path, snapshot, why):
    path = tmp_path / "snapshot.json"
    if snapshot is not None:
        path.write_text(json.dumps(snapshot))
    block = build(inputs, snapshot=path)
    assert block["yield_per_percent"] == 1.4
    assert block["inputs"]["weekly_percent_left"] is None
    for field in ("capacity", "balance", "clear_by_epoch"):
        assert block[field] is None
        assert block["unknown"][field] == why


def test_the_weekly_projection_drives_this_weeks_pace(inputs, tmp_path):
    snapshot = json.loads(inputs["snapshot"].read_text())
    snapshot["limiting_window"] = "seven_day"
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(snapshot))
    block = build(inputs, snapshot=path)
    assert block["inputs"]["quota_exhausted_at"] == NOW + DAY
    # C = 70 merges by tomorrow is a pace of 70 a day: 4 items, 1 new a day.
    assert block["clear_by_epoch"] == NOW + int(4 / 69 * DAY)


@pytest.mark.parametrize(
    "rows, why",
    [
        (None, "the quota history is unreadable"),
        ([], "the quota history has no seven_day samples"),
        (
            [(START - 60, 10), (NOW - 3 * 3600 - 1, 20)],
            "the quota history has no sample in the last 3 hours",
        ),
        (
            [(START + 3 * 3600, 10), (NOW - 60, 20)],
            "the quota history covers less than 7 days",
        ),
        (
            [(START - 60, 10), (NOW - 60, 10)],
            "no weekly quota was used in the last 7 days",
        ),
    ],
)
def test_an_unusable_history_leaves_the_yield_unknown(inputs, tmp_path, rows, why):
    path = tmp_path / "history.jsonl"
    if rows is not None:
        path.write_text(
            "".join(
                json.dumps({"ts": ts, "slot": 1, "seven_day": {"percent_used": pct}})
                + "\n"
                for ts, pct in rows
            )
        )
    block = build(inputs, history=path)
    for field in ("yield_per_percent", "capacity", "balance", "clear_by_epoch"):
        assert block[field] is None
        assert block["unknown"][field] == why
    assert block["inputs"]["weekly_percent_left"] == 50
    assert block["workable_queue"] == 4


def test_quota_used_sums_each_account_slot(tmp_path):
    path = tmp_path / "history.jsonl"
    rows = [
        {"ts": START - 60, "slot": 1, "seven_day": {"percent_used": 10}},
        {"ts": NOW - 60, "slot": 1, "seven_day": {"percent_used": 16}},
        {"ts": START - 60, "slot": 2, "seven_day": {"percent_used": 30}},
        {"ts": NOW - 60, "slot": 2, "seven_day": {"percent_used": 34}},
        {"ts": NOW - 30, "slot": 2, "five_hour": {"percent_used": 99}},
        {"ts": NOW + 60, "slot": 1, "seven_day": {"percent_used": 99}},
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows) + "not json\n")
    assert runway.quota_used(path, START, NOW) == (10.0, None)


def test_the_cli_refuses_a_bad_ledger_argument(inputs):
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            str(HELPER),
            "--now",
            str(NOW),
            "--status",
            str(inputs["status"]),
            "--ledger",
            "no-equals-sign",
            "--quota-snapshot",
            str(inputs["snapshot"]),
            "--quota-history",
            str(inputs["history"]),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert "--ledger wants ID=PATH" in result.stderr
