#!/usr/bin/env python3
"""goal_step.py - the day's one goal step for Kit's morning brief (docs/runbook.md, "Kit's morning message").

  goal_step.py [pick] [--date YYYY-MM-DD]   the step of that day (default today) as one JSON line
  goal_step.py done-design [ID]             record a design as done (default: the next undone one)

The model that words the brief never picks the step. By weekday (the owner's 13 Nov rhythm:
three coding sessions and one design session a week, and the 90-day goal's applications):

  Mon Wed Fri  the problem leetcode-daily sends at 17:30: daily.py next --date D, without --record
  Tue Thu      the oldest drafted application not yet sent; with none, the top-scored open company
               in the tracker for a referral ask
  Sat          the next undone of the System Design Primer's eight designs (designs.json)
  Sun          none

pick prints {"kind", "line", "company", "role"}: `line` is the Step line to put as line 2 of the
brief, as it stands, or null when there is none (`why` says so). kind is leetcode, application,
referral, design or none. A referral step carries company and role, which Kit drafts a message for.

Application rows come from the read-only tracker copy a host job writes into Kit's state
(scripts/tracker-copy): company, role, date, score, status, whether the draft is marked ready and
the posting deadline, which closes a referral ask once it has passed.
A draft is a row the tracker marks "ready to send" that is still Evaluated; the step repeats on the
next application day until the row's status moves on. Design progress is state/goal-step.json.

GOAL_STEP_STATE (default Kit's state folder) holds both files; GOAL_STEP_DAILY points at another
copy of daily.py; GOAL_STEP_TODAY (YYYY-MM-DD, tests only) is today. Stdlib only.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import zoneinfo
from pathlib import Path

STATE = (
    os.environ.get("GOAL_STEP_STATE")
    or "/home/node/.openclaw/agents/kit/workspace/state"
)
DAILY = os.environ.get("GOAL_STEP_DAILY") or (
    "/home/node/.openclaw/agents/learnclaw/workspace/skills/leetcode-daily/daily.py"
)
DESIGNS = Path(__file__).resolve().parent / "designs.json"
PRIMER = "https://github.com/donnemartin/system-design-primer/blob/master/solutions/system_design/{}/README.md"
TZ = "Europe/Dublin"
# A copy older than this is a host job that stopped: an application step from it could name a sent one.
COPY_MAX_AGE = dt.timedelta(hours=36)
DAILY_SECONDS = 30


def today() -> dt.date:
    forced = os.environ.get("GOAL_STEP_TODAY")
    if forced:
        return dt.date.fromisoformat(forced)
    return dt.datetime.now(zoneinfo.ZoneInfo(TZ)).date()


def none(why: str) -> dict:
    return {"kind": "none", "line": None, "why": why}


def leetcode_step(day: dt.date) -> dict:
    out = subprocess.run(
        [sys.executable, DAILY, "next", "--date", day.isoformat()],
        capture_output=True,
        text=True,
        timeout=DAILY_SECONDS,
        check=False,
    )
    lines = out.stdout.splitlines()
    if out.returncode != 0:
        raise SystemExit(
            f"daily.py next failed ({out.returncode}): {out.stderr.strip()[:200]}"
        )
    if not lines or lines[0] != "SEND" or len(lines) < 3:
        return none(lines[0] if lines else "daily.py printed nothing")
    title, link = lines[1], lines[2]
    return {
        "kind": "leetcode",
        "line": f"**Step:** solve [{title}]({link}) by hand, sent again at 17:30 · reply solved",
    }


def design_state() -> list[str]:
    try:
        return list(
            json.loads((Path(STATE) / "goal-step.json").read_text())["designs_done"]
        )
    except (OSError, ValueError, KeyError):
        return []


def next_design() -> dict | None:
    done = set(design_state())
    for d in json.loads(DESIGNS.read_text())["designs"]:
        if d["id"] not in done:
            return d
    return None


def design_step() -> dict:
    d = next_design()
    if d is None:
        return none("all eight designs are done")
    title = d["title"].replace("Design ", "design ", 1)
    return {
        "kind": "design",
        "line": (
            f"**Step:** {title} ([System Design Primer](https://github.com/donnemartin/system-design-primer), "
            f"CC BY 4.0), [solution]({PRIMER.format(d['id'])}) · reply done"
        ),
    }


def read_copy(day: dt.date) -> list[dict] | str:
    """The tracker rows, or the reason there are none to trust."""
    path = Path(STATE) / "career-tracker.json"
    try:
        copy = json.loads(path.read_text())
        stamp = dt.datetime.fromisoformat(copy["copied_at"].replace("Z", "+00:00"))
        rows = copy["rows"]
    except (OSError, ValueError, KeyError, AttributeError):
        return "the tracker copy is missing or unreadable"
    # The brief runs at 08:30, so the copy's age is measured to that time on the step's day.
    now = dt.datetime.combine(day, dt.time(8, 30), tzinfo=dt.timezone.utc)
    if now - stamp > COPY_MAX_AGE:
        return f"the tracker copy is from {stamp.date()}, over 36 hours old"
    return rows


def open_on(row: dict, day: dt.date) -> bool:
    """A row with no deadline, or one that falls on or after the day, is still open."""
    deadline = row.get("deadline")
    return deadline is None or dt.date.fromisoformat(deadline) >= day


def application_step(day: dt.date) -> dict:
    rows = read_copy(day)
    if isinstance(rows, str):
        return none(rows)
    drafts = sorted(
        (r for r in rows if r["status"] == "Evaluated" and r["ready"]),
        key=lambda r: (r["date"], r["n"]),
    )
    if drafts:
        r = drafts[0]
        return {
            "kind": "application",
            "company": r["company"],
            "role": r["role"],
            "line": f"**Step:** send the {r['company']} application, {r['role']}: CV and letter ready · reply send",
        }
    # A posting whose deadline is before the step's day is closed: no referral is asked for it.
    scored = [
        r
        for r in rows
        if r["status"] == "Evaluated"
        and isinstance(r["score"], (int, float))
        and open_on(r, day)
    ]
    if not scored:
        return none("no draft waits and no open company has a score")
    top = sorted(scored, key=lambda r: (-r["score"], r["date"], r["n"]))[0]
    return {
        "kind": "referral",
        "company": top["company"],
        "role": top["role"],
        "line": (
            f"**Step:** ask someone for a referral at {top['company']} ({top['role']}); "
            "draft below, you send it · reply done"
        ),
    }


def pick(day: dt.date) -> dict:
    wd = day.weekday()
    if wd in (0, 2, 4):
        return leetcode_step(day)
    if wd in (1, 3):
        return application_step(day)
    if wd == 5:
        return design_step()
    return none("Sunday has no step")


def done_design(design_id: str | None) -> None:
    d = next_design()
    ids = [x["id"] for x in json.loads(DESIGNS.read_text())["designs"]]
    target = design_id or (d["id"] if d else None)
    if target is None:
        raise SystemExit("all eight designs are already done")
    if target not in ids:
        raise SystemExit(f"unknown design {target}: one of {', '.join(ids)}")
    done = design_state()
    if target not in done:
        done.append(target)
    path = Path(STATE) / "goal-step.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.new")
    tmp.write_text(json.dumps({"designs_done": done}, indent=1) + "\n")
    os.replace(tmp, path)
    print(f"recorded: {target}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd")
    pk = sub.add_parser("pick")
    pk.add_argument("--date", default="")
    dd = sub.add_parser("done-design")
    dd.add_argument("id", nargs="?")
    args = p.parse_args()
    if args.cmd == "done-design":
        done_design(args.id)
        return
    day = (
        dt.date.fromisoformat(getattr(args, "date", ""))
        if getattr(args, "date", "")
        else today()
    )
    print(json.dumps(pick(day), ensure_ascii=False))


if __name__ == "__main__":
    main()
