#!/usr/bin/env python3
"""tracker-copy.py <data root> <out file> - Kit's read-only copy of career-ops' application tracker.

Reads {data root}/data/applications.md and writes, atomically, the rows' company, role, date,
score, status, whether the owner's draft is marked ready and the posting deadline, never a note,
link or report: the morning brief's goal step (skills/lens-replies/goal_step.py) names an
application from it.

A row is ready when its Notes cell holds "ready to send", which the owner or the crew marks
with career-ops' own `set-status.mjs <#> Evaluated --note "ready to send: ..."`. A row's deadline
is the date its Notes cell gives as "deadline YYYY-MM-DD" (null when none): the referral step
skips a company whose deadline has passed. The data root
comes from host config (the installer's CAREER_OPS_DATA_ROOT), never from this repository.
Stdlib only.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

READY = "ready to send"
SCORE = re.compile(r"^(\d+(?:\.\d+)?)\s*/\s*5$")
DEADLINE = re.compile(r"deadline (\d{4}-\d{2}-\d{2})")


def cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def deadline(notes: str) -> str | None:
    m = DEADLINE.search(notes)
    if not m:
        return None
    try:
        return dt.date.fromisoformat(m.group(1)).isoformat()
    except ValueError:
        return None


def parse(text: str) -> list[dict]:
    rows = []
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        c = cells(line)
        if len(c) < 9 or not c[0].isdigit():
            continue
        m = SCORE.match(c[4])
        rows.append(
            {
                "n": int(c[0]),
                "date": c[1],
                "company": c[2],
                "role": c[3],
                "score": float(m.group(1)) if m else None,
                "status": c[5],
                "ready": READY in c[8].lower(),
                "deadline": deadline(c[8]),
            }
        )
    return rows


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__.split("\n\n")[0], file=sys.stderr)
        return 2
    src = Path(sys.argv[1]) / "data" / "applications.md"
    rows = parse(src.read_text(encoding="utf-8"))
    if not rows:
        print(
            f"{src} holds no tracker row: the copy is kept as it was", file=sys.stderr
        )
        return 1
    out = Path(sys.argv[2])
    out.parent.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    tmp = out.with_suffix(".json.new")
    tmp.write_text(json.dumps({"copied_at": stamp, "rows": rows}, indent=1) + "\n")
    os.chmod(tmp, 0o640)
    os.replace(tmp, out)
    print(f"copied {len(rows)} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
