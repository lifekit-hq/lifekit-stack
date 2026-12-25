"""The OpenClaw bump rehearsal and the deploy never run on the box at once.

The rehearsal used to share deploy.yml's concurrency group to stay off a
running deploy, and a pull request's rehearsal cancelled main's pending Deploy
run 51739410984 that way (test_workflow_concurrency.py). Both scripts now take
one host lock instead (scripts/lib/deploy-lock.sh). Each test holds the lock
with that library, the way the other script does while it runs, and starts the
script under test against stubs: the rehearsal's rig of
test_rehearse_openclaw_bump.py and the scratch deploy of test_deploy_openclaw.py.
"""

# ruff: noqa: F401, F811 - the shared fixtures are imported, then named as arguments
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from test_deploy_openclaw import env, full_deploy
from test_rehearse_openclaw_bump import command, docker_calls, rig

LOCK_LIB = Path(__file__).resolve().parents[2] / "scripts/lib/deploy-lock.sh"


def hold_lock(lock: Path, holder: str) -> subprocess.Popen:
    """Take the host lock as `holder` (its $0) and keep it until release()."""
    proc = subprocess.Popen(
        [
            "bash",
            "-c",
            'source "$1"; deploy_lock_acquire; echo held; read -r _',
            holder,
            str(LOCK_LIB),
        ],
        env={**os.environ, "LIFEKIT_DEPLOY_LOCK": str(lock)},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout.readline() == "held\n"
    return proc


def release(proc: subprocess.Popen) -> None:
    proc.stdin.close()
    proc.wait(timeout=10)


def test_a_rehearsal_waits_for_a_running_deploy_then_runs(rig):
    lock = rig["tmp"] / "deploy.lock"
    deploy = hold_lock(lock, "deploy.sh")
    try:
        cmd, rehearsal_env = command(rig, extra_env={"LIFEKIT_DEPLOY_LOCK": str(lock)})
        rehearsal = subprocess.Popen(
            cmd,
            env=rehearsal_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        waiting = rehearsal.stderr.readline()
        # The script blocks on the lock right after this line, so nothing it
        # does next can have happened before the release below.
        assert waiting.startswith("deploy lock: waiting ")
        assert f"for {lock}, held by deploy.sh pid " in waiting
        assert docker_calls(rig) == []
        assert not rig["dest"].exists()
    finally:
        release(deploy)
    out, err = rehearsal.communicate(timeout=120)
    assert rehearsal.returncode == 0, err
    assert any(call.startswith("build ") for call in docker_calls(rig))
    assert "GREEN" in out


def test_a_deploy_started_during_a_rehearsal_stops_before_its_pull(env, tmp_path):
    lock = tmp_path / "deploy.lock"
    rehearsal = hold_lock(lock, "rehearse-openclaw-bump.sh")
    try:
        result, trace, _ = full_deploy(
            {**env, "LIFEKIT_DEPLOY_LOCK": str(lock), "LIFEKIT_DEPLOY_LOCK_WAIT": "1"},
            tmp_path,
        )
    finally:
        release(rehearsal)
    assert result.returncode == 1
    assert "held by rehearse-openclaw-bump.sh pid " in result.stderr
    assert (
        f"deploy lock: {lock} stayed held for 1s; deploy.sh did not start"
        in result.stderr
    )
    assert "git pull" not in result.stdout
    assert trace == []
