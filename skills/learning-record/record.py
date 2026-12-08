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
                                the topic's line on the page's In-progress or
                                Solid list, applied, then recorded as a self
                                decision (rows M20,M2) through the relay
    record.py ask --part focus|backlog|track --change C --why W
                  --checked F [--checked F ...] [--rec apply|keep]
                                a scope change: filed as a call for the owner
                                (class any.direction, row M17); writes nothing

The table is append-only: a row is never rewritten, a correction is a new row.
`append` refuses a cell with a pipe or a line break, a status other than
"in progress", "done" or "dropped", and "done" while applied, post or grilled
is still missing (the page: a row without all three is in progress). It bumps
the page's updatedAt, then lints the page with the vault's own
`bin/lint.sh --changed --tsv`; a high or medium finding on the page puts the
page back exactly as it was and exits 1. It never commits: the vault's sync
timer does (vault README, "never commit manually").

`progress` and `ask` file through the kit-relay `decide` verb (docs/runbook.md,
"Decisions through fleet-policy") over the gateway's relay key: one JSON
envelope on stdin, request id `kit-learn-<day>-<sha256(envelope)[:16]>`, so the
same envelope the same day is a replay. `progress` writes the page first (with
the same lock and lint as `append`); when the relay then fails the page stays
applied and it exits 3: the same command again writes nothing and files the
same envelope. The rows: M19 (the fleet runs the agreed learning plan and never
decides its scope, decision 0018 C17) was retired on 2026-12-01 and
fleet-policy refuses it, naming M20 as its successor.

Writers are serialised: `append` and `progress` hold an exclusive flock on
the page's directory from the read to the lint, so two writers (learnclaw's daily.py in
the gateway, learn-mcp in its own container, both on the same vault mount)
cannot interleave and lose a row. The lock is on the directory itself, so it
leaves no lock file in the vault for the vault lint to flag. The page has that
directory to itself (domains/learning/): it is the one vault path the gateway
and learn-mcp mount read-write (issue 918), so no other page is writable there.

Env: LEARNING_VAULT (default ~/memory), LEARNING_PAGE (default
domains/learning/learning.md, relative to the vault), LEARNING_TODAY (YYYY-MM-DD,
tests only; default the local date), LEARNING_RELAY (the command `decide
<id>` is appended to; default the gateway's relay ssh).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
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
# The scope parts `ask` files a call about; the page is never written for them.
SCOPE = {
    "focus": "focus list",
    "backlog": "backlog",
    "track": "track",
}
RELAY = "ssh -F /run/lifekit/kit-relay/ssh_config relay"
# M20 is fleet-policy's successor for the retired M19 (0018 C17: the fleet runs
# the agreed learning plan); M2 is decide, record, the owner vetoes later.
PROGRESS_ROWS = "M20,M2"
SCOPE_ROWS = "M17"
# The page, relative to the vault, in its own directory (the read-write mount).
DEFAULT_PAGE = "domains/learning/learning.md"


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


def relay(envelope: dict, now: dt.date) -> int:
    """File one envelope through the relay's decide verb; print its verdict line."""
    body = json.dumps(envelope, sort_keys=True, separators=(",", ":"))
    rid = f"kit-learn-{now.strftime('%Y%m%d')}-{hashlib.sha256(body.encode()).hexdigest()[:16]}"
    cmd = shlex.split(os.environ.get("LEARNING_RELAY") or RELAY) + ["decide", rid]
    try:
        r = subprocess.run(
            cmd, input=body, capture_output=True, text=True, timeout=60, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"record: the relay did not run: {e}", file=sys.stderr)
        return 255
    if r.stdout.strip():
        print(r.stdout.strip())
    if r.stderr.strip():
        print(r.stderr.strip(), file=sys.stderr)
    return r.returncode


def progress(args: argparse.Namespace) -> None:
    topic = one_line("topic", args.topic)
    why = one_line("why", args.why)
    if ":" in topic or "|" in topic:
        fail(
            "topic: no ':' or '|' (a LeetCode problem is a record row, not a progress topic)"
        )
    vault, page = page_path()
    if not (vault / "bin/lint.sh").is_file():
        fail(f"no vault lint at {vault / 'bin/lint.sh'}; nothing written")
    now = today()
    line = f"- {topic}: {why} ({now.isoformat()})"
    with page_lock(page):
        original = page.read_text()
        lines = original.splitlines()
        placed = place(lines, args.to, topic, line)
        if placed == lines:
            print(f"unchanged: '{topic}' is already where --to {args.to} puts it")
        else:
            write_linted(
                vault, page, original, bump("\n".join(placed) + "\n", now), "edit"
            )
            print(
                f"applied: {line}"
                if args.to != "none"
                else f"applied: '{topic}' off both lists"
            )
    where = LISTS[args.to][1] if args.to != "none" else "neither In-progress nor Solid"
    rc = relay(
        {
            "kind": "self",
            "rows": PROGRESS_ROWS,
            "subject": f"learning progress: {topic}",
            "question": f"Put '{topic}' on {where}?",
            "answer": "Yes, applied without asking: it follows the agreed plan. "
            "The owner vetoes by saying so; the undo is the next progress update.",
            "record": f"{DEFAULT_PAGE}, {where} (record.py progress): {why}",
        },
        now,
    )
    if rc != 0:
        print(
            "record: applied, but the self decision is not recorded; run the same command again",
            file=sys.stderr,
        )
        sys.exit(3)


def ask(args: argparse.Namespace) -> None:
    part = SCOPE[args.part]
    change = one_line("change", args.change)
    why = one_line("why", args.why)
    checked = [one_line("checked", c) for c in args.checked]
    sys.exit(
        relay(
            {
                "kind": "call",
                "class": "any.direction",
                "rows": SCOPE_ROWS,
                "subject": f"learning {part}: {change}",
                "no_row": f"an ask row: the learning {part} is scope, the owner's under M17 "
                "(0018 C17); M2 and M20 looked at, neither lets the fleet decide scope",
                "checked": checked,
                "options": {
                    "apply": f"Apply: {change}",
                    "keep": f"Keep the {part} as it is",
                },
                "rec": args.rec,
                "title": f"Learning {part}: {change}",
                "reason": why,
            },
            today(),
        )
    )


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
    k = sub.add_parser("ask")
    k.add_argument("--part", required=True, choices=list(SCOPE))
    k.add_argument("--change", required=True)
    k.add_argument("--why", required=True)
    k.add_argument("--checked", required=True, action="append")
    k.add_argument("--rec", default="apply", choices=["apply", "keep"])
    args = p.parse_args()
    if args.cmd == "status":
        _, page = page_path()
        print(status(page.read_text().splitlines(), today()))
    elif args.cmd == "progress":
        progress(args)
    elif args.cmd == "ask":
        ask(args)
    else:
        append(args)


if __name__ == "__main__":
    main()
