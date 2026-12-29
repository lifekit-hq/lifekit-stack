"""The vault paths lint (scripts/lint/vault-paths.py).

The bug it guards (MEMO-119): defaults/workspace-pointers/MEMORY.md named
~/memory/bin/subjects.txt, which the vault removed in its PR 163, and four agents
were told to read a page that did not exist. Each run is the script's command line
over a scratch repo and a scratch vault; nothing is fetched.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/lint/vault-paths.py"

# The line as defaults/workspace-pointers/MEMORY.md held it before MEMO-119.
OLD_LINE = (
    "owning page, listed in `~/memory/bin/subjects.txt` (the career target, for\n"
    "example, is on `~/memory/domains/career.md`).\n"
)


def run(tmp_path: Path, pointer: str, vault_files: list[str]):
    repo = tmp_path / "repo"
    (repo / "defaults/workspace-pointers").mkdir(parents=True)
    (repo / "defaults/workspace-pointers/MEMORY.md").write_text(pointer)
    vault = tmp_path / "vault"
    for rel in ["CORE.md", *vault_files]:
        (vault / rel).parent.mkdir(parents=True, exist_ok=True)
        (vault / rel).write_text("x\n")
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--repo", str(repo), "--vault", str(vault)],
        capture_output=True,
        text=True,
    )


def test_a_page_the_vault_removed_fails(tmp_path):
    r = run(tmp_path, OLD_LINE, ["domains/career.md"])
    assert r.returncode == 1
    assert (
        "defaults/workspace-pointers/MEMORY.md:1: ~/memory/bin/subjects.txt" in r.stdout
    )
    assert "career.md" not in r.stdout


def test_the_same_files_pass_once_every_named_page_exists(tmp_path):
    r = run(tmp_path, OLD_LINE, ["domains/career.md", "bin/subjects.txt"])
    assert r.returncode == 0, r.stdout


def test_a_vault_change_that_deletes_a_named_page_fails(tmp_path):
    pointer = "Read `~/memory/index.md`, then `~/memory/domains/career.md`.\n"
    assert (
        run(tmp_path / "a", pointer, ["index.md", "domains/career.md"]).returncode == 0
    )
    r = run(tmp_path / "b", pointer, ["index.md"])
    assert r.returncode == 1
    assert "~/memory/domains/career.md" in r.stdout


def test_placeholders_and_folders_are_not_pages(tmp_path):
    pointer = (
        "Notes: `~/memory/agents/<id>/memory`, `~/memory/projects/$name/`, "
        "`~/memory/2026-*.md`. Folder: `~/memory/domains/`.\n"
    )
    assert run(tmp_path, pointer, ["domains/career.md"]).returncode == 0


def test_this_repos_defaults_pass_against_the_vault_pages_they_name(tmp_path):
    pages = [
        "CORE.md",
        "README.md",
        "index.md",
        "domains/career.md",
        "domains/learning/learning.md",
        "system/decisions/0010-learnclaw-shape.md",
    ]
    repo = tmp_path / "vault"
    for rel in pages:
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("x\n")
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "--vault", str(repo)],
        capture_output=True,
        text=True,
    )
    assert "bin/subjects.txt" not in r.stdout
