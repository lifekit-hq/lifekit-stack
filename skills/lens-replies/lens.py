#!/usr/bin/env python3
"""lens.py - the lens reviews' counts, read from Kit's daily notes (docs/runbook.md, "Kit's lens routines").

  lens.py week [--to YYYY-MM-DD]     the 7 days ending there (default yesterday): floors per lane
                                     against the 7 days before, the journal lines, the experiments due
  lens.py month [--month YYYY-MM]    that month (default last month) against the month before: floors
                                     per lane, journal entries, the month's first and last journal line

It reads what the lens-replies skill writes and nothing else, and writes nothing:

  memory/<YYYY-MM-DD>.md   "## Journal" lines `- HH:MM <words>` and "## Floors" lines
                           `- <lane> y, <lane> n, ...`; a day's last Floors line is the one counted
  memory/experiments.md    `- <start> | <what> | watch: <signal> | review: <date>`, closed by a
                           trailing `| keep <date>`, `| drop <date>` or `| adjust <date>`

A lane counts as hit on a day only when that day's Floors line says y: a day with no line is
a day not hit, so every count is out of the days in the period. LENS_NOTES (default Kit's
workspace memory folder) is where the notes are. Stdlib only.
"""

from __future__ import annotations

import argparse
import calendar
import datetime as dt
import os
import re
import sys
import zoneinfo
from pathlib import Path

NOTES = "/home/node/.openclaw/agents/kit/workspace/memory"
# The owner's calendar, as gym.py keeps it: "yesterday" and "last month" are the owner's,
# whatever zone the container runs in.
TZ = "Europe/Dublin"
JOURNAL_LINE = re.compile(r"^- (\d{2}:\d{2}) (.+)$")
FLOOR_PAIR = re.compile(r"^(.+?)\s+([yn])$")
VERDICTS = ("keep", "drop", "adjust")


def today() -> dt.date:
    return dt.datetime.now(zoneinfo.ZoneInfo(TZ)).date()


def sections(text: str) -> dict[str, list[str]]:
    """Each `## ` heading's lines, the heading lowercased; a repeated heading adds to the first."""
    out: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        if line.startswith("## "):
            current = out.setdefault(line[3:].strip().lower(), [])
        elif current is not None:
            current.append(line.rstrip())
    return out


def floors_of(lines: list[str]) -> dict[str, bool] | None:
    """The day's last well-formed Floors line as {lane: hit}, or None when it has none."""
    last = None
    for line in lines:
        if not line.startswith("- "):
            continue
        pairs = [FLOOR_PAIR.match(p.strip()) for p in line[2:].split(",")]
        if pairs and all(pairs):
            last = {m.group(1).strip().lower(): m.group(2) == "y" for m in pairs}
    return last


class Day:
    def __init__(self, notes: Path, on: dt.date):
        self.on = on
        path = notes / f"{on.isoformat()}.md"
        parts = sections(path.read_text(encoding="utf-8")) if path.exists() else {}
        self.journal = [
            (m.group(1), m.group(2).strip())
            for m in map(JOURNAL_LINE.match, parts.get("journal", []))
            if m
        ]
        self.floors = floors_of(parts.get("floors", []))


def days(notes: Path, first: dt.date, last: dt.date) -> list[Day]:
    n = (last - first).days + 1
    return [Day(notes, first + dt.timedelta(days=i)) for i in range(n)]


def lanes(period: list[Day]) -> list[str]:
    """Every lane the period's Floors lines name, in the order they first appear."""
    seen: dict[str, None] = {}
    for d in period:
        for lane in d.floors or {}:
            seen.setdefault(lane, None)
    return list(seen)


def hits(period: list[Day], lane: str) -> int:
    return sum(1 for d in period if (d.floors or {}).get(lane))


def label(on: dt.date) -> str:
    return f"{on:%a} {on.day} {on:%b}"


def entries(n: int) -> str:
    return f"{n} entry" if n == 1 else f"{n} entries"


def floors_line(period: list[Day], before: list[Day], before_name: str) -> str:
    names = lanes(period)
    recorded = sum(1 for d in period if d.floors is not None)
    if not names:
        return "Floors: none recorded"
    known = set(lanes(before))
    parts = []
    for lane in names:
        part = f"{lane} {hits(period, lane)}/{len(period)}"
        if lane in known:
            part += f" ({before_name} {hits(before, lane)}/{len(before)})"
        parts.append(part)
    return f"Floors (recorded on {recorded} of {len(period)} days): " + ", ".join(parts)


def experiments(notes: Path) -> tuple[list[dict], list[int]]:
    """The experiments file's open and closed lines, and the numbers of lines that do not parse."""
    path = notes / "experiments.md"
    if not path.exists():
        return [], []
    rows, bad = [], []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.startswith("- "):
            continue
        fields = [f.strip() for f in line[2:].split(" | ")]
        try:
            start = dt.date.fromisoformat(fields[0])
            what = fields[1]
            if not (
                fields[2].startswith("watch: ") and fields[3].startswith("review: ")
            ):
                raise ValueError(line)
            review = dt.date.fromisoformat(fields[3][len("review: ") :])
            verdict = None
            if len(fields) == 5:
                word, _, on = fields[4].partition(" ")
                if word not in VERDICTS:
                    raise ValueError(line)
                verdict = (word, dt.date.fromisoformat(on))
            elif len(fields) != 4:
                raise ValueError(line)
        except (IndexError, ValueError):
            bad.append(n)
            continue
        rows.append(
            {
                "start": start,
                "what": what,
                "watch": fields[2][len("watch: ") :],
                "review": review,
                "verdict": verdict,
            }
        )
    return rows, bad


def cmd_week(args: argparse.Namespace, notes: Path) -> int:
    end = dt.date.fromisoformat(args.to) if args.to else today() - dt.timedelta(days=1)
    week = days(notes, end - dt.timedelta(days=6), end)
    before = days(notes, end - dt.timedelta(days=13), end - dt.timedelta(days=7))
    print(f"Week: {label(week[0].on)} to {label(end)}")
    print(floors_line(week, before, "week before"))
    lines = [(d.on, t, words) for d in week for t, words in d.journal]
    if lines:
        with_journal = sum(1 for d in week if d.journal)
        print(f"Journal ({entries(len(lines))} on {with_journal} of 7 days):")
        for on, t, words in lines:
            print(f"- {label(on)} {t} {words}")
    else:
        print("Journal: no entries")
    rows, bad = experiments(notes)
    open_rows = [r for r in rows if r["verdict"] is None]
    due = [r for r in open_rows if r["review"] <= end]
    running = [r for r in open_rows if r["review"] > end]
    for name, group in (("due", due), ("running", running)):
        if group:
            print(
                f"Experiments {name}: "
                + "; ".join(
                    f"{r['what']} (since {r['start']}, watch: {r['watch']},"
                    f" review {r['review']})"
                    for r in group
                )
            )
    if not open_rows:
        print("Experiments: none open")
    if bad:
        print(
            "Experiments: line "
            + ", ".join(map(str, bad))
            + " of experiments.md does not parse and is left out"
        )
    return 0


def month_days(notes: Path, year: int, month: int) -> list[Day]:
    last = calendar.monthrange(year, month)[1]
    return days(notes, dt.date(year, month, 1), dt.date(year, month, last))


def cmd_month(args: argparse.Namespace, notes: Path) -> int:
    if args.month:
        first = dt.date.fromisoformat(args.month + "-01")
    else:
        first = (today().replace(day=1) - dt.timedelta(days=1)).replace(day=1)
    prior = (first - dt.timedelta(days=1)).replace(day=1)
    this = month_days(notes, first.year, first.month)
    before = month_days(notes, prior.year, prior.month)
    before_name = f"{prior:%B}"
    print(
        f"Month: {first:%B %Y} ({len(this)} days) against {prior:%B %Y} ({len(before)} days)"
    )
    print(floors_line(this, before, before_name))
    for name, period in ((f"{first:%B}", this), (before_name, before)):
        n = sum(len(d.journal) for d in period)
        on = sum(1 for d in period if d.journal)
        print(f"Journal {name}: {entries(n)} on {on} of {len(period)} days")
    lines = [(d.on, t, words) for d in this for t, words in d.journal]
    if lines:
        for name, (on, t, words) in (("First", lines[0]), ("Last", lines[-1])):
            print(f"{name} line: {label(on)} {t} {words}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="lens.py", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    week = sub.add_parser("week")
    week.add_argument("--to")
    week.set_defaults(fn=cmd_week)
    month = sub.add_parser("month")
    month.add_argument("--month")
    month.set_defaults(fn=cmd_month)
    args = p.parse_args(argv)
    notes = Path(os.environ.get("LENS_NOTES") or NOTES)
    if not notes.is_dir():
        print(f"lens: no notes folder at {notes}", file=sys.stderr)
        return 1
    try:
        return args.fn(args, notes)
    except ValueError as err:
        print(f"lens: --to is YYYY-MM-DD and --month YYYY-MM ({err})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
