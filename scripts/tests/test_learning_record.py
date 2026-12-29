"""learnclaw's learning-record skill (docs/runbook.md, "learnclaw (the learning
loop)"). Its workspace contract is scripts/agents/reconcile.py's, tested in
test_agents_reconcile.py.

The vault is a temporary git repo holding a learning page shaped like the real
one and a stub bin/lint.sh that speaks the real lint's --changed --tsv output:
it reports a [[link]] to a page that does not exist, the one rule a row can
trip. The live vault's own lint was run against record.py by hand (PR
Validation).
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import skill_install

REPO = Path(__file__).resolve().parents[2]
RECORD = REPO / "skills/learning-record/record.py"

PAGE = """\
---
name: learning
updatedAt: 2026-10-01
status: active
---

# Learning

## Artefact record (v0 - one row per artefact)

Row = one from-scratch artefact.

| date | topic | artefact (repo/path) | reading | applied | post | grilled | status |
|---|---|---|---|---|---|---|---|
| due 2026-09-22 | caching | cache from scratch | a chapter | a boundary (planned) | - | - | in progress |

## In-progress
_(to fill)_
"""

# Speaks `bin/lint.sh --changed --tsv`: a medium broken-link for every [[x]]
# on a changed page with no x.md in the vault.
LINT = r"""#!/bin/sh
for f in $(git diff --name-only); do
  for l in $(grep -o '\[\[[^]]*\]\]' "$f" | tr -d '[]'); do
    [ -e "$l.md" ] || printf 'medium\tbroken-link\t%s\t[[%s]] resolves to nothing\n' "$f" "$l"
  done
done
printf 'low\tline-too-long\tdomains/learning/learning.md\tfine\n'
"""


@pytest.fixture
def vault(tmp_path):
    v = tmp_path / "vault"
    (v / "domains/learning").mkdir(parents=True)
    (v / "bin").mkdir()
    (v / "domains/learning/learning.md").write_text(PAGE)
    (v / "bin/lint.sh").write_text(LINT)
    (v / "career.md").write_text("career\n")
    git = ["git", "-C", str(v), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git[:3], "init", "-q"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "base"], check=True)
    return v


def record(vault, *args, today="2026-10-28"):
    return subprocess.run(
        [sys.executable, str(RECORD), *args],
        env={**os.environ, "LEARNING_VAULT": str(vault), "LEARNING_TODAY": today},
        capture_output=True,
        text=True,
        check=False,
    )


def table_rows(vault):
    lines = (vault / "domains/learning/learning.md").read_text().splitlines()
    return [ln for ln in lines if ln.startswith("| ") and not ln.startswith("| date")]


def test_status_computes_the_projections_now(vault):
    r = record(vault, "status")
    assert r.returncode == 0, r.stderr
    assert "1 row(s), today 2026-10-28" in r.stdout
    assert "last artefact row: none yet" in r.stdout
    assert "checkpoint 2026-09-22 (caching): missed by 36 days" in r.stdout
    assert "in progress: caching - lacks applied, post, grilled" in r.stdout
    r = record(vault, "status", today="2026-09-20")
    assert "checkpoint 2026-09-22 (caching): due in 2 days" in r.stdout


def test_append_adds_one_row_at_the_end_of_the_table_and_bumps_updated_at(vault):
    r = record(vault, "append", "--topic", "caching", "--artefact", "repo/cache.py")
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("recorded: | 2026-10-28 | caching | repo/cache.py |")
    rows = table_rows(vault)
    assert len(rows) == 2
    assert (
        rows[1]
        == "| 2026-10-28 | caching | repo/cache.py | - | - | - | - | in progress |"
    )
    text = (vault / "domains/learning/learning.md").read_text()
    assert "updatedAt: 2026-10-28" in text
    assert text.index(rows[1]) < text.index("## In-progress")
    assert not list((vault / "domains/learning").glob(".*tmp"))


def test_the_latest_row_is_the_topics_state(vault):
    r = record(
        vault,
        *("append", "--topic", "caching", "--artefact", "repo/cache.py"),
        *("--applied", "svc/x", "--post", "blog/1", "--grilled", "2026-10-28"),
        *("--status", "done"),
    )
    assert r.returncode == 0, r.stderr
    r = record(vault, "status")
    assert "last artefact row: 2026-10-28 (caching), 0 days ago" in r.stdout
    assert "checkpoint" not in r.stdout and "in progress:" not in r.stdout
    assert "done: 1 topic(s): caching" in r.stdout


def test_a_checkpoint_is_met_by_an_artefact_row_dated_by_it_whatever_its_status(vault):
    r = record(
        vault,
        *("append", "--topic", "caching", "--artefact", "repo/cache.py"),
        *("--date", "2026-09-20"),
    )
    assert r.returncode == 0, r.stderr
    r = record(vault, "status")
    assert "checkpoint 2026-09-22 (caching): met 2026-09-20" in r.stdout
    assert "missed" not in r.stdout
    assert "in progress: caching - lacks applied, post, grilled" in r.stdout


def test_a_checkpoint_is_missed_when_the_artefact_row_comes_after_it(vault):
    record(
        vault,
        *("append", "--topic", "caching", "--artefact", "repo/cache.py"),
        *("--date", "2026-09-23"),
    )
    record(
        vault,
        *("append", "--topic", "other", "--artefact", "repo/o.py"),
        *("--date", "2026-09-20"),
    )
    r = record(vault, "status")
    assert "checkpoint 2026-09-22 (caching): missed by 36 days" in r.stdout


def test_a_future_checkpoint_with_no_artefact_row_yet_is_due(vault):
    r = record(vault, "status", today="2026-09-20")
    assert "checkpoint 2026-09-22 (caching): due in 2 days" in r.stdout


@pytest.mark.parametrize("date", ["2026-02-30", "due 2026-13-01"])
def test_append_refuses_an_impossible_calendar_date_and_writes_nothing(vault, date):
    before = (vault / "domains/learning/learning.md").read_bytes()
    r = record(vault, "append", "--topic", "caching", "--artefact", "a", "--date", date)
    assert r.returncode == 2 and "date: YYYY-MM-DD" in r.stderr
    assert (vault / "domains/learning/learning.md").read_bytes() == before


def test_status_reports_a_row_with_an_impossible_date_instead_of_crashing(vault):
    page = vault / "domains/learning/learning.md"
    bad = "| 2026-02-30 | tracing | t.py | - | - | - | - | in progress |"
    page.write_text(
        page.read_text().replace("\n\n## In-progress", f"\n{bad}\n\n## In-progress")
    )
    r = record(vault, "status")
    assert r.returncode == 0, r.stderr
    assert "unparseable date on row: '2026-02-30' (tracing)" in r.stdout
    assert "2 row(s), today 2026-10-28" in r.stdout
    assert "checkpoint 2026-09-22 (caching): missed by 36 days" in r.stdout
    assert "in progress: tracing" in r.stdout


@pytest.mark.parametrize(
    "args,said",
    [
        (["--status", "done", "--applied", "svc/x"], "status done needs post, grilled"),
        (["--status", "finished"], "status: one of"),
        (["--reading", "a | b"], "reading: a cell cannot hold a pipe"),
        (["--post", "line\nbreak"], "post: a cell cannot hold a pipe or a line break"),
        (["--date", "28/10/2026"], "date: YYYY-MM-DD"),
        (
            [
                "--applied",
                "x (planned)",
                "--post",
                "p",
                "--grilled",
                "g",
                "--status",
                "done",
            ],
            "status done needs applied",
        ),
    ],
)
def test_append_refuses_a_bad_row_and_writes_nothing(vault, args, said):
    before = (vault / "domains/learning/learning.md").read_bytes()
    r = record(vault, "append", "--topic", "caching", "--artefact", "a", *args)
    assert r.returncode == 2 and said in r.stderr
    assert (vault / "domains/learning/learning.md").read_bytes() == before


def test_a_lint_refusal_puts_the_page_back_byte_for_byte(vault):
    before = (vault / "domains/learning/learning.md").read_bytes()
    r = record(vault, "append", "--topic", "see [[no-such-page]]", "--artefact", "a")
    assert r.returncode == 1
    assert (
        "medium\tbroken-link\tdomains/learning/learning.md\t[[no-such-page]]"
        in r.stderr
    )
    assert (vault / "domains/learning/learning.md").read_bytes() == before


def test_a_link_that_resolves_passes_the_lint(vault):
    r = record(vault, "append", "--topic", "see [[career]]", "--artefact", "a")
    assert r.returncode == 0, r.stderr


def test_a_lint_that_does_not_run_puts_the_page_back(vault):
    (vault / "bin/lint.sh").write_text("#!/bin/sh\necho boom >&2\nexit 2\n")
    before = (vault / "domains/learning/learning.md").read_bytes()
    r = record(vault, "append", "--topic", "caching", "--artefact", "a")
    assert r.returncode == 1 and "lint exited 2: boom" in r.stderr
    assert (vault / "domains/learning/learning.md").read_bytes() == before


def test_append_never_commits(vault):
    record(vault, "append", "--topic", "caching", "--artefact", "a")
    log = subprocess.run(
        ["git", "-C", str(vault), "log", "--oneline"], capture_output=True, text=True
    )
    assert len(log.stdout.splitlines()) == 1


def test_no_lint_means_nothing_is_written(vault):
    (vault / "bin/lint.sh").unlink()
    before = (vault / "domains/learning/learning.md").read_bytes()
    r = record(vault, "append", "--topic", "caching", "--artefact", "a")
    assert r.returncode == 2 and "no vault lint" in r.stderr
    assert (vault / "domains/learning/learning.md").read_bytes() == before


def test_a_page_without_the_record_table_is_refused(vault):
    (vault / "domains/learning/learning.md").write_text(
        "---\nupdatedAt: x\n---\n# Learning\n"
    )
    r = record(vault, "status")
    assert r.returncode == 2 and "no '## Artefact record' section" in r.stderr


# --- progress (lifekit-stack#730) ----------------------------------------------------------

LISTS_TAIL = """
## Solid (recent)
- an older topic (2026-05-18)

## Backlog
_(to fill)_
"""


@pytest.fixture
def lists(vault):
    page = vault / "domains/learning/learning.md"
    page.write_text(page.read_text() + LISTS_TAIL)
    return vault


def progress(vault, topic, to, why):
    return record(vault, "progress", "--topic", topic, "--to", to, "--why", why)


def section(vault, heading):
    text = (vault / "domains/learning/learning.md").read_text()
    body = text.split(heading, 1)[1].split("\n## ", 1)[0]
    return [ln for ln in body.splitlines() if ln.startswith("- ")]


def test_progress_is_done_and_logged_on_the_page_with_no_other_call(lists):
    # The owner's rule for agents: reversible work is done and logged. The dated
    # line is the whole log, so the output is that line and nothing else.
    r = progress(
        lists, "caching", "in-progress", "the grilling found TTL eviction shaky"
    )
    assert r.returncode == 0, r.stderr
    line = "- caching: the grilling found TTL eviction shaky (2026-10-28)"
    assert r.stdout == f"applied: {line}\n"
    assert section(lists, "## In-progress") == [line]
    assert (
        "updatedAt: 2026-10-28" in (lists / "domains/learning/learning.md").read_text()
    )


def test_progress_to_solid_moves_the_topic_off_in_progress(lists):
    progress(lists, "caching", "in-progress", "gap")
    r = progress(lists, "caching", "solid", "the artefact row is done")
    assert r.returncode == 0, r.stderr
    assert section(lists, "## In-progress") == []
    assert section(lists, "## Solid") == [
        "- an older topic (2026-05-18)",
        "- caching: the artefact row is done (2026-10-28)",
    ]
    assert "_(to fill)_" in (lists / "domains/learning/learning.md").read_text()
    r = progress(lists, "caching", "none", "vetoed by the owner")
    assert r.returncode == 0, r.stderr
    assert section(lists, "## Solid") == ["- an older topic (2026-05-18)"]


def test_progress_moves_and_removes_a_hand_written_line(lists):
    # The live Solid list holds lines written before `progress` existed, with no
    # colon after the topic; one topic must still end on exactly one list.
    r = progress(lists, "an older topic", "in-progress", "the grilling found a gap")
    assert r.returncode == 0, r.stderr
    assert section(lists, "## Solid") == []
    assert section(lists, "## In-progress") == [
        "- an older topic: the grilling found a gap (2026-10-28)"
    ]
    page = lists / "domains/learning/learning.md"
    page.write_text(
        page.read_text().replace(
            "- an older topic: the grilling found a gap (2026-10-28)",
            "- an older topic",
        )
    )
    r = progress(lists, "an older topic", "none", "the grilling found a gap")
    assert r.returncode == 0, r.stderr
    assert section(lists, "## In-progress") == []
    assert section(lists, "## Solid") == []


def test_a_longer_topic_sharing_a_prefix_is_not_the_topics_line(lists):
    r = progress(lists, "an older", "none", "x")
    assert r.returncode == 0 and r.stdout.startswith("unchanged:")
    assert section(lists, "## Solid") == ["- an older topic (2026-05-18)"]


def test_progress_again_writes_nothing(lists):
    progress(lists, "caching", "in-progress", "gap")
    before = (lists / "domains/learning/learning.md").read_bytes()
    r = progress(lists, "caching", "in-progress", "gap")
    assert r.returncode == 0 and r.stdout.startswith("unchanged:")
    assert (lists / "domains/learning/learning.md").read_bytes() == before


@pytest.mark.parametrize(
    "topic,why,said",
    [
        ("leetcode: two-sum", "done", "topic: no ':'"),
        ("  ", "done", "topic is required"),
        ("caching", "two\nlines", "why: one line"),
    ],
)
def test_progress_refuses_a_bad_line_and_writes_nothing(lists, topic, why, said):
    before = (lists / "domains/learning/learning.md").read_bytes()
    r = progress(lists, topic, "solid", why)
    assert r.returncode == 2 and said in r.stderr
    assert (lists / "domains/learning/learning.md").read_bytes() == before


def test_progress_lint_refusal_puts_the_page_back(lists):
    before = (lists / "domains/learning/learning.md").read_bytes()
    r = progress(lists, "caching", "solid", "see [[no-such-page]]")
    assert r.returncode == 1
    assert (lists / "domains/learning/learning.md").read_bytes() == before


# --- goal and track: the owner's scope changes ----------------------------------------------
# learnclaw proposed new AI-systems goals, the owner said yes, and learnclaw had
# no command to write them and no leave to edit the page by hand, so nothing was
# written. `goal` and `track` apply such an owner-approved change.

GOALS_TAIL = """
## LearnHarness session goals (the ordered list lives here)

Each evening the next unfinished goal is picked from this list.

**Track A - algorithm patterns**
- A1: I want to understand hash maps and be able to explain their failure modes without notes.
- A2: I want to understand binary search and be able to explain its off-by-one failure modes without notes.

**Track B - systems understanding**
- B0: I want to understand async Python and be able to explain its failure modes without notes. (One stage per session.)

**Track C - AI systems (from next quarter)**
- C1: I want to understand tokenization and be able to explain its failure modes without notes.
- C2: I want to understand RAG (chunking, retrieval, reranking) and be able to explain its failure modes without notes.
- C3: I want to understand LLM gateway patterns (routing, fallback, quotas) and be able to explain their failure modes without notes.

## Fundamentals track
Prose the verbs never touch.
"""
YES = ("--approved", "Yes, keep the B goals too")


@pytest.fixture
def goals(vault):
    page = vault / "domains/learning/learning.md"
    page.write_text(page.read_text() + GOALS_TAIL)
    return vault


def track_lines(vault, letter):
    text = (vault / "domains/learning/learning.md").read_text()
    block = text.split(f"\n**Track {letter} - ", 1)[1].split("\n\n", 1)[0]
    return block.splitlines()


def test_goal_applies_an_owner_approved_change_to_a_track(goals):
    rag = (
        "I want to understand RAG (chunking, embeddings, hybrid search and rerank) "
        "and be able to explain its failure modes without notes."
    )
    evals = (
        "I want to understand evals (golden sets, LLM-as-judge, regression gates) "
        "and be able to explain their failure modes without notes."
    )
    tracing = (
        "I want to understand LLM tracing (spans, tokens and cost per call) "
        "and be able to explain its failure modes without notes."
    )
    a_before, b_before = track_lines(goals, "A"), track_lines(goals, "B")
    r = record(goals, "goal", "--id", "C2", "--before", "C1", "--text", rag, *YES)
    assert r.returncode == 0, r.stderr
    assert r.stdout == f"applied: - C2: {rag}\n"
    r = record(goals, "goal", "--id", "C4", "--text", evals, *YES)
    assert r.stdout == f"applied: - C4: {evals}\n"
    r = record(goals, "goal", "--id", "C3", "--text", tracing, *YES)
    assert r.returncode == 0, r.stderr
    assert track_lines(goals, "C") == [
        "AI systems (from next quarter)**",
        f"- C2: {rag}",
        "- C1: I want to understand tokenization and be able to explain its failure modes without notes.",
        f"- C3: {tracing}",
        f"- C4: {evals}",
    ]
    assert track_lines(goals, "A") == a_before
    assert track_lines(goals, "B") == b_before
    text = (goals / "domains/learning/learning.md").read_text()
    assert "updatedAt: 2026-10-28" in text
    assert "Yes, keep the B goals too" not in text


def test_goal_moves_a_goal_keeping_its_words_and_drops_one(goals):
    c3 = track_lines(goals, "C")[3]
    r = record(goals, "goal", "--id", "C3", "--before", "C1", *YES)
    assert r.returncode == 0, r.stderr
    assert [ln[:4] for ln in track_lines(goals, "C")[1:]] == ["- C3", "- C1", "- C2"]
    assert track_lines(goals, "C")[1] == c3
    r = record(goals, "goal", "--id", "C1", "--drop", *YES)
    assert r.stdout == "applied: C1 off Track C\n"
    assert [ln[:4] for ln in track_lines(goals, "C")[1:]] == ["- C3", "- C2"]


def test_goal_again_writes_nothing(goals):
    record(goals, "goal", "--id", "C4", "--text", "I want x.", *YES)
    before = (goals / "domains/learning/learning.md").read_bytes()
    r = record(goals, "goal", "--id", "C4", "--text", "I want x.", *YES)
    assert r.returncode == 0 and r.stdout.startswith("unchanged:")
    assert (goals / "domains/learning/learning.md").read_bytes() == before


def test_track_adds_renames_and_drops_an_empty_track(goals):
    page = goals / "domains/learning/learning.md"
    original = page.read_text()
    r = record(goals, "track", "--id", "D", "--name", "interview loops", *YES)
    assert r.stdout == "applied: **Track D - interview loops**\n"
    record(goals, "goal", "--id", "D1", "--text", "I want to rehearse a loop.", *YES)
    assert track_lines(goals, "D") == [
        "interview loops**",
        "- D1: I want to rehearse a loop.",
    ]
    text = page.read_text()
    assert text.index("**Track C") < text.index("**Track D") < text.index("## Fund")
    r = record(goals, "track", "--id", "C", "--name", "AI systems (from now)", *YES)
    assert r.returncode == 0, r.stderr
    assert track_lines(goals, "C")[0] == "AI systems (from now)**"
    record(goals, "goal", "--id", "D1", "--drop", *YES)
    r = record(goals, "track", "--id", "D", "--drop", *YES)
    assert r.stdout == "applied: Track D off the page\n"
    assert page.read_text() == original.replace(
        "updatedAt: 2026-10-01", "updatedAt: 2026-10-28"
    ).replace("(from next quarter)", "(from now)")


@pytest.mark.parametrize(
    "args,said",
    [
        (("goal", "--id", "C4", "--text", "x"), "required: --approved"),
        (
            ("goal", "--id", "C4", "--text", "x", "--approved", " "),
            "approved is required",
        ),
        (("goal", "--id", "c4", "--text", "x", *YES), "id: the track's letter"),
        (("goal", "--id", "D1", "--text", "x", *YES), "no Track D on the page"),
        (("goal", "--id", "C4", "--text", "C4: x", *YES), "without its id"),
        (("goal", "--id", "C4", "--text", "two\nlines", *YES), "text: one line"),
        (
            ("goal", "--id", "C4", "--text", "x", "--before", "A1", *YES),
            "a goal of Track C",
        ),
        (("goal", "--id", "C4", "--text", "x", "--before", "C9", *YES), "no goal C9"),
        (
            ("goal", "--id", "C9", "--before", "C1", *YES),
            "no goal C9 on Track C to move",
        ),
        (("goal", "--id", "C9", "--drop", *YES), "no goal C9 on Track C"),
        (("goal", "--id", "C1", "--drop", "--text", "x", *YES), "--drop takes no"),
        (("goal", "--id", "C1", *YES), "nothing to change"),
        (("track", "--id", "C", "--drop", *YES), "Track C still has 3 goal(s)"),
        (("track", "--id", "D", "--name", "**x**", *YES), "name: no '*'"),
        (("track", "--id", "D", "--name", "x"), "required: --approved"),
    ],
)
def test_goal_and_track_refuse_a_bad_change_and_write_nothing(goals, args, said):
    before = (goals / "domains/learning/learning.md").read_bytes()
    r = record(goals, *args)
    assert r.returncode == 2 and said in r.stderr, r.stderr
    assert (goals / "domains/learning/learning.md").read_bytes() == before


def test_goal_lint_refusal_puts_the_page_back(goals):
    before = (goals / "domains/learning/learning.md").read_bytes()
    r = record(goals, "goal", "--id", "C4", "--text", "see [[no-such-page]]", *YES)
    assert r.returncode == 1 and "broken-link" in r.stderr
    assert (goals / "domains/learning/learning.md").read_bytes() == before


def test_a_page_without_the_session_goals_is_refused(vault):
    r = record(vault, "goal", "--id", "C1", "--text", "x", *YES)
    assert r.returncode == 2
    assert "no '## LearnHarness session goals' section" in r.stderr


# --- concurrent writers ---------------------------------------------------------------------

DAILY = REPO / "skills/leetcode-daily/daily.py"
# The stub lint, slowed so the writers overlap: a writer whose row the lint
# refuses puts back the page it read, and without the lock that page predates
# the rows the others wrote meanwhile, so they would be lost.
SLOW_LINT = "#!/bin/sh\nsleep 0.5\n" + LINT.split("\n", 1)[1]


def test_concurrent_appends_from_record_and_daily_all_land_and_the_lint_stays_green(
    vault,
):
    (vault / "bin/lint.sh").write_text(SLOW_LINT)
    env = {
        **os.environ,
        "LEARNING_VAULT": str(vault),
        "LEARNING_TODAY": "2026-10-28",
        "LEETCODE_TODAY": "2026-10-28",
    }
    patterns = json.loads((DAILY.parent / "problems.json").read_text())["patterns"]
    slug = next(p["slug"] for pat in patterns for p in pat["problems"])

    def start(cmd):
        return subprocess.Popen(
            cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )

    refused = start(
        [sys.executable, str(RECORD), "append", "--topic", "bad"]
        + ["--artefact", "[[nowhere]]"]
    )
    time.sleep(0.25)  # the refused writer is inside its lint
    good = [
        start(
            [sys.executable, str(RECORD), "append", "--topic", f"t{i}"]
            + ["--artefact", "a"]
        )
        for i in range(3)
    ] + [start([sys.executable, str(DAILY), "skip", slug])]
    outs = [p.communicate(timeout=60) for p in good]
    refused.communicate(timeout=60)
    assert refused.returncode == 1
    assert [p.returncode for p in good] == [0] * len(good), outs
    rows = table_rows(vault)
    assert {r.split(" | ")[1] for r in rows[1:]} == {
        *(f"t{i}" for i in range(3)),
        f"leetcode: {slug}",
    }
    assert len(rows) == 1 + len(good)
    lint = subprocess.run(
        ["sh", "bin/lint.sh"], cwd=vault, capture_output=True, text=True, check=True
    )
    page_findings = [
        f.split("\t")[0]
        for f in lint.stdout.splitlines()
        if f.split("\t")[2:3] == ["domains/learning/learning.md"]
    ]
    assert page_findings == ["low"]
    assert [p.name for p in (vault / "domains/learning").iterdir()] == ["learning.md"]


def test_append_waits_for_a_writer_holding_the_page_lock(vault):
    fd = os.open(vault / "domains/learning", os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        p = subprocess.Popen(
            [sys.executable, str(RECORD), "append", "--topic", "x", "--artefact", "a"],
            env={**os.environ, "LEARNING_VAULT": str(vault)},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        time.sleep(0.5)
        assert p.poll() is None, "append ran while another writer held the lock"
        assert len(table_rows(vault)) == 1
    finally:
        os.close(fd)
    assert p.wait(timeout=30) == 0, p.stderr.read()
    assert len(table_rows(vault)) == 2


# --- the skill ----------------------------------------------------------------------------


# The skill itself is a row of scripts/skills/manifest.yaml (issue 912).


def test_the_declared_skill_installs_into_learnclaws_workspace(tmp_path):
    ws = tmp_path / "state/agents/learnclaw/workspace"
    ws.mkdir(parents=True)
    r = skill_install.install(tmp_path, "learning-record", tmp_path / "state")
    assert r.returncode == 0, r.stderr
    for f in ("SKILL.md", "record.py"):
        assert (ws / "skills/learning-record" / f).read_bytes() == (
            REPO / "skills/learning-record" / f
        ).read_bytes()
    assert os.access(ws / "skills/learning-record/record.py", os.X_OK)


@pytest.mark.parametrize(
    "allowlist,drift",
    [
        (["learning-record"], False),
        (None, False),  # no skills key: unfiltered
        (["leetcode-daily"], True),
    ],
)
def test_the_check_reads_learnclaws_allowlist_without_touching_it(
    tmp_path, allowlist, drift
):
    state = tmp_path / "state"
    (state / "agents/learnclaw/workspace").mkdir(parents=True)
    assert skill_install.install(tmp_path, "learning-record", state).returncode == 0
    entry = {} if allowlist is None else {"skills": allowlist}
    config = tmp_path / "openclaw.json"
    config.write_text(json.dumps({"agents": {"entries": {"learnclaw": entry}}}))
    r = skill_install.install(
        tmp_path, "learning-record", state, mode=("--check",), FAKE_CONFIG=str(config)
    )
    assert r.returncode == (1 if drift else 0), r.stdout + r.stderr
    assert ("not on agent learnclaw's skills allowlist" in r.stdout) is drift
    assert json.loads(config.read_text())["agents"]["entries"]["learnclaw"] == entry
