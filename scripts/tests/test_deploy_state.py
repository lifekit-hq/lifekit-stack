"""How a deploy ends (issue 844): ok, needs-host-step, or failed.

deploy.sh cannot run in a test (it drives docker and the live host), so the two
blocks that decide the end state - the installed-components block and the
closing block - are cut out of it by their marker comments and run against a
stub installed-behind.sh, a stub install-funnel.sh and a scratch git repo. The
state writer
(scripts/lib/deploy-state.sh) is also run on its own.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEPLOY = (REPO / "scripts/deploy.sh").read_text()
LIB = REPO / "scripts/lib"

INSTALLED_FROM = 'say "installed host components (host fact, report-only)"'
INSTALLED_TO = "# ─── Identity provider: host facts, report-only"
CLOSING_FROM = (
    'if (( ${#DEPLOY_FAILURES[@]} )); then\n  say "post-deploy assertions failed"'
)
CLOSING_TO = '\n}\n\nmain "$@"'

HOST = {
    "component": "scout",
    "why": "behind",
    "kind": "host",
    "command": "sudo bash /srv/lifekit-stack/scripts/scout/install-scout.sh",
}
DEPLOY_STEP = {
    "component": "doc-door",
    "why": "unstamped",
    "kind": "deploy",
    "command": "bash /srv/lifekit-stack/scripts/ensure-doc-door.sh",
}
FUNNEL = {
    "component": "funnel",
    "why": "the live Funnel differs from compose/edge/funnel.json",
    "kind": "host",
    "command": "sudo bash /srv/lifekit-stack/scripts/funnel/install-funnel.sh",
}


def cut(start: str, end: str) -> str:
    a = DEPLOY.index(start)
    return DEPLOY[a : DEPLOY.index(end, a)]


def run_end(tmp_path, steps, status, failures=(), funnel=0):
    """Run the installed block and the closing block; return (proc, state file).

    `funnel` is the exit status of install-funnel.sh --check: 0 as declared,
    1 differs, 2 could not compare.
    """
    repo = tmp_path / "repo"
    (repo / "scripts/release-gauge").mkdir(parents=True)
    (repo / "scripts/funnel").mkdir(parents=True)
    (repo / "scripts/funnel/install-funnel.sh").write_text(
        f'#!/bin/bash\necho "funnel stub $*"\nexit {funnel}\n'
    )
    (tmp_path / "steps.json").write_text(json.dumps(steps))
    (repo / "scripts/release-gauge/installed-behind.sh").write_text(
        f'#!/bin/bash\ncp "{tmp_path}/steps.json" "$INSTALLED_STEPS_FILE"\n'
        f'echo "✗ stub: behind main"\nexit {status}\n'
    )
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run(
        [
            *git,
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "x",
        ],
        check=True,
    )
    state = tmp_path / "state/deploy-state.json"
    state.parent.mkdir()
    script = f"""
set -euo pipefail
source {LIB}/deploy-common.sh
source {LIB}/deploy-state.sh
REPO_DIR={repo}
OPENCLAW_LAST_DEPLOYED_REF=refs/lifekit/last-deployed
DEPLOY_COMPLETE=0
DEPLOY_ASSERTIONS_REPORTED=0
cd {repo}
{"".join(f"fail_later {f!r}" + chr(10) for f in failures)}
{cut(INSTALLED_FROM, INSTALLED_TO)}
{cut(CLOSING_FROM, CLOSING_TO)}
"""
    proc = subprocess.run(
        ["bash", "-c", script],
        env={
            **os.environ,
            "LIFEKIT_DEPLOY_STATE": str(state),
            "GITHUB_ACTIONS": "true",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return proc, state, repo


def test_only_host_steps_pending_ends_complete_in_needs_host_step(tmp_path):
    proc, state, repo = run_end(tmp_path, [HOST, DEPLOY_STEP], status=1)
    assert proc.returncode == 0, proc.stderr
    assert "deploy complete - needs host step (2 installer(s)" in proc.stdout
    assert HOST["command"] in proc.stderr  # the exact command is in the log
    assert "::warning title=Deploy needs host step::" in proc.stdout
    doc = json.loads(state.read_text())
    assert doc["state"] == "needs-host-step" and doc["failures"] == []
    assert doc["steps"] == [HOST, DEPLOY_STEP] and isinstance(doc["at"], int)
    assert len(doc["commit"]) == 40
    # The deploy completed, so the OpenClaw gate advances.
    ref = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "refs/lifekit/last-deployed"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ref.stdout.strip() == doc["commit"]


def test_a_current_install_ends_ok(tmp_path):
    proc, state, _ = run_end(tmp_path, [], status=0)
    assert proc.returncode == 0, proc.stderr
    assert "✓ deploy complete." in proc.stdout and "needs host step" not in proc.stdout
    assert json.loads(state.read_text())["state"] == "ok"


def test_a_no_root_installer_left_behind_is_a_host_step(tmp_path):
    # Issue 845: the deploy already ran every no-root installer, so one still
    # behind did not complete there; it ends in needs-host-step, never failed.
    proc, state, _ = run_end(tmp_path, [DEPLOY_STEP], status=1)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(state.read_text())["state"] == "needs-host-step"
    assert "its installer did not complete in this deploy" in proc.stderr
    assert DEPLOY_STEP["command"] in proc.stderr


def test_an_unreadable_stamp_read_is_not_a_host_step(tmp_path):
    proc, state, _ = run_end(tmp_path, [HOST], status=2)
    assert proc.returncode == 0, proc.stderr
    assert "drift undetermined" in proc.stderr
    assert json.loads(state.read_text())["state"] == "ok"


def test_another_failed_assertion_stays_a_hard_failure_even_with_host_steps(tmp_path):
    proc, state, repo = run_end(
        tmp_path, [HOST], status=1, failures=["doc-door install failed"]
    )
    assert proc.returncode == 1
    assert "post-deploy assertions failed" in proc.stdout
    assert "doc-door install failed" in proc.stderr
    doc = json.loads(state.read_text())
    assert doc["state"] == "failed" and doc["failures"] == ["doc-door install failed"]
    assert doc["steps"] == [HOST]
    # A failed deploy never advances the OpenClaw gate.
    ref = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "rev-parse",
            "--verify",
            "-q",
            "refs/lifekit/last-deployed",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ref.returncode != 0


def test_a_funnel_that_differs_from_its_declaration_is_one_more_host_step(tmp_path):
    # A path dropped or Funnel turned off by hand (the --set-path publish that
    # took :443 off Funnel) must not end in a plain green deploy.
    proc, state, _ = run_end(tmp_path, [HOST], status=1, funnel=1)
    assert proc.returncode == 0, proc.stderr
    assert "funnel stub --check" in proc.stdout
    assert "deploy complete - needs host step (2 installer(s)" in proc.stdout
    assert '"Public Funnel"' in proc.stderr and FUNNEL["command"] in proc.stderr
    doc = json.loads(state.read_text())
    assert doc["state"] == "needs-host-step" and doc["steps"] == [HOST, FUNNEL]
    sections = {
        line.removeprefix("### ")
        for line in (REPO / "docs/runbook.md").read_text().splitlines()
    }
    assert "Public Funnel" in sections


def test_a_funnel_step_already_listed_is_not_added_twice(tmp_path):
    # The declaration changed on main and the live Funnel differs from it:
    # installed-behind.sh already lists the step.
    proc, state, _ = run_end(tmp_path, [FUNNEL], status=1, funnel=1)
    assert proc.returncode == 0, proc.stderr
    assert "deploy complete - needs host step (1 installer(s)" in proc.stdout
    assert json.loads(state.read_text())["steps"] == [FUNNEL]


def test_a_funnel_it_cannot_compare_leaves_the_end_state_alone(tmp_path):
    proc, state, _ = run_end(tmp_path, [], status=0, funnel=2)
    assert proc.returncode == 0, proc.stderr
    assert "public Funnel: could not compare the live Funnel" in proc.stderr
    doc = json.loads(state.read_text())
    assert doc["state"] == "ok" and doc["steps"] == []


def write_state(tmp_path, *args):
    script = f"""
set -euo pipefail
source {LIB}/deploy-common.sh
source {LIB}/deploy-state.sh
deploy_state_write {' '.join(args)}
"""
    return subprocess.run(
        ["bash", "-c", script],
        env={**os.environ, "LIFEKIT_DEPLOY_STATE": str(tmp_path / "gone/state.json")},
        capture_output=True,
        text=True,
        check=False,
    )


def test_an_unwritable_state_file_warns_and_never_fails_the_deploy(tmp_path):
    proc = write_state(tmp_path, "failed")
    assert proc.returncode == 0
    assert "cannot write" in proc.stderr
    assert not list(tmp_path.glob("gone*"))


def test_a_missing_steps_file_is_an_empty_list(tmp_path):
    (tmp_path / "gone").mkdir()
    proc = write_state(tmp_path, "failed", "''", "'one'", "'two words'")
    assert proc.returncode == 0, proc.stderr
    doc = json.loads((tmp_path / "gone/state.json").read_text())
    assert doc["steps"] == [] and doc["failures"] == ["one", "two words"]
    assert oct((tmp_path / "gone/state.json").stat().st_mode & 0o777) == "0o644"


def test_the_exit_trap_says_assertions_failed_not_that_steps_did_not_run():
    # The 2026-12-02 logs claimed "Every step after that one did NOT run" for a
    # deploy that had run every step (#844).
    assert "Every step ran; the post-deploy assertions listed above failed." in DEPLOY
    assert "DEPLOY_ASSERTIONS_REPORTED=1" in DEPLOY
