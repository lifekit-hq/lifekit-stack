"""nm-heavy-slot.sh takes one of two shared flock slots, waits while both are held,
and passes the command's exit status through. Validation runs in the projects that
call it through this wrapper depend on all three."""

from __future__ import annotations

import fcntl
import os
import subprocess
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/nm-heavy-slot.sh"


def run_wrapper(lock_dir, *cmd):
    return subprocess.run(
        ["sh", str(SCRIPT), *cmd],
        env={**os.environ, "NM_HEAVY_LOCK_DIR": str(lock_dir)},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def hold(lock_dir, n):
    fd = os.open(lock_dir / f"nm-heavy.{n}.lock", os.O_CREAT | os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def test_exit_status_passes_through(tmp_path):
    r = run_wrapper(tmp_path, "sh", "-c", "exit 3")
    assert r.returncode == 3, r.stderr


def test_runs_on_the_free_slot_while_the_other_is_held(tmp_path):
    fd = hold(tmp_path, 1)
    try:
        marker = tmp_path / "ran"
        r = run_wrapper(tmp_path, "touch", str(marker))
        assert r.returncode == 0, r.stderr
        assert marker.exists()
    finally:
        os.close(fd)


def test_waits_while_both_slots_are_held_then_runs(tmp_path):
    fd1 = hold(tmp_path, 1)
    fd2 = hold(tmp_path, 2)
    marker = tmp_path / "ran"
    proc = subprocess.Popen(
        ["sh", str(SCRIPT), "touch", str(marker)],
        env={**os.environ, "NM_HEAVY_LOCK_DIR": str(tmp_path)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        time.sleep(1.5)
        assert proc.poll() is None, "wrapper must wait while both slots are held"
        assert not marker.exists(), "command must not start before a slot frees"
        fcntl.flock(fd1, fcntl.LOCK_UN)
        os.close(fd1)
        fd1 = None
        _, err = proc.communicate(timeout=60)
        assert proc.returncode == 0, err
        assert marker.exists()
    finally:
        if fd1 is not None:
            os.close(fd1)
        os.close(fd2)
        if proc.poll() is None:
            proc.kill()
