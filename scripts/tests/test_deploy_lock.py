"""The OpenClaw bump rehearsal never copies the live state while a deploy runs,
and a deploy waits for that copy only.

The rehearsal used to share deploy.yml's concurrency group to stay off a
running deploy, and a pull request's rehearsal cancelled main's pending Deploy
run 51739410984 that way (test_workflow_concurrency.py). Both scripts now take
one host lock instead (scripts/lib/deploy-lock.sh). The rehearsal held it for
its whole run, and on 2026-12-28 main's Deploy run 52398988659 waited 47 minutes
behind a pull request's rehearsal (run 52396609718); the need since is that a
merge reaches the box within minutes while a rehearsal runs, so the rehearsal
holds the lock only while it reads the live state. Each test holds a lock the
way the other script does while it runs, or probes it the way a deploy starting
at that moment would, and runs the script under test against stubs: the
rehearsal's rig of test_rehearse_openclaw_bump.py and the scratch deploy of
test_deploy_openclaw.py.
"""

# ruff: noqa: F401, F811 - the shared fixtures are imported, then named as arguments
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from test_deploy_openclaw import env, full_deploy
from test_rehearse_openclaw_bump import command, docker_calls, rig, run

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


def test_a_rehearsal_waits_for_a_running_deploy_before_it_reads_the_live_state(rig):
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
        while waiting and not waiting.startswith("deploy lock: waiting "):
            waiting = rehearsal.stderr.readline()
        # The script blocks on the lock right after this line, so nothing it
        # does next can have happened before the release below.
        assert f"for {lock}, held by deploy.sh pid " in waiting
        # The image is built (a bump's uncached build holds no deploy back),
        # but no container has run and nothing of the live state is copied yet.
        assert [c.split()[0] for c in docker_calls(rig)] == ["compose", "build"]
        assert rig["rsync_log"].read_text() == ""
    finally:
        release(deploy)
    out, err = rehearsal.communicate(timeout=120)
    assert rehearsal.returncode == 0, err
    assert "GREEN" in out


# Stands in front of a stub and, before running it, tries the host lock the way
# a deploy starting at that moment would: its own open of the file, so a lock
# the rehearsal holds on fd 9 (which the stub inherits) still refuses it.
LOCK_PROBE = """#!/bin/sh
if flock -n "$LIFEKIT_DEPLOY_LOCK" true; then state=free; else state=held; fi
printf '%s %s %s\\n' "$state" "{name}" "$*" >> "$LOCK_PROBE_LOG"
{before}
exec "{real}" "$@"
"""

# The first doctor --fix on the copy fails the way a snapshot torn mid-write does.
TORN_ONCE = """case " $* " in
  *" doctor --fix "*)
    if [ ! -e "$LOCK_PROBE_LOG.torn" ]; then
      touch "$LOCK_PROBE_LOG.torn"; echo "Error: database is locked"; exit 1
    fi ;;
esac"""


def probed_run(rig, torn=False):
    """Run the rehearsal with every docker, rsync and canary call probing the lock;
    returns the run and its (state, tool, args) probes in call order."""
    probe_dir = rig["tmp"] / "probe"
    probe_dir.mkdir()
    for name, before in (
        ("docker", TORN_ONCE if torn else ""),
        ("rsync", ""),
        ("canary-runner", ""),
    ):
        wrapper = probe_dir / name
        wrapper.write_text(
            LOCK_PROBE.format(name=name, before=before, real=rig["bin"] / name)
        )
        wrapper.chmod(0o755)
    log = rig["tmp"] / "lock-probe.log"
    # A secret dir that exists, so each copy is the same three rsyncs on any host.
    secret_dir = rig["tmp"] / "secret-key"
    secret_dir.mkdir()
    r = run(
        rig,
        extra_env={
            "LIFEKIT_DEPLOY_LOCK": str(rig["tmp"] / "deploy.lock"),
            "OPENCLAW_AUTH_PROFILE_SECRET_DIR": str(secret_dir),
            "LOCK_PROBE_LOG": str(log),
            "PATH": f"{probe_dir}:{rig['bin']}:{os.environ['PATH']}",
            "AGENT_CANARY_RUNNER": str(probe_dir / "canary-runner"),
            "GUIDANCE_PROBE_RUNNER": str(rig["bin"] / "guidance-runner"),
        },
    )
    probes = [tuple(line.split(" ", 2)) for line in log.read_text().splitlines()]
    return r, probes


def test_a_deploy_waits_for_the_rehearsals_copy_not_for_the_rest_of_it(rig):
    r, probes = probed_run(rig)
    assert r.returncode == 0, r.stderr
    assert "GREEN" in r.stdout
    tools = [tool for _, tool, _ in probes]
    last_copy = len(tools) - 1 - tools[::-1].index("rsync")
    assert [state for state, tool, _ in probes if tool == "rsync"] == ["held"] * 3
    assert [state for state, _, args in probes if args.startswith("build ")] == ["free"]
    after = probes[last_copy + 1 :]
    # Past the copy: the doctor passes, the probe gateway, the mail gate probe
    # and every agent canary run while a deploy could take the lock.
    assert any("doctor --fix" in args for _, _, args in after)
    assert any(tool == "canary-runner" for _, tool, _ in after)
    assert {state for state, _, _ in after} == {"free"}


def test_the_re_copy_after_a_torn_snapshot_takes_the_lock_again(rig):
    r, probes = probed_run(rig, torn=True)
    assert r.returncode == 0, r.stderr
    assert "torn SQLite snapshot suspected; re-copying once" in r.stderr
    # Both copies (state, workspace and secret dir each) read the live state
    # under the lock; both doctor passes on the copy run without it.
    assert [state for state, tool, _ in probes if tool == "rsync"] == ["held"] * 6
    fixes = [state for state, _, args in probes if " doctor --fix " in f" {args} "]
    assert fixes[:2] == ["free", "free"]


def test_a_second_rehearsal_waits_for_the_first_and_builds_nothing(rig):
    # Two rehearsals share the one rehearsal tag: the second's build would move
    # it under the first, and the first's exit would remove it from the second.
    lock = rig["tmp"] / "rehearsal.lock"
    first = subprocess.Popen(
        ["flock", str(lock), "sh", "-c", "echo held; read -r _"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert first.stdout.readline() == "held\n"
    try:
        r = run(
            rig,
            extra_env={
                "LIFEKIT_REHEARSAL_LOCK": str(lock),
                "LIFEKIT_DEPLOY_LOCK_WAIT": "1",
            },
        )
    finally:
        release(first)
    assert r.returncode == 1
    assert (
        f"rehearsal lock: {lock} stayed held for 1s; this rehearsal did not start"
        in r.stderr
    )
    assert docker_calls(rig) == []
    assert not rig["dest"].exists()


def test_a_deploy_started_during_a_rehearsals_copy_stops_before_its_pull(env, tmp_path):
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
