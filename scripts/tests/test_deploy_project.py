"""scripts/deploy-project.sh: wger, learn-mcp, memory-mcp and reminder-bot each deploy
on their own, so a failure turns only that project's run red and never the platform's.

Intent (the task that split them out of deploy.sh): "wger, learn-mcp, memory-mcp and
reminder-bot each deploy in their own workflow in lifekit-stack, so a failure turns only
that project's run red and never the platform's"; "each project keeps its own deploy
state file"; "one host lock stops two deploy scripts overlapping"; "the shared networks
stay created by every script that needs them".

These run deploy-project.sh and deploy.sh end to end against a scratch repo with a stub
`docker` (the one test_deploy_openclaw.py owns) and stand-ins for the checks, logging each
call; no test runs a real docker command.
"""

# ruff: noqa: F401, F811 - the shared fixtures are imported, then named as arguments
from __future__ import annotations

import fcntl
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from test_deploy_openclaw import (
    LIB,
    LOGGING_SH,
    REPO,
    STATE_LIB,
    env,
    external_networks,
    full_deploy,
    stub,
)
from test_env_files import write_env_files

PROJECTS = ["wger", "learn-mcp", "memory-mcp", "bugsink", "reminder-bot"]
TOKEN_VAR = {
    "wger": "WGER_SECRET_KEY=k\nWGER_DB_PASSWORD=p\nWGER_SITE_URL=https://box.example.ts.net:8480\n",
    "learn-mcp": "LEARN_MCP_TOKEN=t\n",
    "memory-mcp": "MEMORY_MCP_TOKEN=t\n",
    "bugsink": "BUGSINK_SECRET_KEY=k\nBUGSINK_CREATE_SUPERUSER=a@b.c:pw\n",
    "reminder-bot": "REMINDER_BOT_TOKEN=t\n",
}
TARGETS = {
    "learn-mcp": "compose/observability/prometheus/learn-mcp-targets.json",
    "memory-mcp": "compose/observability/prometheus/memory-mcp-targets.json",
    "bugsink": "compose/observability/prometheus/bugsink-targets.json",
}

# Stand-in for scripts/reminder-bot/build-image.sh: --tag prints a fixed tag, --check
# exits 1 while $REMINDER_IMAGE_MISSING is set.
REMINDER_BUILD_SH = """#!/bin/sh
case "$1" in
  --tag) echo abc1234 ;;
  --check)
    echo "reminder-check" >> "$DOCKER_CALL_LOG"
    [ -z "$REMINDER_IMAGE_MISSING" ]
    ;;
esac
"""
# Stand-in for scripts/platform-contract.py: logs its mode and project arguments, exits
# with $CONTRACT_STATIC_RC for the declaration check and $CONTRACT_ENFORCE_RC for the
# running-container check.
CONTRACT_PY = """import os, sys
sys.stdin.read()  # drain, like the real one: a writer must not hit a closed pipe
mode = sys.argv[1].lstrip("-")
open(os.environ["DOCKER_CALL_LOG"], "a").write("contract-" + " ".join(sys.argv[1:]).replace("--", "") + "\\n")
sys.exit(int(os.environ.get("CONTRACT_STATIC_RC" if mode == "static" else "CONTRACT_ENFORCE_RC", "0")))
"""
LOGGED_PY = """import os, sys
sys.stdin.read() if not sys.stdin.isatty() else None
open(os.environ["DOCKER_CALL_LOG"], "a").write("%s\\n")
sys.exit(int(os.environ.get("%s", "0")))
"""
LOGGED_SH = """#!/bin/sh
echo "%s" >> "$DOCKER_CALL_LOG"
exit "${%s:-0}"
"""


def project_deploy(
    env, tmp_path, project, env_text="", extra_env=None, lock_fd=None, git_sh=None
):
    """Run deploy-project.sh <project> in a scratch repo; return (result, trace, repo).

    `env_text` is rendered into the env files as the render would."""
    fake = tmp_path / "repo"
    (fake / "scripts/lib").mkdir(parents=True)
    shutil.copy(REPO / "scripts/deploy-project.sh", fake / "scripts/deploy-project.sh")
    for lib in (
        "deploy-common.sh",
        "deploy-state.sh",
        "deploy-lock.sh",
        "docker-inspect-listed.sh",
        "env-files.sh",
        "deployed_projects.py",
        "deployed-projects.json",
    ):
        shutil.copy(REPO / "scripts/lib" / lib, fake / "scripts/lib" / lib)
    stub(fake / "scripts/platform-contract.py", CONTRACT_PY)
    stub(fake / "scripts/check-wger-compose.py", "import sys\nsys.stdin.read()\n")
    stub(
        fake / "scripts/check-wger-powersync.py",
        LOGGED_PY % ("wger-powersync", "POWERSYNC_RC"),
    )
    stub(
        fake / "scripts/check-health-declarations.sh",
        LOGGED_SH % ("health-declarations", "HEALTH_SWEEP_EXIT"),
    )
    stub(fake / "scripts/reminder-bot/build-image.sh", REMINDER_BUILD_SH)
    stub(
        fake / "scripts/mcp-relay/install-mcp-relay.sh",
        "#!/bin/sh\nexit ${MCP_RELAY_RC:-0}\n",
    )
    stub(
        fake / "scripts/errors-relay/install-errors-relay.sh",
        "#!/bin/sh\nexit ${ERRORS_RELAY_RC:-0}\n",
    )
    stub(fake / "scripts/docker-builder-gc.sh", "#!/bin/sh\nexit 1\n")
    (fake / "compose/observability/prometheus").mkdir(parents=True, exist_ok=True)
    bin_dir = tmp_path / "bin"
    stub(
        bin_dir / "git",
        git_sh or '#!/bin/sh\necho "  HEAD branch: main"\n',
    )
    state_dir = tmp_path / "state"
    state_dir.mkdir(exist_ok=True)
    write_env_files(Path(env["LIFEKIT_SECRETS_DIR"]), env_text)
    r = subprocess.run(
        ["bash", str(fake / "scripts/deploy-project.sh"), project],
        env={
            **env,
            "REPO_DIR": str(fake),
            "LIFEKIT_DEPLOY_REEXEC": "1",
            "LIFEKIT_STATE_DIR_HOST": str(state_dir),
            "LIFEKIT_CONTRACT_RETRY_SECONDS": "0",
            "LIFEKIT_DEPLOY_LOCK_WAIT": "1",
            **(extra_env or {}),
        },
        capture_output=True,
        text=True,
        check=False,
        # A pass the first one re-executed inherits the lock on descriptor 9.
        pass_fds=(lock_fd,) if lock_fd is not None else (),
        preexec_fn=(lambda: os.dup2(lock_fd, 9)) if lock_fd is not None else None,
    )
    return r, Path(env["DOCKER_CALL_LOG"]).read_text().splitlines(), fake


def compose_calls(trace, project, fake):
    """The arguments of every compose call that named this project."""
    prefix = f"compose -p {project} "
    return [
        line.split(f"-f {fake}/compose/{project}/docker-compose.yml ", 1)[1]
        for line in trace
        if line.startswith(prefix)
    ]


def state(tmp_path, project):
    return json.loads((tmp_path / f"state/deploy-state-{project}.json").read_text())


def failing_up(env, tmp_path, project):
    """`docker` that fails the `up` of one compose project and runs the stub otherwise."""
    (tmp_path / "failbin").mkdir(exist_ok=True)
    docker = tmp_path / "failbin/docker"
    docker.write_text(
        f'#!/bin/sh\ncase "$*" in *"-p {project} "*" up "*) echo "$*" >> "$DOCKER_CALL_LOG"; exit 1 ;; esac\n'
        f'exec {tmp_path}/bin/docker "$@"\n'
    )
    docker.chmod(0o755)
    return {**env, "PATH": f"{tmp_path}/failbin:{env['PATH']}"}


@pytest.mark.parametrize("project", PROJECTS)
def test_a_project_without_its_token_is_declared_but_not_touched(
    env, tmp_path, project
):
    if project in TARGETS:
        target = tmp_path / "repo" / TARGETS[project]
        target.parent.mkdir(parents=True)
        target.write_text("[]")
    r, trace, fake = project_deploy(env, tmp_path, project)
    assert r.returncode == 0, r.stdout + r.stderr
    assert [c for c in compose_calls(trace, project, fake) if c.startswith("up")] == []
    assert "is not" in r.stderr or "not both in" in r.stderr
    if project in TARGETS:
        assert not (fake / TARGETS[project]).exists()
    assert state(tmp_path, project)["state"] == "ok"


def test_wger_comes_up_then_checks_powersync_and_the_health_page_copies(env, tmp_path):
    r, trace, fake = project_deploy(env, tmp_path, "wger", TOKEN_VAR["wger"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert compose_calls(trace, "wger", fake) == [
        "config --format json",
        "config --format json",
        "up -d --wait --wait-timeout 420",
        "ps",
    ]
    assert [t for t in trace if t in {"wger-powersync", "health-declarations"}] == [
        "wger-powersync",
        "health-declarations",
    ]
    assert state(tmp_path, "wger")["state"] == "ok"


@pytest.mark.parametrize(
    ("variable", "message"),
    [
        ("POWERSYNC_RC", "wger: the PowerSync endpoint does not answer"),
        ("HEALTH_SWEEP_EXIT", "health declarations: a copy does not match"),
    ],
)
def test_a_failed_wger_check_goes_red_after_the_project_is_up(
    env, tmp_path, variable, message
):
    r, trace, fake = project_deploy(
        {**env, variable: "1"}, tmp_path, "wger", TOKEN_VAR["wger"]
    )
    assert r.returncode == 1, r.stdout + r.stderr
    assert message in r.stderr
    assert "up -d --wait --wait-timeout 420" in compose_calls(trace, "wger", fake)
    assert state(tmp_path, "wger")["state"] == "failed"
    assert message in state(tmp_path, "wger")["failures"][0] + r.stderr


def test_learn_mcp_comes_up_is_scraped_and_checked_against_the_contract(env, tmp_path):
    r, trace, fake = project_deploy(env, tmp_path, "learn-mcp", TOKEN_VAR["learn-mcp"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert compose_calls(trace, "learn-mcp", fake) == [
        "config --format json",
        "up -d --build --wait --wait-timeout 120",
        "ps",
    ]
    assert json.loads((fake / TARGETS["learn-mcp"]).read_text()) == [
        {"targets": ["learn-mcp:8099"]}
    ]
    assert "contract-project learn-mcp enforce learn-mcp" in trace


def test_learn_mcp_gets_its_learning_page_directory_before_compose_can_create_it(
    env, tmp_path
):
    """The directory is a read-write bind; compose would create it root-owned and empty."""
    page_dir = tmp_path / "memory/domains/learning"
    (page_dir / "learning.md").unlink()
    page_dir.rmdir()
    r, _, _ = project_deploy(env, tmp_path, "learn-mcp", TOKEN_VAR["learn-mcp"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert page_dir.is_dir()
    assert "learning.md is missing" in r.stderr


def test_learn_mcp_that_does_not_come_up_goes_red_and_is_not_scraped(env, tmp_path):
    target = tmp_path / "repo" / TARGETS["learn-mcp"]
    target.parent.mkdir(parents=True)
    target.write_text("[]")
    r, trace, fake = project_deploy(
        failing_up(env, tmp_path, "learn-mcp"),
        tmp_path,
        "learn-mcp",
        TOKEN_VAR["learn-mcp"],
    )
    assert r.returncode == 1
    assert "learn-mcp: project learn-mcp did not come up healthy" in r.stderr
    assert not target.exists()
    assert not [t for t in trace if t.startswith("contract-project")]


def test_learn_mcp_contract_failure_is_retried_once_then_goes_red(env, tmp_path):
    r, trace, _ = project_deploy(
        {**env, "CONTRACT_ENFORCE_RC": "1"},
        tmp_path,
        "learn-mcp",
        TOKEN_VAR["learn-mcp"],
    )
    assert r.returncode == 1
    assert trace.count("contract-project learn-mcp enforce learn-mcp") == 2
    assert "platform contract: learn-mcp containers fail it" in r.stderr


def test_memory_mcp_waits_for_its_relay_key_without_turning_the_run_red(env, tmp_path):
    target = tmp_path / "repo" / TARGETS["memory-mcp"]
    target.parent.mkdir(parents=True)
    target.write_text("[]")
    r, trace, fake = project_deploy(
        {**env, "MCP_RELAY_RC": "1"}, tmp_path, "memory-mcp", TOKEN_VAR["memory-mcp"]
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "memory-mcp: its relay key is not installed" in r.stderr
    assert not target.exists()
    assert "up -d --build --wait --wait-timeout 120" not in compose_calls(
        trace, "memory-mcp", fake
    )


def test_memory_mcp_comes_up_and_is_scraped_once_token_and_relay_key_are_in(
    env, tmp_path
):
    r, trace, fake = project_deploy(
        env, tmp_path, "memory-mcp", TOKEN_VAR["memory-mcp"]
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "up -d --build --wait --wait-timeout 120" in compose_calls(
        trace, "memory-mcp", fake
    )
    assert json.loads((fake / TARGETS["memory-mcp"]).read_text()) == [
        {"targets": ["memory-mcp:8098"]}
    ]


def test_reminder_bot_comes_up_on_its_pinned_image(env, tmp_path):
    r, trace, fake = project_deploy(
        env, tmp_path, "reminder-bot", TOKEN_VAR["reminder-bot"]
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert [t for t in trace if t == "reminder-check"] == ["reminder-check"]
    assert "up -d --wait --wait-timeout 120" in compose_calls(
        trace, "reminder-bot", fake
    )


def test_reminder_bot_without_its_image_goes_red_and_says_how_to_build_it(
    env, tmp_path
):
    r, trace, fake = project_deploy(
        {**env, "REMINDER_IMAGE_MISSING": "1"},
        tmp_path,
        "reminder-bot",
        TOKEN_VAR["reminder-bot"],
    )
    assert r.returncode == 1
    assert "reminder-bot:abc1234 is not built" in r.stderr
    assert "bash scripts/reminder-bot/build-image.sh" in r.stderr
    assert not [
        c for c in compose_calls(trace, "reminder-bot", fake) if c.startswith("up")
    ]


@pytest.mark.parametrize("project", PROJECTS)
def test_the_compose_label_check_runs_before_the_up(env, tmp_path, project):
    r, trace, _ = project_deploy(env, tmp_path, project, TOKEN_VAR[project])
    assert r.returncode == 0, r.stdout + r.stderr
    static = [i for i, t in enumerate(trace) if t == "contract-static -"]
    first_up = next(i for i, t in enumerate(trace) if " up " in f" {t} ")
    assert static and static[0] < first_up


@pytest.mark.parametrize("project", PROJECTS)
def test_a_bad_declaration_stops_the_project_before_its_up(env, tmp_path, project):
    r, trace, _ = project_deploy(
        {**env, "CONTRACT_STATIC_RC": "1"}, tmp_path, project, TOKEN_VAR[project]
    )
    assert r.returncode == 1
    assert not [t for t in trace if " up " in f" {t} "]
    assert state(tmp_path, project)["state"] == "failed"


@pytest.mark.parametrize("project", PROJECTS)
def test_the_projects_compose_file_is_the_one_the_list_names(env, tmp_path, project):
    listed = json.loads((REPO / "scripts/lib/deployed-projects.json").read_text())[
        "deploys"
    ][project]["compose_file"]
    r, trace, fake = project_deploy(env, tmp_path, project, TOKEN_VAR[project])
    assert r.returncode == 0, r.stdout + r.stderr
    project_calls = [t for t in trace if t.startswith(f"compose -p {project} ")]
    assert project_calls
    assert all(f"-f {fake}/{listed} " in t for t in project_calls)


@pytest.mark.parametrize("project", PROJECTS)
def test_every_external_network_of_the_project_is_created_before_its_up(
    env, tmp_path, project
):
    compose = (
        REPO
        / json.loads((REPO / "scripts/lib/deployed-projects.json").read_text())[
            "deploys"
        ][project]["compose_file"]
    )
    declared = external_networks(compose)
    r, trace, _ = project_deploy(
        {**env, "MISSING_NETWORKS": " ".join(sorted(declared))},
        tmp_path,
        project,
        TOKEN_VAR[project],
    )
    assert r.returncode == 0, r.stdout + r.stderr
    first_up = next(i for i, t in enumerate(trace) if " up " in f" {t} ")
    for name in declared:
        created = [
            i
            for i, t in enumerate(trace)
            if t.startswith("network create") and t.split()[-1] == name
        ]
        assert created, f"{name}, external in {compose.name}, is not created"
        assert created[0] < first_up


def test_each_project_keeps_its_own_state_file(env, tmp_path):
    for project in ("learn-mcp", "reminder-bot"):
        project_deploy(
            {**env, "REMINDER_IMAGE_MISSING": "1"},
            tmp_path,
            project,
            TOKEN_VAR[project],
        )
        shutil.rmtree(tmp_path / "repo")
    assert state(tmp_path, "learn-mcp")["state"] == "ok"
    assert state(tmp_path, "reminder-bot")["state"] == "failed"
    assert not (tmp_path / "state/deploy-state.json").exists()


# ── a failing project turns only its own run red ────────────────────────────


@pytest.mark.parametrize("project", PROJECTS)
def test_a_failing_project_step_turns_only_that_projects_run_red(
    env, tmp_path, project
):
    """The same failure, run twice: the project's own deploy is red and records it, the
    platform deploy is green and never touches the project."""
    failing = failing_up({**env, "REMINDER_IMAGE_MISSING": "1"}, tmp_path, project)
    own, _, _ = project_deploy(failing, tmp_path, project, TOKEN_VAR[project])
    assert own.returncode == 1, own.stdout + own.stderr
    assert state(tmp_path, project)["state"] == "failed"

    shutil.rmtree(tmp_path / "repo")
    shutil.rmtree(tmp_path / "state")  # full_deploy makes its own
    Path(env["DOCKER_CALL_LOG"]).write_text("")
    platform, trace, _ = full_deploy(
        failing, tmp_path, env_text="LIFEKIT_TELEGRAM_CHAT=123\n" + TOKEN_VAR[project]
    )
    assert platform.returncode == 0, platform.stdout + platform.stderr
    assert not [t for t in trace if t.startswith(f"compose -p {project} ")]


# ── one host lock ───────────────────────────────────────────────────────────


def hold(tmp_path: Path):
    """Hold the host lock the way a running deploy script does; returns the env that
    points the scripts at it and the handle that releases it on close."""
    lock = tmp_path / "locks/deploy.lock"
    lock.parent.mkdir(parents=True)
    handle = lock.open("a")
    fcntl.flock(handle, fcntl.LOCK_EX)
    return {"LIFEKIT_DEPLOY_LOCK": str(lock), "LIFEKIT_DEPLOY_LOCK_WAIT": "1"}, handle


@pytest.mark.parametrize("project", PROJECTS)
def test_a_project_deploy_waits_for_the_host_lock_and_fails_without_touching_docker(
    env, tmp_path, project
):
    locked, held = hold(tmp_path)
    try:
        r, trace, _ = project_deploy(
            {**env, **locked}, tmp_path, project, TOKEN_VAR[project]
        )
        assert r.returncode == 1
        assert "deploy lock:" in r.stderr and "stayed held" in r.stderr
        assert trace == []
    finally:
        held.close()
    shutil.rmtree(tmp_path / "repo")
    r, _, _ = project_deploy({**env, **locked}, tmp_path, project, TOKEN_VAR[project])
    assert r.returncode == 0, r.stdout + r.stderr


def test_the_platform_deploy_takes_the_same_lock(env, tmp_path):
    locked, held = hold(tmp_path)
    try:
        r, trace, _ = full_deploy({**env, **locked}, tmp_path)
        assert r.returncode == 1
        assert "deploy lock:" in r.stderr
        assert trace == []
    finally:
        held.close()


def test_the_second_pass_does_not_wait_on_the_lock_its_first_pass_holds(env, tmp_path):
    """The re-exec after the pull inherits the lock held on descriptor 9; opening the
    lock file again would queue behind it and fail the deploy after the wait."""
    locked, held = hold(tmp_path)
    try:
        r, trace, _ = project_deploy(
            {**env, **locked},
            tmp_path,
            "reminder-bot",
            TOKEN_VAR["reminder-bot"],
            extra_env={"LIFEKIT_DEPLOY_LOCK_HELD": "1"},
            lock_fd=held.fileno(),
        )
    finally:
        held.close()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "deploy lock: waiting" not in r.stderr


def test_the_first_pass_re_executes_itself_at_the_pulled_revision(env, tmp_path):
    r, _, _ = project_deploy(
        env,
        tmp_path,
        "reminder-bot",
        TOKEN_VAR["reminder-bot"],
        extra_env={"LIFEKIT_DEPLOY_REEXEC": ""},
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "re-executing deploy-project.sh" in r.stdout


# ── the checkout never moves backward ───────────────────────────────────────

# Stands in for git: `merge-base --is-ancestor` answers per ANCESTOR_RC, and a
# reset is logged so a test sees whether the checkout was moved.
GIT_ANCESTOR_SH = """#!/bin/sh
case "$*" in
  "remote show origin") echo "  HEAD branch: main" ;;
  "merge-base --is-ancestor HEAD origin/main") exit "${HEAD_ON_MAIN_RC:-0}" ;;
  merge-base*) exit "${ANCESTOR_RC:-0}" ;;
  reset*) echo "git $*" >> "$DOCKER_CALL_LOG" ;;
esac
"""


def test_a_project_deploy_pinned_to_an_older_commit_leaves_a_newer_checkout_alone(
    env, tmp_path
):
    r, trace, _ = project_deploy(
        {**env, "DEPLOY_REF": "a" * 40, "ANCESTOR_RC": "0"},
        tmp_path,
        "reminder-bot",
        TOKEN_VAR["reminder-bot"],
        git_sh=GIT_ANCESTOR_SH,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "not moving it back" in r.stdout
    assert [t for t in trace if t.startswith("git reset")] == [
        "git reset -q --hard HEAD"
    ]


def test_a_checkout_on_an_unmerged_commit_goes_back_to_the_pinned_one(env, tmp_path):
    """HEAD descends from the pinned commit but is not on main: it never passed CI."""
    r, trace, _ = project_deploy(
        {**env, "DEPLOY_REF": "a" * 40, "ANCESTOR_RC": "0", "HEAD_ON_MAIN_RC": "1"},
        tmp_path,
        "reminder-bot",
        TOKEN_VAR["reminder-bot"],
        git_sh=GIT_ANCESTOR_SH,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "not moving it back" not in r.stdout
    assert f"git reset -q --hard {'a' * 40}" in trace


def test_a_project_deploy_pinned_to_a_newer_commit_moves_the_checkout_forward(
    env, tmp_path
):
    r, trace, _ = project_deploy(
        {**env, "DEPLOY_REF": "b" * 40, "ANCESTOR_RC": "1"},
        tmp_path,
        "reminder-bot",
        TOKEN_VAR["reminder-bot"],
        git_sh=GIT_ANCESTOR_SH,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"git reset -q --hard {'b' * 40}" in trace


def test_a_project_not_in_the_list_is_refused(env, tmp_path):
    r, trace, _ = project_deploy(env, tmp_path, "finance-sentry")
    assert r.returncode != 0
    assert trace == []


# Intent (LIS-295 tracker-door): the tracker deploys as its own project and waits, without
# turning the run red, until its two secrets and the door's relay key are in.
def test_bugsink_waits_for_its_relay_key_without_turning_the_run_red(env, tmp_path):
    target = tmp_path / "repo" / TARGETS["bugsink"]
    target.parent.mkdir(parents=True)
    target.write_text("[]")
    r, trace, fake = project_deploy(
        {**env, "ERRORS_RELAY_RC": "1"}, tmp_path, "bugsink", TOKEN_VAR["bugsink"]
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "the door's relay key is not installed" in r.stderr
    assert not target.exists()
    assert "up -d --build --wait --wait-timeout 180" not in compose_calls(
        trace, "bugsink", fake
    )


def test_bugsink_waits_for_its_secrets_without_turning_the_run_red(env, tmp_path):
    r, trace, fake = project_deploy(env, tmp_path, "bugsink", "BUGSINK_SECRET_KEY=k\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "BUGSINK_SECRET_KEY / BUGSINK_CREATE_SUPERUSER are not both" in r.stderr
    assert not [c for c in compose_calls(trace, "bugsink", fake) if c.startswith("up ")]


def test_bugsink_comes_up_and_the_door_is_scraped_once_secrets_and_relay_key_are_in(
    env, tmp_path
):
    r, trace, fake = project_deploy(env, tmp_path, "bugsink", TOKEN_VAR["bugsink"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "up -d --build --wait --wait-timeout 180" in compose_calls(
        trace, "bugsink", fake
    )
    assert json.loads((fake / TARGETS["bugsink"]).read_text()) == [
        {"targets": ["error-door:8100"]}
    ]
