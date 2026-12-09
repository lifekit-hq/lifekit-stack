"""learnclaw's learning-record skill and its ensure script (docs/runbook.md,
"learnclaw (the learning loop)").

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
ENSURE = REPO / "scripts/ensure-learnclaw.sh"
CONTRACT = REPO / "defaults/agents/learnclaw/workspace"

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


# --- progress and scope (lifekit-stack#730) -------------------------------------------------

# Stands in for `ssh ... relay`: keeps each call's argv and stdin, prints a
# verdict line and exits with FAKE_RELAY_EXIT.
FAKE_RELAY = """#!/bin/sh
n=$(ls "$FAKE_RELAY_DIR" | grep -c "json$")
printf '%s\\n' "$@" > "$FAKE_RELAY_DIR/$n.argv"
cat > "$FAKE_RELAY_DIR/$n.json"
printf '{"schema":"kit-relay-decide.v1","verdict":"%s"}\\n' "${FAKE_RELAY_VERDICT:-recorded}"
exit "${FAKE_RELAY_EXIT:-0}"
"""

LISTS_TAIL = """
## Solid (recent)
- an older topic (2026-05-18)

## Backlog
_(to fill)_
"""


@pytest.fixture
def relay(vault, tmp_path):
    page = vault / "domains/learning/learning.md"
    page.write_text(page.read_text() + LISTS_TAIL)
    calls = tmp_path / "calls"
    calls.mkdir()
    fake = tmp_path / "relay.sh"
    fake.write_text(FAKE_RELAY)
    fake.chmod(0o755)
    return calls, f"sh {fake}"


def run(vault, relay, *args, **env):
    calls, cmd = relay
    return subprocess.run(
        [sys.executable, str(RECORD), *args],
        env={
            **os.environ,
            "LEARNING_VAULT": str(vault),
            "LEARNING_TODAY": "2026-10-28",
            "LEARNING_RELAY": cmd,
            "FAKE_RELAY_DIR": str(calls),
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
    )


def filed(relay):
    calls, _ = relay
    return [
        (
            (calls / f"{i}.argv").read_text().split(),
            json.loads((calls / f"{i}.json").read_text()),
        )
        for i in range(len(list(calls.glob("*.json"))))
    ]


def section(vault, heading):
    text = (vault / "domains/learning/learning.md").read_text()
    body = text.split(heading, 1)[1].split("\n## ", 1)[0]
    return [ln for ln in body.splitlines() if ln.startswith("- ")]


def test_progress_applies_without_asking_and_records_a_self_decision(vault, relay):
    r = run(
        vault,
        relay,
        "progress",
        "--topic",
        "caching",
        "--to",
        "in-progress",
        "--why",
        "the grilling found TTL eviction shaky",
    )
    assert r.returncode == 0, r.stderr
    line = "- caching: the grilling found TTL eviction shaky (2026-10-28)"
    assert r.stdout.startswith(f"applied: {line}")
    assert '"verdict":"recorded"' in r.stdout
    assert section(vault, "## In-progress") == [line]
    assert (
        "updatedAt: 2026-10-28" in (vault / "domains/learning/learning.md").read_text()
    )
    [(argv, env)] = filed(relay)
    assert argv[0] == "decide" and argv[1].startswith("kit-learn-20261028-")
    # M19 is retired (fleet-policy refuses it and names M20); M2 is the owner's veto.
    assert env["kind"] == "self" and env["rows"] == "M20,M2"
    assert env["subject"] == "learning progress: caching"
    assert "veto" in env["answer"] and "In-progress" in env["record"]
    assert set(env) <= {"kind", "rows", "subject", "question", "answer", "record"}


def test_progress_to_solid_moves_the_topic_off_in_progress(vault, relay):
    run(
        vault,
        relay,
        "progress",
        "--topic",
        "caching",
        "--to",
        "in-progress",
        "--why",
        "gap",
    )
    r = run(
        vault,
        relay,
        "progress",
        "--topic",
        "caching",
        "--to",
        "solid",
        "--why",
        "the artefact row is done",
    )
    assert r.returncode == 0, r.stderr
    assert section(vault, "## In-progress") == []
    assert section(vault, "## Solid") == [
        "- an older topic (2026-05-18)",
        "- caching: the artefact row is done (2026-10-28)",
    ]
    assert "_(to fill)_" in (vault / "domains/learning/learning.md").read_text()
    r = run(
        vault,
        relay,
        "progress",
        "--topic",
        "caching",
        "--to",
        "none",
        "--why",
        "vetoed by the owner",
    )
    assert r.returncode == 0, r.stderr
    assert section(vault, "## Solid") == ["- an older topic (2026-05-18)"]
    assert [e["rows"] for _, e in filed(relay)] == ["M20,M2"] * 3


def test_progress_moves_and_removes_a_hand_written_line(vault, relay):
    # The live Solid list holds lines written before `progress` existed, with no
    # colon after the topic; one topic must still end on exactly one list.
    why = "the grilling found a gap"
    args = ("progress", "--topic", "an older topic", "--why", why)
    r = run(vault, relay, *args, "--to", "in-progress")
    assert r.returncode == 0, r.stderr
    assert section(vault, "## Solid") == []
    assert section(vault, "## In-progress") == [
        "- an older topic: the grilling found a gap (2026-10-28)"
    ]
    page = vault / "domains/learning/learning.md"
    page.write_text(
        page.read_text().replace(
            "- an older topic: the grilling found a gap (2026-10-28)",
            "- an older topic",
        )
    )
    r = run(vault, relay, *args, "--to", "none")
    assert r.returncode == 0, r.stderr
    assert section(vault, "## In-progress") == []
    assert section(vault, "## Solid") == []


def test_a_longer_topic_sharing_a_prefix_is_not_the_topics_line(vault, relay):
    r = run(
        vault, relay, "progress", "--topic", "an older", "--to", "none", "--why", "x"
    )
    assert r.returncode == 0 and r.stdout.startswith("unchanged:")
    assert section(vault, "## Solid") == ["- an older topic (2026-05-18)"]


def test_every_progress_self_call_carries_the_same_answer(vault, relay):
    # fleet-policy's decide_self matches any earlier progress call as a precedent
    # (same rows, similar question and record) and refuses an answer that does not
    # agree with it unless --departs says why, which the relay cannot carry. Two
    # answers that read the same always agree (fleet-policy precedent_agree), so
    # the why lives in the record and the answer never varies.
    for topic, to, why in (
        ("caching", "in-progress", "the grilling found TTL eviction shaky"),
        ("postgres indexes", "solid", "the B-tree artefact row is done and grilled"),
    ):
        r = run(vault, relay, "progress", "--topic", topic, "--to", to, "--why", why)
        assert r.returncode == 0, r.stderr
    (_, e1), (_, e2) = filed(relay)
    assert e1["answer"] == e2["answer"]
    assert e1["record"].endswith(": the grilling found TTL eviction shaky")
    assert e2["record"].endswith(": the B-tree artefact row is done and grilled")


def test_progress_again_writes_nothing_and_files_the_same_envelope(vault, relay):
    args = ("progress", "--topic", "caching", "--to", "in-progress", "--why", "gap")
    run(vault, relay, *args)
    before = (vault / "domains/learning/learning.md").read_bytes()
    r = run(vault, relay, *args)
    assert r.returncode == 0 and r.stdout.startswith("unchanged:")
    assert (vault / "domains/learning/learning.md").read_bytes() == before
    (a1, e1), (a2, e2) = filed(relay)
    assert a1 == a2 and e1 == e2  # the same request id: a replay on the host


def test_progress_keeps_the_page_and_exits_3_when_the_relay_fails(vault, relay):
    r = run(
        vault,
        relay,
        "progress",
        "--topic",
        "caching",
        "--to",
        "in-progress",
        "--why",
        "gap",
        FAKE_RELAY_EXIT="255",
    )
    assert r.returncode == 3 and "run the same command again" in r.stderr
    assert section(vault, "## In-progress") == ["- caching: gap (2026-10-28)"]


@pytest.mark.parametrize(
    "args,said",
    [
        (["--topic", "leetcode: two-sum"], "topic: no ':'"),
        (["--topic", "  "], "topic is required"),
        (["--why", "two\nlines"], "why: one line"),
    ],
)
def test_progress_refuses_a_bad_line_and_files_nothing(vault, relay, args, said):
    before = (vault / "domains/learning/learning.md").read_bytes()
    base = {"--topic": "caching", "--to": "solid", "--why": "done"}
    base.update(dict(zip(args[::2], args[1::2], strict=True)))
    r = run(vault, relay, "progress", *[x for kv in base.items() for x in kv])
    assert r.returncode == 2 and said in r.stderr
    assert (vault / "domains/learning/learning.md").read_bytes() == before
    assert filed(relay) == []


def test_progress_lint_refusal_puts_the_page_back_and_files_nothing(vault, relay):
    before = (vault / "domains/learning/learning.md").read_bytes()
    r = run(
        vault,
        relay,
        "progress",
        "--topic",
        "caching",
        "--to",
        "solid",
        "--why",
        "see [[no-such-page]]",
    )
    assert r.returncode == 1
    assert (vault / "domains/learning/learning.md").read_bytes() == before
    assert filed(relay) == []


def test_ask_files_a_scope_call_under_m17_and_writes_nothing(vault, relay):
    before = (vault / "domains/learning/learning.md").read_bytes()
    r = run(
        vault,
        relay,
        "ask",
        "--part",
        "backlog",
        "--change",
        "add LSM trees",
        "--why",
        "the caching grilling reached compaction",
        "--checked",
        "the Backlog section is empty",
        "--checked",
        "LSM is not on the track",
        FAKE_RELAY_VERDICT="filed",
    )
    assert r.returncode == 0, r.stderr
    assert '"verdict":"filed"' in r.stdout
    assert (vault / "domains/learning/learning.md").read_bytes() == before
    [(argv, env)] = filed(relay)
    assert argv[0] == "decide" and argv[1].startswith("kit-learn-")
    assert env["kind"] == "call" and env["class"] == "any.direction"
    assert env["rows"] == "M17" and env["subject"] == "learning backlog: add LSM trees"
    assert env["options"] == {
        "apply": "Apply: add LSM trees",
        "keep": "Keep the backlog as it is",
    }
    assert env["rec"] == "apply" and len(env["checked"]) == 2
    assert len(env["no_row"].split()) >= 3


def test_a_different_scope_change_is_a_new_subject(vault, relay):
    # fleet-policy refuses a call whose class and subject match one the owner
    # already answered (refused-repeat), so a new change must not reuse the subject.
    for change in ("add LSM trees", "add Raft"):
        r = run(
            vault,
            relay,
            "ask",
            "--part",
            "backlog",
            "--change",
            change,
            "--why",
            "y",
            "--checked",
            "z",
            FAKE_RELAY_VERDICT="filed",
        )
        assert r.returncode == 0, r.stderr
    (_, e1), (_, e2) = filed(relay)
    assert e1["class"] == e2["class"] and e1["subject"] != e2["subject"]


def test_ask_passes_a_refusal_through(vault, relay):
    r = run(
        vault,
        relay,
        "ask",
        "--part",
        "focus",
        "--change",
        "x",
        "--why",
        "y",
        "--checked",
        "z",
        FAKE_RELAY_VERDICT="refused-repeat",
        FAKE_RELAY_EXIT="2",
    )
    assert r.returncode == 2 and "refused-repeat" in r.stdout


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


# --- the ensure script ---------------------------------------------------------------------


def ensure(tmp_path, *, workspace=True):
    state = tmp_path / "state"
    ws = state / "agents/learnclaw/workspace"
    if workspace:
        ws.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(
        ["bash", str(ENSURE)],
        env={
            **os.environ,
            "OPENCLAW_CONFIG_DIR": str(state),
            "LIFEKIT_INSTALLED_DIR": str(tmp_path / "stamps"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return r, ws


def test_ensure_writes_the_git_contract_over_the_live_one(tmp_path):
    ws = tmp_path / "state/agents/learnclaw/workspace"
    ws.mkdir(parents=True)
    (ws / "AGENTS.md").write_text("edited live\n")
    (ws / "memory").mkdir()
    (ws / "memory/2026-10-28.md").write_text("notes\n")
    r, ws = ensure(tmp_path)
    assert r.returncode == 0, r.stderr
    for f in ("AGENTS.md", "IDENTITY.md", "skills/README.md"):
        assert (ws / f).read_bytes() == (CONTRACT / f).read_bytes()
    # SOUL.md is the git persona plus the shared persona blocks the
    # deploy puts back after the copy (scripts/ensure-dev-problem-block.sh).
    shared = "\n\n".join(
        (REPO / f"defaults/agents/shared/{n}.md").read_text().strip("\n")
        for n in ("dev-problems", "a2a-envelope", "receipts")
    )
    assert (ws / "SOUL.md").read_text() == (
        (CONTRACT / "SOUL.md").read_text().rstrip("\n") + "\n\n" + shared + "\n"
    )
    assert (ws / "memory/2026-10-28.md").read_text() == "notes\n"


def test_ensure_skips_a_box_without_learnclaw_and_succeeds(tmp_path):
    r, ws = ensure(tmp_path, workspace=False)
    assert r.returncode == 0 and "no workspace for agent 'learnclaw'" in r.stdout
    assert not ws.exists()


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
