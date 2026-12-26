"""The persona writes lint (scripts/lint/persona-writes.py).

The bug it guards: Ledger's persona, composed from finance-sentry at the pin,
told it to keep daily and watch notes in the vault's agents/finance/memory and to
record a durable fact with the vault's log.sh, and its exec grants held log.sh;
the gateway mounts the vault read-only and confines Ledger's file tools to its
workspace, so every one of those writes was refused. Each run is the script's
own command line over this repo's files (or a scratch copy with one edit) and a
local agent/ledger folder; nothing is fetched.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/lint/persona-writes.py"

# finance-sentry agent/ledger/adapters/openclaw.md, its Memory line at 13ccaae041d0
# (scripts/ledger-persona/PIN until this fix), at c144585e4e23 (finance-sentry
# PR 1707) and unchanged at 5a84bb377b, the pin after the verdict rework.
OLD_MEMORY = (
    "- Vault ~/memory/: memory_search first (domains/finance.md). Durable fact: its "
    "bin/subjects.txt page + one log.sh line (<400 bytes); MEMORY.md/USER.md = "
    "pointers. Daily & watch notes: ~/memory/agents/finance/memory/YYYY-MM-DD.md, "
    "never top-level."
)
NEW_MEMORY = (
    "- Vault ~/memory/ is read-only: memory_search, memory_get (domains/finance.md). "
    "Durable fact or decision: file_intake project vault. MEMORY.md/USER.md = "
    "pointers. Daily & watch notes: memory/YYYY-MM-DD.md in this workspace, never "
    "top-level."
)
# persona.core.md at c144585e4e23: a line that names the vault and no write.
CORE_LINE = (
    "- Thesis loop: ThesisReviewDue: check theses, fundamentals, filings, thesisId "
    "news. Numbers moved: run_thesis_monitor; narrative/catalyst/falsifier changed: "
    "propose revision; else record_thesis_review 'no change'. CandidateReviewDue: "
    "score; ritual met: propose. Theses only for held names (watchlist: scorecard), "
    "never in vault."
)
# Ledger's exec grants for the vault's log line, as scripts/agents/manifest.yaml
# held them until this fix.
OLD_GRANTS = [
    {"pattern": "/home/node/memory/bin/log.sh", "argPattern": "^.*$"},
    {"pattern": "sh", "argPattern": r"^/home/node/memory/bin/log\.sh( .+)?$"},
]
NOT_DECLARED = "which finance/data-contract.md Writes does not declare"


def ledger_source(tmp_path: Path, memory_line: str) -> Path:
    src = tmp_path / "agent-ledger"
    (src / "adapters").mkdir(parents=True)
    (src / "persona.core.md").write_text(f"# Ledger\n\n## Theses\n{CORE_LINE}\n")
    (src / "adapters/openclaw.md").write_text(
        f"## Memory\n{memory_line}\n- No state on disk (MCP holds it).\n"
    )
    return src


def scratch_repo(tmp_path: Path) -> Path:
    """The files the lint reads, copied, for a test that edits one."""
    repo = tmp_path / "repo"
    shutil.copytree(REPO / "defaults", repo / "defaults")
    for rel in (
        "compose/openclaw/docker-compose.yml",
        "scripts/agents/manifest.yaml",
        "scripts/ledger-persona/PIN",
    ):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, repo / rel)
    return repo


def run(repo: Path, source: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--repo",
            str(repo),
            "--ledger-source",
            str(source),
        ],
        capture_output=True,
        text=True,
    )


def fails(r: subprocess.CompletedProcess) -> list[str]:
    return [
        ln.strip()[5:] for ln in r.stdout.splitlines() if ln.strip().startswith("FAIL ")
    ]


def test_this_repo_with_ledgers_workspace_notes_line_is_clean(tmp_path):
    r = run(REPO, ledger_source(tmp_path, NEW_MEMORY))
    assert r.returncode == 0, r.stdout + r.stderr
    assert fails(r) == []


def test_ledgers_old_memory_line_names_the_log_line_and_the_vault_notes(tmp_path):
    r = run(REPO, ledger_source(tmp_path, OLD_MEMORY))
    assert r.returncode == 1, r.stdout + r.stderr
    pin = (REPO / "scripts/ledger-persona/PIN").read_text().strip()[:7]
    # The composed persona is core, a rule, then the adapter: its Memory line is line 9.
    where = f"finance-sentry@{pin} composed persona:9"
    assert fails(r) == [
        f"{where}: agent finance names vault write `log.sh` (/srv/memory/log.md), "
        + NOT_DECLARED,
        f"{where}: agent finance names vault write `~/memory/agents/finance/memory` "
        f"(/srv/memory/agents/finance/memory), " + NOT_DECLARED,
    ]


def test_ledgers_old_log_line_grants_fail(tmp_path):
    repo = scratch_repo(tmp_path)
    manifest = repo / "scripts/agents/manifest.yaml"
    doc = yaml.safe_load(manifest.read_text())
    (ledger,) = [a for a in doc["agents"] if a["name"] == "finance"]
    ledger["exec_grants"] = OLD_GRANTS + ledger["exec_grants"]
    manifest.write_text(yaml.safe_dump(doc))
    r = run(repo, ledger_source(tmp_path, NEW_MEMORY))
    assert r.returncode == 1, r.stdout + r.stderr
    assert fails(r) == [
        f"scripts/agents/manifest.yaml agent finance exec_grants[{i}]: agent finance "
        "names vault write `/home/node/memory/bin/log.sh` (/srv/memory/log.md), "
        + NOT_DECLARED
        for i in (0, 1)
    ]


def test_a_vault_notes_path_the_agents_contract_declares_passes(tmp_path):
    # Kit's contract declares /srv/memory/agents/kit/memory, which the gateway
    # mounts read-write over Kit's workspace memory/: a persona may name it.
    repo = scratch_repo(tmp_path)
    agents_md = repo / "defaults/agents/kit/workspace/AGENTS.md"
    agents_md.write_text(
        agents_md.read_text()
        + "- Daily notes: ~/memory/agents/kit/memory/YYYY-MM-DD.md.\n"
    )
    r = run(repo, ledger_source(tmp_path, NEW_MEMORY))
    assert r.returncode == 0, r.stdout + r.stderr


def test_a_shared_file_may_name_no_vault_write(tmp_path):
    # The MEMORY.md pointer goes to Kit, career, Ledger and learnclaw alike.
    repo = scratch_repo(tmp_path)
    pointer = repo / "defaults/workspace-pointers/MEMORY.md"
    lines = pointer.read_text().splitlines()
    pointer.write_text(
        "\n".join(lines + ["- An event: one `sh bin/log.sh` line."]) + "\n"
    )
    r = run(repo, ledger_source(tmp_path, NEW_MEMORY))
    assert r.returncode == 1, r.stdout + r.stderr
    assert fails(r) == [
        f"defaults/workspace-pointers/MEMORY.md:{len(lines) + 1}: shared file names "
        "vault write `bin/log.sh` (/srv/memory/log.md); several agents get it, so it "
        "names none"
    ]
