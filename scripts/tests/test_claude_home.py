"""Behaviour of scripts/claude-home/install-claude-home.sh against a temp ~/.claude."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/claude-home/install-claude-home.sh"
DEFAULTS = REPO / "defaults/claude-home"


def run(home):
    return subprocess.run(
        ["bash", str(SCRIPT)],
        env={**os.environ, "LIFEKIT_CLAUDE_HOME": str(home)},
        capture_output=True,
        text=True,
        check=True,
    )


def session_start_commands(settings):
    return [
        h["command"]
        for entry in settings["hooks"]["SessionStart"]
        for h in entry["hooks"]
    ]


def test_merges_into_existing_settings_and_keeps_other_keys(tmp_path):
    home = tmp_path / ".claude"
    home.mkdir()
    (home / "settings.json").write_text(
        json.dumps(
            {
                "theme": "dark",
                "env": {"KEEP": "1"},
                "hooks": {
                    "SessionStart": [
                        {"matcher": "", "hooks": [{"type": "command", "command": "x"}]}
                    ],
                    "Stop": [],
                },
            }
        )
    )
    (home / "settings.json").chmod(0o600)

    run(home)

    settings = json.loads((home / "settings.json").read_text())
    assert settings["theme"] == "dark"
    assert settings["hooks"]["Stop"] == []
    assert settings["env"] == {"KEEP": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
    commands = session_start_commands(settings)
    assert commands[0] == "x"
    assert "$HOME/.claude/hooks/vault-core.sh" in commands
    assert "$HOME/.claude/hooks/session-context.sh" in commands
    assert (home / "settings.json").stat().st_mode & 0o777 == 0o600


def test_second_run_changes_nothing(tmp_path):
    home = tmp_path / ".claude"
    run(home)
    before = {p.name: p.read_bytes() for p in home.rglob("*") if p.is_file()}

    out = run(home)

    assert out.stdout == ""
    assert {p.name: p.read_bytes() for p in home.rglob("*") if p.is_file()} == before
    settings = json.loads((home / "settings.json").read_text())
    assert len(session_start_commands(settings)) == 2


def test_retired_vault_hook_entry_is_replaced_and_other_hooks_kept(tmp_path):
    # The vault-path wiring an earlier install wrote; left in place it runs the hook twice.
    home = tmp_path / ".claude"
    home.mkdir()
    legacy = '[ -f "$HOME/memory/bin/session-context.sh" ] && sh "$HOME/memory/bin/session-context.sh" || true'
    (home / "settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "SessionStart": [
                        {
                            "matcher": "",
                            "hooks": [
                                {"type": "command", "command": legacy, "timeout": 10}
                            ],
                        },
                        {"matcher": "", "hooks": [{"type": "command", "command": "x"}]},
                    ]
                }
            }
        )
    )

    run(home)

    commands = session_start_commands(json.loads((home / "settings.json").read_text()))
    assert commands == [
        "x",
        "$HOME/.claude/hooks/session-context.sh",
        "$HOME/.claude/hooks/vault-core.sh",
    ]


def test_session_context_hook_installed_executable(tmp_path):
    home = tmp_path / ".claude"

    run(home)

    installed = home / "hooks/session-context.sh"
    assert (
        installed.read_bytes() == (DEFAULTS / "hooks/session-context.sh").read_bytes()
    )
    assert installed.stat().st_mode & 0o111


def test_previous_claude_md_kept_once(tmp_path):
    home = tmp_path / ".claude"
    home.mkdir()
    (home / "CLAUDE.md").write_text("old profile\n")

    run(home)
    (home / "CLAUDE.md").write_text("hand edit\n")
    run(home)

    assert (home / "CLAUDE.md.pre-vault-pointer").read_text() == "old profile\n"
    assert (home / "CLAUDE.md").read_bytes() == (DEFAULTS / "CLAUDE.md").read_bytes()


def test_auto_memory_files_left_alone(tmp_path):
    home = tmp_path / ".claude"
    mem = home / "projects/-x/memory"
    mem.mkdir(parents=True)
    (mem / "MEMORY.md").write_text("kept\n")

    run(home)

    assert (mem / "MEMORY.md").read_text() == "kept\n"


def test_vault_core_hook_injects_core_and_is_silent_without_it(tmp_path):
    hook = DEFAULTS / "hooks/vault-core.sh"
    env = {**os.environ, "HOME": str(tmp_path)}

    silent = subprocess.run(["sh", str(hook)], env=env, capture_output=True, text=True)
    assert (silent.returncode, silent.stdout) == (0, "")

    (tmp_path / "memory").mkdir()
    (tmp_path / "memory/CORE.md").write_text("core\n")
    out = subprocess.run(["sh", str(hook)], env=env, capture_output=True, text=True)
    assert out.returncode == 0
    assert out.stdout == '<vault-core source="~/memory/CORE.md">\ncore\n</vault-core>\n'


def test_session_context_hook_silent_without_vault(tmp_path):
    # No ~/memory: the hook must not read the projects/ tree of the folder it runs in.
    hook = DEFAULTS / "hooks/session-context.sh"
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "projects/foo").mkdir(parents=True)
    (elsewhere / "projects/foo/STATUS.md").write_text("---\nname: foo\n---\nParked\n")
    session = tmp_path / "work/foo"
    session.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if k != "VAULT"}
    env.update(
        HOME=str(tmp_path), CLAUDE_PROJECT_DIR=str(session), SESSION_CONTEXT_GH="0"
    )

    out = subprocess.run(
        ["sh", str(hook)], env=env, capture_output=True, text=True, cwd=elsewhere
    )

    assert (out.returncode, out.stdout) == (0, "")


def test_session_context_hook_silent_when_the_session_opens_in_the_vault(tmp_path):
    # The vault dir is named memory, so a memory project with a STATUS.md would match it by name.
    hook = DEFAULTS / "hooks/session-context.sh"
    project = tmp_path / "memory/projects/memory"
    project.mkdir(parents=True)
    (project / "STATUS.md").write_text(
        "---\nname: memory\nupdatedAt: 2026-01-02\n---\nParked\n"
    )
    env = {k: v for k, v in os.environ.items() if k != "VAULT"}
    env.update(
        HOME=str(tmp_path),
        CLAUDE_PROJECT_DIR=str(tmp_path / "memory"),
        SESSION_CONTEXT_GH="0",
    )

    out = subprocess.run(
        ["sh", str(hook)], env=env, capture_output=True, text=True, cwd=tmp_path
    )

    assert (out.returncode, out.stdout) == (0, "")


def test_session_context_hook_reports_parked_state_of_the_session_project(tmp_path):
    hook = DEFAULTS / "hooks/session-context.sh"
    project = tmp_path / "memory/projects/foo"
    project.mkdir(parents=True)
    (project / "plan.md").write_text("---\nname: foo\n---\n")
    (project / "STATUS.md").write_text(
        "---\nname: foo\nupdatedAt: 2026-01-02\n---\nParked: waiting on X\n"
    )
    (project / "log.md").write_text("## [2026-01-01] first\n## [2026-01-02] second\n")
    session = tmp_path / "work/foo"
    session.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if k != "VAULT"}
    env.update(
        HOME=str(tmp_path), CLAUDE_PROJECT_DIR=str(session), SESSION_CONTEXT_GH="0"
    )

    out = subprocess.run(
        ["sh", str(hook)], env=env, capture_output=True, text=True, cwd=tmp_path
    )

    assert out.returncode == 0
    assert out.stdout == (
        '<vault-context project="foo" source="~/memory/projects/foo/">\n'
        "Durable facts: projects/foo/plan.md - read it before designing. "
        "Live state (deployed/merged/running) is verified live, never from these notes.\n"
        "\n"
        "## STATUS.md (parked state, updatedAt 2026-01-02)\n"
        "Parked: waiting on X\n"
        "\n"
        "## last 3 entries of log.md\n"
        "## [2026-01-01] first\n"
        "## [2026-01-02] second\n"
        "</vault-context>\n"
    )
