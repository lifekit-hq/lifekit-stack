"""The deploy installs every no-root host component itself (issue 845).

scripts/release-gauge/deploy-installs.txt lists, in order, the components whose
installer needs no root; deploy.sh runs scripts/release-gauge/deploy-install.sh
after the reset, which installs each of them that is behind main or unstamped,
then the installed host components report lists what is left as one batched
"needs host step" block. The real repo's split is read through
installed-behind.sh, its consumer; the deploy path runs against stub installers
in a scratch checkout, through the real installed-behind.sh, release gauge and
install-stamp.sh, and the deploy.sh blocks cut out by their marker comments
(as in test_deploy_state.py).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
GAUGE = REPO / "scripts/release-gauge"
DEPLOY = (REPO / "scripts/deploy.sh").read_text()
LIB = REPO / "scripts/lib"

INSTALL_FROM = 'say "host components the deploy installs (no root)"'
INSTALL_TO = "# ─── Cron declarations: every declared job matches what runs live"
INSTALLED_FROM = 'say "installed host components (host fact, report-only)"'
INSTALLED_TO = "# ─── Identity provider: host facts, report-only"
CLOSING_FROM = (
    'if (( ${#DEPLOY_FAILURES[@]} )); then\n  say "post-deploy assertions failed"'
)
CLOSING_TO = '\n}\n\nmain "$@"'

# Installers that run as the admin account in its own home, never as the
# deploy account and never under sudo.
ADMIN_ACCOUNT = {"user-skills", "yt-tunnel"}


def rows(path: Path) -> list[str]:
    return [
        line.split()[0]
        for line in path.read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


# --- the split of the real components ------------------------------------------


def test_every_real_component_is_a_deploy_install_or_a_host_step(tmp_path):
    # With no stamps every component is due, so installed-behind.sh classifies
    # each one: `deploy` exactly for the deploy-installs.txt lines, `host` for
    # the rest of components.txt, never `unknown`.
    listed = rows(GAUGE / "deploy-installs.txt")
    assert len(listed) == len(set(listed))
    steps = tmp_path / "steps.json"
    nogh = tmp_path / "nogh"
    nogh.mkdir()
    (nogh / "gh").write_text("#!/bin/sh\nexit 99\n")
    (nogh / "gh").chmod(0o755)
    (tmp_path / "installed").mkdir()
    proc = subprocess.run(
        ["bash", str(GAUGE / "installed-behind.sh"), str(REPO)],
        env={
            **os.environ,
            "PATH": f"{nogh}:{os.environ['PATH']}",
            "LIFEKIT_INSTALLED_DIR": str(tmp_path / "installed"),
            "RELEASE_STACK_REF": "HEAD",
            "INSTALLED_STEPS_FILE": str(steps),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    kinds = {step["component"]: step["kind"] for step in json.loads(steps.read_text())}
    assert set(kinds) == set(rows(GAUGE / "components.txt"))
    assert {c for c, k in kinds.items() if k == "deploy"} == set(listed)
    assert set(kinds.values()) == {"deploy", "host"}
    assert ADMIN_ACCOUNT <= {c for c, k in kinds.items() if k == "host"}


# --- the deploy path against stub installers -------------------------------------

STAMP = 'bash "$(dirname "$0")/lib/install-stamp.sh"'
STUBS = {
    # No root, behind: installs and stamps.
    "scripts/ensure-good.sh": f'echo "good $OPENCLAW_CONFIG_DIR" >> "$RAN"\necho installed good\n{STAMP} good\n',
    # No root, current: never run.
    "scripts/ensure-current.sh": f'echo current >> "$RAN"\n{STAMP} current\n',
    # No root, fails: its output is shown, no stamp.
    "scripts/ensure-bad.sh": f'echo bad >> "$RAN"\necho "bad: the gateway is not up" >&2\nexit 3\n{STAMP} bad\n',
    # Root: listed with its exact command, never run.
    "scripts/root/install-root.sh": 'echo root >> "$RAN"\n[[ $EUID -eq 0 ]] || exit 1\n'
    ': "${ROOT_TOKEN:?}"\nbash "$(dirname "$0")/../lib/install-stamp.sh" root\n',
}
COMPONENTS = (
    "good scripts/ensure-good.sh\ncurrent scripts/ensure-current.sh\n"
    "bad scripts/ensure-bad.sh\nroot scripts/root\n"
)
# bad before good: the order is the file's, not the manifest's.
ORDER = "# order\nbad\ngood\ncurrent\n"


def git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@pytest.fixture
def box(tmp_path):
    """A scratch deploy checkout with the real gauge scripts and stub
    installers; `current` is stamped at HEAD, the rest are behind or unstamped."""
    repo = tmp_path / "stack"
    # Whole directories: installed-behind.sh calls whichever drift collector
    # the checkout ships, so the scratch checkout carries it by location.
    for rel in ("scripts/release-gauge", "scripts/host-gauge"):
        shutil.copytree(REPO / rel, repo / rel)
    (repo / "scripts/lib").mkdir()
    shutil.copy(LIB / "install-stamp.sh", repo / "scripts/lib/install-stamp.sh")
    for rel, text in STUBS.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + text)
    (repo / "scripts/release-gauge/components.txt").write_text(COMPONENTS)
    (repo / "scripts/release-gauge/deploy-installs.txt").write_text(ORDER)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "x")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    head = git(repo, "rev-parse", "HEAD")
    stamps = tmp_path / "installed"
    stamps.mkdir()
    (stamps / "current").write_text(
        json.dumps({"commit": head, "at": "2026-12-01T00:00:00Z"}) + "\n"
    )
    # gh must never be read: installed drift reads the stamps only.
    nogh = tmp_path / "nogh"
    nogh.mkdir()
    (nogh / "gh").write_text("#!/bin/sh\necho gh called >&2\nexit 99\n")
    (nogh / "gh").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{nogh}:{os.environ['PATH']}",
        "LIFEKIT_INSTALLED_DIR": str(stamps),
        "LIFEKIT_DEPLOY_STATE": str(tmp_path / "deploy-state.json"),
        "OPENCLAW_CONFIG_DIR": str(tmp_path / "openclaw"),
        "RAN": str(tmp_path / "ran"),
        "GITHUB_ACTIONS": "true",
    }
    return repo, stamps, head, env, tmp_path


def cut(start: str, end: str) -> str:
    a = DEPLOY.index(start)
    return DEPLOY[a : DEPLOY.index(end, a)]


def run_deploy_end(box):
    """deploy.sh from its install step through its closing block."""
    repo, _, _, env, _ = box
    script = f"""
set -euo pipefail
source {LIB}/deploy-common.sh
source {LIB}/deploy-state.sh
REPO_DIR={repo}
OPENCLAW_LAST_DEPLOYED_REF=refs/lifekit/last-deployed
DEPLOY_COMPLETE=0
DEPLOY_ASSERTIONS_REPORTED=0
cd {repo}
{cut(INSTALL_FROM, INSTALL_TO)}
{cut(INSTALLED_FROM, INSTALLED_TO)}
{cut(CLOSING_FROM, CLOSING_TO)}
"""
    return subprocess.run(
        ["bash", "-c", script], env=env, capture_output=True, text=True, check=False
    )


def test_the_deploy_installs_no_root_components_lists_root_and_failed_ones(box):
    repo, stamps, head, env, tmp_path = box
    proc = run_deploy_end(box)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "gh called" not in proc.stderr

    # No root, behind: installed in the file's order, with the deploy's env, and stamped.
    ran = (tmp_path / "ran").read_text().splitlines()
    assert ran == ["bad", f"good {tmp_path / 'openclaw'}"]
    assert json.loads((stamps / "good").read_text())["commit"] == head
    assert "→ installing good: bash scripts/ensure-good.sh" in proc.stdout
    assert "    installed good" in proc.stdout and "✓ good installed" in proc.stdout

    # Current: not run, stamp untouched.
    assert "current" not in ran

    # Failing: its output shown, no stamp, the deploy goes on.
    assert "    bad: the gateway is not up" in proc.stdout
    assert "✗ bad: its installer failed (exit 3, output above)" in proc.stderr
    assert not (stamps / "bad").exists()

    # Root: never run, listed with its exact command in the one batched block.
    assert not (stamps / "root").exists()
    block = proc.stderr[proc.stderr.index("needs host step: run these on the host") :]
    assert block.count("needs host step: run these") == 1
    root_cmd = 'sudo ROOT_TOKEN="<ROOT_TOKEN>" bash /srv/lifekit-stack/scripts/root/install-root.sh'
    assert f"    # root: no install stamp\n    {root_cmd}" in block
    assert (
        "    # bad: no install stamp; its installer did not complete in this deploy"
        " (failed or skipped, output above): fix that, then as the deploy account\n"
        "    bash /srv/lifekit-stack/scripts/ensure-bad.sh"
    ) in block
    assert block.index("# root:") < block.index("# bad:")  # root steps first

    # The deploy ends in needs-host-step for both, not failed.
    assert "deploy complete - needs host step (2 installer(s)" in proc.stdout
    doc = json.loads((tmp_path / "deploy-state.json").read_text())
    assert doc["state"] == "needs-host-step" and doc["failures"] == []
    assert {(s["component"], s["kind"]) for s in doc["steps"]} == {
        ("root", "host"),
        ("bad", "deploy"),
    }


def test_an_installer_that_exits_0_without_stamping_did_not_install(box):
    # A skip (no gateway, no workspace) exits 0 and writes no stamp: it is not
    # reported installed, and the closing block says it did not complete.
    repo, stamps, head, env, tmp_path = box
    (repo / "scripts/ensure-good.sh").write_text(
        '#!/usr/bin/env bash\necho good >> "$RAN"\n'
        "echo 'good: no workspace, skipping'\nexit 0\n"
        f"{STAMP} good\n"
    )
    git(repo, "commit", "-qam", "skip")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    proc = run_deploy_end(box)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "good" in (tmp_path / "ran").read_text().splitlines()
    assert "    good: no workspace, skipping" in proc.stdout
    assert "✓ good installed" not in proc.stdout
    assert (
        "✗ good: its installer ran but did not stamp (skipped, see output above)"
        in proc.stderr
    )
    assert not (stamps / "good").exists()
    block = proc.stderr[proc.stderr.index("needs host step: run these on the host") :]
    assert (
        "    # good: no install stamp; its installer did not complete in this deploy"
        " (failed or skipped, output above)"
    ) in block
    doc = json.loads((tmp_path / "deploy-state.json").read_text())
    assert doc["state"] == "needs-host-step"
    assert ("good", "deploy") in {(s["component"], s["kind"]) for s in doc["steps"]}


def test_a_deploy_with_only_no_root_components_due_ends_ok(box):
    repo, stamps, head, env, tmp_path = box
    (repo / "scripts/ensure-bad.sh").write_text(
        f"#!/usr/bin/env bash\nset -euo pipefail\n{STAMP} bad\n"
    )
    (repo / "scripts/release-gauge/components.txt").write_text(
        "good scripts/ensure-good.sh\ncurrent scripts/ensure-current.sh\n"
        "bad scripts/ensure-bad.sh\n"
    )
    git(repo, "commit", "-qam", "y")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    proc = run_deploy_end(box)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "every installed component is current with main" in proc.stdout
    assert "✓ deploy complete." in proc.stdout
    assert json.loads((tmp_path / "deploy-state.json").read_text())["state"] == "ok"
    for component in ("good", "bad"):
        stamp = json.loads((stamps / component).read_text())
        assert stamp["commit"] == git(repo, "rev-parse", "HEAD")


def test_nothing_due_runs_nothing(box):
    repo, stamps, head, env, tmp_path = box
    for component in ("good", "bad", "root"):
        (stamps / component).write_text((stamps / "current").read_text())
    proc = subprocess.run(
        ["bash", str(repo / "scripts/release-gauge/deploy-install.sh"), str(repo)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "every component the deploy installs is current" in proc.stdout
    assert not (tmp_path / "ran").exists()


def test_unreadable_stamps_install_nothing(box):
    repo, _, _, env, tmp_path = box
    (repo / "scripts/release-gauge/components.txt").write_text("Bad Name x\n")
    git(repo, "commit", "-qam", "broken")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    proc = subprocess.run(
        ["bash", str(repo / "scripts/release-gauge/deploy-install.sh"), str(repo)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    assert "installed nothing" in proc.stderr
    assert not (tmp_path / "ran").exists()


def test_a_hung_installer_is_killed_and_the_rest_still_run(box):
    repo, stamps, _, env, tmp_path = box
    (repo / "scripts/ensure-bad.sh").write_text(
        f"#!/usr/bin/env bash\nsleep 30\n{STAMP} bad\n"
    )
    proc = subprocess.run(
        ["bash", str(repo / "scripts/release-gauge/deploy-install.sh"), str(repo)],
        env={**env, "DEPLOY_INSTALL_TIMEOUT": "1"},
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert proc.returncode == 1
    assert "(killed after 1s)" in proc.stdout
    assert "✗ bad: its installer failed (exit 124" in proc.stderr
    assert "did not complete: bad" in proc.stderr
    assert (stamps / "good").exists() and not (stamps / "bad").exists()
