"""scripts/deploy-openclaw.sh as OpenClaw's own deploy: its order, its checks and its gate.

Intent (the task that moved OpenClaw out of deploy.sh): "scripts/deploy-openclaw.sh becomes
its own entry on part 1's deploy library, running its seven phases (prepare, modules, build,
up, configure, post_up, smoke) in today's order. OpenClaw's checks move out of deploy.sh into
it: Ledger persona; cron, skill and agent declarations; persona layers; Kit's vault pages;
the gateway relay key; Claude home; workspace pointers; the watch list; and the platform
contract check for the openclaw project. [...] the checks always run, so drift still shows
within one merge, and the phases run only when OpenClaw's files changed since OpenClaw's own
last green deploy. OpenClaw keeps today's mark, refs/lifekit/last-deployed, as its own. [...]
It takes part 1's host lock."

The script runs for real in a scratch git repo: each phase body and each check script is a
stand-in that logs its call, so the order and the exit codes are what is pinned. The phase
bodies themselves are pinned in test_deploy_openclaw.py. `docker` is a stub on PATH.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
# ruff: noqa: F401, F811 - the shared fixture is imported, then named as an argument

from test_deploy_openclaw import (
    AGENT_SWEEP_SH,
    CRON_SWEEP_SH,
    LEDGER_PERSONA_PY,
    LOGGING_SH,
    PERSONA_LAYERS_PY,
    PHASES,
    SKILL_SWEEP_SH,
    commit,
    env,
    external_networks,
    git,
    stub,
)

REPO = Path(__file__).resolve().parents[2]
GATE_REF = "refs/lifekit/last-deployed"

# The order of one run that ran the phases, from the first call to the last.
# `network create` and `vault-pages` lines come before the phases: they are
# what the first phase needs.
CHECKS_AFTER_SMOKE = [
    "contract-project openclaw",
    "ledger-install",
    "ledger-check",
    "host-components",
    "cron-apply",
    "cron-declarations",
    "skill-declarations",
    "agent-declarations",
    "vault-pages-run",
    "persona-layers",
]
ORDER_WITH_PHASES = [
    "vault-pages-sync",
    "openclaw:prepare",
    "openclaw:modules",
    "claude-home",
    "workspace-pointers",
    "agent-guidance",
    "contract-static",
    "openclaw:build",
    "openclaw:up",
    "openclaw:configure",
    "openclaw:post_up",
    "compose-ps",
    "openclaw:smoke",
    *CHECKS_AFTER_SMOKE,
]
ORDER_WITHOUT_PHASES = [m for m in ORDER_WITH_PHASES if not m.startswith("openclaw:")]

CONTRACT_PY = """import os, sys
sys.stdin.isatty() or sys.stdin.read()  # drain, like the real one: a writer must not hit a closed pipe
args = " ".join(a for a in sys.argv[1:] if a != "-")
name = "contract-static" if args == "--static" else "contract-project " + sys.argv[2]
open(os.environ["DOCKER_CALL_LOG"], "a").write(name + "\\n")
sys.exit(int(os.environ.get("CONTRACT_" + ("STATIC" if args == "--static" else "RUNNING") + "_EXIT", "0")))
"""

VAULT_PAGES_SH = """#!/bin/sh
echo "vault-pages-$1" >> "$DOCKER_CALL_LOG"
[ "$1" != run ] || exit "${VAULT_PAGES_EXIT:-0}"
"""

HOST_COMPONENTS_SH = """#!/bin/sh
echo "host-components" >> "$DOCKER_CALL_LOG"
"""


def trace_of(env):
    return Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()


def markers(trace):
    """The calls of the order above; docker's own lines (compose, network) are filtered."""
    keep = set(ORDER_WITH_PHASES)
    out = []
    for line in trace:
        if line in keep:
            out.append(line)
        elif line.endswith(" ps") and " -p openclaw " in f" {line} ":
            out.append("compose-ps")
    return out


def run_openclaw(
    env,
    tmp_path,
    *,
    mode="auto",
    touched="docs/unrelated.md",
    gate=True,
    oc_relay="#!/bin/sh\nexit 0\n",
    phase_fails=None,
    extra_env=None,
):
    """deploy-openclaw.sh in a scratch git repo whose last commit touched `touched`.

    `gate` records the base commit as OpenClaw's last green deploy; with False
    there is no record. `phase_fails` names a phase whose stand-in exits 1.
    Returns (result, repo, head).
    """
    fake = tmp_path / "repo"
    (fake / "scripts/lib").mkdir(parents=True)
    for name in (
        "deploy-common.sh",
        "docker-inspect-listed.sh",
        "deploy-lock.sh",
        "env-files.sh",
        "openclaw-gateway.sh",
        "openclaw-paths.sh",
        "deploy-state.sh",
        "openclaw-deploy.sh",
        "openclaw-session-delete.sh",
    ):
        shutil.copy(REPO / "scripts/lib" / name, fake / "scripts/lib" / name)
    shutil.copy(
        REPO / "scripts/deploy-openclaw.sh", fake / "scripts/deploy-openclaw.sh"
    )
    # Sourcing the real script defines the phases and runs nothing; the stand-ins
    # replace their bodies, then the real entry function runs.
    stand_ins = "".join(
        f'openclaw_phase_{p}() {{ echo "openclaw:{p}" >> "$DOCKER_CALL_LOG"; '
        f'[ "$PHASE_FAILS" != {p} ] || {{ echo "{p} failed" >&2; return 1; }}; }}\n'
        for p in PHASES
    )
    stub(
        fake / "scripts/run.sh",
        "#!/bin/bash\nset -euo pipefail\n"
        f"source {fake}/scripts/deploy-openclaw.sh\n{stand_ins}"
        f"openclaw_deploy_main {fake}/scripts/run.sh\n",
    )
    stub(fake / "scripts/vault-pages/vault-pages.sh", VAULT_PAGES_SH)
    stub(fake / "scripts/vault-pages/install-vault-pages.sh", "#!/bin/sh\nexit 0\n")
    stub(
        fake / "scripts/claude-home/install-claude-home.sh", LOGGING_SH % "claude-home"
    )
    stub(
        fake / "scripts/workspace-pointers/install-workspace-pointers.sh",
        LOGGING_SH % "workspace-pointers",
    )
    stub(
        fake / "scripts/ensure-agent-guidance.sh",
        LOGGING_SH % "agent-guidance",
    )
    stub(fake / "scripts/release-gauge/deploy-install.sh", HOST_COMPONENTS_SH)
    stub(fake / "scripts/check-cron-declarations.sh", CRON_SWEEP_SH)
    stub(
        fake / "scripts/cron/reconcile.py",
        "import os, sys\n"
        "with open(os.environ['DOCKER_CALL_LOG'], 'a') as log:\n"
        "    log.write('cron-apply\\n')\n"
        "    log.write('cron-apply-args ' + ' '.join(sys.argv[1:]) + '\\n')\n"
        "sys.exit(int(os.environ.get('CRON_APPLY_EXIT', '0')))\n",
    )
    stub(fake / "scripts/check-skill-declarations.sh", SKILL_SWEEP_SH)
    stub(fake / "scripts/check-agent-declarations.sh", AGENT_SWEEP_SH)
    stub(fake / "scripts/check-persona-layers.py", PERSONA_LAYERS_PY)
    stub(fake / "scripts/oc-relay/install-oc-relay.sh", oc_relay)
    stub(fake / "scripts/ledger-persona/ledger-persona.py", LEDGER_PERSONA_PY)
    stub(fake / "scripts/platform-contract.py", CONTRACT_PY)
    git(fake, "init", "-q", "-b", "main")
    base = commit(fake, "README.md")
    if gate:
        git(fake, "update-ref", GATE_REF, base)
    commit(fake, touched)
    head = git(fake, "rev-parse", "HEAD")
    bin_dir = tmp_path / "bin"
    real_git = shutil.which("git")
    # fetch/reset/remote would need a real origin; everything else is real git.
    stub(
        bin_dir / "git",
        f"""#!/bin/sh
case "$1" in
  remote) echo "  HEAD branch: main" ;;
  fetch|reset) ;;
  *) exec {real_git} "$@" ;;
esac
""",
    )
    state_dir = tmp_path / "state"
    state_dir.mkdir(exist_ok=True)
    r = subprocess.run(
        ["bash", str(fake / "scripts/run.sh")],
        env={
            **env,
            "REPO_DIR": str(fake),
            "LIFEKIT_DEPLOY_REEXEC": "1",
            "LIFEKIT_DEPLOY_OPENCLAW": mode,
            "LIFEKIT_STATE_DIR_HOST": str(state_dir),
            "PHASE_FAILS": phase_fails or "",
            **(extra_env or {}),
        },
        cwd=fake,
        capture_output=True,
        text=True,
        check=False,
    )
    return r, fake, head


def mark(repo):
    r = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "-q", GATE_REF],
        capture_output=True,
        text=True,
        check=False,
    )
    return r.stdout.strip() or None


def state_of(env, name="deploy-state-openclaw.json"):
    return json.loads((Path(env["LIFEKIT_STATE_DIR_HOST"]) / name).read_text())


# ── the order and the gate ───────────────────────────────────────────────────


def test_an_openclaw_change_runs_the_seven_phases_in_todays_order_around_the_checks(
    env, tmp_path
):
    r, fake, head = run_openclaw(env, tmp_path, touched="defaults/modules.yaml")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "OpenClaw phases: RUN (defaults/modules.yaml changed" in r.stdout
    assert markers(trace_of(env)) == ORDER_WITH_PHASES
    assert [m for m in markers(trace_of(env)) if m.startswith("openclaw:")] == [
        f"openclaw:{p}" for p in PHASES
    ]
    # Green, so OpenClaw's mark moves to what it just deployed.
    assert mark(fake) == head
    assert "✓ OpenClaw deploy complete." in r.stdout


def test_a_platform_only_change_runs_the_checks_and_no_phase_and_leaves_the_gateway_alone(
    env, tmp_path
):
    r, fake, head = run_openclaw(
        env, tmp_path, touched="compose/observability/prometheus/prometheus.yml"
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "OpenClaw phases: SKIPPED" in r.stdout
    trace = trace_of(env)
    assert markers(trace) == ORDER_WITHOUT_PHASES
    # Not one compose call against the openclaw project except the config render
    # of the static contract check and the status read: nothing builds, ups or execs.
    compose = [line for line in trace if " -p openclaw " in f" {line} "]
    assert all(
        line.endswith(("config --format json", " ps")) for line in compose
    ), compose
    assert mark(fake) == head


def test_a_dispatch_runs_every_phase_even_for_a_platform_only_change(env, tmp_path):
    r, _, _ = run_openclaw(env, tmp_path, mode="always", touched="docs/runbook.md")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "OpenClaw phases: RUN (mode 'always'" in r.stdout
    assert markers(trace_of(env)) == ORDER_WITH_PHASES


def test_with_no_mark_recorded_the_phases_run(env, tmp_path):
    r, fake, head = run_openclaw(env, tmp_path, gate=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "no record of a previous successful deploy" in r.stdout
    # With no recorded deploy there is no range to apply: the check reports drift.
    assert markers(trace_of(env)) == [m for m in ORDER_WITH_PHASES if m != "cron-apply"]
    assert mark(fake) == head


def test_the_first_run_leaves_a_mark_the_combined_deploys_gate_would_have_read(
    env, tmp_path
):
    """The mark keeps its old name and meaning (undo: the combined deploy reads it)."""
    r, fake, head = run_openclaw(env, tmp_path, touched="skills/notes/SKILL.md")
    assert r.returncode == 0, r.stdout + r.stderr
    assert git(fake, "for-each-ref", "--format=%(refname)", "refs/lifekit/") == GATE_REF
    assert mark(fake) == head


# ── a run that is not green never moves the mark ─────────────────────────────


@pytest.mark.parametrize("phase", PHASES)
def test_a_phase_that_fails_stops_the_run_and_keeps_the_mark_where_it_was(
    env, tmp_path, phase
):
    r, fake, head = run_openclaw(
        env, tmp_path, touched="defaults/modules.yaml", phase_fails=phase
    )
    assert r.returncode == 1, r.stdout + r.stderr
    assert "DEPLOY OF OPENCLAW FAILED (exit 1) during:" in r.stderr
    done = [m for m in markers(trace_of(env))]
    # Everything up to and including the failed phase ran; nothing after it did.
    assert done[-1] == f"openclaw:{phase}"
    assert mark(fake) != head
    assert state_of(env)["state"] == "failed"


@pytest.mark.parametrize(
    ("script_env", "check", "message"),
    [
        ({"CRON_SWEEP_EXIT": "1"}, "cron-declarations", "cron declarations:"),
        ({"CRON_SWEEP_EXIT": "3"}, "cron-declarations", "cron declarations:"),
        ({"SKILL_SWEEP_EXIT": "1"}, "skill-declarations", "skill declarations:"),
        ({"AGENT_SWEEP_EXIT": "1"}, "agent-declarations", "agent declarations:"),
        ({"PERSONA_LAYERS_EXIT": "1"}, "persona-layers", "persona layers:"),
        ({"VAULT_PAGES_EXIT": "1"}, "vault-pages-run", "Kit's vault pages:"),
        (
            {"CONTRACT_RUNNING_EXIT": "1"},
            "contract-project openclaw",
            "platform contract:",
        ),
        (
            {"LEDGER_INSTALL_EXIT": "2"},
            "ledger-install",
            "ledger persona: install failed",
        ),
        ({"LEDGER_CHECK_EXIT": "2"}, "ledger-check", "the check could not run"),
    ],
)
def test_a_failed_check_turns_the_run_red_after_every_other_check_ran(
    env, tmp_path, script_env, check, message
):
    """Intent: drift shows within one merge. The checks queue their failure, so one
    red check hides no other, and a red run never moves the mark."""
    r, fake, head = run_openclaw(env, tmp_path, extra_env=script_env)
    assert r.returncode == 1, r.stdout + r.stderr
    assert message in r.stderr
    trace = trace_of(env)
    assert check in trace
    ran = markers(trace)
    expected = [
        m
        for m in ORDER_WITHOUT_PHASES
        if not (m == "ledger-check" and check == "ledger-install")
    ]
    assert ran == expected
    assert mark(fake) != head
    doc = state_of(env)
    assert doc["state"] == "failed" and doc["failures"]


def test_a_ledger_check_that_only_reports_drift_is_loud_not_red(env, tmp_path):
    r, fake, head = run_openclaw(env, tmp_path, extra_env={"LEDGER_CHECK_EXIT": "1"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "still reports drift" in r.stderr
    assert mark(fake) == head


def test_a_contract_declaration_that_fails_stops_the_run_before_the_build(
    env, tmp_path
):
    r, fake, head = run_openclaw(
        env,
        tmp_path,
        touched="defaults/modules.yaml",
        extra_env={"CONTRACT_STATIC_EXIT": "1"},
    )
    assert r.returncode != 0
    assert markers(trace_of(env))[-1] == "contract-static"
    assert "openclaw:build" not in trace_of(env)
    assert mark(fake) != head


@pytest.mark.parametrize("installed", [True, False])
def test_the_run_is_red_while_the_gateway_relay_key_is_missing(
    env, tmp_path, installed
):
    """Issue 813: the gateway mounted a relay ssh_config that was never installed."""
    secrets = tmp_path / "lifekit-secrets"
    keydir = secrets / "oc-relay"
    keydir.mkdir(parents=True)  # what Docker leaves behind
    if installed:
        for name in ("ssh_config", "id_ed25519", "known_hosts"):
            (keydir / name).write_text("")
    r, fake, head = run_openclaw(
        {**env, "LIFEKIT_SECRETS_DIR": str(secrets)},
        tmp_path,
        oc_relay=(REPO / "scripts/oc-relay/install-oc-relay.sh").read_text(),
    )
    assert (r.returncode == 0) is installed, r.stdout + r.stderr
    assert (
        "gateway relay: the gateway cannot reach kit-relay" in r.stderr
    ) is not installed
    assert (mark(fake) == head) is installed


def test_a_failed_claude_home_or_pointer_install_warns_and_never_fails_the_run(
    env, tmp_path
):
    r, fake, head = run_openclaw(env, tmp_path)
    assert r.returncode == 0
    fake_scripts = fake / "scripts"
    stub(fake_scripts / "claude-home/install-claude-home.sh", "#!/bin/sh\nexit 1\n")
    stub(
        fake_scripts / "workspace-pointers/install-workspace-pointers.sh",
        "#!/bin/sh\nexit 1\n",
    )
    r = subprocess.run(
        ["bash", str(fake_scripts / "run.sh")],
        env={
            **env,
            "REPO_DIR": str(fake),
            "LIFEKIT_DEPLOY_REEXEC": "1",
            "LIFEKIT_DEPLOY_OPENCLAW": "auto",
            "PHASE_FAILS": "",
        },
        cwd=fake,
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "claude home: install-claude-home.sh failed" in r.stderr
    assert "workspace pointers: install-workspace-pointers.sh failed" in r.stderr


# ── what the run owns on the box ─────────────────────────────────────────────


def test_the_run_records_its_state_apart_from_the_platforms(env, tmp_path):
    r, _, head = run_openclaw(env, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    doc = state_of(env)
    assert doc["state"] == "ok" and doc["commit"] == head
    assert not (Path(env["LIFEKIT_STATE_DIR_HOST"]) / "deploy-state.json").exists()


def test_a_vault_without_the_learning_directory_gets_it_and_every_phase_still_runs(
    env, tmp_path
):
    # docker would create the missing bind source empty and root-owned in the
    # vault; the deploy creates it as the vault's owner instead, warns that
    # learnclaw's record has no page yet, and holds nothing back.
    (tmp_path / "memory/domains/learning/learning.md").unlink()
    (tmp_path / "memory/domains/learning").rmdir()
    r, _, _ = run_openclaw(env, tmp_path, mode="always")
    assert r.returncode == 0, r.stdout + r.stderr
    assert markers(trace_of(env)) == ORDER_WITH_PHASES
    learning = tmp_path / "memory/domains/learning"
    assert learning.is_dir()
    assert learning.stat().st_uid == os.getuid()
    assert not list(learning.iterdir())
    assert "learning.md is missing; learnclaw's record writes fail" in r.stderr


def test_every_external_network_the_gateway_declares_is_created_before_the_first_phase(
    env, tmp_path
):
    """OpenClaw's compose declares its seams external and no compose project creates
    them, so `prepare`'s onboard `run` and the `up` fail until this deploy has."""
    declared = external_networks(REPO / "compose/openclaw/docker-compose.yml")
    assert {"lifekit-shared", "openclaw-ingress", "wger-gateway"} <= declared
    r, _, _ = run_openclaw(
        {**env, "MISSING_NETWORKS": " ".join(sorted(declared))},
        tmp_path,
        mode="always",
    )
    assert r.returncode == 0, r.stdout + r.stderr
    trace = trace_of(env)
    prepare = trace.index("openclaw:prepare")
    for name in sorted(declared):
        created = [
            i
            for i, line in enumerate(trace)
            if line.startswith("network create") and line.split()[-1] == name
        ]
        assert created, f"{name} is never created by the OpenClaw deploy"
        assert created[0] < prepare, f"{name} is created after prepare"


def test_a_run_that_cannot_get_the_host_lock_stops_before_any_work(env, tmp_path):
    # conftest.py points every test at one scratch lock file; a lock of its own
    # keeps this test from waiting on another's.
    lock = tmp_path / "deploy.lock"
    holder = subprocess.Popen(
        ["bash", "-c", f"exec 9>>{lock}; flock 9; echo held; sleep 30"],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "held"
        r, fake, head = run_openclaw(
            env,
            tmp_path,
            extra_env={
                "LIFEKIT_DEPLOY_LOCK": str(lock),
                "LIFEKIT_DEPLOY_LOCK_WAIT": "1",
            },
        )
    finally:
        holder.kill()
        holder.wait()
    assert r.returncode == 1
    assert "stayed held for 1s" in r.stderr
    assert trace_of(env) == []
    assert mark(fake) != head


def test_the_platform_deploy_no_longer_runs_the_openclaw_checks_or_moves_its_mark():
    """deploy.sh keeps no OpenClaw step: those are this entry's, so a platform run
    is red for the platform's own failures only."""
    text = (REPO / "scripts/deploy.sh").read_text()
    for gone in (
        "openclaw_phase",
        "openclaw_gate_decide",
        "check-cron-declarations",
        "check-skill-declarations",
        "check-agent-declarations",
        "check-persona-layers",
        "ledger-persona",
        "vault-pages",
        "install-oc-relay",
        "install-claude-home",
        "install-workspace-pointers",
        "watch_list_install",
        "OPENCLAW_LAST_DEPLOYED_REF",
        '--enforce "${OPENCLAW_PROJECT}"',
    ):
        assert gone not in text, gone


def test_the_deploy_applies_the_cron_rows_changed_since_the_last_green_deploy(
    env, tmp_path
):
    """Source: the LIS-365 answer, "Have the deploy apply the routine rows a merge
    changed". A scripts/cron change is no OpenClaw path, so the phases are skipped
    and the rows are applied all the same, from the recorded deploy."""
    r, fake, head = run_openclaw(env, tmp_path, touched="scripts/cron/manifest.yaml")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "OpenClaw phases: SKIPPED" in r.stdout
    base = git(fake, "rev-parse", GATE_REF + "^")
    trace = trace_of(env)
    assert f"cron-apply-args apply --since {base}" in trace


def test_a_failed_cron_apply_turns_the_deploy_red(env, tmp_path):
    r, fake, head = run_openclaw(
        env,
        tmp_path,
        touched="scripts/cron/manifest.yaml",
        extra_env={"CRON_APPLY_EXIT": "1"},
    )
    assert r.returncode == 1
    assert "cron rows: applying the changed rows failed" in r.stderr
    assert git(fake, "rev-parse", GATE_REF) != head
