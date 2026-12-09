#!/usr/bin/env python3
"""intake-shape - the shape gate between an accepted idea and a build hand-off.

An `accept` (or `adopt`) verdict at the intake door is the input; this is
the step after it, with no model turn:

  open    every accepted intake row dated on or after the cutoff (below) and
          not yet shaping is first answered from the decision matrix
          (system/decision-matrix.md, decision 0017) through `fleet-policy`.
          Filing agreed work is M4; the step is the `github.issue-open` class
          on the owner repo. When the matrix answers it, `fleet-policy decide
          --kind self` records the answer and its rows (self-calls.jsonl and
          p16.jsonl) and the issue is filed at once, `Decision: matrix
          auto-answered` with a `Matrix:` line naming the rows; nothing is held.
          Only one of decision 0017's three reasons holds the row for the
          owner, and `fleet-policy decide --kind call` places that hold with
          the reason it gives: the hard boundary (H2, the report's cost names
          money - M4's one exception), a row conflict (M2 against M4: the item
          repeats one the owner dropped) or no row (no registered project owns
          it, its row gives no done-when, or the P16 table does not answer the
          step). That SHAPING ITEM is a captain-held task shown on the Calls
          page, one per source (the intake key): a repeat adds a count to the
          open item's title, a repeat of a closed item opens a new item that
          references it.
  answer  once the owner's answer is recorded on a held item, the step files ONE
          GitHub issue in the owning repo with a `## Done when` section, the
          owner repo, the class and a record of who ruled, and the `ready`
          label in the same `gh issue create`: the body is checked with
          `check_issue_body` first, so an issue without a done-when is never
          created labelled. An issue a run created before it stopped is found
          by its marker and labelled only once its body, read back, passes the
          same check. The label is set only here. The intake row is marked
          `handed-off` with the issue as `ref`; from then on the issue owns
          the item and the intake index keeps only the reference.

Before a row opens an item (and on every `shaping` item at each answer step), the
step looks in the registered repos for an open or closed issue whose body carries
the row's intake link (its `source`; the step's own `intake-shape:` issues do not
count). When one exists the rows become `handed-off <that issue>`, no call is
opened, and a call opened before the issue existed is closed, never re-held.

`sweep` runs both. Each step is checked first, so a run that stopped half-way
is completed by the next one and nothing is filed twice (an auto-answered row
whose filing failed is decided again next run: one more self-call line).

An intake row gets two trailing cells, `status` and `ref`, that the original
14-column rows lack: `shaping <item id>` while the item waits, then
`handed-off <issue url>`, or `dropped` with the item id when the answer drops it.
An answer that cannot be filed (unreadable, no registered repo, a failed check)
does not end the item: it is reopened under its hold with the reason in its
text and the rows stay `shaping`, so the owner answers the same item again. These marks are the only thing this step writes to the
intake index (rewritten in place under video.py's lock, so the file keeps its
owner and mode); no other store is added. A row still `shaping` whose hub item
is gone (closed and archived before the answer was read) is logged and fails
the run, never re-held.

Only rows dated on or after the cutoff open items, so the ideas accepted before
this step existed are never asked about. The first run records its UTC date in
`.shape-since` in the intake directory; `--since YYYY-MM-DD` sets it.

The owner's answer is free text or a dashboard option (`approve`, `drop`,
`file-<project>`). `approve` (or yes/ok/ship) files the proposed shape; `drop`
(or no/park/reject) files nothing; `file-<project>` files it in that registered
project; an answer that is an option's label reads as that option (`File it as
proposed`, `File nothing`, `File it in <owner/repo>` - case and the repo's owner
prefix ignored); any answer may carry `repo: <owner/name>`, `class:
<dev|ops|finance|life>` and `done when: <text>` lines that override the
proposal. An answer that starts with `matrix:`, or a matrix-settlement record,
is recorded as auto-answered by the decision matrix, any other as the owner's.
When an item was answered more than once (reopened, answered again), the newest
answer counts.

Environment:
  INTAKE_SHAPE_FM_HOME   the firstmate home holding the captain hold (required)
  INTAKE_SHAPE_INTAKE    the intake directory (default /var/lib/lifekit/intake)
  INTAKE_SHAPE_REPOS     space-separated `<project>=<owner/repo>` pairs: the
                         registered projects an issue may be filed in
  INTAKE_SHAPE_GH        the gh command (default `gh`)
  TASKS_AXI              the tasks-axi command (default `tasks-axi`)
  INTAKE_SHAPE_FLEET_POLICY  the fleet-policy command (default `fleet-policy`)

Usage: intake_shape.py [open|answer|sweep] [--since YYYY-MM-DD]

Exit: 0 done or nothing to do; 1 something could not be done (the journal says
what; the next run retries); 2 bad usage or configuration (no firstmate home,
no tasks-axi on TASKS_AXI/PATH or no fleet-policy on INTAKE_SHAPE_FLEET_POLICY/
PATH: one journal line, not one per item).
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

ROUTED_VERDICTS = ("adopt", "accept")
COLUMNS = (
    "date",
    "kind",
    "origin",
    "category",
    "source",
    "title",
    "gist",
    "verdict",
    "reason",
    "project",
    "recheck",
    "next step or why",
    "rubric",
    "report",
)
MARKS = ("status", "ref")
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
CELL_LIMIT = 300
CLASSES = ("dev", "ops", "finance", "life")
READY = "ready"
DONE_WHEN = "## Done when"
APPROVE = ("approve", "approved", "yes", "ok", "ship", "go")
REJECT = ("drop", "dropped", "no", "park", "reject", "rejected")
PLACEHOLDERS = ("", "-", "n/a", "na", "none", "tbd", "todo")
TIMEOUT = 60
REASON_MAX = 900
# The decision matrix (system/decision-matrix.md, decision 0017) through fleet-policy.
STEP_CLASS = "github.issue-open"  # the step answered: file the work as an issue
AGREED_ROW = "M4"  # agreed work needs no ceremony (money is its exception)
ACT_CELLS = ("allow", "allow-and-log")
ACTOR = "intake-shape"
MATRIX_RECORD = "system/decision-matrix.md#M4"
OPTION_MAX = 6
# Money in the report's cost (H2): a clause naming a charge no negation governs.
MONEY = re.compile(
    r"\b(paid (plan|tier|seat|account|version)|subscription|purchase|per (month|year|seat)"
    r"|a month|/mo\b|billing|pricing|license fee|credit card)\b|[$\u20ac\u00a3]\s?\d"
    r"|\b\d+(\.\d+)?\s?(usd|eur|gbp)\b",
    re.I,
)
NO_MONEY = re.compile(
    r"\b(no|not|without|zero|free)\s+((a|an|any|new|extra)\s+)?$", re.I
)


def log(message: str) -> None:
    print(f"intake-shape: {message}", file=sys.stderr)


def one_line(text: str) -> str:
    return " ".join(re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", text).split())


def cell(value: str) -> str:
    """The index's own cell cleaning (skills/video-eval/video.py `_cell`)."""
    v = " ".join(str(value).replace("|", "/").split())
    return v if len(v) <= CELL_LIMIT else v[: CELL_LIMIT - 3] + "..."


def slug(key: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", key.lower()).strip("-")


# ---------------------------------------------------------------- the index


@dataclass
class Row:
    cells: dict[str, str]

    def __getitem__(self, name: str) -> str:
        return self.cells.get(name, "")

    @property
    def key(self) -> str:
        """The item's fingerprint: its report's key, from the `report` cell
        (`reports/<key>.<stamp>.md`), else the source URL."""
        name = Path(self["report"]).name
        m = re.match(r"^(?P<key>[A-Za-z0-9_-]+)\.v[0-9]+\.md$", name)
        return m["key"] if m else self["source"]


def parse_row(line: str) -> Row | None:
    if not line.startswith("| ") or line.startswith("| date |"):
        return None
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    if set(cells) == {"---"} or len(cells) not in (len(COLUMNS), len(COLUMNS) + 2):
        return None
    return Row(dict(zip(COLUMNS + MARKS, cells)))


def read_rows(intake: Path) -> list[Row]:
    """The index's rows; no index yet is no rows, an unreadable one raises."""
    try:
        text = (intake / "index.md").read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    return [r for r in map(parse_row, text.splitlines()) if r]


@contextlib.contextmanager
def index_lock(intake: Path):
    with open(intake / ".index.lock", "a") as f:
        with contextlib.suppress(OSError):
            os.chmod(f.fileno(), 0o600)
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def render_row(row: Row) -> str:
    names = COLUMNS + MARKS if (row["status"] or row["ref"]) else COLUMNS
    return "| " + " | ".join(cell(row[n]) for n in names) + " |"


def mark_rows(intake: Path, updates: dict[tuple[str, str], tuple[str, str]]) -> None:
    """Set (status, ref) on the rows named by (source, rubric), rewriting the
    file in place under the index lock video.py appends under, so its owner and
    mode (the gateway's appends keep working) survive."""
    with index_lock(intake), open(intake / "index.md", "r+", encoding="utf-8") as f:
        out = []
        for line in f.read().splitlines():
            row = parse_row(line)
            hit = row and updates.get((row["source"], row["rubric"]))
            if row and hit:
                row.cells["status"], row.cells["ref"] = hit
                line = render_row(row)
            out.append(line)
        f.seek(0)
        f.write("\n".join(out) + "\n")
        f.truncate()


# ---------------------------------------------------------------- the hub


class Hub:
    """The firstmate home's captain-hold primitive, the one the Calls page
    shows. Every call is a subprocess so the home's own gates apply."""

    def __init__(self, home: str):
        self.home = home
        self.hold_cmd = str(Path(home) / "bin" / "fm-captain-hold.sh")
        self.tasks = shlex.split(os.environ.get("TASKS_AXI", "tasks-axi"))

    def run(self, argv: list[str]) -> subprocess.CompletedProcess:
        return subprocess.run(
            argv,
            cwd=self.home,
            env={**os.environ, "FM_HOME": self.home},
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            check=False,
        )

    def state(self, item: str) -> str:
        """open (held for the captain), closed, or absent."""
        res = self.run([self.hold_cmd, "open", item, "--distinguish-absent"])
        states = {0: "open", 1: "closed", 3: "absent"}
        if res.returncode not in states:
            raise RuntimeError(
                f"fm-captain-hold open {item} exit {res.returncode}: {one_line(res.stderr)[:200]}"
            )
        return states[res.returncode]

    def hold(self, item: str, title: str | None, reason: str) -> None:
        argv = [self.hold_cmd, "hold", item, "--reason", reason]
        if title:
            argv += ["--title", title]
        res = self.run(argv)
        if res.returncode != 0:
            raise RuntimeError(
                f"fm-captain-hold hold {item} exit {res.returncode}: {one_line(res.stderr)[:200]}"
            )

    def reopen(self, item: str, reason: str) -> None:
        """Put a closed item back under its hold with a new reason."""
        res = self.run([*self.tasks, "reopen", item])
        if res.returncode != 0:
            raise RuntimeError(
                f"tasks-axi reopen {item} exit {res.returncode}: {one_line(res.stderr)[:200]}"
            )
        self.hold(item, None, reason)

    def close(self, item: str, why: str) -> None:
        """Close a held item the owner no longer needs to answer, recording why
        in place of the owner's words."""
        with tempfile.TemporaryDirectory() as tmp:
            note = Path(tmp) / "decision.txt"
            note.write_text(why + "\n", encoding="utf-8")
            res = self.run(
                [self.hold_cmd, "answer", item, "--decision-file", str(note)]
            )
        if res.returncode != 0:
            raise RuntimeError(
                f"fm-captain-hold answer {item} exit {res.returncode}: {one_line(res.stderr)[:200]}"
            )

    def retitle(self, item: str, title: str) -> None:
        res = self.run([*self.tasks, "update", item, "--title", title])
        if res.returncode != 0:
            raise RuntimeError(
                f"tasks-axi update {item} exit {res.returncode}: {one_line(res.stderr)[:200]}"
            )

    def decision(self, item: str) -> str | None:
        """The owner's recorded words on a closed item, else None."""
        res = self.run([*self.tasks, "show", item, "--full"])
        if res.returncode != 0:
            raise RuntimeError(
                f"tasks-axi show {item} exit {res.returncode}: {one_line(res.stderr)[:200]}"
            )
        raw = next(
            (
                ln[len("  body: ") :]
                for ln in res.stdout.splitlines()
                if ln.startswith("  body: ")
            ),
            "",
        )
        try:
            body = json.loads(raw)
        except ValueError:
            body = raw
        answers = re.findall(r"^Captain decision:\n(.*?)(?:\n\n|\Z)", body, re.M | re.S)
        return answers[-1].strip() if answers else None


class Policy:
    """fleet-policy, the decision matrix's CLI. `classify` is read-only;
    `decide --kind self` records an answer the matrix gave, `decide --kind
    call` holds the item for the owner with the reason it was not answered."""

    def __init__(self, home: str):
        self.home = home
        self.cmd = shlex.split(
            os.environ.get("INTAKE_SHAPE_FLEET_POLICY", "fleet-policy")
        )

    def run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [*self.cmd, *args],
            cwd=self.home,
            env={**os.environ, "FM_HOME": self.home, "FLEET_POLICY_ACTOR": ACTOR},
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            check=False,
        )

    def need(self, *args: str) -> str:
        res = self.run(*args)
        if res.returncode != 0:
            raise RuntimeError(
                f"fleet-policy {args[0]} {args[1]} exit {res.returncode}: "
                f"{one_line(res.stderr or res.stdout)[:300]}"
            )
        return res.stdout

    def classify(self, subject: str) -> tuple[str, list[str]]:
        """(the P16 cell, its matrix rows) for filing an issue in `subject`."""
        res = self.run("classify", STEP_CLASS, "--subject", subject, "--json")
        try:
            out = json.loads(res.stdout)
            return str(out["cell"]), [str(r) for r in out.get("rows") or []]
        except (ValueError, KeyError, TypeError):
            raise RuntimeError(
                f"fleet-policy classify {STEP_CLASS} exit {res.returncode}: "
                f"{one_line(res.stderr or res.stdout)[:200]}"
            ) from None

    def self_call(
        self,
        item: str,
        subject: str,
        rows: list[str],
        question: str,
        answer: str,
        record: str,
    ) -> None:
        self.need(
            "decide", item, "--kind", "self", "--class", STEP_CLASS,
            "--subject", subject, "--rows", ",".join(rows), "--question", question,
            "--answer", answer, "--record", record, "--actor", ACTOR, "--home", self.home,
        )  # fmt: skip

    def call(self, item: str, title: str, verdict: Verdict, reason: str) -> None:
        argv = [
            "decide", item, "--kind", "call", "--class", "unlisted",
            "--subject", item, "--title", title, "--rec", verdict.rec,
            "--actor", ACTOR, "--home", self.home, "--reason", reason,
        ]  # fmt: skip
        for oid, label in verdict.options:
            argv += ["--option", f"{oid}={label}"]
        for fact in verdict.checked:
            argv += ["--checked", fact]
        if verdict.reason == "boundary":
            argv += ["--boundary", verdict.boundary, "--step", verdict.detail]
        elif verdict.reason == "conflict":
            argv += ["--conflict", verdict.detail]
        else:
            argv += ["--no-row", verdict.detail]
        if verdict.rows:
            argv += ["--rows", ",".join(verdict.rows)]
        self.need(*argv)


# ---------------------------------------------------------------- the item


def projects() -> dict[str, str]:
    """The registered projects an issue may be filed in."""
    out = {}
    for pair in os.environ.get("INTAKE_SHAPE_REPOS", "").split():
        name, _, repo = pair.partition("=")
        if name and re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", repo):
            out[name.lower()] = repo
    return out


def proposed_repo(project: str) -> str:
    """The registered repo the report's Project: names - its whole value or
    its start followed by a character no project name has - else ''."""
    value = project.strip().lower()
    best = ""
    for name in projects():
        if value.startswith(name) and not re.match(
            r"[a-z0-9-]", value[len(name) : len(name) + 1]
        ):
            if len(name) > len(best):
                best = name
    return projects().get(best, "")


def filed_issue(gh: Gh, intake: Path, row: Row) -> str | None:
    """The issue already filed for the row's intake link (its source), looked
    for in the owner repo first and then every registered one, else None."""
    named = named_repo(row, report_text(intake, row))
    return gh.filed([*([named] if named else []), *projects().values()], row["source"])


def report_text(intake: Path, row: Row) -> str:
    """The judge's report for the row, or '' when it is missing or unreadable
    (a report outside the intake directory is never read)."""
    path = (intake / row["report"]).resolve()
    if not row["report"] or not path.is_relative_to(intake.resolve()):
        return ""
    try:
        return path.read_text(encoding="utf-8")[:200_000]
    except (OSError, UnicodeDecodeError):
        return ""


def names_project(project: str) -> bool:
    """Whether the Project cell names a project: its lead (before `(`, `;` or
    `,`) is neither a placeholder nor a goal reference."""
    lead = re.split(r"[(;,]", project, maxsplit=1)[0].strip().lower()
    return lead not in PLACEHOLDERS and not re.match(r"goals?\b", lead)


def named_repo(row: Row, report: str) -> str:
    """The owner repo: the registered project the Project cell names; when the
    cell names no project, the one registered project (by name or owner/name)
    the row's next step and its report name; else '' (an unregistered project,
    none or several)."""
    if names_project(row["project"]):
        return proposed_repo(row["project"])
    text = f"{row['next step or why']}\n{report}".lower()
    hits = {
        repo
        for name, repo in projects().items()
        if re.search(
            rf"(?<![a-z0-9._/-])({re.escape(name)}|{re.escape(repo.lower())})(?![a-z0-9_-])",
            text,
        )
    }
    return hits.pop() if len(hits) == 1 else ""


def cost_money(report: str) -> str:
    """The first clause of the report's `## Cost of adoption` section that
    names money being spent (H2), else ''. A money term is ignored only when a
    negation right before it governs it (`no paid plan`, `without a
    subscription`)."""
    m = re.search(r"^## Cost of adoption[ \t]*\n(.*?)(?=^## |\Z)", report, re.M | re.S)
    for clause in re.split(r"(?<=[.!?])\s+|[;,](?!\d)|\n", m[1] if m else ""):
        if any(
            not NO_MONEY.search(clause[: money.start()])
            for money in MONEY.finditer(clause)
        ):
            return one_line(clause)[:200]
    return ""


@dataclass
class Verdict:
    """What the decision matrix says about filing one accepted row."""

    reason: str  # "answered" | "boundary" | "conflict" | "no-row"
    repo: str
    rows: list[str]
    detail: str = ""  # the step crossing the boundary, the conflict pair, or why no row
    boundary: str = ""
    checked: list[str] = field(default_factory=list)
    options: list[tuple[str, str]] = field(default_factory=list)
    rec: str = ""


def matrix_verdict(
    policy: Policy, intake: Path, row: Row, dropped: str | None
) -> Verdict:
    """Answer one accepted row from the matrix, or name which of decision
    0017's three reasons sends it to the owner."""
    report = report_text(intake, row)
    repo = named_repo(row, report)
    names = sorted(projects())
    checked = [
        f"the intake judge accepted it (verdict {row['verdict']}, rubric {row['rubric']}, "
        f"report {row['report'] or 'none'})",
        f"owner repo {repo or 'not found'}: the Project cell and report checked against "
        f"the registered projects ({', '.join(names) or 'none'})",
    ]
    options = [("approve", "File it as proposed"), ("drop", "File nothing")]
    if not repo:
        options = [
            (f"file-{name}", f"File it in {projects()[name]}")
            for name in names[: OPTION_MAX - 1]
        ] + [("drop", "File nothing")]
        why = (
            f"no registered project owns this accepted intake row; looked at {AGREED_ROW} "
            "(file agreed work), which needs the owner repo, and no row names one"
        )
        return Verdict(
            "no-row", "", [], why, checked=checked, options=options, rec=options[0][0]
        )
    done = one_line(row["next step or why"])
    if done.lower() in PLACEHOLDERS:
        why = (
            f"the accepted intake row gives no done-when; looked at {AGREED_ROW} (file "
            "agreed work), which files a shaped issue and cannot write its acceptance"
        )
        return Verdict(
            "no-row", repo, [], why, checked=checked, options=options, rec="approve"
        )
    money = cost_money(report)
    if money:
        checked.append(f"the report cost section names money: {money}")
        step = f"build accepted intake item {item_name(row)} whose cost names money"
        return Verdict(
            "boundary", repo, [AGREED_ROW], step, "H2", checked, options, "approve"
        )
    if dropped:
        checked.append(f"the same source was dropped before as {dropped}")
        return Verdict(
            "conflict",
            repo,
            ["M2", AGREED_ROW],
            f"M2,{AGREED_ROW}",
            checked=checked,
            options=options,
            rec="drop",
        )
    cell, class_rows = policy.classify(repo)
    if cell not in ACT_CELLS:
        why = (
            f"the P16 table answers {cell} for {STEP_CLASS} on this repo; looked at "
            f"{AGREED_ROW} (file agreed work) and the class rows {','.join(class_rows) or 'none'}"
        )
        checked.append(f"fleet-policy classify {STEP_CLASS} answered {cell}")
        return Verdict(
            "no-row", repo, [], why, checked=checked, options=options, rec="approve"
        )
    rows = [AGREED_ROW, *[r for r in class_rows if r != AGREED_ROW]]
    return Verdict("answered", repo, rows, checked=checked)


def item_name(row: Row) -> str:
    return row.key[:80]


def item_title(row: Row, count: int) -> str:
    seen = f" (seen {count}x)" if count > 1 else ""
    return one_line(f"Shape: {row['title']}{seen}")[:150]


def item_reason(row: Row, previous: str | None, repo: str) -> str:
    repo = repo or "none registered - name one"
    done = one_line(row["next step or why"]) or "none given - name one"
    again = f" Repeat of {previous}, already answered." if previous else ""
    text = (
        f"Intake accepted: {row['title']} ({row['source']}).{again} Proposed shape: "
        f"repo {repo}, class dev, done when: {done}. Options: approve to file it "
        "as proposed (or file-<project> to file it there); drop to file nothing; "
        "or answer with `repo: <owner/name>`, `class: <dev|ops|finance|life>`, "
        "`done when: <text>` lines to change it."
    )
    return one_line(text)[:REASON_MAX]


def item_id(base: str, n: int) -> str:
    return base if n == 1 else f"{base}-{n}"


def next_item(
    hub: Hub, base: str, key: str, marked: list[Row]
) -> tuple[str, str | None, bool]:
    """(the item an arriving accept belongs to, the closed item it repeats,
    whether it must be created). How many items this source has had comes from
    the intake rows already marked for it (the hub archives closed items) or
    the hub's own chain, whichever is longer."""
    seen = len({r["ref"] for r in marked if r.key == key})
    while hub.state(item_id(base, seen + 1)) != "absent":
        seen += 1
    if seen == 0:
        return base, None, True
    last = item_id(base, seen)
    if hub.state(last) == "open":
        return last, None, False
    return item_id(base, seen + 1), last, True


def since_cutoff(intake: Path, override: str | None) -> str:
    """The first date (UTC YYYY-MM-DD) whose accepted rows open a shaping item:
    `--since`, else the date the first run recorded in `.shape-since`."""
    path = intake / ".shape-since"
    if override is None:
        with contextlib.suppress(FileNotFoundError):
            recorded = path.read_text(encoding="utf-8").strip()
            if DATE.fullmatch(recorded):
                return recorded
        override = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    path.write_text(override + "\n", encoding="utf-8")
    return override


def open_items(intake: Path, hub: Hub, since: str, policy: Policy, gh: Gh) -> int:
    """Answer every accepted row dated on or after `since` from the decision
    matrix, filing what it answers and holding the rest for the owner; returns
    the failures. A held item is held before its rows are marked, so a run
    that stopped between the two finds the open item and joins it."""
    failed = 0
    rows = read_rows(intake)
    marked = [r for r in rows if r["status"]]
    groups: dict[str, list[Row]] = {}
    for r in rows:
        if (
            r["verdict"].lower() in ROUTED_VERDICTS
            and not r["status"]
            and DATE.fullmatch(r["date"])
            and r["date"] >= since
        ):
            groups.setdefault(f"shape-{slug(r.key)}", []).append(r)
    marks: dict[tuple[str, str], tuple[str, str]] = {}
    for base, members in groups.items():
        row = members[0]
        try:
            item, repeat, create = next_item(hub, base, row.key, marked)
            seen = len(members) + sum(
                1 for r in marked if r["status"] == "shaping" and r["ref"] == item
            )
            title = item_title(row, seen)
            pending = {
                r["ref"]
                for r in marked
                if r.key == row.key and r["status"] == "shaping"
            }
            if create and any(hub.state(ref) == "closed" for ref in pending):
                log(f"{item}: waits for the answer on an earlier item of {row.key}")
                continue
            existing = filed_issue(gh, intake, row) if create else None
            if existing:
                # Filed elsewhere (by hand or by follow-through) before the
                # step saw the row: link it, open no call, file nothing.
                status = ("handed-off", existing)
                log(f"{item}: {row.key} is already filed as {existing}; no call opened")
            elif not create:
                hub.retitle(item, title)
                status = ("shaping", item)
            else:
                # The newest answer on this source: dropped, or filed as an issue.
                ended = [
                    r
                    for r in marked
                    if r.key == row.key and r["status"] in ("dropped", "handed-off")
                ]
                last = ended[-1] if ended else None
                dropped = last["ref"] if last and last["status"] == "dropped" else None
                verdict = matrix_verdict(policy, intake, row, dropped)
                if verdict.reason == "answered" and last:
                    # Agreed work already filed: the repeat joins its issue.
                    status = ("handed-off", last["ref"])
                    log(f"{item}: repeat of filed work, joins {last['ref']}")
                elif verdict.reason == "answered":
                    status = file_answered(policy, gh, item, row, verdict)
                else:
                    policy.call(
                        item, title, verdict, item_reason(row, repeat, verdict.repo)
                    )
                    log(f"{item}: held for the owner ({verdict.reason}) for {row.key}")
                    status = ("shaping", item)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
            log(f"{base}: {error}")
            failed += 1
            continue
        for m in members:
            marks[(m["source"], m["rubric"])] = status
    if marks:
        mark_rows(intake, marks)
    return failed


def file_answered(
    policy: Policy, gh: Gh, item: str, row: Row, verdict: Verdict
) -> tuple[str, str]:
    """Record the matrix's answer (`decide --kind self`) and file the issue;
    the rows' new (status, ref)."""
    shape = Shape(
        verdict.repo,
        "dev",
        one_line(row["next step or why"]),
        "matrix auto-answered",
        f"{', '.join(verdict.rows)} ({MATRIX_RECORD}; fleet-policy decide --kind self {item})",
    )
    body = issue_body(shape, row, item)
    problems = check_issue_body(body)
    if problems:
        raise RuntimeError(f"auto-answered shape refused: {'; '.join(problems)}")
    policy.self_call(
        item,
        verdict.repo,
        verdict.rows,
        f"file accepted intake item {item_name(row)} ({one_line(row['title'])[:120]}) as a ready issue?",
        f"file it in {verdict.repo}, class dev; matrix rows {','.join(verdict.rows)} answer it",
        f"{MATRIX_RECORD}; intake {row['report'] or row['source']}",
    )
    url = file_issue(gh, shape, row, item)
    log(f"{item}: matrix auto-answered ({','.join(verdict.rows)}), handed off as {url}")
    return ("handed-off", url)


# ---------------------------------------------------------------- the issue


@dataclass
class Shape:
    repo: str
    cls: str
    done_when: str
    ruled: str  # "matrix auto-answered" | "owner ruled"
    matrix: str = ""  # the rows the matrix answered with, when it did


SETTLEMENT = re.compile(
    r"^Captain answered this call through matrix settlement\b", re.I
)
KEYED = re.compile(r"^Captain answered this (call|decision) through\b", re.I)


def keyed_answer(body: str) -> str | None:
    """The `Answer:` line (plus any override lines under it) of a keyed answer
    record (fm-captain-hold `answers`: the dashboard's option id, a chat
    relay), else None for free text."""
    if not KEYED.match(body) or SETTLEMENT.match(body):
        return None
    lines = body.splitlines()
    for i, ln in enumerate(lines):
        m = re.match(r"^\s*Answer\s*:\s*(.*)$", ln, re.I)
        if m:
            return "\n".join([m[1], *_answer_tail(lines[i + 1 :])]).strip()
    return ""


def settlement_answer(body: str) -> str | None:
    """The answer inside a matrix-settlement record (the `matrix:` line, else
    the `Answer:` line plus any override lines under it), else None for a plain
    owner answer."""
    if not SETTLEMENT.match(body):
        return None
    lines = body.splitlines()
    for i, ln in enumerate(lines):
        m = re.match(r"^\s*matrix\s*:\s*(.*)$", ln, re.I)
        if m:
            return "matrix: " + "\n".join([m[1], *_answer_tail(lines[i + 1 :])]).strip()
    for i, ln in enumerate(lines):
        m = re.match(r"^\s*Answer\s*:\s*(.*)$", ln, re.I)
        if m:
            return "\n".join([m[1], *_answer_tail(lines[i + 1 :])]).strip()
    return ""


def _answer_tail(lines: list[str]) -> list[str]:
    out = []
    for ln in lines:
        if re.match(r"^\s*Answer as shown to the captain\s*:", ln, re.I):
            break
        out.append(ln)
    return out


def option_label(body: str) -> str | None:
    """The option an answer that is just an option's label picks (the dashboard
    shows the label, so an answer typed from it reads back as the label): the
    string `approve` or `drop`, a registered repo for `File it in <repo>`, else
    None. Case and a trailing stop are ignored, and so is the repo's owner
    prefix (`file it in lifekit-stack` is `File it in lifekit-hq/lifekit-stack`).
    Only the first line is read; the lines under it are overrides."""
    lines = body.strip().splitlines()
    line = " ".join((lines[0] if lines else "").lower().split()).strip(" .!;,:`'\"")
    if line == "file it as proposed":
        return "approve"
    if line == "file nothing":
        return "drop"
    m = re.fullmatch(r"file it in (\S+)", line)
    if not m:
        return None
    named = m[1].strip("`'\"")
    short = named.rsplit("/", 1)[-1]
    hits = {
        repo
        for name, repo in projects().items()
        if short in (name, repo.lower().rsplit("/", 1)[-1])
    }
    return hits.pop() if len(hits) == 1 else None


def parse_answer(text: str, row: Row, repo: str) -> Shape | str | None:
    """The shape the owner's answer files (`repo` is the row's owner repo
    unless the answer names another); the string `drop` when it files
    nothing; None when the answer cannot be read as either."""
    ruled = "owner ruled"
    body = text.strip()
    keyed = keyed_answer(body)
    if keyed is not None:
        body = keyed
    settled = settlement_answer(body)
    if settled is not None:
        body = (
            settled if settled.lower().startswith("matrix:") else f"matrix: {settled}"
        )
    if body.lower().startswith("matrix:"):
        ruled, body = "matrix auto-answered", body[len("matrix:") :].strip()
    first = re.split(r"[\s,.:;!]+", body.lower(), maxsplit=1)[0]
    cls = "dev"
    done = one_line(row["next step or why"])
    overrides = 0
    chosen = re.fullmatch(r"file-([a-z0-9._-]+)", first)
    if chosen and chosen[1] in projects():
        repo = projects()[chosen[1]]
        first = "approve"
    elif (picked := option_label(body)) is not None:
        if picked in ("approve", "drop"):
            first = picked
        else:
            repo, first = picked, "approve"
    for line in body.splitlines():
        m = re.match(r"^\s*(repo|class|done[ -]when)\s*:\s*(.+?)\s*$", line, re.I)
        if not m:
            continue
        overrides += 1
        field, value = m[1].lower(), m[2]
        if field == "repo":
            repo = value
        elif field == "class":
            cls = value.lower()
        else:
            done = value
    if overrides == 0:
        if first in REJECT:
            return "drop"
        if first not in APPROVE:
            return None
    return Shape(repo, cls, done, ruled)


def issue_body(shape: Shape, row: Row, item: str) -> str:
    return "\n".join(
        [
            f"<!-- intake-shape: {item} -->",
            f"Intake: {row['title']} ({row['source']})",
            "",
            DONE_WHEN,
            "",
            *[
                f"- {p.strip()}"
                for p in re.split(r";\s+", shape.done_when)
                if p.strip()
            ],
            "",
            "## Shape",
            "",
            f"Owner repo: {shape.repo}",
            f"Class: {shape.cls}",
            f"Decision: {shape.ruled}",
            *([f"Matrix: {shape.matrix}"] if shape.matrix else []),
            "",
        ]
    )


def section(body: str, heading: str) -> str:
    m = re.search(
        rf"^{re.escape(heading)}[ \t]*\n(.*?)(?=^## |^(?:Owner repo|Class|Decision|Matrix):|\Z)",
        body,
        re.M | re.S,
    )
    return m[1].strip() if m else ""


def check_issue_body(body: str) -> list[str]:
    """What keeps an issue from the `ready` label; empty means it may have it."""
    problems = []
    done = section(body, DONE_WHEN)
    if not done:
        problems.append(f"no `{DONE_WHEN}` section with content")
    elif all(
        re.sub(r"^[-*\s]+", "", ln).strip().lower() in PLACEHOLDERS
        for ln in done.splitlines()
    ):
        problems.append(f"`{DONE_WHEN}` holds only a placeholder")
    repo = re.search(r"^Owner repo:\s*(\S+)\s*$", body, re.M)
    if not repo or not re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", repo[1]):
        problems.append("no `Owner repo: <owner/name>` line")
    cls = re.search(r"^Class:\s*(\S+)\s*$", body, re.M)
    if not cls or cls[1] not in CLASSES:
        problems.append(f"no `Class:` line naming one of {', '.join(CLASSES)}")
    if not re.search(
        r"^Decision:\s*(matrix auto-answered|owner ruled)\s*$", body, re.M
    ):
        problems.append("no `Decision:` line (matrix auto-answered | owner ruled)")
    return problems


class Gh:
    def __init__(self) -> None:
        self.cmd = shlex.split(os.environ.get("INTAKE_SHAPE_GH", "gh"))

    def run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [*self.cmd, *args],
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            check=False,
        )

    def need(self, *args: str) -> str:
        res = self.run(*args)
        if res.returncode != 0:
            raise RuntimeError(
                f"gh {args[0]} {args[1]} exit {res.returncode}: {one_line(res.stderr)[:200]}"
            )
        return res.stdout

    def find(self, repo: str, item: str) -> str | None:
        out = self.need(
            "issue", "list", "--repo", repo, "--state", "all", "--search",
            f'"intake-shape: {item}" in:body', "--json", "url,body",
        )  # fmt: skip
        for found in json.loads(out or "[]"):
            if f"<!-- intake-shape: {item} -->" in found.get("body", ""):
                return found["url"]
        return None

    def filed(self, repos: list[str], link: str) -> str | None:
        """An open or closed issue in one of `repos` whose body carries the
        intake `link`, else None. The step's own issues (they carry its marker)
        are not matched: they are the item chain's, joined by next_item."""
        if not re.match(r"https?://\S+$", link):
            return None
        mention = re.compile(re.escape(link) + r"(?![\w%/-])")
        for repo in dict.fromkeys(repos):
            out = self.need(
                "issue", "list", "--repo", repo, "--state", "all", "--search",
                f'"{link}" in:body', "--json", "url,body",
            )  # fmt: skip
            for found in json.loads(out or "[]"):
                body = found.get("body") or ""
                if "<!-- intake-shape:" not in body and mention.search(body):
                    return found["url"]
        return None

    def create(self, repo: str, title: str, body: str, label: str | None = None) -> str:
        if label:
            self.ensure_label(repo)
        out = self.need(
            "issue", "create", "--repo", repo, "--title", title, "--body", body,
            *(["--label", label] if label else []),
        )  # fmt: skip
        url = out.strip().splitlines()[-1] if out.strip() else ""
        if not re.fullmatch(r"https://\S+/issues/\d+", url):
            raise RuntimeError(f"gh issue create printed no issue url: {out[:120]!r}")
        return url

    def body(self, url: str) -> str:
        out = self.need("issue", "view", url, "--json", "body")
        return json.loads(out)["body"]

    def ensure_label(self, repo: str) -> None:
        """Make sure the repo has the `ready` label; a refusal here surfaces as
        the create or edit that names it failing."""
        self.run(
            "label", "create", READY, "--repo", repo, "--force",
            "--description", "Shaped: done-when, owner repo and class are on the issue",
        )  # fmt: skip

    def label(self, url: str) -> None:
        self.ensure_label(
            re.sub(r"/issues/\d+$", "", url.split("https://github.com/", 1)[-1])
        )
        self.need("issue", "edit", url, "--add-label", READY)


def set_ready(gh: Gh, url: str) -> list[str]:
    """Label an issue that already exists `ready` after its own body, read
    back, passes check_issue_body; returns the refusals."""
    problems = check_issue_body(gh.body(url))
    if not problems:
        gh.label(url)
    return problems


def file_issue(gh: Gh, shape: Shape, row: Row, item: str) -> str:
    """The item's issue labelled `ready`; raises when the label is refused.
    A new issue is created with the label in the same act as its done-when,
    and only when the body passes check_issue_body, so no issue is ever
    labelled without one. An issue a stopped run created (found by its marker)
    is labelled through set_ready."""
    url = gh.find(shape.repo, item)
    if url is None:
        body = issue_body(shape, row, item)
        problems = check_issue_body(body)
        if problems:
            raise RuntimeError(
                f"not filed, the label would be refused: {'; '.join(problems)}"
            )
        return gh.create(shape.repo, one_line(row["title"])[:120], body, READY)
    problems = set_ready(gh, url)
    if problems:
        raise RuntimeError(f"{url} refused the label: {'; '.join(problems)}")
    return url


def ask_again(hub: Hub, item: str, row: Row, repo: str, why: str) -> None:
    """An answer that files nothing does not end the item: the same item goes
    back under its hold, its text saying why, and the rows stay `shaping`. A
    reopened item is no longer closed, so the next run does not read the
    refused answer again; the owner's next answer is a new one."""
    reason = one_line(f"Not filed: {why}. Answer this item again. ")
    hub.reopen(item, (reason + item_reason(row, None, repo))[:REASON_MAX])
    log(f"{item}: not filed ({why}); item reopened for a new answer")


def answer_items(intake: Path, hub: Hub, gh: Gh) -> int:
    """File the issue for every shaping item the owner has answered; an item
    whose intake link already has an issue is linked to it and closed instead."""
    failed = 0
    items: dict[str, list[Row]] = {}
    for r in read_rows(intake):
        if r["status"] == "shaping":
            items.setdefault(r["ref"], []).append(r)
    for item, members in sorted(items.items()):
        row = members[0]
        keys = [(m["source"], m["rubric"]) for m in members]
        try:
            state = hub.state(item)
            existing = filed_issue(gh, intake, row)
            if existing:
                # An issue for this link exists (filed after the call opened):
                # the call is closed, never re-held, and the rows join it.
                if state == "open":
                    hub.close(
                        item, f"Already filed as {existing}; nothing left to answer."
                    )
                mark_rows(intake, dict.fromkeys(keys, ("handed-off", existing)))
                log(
                    f"{item}: {row.key} is already filed as {existing}; linked, call closed"
                )
                continue
            if state == "absent":
                log(f"{item}: shaping row without its hub item, answer lost")
                failed += 1
            if state != "closed":
                continue
            repo = named_repo(row, report_text(intake, row))
            text = hub.decision(item)
            if text is None:
                ask_again(
                    hub, item, row, repo, "the item closed without a recorded answer"
                )
                failed += 1
                continue
            shape = parse_answer(text, row, repo)
            if shape == "drop":
                mark_rows(intake, dict.fromkeys(keys, ("dropped", item)))
                log(f"{item}: dropped by the answer")
                continue
            if shape is None:
                ask_again(
                    hub,
                    item,
                    row,
                    repo,
                    "the answer reads as neither approve, drop nor a shape",
                )
                failed += 1
                continue
            body = issue_body(shape, row, item)
            problems = check_issue_body(body)
            if shape.repo not in projects().values():
                problems.append(
                    f"{shape.repo or 'no repo'} is not a registered project"
                )
            if problems:
                ask_again(hub, item, row, repo, "; ".join(problems))
                failed += 1
                continue
            url = file_issue(gh, shape, row, item)
            mark_rows(intake, dict.fromkeys(keys, ("handed-off", url)))
            log(f"{item}: handed off as {url}")
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
            log(f"{item}: {error}")
            failed += 1
    return failed


# ---------------------------------------------------------------- the run


def main(argv: list[str]) -> int:
    args, since = argv[1:], None
    if "--since" in args:
        i = args.index("--since")
        since = args[i + 1] if i + 1 < len(args) else ""
        del args[i : i + 2]
        if not DATE.fullmatch(since):
            print("usage: --since YYYY-MM-DD", file=sys.stderr)
            return 2
    command = args[0] if args else "sweep"
    if command not in ("open", "answer", "sweep") or len(args) > 1:
        print(
            "usage: intake_shape.py [open|answer|sweep] [--since YYYY-MM-DD]",
            file=sys.stderr,
        )
        return 2
    home = os.environ.get("INTAKE_SHAPE_FM_HOME", "")
    if not home or not (Path(home) / "bin" / "fm-captain-hold.sh").is_file():
        log("INTAKE_SHAPE_FM_HOME does not name a firstmate home")
        return 2
    hub = Hub(home)
    if not hub.tasks or not shutil.which(hub.tasks[0]):
        log("tasks-axi not found: set TASKS_AXI or put it on PATH (reinstall the unit)")
        return 2
    policy = Policy(home)
    if command in ("open", "sweep") and (
        not policy.cmd or not shutil.which(policy.cmd[0])
    ):
        log(
            "fleet-policy not found: set INTAKE_SHAPE_FLEET_POLICY or put it on PATH "
            "(reinstall the unit)"
        )
        return 2
    intake = Path(os.environ.get("INTAKE_SHAPE_INTAKE", "/var/lib/lifekit/intake"))
    failed = 0
    if command in ("open", "sweep"):
        try:
            failed += open_items(intake, hub, since_cutoff(intake, since), policy, Gh())
        except OSError as error:
            log(f"{intake}: {error}")
            failed += 1
    if command in ("answer", "sweep"):
        try:
            failed += answer_items(intake, hub, Gh())
        except OSError as error:
            log(f"{intake}: {error}")
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
