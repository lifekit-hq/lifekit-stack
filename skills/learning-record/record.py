#!/usr/bin/env python3
"""learnclaw's one write path into the vault: the artefact record on the
learning page (decision 0010 in the vault: the artefact is the unit of record,
projections are computed at read).

    record.py status            the record and its projections (last artefact,
                                days since, checkpoints met, due or missed, what
                                each in-progress row still lacks), computed now
    record.py append --topic T --artefact A [--reading R] [--applied X]
                     [--post P] [--grilled G] [--status S] [--date D]
                                one new row at the end of the table
    record.py progress --topic T --to in-progress|solid|none --why W
                                a progress-state update that follows the plan:
                                the topic's dated line on the page's In-progress
                                or Solid list
    record.py goal --id C6 [--text T] [--before C1] [--drop] --approved W
                                an owner-approved change to a LearnHarness
                                session goal: add or reword the goal's line
                                under its track, move it before another goal
                                of that track, or drop it
    record.py track --id D (--name N | --drop) --approved W
                                an owner-approved track change: add or rename
                                the track's heading, or drop a track with no
                                goals left

`goal` and `track` write a scope change, which is the owner's: learnclaw runs
them only on the owner's yes, and --approved carries the owner's words. They
stay in the caller's session record, not on the page: the vault keeps no quoted
ruling in a page body (vault README, "current knowledge only"; git holds the
history). A goal's line is the one sentence the owner pastes into LearnHarness
as a session goal, so the line gets no date or note either.

The table is append-only: a row is never rewritten, a correction is a new row.
`append` refuses a cell with a pipe or a line break, a status other than
"in progress", "done" or "dropped", and "done" while applied, post or grilled
is still missing (the page: a row without all three is in progress). It bumps
the page's updatedAt, then lints the page with the vault's own
`bin/lint.sh --changed --tsv`; a high or medium finding on the page puts the
page back exactly as it was and exits 1. It never commits: the vault's sync
timer does (vault README, "never commit manually").

Writers are serialised: every write (`append`, `progress`, `goal`, `track`)
holds an exclusive flock on the page's directory from the read to the lint, so
two writers (learnclaw's daily.py in the gateway, learn-mcp in its own
container, both on the same vault mount) cannot interleave and lose a row. The lock is on the directory itself, so it
leaves no lock file in the vault for the vault lint to flag. The page has that
directory to itself (domains/learning/): it is the one vault path the gateway
and learn-mcp mount read-write (issue 918), so no other page is writable there.

Env: LEARNING_VAULT (default ~/memory), LEARNING_PAGE (default
domains/learning/learning.md, relative to the vault), LEARNING_TODAY (YYYY-MM-DD,
tests only; default the local date).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

HEADING = "## Artefact record"
COLUMNS = (
    "date",
    "topic",
    "artefact",
    "reading",
    "applied",
    "post",
    "grilled",
    "status",
)
STATUSES = ("in progress", "done", "dropped")
PROOF = ("applied", "post", "grilled")
# The daily LeetCode problems (skills/leetcode-daily) share this table, one
# `leetcode: <slug>` row per step. A problem is not an artefact: done needs only
# the grilled cell (pattern and complexity, in the owner's words), and status
# leaves these rows out of the artefact projections.
PROBLEM_PREFIX = "leetcode: "
DATE = re.compile(r"^(due )?(\d{4}-\d{2}-\d{2})$")
# The two progress lists `progress` writes: --to value -> (heading prefix, name).
LISTS = {
    "in-progress": ("## In-progress", "In-progress"),
    "solid": ("## Solid", "Solid"),
}
# The page, relative to the vault, in its own directory (the read-write mount).
DEFAULT_PAGE = "domains/learning/learning.md"
# The ordered session goals `goal` and `track` write: under this section, one
# bold "**Track C - name**" heading per track, its goals the "- C1: ..." lines
# straight under it. A goal's letter is its track; the list's order is the order
# the evening pick walks it.
GOALS = "## LearnHarness session goals"
TRACK = re.compile(r"^\*\*Track ([A-Z]) - (.+)\*\*$")
GOAL_ID = re.compile(r"^([A-Z])\d+$")


def fail(msg: str, code: int = 2) -> None:
    print(f"record: {msg}", file=sys.stderr)
    sys.exit(code)


def today() -> dt.date:
    forced = os.environ.get("LEARNING_TODAY")
    return dt.date.fromisoformat(forced) if forced else dt.date.today()


def page_path() -> tuple[Path, Path]:
    vault = Path(os.environ.get("LEARNING_VAULT") or Path.home() / "memory")
    page = vault / os.environ.get("LEARNING_PAGE", DEFAULT_PAGE)
    if not page.is_file():
        fail(f"no learning page at {page}")
    return vault, page


def table_span(lines: list[str]) -> tuple[int, int]:
    """[start, end) of the record table's lines: header, separator, rows."""
    try:
        head = next(i for i, ln in enumerate(lines) if ln.startswith(HEADING))
    except StopIteration:
        fail(f"no '{HEADING}' section on the page")
    start = next(
        (i for i in range(head + 1, len(lines)) if lines[i].startswith("|")), None
    )
    if start is None or any(ln.startswith("## ") for ln in lines[head + 1 : start]):
        fail("the artefact record section has no table")
    end = start
    while end < len(lines) and lines[end].startswith("|"):
        end += 1
    if end - start < 2 or len(cells(lines[start])) != len(COLUMNS):
        fail(f"the record table is not the {len(COLUMNS)}-column table this tool knows")
    return start, end


def cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def missing(value: str) -> bool:
    return value in ("", "-") or value.endswith("(planned)")


def rows(lines: list[str]) -> list[dict[str, str]]:
    start, end = table_span(lines)
    out = []
    for ln in lines[start + 2 : end]:
        c = cells(ln)
        if len(c) == len(COLUMNS):
            out.append(dict(zip(COLUMNS, c, strict=True)))
    return out


def parse_date(value: str) -> tuple[bool, dt.date] | None:
    """(is a 'due' checkpoint, the date), or None when it is not a real date."""
    m = DATE.match(value)
    if not m:
        return None
    try:
        return bool(m.group(1)), dt.date.fromisoformat(m.group(2))
    except ValueError:
        return None


def status(lines: list[str], now: dt.date) -> str:
    all_rows = rows(lines)
    record = [r for r in all_rows if not r["topic"].startswith(PROBLEM_PREFIX)]
    out = [f"artefact record: {len(record)} row(s), today {now}"]
    problems = {}
    for r in all_rows:
        if r["topic"].startswith(PROBLEM_PREFIX):
            problems[r["topic"]] = r["status"]
    if problems:
        tally = [list(problems.values()).count(s) for s in STATUSES]
        out.append(
            f"daily problems: {tally[1]} done, {tally[2]} skipped, {tally[0]} open "
            "(leetcode-daily status has the detail)"
        )
    parsed = []
    for r in record:
        d = parse_date(r["date"])
        if d is None:
            out.append(f"unparseable date on row: {r['date']!r} ({r['topic']})")
        else:
            parsed.append((d[0], d[1], r))
    dated = [(d, r) for due, d, r in parsed if not due]
    if dated:
        last, row = max(dated, key=lambda d: d[0])
        out.append(
            f"last artefact row: {last} ({row['topic']}), {(now - last).days} days ago"
        )
    else:
        out.append("last artefact row: none yet")
    # A topic's latest row is its state: the table is append-only, so a
    # correction or a step forward is always the later row.
    latest = {r["topic"]: r for r in record}
    for is_due, due, r in parsed:
        if is_due and latest[r["topic"]]["status"] == "in progress":
            made = [
                d
                for was_due, d, a in parsed
                if not was_due
                and a["topic"] == r["topic"]
                and not missing(a["artefact"])
                and d <= due
            ]
            days = (now - due).days
            if made:
                when = f"met {min(made)}"
            else:
                when = f"missed by {days} days" if days > 0 else f"due in {-days} days"
            out.append(f"checkpoint {due} ({r['topic']}): {when}")
    for topic, r in latest.items():
        if r["status"] == "in progress":
            lacks = [k for k in PROOF if missing(r[k])]
            out.append(
                f"in progress: {topic} - lacks {', '.join(lacks) or 'nothing (mark done)'}"
            )
    for state in ("done", "dropped"):
        topics = sorted(t for t, r in latest.items() if r["status"] == state)
        out.append(
            f"{state}: {len(topics)} topic(s){': ' + ', '.join(topics) if topics else ''}"
        )
    return "\n".join(out)


def new_row(args: argparse.Namespace, now: dt.date) -> str:
    row = {
        "date": args.date or now.isoformat(),
        "topic": args.topic,
        "artefact": args.artefact,
        "reading": args.reading,
        "applied": args.applied,
        "post": args.post,
        "grilled": args.grilled,
        "status": args.status,
    }
    for key, value in row.items():
        value = value.strip()
        if "|" in value or "\n" in value or "\r" in value:
            fail(f"{key}: a cell cannot hold a pipe or a line break")
        row[key] = value or "-"
    if parse_date(row["date"]) is None:
        fail(
            "date: YYYY-MM-DD (a real calendar date), or 'due YYYY-MM-DD' for a planned artefact"
        )
    for key in ("topic", "artefact"):
        if missing(row[key]):
            fail(f"{key} is required")
    if row["status"] not in STATUSES:
        fail(f"status: one of {', '.join(STATUSES)}")
    proof = ("grilled",) if row["topic"].startswith(PROBLEM_PREFIX) else PROOF
    lacks = [k for k in proof if missing(row[k])]
    if row["status"] == "done" and lacks:
        fail(f"status done needs {', '.join(lacks)} too; record it as in progress")
    return "| " + " | ".join(row[k] for k in COLUMNS) + " |"


def lint_findings(vault: Path, page: Path) -> list[str]:
    rel = page.relative_to(vault).as_posix()
    r = subprocess.run(
        ["sh", "bin/lint.sh", "--changed", "--tsv"],
        cwd=vault,
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode not in (
        0,
        1,
    ):  # 1 is "findings"; anything else is a lint that did not run
        return [f"lint exited {r.returncode}: {r.stderr.strip()[:300]}"]
    return [
        ln
        for ln in r.stdout.splitlines()
        if (f := ln.split("\t"))
        and len(f) >= 3
        and f[0] in ("high", "medium")
        and f[2] == rel
    ]


@contextlib.contextmanager
def page_lock(page: Path):
    """Hold an exclusive flock on the page's directory until the block ends.

    flock is per open file description on the inode, so every container that
    bind-mounts the vault shares it. The kernel drops it if the holder dies.
    """
    fd = os.open(page.parent, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def append(args: argparse.Namespace) -> None:
    vault, page = page_path()
    if not (vault / "bin/lint.sh").is_file():
        fail(f"no vault lint at {vault / 'bin/lint.sh'}; nothing written")
    with page_lock(page):
        _append_locked(args, vault, page)


def _append_locked(args: argparse.Namespace, vault: Path, page: Path) -> None:
    now = today()
    original = page.read_text()
    lines = original.splitlines()
    row = new_row(args, now)
    _, end = table_span(lines)
    lines.insert(end, row)
    text = bump("\n".join(lines) + "\n", now)
    write_linted(vault, page, original, text, "row")
    print(f"recorded: {row}")


def write_linted(vault: Path, page: Path, original: str, text: str, what: str) -> None:
    """Write the page, lint it, and put it back byte for byte on a finding (exit 1)."""
    tmp = page.with_name(f".{page.name}.record.tmp")
    tmp.write_text(text)
    tmp.replace(page)
    findings = lint_findings(vault, page)
    if findings:
        page.write_text(original)
        print(
            f"record: the vault lint refused the {what}; the page is back as it was",
            file=sys.stderr,
        )
        print("\n".join(findings), file=sys.stderr)
        sys.exit(1)


def bump(text: str, now: dt.date) -> str:
    text, bumped = re.subn(
        r"^updatedAt: .*$", f"updatedAt: {now.isoformat()}", text, count=1, flags=re.M
    )
    if not bumped:
        fail("the page has no updatedAt to bump; nothing written")
    return text


def one_line(key: str, value: str) -> str:
    value = value.strip()
    if not value:
        fail(f"{key} is required")
    if "\n" in value or "\r" in value:
        fail(f"{key}: one line, no line break")
    return value


def section_span(lines: list[str], heading: str) -> tuple[int, int]:
    """[start, end) of a section: its heading line up to the next '## ' heading."""
    head = next((i for i, ln in enumerate(lines) if ln.startswith(heading)), None)
    if head is None:
        fail(f"no '{heading}' section on the page; nothing written")
    end = next(
        (i for i in range(head + 1, len(lines)) if lines[i].startswith("## ")),
        len(lines),
    )
    return head, end


def place(lines: list[str], to: str, topic: str, line: str) -> list[str]:
    """The page's lines with the topic's line on the `to` list only (none: on neither)."""
    mark = f"- {topic}"

    def ours(ln: str) -> bool:
        rest = ln.rstrip()[len(mark) :]
        return ln.startswith(mark) and (
            rest == "" or rest[0] == ":" or rest[:2] == " ("
        )

    spans = {k: section_span(lines, h) for k, (h, _) in LISTS.items()}
    a, b = spans.get(to, (0, 0))
    keep = {i for i in range(a + 1, b) if ours(lines[i])}
    drop = {
        i
        for start, end in spans.values()
        for i in range(start + 1, end)
        if ours(lines[i]) and i not in keep
    }
    out = [ln for i, ln in enumerate(lines) if i not in drop]
    if to == "none" or keep:
        return out
    a, b = section_span(out, LISTS[to][0])
    while b > a + 1 and not out[b - 1].strip():
        b -= 1
    return out[:b] + [line] + out[b:]


Change = Callable[[list[str]], tuple[list[str], str, str]]


def rewrite(what: str, change: Change) -> None:
    """Run change(lines) -> (new lines, applied line, unchanged line) on the page
    under the page lock; write and lint only when the lines differ."""
    vault, page = page_path()
    if not (vault / "bin/lint.sh").is_file():
        fail(f"no vault lint at {vault / 'bin/lint.sh'}; nothing written")
    now = today()
    with page_lock(page):
        original = page.read_text()
        lines = original.splitlines()
        new, applied, unchanged = change(lines)
        if new == lines:
            print(unchanged)
            return
        write_linted(vault, page, original, bump("\n".join(new) + "\n", now), what)
        print(applied)


def progress(args: argparse.Namespace) -> None:
    topic = one_line("topic", args.topic)
    why = one_line("why", args.why)
    if ":" in topic or "|" in topic:
        fail(
            "topic: no ':' or '|' (a LeetCode problem is a record row, not a progress topic)"
        )
    line = f"- {topic}: {why} ({today().isoformat()})"
    applied = (
        f"applied: {line}"
        if args.to != "none"
        else f"applied: '{topic}' off both lists"
    )
    unchanged = f"unchanged: '{topic}' is already where --to {args.to} puts it"
    rewrite(
        "edit", lambda lines: (place(lines, args.to, topic, line), applied, unchanged)
    )


def track_blocks(lines: list[str]) -> tuple[dict[str, tuple[int, int]], int, int]:
    """The session-goals section's [start, end), and each track letter's
    [heading, end): its heading line and the goal lines straight under it."""
    a, b = section_span(lines, GOALS)
    blocks: dict[str, tuple[int, int]] = {}
    for i in range(a + 1, b):
        m = TRACK.match(lines[i].rstrip())
        if not m:
            continue
        if m.group(1) in blocks:
            fail(f"two Track {m.group(1)} headings on the page; nothing written")
        end = i + 1
        while end < b and lines[end].startswith("- "):
            end += 1
        blocks[m.group(1)] = (i, end)
    return blocks, a, b


def goal(args: argparse.Namespace) -> None:
    gid = args.id.strip()
    if not GOAL_ID.match(gid):
        fail("id: the track's letter and a number, such as C6")
    letter = gid[0]
    one_line("approved", args.approved)
    text = None if args.text is None else one_line("text", args.text)
    if text is not None and text.startswith(f"{gid}:"):
        fail("text: the goal itself, without its id")
    before = None if args.before is None else args.before.strip()
    if args.drop and (text is not None or before is not None):
        fail("--drop takes no --text or --before")
    if not args.drop and text is None and before is None:
        fail("nothing to change: give --text, --before or --drop")
    if before is not None and (not GOAL_ID.match(before) or before[0] != letter):
        fail(f"before: a goal of Track {letter}, such as {letter}1")
    if before == gid:
        fail(f"before: a goal other than {gid}")

    def change(lines: list[str]) -> tuple[list[str], str, str]:
        blocks, _, _ = track_blocks(lines)
        if letter not in blocks:
            fail(
                f"no Track {letter} on the page (add it with `track`); nothing written"
            )
        h, e = blocks[letter]
        block = lines[h + 1 : e]
        at = next(
            (k for k, ln in enumerate(block) if ln.startswith(f"- {gid}: ")), None
        )
        if args.drop:
            if at is None:
                fail(f"no goal {gid} on Track {letter}; nothing written")
            del block[at]
            applied = f"applied: {gid} off Track {letter}"
        else:
            if at is None and text is None:
                fail(f"no goal {gid} on Track {letter} to move (--text adds it)")
            line = f"- {gid}: {text}" if text is not None else block[at]
            pos = len(block) if at is None else at
            if at is not None:
                del block[at]
            if before is not None:
                pos = next(
                    (k for k, ln in enumerate(block) if ln.startswith(f"- {before}: ")),
                    None,
                )
                if pos is None:
                    fail(f"before: no goal {before} on Track {letter}; nothing written")
            block.insert(pos, line)
            applied = f"applied: {line}"
        unchanged = f"unchanged: {gid} already reads so, in that place"
        return lines[: h + 1] + block + lines[e:], applied, unchanged

    rewrite("goal", change)


def track(args: argparse.Namespace) -> None:
    letter = args.id.strip()
    if not re.fullmatch(r"[A-Z]", letter):
        fail("id: one capital letter, such as D")
    one_line("approved", args.approved)
    name = None if args.drop else one_line("name", args.name)
    if name is not None and "*" in name:
        fail("name: no '*' (the heading is bold already)")
    heading = f"**Track {letter} - {name}**"

    def change(lines: list[str]) -> tuple[list[str], str, str]:
        blocks, a, b = track_blocks(lines)
        if args.drop:
            if letter not in blocks:
                fail(f"no Track {letter} on the page; nothing written")
            h, e = blocks[letter]
            if e > h + 1:
                fail(
                    f"Track {letter} still has {e - h - 1} goal(s): drop each with "
                    "`goal --drop` first; nothing written"
                )
            out = lines[:h] + lines[h + 1 :]
            # Keep one blank line between the blocks either side of it.
            if 0 < h < len(out) and not out[h - 1].strip() and not out[h].strip():
                del out[h]
            return out, f"applied: Track {letter} off the page", ""
        if letter in blocks:
            h, _ = blocks[letter]
            out = lines[:h] + [heading] + lines[h + 1 :]
        else:
            last = max((i for i in range(a + 1, b) if lines[i].strip()), default=a)
            out = lines[: last + 1] + ["", heading] + lines[last + 1 :]
        return out, f"applied: {heading}", f"unchanged: Track {letter} is named so"

    rewrite("track", change)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    a = sub.add_parser("append")
    a.add_argument("--date", default="")
    a.add_argument("--topic", required=True)
    a.add_argument("--artefact", required=True)
    a.add_argument("--reading", default="-")
    a.add_argument("--applied", default="-")
    a.add_argument("--post", default="-")
    a.add_argument("--grilled", default="-")
    a.add_argument("--status", default="in progress")
    g = sub.add_parser("progress")
    g.add_argument("--topic", required=True)
    g.add_argument("--to", required=True, choices=[*LISTS, "none"])
    g.add_argument("--why", required=True)
    o = sub.add_parser("goal")
    o.add_argument("--id", required=True)
    o.add_argument("--text")
    o.add_argument("--before")
    o.add_argument("--drop", action="store_true")
    o.add_argument("--approved", required=True)
    t = sub.add_parser("track")
    t.add_argument("--id", required=True)
    tn = t.add_mutually_exclusive_group(required=True)
    tn.add_argument("--name")
    tn.add_argument("--drop", action="store_true")
    t.add_argument("--approved", required=True)
    args = p.parse_args()
    if args.cmd == "status":
        _, page = page_path()
        print(status(page.read_text().splitlines(), today()))
    else:
        {"progress": progress, "goal": goal, "track": track, "append": append}[
            args.cmd
        ](args)


if __name__ == "__main__":
    main()
