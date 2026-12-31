"""The VPS checkout stays fetchable by both accounts that run git in it
(deploy_repo_share and deploy_check_repo_owner in scripts/lib/deploy-common.sh).

Intent (the task that added them, after git run as the admin account left files
it owned in the checkout's .git and the deploy's fetch failed): "Set
core.sharedRepository=group with 2775 object dirs so it cannot fail that way,
and add a deploy-time check that fails when find .git -not -user lifekit prints
anything."

The deploy runner's umask is 022, so every fetch runs under it here. The tests
use real git repositories in tmp_path; only deploy.sh's end-to-end run takes the
stub git of test_deploy_openclaw.py. One account cannot own a file as another
without root, so the failing check names an account other than the test's own.
"""

# ruff: noqa: F401, F811 - the shared fixtures are imported, then named as arguments
from __future__ import annotations

import os
import pwd
import stat
import subprocess
from pathlib import Path

from test_deploy_openclaw import env, full_deploy

REPO = Path(__file__).resolve().parents[2]
LIB = REPO / "scripts/lib/deploy-common.sh"
GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
    "GIT_CONFIG_GLOBAL": "/dev/null",
}
SHARED_DIR = 0o2775
ME = pwd.getpwuid(os.getuid()).pw_name
# An account that owns none of the test's files: root, or nobody under a root runner.
OTHER = "0" if os.getuid() != 0 else "65534"


def sh(script: str, cwd: Path | None = None, **extra) -> subprocess.CompletedProcess:
    """Run bash under the deploy runner's umask."""
    return subprocess.run(
        ["bash", "-c", f"umask 022\n{script}"],
        cwd=cwd,
        env={**GIT_ENV, **extra},
        capture_output=True,
        text=True,
        check=False,
    )


def push_commit(seed: Path, files: int, tag: str) -> None:
    for i in range(files):
        (seed / f"{tag}-{i}").write_text(f"{tag} {i}\n")
    r = sh(
        f"git add -A && git commit -qm {tag} && git push -q origin HEAD:main",
        cwd=seed,
    )
    assert r.returncode == 0, r.stderr


def checkout(tmp_path: Path) -> tuple[Path, Path]:
    """An origin with one commit and a clone of it, made as the deploy runner makes one."""
    origin, seed, repo = tmp_path / "origin.git", tmp_path / "seed", tmp_path / "stack"
    assert sh(f"git init -q --bare -b main {origin}").returncode == 0
    assert sh(f"git clone -q {origin} {seed}").returncode == 0
    push_commit(seed, 3, "base")
    assert sh(f"git clone -q {origin} {repo}").returncode == 0
    return seed, repo


def run_lib(repo: Path, call: str, owner: str = ME) -> subprocess.CompletedProcess:
    return sh(
        f"source {LIB}\n{call}\nprintf 'failures=%s\\n' \"${{#DEPLOY_FAILURES[@]}}\"",
        REPO_DIR=str(repo),
        LIFEKIT_USER=owner,
    )


def modes(git_dir: Path):
    """(path, mode) of every directory, and of every file git leaves writable."""
    dirs, writable = [], []
    for root, dnames, fnames in os.walk(git_dir):
        dirs += [(Path(root, d), Path(root, d).stat().st_mode) for d in dnames]
        for f in fnames:
            m = Path(root, f).stat().st_mode
            if m & stat.S_IWUSR:
                writable.append((Path(root, f), m))
    return dirs + [(git_dir, git_dir.stat().st_mode)], writable


def shared_modes_missing(git_dir: Path) -> list[str]:
    """Each directory not 2775 and each file git left writable that is not group-writable."""
    dirs, writable = modes(git_dir)
    return [str(p) for p, m in dirs if m & 0o7777 != SHARED_DIR] + [
        str(p) for p, m in writable if not m & stat.S_IWGRP
    ]


def test_the_deploys_pull_shares_the_checkout_and_the_next_fetch_keeps_it_shared(
    tmp_path,
):
    seed, repo = checkout(tmp_path)
    git_dir = repo / ".git"
    assert shared_modes_missing(git_dir), "the clone is already shared"

    # Fewer objects than git's unpackLimit (100), as a merge's fetch brings, so
    # they land loose in object directories the next account must write into.
    push_commit(seed, 40, "merge1")
    r = run_lib(repo, f"cd {repo}\ndeploy_pull_ref --exact")
    assert r.returncode == 0, r.stdout + r.stderr
    assert sh("git config --get core.sharedRepository", cwd=repo).stdout == "group\n"
    assert shared_modes_missing(git_dir) == []
    assert (git_dir / "FETCH_HEAD").stat().st_mode & stat.S_IWGRP

    # The admin account's fetch, under the same umask.
    push_commit(seed, 40, "merge2")
    fetched = sh("git fetch -q origin main", cwd=repo)
    assert fetched.returncode == 0, fetched.stderr
    assert shared_modes_missing(git_dir) == []
    loose = list((git_dir / "objects").glob("??/*"))
    assert len(loose) > 80
    assert {p.stat().st_mode & 0o777 for p in loose} == {0o444}


def test_the_check_passes_when_the_deploy_account_owns_every_path(tmp_path):
    _, repo = checkout(tmp_path)
    r = run_lib(repo, "deploy_check_repo_owner")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines()[-1] == "failures=0"
    assert "checkout ownership" not in r.stderr


def test_the_check_fails_the_run_when_find_prints_a_path_another_account_owns(
    tmp_path,
):
    _, repo = checkout(tmp_path)
    paths = sum(len(d) + len(f) for _, d, f in os.walk(repo / ".git")) + 1
    r = run_lib(repo, "deploy_check_repo_owner", owner=OTHER)
    assert r.stdout.splitlines()[-1] == "failures=1"
    assert (
        f"checkout ownership: find {repo}/.git -not -user {OTHER} printed {paths} line(s)"
        in r.stderr
    )
    assert f"sudo chown -R {OTHER}:{OTHER} {repo}/.git" in r.stderr
    assert f"  {repo}/.git\n" in r.stderr


def test_the_check_counts_an_error_of_find_as_a_finding(tmp_path):
    _, repo = checkout(tmp_path)
    r = run_lib(repo, "deploy_check_repo_owner", owner="no-such-account")
    assert r.stdout.splitlines()[-1] == "failures=1"
    assert "printed 1 line(s)" in r.stderr


def test_the_platform_deploy_turns_red_on_a_path_the_deploy_account_does_not_own(
    env, tmp_path
):
    (tmp_path / "repo/.git").mkdir(parents=True)
    r, _, _ = full_deploy({**env, "LIFEKIT_USER": OTHER}, tmp_path)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "post-deploy assertions failed" in r.stdout
    assert (
        f"checkout ownership: find {tmp_path}/repo/.git -not -user {OTHER}" in r.stderr
    )
