"""Behaviour of scripts/tmp-scratch-policy.sh, run as a subprocess against temp paths.

The sweep reads a process table from PROC_ROOT; tests point it at a directory
of fabricated /proc-shaped entries (fd/cwd/exe symlinks pointing straight at
the target files), so "held open by a live process" is asserted from a
process table the test built deterministically, not from real kernel /proc
state tied to a spawned process's scheduling — a real `sleep` subprocess is
CPU-starved and reaped unpredictably on a busy runner (#213's flake).
"""

from __future__ import annotations

import itertools
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/tmp-scratch-policy.sh"


def run(*args, env=None):
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        env={**os.environ, **(env or {})},
        capture_output=True,
        text=True,
        check=False,
    )


class FakeProcess:
    """A fabricated /proc/<pid> entry standing in for a live process."""

    def __init__(self, entry_dir):
        self._entry_dir = entry_dir

    def kill(self):
        shutil.rmtree(self._entry_dir, ignore_errors=True)

    def wait(self):
        pass


@pytest.fixture
def procs(tmp_path):
    root = tmp_path / "proc"
    root.mkdir()
    pids = itertools.count(1)

    def hold(*, stdin=None, cwd=None):
        entry = root / str(next(pids))
        (entry / "fd").mkdir(parents=True)
        (entry / "cwd").symlink_to(cwd if cwd is not None else tmp_path)
        (entry / "exe").symlink_to("/bin/true")
        if stdin is not None:
            (entry / "fd" / "0").symlink_to(getattr(stdin, "name", stdin))
        return FakeProcess(entry)

    hold.root = root
    return hold


def scratch_tree(tmp_path):
    scratch = tmp_path / "scratch"
    for name in ("abandoned", "open-file", "cwd"):
        (scratch / name).mkdir(parents=True)
        (scratch / name / "data").write_text("x")
    return scratch


def test_sweep_keeps_scratch_a_live_process_holds_and_removes_the_rest(tmp_path, procs):
    scratch = scratch_tree(tmp_path)
    with open(scratch / "open-file" / "data") as held:
        holder = procs(stdin=held)
    procs(cwd=scratch / "cwd")
    env = {
        "SCRATCH_ROOT": str(scratch),
        "PROC_ROOT": str(procs.root),
        "TMP_SCRATCH_AGE_DAYS": "0",
    }

    result = run("--sweep", env=env)

    assert result.returncode == 0, result.stderr
    assert not (scratch / "abandoned").exists()
    assert (scratch / "open-file" / "data").exists()
    assert (scratch / "cwd").exists()

    holder.kill()
    holder.wait()
    assert run("--sweep", env=env).returncode == 0
    assert not (scratch / "open-file").exists()
    assert (scratch / "cwd").exists()


def test_sweep_keeps_recently_written_scratch(tmp_path, procs):
    scratch = scratch_tree(tmp_path)

    env = {"SCRATCH_ROOT": str(scratch), "PROC_ROOT": str(procs.root)}
    result = run("--sweep", env=env)

    assert result.returncode == 0, result.stderr
    assert (scratch / "abandoned").exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any fd table")
def test_sweep_removes_nothing_when_a_process_table_is_unreadable(tmp_path, procs):
    scratch = scratch_tree(tmp_path)
    unreadable = procs.root / "1" / "fd"
    unreadable.mkdir(parents=True)
    unreadable.chmod(0)
    try:
        env = {
            "SCRATCH_ROOT": str(scratch),
            "PROC_ROOT": str(procs.root),
            "TMP_SCRATCH_AGE_DAYS": "0",
        }
        result = run("--sweep", env=env)
    finally:
        unreadable.chmod(0o700)

    assert result.returncode == 2
    assert (scratch / "abandoned").exists()


@pytest.fixture
def converged(tmp_path):
    """Apply the policy to temp paths with systemctl stubbed as enabled + masked."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "systemctl"
    stub.write_text(
        "#!/bin/sh\n"
        'case "$1 $2" in\n'
        '  "is-enabled tmp.mount") echo masked ;;\n'
        '  "is-enabled lifekit-tmp-scratch-sweep.timer") echo enabled ;;\n'
        "esac\n"
    )
    stub.chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "TMPFILES_DROPIN": str(tmp_path / "tmpfiles.d/lifekit-tmp-scratch.conf"),
        "SWEEP_UNIT_DIR": str(tmp_path / "systemd"),
        "SWEEP_BIN": str(tmp_path / "bin-root/lifekit-tmp-scratch-sweep.sh"),
        "SWEEP_REPO_COPY": str(SCRIPT),
    }
    applied = run(env={**env, "SCRATCH_ROOT": str(REPO)})
    assert applied.returncode == 0, applied.stderr
    return env


def fstype(path):
    out = subprocess.run(
        ["findmnt", "-no", "FSTYPE", "-T", str(path)], capture_output=True, text=True
    )
    return out.stdout.strip()


def test_check_passes_on_disk_backed_directory_that_is_not_a_mountpoint(converged):
    target = REPO / "scripts"
    if fstype(target) in ("", "tmpfs"):
        pytest.skip("repository checkout is not on a disk filesystem")

    result = run("--check", env={**converged, "SCRATCH_ROOT": str(target)})

    assert result.returncode == 0, result.stdout
    assert f"live filesystem: {fstype(target)}" in result.stdout


def test_check_fails_while_scratch_is_still_live_on_tmpfs(converged):
    if fstype("/dev/shm") != "tmpfs":
        pytest.skip("no tmpfs mount to point at")

    result = run("--check", env={**converged, "SCRATCH_ROOT": "/dev/shm"})

    assert result.returncode == 1, result.stdout


def test_check_is_undetermined_only_when_nothing_else_is_wrong(converged, tmp_path):
    missing = str(tmp_path / "does-not-exist")

    assert run("--check", env={**converged, "SCRATCH_ROOT": missing}).returncode == 2

    Path(converged["TMPFILES_DROPIN"]).write_text("q /tmp 1777 root root 1d\n")
    assert run("--check", env={**converged, "SCRATCH_ROOT": missing}).returncode == 1


def test_sweep_keeps_a_held_entry_too_large_to_scan_in_one_pipe_buffer(tmp_path, procs):
    scratch = tmp_path / "scratch"
    big = scratch / "big"
    (big / "files").mkdir(parents=True)
    for i in range(10000):
        (big / "files" / str(i)).touch()
    procs(cwd=big)
    env = {
        "SCRATCH_ROOT": str(scratch),
        "PROC_ROOT": str(procs.root),
        "TMP_SCRATCH_AGE_DAYS": "0",
    }

    result = run("--sweep", env=env)

    assert result.returncode == 0, result.stderr
    assert big.exists()


def test_apply_installs_a_runnable_sweep_copy_that_check_tracks(converged, tmp_path):
    sweep_bin = Path(converged["SWEEP_BIN"])
    target = REPO / "scripts"
    if fstype(target) in ("", "tmpfs"):
        pytest.skip("repository checkout is not on a disk filesystem")
    env = {**converged, "SCRATCH_ROOT": str(target)}

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    swept = subprocess.run(
        [str(sweep_bin), "--sweep"],
        env={**os.environ, "SCRATCH_ROOT": str(scratch), "PROC_ROOT": str(scratch)},
        capture_output=True,
        text=True,
    )
    assert swept.returncode == 0, swept.stderr

    sweep_bin.write_text("#!/bin/sh\nexit 0\n")
    assert run("--check", env=env).returncode == 1

    sweep_bin.unlink()
    assert run("--check", env=env).returncode == 1

    assert run(env=env).returncode == 0
    assert run("--check", env=env).returncode == 0


def run_installed(env, *args):
    return subprocess.run(
        [env["SWEEP_BIN"], *args],
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        check=False,
    )


# The bug: the installed copy's own --check compared the file with itself, so it
# read "matches" after the installed copy had drifted from the repository.
def test_installed_copy_check_reports_drift_from_the_repository_copy(converged):
    env = {**converged, "SCRATCH_ROOT": str(REPO)}
    sweep_bin = Path(converged["SWEEP_BIN"])
    with sweep_bin.open("a") as f:
        f.write("# a line the repository copy does not have\n")

    result = run_installed(env, "--check")

    assert result.returncode == 1, result.stdout
    assert (
        f"  {sweep_bin}: present but does not match the repository content"
        in result.stdout
    )


def test_installed_copy_without_a_repository_copy_cannot_check_but_still_sweeps(
    converged, tmp_path
):
    missing = str(tmp_path / "no-checkout" / "tmp-scratch-policy.sh")
    scratch = tmp_path / "scratch"
    (scratch / "abandoned").mkdir(parents=True)
    env = {
        **converged,
        "SWEEP_REPO_COPY": missing,
        "SCRATCH_ROOT": str(scratch),
        "PROC_ROOT": str(tmp_path / "no-processes"),
        "TMP_SCRATCH_AGE_DAYS": "0",
    }
    (tmp_path / "no-processes").mkdir()

    check = run_installed(env, "--check")
    swept = run_installed(env, "--sweep")

    assert check.returncode == 2, check.stdout
    assert f"no repository copy at {missing}" in check.stderr
    assert "matches" not in check.stdout
    assert swept.returncode == 0, swept.stderr
    assert not (scratch / "abandoned").exists()


def test_install_run_from_the_installed_copy_writes_the_repository_copy(converged):
    env = {**converged, "SCRATCH_ROOT": str(REPO)}
    sweep_bin = Path(converged["SWEEP_BIN"])
    with sweep_bin.open("a") as f:
        f.write("# a line the repository copy does not have\n")

    result = run_installed(env)

    assert result.returncode == 0, result.stderr
    assert sweep_bin.read_bytes() == SCRIPT.read_bytes()
