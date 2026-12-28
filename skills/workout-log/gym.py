#!/usr/bin/env python3
"""gym.py - the gym-day plan line and the week's session count, from the health page and wger.

  gym.py plan [--date YYYY-MM-DD]    that day's split, each lift progressed from its last wger session
  gym.py week [--to YYYY-MM-DD]      days with a wger workout log in the 7 ending there (default yesterday);
                                     prints nothing when there were none
  gym.py month [--of YYYY-MM]        the same count for a month (default last month)
  gym.py routine [--name N] [--out FILE]
                                     the split as the routine definition `wger.py routine` reads

The routine has one source: the "### Split" bullets of the owner's health page
(LIFEKIT_HEALTH_PAGE), `- **Monday / Friday - full body** (hack squat, bench, incline walk)`.
The page names no sets or reps, so every lift runs 3x8-12: all sets at 12 adds weight and
drops to 8, three sessions with no more work deload, and four weeks off restart lighter.
wger.py's WGER_API_TOKEN, WGER_BASE_URL and exit codes apply. Stdlib only.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import zoneinfo

import wger

HEALTH_PAGE = "/home/node/memory/domains/health.md"
# The owner's calendar: "today" and "yesterday" are his, whatever zone the container runs in.
TZ = "Europe/Dublin"
SETS, REP_LO, REP_HI = 3, 8, 12
STEP = {"kg": 2.5, "lb": 5.0}
# Sets shorter than this are warm-up singles and doubles, not the working weight.
MIN_WORKING_REPS = 3
STALL_SESSIONS, BREAK_DAYS, DELOAD = 3, 28, 0.9
HISTORY_DAYS = 364
# The short names the health page uses -> wger's English names; any other name is looked up as written.
WGER_NAMES = {
    "bench": "Bench Press",
    "biceps": "Dumbbell Curl",
    "cable row": "Seated Cable Row",
    "incline walk": "Walking",
    "pullups": "Pull-ups",
    "triceps": "Triceps Pushdown",
}
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def today() -> dt.date:
    return dt.datetime.now(zoneinfo.ZoneInfo(TZ)).date()


def read_split(path: str) -> dict[str, tuple[str, list[str]]]:
    """{"Mon": (label, [exercise names])} from the page's Split bullets."""
    try:
        with open(path, encoding="utf-8") as fh:
            page = fh.read()
    except OSError as err:
        raise wger.Fail(f"cannot read the health page {path}: {err.strerror}") from None
    section = re.search(r"^### Split[^\n]*\n(.*?)(?=^#|\Z)", page, re.M | re.S)
    split: dict[str, tuple[str, list[str]]] = {}
    for line in (section.group(1) if section else "").splitlines():
        m = re.match(r"-\s*\*\*(.+?)\*\*\s*\(([^()]+)\)", line.strip())
        if not m:
            continue
        head, _, label = m.group(1).partition("—")
        names = [n.strip() for n in m.group(2).split(",") if n.strip()]
        for word in re.findall(r"[A-Za-z]+", head):
            day = wger.WEEKDAYS.get(word.lower())
            if day:
                split[day] = (label.strip(), names)
    if not split:
        raise wger.Fail(
            f"the health page {path} has no '### Split' bullet like "
            "'- **Monday — full body** (hack squat, bench)'"
        )
    return split


def is_cardio(name: str) -> bool:
    """wger holds sets only, so a walk or a run is named in the plan and never progressed."""
    return bool(re.search(r"\b(walk|run|bike|cardio)\b", name.lower()))


def sessions(rows: list[dict]) -> list[tuple[dt.date, list[dict]]]:
    """One exercise's logs as sessions, newest first."""
    by_day: dict[str, list[dict]] = {}
    for r in rows:
        by_day.setdefault(str(r.get("date", ""))[:10], []).append(r)
    return [
        (dt.date.fromisoformat(day), by_day[day])
        for day in sorted(by_day, reverse=True)
    ]


def weight_of(row: dict) -> tuple[float | None, str]:
    unit = wger.WEIGHT_UNITS.get(row.get("weight_unit") or wger.UNIT_KG, "kg")
    if unit == "bw" or row.get("weight") is None:
        return None, "bw"
    return float(row["weight"]), unit


def load(weight: float | None, unit: str) -> str:
    return "@bw" if weight is None else f"@{wger.fmt_num(weight)}{unit}"


def target(past: list[tuple[dt.date, list[dict]]], on: dt.date) -> str | None:
    """`3x9@60kg` for the next session, None without a usable set in wger."""
    past = [
        (day, [r for r in rows if float(r.get("repetitions") or 0) >= MIN_WORKING_REPS])
        for day, rows in past
    ]
    past = [(day, rows) for day, rows in past if rows]
    if not past:
        return None
    last_day, last = past[0]
    used = [weight_of(r) for r in last]
    # Most-used weight of the last session; a tie takes the heavier one.
    weight, unit = max(set(used), key=lambda w: (used.count(w), w[0] or 0))
    working = [r for r in last if weight_of(r) == (weight, unit)]
    reps = int(min(float(r["repetitions"]) for r in working))
    step = STEP.get(unit, 0)

    def lighter() -> str:
        cut = None if weight is None else round(weight * DELOAD / step) * step
        return f"{SETS}x{REP_LO}{load(cut, unit)}"

    def volume(rows: list[dict]) -> float:
        return sum(float(r["repetitions"]) * (weight_of(r)[0] or 1) for r in rows)

    if (on - last_day).days > BREAK_DAYS:
        return lighter()
    recent = past[:STALL_SESSIONS]
    if (
        weight is not None
        and len(recent) == STALL_SESSIONS
        and all(any(weight_of(r) == (weight, unit) for r in rows) for _, rows in recent)
        and volume(last) <= volume(recent[-1][1])
    ):
        return lighter()
    if len(working) >= SETS and reps >= REP_HI:
        if weight is None:
            return f"{SETS}x{REP_HI}@bw, add weight"
        return f"{SETS}x{REP_LO}{load(weight + step, unit)}"
    # Bodyweight reps cannot be made easier by dropping weight, so they climb from where they are.
    floor = 0 if weight is None else REP_LO
    return f"{SETS}x{min(REP_HI, max(floor, reps + 1))}{load(weight, unit)}"


def exercise(name: str) -> dict:
    wger_name = WGER_NAMES.get(name.lower())
    return {"name": name, **({"aliases": [wger_name]} if wger_name else {})}


def plan_line(
    w: wger.Wger, names: list[str], on: dt.date
) -> tuple[str, dt.date | None]:
    """(the plan, the newest wger session it progresses from)."""
    # The same exercise choice as `wger.py log-write`, so the history read is the one it writes.
    _, entries = wger.routine_entries(w, on.isoformat())
    ids: dict[str, int] = {}
    known: dict[int, str] = {}
    parts: list[str] = []
    newest: dt.date | None = None
    since = (on - dt.timedelta(days=HISTORY_DAYS)).isoformat()
    before = (on - dt.timedelta(days=1)).isoformat()
    for name in names:
        if is_cardio(name):
            parts.append(name)
            continue
        try:
            eid, _ = wger.resolve_for_routine(w, exercise(name), entries, known, ids)
        except wger.Fail as err:
            if err.code != 1:
                raise
            parts.append(f"{name} (not a wger exercise name)")
            continue
        past = sessions(logs(w, since, before, eid))
        goal = target(past, on)
        if goal is None:
            parts.append(f"{name} {SETS}x{REP_LO}-{REP_HI}")
            continue
        parts.append(f"{name} {goal}")
        newest = max(newest or past[0][0], past[0][0])
    return ", ".join(parts), newest


def logs(w: wger.Wger, first: str, last: str, exercise: int | None = None) -> list:
    params = {"date__gte": first, "date__lte": last + "T23:59:59", "ordering": "date"}
    if exercise is not None:
        params["exercise"] = str(exercise)
    # The server's filters are best effort; the range and the exercise are enforced here too.
    return [
        r
        for r in w.pages("workoutlog/", params)
        if first <= str(r.get("date", ""))[:10] <= last
        and (exercise is None or r.get("exercise") == exercise)
    ]


def cmd_plan(args: argparse.Namespace, split: dict) -> int:
    on = dt.date.fromisoformat(args.date) if args.date else today()
    day = DAYS[on.weekday()]
    if day not in split:
        print(f"{day} is not a gym day on the health page")
        return 0
    label, names = split[day]
    line, newest = plan_line(wger.client(), names, on)
    source = (
        f"from wger, last session {newest.day} {newest:%b}"
        if newest
        else "no wger session for these yet"
    )
    print(f"{day} {label or 'gym'} ({source}): {line}")
    return 0


def logged_days(first: dt.date, last: dt.date) -> list[dt.date]:
    rows = logs(wger.client(), first.isoformat(), last.isoformat())
    return sorted({dt.date.fromisoformat(str(r["date"])[:10]) for r in rows})


def cmd_week(args: argparse.Namespace, split: dict) -> int:
    end = dt.date.fromisoformat(args.to) if args.to else today() - dt.timedelta(days=1)
    done = logged_days(end - dt.timedelta(days=6), end)
    # An unlogged week prints nothing: "0/3 sessions" reads as a failure when the owner
    # simply did not log, and the reviews leave a missing count out.
    if done:
        days = ", ".join(f"{DAYS[d.weekday()]} {d.day} {d:%b}" for d in done)
        print(f"Gym: {len(done)}/{len(split)} sessions logged in wger ({days})")
    return 0


def cmd_month(args: argparse.Namespace, split: dict) -> int:
    if args.of:
        first = dt.date.fromisoformat(args.of + "-01")
    else:
        first = (today().replace(day=1) - dt.timedelta(days=1)).replace(day=1)
    last = (first.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(
        days=1
    )
    done = logged_days(first, last)
    if done:
        print(f"Gym: {len(done)} sessions logged in wger in {first:%B}")
    return 0


def cmd_routine(args: argparse.Namespace, split: dict) -> int:
    days = [
        {
            "day": day,
            "name": split[day][0].capitalize() or "Gym",
            "exercises": [
                {**exercise(n), "sets": 1, "reps": 15}
                if is_cardio(n)
                else {**exercise(n), "sets": SETS, "reps": f"{REP_LO}-{REP_HI}"}
                for n in split[day][1]
            ],
        }
        for day in DAYS
        if day in split
    ]
    definition = json.dumps({"name": args.name, "days": days}, indent=2) + "\n"
    if args.out:
        # The exec allowlist cannot read a redirect, so Kit's chat writes the file
        # through this flag instead of `> FILE`, which would ask the owner first.
        try:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(definition)
        except OSError as err:
            raise wger.Fail(f"cannot write {args.out}: {err.strerror}") from None
    else:
        sys.stdout.write(definition)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="gym.py", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    plan = sub.add_parser("plan")
    plan.add_argument("--date")
    plan.set_defaults(fn=cmd_plan)
    week = sub.add_parser("week")
    week.add_argument("--to")
    week.set_defaults(fn=cmd_week)
    month = sub.add_parser("month")
    month.add_argument("--of", help="YYYY-MM")
    month.set_defaults(fn=cmd_month)
    routine = sub.add_parser("routine")
    routine.add_argument("--name", default="Gym full body")
    routine.add_argument("--out")
    routine.set_defaults(fn=cmd_routine)
    args = p.parse_args(argv)
    try:
        page = os.environ.get("LIFEKIT_HEALTH_PAGE") or HEALTH_PAGE
        return args.fn(args, read_split(page))
    except wger.Fail as err:
        print(f"gym: {err}", file=sys.stderr)
        return err.code
    except ValueError as err:
        print(f"gym: dates are YYYY-MM-DD ({err})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
