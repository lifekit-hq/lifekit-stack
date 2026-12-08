#!/usr/bin/env python3
"""queue-runway - how far the weekly quota gets through the open work, for fleet-publisher.sh.

Prints one fleet-queue-runway.v1 JSON object to stdout (contract: README.md
"Queue runway"): the workable queue W, the yield r (merges per 1 percent of
weekly quota over the trailing 7 days), the capacity C (weekly percent left
times r), the balance C - W, the clear-by forecast, and the host steps waiting
for hands, which are published beside it and never mixed in.

Inputs, all read-only and none of them a secret:

  --status FILE           the status page fleet_status.py printed this run (the
                          publisher's work copy: a JSON list holding the object,
                          or [] when it failed); its records[] give W, the host
                          steps and the intake
  --ledger ID=PATH        each on-host home's fleet ledger (repeat); its
                          task.merged events give the merges
  --quota-snapshot FILE   the publisher's published quota-snapshot.json (the
                          seven_day window's percent left, reset and projection)
  --quota-history FILE    the publisher's published quota.jsonl (the hourly
                          seven_day percent used, per account slot)

Usage: queue_runway.py --now <epoch> --status FILE --ledger ID=PATH ...
                       --quota-snapshot FILE --quota-history FILE

A missing or unusable input never reads as zero: every number it feeds is null
and `unknown` names the field and why. The helper never writes a file.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import sys
from pathlib import Path
from typing import Any

SCHEMA = "fleet-queue-runway.v1"
DAY = 86400
WEEK = 7 * DAY
# Work a worker can take: ship and task records. Ops records are host steps
# (counted apart); captain, scout and trial records are not queue work.
WORK_KINDS = {"ship", "task"}
HOST_KINDS = {"ops"}
OPEN_STATES = {"queued", "in_flight"}
# The quota gauge refreshes every 5 minutes and the history is sampled hourly.
SNAPSHOT_STALE_SECONDS = 3600
HISTORY_STALE_SECONDS = 3 * 3600
# The history must reach back to the window's start, give or take one missed
# hourly sample.
HISTORY_START_SLACK_SECONDS = 2 * 3600
# A reset moves resets_at by a week; sample-to-sample jitter is sub-second.
RESET_SHIFT_SECONDS = 3600
HORIZON_WEEKS = 8


def number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def iso_epoch(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.timestamp()


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


# --- the queue -------------------------------------------------------------


def status_records(status: Any) -> tuple[list[dict[str, Any]] | None, str | None]:
    """The status page's records, else None with the reason: the page was not
    built, or it says a home's backlog is unreadable and holds only part of it."""
    if isinstance(status, list):
        status = status[0] if status else None
    if not isinstance(status, dict) or not isinstance(status.get("records"), list):
        return None, "the status page was not built"
    sources = status.get("stalled_sources")
    backlog = sources.get("backlog") if isinstance(sources, dict) else None
    if isinstance(backlog, dict) and backlog.get("read") is False:
        return None, "a home's backlog is unreadable"
    return [r for r in status["records"] if isinstance(r, dict)], None


def is_open(record: dict[str, Any]) -> bool:
    return record.get("state") in OPEN_STATES and record.get("hold") is None


def workable(records: list[dict[str, Any]]) -> int:
    """W: queued and in-flight ship and task records with no hold. Held records
    (a captain call, a date gate, a parked or frozen item, an outside wait) are
    the status page's `held` state and never counted."""
    return sum(1 for r in records if r.get("kind") in WORK_KINDS and is_open(r))


def host_steps(records: list[dict[str, Any]]) -> int:
    """Queued ops records with no hold: host steps waiting for hands."""
    return sum(
        1
        for r in records
        if r.get("kind") in HOST_KINDS
        and r.get("state") == "queued"
        and r.get("hold") is None
    )


def intake(records: list[dict[str, Any]], now: int) -> int:
    """Ship and task records created in the last 7 UTC days (today and the six
    before) that fed the queue: open or done since, not held."""
    today = dt.datetime.fromtimestamp(now, dt.timezone.utc).date()
    first = (today - dt.timedelta(days=6)).isoformat()
    return sum(
        1
        for r in records
        if r.get("kind") in WORK_KINDS
        and r.get("hold") is None
        and r.get("state") in OPEN_STATES | {"done"}
        and isinstance(r.get("created"), str)
        and first <= r["created"][:10] <= today.isoformat()
    )


# --- merges ----------------------------------------------------------------


def merges(
    ledgers: list[tuple[str, Path]], start: int, now: int
) -> tuple[int | None, str | None]:
    """Distinct (home, task) task.merged events in (start, now] over every
    ledger; None and why when a ledger cannot be read (a partial sum would read
    as a slow week)."""
    if not ledgers:
        return None, "no fleet ledger given"
    seen: set[tuple[str, str]] = set()
    for home, path in ledgers:
        try:
            handle = path.open("r", encoding="utf-8", errors="replace")
        except OSError:
            return None, f"the {home} fleet ledger is unreadable"
        with handle:
            for line in handle:
                if '"task.merged"' not in line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict) or event.get("event") != "task.merged":
                    continue
                ts = number(event.get("ts"))
                task = event.get("task")
                if ts is None or not isinstance(task, str) or not start < ts <= now:
                    continue
                seen.add((home, task))
    return len(seen), None


# --- quota -----------------------------------------------------------------


def quota_used(path: Path, start: int, now: int) -> tuple[float | None, str | None]:
    """Percent of weekly quota used in (start, now], summed over the account
    slots of the published history: each sample's rise over the one before it
    in the same window, and after a reset the new window's whole reading."""
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return None, "the quota history is unreadable"
    slots: dict[Any, list[tuple[float, float, float | None]]] = {}
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        ts = number(row.get("ts"))
        week = row.get("seven_day") if isinstance(row.get("seven_day"), dict) else {}
        pct = number(week.get("percent_used"))
        if ts is None or pct is None or ts > now:
            continue
        slots.setdefault(row.get("slot"), []).append(
            (ts, pct, iso_epoch(week.get("resets_at")))
        )
    samples = [s for rows in slots.values() for s in rows]
    if not samples:
        return None, "the quota history has no seven_day samples"
    if max(s[0] for s in samples) < now - HISTORY_STALE_SECONDS:
        return None, "the quota history has no sample in the last 3 hours"
    if min(s[0] for s in samples) > start + HISTORY_START_SLACK_SECONDS:
        return None, "the quota history covers less than 7 days"
    used = 0.0
    for rows in slots.values():
        rows.sort(key=lambda s: s[0])
        before = [s for s in rows if s[0] <= start]
        prev = before[-1] if before else None
        for cur in (s for s in rows if s[0] > start):
            if prev is None:
                prev = cur
                continue
            reset = cur[1] < prev[1] or (
                cur[2] is not None
                and prev[2] is not None
                and cur[2] - prev[2] > RESET_SHIFT_SECONDS
            )
            used += cur[1] if reset else cur[1] - prev[1]
            prev = cur
    return used, None


def weekly_window(
    snapshot: Any, now: int
) -> tuple[dict[str, float] | None, str | None]:
    """The seven_day window's percent left and reset, and the quota tool's
    projected exhaustion when that window is the limiting one and runs out
    before its reset."""
    if not isinstance(snapshot, dict):
        return None, "the quota snapshot is missing or unreadable"
    seen = number(snapshot.get("generated_epoch"))
    if seen is None or seen < now - SNAPSHOT_STALE_SECONDS:
        return None, "the quota snapshot is older than an hour"
    windows = (
        snapshot.get("windows") if isinstance(snapshot.get("windows"), dict) else {}
    )
    week = (
        windows.get("seven_day") if isinstance(windows.get("seven_day"), dict) else {}
    )
    left = number(week.get("percent_remaining"))
    resets = number(week.get("resets_at"))
    if left is None or not 0 <= left <= 100 or resets is None:
        return None, "the quota snapshot has no seven_day window"
    if resets <= now:
        return None, "the quota snapshot's seven_day reset has passed"
    out = {"left": left, "resets": resets}
    exhausted = number(snapshot.get("projected_exhausted_at"))
    if (
        snapshot.get("limiting_window") == "seven_day"
        and exhausted is not None
        and now < exhausted < resets
    ):
        out["exhausted"] = exhausted
    return out, None


# --- the forecast ----------------------------------------------------------


def clear_by(
    queue: int,
    now: int,
    capacity: float,
    yield_pp: float,
    merge_rate: float,
    intake_rate: float,
    window: dict[str, float],
) -> tuple[float | None, str]:
    """When the queue empties. Merges run at the trailing 7-day pace until the
    week's quota is spent (this week: the capacity C, by the quota tool's
    projected exhaustion when it has one; a fresh week: 100 percent times r),
    then stall until the reset; new items arrive at the trailing 7-day intake
    rate throughout. Rates are per second."""
    if queue == 0:
        return float(now), "clear"
    left, t, reset = float(queue), float(now), window["resets"]
    budget = capacity
    for week in range(HORIZON_WEEKS):
        if week == 0 and "exhausted" in window:
            work_end = window["exhausted"]
            pace = budget / (work_end - t)
        elif merge_rate > 0:
            work_end = min(t + budget / merge_rate, reset)
            pace = merge_rate
        else:
            work_end, pace = t, 0.0
        net = pace - intake_rate
        if net > 0 and left / net <= work_end - t:
            return t + left / net, "forecast"
        left -= net * (work_end - t)
        left += intake_rate * (reset - work_end)
        t, reset, budget = reset, reset + WEEK, 100 * yield_pp
    return None, "not_within_horizon"


def build(
    now: int,
    status: Any,
    ledgers: list[tuple[str, Path]],
    snapshot_path: Path,
    history_path: Path,
) -> dict[str, Any]:
    unknown: dict[str, str] = {}
    start = now - WEEK

    records, why_records = status_records(status)
    queue = hosts = new_items = None
    if records is None:
        unknown["workable_queue"] = unknown["host_steps_waiting"] = why_records or ""
    else:
        queue, hosts, new_items = (
            workable(records),
            host_steps(records),
            intake(records, now),
        )

    merged, why_merged = merges(ledgers, start, now)
    used, why_used = quota_used(history_path, start, now)
    window, why_window = weekly_window(read_json(snapshot_path), now)

    yield_pp = None
    if merged is None or used is None:
        unknown["yield_per_percent"] = why_merged or why_used or ""
    elif used <= 0:
        unknown["yield_per_percent"] = "no weekly quota was used in the last 7 days"
    else:
        yield_pp = merged / used

    capacity = None
    if yield_pp is None or window is None:
        unknown["capacity"] = unknown.get("yield_per_percent") or why_window or ""
    else:
        capacity = window["left"] * yield_pp

    balance = None
    if capacity is None or queue is None:
        unknown["balance"] = (
            unknown.get("capacity") or unknown.get("workable_queue") or ""
        )
    else:
        balance = capacity - queue

    merge_rate = None if merged is None else merged / 7
    intake_rate = None if new_items is None else new_items / 7
    clear_epoch, clear_state = None, "unknown"
    if None in (capacity, queue, merge_rate, intake_rate) or window is None:
        unknown["clear_by_epoch"] = unknown.get("balance") or ""
    else:
        clear_epoch, clear_state = clear_by(
            queue, now, capacity, yield_pp, merge_rate / DAY, intake_rate / DAY, window
        )

    def rounded(value: float | None, digits: int) -> float | None:
        return None if value is None else round(value, digits)

    return {
        "schema": SCHEMA,
        "computed_epoch": now,
        "workable_queue": queue,
        "yield_per_percent": rounded(yield_pp, 3),
        "capacity": rounded(capacity, 1),
        "balance": rounded(balance, 1),
        "clear_by_epoch": None if clear_epoch is None else int(clear_epoch),
        "clear_by_state": clear_state,
        "host_steps_waiting": hosts,
        "inputs": {
            "merges_7d": merged,
            "quota_used_percent_7d": rounded(used, 1),
            "weekly_percent_left": None if window is None else window["left"],
            "weekly_resets_at": None if window is None else int(window["resets"]),
            "quota_exhausted_at": None
            if window is None or "exhausted" not in window
            else int(window["exhausted"]),
            "merges_per_day": rounded(merge_rate, 2),
            "intake_7d": new_items,
            "intake_per_day": rounded(intake_rate, 2),
        },
        "unknown": unknown,
    }


def ledger_arg(value: str) -> tuple[str, Path]:
    home, sep, path = value.partition("=")
    if not sep or not home or not path:
        raise argparse.ArgumentTypeError(f"--ledger wants ID=PATH, got {value!r}")
    return home, Path(path)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--now", type=int, required=True)
    parser.add_argument("--status", type=Path, required=True)
    parser.add_argument("--ledger", type=ledger_arg, action="append", default=[])
    parser.add_argument("--quota-snapshot", type=Path, required=True)
    parser.add_argument("--quota-history", type=Path, required=True)
    args = parser.parse_args(argv)
    block = build(
        args.now,
        read_json(args.status),
        args.ledger,
        args.quota_snapshot,
        args.quota_history,
    )
    json.dump(block, sys.stdout, separators=(",", ":"))
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
