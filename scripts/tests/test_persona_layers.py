"""Behaviour of scripts/check-persona-layers.py against temp workspaces, and the
repo's own persona defaults under it."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/check-persona-layers.py"
DEFAULTS = REPO / "defaults/agents"
PROFILE = """---
name: profile
updatedAt: 2030-01-02
---

# Profile

- **Name:** Sam Exampleton.
- **Place and time:** Springfield, Freedonia; timezone Etc/UTC.
- **Handles:** GitHub `sam-handle`; email sam@example.org.
"""


def run(tmp_path, profile=PROFILE):
    page = tmp_path / "vault/domains/profile.md"
    if profile is not None:
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(profile)
    return subprocess.run(
        [sys.executable, str(SCRIPT)],
        env={
            **os.environ,
            "LIFEKIT_AGENTS_DIR": str(tmp_path / "agents"),
            "LIFEKIT_LIFE_DIR": str(tmp_path / "vault"),
        },
        capture_output=True,
        text=True,
        check=False,
    )


def persona(tmp_path, agent, name, text):
    ws = tmp_path / "agents" / agent / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / name).write_text(text)


RULES = (
    "# Rules\n\nWrite `memory/YYYY-MM-DD.md`. The owner decides; a sample may wait.\n"
)


def test_rules_only_files_pass(tmp_path):
    persona(tmp_path, "kit", "AGENTS.md", RULES)
    persona(tmp_path, "kit", "SOUL.md", "# Soul\n\nBe plain.\n")

    res = run(tmp_path)

    assert res.returncode == 0, res.stdout + res.stderr
    assert "2 files checked, 0 with violations" in res.stdout


@pytest.mark.parametrize(
    ("line", "kind"),
    [
        ("revived on 2030-10-20", "date"),
        ("ruled 2030-11", "date"),
        ("until 24 Feb", "date"),
        ("since March 2030", "date"),
        ("The console is retired.", 'state word "retired"'),
        ("As of today it runs.", 'state word "as of"'),
        ("Ask Sam first.", "personal identifier"),
        ("EXAMPLETON's calendar", "personal identifier"),
        ("Times are Springfield time.", "personal identifier"),
        ("use `TZ=Etc/Freedonia`", "personal identifier"),
        ("push to sam-handle/repo", "personal identifier"),
        ("mail sam@example.org", "personal identifier"),
        ("Mail someone.else@example.com first.", "personal identifier"),
    ],
)
def test_each_kind_fails_and_the_match_is_not_printed(tmp_path, line, kind):
    persona(tmp_path, "career", "SOUL.md", f"# Soul\n{line}\n")

    res = run(tmp_path)

    assert res.returncode == 1
    assert f"career/SOUL.md: line 2: {kind}" in res.stdout
    assert line not in res.stdout
    if kind == "personal identifier":
        assert "Sam" not in res.stdout and "sam-" not in res.stdout


@pytest.mark.parametrize(("size", "code"), [(8191, 0), (8192, 1)])
def test_a_file_must_be_under_8_kb(tmp_path, size, code):
    persona(tmp_path, "kit", "AGENTS.md", "x" * size)

    res = run(tmp_path)

    assert res.returncode == code
    assert ("kit/AGENTS.md: size 8192 bytes" in res.stdout) is bool(code)


OVERSIZE = "Ask Sam, revived 2030-01-02.\n" + "x" * 8192


def test_ledgers_oversize_agents_md_warns_and_does_not_fail(tmp_path):
    persona(tmp_path, "finance", "AGENTS.md", OVERSIZE)

    res = run(tmp_path)

    assert res.returncode == 0, res.stdout + res.stderr
    for kind in ("size", "line 1: date", "line 1: personal identifier"):
        assert f"warning (allowlisted): finance/AGENTS.md: {kind}" in res.stdout
    assert "0 with violations, 1 allowlisted with warnings" in res.stdout


@pytest.mark.parametrize(
    ("agent", "name", "text"),
    [
        ("kit", "AGENTS.md", OVERSIZE),
        ("finance", "SOUL.md", OVERSIZE),
        # Cut under the limit, Ledger's file is held to the rules again.
        ("finance", "AGENTS.md", "Ask Sam.\n"),
    ],
)
def test_any_other_violation_still_fails_beside_ledgers_warning(
    tmp_path, agent, name, text
):
    persona(tmp_path, "finance", "AGENTS.md", OVERSIZE)
    persona(tmp_path, agent, name, text)

    res = run(tmp_path)

    assert res.returncode == 1, res.stdout
    assert f"persona layers: {agent}/{name}: " in res.stdout


def test_every_workspace_is_read_and_other_files_are_not(tmp_path):
    persona(tmp_path, "kit", "AGENTS.md", RULES)
    persona(tmp_path, "kit", "MEMORY.md", "2030-01-01 Sam\n")
    persona(tmp_path, "social", "AGENTS.md", "Ask Sam.\n")

    res = run(tmp_path)

    assert res.returncode == 1
    assert "social/AGENTS.md" in res.stdout and "MEMORY.md" not in res.stdout
    assert "2 files checked, 1 with violations" in res.stdout


@pytest.mark.parametrize("profile", [None, "# Profile\n\nnothing\n"])
def test_it_fails_when_it_cannot_tell_who_the_owner_is(tmp_path, profile):
    persona(tmp_path, "kit", "AGENTS.md", RULES)

    assert run(tmp_path, profile=profile).returncode == 1


def test_it_fails_with_no_workspace_to_read(tmp_path):
    res = run(tmp_path)

    assert res.returncode == 1 and "no workspace file" in res.stderr


def test_the_repo_persona_defaults_pass_with_the_shared_blocks(tmp_path):
    """The defaults as a box holds them: the shared SOUL blocks spliced in."""
    for ws in DEFAULTS.glob("*/workspace"):
        for path in ws.glob("*.md"):
            persona(tmp_path, ws.parent.name, path.name, path.read_text("utf-8"))
    splice = subprocess.run(
        ["bash", str(REPO / "scripts/ensure-dev-problem-block.sh")],
        env={
            **os.environ,
            "OPENCLAW_CONFIG_DIR": str(tmp_path),
            "LIFEKIT_INSTALLED_DIR": str(tmp_path / "installed"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert splice.returncode == 0, splice.stdout + splice.stderr

    res = run(tmp_path)

    assert res.returncode == 0, res.stdout
