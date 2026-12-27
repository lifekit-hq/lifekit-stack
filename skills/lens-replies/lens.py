#!/usr/bin/env python3
"""lens.py - the lens reviews' counts, read from Kit's daily notes (docs/runbook.md, "Kit's lens routines").

  lens.py week [--to YYYY-MM-DD]     the 7 days ending there (default yesterday): floors per lane
                                     against the 7 days before, the journal lines, the experiments due
  lens.py month [--month YYYY-MM]    that month (default last month) against the month before: floors
                                     per lane, journal entries, the month's first and last journal line
  lens.py day [--date YYYY-MM-DD]    that day (default today) as Kit can see it, for the evening
                                     journal: a Floors line with each lane's reader, what each saw,
                                     the note's Log lines for the journal draft, and any reader not read

week and month read what the lens-replies skill writes and nothing else. All three write nothing:

  memory/<YYYY-MM-DD>.md   "## Journal" lines `- HH:MM <words>` and "## Floors" lines
                           `- <lane> y, <lane> n, ...`; a day's last Floors line is the one counted
  memory/experiments.md    `- <start> | <what> | watch: <signal> | review: <date>`, closed by a
                           trailing `| keep <date>`, `| drop <date>` or `| adjust <date>`

A lane counts as hit on a day only when that day's Floors line says y: a day with no line is
a day not hit, so every count is out of the days in the period. LENS_NOTES (default Kit's
workspace memory folder) is where the notes are. Stdlib only.

day prefills the evening journal (docs/runbook.md, "Kit's lens routines"). A lane is y when its
reader saw the floor hit that day, or when a Floors line kept that day already says y; the
model that words the message never decides one. The readers, each its own script's read-only
command, run side by side:

  interview  learnclaw's daily.py week: a LeetCode problem marked solved that day
  learning   the LearnHarness mirror's index.json: a session that day
  body       wger.py logs: a set logged in wger that day
  fleet      relay.sh day: a card the owner answered in Infinitary that day

The lanes are the ones the last 14 days' Floors lines name, which the lens-replies skill takes
from the lens page; with none, the four above. LENS_DAILY, LENS_MIRROR, LENS_WGER and LENS_RELAY
point at another copy of a reader.
"""

from __future__ import annotations

import argparse
import calendar
import concurrent.futures
import datetime as dt
import json
import os
import re
import subprocess
import sys
import zoneinfo
from pathlib import Path

NOTES = "/home/node/.openclaw/agents/kit/workspace/memory"
DAILY = "/home/node/.openclaw/agents/learnclaw/workspace/skills/leetcode-daily/daily.py"
MIRROR = "/home/node/.openclaw/agents/learnclaw/workspace/learnharness-mirror"
WGER = "/home/node/.openclaw/agents/kit/workspace/skills/workout-log/wger.py"
RELAY = "/home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh"
# Each reader's own limit; they run side by side inside the evening journal's 180 s turn.
READER_SECONDS = 40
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
        self.log = [ln for ln in parts.get("log", []) if ln.startswith("- ")]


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


class NotRead(Exception):
    """A reader that could not answer; its words go to the crew, never into a lane."""


def run_reader(argv: list[str]) -> str:
    try:
        r = subprocess.run(
            argv, capture_output=True, text=True, timeout=READER_SECONDS, check=False
        )
    except subprocess.TimeoutExpired:
        raise NotRead(f"no answer in {READER_SECONDS} s") from None
    except OSError as err:
        raise NotRead(str(err)) from None
    if r.returncode != 0:
        why = (r.stderr.strip() or r.stdout.strip()).splitlines()
        raise NotRead(f"exit {r.returncode}" + (f": {why[-1][:160]}" if why else ""))
    return r.stdout


def plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def read_interview(on: dt.date) -> tuple[bool, str]:
    out = run_reader(
        [
            sys.executable,
            os.environ.get("LENS_DAILY") or DAILY,
            "week",
            "--date",
            on.isoformat(),
        ]
    )
    lines = out.splitlines()
    if not lines or not lines[0].startswith("solved: "):
        raise NotRead("daily.py week printed no solved line")
    prefix = f"- {on.isoformat()} "
    titles = [ln[len(prefix) :] for ln in lines[1:] if ln.startswith(prefix)]
    if not titles:
        return False, "none solved"
    return True, "solved " + ", ".join(titles)


def read_learning(on: dt.date) -> tuple[bool, str]:
    mirror = Path(os.environ.get("LENS_MIRROR") or MIRROR)
    try:
        index = json.loads((mirror / "index.json").read_text(encoding="utf-8"))
        sessions = index["sessions"]
        dates = [s["date"] for s in sessions]
    except (OSError, ValueError, KeyError, TypeError) as err:
        raise NotRead(f"the mirror's index.json: {err}") from None
    # index.json dates a session by its UTC day, which is the owner's in winter and
    # an hour off in Irish summer time.
    today_sessions = [s for s in sessions if s["date"] == on.isoformat()]
    if today_sessions:
        return True, plural(len(today_sessions), "session", "sessions") + ": " + str(
            today_sessions[0].get("title") or "untitled"
        )
    try:
        synced = (
            dt.datetime.fromisoformat(
                (mirror / ".synced-at")
                .read_text(encoding="utf-8")
                .strip()
                .replace("Z", "+00:00")
            )
            .astimezone(zoneinfo.ZoneInfo(TZ))
            .date()
        )
    except (OSError, ValueError):
        synced = None
    if synced is None:
        return False, "no session, mirror never synced"
    if synced < on:
        # The PC holds the sessions: one done today may not have reached the mirror.
        return False, f"no session synced since {label(synced)}"
    newest = max(dates) if dates else None
    return False, "no session" + (
        f" since {label(dt.date.fromisoformat(newest))}" if newest else ""
    )


def read_body(on: dt.date) -> tuple[bool, str]:
    out = run_reader(
        [
            sys.executable,
            os.environ.get("LENS_WGER") or WGER,
            "logs",
            "--from",
            on.isoformat(),
            "--to",
            on.isoformat(),
            "--json",
        ]
    )
    try:
        groups = json.loads(out)
        sets = sum(len(g["sets"]) for g in groups)
    except (ValueError, KeyError, TypeError) as err:
        raise NotRead(f"wger.py logs printed no JSON list: {err}") from None
    if not sets:
        return False, "nothing logged in wger"
    return True, plural(sets, "set", "sets") + " in wger"


def read_fleet(on: dt.date) -> tuple[bool, str]:
    out = run_reader(
        ["sh", os.environ.get("LENS_RELAY") or RELAY, "day", on.isoformat()]
    )
    try:
        (line,) = [ln for ln in out.splitlines() if ln.strip()]
        day = json.loads(line)
        if day["schema"] != "kit-relay-day.v1" or day["day"] != on.isoformat():
            raise ValueError(line)
        answered, merged = int(day["cards_answered"]), int(day["changes_merged"])
    except (ValueError, KeyError, TypeError) as err:
        raise NotRead(f"relay.sh day printed no kit-relay-day.v1 line: {err}") from None
    seen = (
        plural(answered, "card answered", "cards answered")
        if answered
        else "no card answered"
    )
    if merged:
        seen += ", " + plural(merged, "change merged", "changes merged")
    return answered > 0, seen


READERS = {
    "interview": read_interview,
    "learning": read_learning,
    "body": read_body,
    "fleet": read_fleet,
}


def cmd_day(args: argparse.Namespace, notes: Path) -> int:
    on = dt.date.fromisoformat(args.date) if args.date else today()
    day = Day(notes, on)
    names = lanes(days(notes, on - dt.timedelta(days=14), on)) or list(READERS)
    kept = day.floors or {}
    wanted = [n for n in names if n in READERS]
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(READERS)) as pool:
        futures = {n: pool.submit(READERS[n], on) for n in wanted}
    floors, seen, not_read = [], [], []
    for lane in names:
        if lane not in futures:
            hit, words = False, "no reader"
        else:
            try:
                hit, words = futures[lane].result()
            # A reader's own fault leaves its lane unread, never the whole message unsent.
            except (NotRead, OSError, ValueError, KeyError, TypeError) as err:
                hit, words = False, "not read"
                not_read.append(f"{lane} ({err or type(err).__name__})")
        if kept.get(lane) and not hit:
            hit, words = True, "kept today"
        floors.append(f"{lane} {'y' if hit else 'n'}")
        seen.append(f"{lane} {words}")
    print(f"Day: {label(on)}")
    print("Floors: " + ", ".join(floors))
    print("Seen: " + " · ".join(seen))
    if day.log:
        print("Log:")
        for line in day.log:
            print(line)
    else:
        print("Log: none")
    if day.journal:
        print("Journal kept today:")
        for t, words in day.journal:
            print(f"- {t} {words}")
    if not_read:
        print("Not read: " + "; ".join(not_read))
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
    day = sub.add_parser("day")
    day.add_argument("--date")
    day.set_defaults(fn=cmd_day)
    args = p.parse_args(argv)
    notes = Path(os.environ.get("LENS_NOTES") or NOTES)
    if not notes.is_dir():
        print(f"lens: no notes folder at {notes}", file=sys.stderr)
        return 1
    try:
        return args.fn(args, notes)
    except ValueError as err:
        print(
            f"lens: --to and --date are YYYY-MM-DD and --month YYYY-MM ({err})",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
