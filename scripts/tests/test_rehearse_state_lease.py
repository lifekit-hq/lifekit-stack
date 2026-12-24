"""scripts/rehearse-openclaw-bump.sh's retry past the transient sqlite-maintenance
lease on the copy's state database (openclaw/openclaw#196718): the lint, `config
validate` and the session-sqlite dry-run re-run while their output names the lease,
give up red after LINT_WAIT, and never retry a real failure.
"""

# ruff: noqa: F401, F811 - the shared fixtures are imported, then named as arguments
from __future__ import annotations

import json

import pytest
from test_rehearse_openclaw_bump import calls, docker_calls, rig, run

# What the doctor reports when its lint races the gateway's offline sqlite
# maintenance (seen on the 2026.12.2 rehearsal): a directory path, not a file.
MAINTENANCE_RACE = {
    "checkId": "core/doctor/memory-provenance",
    "severity": "warning",
    "message": "Memory provenance inspection failed for the kit workspace: Failed to "
    "open the plugin state database. OpenClaw state (state/openclaw.sqlite) is "
    "undergoing offline maintenance by sqlite-maintenance process 4242, started "
    "2026-12-04T09:56:40Z; retry when it finishes.",
    "path": "/home/node/.openclaw/agents/kit/workspace",
}
# The same lease race as a config read words it (the 2026.12.10 rehearsals,
# openclaw/openclaw#196718): the holder is a helper of the same CLI run.
SCHEMA_LOCK_MESSAGE = (
    "read failed at /home/node/.openclaw/openclaw.json: StateDatabaseAccessError: "
    "OpenClaw state has a schema lock held by sqlite-maintenance process 57, started "
    "2026-12-17T12:46:04.035Z; retry when it finishes. For update progress, run "
    "`openclaw update status --json`. Database: /home/node/.openclaw/state/openclaw.sqlite. "
    "holder 57 at d5a13d5839ac/pid-ns 4026534329, last renewed 0 s ago. "
    "The holder 57 is alive on this host, stop it first."
)
SCHEMA_LOCK_RACE = {
    "checkId": "core/doctor/final-config-validation",
    "severity": "error",
    "message": SCHEMA_LOCK_MESSAGE,
    "path": "<root>",
    "requirement": "valid-config",
}
# `config validate --json` (exit 1) on the same race.
VALIDATE_SCHEMA_LOCK = {
    "ok": False,
    "error": {
        "type": "cli_error",
        "message": "OpenClaw config is invalid: ~/.openclaw/openclaw.json",
    },
    "valid": False,
    "path": "/home/node/.openclaw/openclaw.json",
    "issues": [{"path": "<root>", "message": SCHEMA_LOCK_MESSAGE}],
}
# `doctor --session-sqlite dry-run` (exit 1) on the same race, as rehearsal run
# 51557039366 (2026.12.14) logged it: one error-level line, which the CLI
# writes to stderr, and nothing on stdout.
SESSION_SQLITE_SCHEMA_LOCK = (
    '{"time":"2026-12-24T09:47:30.147+00:00","level":"error","message":"OpenClaw state '
    "has a schema lock held by sqlite-maintenance process 47, started "
    "2026-12-24T09:47:30.044Z; retry when it finishes. For update progress, run "
    "`openclaw update status --json`. Database: /home/node/.openclaw/state/openclaw.sqlite. "
    "holder 47 at 9b426cef7791/pid-ns 4026534057, last renewed 0 s ago. "
    'The holder 47 is alive on this host, stop it first."}\n'
)


def lint_calls(rig):
    return [c for c in docker_calls(rig) if " doctor --json" in f" {c} "]


@pytest.mark.parametrize(
    "race",
    [MAINTENANCE_RACE, SCHEMA_LOCK_RACE],
    ids=["offline-maintenance", "schema-lock"],
)
def test_lint_waits_out_offline_state_maintenance(rig, race):
    (rig["state"] / "lint-busy.json").write_text(json.dumps({"findings": [race]}))
    out = run(
        rig,
        extra_env={
            "STUB_LINT_BUSY_CALLS": "2",
            "LINT_WAIT": "60",
            "LINT_POLL": "1",
        },
    )
    assert out.returncode == 0, out.stdout + out.stderr
    assert len(lint_calls(rig)) == 3  # two raced runs, then the clean one
    assert "retrying in 1s" in out.stderr
    assert "untolerated finding ids: -" in out.stdout
    assert "pointer_provenance=1" in out.stdout  # the verdict is the third run's


@pytest.mark.parametrize(
    ("race", "fid"),
    [
        (MAINTENANCE_RACE, "core/doctor/memory-provenance"),
        (SCHEMA_LOCK_RACE, "core/doctor/final-config-validation[valid-config]"),
    ],
    ids=["offline-maintenance", "schema-lock"],
)
def test_lint_that_never_leaves_maintenance_is_red_after_the_wait(rig, race, fid):
    (rig["state"] / "lint-busy.json").write_text(json.dumps({"findings": [race]}))
    out = run(
        rig,
        extra_env={
            "STUB_LINT_BUSY_CALLS": "999",
            "LINT_WAIT": "2",
            "LINT_POLL": "1",
        },
    )
    assert out.returncode == 1
    assert "lint-state-maintenance-timeout" in out.stdout
    assert f"untolerated finding ids: {fid}" in out.stdout
    assert 2 <= len(lint_calls(rig)) <= 4  # bounded: it gave up, it did not spin
    assert rig["dest"].is_dir()  # the red copy is kept for inspection


def test_lint_without_maintenance_runs_once(rig):
    out = run(rig, extra_env={"LINT_WAIT": "60", "LINT_POLL": "1"})
    assert out.returncode == 0, out.stderr
    assert len(lint_calls(rig)) == 1
    assert "retrying" not in out.stderr


def validate_calls(rig):
    return [c for c in calls(rig) if " config validate " in f" {c} "]


def test_invalid_migrated_config_is_red(rig):
    r = run(
        rig,
        extra_env={
            "STUB_VALIDATE_RC": "1",
            "PROBE_WAIT": "4",
            "LINT_WAIT": "60",
            "LINT_POLL": "1",
        },
    )
    assert r.returncode == 1
    assert "config-invalid-exit-1" in r.stdout
    assert len(validate_calls(rig)) == 1  # a real rejection is not retried


def test_validate_waits_out_the_schema_lock_race(rig):
    (rig["state"] / "validate-busy.json").write_text(json.dumps(VALIDATE_SCHEMA_LOCK))
    r = run(
        rig,
        extra_env={
            "STUB_VALIDATE_BUSY_CALLS": "2",
            "LINT_WAIT": "60",
            "LINT_POLL": "1",
            "PROBE_WAIT": "4",
        },
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert len(validate_calls(rig)) == 3  # two raced runs, then the clean one
    assert "validate raced a state database maintenance lease" in r.stderr
    assert "config-validate=0" in r.stdout
    assert "config-invalid" not in r.stdout


def test_validate_that_never_leaves_the_schema_lock_is_red_after_the_wait(rig):
    (rig["state"] / "validate-busy.json").write_text(json.dumps(VALIDATE_SCHEMA_LOCK))
    r = run(
        rig,
        extra_env={
            "STUB_VALIDATE_BUSY_CALLS": "999",
            "LINT_WAIT": "2",
            "LINT_POLL": "1",
            "PROBE_WAIT": "4",
        },
    )
    assert r.returncode == 1
    assert "red because: validate-state-maintenance-timeout" in r.stdout
    assert "config-invalid" not in r.stdout  # it never read the config
    assert 2 <= len(validate_calls(rig)) <= 4  # bounded: it gave up, it did not spin
    assert rig["dest"].is_dir()  # the red copy is kept for inspection


def sqlite_calls(rig):
    return [c for c in calls(rig) if " doctor --session-sqlite " in f" {c} "]


def test_session_sqlite_waits_out_the_schema_lock_race(rig):
    # The 2026.12.14 rehearsal went red on this race alone.
    (rig["state"] / "sqlite-busy.log").write_text(SESSION_SQLITE_SCHEMA_LOCK)
    r = run(
        rig,
        extra_env={"STUB_SQLITE_BUSY_CALLS": "2", "LINT_WAIT": "60", "LINT_POLL": "1"},
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert len(sqlite_calls(rig)) == 3  # two raced runs, then the clean one
    assert "session-sqlite raced a state database maintenance lease" in r.stderr
    assert "session-sqlite=0" in r.stdout


def test_session_sqlite_that_never_leaves_the_schema_lock_is_red_after_the_wait(rig):
    (rig["state"] / "sqlite-busy.log").write_text(SESSION_SQLITE_SCHEMA_LOCK)
    r = run(
        rig,
        extra_env={"STUB_SQLITE_BUSY_CALLS": "999", "LINT_WAIT": "2", "LINT_POLL": "1"},
    )
    assert r.returncode == 1
    # The timeout alone: a dry-run stuck at the lease read no session.
    assert "red because: session-sqlite-state-maintenance-timeout\n" in r.stdout
    assert 2 <= len(sqlite_calls(rig)) <= 4  # bounded: it gave up, it did not spin
    assert rig["dest"].is_dir()  # the red copy is kept for inspection


def test_failed_session_sqlite_dry_run_is_red_and_not_retried(rig):
    r = run(rig, extra_env={"STUB_SQLITE_RC": "1", "LINT_WAIT": "60", "LINT_POLL": "1"})
    assert r.returncode == 1
    assert "red because: session-sqlite-exit-1\n" in r.stdout
    assert len(sqlite_calls(rig)) == 1
