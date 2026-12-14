"""Behaviour of scripts/workspace-pointers/install-workspace-pointers.sh against temp workspaces."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/workspace-pointers/install-workspace-pointers.sh"
POINTER = REPO / "defaults/workspace-pointers/MEMORY.md"
BODY = "# Profile\n\n- **Name:** Sam Example.\n\n---\n\nAfter a rule line.\n"
PAGE = f'---\nname: profile\nsummary: "facts"\n---\n\n{BODY}'


def vault(tmp_path, page=PAGE):
    path = tmp_path / "vault/domains/profile.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    if page is not None:
        path.write_text(page)
    return tmp_path / "vault"


def run(tmp_path, page=PAGE, check=True):
    return subprocess.run(
        ["bash", str(SCRIPT)],
        env={
            **os.environ,
            "LIFEKIT_AGENTS_DIR": str(tmp_path / "agents"),
            "LIFEKIT_LIFE_DIR": str(vault(tmp_path, page)),
            "LIFEKIT_INSTALLED_DIR": str(tmp_path / "installed"),
        },
        capture_output=True,
        text=True,
        check=check,
    )


def workspace(tmp_path, agent):
    ws = tmp_path / "agents" / agent / "workspace"
    ws.mkdir(parents=True)
    return ws


def test_writes_the_pointer_and_the_profile_and_leaves_other_files(tmp_path):
    ws = workspace(tmp_path, "kit")
    for name in ("MEMORY.md", "USER.md", "AGENTS.md"):
        (ws / name).write_text("a fact\n")

    out = run(tmp_path)

    assert (ws / "MEMORY.md").read_text() == POINTER.read_text()
    assert (ws / "USER.md").read_text() == BODY
    assert f"wrote {ws / 'MEMORY.md'}" in out.stdout
    assert f"wrote {ws / 'USER.md'}" in out.stdout
    assert (ws / "AGENTS.md").read_text() == "a fact\n"
    assert sorted(p.name for p in ws.iterdir()) == ["AGENTS.md", "MEMORY.md", "USER.md"]


def test_second_run_changes_nothing(tmp_path):
    for agent in ("kit", "career", "finance"):
        workspace(tmp_path, agent)
    run(tmp_path)

    assert run(tmp_path).stdout == ""


def test_an_edited_profile_reaches_every_agent(tmp_path):
    agents = ("kit", "career", "finance", "learnclaw", "reader")
    workspaces = [workspace(tmp_path, a) for a in agents]
    run(tmp_path)

    run(tmp_path, page="no frontmatter here\n")

    for ws in workspaces:
        assert (ws / "USER.md").read_text() == "no frontmatter here\n"


def test_the_reader_gets_the_profile_and_no_memory_pointer(tmp_path):
    ws = workspace(tmp_path, "reader")
    run(tmp_path)

    assert [p.name for p in ws.iterdir()] == ["USER.md"]


def test_only_the_listed_agents_and_missing_workspaces_skipped(tmp_path):
    other = workspace(tmp_path, "devclaw")
    (other / "MEMORY.md").write_text("not yet triaged\n")

    assert "workspace pointers: wrote" not in run(tmp_path).stdout
    assert (other / "MEMORY.md").read_text() == "not yet triaged\n"
    assert not (other / "USER.md").exists()
    assert not (tmp_path / "agents/kit").exists()


@pytest.mark.parametrize(
    "page",
    [None, "---\nname: profile\n---\n\n", "---\nname: profile\n---\n" + "é" * 4000],
    ids=["missing", "empty", "over-budget"],
)
def test_an_unusable_profile_keeps_user_md_and_fails(tmp_path, page):
    ws = workspace(tmp_path, "kit")
    (ws / "USER.md").write_text("previous\n")

    out = run(tmp_path, page=page, check=False)

    assert out.returncode == 1
    assert "USER.md left as it is" in out.stderr
    assert (ws / "USER.md").read_text() == "previous\n"
    assert (ws / "MEMORY.md").read_text() == POINTER.read_text()


def test_the_budget_counts_characters_not_bytes(tmp_path):
    ws = workspace(tmp_path, "kit")

    run(tmp_path, page="é" * 3998 + "\n")

    assert (ws / "USER.md").read_text() == "é" * 3998 + "\n"


def test_the_pointer_carries_no_personal_data():
    text = POINTER.read_text()
    assert "~/memory/CORE.md" in text
    assert "{{" not in text
