"""The deploy split: scripts/deploy-openclaw.sh and the deploy.sh that calls it.

deploy.sh sources deploy-openclaw.sh and calls its OpenClaw phases between
its own platform phases. These tests run deploy.sh end to end against a
scratch copy of the repo (phase bodies and platform helper scripts replaced by
trace-logging stubs) to pin the call order, and source deploy-openclaw.sh
under `set -euo pipefail` to pin the build phase's return status (a phase
whose last command is a false `[[ ]] && ...` would return 1 and trip
deploy.sh's set -e), which compose project and file each phase drives, and
the one-time cutover of the OpenClaw services out of the platform project.
The same end-to-end run pins the gated `identity` and `edge` projects:
declared on every deploy, brought up only once their secrets are rendered
(and, for `edge`, once `identity` is up).
`docker` is a stub on PATH throughout; no test runs a real docker command,
and every host path the phases touch points into the test's tmp dir.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
OPENCLAW = REPO / "scripts/deploy-openclaw.sh"
LIB = REPO / "scripts/lib/deploy-common.sh"
STATE_LIB = REPO / "scripts/lib/deploy-state.sh"
GATEWAY_LIB = REPO / "scripts/lib/openclaw-gateway.sh"
OPENCLAW_SERVICES = ("openclaw-cli", "openclaw-gateway", "google-workspace-mcp")
# The declared state-dir plugins, as the deploy reads them.
STATE_PLUGIN_IDS = [
    line.split()[0]
    for line in (REPO / "compose/openclaw-gateway/state-plugins.txt")
    .read_text()
    .splitlines()
    if line.split("#", 1)[0].strip()
]

# LEGACY_CONTAINERS: "<service>=<id> ..." - the containers `docker ps` finds
# for that service in the platform project ("proj", the name `config` gives),
# and only there.
#
# The image store is modelled the way the containerd snapshotter behaves
# (the VPS's): $IMG_STATE holds one file per tag with the image id in it, and
# an id is addressable by `docker tag` only while some tag still points at it
# - even when a container runs it. `compose build` moves lifekit-openclaw:local
# to $NEW_IMAGE. The gateway container (`gw1`, absent when $NO_GATEWAY is set)
# runs $RUN_IMAGE; lifekit-openclaw:local starts on it, or on $NEW_IMAGE when
# $RUN_UNADDRESSABLE is set (the box after the 2026-10-07 failure), and
# lifekit-openclaw:prev starts on $PREV_IMAGE when that is set. With
# $NO_PROJECT_GATEWAY only the platform project's legacy gateway exists.
DOCKER_STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "$DOCKER_CALL_LOG"
S="$IMG_STATE"
mkdir -p "$S"
key() { printf '%s' "$1" | tr '/:' '__'; }
if [ ! -e "$S/.init" ]; then
  if [ -n "$RUN_UNADDRESSABLE" ]; then echo "$NEW_IMAGE" > "$S/$(key lifekit-openclaw:local)"
  else echo "$RUN_IMAGE" > "$S/$(key lifekit-openclaw:local)"; fi
  [ -z "$PREV_IMAGE" ] || echo "$PREV_IMAGE" > "$S/$(key lifekit-openclaw:prev)"
  touch "$S/.init"
fi
resolve() {
  if [ -f "$S/$(key "$1")" ]; then cat "$S/$(key "$1")"; return 0; fi
  want="${1#sha256:}"
  for f in "$S"/*; do
    [ -f "$f" ] || continue
    id="$(cat "$f")"
    case "$want" in "$id"*) echo "$id"; return 0 ;; esac
  done
  return 1
}
# MISSING_NETWORKS: the networks `docker network inspect <name>` does not find.
case " $MISSING_NETWORKS " in
  *" $3 "*) [ "$1 $2" != "network inspect" ] || { echo "Error: network $3 not found" >&2; exit 1; } ;;
esac
case "$1" in
  tag)
    id="$(resolve "$2")" || { echo "Error response from daemon: No such image: $2" >&2; exit 1; }
    echo "$id" > "$S/$(key "$3")"
    exit 0 ;;
  rmi)
    id="$(resolve "$2")" || { echo "Error: No such image: $2" >&2; exit 1; }
    others="$(grep -l -x "$id" "$S"/* 2>/dev/null | grep -v -F "/$(key "$2")" || true)"
    if [ "$id" = "$RUN_IMAGE" ] && [ -z "$others" ] && [ -z "$NO_GATEWAY" ]; then
      echo "conflict: unable to delete $2 (must be forced) - container gw1 is using its referenced image" >&2
      exit 1
    fi
    rm -f "$S/$(key "$2")"
    exit 0 ;;
  images)
    resolve "$3" || true
    exit 0 ;;
  inspect)
    case " $* " in
      *" {{.Image}} "*) echo "sha256:${RUN_IMAGE}000000000000"; exit 0 ;;
      *" {{json .RepoTags}} "*)
        tags=""
        for f in "$S"/*; do
          [ -f "$f" ] || continue
          [ "$(cat "$f")" = "$3" ] && tags="$tags\\"$(basename "$f")\\","
        done
        echo "[${tags%,}]"; exit 0 ;;
    esac ;;
esac
case " $* " in
  *" build openclaw-gateway "*) echo "$NEW_IMAGE" > "$S/$(key lifekit-openclaw:local)" ;;
  *" ps -q --status running openclaw-gateway "*) [ -n "$NO_RUNNING_GATEWAY" ] || echo gw1 ;;
  *" ps -a -q openclaw-gateway "*) [ -n "$NO_GATEWAY$NO_PROJECT_GATEWAY" ] || echo gw1 ;;
  *" ps -a -q --filter ancestor="*)
    [ -n "$NO_GATEWAY" ] || [ -n "${*##*ancestor=$RUN_IMAGE*}" ] || echo gw1 ;;
  *" lifekit-openclaw:prev --version "*)
    [ -z "$PREV_VER" ] || echo "OpenClaw $PREV_VER (old)" ;;
  *" config --format json "*) echo '{"name":"proj"}' ;;
  " ps -a -q "*"label=com.docker.compose.project=proj "*)
    for pair in $LEGACY_CONTAINERS; do
      case " $* " in *" label=com.docker.compose.service=${pair%%=*} "*) echo "${pair#*=}" ;; esac
    done ;;
  *" network inspect "*) echo 172.30.0.1 ;;
  *" exec -T openclaw-gateway openclaw --version "*) echo "OpenClaw $RUNNING_VER (abc)" ;;
  *" lifekit-openclaw:local --version "*) echo "OpenClaw $BUILT_VER (def)" ;;
  *" exec -T openclaw-gateway bash -s "*)
    cat > "${CLAUDE_SMOKE_STDIN:-/dev/null}"
    echo "upgrade-smoke claude-code: ${CLAUDE_SMOKE:-PASS} version=2.1.283"
    [ "${CLAUDE_SMOKE:-PASS}" = PASS ] || exit 1 ;;
  *" plugins list --json "*)
    # codex: an npm install the doctor pass re-pins once $PLUGINS_FIXED exists.
    # Each declared state-dir plugin ($STATE_PLUGIN_IDS) sits at the core of
    # the gateway asked - $RUNNING_VER for an `exec` into the running one,
    # $BUILT_VER for a `run` of the new image - unless it is in
    # $STATE_PLUGINS_MISSING (absent) or $STATE_PLUGINS_STALE (at 2026.6.8)
    # and no install of it has succeeded yet. $PLUGINS_LIST_BROKEN: the CLI
    # prints an error and no list.
    if [ -n "$PLUGINS_LIST_BROKEN" ]; then echo "Error: plugin registry unavailable"; exit 1; fi
    if [ -e "$PLUGINS_FIXED" ]; then v="$BUILT_VER"; else v="2026.6.8"; fi
    case " $* " in *" exec "*) core="$RUNNING_VER" ;; *) core="$BUILT_VER" ;; esac
    list='{"id":"codex","enabled":true,"origin":"global","version":"'"$v"'"}'
    for id in $STATE_PLUGIN_IDS; do
      pv="$core"
      if [ ! -e "$S/.installed-$id" ]; then
        case " $STATE_PLUGINS_MISSING " in *" $id "*) continue ;; esac
        case " $STATE_PLUGINS_STALE " in *" $id "*) pv="2026.6.8" ;; esac
      fi
      list="$list"',{"id":"'"$id"'","enabled":true,"origin":"global","version":"'"$pv"'"}'
    done
    echo '{"plugins":['"$list"']}' ;;
  *" plugins install "*)
    [ -z "$STATE_INSTALL_FAILS" ] || { echo "install failed" >&2; exit 1; }
    for id in $STATE_PLUGIN_IDS; do
      case " $* " in *" @openclaw/$id"*) touch "$S/.installed-$id" ;; esac
    done ;;
  *" exec -T openclaw-gateway node -e "*"/healthz"*)
    # HEALTHZ_FAILS=N: the first N probes find no listener; "always" never answers.
    [ -n "$HEALTHZ_FAILS" ] || exit 0
    [ "$HEALTHZ_FAILS" != always ] || exit 1
    n=$(cat "$HEALTHZ_COUNT" 2>/dev/null || echo 0)
    echo $((n + 1)) > "$HEALTHZ_COUNT"
    [ "$n" -ge "$HEALTHZ_FAILS" ] && exit 0
    exit 1 ;;
  *" --dry-run "*) [ -z "$DRY_RUN_REJECT" ] || { echo rejected >&2; exit 1; } ;;
  *" config patch --stdin "*) [ -z "$PATCH_NEEDS_RESTART" ] || echo "Restart the gateway to apply." ;;
  *" secrets reload "*) [ -z "$RELOAD_ERR" ] || { echo "$RELOAD_ERR" >&2; exit 1; } ;;
  *" secrets audit "*)
    # $AUDIT_REPORT: a file holding the --json report to print; a clean one otherwise.
    if [ -n "$AUDIT_REPORT" ]; then cat "$AUDIT_REPORT"
    else echo '{"version":1,"status":"clean","summary":{},"findings":[]}'; fi
    exit "${AUDIT_EXIT:-0}" ;;
  *" plugins update "*) [ -n "$PLUGINS_STUCK" ] || touch "$PLUGINS_FIXED" ;;
esac
exit 0
"""

LOGGING_SH = """#!/bin/sh
echo "%s" >> "$DOCKER_CALL_LOG"
"""

# Stands in for scripts/check-cron-declarations.sh: logs, then exits with
# CRON_SWEEP_EXIT (default 0, every declaration agrees).
CRON_SWEEP_SH = """#!/bin/sh
echo "cron-declarations" >> "$DOCKER_CALL_LOG"
exit "${CRON_SWEEP_EXIT:-0}"
"""

# Stands in for scripts/check-skill-declarations.sh: logs, then exits with
# SKILL_SWEEP_EXIT (default 0, every skill matches its declaration).
SKILL_SWEEP_SH = """#!/bin/sh
echo "skill-declarations" >> "$DOCKER_CALL_LOG"
exit "${SKILL_SWEEP_EXIT:-0}"
"""

# Stands in for scripts/check-agent-declarations.sh: logs, then exits with
# AGENT_SWEEP_EXIT (default 0, every agent matches its declaration).
AGENT_SWEEP_SH = """#!/bin/sh
echo "agent-declarations" >> "$DOCKER_CALL_LOG"
exit "${AGENT_SWEEP_EXIT:-0}"
"""

# Stands in for scripts/check-health-declarations.sh: logs, then exits with
# HEALTH_SWEEP_EXIT (default 0, every copy matches the health page).
HEALTH_SWEEP_SH = """#!/bin/sh
echo "health-declarations" >> "$DOCKER_CALL_LOG"
exit "${HEALTH_SWEEP_EXIT:-0}"
"""

# Stands in for scripts/check-persona-layers.py: logs, then exits with
# PERSONA_LAYERS_EXIT (default 0, every persona file is rules only).
PERSONA_LAYERS_PY = """import os, sys
open(os.environ["DOCKER_CALL_LOG"], "a").write("persona-layers\\n")
sys.exit(int(os.environ.get("PERSONA_LAYERS_EXIT", "0")))
"""

# Stands in for scripts/ledger-persona/ledger-persona.py: logs the command it
# was given and exits with $LEDGER_<COMMAND>_EXIT (default 0).
LEDGER_PERSONA_PY = """import os, sys
cmd = sys.argv[1]
open(os.environ["DOCKER_CALL_LOG"], "a").write("ledger-" + cmd + "\\n")
print("ledger persona: stub " + cmd)
sys.exit(int(os.environ.get("LEDGER_" + cmd.upper() + "_EXIT", "0")))
"""

# Stands in for scripts/reminder-bot/build-image.sh: --tag prints a fixed tag,
# --check exits 1 while $REMINDER_IMAGE_MISSING is set.
REMINDER_BUILD_SH = """#!/bin/sh
case "$1" in
  --tag) echo abc1234 ;;
  --check)
    echo "reminder-check" >> "$DOCKER_CALL_LOG"
    [ -z "$REMINDER_IMAGE_MISSING" ]
    ;;
esac
"""

PHASES = ["prepare", "modules", "build", "up", "configure", "post_up", "smoke"]

# Platform steps and OpenClaw phases in the order deploy.sh ran them before the
# split; `openclaw:<phase>` marks a phase call, the rest are platform steps.
DEPLOY_ORDER = [
    "openclaw:prepare",
    "embed-origin",
    "openclaw:modules",
    "render-heartbeat",
    "contract-static",
    "contract-static",
    "contract-static",
    "contract-static",
    "contract-static",
    "contract-static",
    "contract-static",
    "openclaw:build",
    "compose-up",
    "openclaw:up",
    "openclaw:configure",
    "prometheus-reload",
    "grafana-alerting-reload",
    "grafana-datasources-reload",
    "openclaw:post_up",
    "compose-ps",
    "compose-ps",
    "openclaw:smoke",
    "contract-enforce",
    "ledger-install",
    "ledger-check",
    "cron-declarations",
    "builder-gc",
    "tmp-scratch",
]


@pytest.fixture
def env(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text(DOCKER_STUB)
    stub.chmod(0o755)
    env_file = tmp_path / "stack.env"
    env_file.write_text("OPENCLAW_GATEWAY_TOKEN=t\n")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    call_log = tmp_path / "docker-calls.log"
    call_log.write_text("")
    # The learning page in its own directory, the gateway's read-write bind (issue 918).
    page = tmp_path / "memory/domains/learning/learning.md"
    page.parent.mkdir(parents=True)
    page.write_text("# Learning\n")
    return {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "TMPDIR": str(scratch),
        "DOCKER_CALL_LOG": str(call_log),
        "REPO_DIR": str(REPO),
        "ENV_FILE": str(env_file),
        # Absent: the uid-1000 ownership check then finds nothing to refuse.
        "OPENCLAW_CONFIG_DIR": str(tmp_path / "no-config"),
        "OPENCLAW_WORKSPACE_DIR": str(tmp_path / "workspace"),
        "LIFEKIT_LIFE_DIR": str(tmp_path / "memory"),
        "LIFEKIT_STATE_DIR_HOST": str(tmp_path / "state"),
        "LEGACY_CONTAINERS": "",
        "RUNNING_VER": "2026.9.4",
        "BUILT_VER": "2026.9.5",
        "IMG_STATE": str(tmp_path / "images"),
        "RUN_IMAGE": "f6e77bf93da9",
        "NEW_IMAGE": "5ab1c2d3e4f5",
        "PREV_IMAGE": "",
        "PREV_VER": "",
        "NO_GATEWAY": "",
        "NO_PROJECT_GATEWAY": "",
        "NO_RUNNING_GATEWAY": "",
        "HEALTHZ_FAILS": "",
        "HEALTHZ_COUNT": str(tmp_path / "healthz-count"),
        "RUN_UNADDRESSABLE": "",
        "PLUGINS_FIXED": str(tmp_path / "plugins-fixed"),
        "PLUGINS_STUCK": "",
        "PLUGINS_LIST_BROKEN": "",
        "STATE_PLUGIN_IDS": " ".join(STATE_PLUGIN_IDS),
        "STATE_PLUGINS_MISSING": "",
        "STATE_PLUGINS_STALE": "",
        "STATE_INSTALL_FAILS": "",
        "PATCH_NEEDS_RESTART": "",
        "MISSING_NETWORKS": "",
        "AUDIT_REPORT": "",
        "AUDIT_EXIT": "",
    }


def stub(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)


def marker(line: str) -> str | None:
    if line.startswith(("openclaw:", "contract-", "ledger-")) or line in {
        "embed-origin",
        "render-heartbeat",
        "cron-declarations",
        "builder-gc",
        "tmp-scratch",
    }:
        return line
    if "up -d --build" in line:
        return "compose-up"
    if "kill -s HUP prometheus" in line:
        return "prometheus-reload"
    if line.endswith(" ps"):
        return "compose-ps"
    if "alerting/reload" in line:
        return "grafana-alerting-reload"
    if "datasources/reload" in line:
        return "grafana-datasources-reload"
    return None


def full_deploy(
    env,
    tmp_path,
    env_text="LIFEKIT_TELEGRAM_CHAT=123\n",
    identity=None,
    edge=None,
    oc_relay="#!/bin/sh\nexit 0\n",
):
    """Run deploy.sh end to end in a scratch repo; return (result, trace, repo).

    `identity` is the body of a stub scripts/deploy-identity.sh, which the
    deploy calls only once LOGTO_DB_PASSWORD is in the env file; `edge` the
    body of a stub scripts/deploy-edge.sh, called only once identity is up
    and the edge's three secrets are in it; `oc_relay` the body of
    scripts/oc-relay/install-oc-relay.sh.
    """
    fake = tmp_path / "repo"
    (fake / "scripts/lib").mkdir(parents=True)
    shutil.copy(REPO / "scripts/deploy.sh", fake / "scripts/deploy.sh")
    shutil.copy(LIB, fake / "scripts/lib/deploy-common.sh")
    shutil.copy(PATHS_LIB, fake / "scripts/lib/openclaw-paths.sh")
    shutil.copy(STATE_LIB, fake / "scripts/lib/deploy-state.sh")
    stub(
        fake / "scripts/deploy-openclaw.sh",
        "".join(
            f'openclaw_phase_{p}() {{ echo "openclaw:{p}" >> "$DOCKER_CALL_LOG"; }}\n'
            for p in PHASES
        ),
    )
    stub(fake / "scripts/deploy-embed-origin.sh", LOGGING_SH % "embed-origin")
    stub(fake / "scripts/deploy-grafana-oidc.sh", "#!/bin/sh\nexit 0\n")
    stub(fake / "scripts/render-heartbeat.sh", LOGGING_SH % "render-heartbeat")
    stub(fake / "scripts/check-cron-declarations.sh", CRON_SWEEP_SH)
    stub(fake / "scripts/check-skill-declarations.sh", SKILL_SWEEP_SH)
    stub(fake / "scripts/check-agent-declarations.sh", AGENT_SWEEP_SH)
    stub(fake / "scripts/check-health-declarations.sh", HEALTH_SWEEP_SH)
    stub(fake / "scripts/check-persona-layers.py", PERSONA_LAYERS_PY)
    stub(fake / "scripts/docker-builder-gc.sh", LOGGING_SH % "builder-gc")
    stub(fake / "scripts/oc-relay/install-oc-relay.sh", oc_relay)
    stub(fake / "scripts/tmp-scratch-policy.sh", LOGGING_SH % "tmp-scratch")
    stub(fake / "scripts/ledger-persona/ledger-persona.py", LEDGER_PERSONA_PY)
    stub(fake / "scripts/reminder-bot/build-image.sh", REMINDER_BUILD_SH)
    stub(
        fake / "scripts/platform-contract.py",
        "import os, sys\n"
        "sys.stdin.read()  # drain, like the real one: a writer must not hit a closed pipe\n"
        'open(os.environ["DOCKER_CALL_LOG"], "a").write("contract-" + sys.argv[1].lstrip("-") + "\\n")\n',
    )
    stub(
        fake / "scripts/check-wger-compose.py",
        "import sys\nsys.stdin.read()  # drain, like the real one\n",
    )
    alert_dir = fake / "compose/observability/grafana/provisioning/alerting"
    alert_dir.mkdir(parents=True)
    (alert_dir / "contact-points.yml.tmpl").write_text("chat: __TELEGRAM_CHAT_ID__\n")
    (fake / "compose/docker-compose.yml").write_text("")
    bin_dir = tmp_path / "bin"
    stub(bin_dir / "git", '#!/bin/sh\necho "  HEAD branch: main"\n')
    stub(bin_dir / "curl", '#!/bin/sh\necho "curl $*" >> "$DOCKER_CALL_LOG"\n')
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    if identity is not None:
        stub(fake / "scripts/deploy-identity.sh", identity)
    if edge is not None:
        stub(fake / "scripts/deploy-edge.sh", edge)
    Path(env["ENV_FILE"]).write_text(env_text)

    r = subprocess.run(
        ["bash", str(fake / "scripts/deploy.sh")],
        env={
            **env,
            "REPO_DIR": str(fake),
            "LIFEKIT_DEPLOY_REEXEC": "1",
            "LIFEKIT_STATE_DIR_HOST": str(state_dir),
            "DOCKER_GID": "999",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return r, Path(env["DOCKER_CALL_LOG"]).read_text().splitlines(), fake


def test_deploy_runs_each_openclaw_phase_at_its_point_in_the_platform_sequence(
    env, tmp_path
):
    r, trace, fake = full_deploy(env, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "✓ deploy complete." in r.stdout
    assert [m for m in map(marker, trace) if m] == DEPLOY_ORDER
    # The platform project no longer names, starts or manages OpenClaw's
    # services, and is never told to remove orphans.
    platform = [
        line for line in trace if f"-f {fake}/compose/docker-compose.yml" in line
    ]
    assert platform
    assert not [
        line
        for line in platform
        if any(svc in line.split() for svc in OPENCLAW_SERVICES)
        or "--remove-orphans" in line
    ]
    openclaw = [line for line in trace if " -p openclaw " in f" {line} "]
    assert openclaw == [
        f"compose -p openclaw --env-file {env['ENV_FILE']} "
        f"-f {fake}/compose/openclaw/docker-compose.yml {args}"
        for args in ("--profile * config --format json", "ps")
    ]
    # No LOGTO_DB_PASSWORD rendered yet: the identity project is declared
    # (static check) but never brought up, and the deploy stays green.
    identity = [line for line in trace if " -p identity " in f" {line} "]
    assert identity == [
        f"compose -p identity --env-file {env['ENV_FILE']} "
        f"-f {fake}/compose/identity/docker-compose.yml config --format json"
    ]
    assert "LOGTO_DB_PASSWORD is not in" in r.stderr
    # Nor the edge secrets: declared, and only traefik comes up, for the
    # OpenClaw scrape route that needs no sign-in.
    edge = [line for line in trace if " -p edge " in f" {line} "]
    assert edge == [
        f"compose -p edge --env-file {env['ENV_FILE']} "
        f"-f {fake}/compose/edge/docker-compose.yml {args}"
        for args in (
            "config --format json",
            "up -d --no-deps --wait --wait-timeout 120 traefik",
        )
    ]
    assert "(0/3); project edge brought up as traefik only" in r.stderr


def test_a_vault_without_the_learning_directory_gets_it_and_every_phase_still_runs(
    env, tmp_path
):
    # docker would create the missing bind source empty and root-owned in the
    # vault; the deploy creates it as the vault's owner instead, warns that
    # learnclaw's record has no page yet, and holds nothing back.
    (tmp_path / "memory/domains/learning/learning.md").unlink()
    (tmp_path / "memory/domains/learning").rmdir()
    (tmp_path / "repo/compose/observability/prometheus").mkdir(parents=True)
    r, trace, _fake = full_deploy(
        env, tmp_path, env_text="LIFEKIT_TELEGRAM_CHAT=123\nLEARN_MCP_TOKEN=x\n"
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert [m for m in map(marker, trace) if m and m.startswith("openclaw:")] == [
        f"openclaw:{p}" for p in PHASES
    ]
    assert [
        line for line in trace if " -p learn-mcp " in f" {line} " and " up " in line
    ]
    learning = tmp_path / "memory/domains/learning"
    assert learning.is_dir()
    assert learning.stat().st_uid == os.getuid()
    assert not list(learning.iterdir())
    assert "learning.md is missing; learnclaw's record writes fail" in r.stderr


@pytest.mark.parametrize(
    ("install_exit", "check_exit", "ok", "ran", "message"),
    [
        (0, 0, True, ["ledger-install", "ledger-check"], None),
        # Drift or a retired copy that install cannot clear: loud, not red.
        (0, 1, True, ["ledger-install", "ledger-check"], "still reports drift"),
        (0, 2, False, ["ledger-install", "ledger-check"], "the check could not run"),
        # A failed install skips the check and fails the deploy.
        (2, 0, False, ["ledger-install"], "install failed"),
    ],
)
def test_ledger_persona_is_installed_then_checked_on_every_deploy(
    env, tmp_path, install_exit, check_exit, ok, ran, message
):
    r, trace, _ = full_deploy(
        {
            **env,
            "LEDGER_INSTALL_EXIT": str(install_exit),
            "LEDGER_CHECK_EXIT": str(check_exit),
        },
        tmp_path,
    )
    assert [t for t in trace if t.startswith("ledger-")] == ran
    # The rest of the deploy still ran either way.
    assert "builder-gc" in trace
    assert (r.returncode == 0) is ok, r.stdout + r.stderr
    assert ("✓ deploy complete." in r.stdout) is ok
    if message:
        assert message in r.stderr
    else:
        assert "ledger persona:" not in r.stderr


@pytest.mark.parametrize(("sweep_exit", "ok"), [(0, True), (1, False), (3, False)])
def test_cron_declaration_drift_fails_the_deploy_after_the_rest_ran(
    env, tmp_path, sweep_exit, ok
):
    r, trace, _ = full_deploy({**env, "CRON_SWEEP_EXIT": str(sweep_exit)}, tmp_path)
    assert trace.count("cron-declarations") == 1
    assert "builder-gc" in trace and "tmp-scratch" in trace
    assert (r.returncode == 0) is ok, r.stdout + r.stderr
    assert ("cron declarations:" in r.stderr) is not ok


@pytest.mark.parametrize(("sweep_exit", "ok"), [(0, True), (1, False), (3, False)])
def test_skill_declaration_drift_fails_the_deploy_after_the_rest_ran(
    env, tmp_path, sweep_exit, ok
):
    r, trace, _ = full_deploy({**env, "SKILL_SWEEP_EXIT": str(sweep_exit)}, tmp_path)
    assert trace.count("skill-declarations") == 1
    assert "builder-gc" in trace and "tmp-scratch" in trace
    assert (r.returncode == 0) is ok, r.stdout + r.stderr
    assert ("skill declarations:" in r.stderr) is not ok


@pytest.mark.parametrize(("sweep_exit", "ok"), [(0, True), (1, False), (3, False)])
def test_agent_declaration_drift_fails_the_deploy_after_the_rest_ran(
    env, tmp_path, sweep_exit, ok
):
    r, trace, _ = full_deploy({**env, "AGENT_SWEEP_EXIT": str(sweep_exit)}, tmp_path)
    assert trace.count("agent-declarations") == 1
    assert "builder-gc" in trace and "tmp-scratch" in trace
    assert (r.returncode == 0) is ok, r.stdout + r.stderr
    assert ("agent declarations:" in r.stderr) is not ok


@pytest.mark.parametrize(("sweep_exit", "ok"), [(0, True), (1, False), (3, False)])
def test_health_declaration_drift_fails_the_deploy_after_the_rest_ran(
    env, tmp_path, sweep_exit, ok
):
    r, trace, _ = full_deploy({**env, "HEALTH_SWEEP_EXIT": str(sweep_exit)}, tmp_path)
    assert trace.count("health-declarations") == 1
    assert "builder-gc" in trace and "tmp-scratch" in trace
    assert (r.returncode == 0) is ok, r.stdout + r.stderr
    assert ("health declarations:" in r.stderr) is not ok


@pytest.mark.parametrize(("check_exit", "ok"), [(0, True), (1, False)])
def test_a_persona_layer_violation_fails_the_deploy_after_the_rest_ran(
    env, tmp_path, check_exit, ok
):
    r, trace, _ = full_deploy({**env, "PERSONA_LAYERS_EXIT": str(check_exit)}, tmp_path)
    assert trace.count("persona-layers") == 1
    assert "builder-gc" in trace and "tmp-scratch" in trace
    assert (r.returncode == 0) is ok, r.stdout + r.stderr
    assert ("persona layers:" in r.stderr) is not ok


@pytest.mark.parametrize("installed", [True, False])
def test_every_deploy_fails_while_the_gateway_relay_key_is_missing(
    env, tmp_path, installed
):
    """Issue 813: the gateway mounted a relay ssh_config that was never
    installed; the deploy runs the installer's own --check."""
    secrets = tmp_path / "lifekit-secrets"
    keydir = secrets / "oc-relay"
    keydir.mkdir(parents=True)  # what Docker leaves behind
    if installed:
        for name in ("ssh_config", "id_ed25519", "known_hosts"):
            (keydir / name).write_text("")
    r, trace, _ = full_deploy(
        {**env, "LIFEKIT_SECRETS_DIR": str(secrets)},
        tmp_path,
        oc_relay=(REPO / "scripts/oc-relay/install-oc-relay.sh").read_text(),
    )
    assert "builder-gc" in trace and "tmp-scratch" in trace
    assert (r.returncode == 0) is installed, r.stdout + r.stderr
    assert ("✓ deploy complete." in r.stdout) is installed
    assert (
        "gateway relay: the gateway cannot reach kit-relay" in r.stderr
    ) is not installed


def test_identity_oidc_network_is_created_before_the_platform_up(env, tmp_path):
    r, trace, _ = full_deploy(env, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    create = trace.index("network inspect identity-oidc")
    up = next(i for i, line in enumerate(trace) if "up -d --build" in line)
    assert create < up


class ComposeLoader(yaml.SafeLoader):
    """SafeLoader that reads compose's merge tags (`!reset`, `!override`, as
    in the trusted-proxy overlay) as the plain value they tag."""


def _untagged(loader: yaml.SafeLoader, node: yaml.Node):
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_scalar(node)


for _tag in ("!reset", "!override"):
    ComposeLoader.add_constructor(_tag, _untagged)


def external_networks(compose_file: Path) -> set[str]:
    """The Docker names of the networks a compose file declares external."""
    doc = yaml.load(compose_file.read_text(), Loader=ComposeLoader)
    networks = (doc.get("networks") if isinstance(doc, dict) else None) or {}
    return {
        (spec or {}).get("name", key)
        for key, spec in networks.items()
        if (spec or {}).get("external")
    }


def test_every_external_network_in_compose_is_created_before_its_first_user(
    env, tmp_path
):
    """No compose project creates a network it declares external, so its `up`
    fails until something else has. lifekit-shared went missing that way once
    the only project that created it was retired. This holds the whole class:
    every network a compose file here declares external is created by the
    deploy when missing, before the first `up`, and before `prepare` when the
    OpenClaw project declares it (`prepare`'s onboard `run` joins the
    gateway's networks)."""
    declared: dict[str, list[str]] = {}
    for compose_file in sorted(REPO.glob("compose/**/*.yml")):
        for name in external_networks(compose_file):
            declared.setdefault(name, []).append(str(compose_file.relative_to(REPO)))
    # The discovery reads the files: an empty set would pass vacuously.
    assert "lifekit-shared" in declared
    gateway = external_networks(REPO / "compose/openclaw/docker-compose.yml")

    r, trace, _ = full_deploy(
        {**env, "MISSING_NETWORKS": " ".join(sorted(declared))}, tmp_path
    )
    assert r.returncode == 0, r.stdout + r.stderr
    first_up = next(i for i, line in enumerate(trace) if " up " in f" {line} ")
    prepare = trace.index("openclaw:prepare")
    for name, files in sorted(declared.items()):
        created = [
            i
            for i, line in enumerate(trace)
            if line.startswith("network create") and line.split()[-1] == name
        ]
        assert created, f"{name}, external in {files}, is never created by the deploy"
        assert created[0] < first_up, f"{name} is created after the first up"
        if name in gateway:
            assert created[0] < prepare, f"{name} is created after prepare"


@pytest.mark.parametrize("missing", [True, False])
def test_lifekit_shared_network_is_a_plain_bridge_created_only_when_missing(
    env, tmp_path, missing
):
    """The shape the network already has on the box: a bridge on Docker's
    default address pool, neither internal nor on a pinned subnet. An existing
    network is left alone."""
    r, trace, _ = full_deploy(
        {**env, "MISSING_NETWORKS": "lifekit-shared" if missing else ""}, tmp_path
    )
    assert r.returncode == 0, r.stdout + r.stderr
    creates = [
        line
        for line in trace
        if line.startswith("network create") and "lifekit-shared" in line.split()
    ]
    assert creates == (["network create lifekit-shared"] if missing else [])


def test_wger_gateway_network_is_ensured_before_either_up(env, tmp_path):
    r, trace, _ = full_deploy(env, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    inspect = trace.index("network inspect wger-gateway")
    first_up = next(i for i, line in enumerate(trace) if " up " in f" {line} ")
    assert inspect < first_up


IDENTITY_STUB = """#!/bin/sh
echo "identity-$1" >> "$DOCKER_CALL_LOG"
if [ "$1" = endpoints ] && [ -z "$NO_ENDPOINTS" ]; then
  echo IDENTITY_ENDPOINT=https://box.example.ts.net:3001
  echo IDENTITY_ADMIN_ENDPOINT=https://box.example.ts.net:3002
fi
[ "$1" != check ] || [ -z "$CHECK_DRIFT" ]
"""


@pytest.mark.parametrize("drift", [False, True])
def test_identity_comes_up_once_its_password_is_rendered(env, tmp_path, drift):
    if drift:
        env["CHECK_DRIFT"] = "1"
    r, trace, fake = full_deploy(
        env,
        tmp_path,
        env_text="LIFEKIT_TELEGRAM_CHAT=123\nLOGTO_DB_PASSWORD=abc\n",
        identity=IDENTITY_STUB,
    )
    # Serve or sign-in-mode drift is report-only: a red line, never a red deploy.
    assert r.returncode == 0, r.stdout + r.stderr
    assert ("✗ identity provider: not yet converged" in r.stderr) == drift
    prefix = (
        f"compose -p identity --env-file {env['ENV_FILE']} "
        f"-f {fake}/compose/identity/docker-compose.yml "
    )
    steps = [
        line[len(prefix) :]
        if line.startswith(prefix)
        else ("up -d --build" if "up -d --build" in line else line)
        for line in trace
        if line.startswith(prefix)
        or line.startswith(("identity-", "contract-enforce"))
        or "up -d --build" in line
    ]
    assert steps == [
        "config --format json",
        "up -d --build",
        "identity-endpoints",
        "up -d --wait --wait-timeout 300",
        "ps",
        "contract-enforce",
        "identity-check",
    ]
    assert "issuer https://box.example.ts.net:3001/oidc" in r.stdout


def test_identity_without_an_issuer_fails_the_deploy_and_stays_down(env, tmp_path):
    env["NO_ENDPOINTS"] = "1"
    r, trace, fake = full_deploy(
        env,
        tmp_path,
        env_text="LIFEKIT_TELEGRAM_CHAT=123\nLOGTO_DB_PASSWORD=abc\n",
        identity=IDENTITY_STUB,
    )
    assert r.returncode != 0
    assert "issuer URL undecidable" in r.stderr
    assert not [line for line in trace if " -p identity " in line and " up " in line]
    assert "identity-check" not in trace


EDGE_STUB = """#!/bin/sh
echo "edge-$1 IDENTITY_ENDPOINT=$IDENTITY_ENDPOINT" >> "$DOCKER_CALL_LOG"
if [ "$1" = domains ] && [ -z "$NO_DOMAINS" ]; then
  echo "EDGE_REDIRECT_DOMAINS=box.example.ts.net:*"
fi
[ "$1" != check ] || [ -z "$EDGE_DRIFT" ]
"""

EDGE_SECRETS = (
    "EDGE_OIDC_CLIENT_ID=id\nEDGE_OIDC_CLIENT_SECRET=s\nEDGE_COOKIE_SECRET='c'\n"
)


def edge_steps(trace, env, fake):
    prefix = (
        f"compose -p edge --env-file {env['ENV_FILE']} "
        f"-f {fake}/compose/edge/docker-compose.yml "
    )
    return [
        line[len(prefix) :] if line.startswith(prefix) else line
        for line in trace
        if line.startswith((prefix, "edge-", "identity-", "contract-enforce"))
    ]


@pytest.mark.parametrize("drift", [False, True])
def test_edge_comes_up_after_identity_once_its_secrets_are_rendered(
    env, tmp_path, drift
):
    if drift:
        env["EDGE_DRIFT"] = "1"
    r, trace, fake = full_deploy(
        env,
        tmp_path,
        env_text="LIFEKIT_TELEGRAM_CHAT=123\nLOGTO_DB_PASSWORD=abc\n" + EDGE_SECRETS,
        identity=IDENTITY_STUB,
        edge=EDGE_STUB,
    )
    # Serve not yet pointed at the gate is report-only: a red line, never a
    # red deploy.
    assert r.returncode == 0, r.stdout + r.stderr
    assert ("✗ sign-in gate: not yet converged" in r.stderr) == drift
    issuer = "IDENTITY_ENDPOINT=https://box.example.ts.net:3001"
    assert edge_steps(trace, env, fake) == [
        "config --format json",
        "identity-endpoints",
        f"edge-domains {issuer}",
        "up -d --wait --wait-timeout 120",
        "ps",
        "contract-enforce",
        "identity-check",
        f"edge-check {issuer}",
    ]
    assert "redirects limited to box.example.ts.net:*" in r.stdout


EDGE_CHECK_FAILS = """#!/bin/sh
if [ "$1" = domains ]; then echo "EDGE_REDIRECT_DOMAINS=box.example.ts.net:*"; exit 0; fi
echo "%s"
exit 1
"""


@pytest.mark.parametrize(
    ("finding", "pointer", "not_pointer"),
    [
        (
            "  tailscale funnel :443/xui -> http://127.0.0.1:2053: "
            "PUBLIC and not on the allowlist",
            '"Public Funnel allowlist"',
            '"Tailnet sign-in gate"',
        ),
        (
            "  tailscale serve :3000: https -> http://127.0.0.1:3000, "
            "not the sign-in gate (127.0.0.1:18890)",
            '"Tailnet sign-in gate"',
            '"Public Funnel allowlist"',
        ),
    ],
)
def test_a_failed_edge_check_points_at_the_runbook_section_for_its_finding(
    env, tmp_path, finding, pointer, not_pointer
):
    r, _, _ = full_deploy(
        env,
        tmp_path,
        env_text="LIFEKIT_TELEGRAM_CHAT=123\nLOGTO_DB_PASSWORD=abc\n" + EDGE_SECRETS,
        identity=IDENTITY_STUB,
        edge=EDGE_CHECK_FAILS % finding,
    )
    # Report-only either way: the finding is shown, the deploy stays green.
    assert r.returncode == 0, r.stdout + r.stderr
    assert finding in r.stdout
    assert pointer in r.stderr
    assert not_pointer not in r.stderr
    sections = {
        line.removeprefix("## ").removeprefix("### ")
        for line in (REPO / "docs/runbook.md").read_text().splitlines()
        if line.startswith(("## ", "### "))
    }
    assert pointer.strip('"') in sections


@pytest.mark.parametrize(
    ("env_text", "expect"),
    [
        # Secrets rendered, but identity is not (no LOGTO_DB_PASSWORD).
        (EDGE_SECRETS, "the identity project is not up"),
        # Identity up, one edge secret missing.
        (
            "LOGTO_DB_PASSWORD=abc\nEDGE_OIDC_CLIENT_ID=id\nEDGE_COOKIE_SECRET=c\n"
            "EDGE_OIDC_CLIENT_SECRET=\n",
            "(2/3); project edge brought up as traefik only",
        ),
    ],
)
def test_edge_is_traefik_only_until_identity_and_all_its_secrets(
    env, tmp_path, env_text, expect
):
    r, trace, fake = full_deploy(
        env,
        tmp_path,
        env_text="LIFEKIT_TELEGRAM_CHAT=123\n" + env_text,
        identity=IDENTITY_STUB,
        edge=EDGE_STUB,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert expect in r.stderr
    # No oauth2-proxy and no gated-port check: traefik alone, for OpenClaw's
    # service route.
    assert [
        s for s in edge_steps(trace, env, fake) if s.startswith(("edge-", "up "))
    ] == ["up -d --no-deps --wait --wait-timeout 120 traefik"]


def test_edge_without_redirect_domains_fails_the_deploy_and_stays_down(env, tmp_path):
    env["NO_DOMAINS"] = "1"
    r, trace, fake = full_deploy(
        env,
        tmp_path,
        env_text="LIFEKIT_TELEGRAM_CHAT=123\nLOGTO_DB_PASSWORD=abc\n" + EDGE_SECRETS,
        identity=IDENTITY_STUB,
        edge=EDGE_STUB,
    )
    assert r.returncode != 0
    assert "redirect domains undecidable" in r.stderr
    steps = edge_steps(trace, env, fake)
    assert "up -d --wait --wait-timeout 120" not in steps
    assert "up -d --no-deps --wait --wait-timeout 120 traefik" in steps
    assert not [s for s in steps if s.startswith("edge-check")]


def image_tags(env):
    """The stub image store's tags: {"repo:tag": image id}."""
    state = Path(env["IMG_STATE"])
    return {
        f.name.replace("lifekit-openclaw_", "lifekit-openclaw:"): f.read_text().strip()
        for f in state.iterdir()
        if f.is_file() and not f.name.startswith(".")
    }


def build_phase(env, extra_env=None):
    script = f"""
set -euo pipefail
source {LIB}
source {OPENCLAW}
rc=0
openclaw_phase_build || rc=$?
echo "rc=$rc"
echo "failures=${{#DEPLOY_FAILURES[@]}}"
for f in "${{DEPLOY_FAILURES[@]}}"; do echo "failure: $f"; done
"""
    return subprocess.run(
        ["bash", "-c", script],
        env={**env, **(extra_env or {})},
        capture_output=True,
        text=True,
        check=False,
    )


def test_build_on_version_bump_with_repinned_plugins_returns_zero_and_queues_nothing(
    env,
):
    r = build_phase(env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "rc=0" in r.stdout.splitlines()
    assert "failures=0" in r.stdout.splitlines()
    assert "plugin codex is 2026.6.8, core is 2026.9.5; updating" in r.stderr
    calls = Path(env["DOCKER_CALL_LOG"]).read_text()
    assert "stop openclaw-cli openclaw-gateway" in calls
    assert "doctor --fix --non-interactive" in calls
    # The fallback targets the core's own version; npm's latest runs ahead of it.
    assert "plugins update @openclaw/codex@2026.9.5" in calls
    assert "@latest" not in calls


def test_build_with_plugins_still_off_core_queues_a_failure_without_aborting(env):
    r = build_phase(env, {"PLUGINS_STUCK": "1"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "rc=0" in r.stdout.splitlines()
    assert (
        "failure: plugins still off core 2026.9.5 after update: codex 2026.6.8"
        in r.stdout
    )


def test_build_on_version_bump_installs_a_state_plugin_left_off_core_before_parity(
    env,
):
    # OpenClaw 2026.12.14 on a state copy: the doctor pass left the ClawHub
    # install of searxng on the old version, and `plugins update` found no
    # tracked plugin for its spec, so the parity check could only go red.
    r = build_phase(env, {"STATE_PLUGINS_STALE": "searxng"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "failures=0" in r.stdout.splitlines()
    calls = Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()
    install = [i for i, c in enumerate(calls) if " plugins install " in c]
    assert [calls[i].split(" openclaw-gateway ", 1)[1] for i in install] == [
        "plugins install @openclaw/searxng-plugin@2026.9.5 --force --no-enable"
    ]
    assert (
        "run --rm --no-deps -T --entrypoint openclaw openclaw-gateway"
        in calls[install[0]]
    )
    doctor = next(i for i, c in enumerate(calls) if "doctor --fix" in c)
    update = next(i for i, c in enumerate(calls) if " plugins update " in c)
    assert doctor < install[0] < update
    assert not any("plugins update @openclaw/searxng" in c for c in calls)


def test_build_with_an_unreadable_plugin_list_queues_a_failure_and_installs_nothing(
    env,
):
    r = build_phase(env, {"PLUGINS_LIST_BROKEN": "1", "PLUGINS_STUCK": "1"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert (
        "failure: plugins list could not be read after the upgrade; "
        "declared state-dir plugins not installed" in r.stdout
    )
    calls = Path(env["DOCKER_CALL_LOG"]).read_text()
    assert " plugins install " not in calls


def test_build_keeps_the_running_image_as_prev_across_the_build_that_moves_local(env):
    # The 2026-10-07 failure: `compose build` re-tags :local to the new image,
    # and under the containerd store the running image is then unaddressable
    # by id. The pin tag taken before the build is what :prev is promoted from.
    r = build_phase(env)
    assert r.returncode == 0, r.stdout + r.stderr
    calls = Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()
    pin = next(
        i
        for i, c in enumerate(calls)
        if c == "tag sha256:f6e77bf93da9000000000000 lifekit-openclaw:pin"
    )
    build = next(
        i for i, c in enumerate(calls) if c.endswith(" build openclaw-gateway")
    )
    promote = calls.index("tag lifekit-openclaw:pin lifekit-openclaw:prev")
    stop = next(
        i for i, c in enumerate(calls) if "stop openclaw-cli openclaw-gateway" in c
    )
    assert pin < build < promote < stop
    assert image_tags(env) == {
        "lifekit-openclaw:local": env["NEW_IMAGE"],
        "lifekit-openclaw:prev": env["RUN_IMAGE"],
    }


def test_build_promotion_drops_the_image_the_old_prev_pointed_to(env):
    r = build_phase(env, {"PREV_IMAGE": "0ld0ld0ld0ld"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert image_tags(env)["lifekit-openclaw:prev"] == env["RUN_IMAGE"]
    assert "rmi 0ld0ld0ld0ld" in Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()


def test_build_without_a_version_change_leaves_no_pin_and_prev_alone(env):
    # A same-version rebuild that yields the same image id: :local still tags
    # it, so the pin goes. :prev is never retagged.
    r = build_phase(
        env,
        {
            "RUNNING_VER": "2026.9.5",
            "PREV_IMAGE": "0ld0ld0ld0ld",
            "NEW_IMAGE": "f6e77bf93da9",
        },
    )
    assert r.returncode == 0, r.stdout + r.stderr
    tags = image_tags(env)
    assert "lifekit-openclaw:pin" not in tags
    assert tags["lifekit-openclaw:prev"] == "0ld0ld0ld0ld"
    assert "lifekit-openclaw:prev" not in " ".join(
        c
        for c in Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()
        if c.startswith("tag ")
    )


def test_build_without_a_version_change_cannot_untag_the_image_a_container_uses(env):
    # A same-version rebuild with a new image id: the pin is the running
    # image's last tag, docker refuses to drop it, and the deploy goes on.
    # The next deploy removes it once the recreated gateway has moved off.
    r = build_phase(env, {"RUNNING_VER": "2026.9.5", "PREV_IMAGE": "0ld0ld0ld0ld"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "rc=0" in r.stdout.splitlines()
    tags = image_tags(env)
    assert tags["lifekit-openclaw:pin"] == env["RUN_IMAGE"]
    assert tags["lifekit-openclaw:prev"] == "0ld0ld0ld0ld"


def test_build_clears_a_stale_pin_before_pinning_again(env):
    state = Path(env["IMG_STATE"])
    state.mkdir()
    (state / "lifekit-openclaw_pin").write_text("57a1e57a1e57")
    r = build_phase(env)
    assert r.returncode == 0, r.stdout + r.stderr
    tags = image_tags(env)
    assert "lifekit-openclaw:pin" not in tags
    assert tags["lifekit-openclaw:prev"] == env["RUN_IMAGE"]


def test_build_stops_before_the_gateway_when_the_running_image_cannot_be_pinned(env):
    # The box after 2026-10-07: :local already holds the new build, so the
    # running image has no tag and `docker tag` cannot reach it. No rollback
    # image means no swap.
    r = build_phase(env, {"RUN_UNADDRESSABLE": "1"})
    assert r.returncode == 1, r.stdout + r.stderr  # `exit 1` leaves the shell
    assert "cannot be pinned" in r.stderr
    assert "gateway was not touched" in r.stderr
    calls = Path(env["DOCKER_CALL_LOG"]).read_text()
    assert " stop " not in calls
    assert "doctor --fix" not in calls
    assert "lifekit-openclaw:prev" not in " ".join(
        c for c in calls.splitlines() if c.startswith("tag ")
    )


def test_build_accepts_an_existing_prev_of_the_running_version_when_unpinnable(env):
    # The one-time recovery: the operator rebuilt the running version and
    # tagged it :prev; the deploy keeps it and carries on with the swap.
    r = build_phase(
        env,
        {
            "RUN_UNADDRESSABLE": "1",
            "PREV_IMAGE": "9a9a9a9a9a9a",
            "PREV_VER": "2026.9.4",
        },
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "rc=0" in r.stdout.splitlines()
    assert "keeping existing :prev (OpenClaw 2026.9.4)" in r.stdout
    assert image_tags(env)["lifekit-openclaw:prev"] == "9a9a9a9a9a9a"
    assert "doctor --fix --non-interactive" in Path(env["DOCKER_CALL_LOG"]).read_text()


def test_build_refuses_an_unpinnable_image_when_prev_is_another_version(env):
    r = build_phase(
        env,
        {
            "RUN_UNADDRESSABLE": "1",
            "PREV_IMAGE": "9a9a9a9a9a9a",
            "PREV_VER": "2026.9.3",
        },
    )
    assert r.returncode == 1, r.stdout + r.stderr
    assert "prev is 2026.9.3, not 2026.9.4" in r.stderr
    assert "doctor --fix" not in Path(env["DOCKER_CALL_LOG"]).read_text()


def test_build_with_no_gateway_container_stops_on_a_version_change(env):
    # RUNNING_VER cannot come from nowhere in production; the stub reports one
    # regardless, which is what a bump with an unreadable container looks like.
    r = build_phase(env, {"NO_GATEWAY": "1"})
    assert r.returncode == 1, r.stdout + r.stderr
    assert "cannot be pinned" in r.stderr


def test_build_with_unchanged_version_migrates_nothing(env):
    r = build_phase(env, {"RUNNING_VER": "2026.9.5"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "rc=0" in r.stdout.splitlines()
    assert "failures=0" in r.stdout.splitlines()
    calls = Path(env["DOCKER_CALL_LOG"]).read_text()
    assert "doctor --fix" not in calls
    assert " stop " not in calls


def test_sourcing_defines_the_phases_and_runs_nothing(env):
    # Sourcing the lib a second time (deploy-openclaw.sh does) must not reset
    # a failure deploy.sh already queued.
    script = f"""
set -euo pipefail
source {LIB}
fail_later "queued before" 2>/dev/null
source {OPENCLAW}
declare -F | awk '{{print $3}}' | grep '^openclaw_phase_'
echo "failures=${{#DEPLOY_FAILURES[@]}}"
"""
    r = subprocess.run(
        ["bash", "-c", script], env=env, capture_output=True, text=True, check=False
    )
    assert r.returncode == 0, r.stderr
    *defined, failures = r.stdout.split()
    assert sorted(defined) == sorted(f"openclaw_phase_{p}" for p in PHASES)
    assert failures == "failures=1"
    assert Path(env["DOCKER_CALL_LOG"]).read_text() == ""


def run_phases(env, phases, extra_env=None, tmp_path=None):
    script = f"""
set -euo pipefail
source {LIB}
source {OPENCLAW}
""" + "".join(f"openclaw_phase_{p}\n" for p in phases)
    return subprocess.run(
        ["bash", "-c", script],
        env={**env, **(extra_env or {})},
        capture_output=True,
        text=True,
        check=False,
    )


def test_prepare_creates_the_scout_share_and_its_mountpoint(env, tmp_path):
    workspace = tmp_path / "no-config/agents/kit/workspace"
    workspace.mkdir(parents=True)
    r = run_phases(env, ["prepare"])
    assert r.returncode == 0, r.stdout + r.stderr
    share = tmp_path / "state/state/scout-candidates"
    assert share.stat().st_mode & 0o7777 == 0o2775
    assert (workspace / "scout-candidates").is_dir()
    # The vault pages Kit's workspace mounts read-only: file mountpoints,
    # so Docker does not create them as root-owned directories (issue 1096).
    pages = workspace / "vault-pages"
    assert all(p.is_file() for p in pages.iterdir())
    assert sorted(p.name for p in pages.iterdir()) == [
        "CORE.md",
        "career.md",
        "goals.md",
        "health.md",
    ]


def test_every_openclaw_phase_drives_the_openclaw_project_and_file(env, tmp_path):
    # post_up waits 30s for Telegram; the stub makes it instant.
    stub(Path(env["PATH"].split(":")[0]) / "sleep", "#!/bin/sh\nexit 0\n")
    r = run_phases(env, [p for p in PHASES if p != "modules"])
    assert r.returncode == 0, r.stdout + r.stderr
    compose = [
        line
        for line in Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()
        if line.startswith("compose ")
    ]
    prefix = (
        f"compose -p openclaw --env-file {env['ENV_FILE']} "
        f"-f {REPO}/compose/openclaw/docker-compose.yml "
    )
    # The one platform call reads the platform project's name for the cutover
    # lookup (the build phase's version bump runs the cutover too).
    platform_name = (
        f"compose --env-file {env['ENV_FILE']} "
        f"-f {REPO}/compose/docker-compose.yml config --format json"
    )
    assert [line for line in compose if not line.startswith(prefix)] == [platform_name]
    ran = {line[len(prefix) :] for line in compose if line.startswith(prefix)}
    for args in (
        "build openclaw-gateway",
        "up -d",
        "exec -T openclaw-gateway openclaw secrets reload --timeout 120000",
        "--profile cli run --rm -T openclaw-cli channels status",
        "--profile cli stop openclaw-cli openclaw-gateway",
    ):
        assert args in ran, args
    # onboard + the trustedProxies write go to the openclaw project too.
    assert any(
        a.endswith(
            "onboard --non-interactive --accept-risk --flow quickstart "
            "--mode local --auth-choice skip --gateway-auth token "
            "--gateway-token-ref-env OPENCLAW_GATEWAY_TOKEN "
            "--gateway-bind loopback --gateway-port 18789"
        )
        for a in ran
    )
    assert any("config set gateway.trustedProxies" in a for a in ran)
    assert (
        "network inspect openclaw_default --format {{(index .IPAM.Config 0).Gateway}}"
        in Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()
    )
    # Every path the phases wrote to is inside the test's tmp dir.
    assert (tmp_path / "workspace/memory-audit").is_dir()


def configure_failures(env, reload_err):
    r = run_phases(env, ["configure"], {"RELOAD_ERR": reload_err})
    failures = [
        line
        for line in r.stderr.splitlines()
        if "openclaw secrets reload failed" in line
    ]
    return r, failures


def test_secrets_reload_waits_120s_for_a_slow_gateway_and_passes(env):
    # A reload after a hot config reload can take >30s, the CLI default.
    r, failures = configure_failures(env, "")
    assert r.returncode == 0, r.stdout + r.stderr
    assert failures == []
    calls = Path(env["DOCKER_CALL_LOG"]).read_text()
    assert "openclaw secrets reload --timeout 120000" in calls


@pytest.mark.parametrize(
    "err",
    [
        "gateway timeout after 120000ms",  # still a timeout past the 120s: real
        "Gateway not reachable at ws://127.0.0.1:18789 (ECONNREFUSED)",
    ],
)
def test_secrets_reload_failure_still_fails_the_deploy(env, err):
    r, failures = configure_failures(env, err)
    assert len(failures) == 1, r.stdout + r.stderr


def configure_calls(env, extra=None):
    r = run_phases(env, ["configure"], extra)
    calls = Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()
    return r, calls


def test_live_state_cli_calls_exec_into_the_running_gateway(env):
    # OpenClaw 2026.10.2 refuses these from a `run --rm` container (different
    # PID namespace); the deploy went red on it on 2026-10-19.
    r, calls = configure_calls(env)
    assert r.returncode == 0, r.stdout + r.stderr
    prefix = (
        f"compose -p openclaw --env-file {env['ENV_FILE']} "
        f"-f {REPO}/compose/openclaw/docker-compose.yml "
    )
    cli = [
        c[len(prefix) :] for c in calls if " openclaw " in c or c.endswith("openclaw")
    ]
    assert [c for c in cli if "config patch" in c or "secrets audit" in c] == [
        "exec -T openclaw-gateway openclaw config patch --stdin --dry-run --allow-exec",
        "exec -T openclaw-gateway openclaw config patch --stdin",
        "exec -T openclaw-gateway openclaw secrets audit --allow-exec --json",
    ]
    assert not any(" run " in c and "--entrypoint openclaw" in c for c in calls)


def test_dry_run_runs_before_apply_and_a_rejection_blocks_the_apply(env):
    r, calls = configure_calls(env, {"DRY_RUN_REJECT": "1"})
    assert "dry run rejected" in r.stderr
    assert any("config patch --stdin --dry-run" in c for c in calls)
    assert not any("config patch --stdin" in c and "--dry-run" not in c for c in calls)


def test_platform_apply_and_secrets_audit_fail_clearly_without_a_running_gateway(env):
    r, calls = configure_calls(env, {"NO_RUNNING_GATEWAY": "1"})
    assert "platform config: openclaw-gateway is not running" in r.stderr
    assert "secrets audit: openclaw-gateway is not running" in r.stderr
    assert not any("config patch" in c or "secrets audit" in c for c in calls)


# The live audit's findings of 2026-12-21 (OpenClaw 2026.12.14), one of the
# agent-store copies and the two the secrets runbook's "Gate" section accepts.
AUDIT_SHARED_SETUP_TOKEN = {
    "code": "PLAINTEXT_FOUND",
    "severity": "warn",
    "file": "/home/node/.openclaw/state/openclaw.sqlite",
    "jsonPath": "profiles.anthropic:setup-token.token",
    "message": "Auth profile token is stored as plaintext.",
    "provider": "anthropic",
    "profileId": "anthropic:setup-token",
}
AUDIT_LEGACY_ROW = {
    "code": "LEGACY_RESIDUE",
    "severity": "info",
    "file": "/home/node/.openclaw/state/openclaw.sqlite",
    "jsonPath": "profiles.openai:jane.doe@mail.example.com",
    "message": "OAuth credentials are present (out of scope for static SecretRef migration).",
    "provider": "openai",
    "profileId": "openai:jane.doe@mail.example.com",
}
AUDIT_AGENT_COPY = {
    "code": "PLAINTEXT_FOUND",
    "severity": "warn",
    "file": "/home/node/.openclaw/agents/kit/agent/openclaw-agent.sqlite",
    "jsonPath": "profiles.claude-cli:default.key",
    "message": "Auth profile API key is stored as plaintext.",
    "provider": "claude-cli",
    "profileId": "claude-cli:default",
}
AUDIT_GATE_FAILURE = (
    'openclaw secrets audit: a finding docs/secrets-runbook.md "Gate" does not accept'
)


def audit_configure(env, tmp_path, findings, audit_exit=""):
    report = tmp_path / "audit.json"
    report.write_text(
        json.dumps(
            {"version": 1, "status": "findings", "summary": {}, "findings": findings}
        )
    )
    return run_phases(
        env, ["configure"], {"AUDIT_REPORT": str(report), "AUDIT_EXIT": audit_exit}
    )


def test_a_plaintext_agent_profile_in_the_audit_fails_the_deploy(env, tmp_path):
    # Intent: a plaintext Anthropic profile in an agent store must not come back
    # unseen (anthropic:default, removed 2026-09-30, was back by 2026-10-22).
    r = audit_configure(
        env, tmp_path, [AUDIT_SHARED_SETUP_TOKEN, AUDIT_LEGACY_ROW, AUDIT_AGENT_COPY]
    )
    assert AUDIT_GATE_FAILURE in r.stderr
    assert (
        "- [PLAINTEXT_FOUND] agents/kit/agent/openclaw-agent.sqlite:profiles.claude-cli:default.key NOT ACCEPTED"
        in r.stdout
    )


def test_the_findings_the_gate_section_names_pass_the_deploy(env, tmp_path):
    r = audit_configure(env, tmp_path, [AUDIT_SHARED_SETUP_TOKEN, AUDIT_LEGACY_ROW])
    assert AUDIT_GATE_FAILURE not in r.stderr
    assert "openclaw secrets audit reported a problem" not in r.stderr
    assert "secrets audit: 2 finding(s), 0 not accepted" in r.stdout


def test_an_unresolved_ref_fails_the_deploy_on_the_audit_exit_code_too(env, tmp_path):
    unresolved = {
        **AUDIT_AGENT_COPY,
        "code": "REF_UNRESOLVED",
        "jsonPath": "profiles.anthropic:api-key.key",
        "message": "Failed to resolve exec:sops:anthropic-api-key (NOT_FOUND)",
    }
    r = audit_configure(env, tmp_path, [unresolved], audit_exit="2")
    assert "openclaw secrets audit reported a problem (exit 2)" in r.stderr
    assert AUDIT_GATE_FAILURE in r.stderr


def probes_and_patches(calls):
    """Index each healthz probe and each config patch call in the docker call log."""
    probes = [i for i, c in enumerate(calls) if "/healthz" in c]
    patches = [i for i, c in enumerate(calls) if "config patch" in c]
    return probes, patches


def test_platform_config_waits_for_the_gateway_listener_before_any_patch_call(env):
    # Deploy of PR 867 (OpenClaw 2026.11.9 -> 2026.12.2): the apply ran right
    # after the gateway restart and was refused ("The state owner has no
    # Gateway listener"); the only /healthz wait sat after the apply.
    r, calls = configure_calls(env)
    assert r.returncode == 0, r.stdout + r.stderr
    probes, patches = probes_and_patches(calls)
    assert patches and probes[0] < patches[0]
    assert "dry run" in r.stdout.split("waiting for the gateway to accept")[1]


def test_platform_config_applies_once_a_slow_gateway_starts_listening(env, tmp_path):
    bin_dir = Path(env["PATH"].split(":")[0])
    stub(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")
    r, calls = configure_calls(env, {"HEALTHZ_FAILS": "3"})
    assert r.returncode == 0, r.stdout + r.stderr
    probes, patches = probes_and_patches(calls)
    assert len(patches) == 2  # dry run + apply, both after the 4th probe answered
    assert sum(1 for p in probes if p < patches[0]) == 4


def test_platform_config_is_not_applied_while_the_gateway_never_listens(env):
    bin_dir = Path(env["PATH"].split(":")[0])
    stub(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")
    r, calls = configure_calls(env, {"HEALTHZ_FAILS": "always"})
    assert "platform.patch.json not applied" in r.stderr
    assert "did not answer /healthz within 120s" in r.stderr
    assert not any("config patch" in c for c in calls)


def recreates(calls):
    return [i for i, c in enumerate(calls) if "--force-recreate openclaw-gateway" in c]


@pytest.mark.parametrize(
    ("state", "spec"),
    [
        ({"STATE_PLUGINS_MISSING": "searxng"}, "@openclaw/searxng-plugin@2026.9.4"),
        (
            {"STATE_PLUGINS_STALE": "diagnostics-prometheus"},
            "@openclaw/diagnostics-prometheus@2026.9.4",
        ),
    ],
)
def test_configure_installs_a_state_plugin_at_the_running_core_then_recreates_once(
    env, state, spec
):
    # A fresh install is hot-loaded but its tools are not offered until the
    # gateway restarts (OpenClaw 2026.12.14: web_search stayed out of
    # tools.effective after install, patch and `plugins reload`).
    r, calls = configure_calls(env, state)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "official state-dir plugins" not in r.stderr
    install = [i for i, c in enumerate(calls) if " plugins install " in c]
    assert [calls[i].split(" openclaw-gateway openclaw ", 1)[1] for i in install] == [
        f"plugins install {spec} --force --no-enable"
    ]
    assert " exec -T " in calls[install[0]]
    probes, patches = probes_and_patches(calls)
    assert probes[0] < install[0] < patches[0]
    assert len(recreates(calls)) == 1
    assert recreates(calls)[0] > patches[-1]


def test_configure_with_every_state_plugin_at_core_installs_nothing_and_keeps_the_gateway(
    env,
):
    r, calls = configure_calls(env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "all installed at core 2026.9.4" in r.stdout
    assert not any(" plugins install " in c for c in calls)
    assert recreates(calls) == []


def test_a_patch_that_recreates_the_gateway_leaves_no_second_recreate_for_an_install(
    env,
):
    r, calls = configure_calls(
        env, {"STATE_PLUGINS_MISSING": "searxng", "PATCH_NEEDS_RESTART": "1"}
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert any(" plugins install " in c for c in calls)
    assert len(recreates(calls)) == 1


def test_a_failed_state_plugin_install_fails_the_deploy_and_keeps_the_gateway(env):
    r, calls = configure_calls(
        env, {"STATE_PLUGINS_MISSING": "searxng", "STATE_INSTALL_FAILS": "1"}
    )
    assert (
        "official state-dir plugins: install of "
        "@openclaw/searxng-plugin@2026.9.4 failed" in r.stderr
    )
    assert recreates(calls) == []


def test_an_unreadable_plugin_list_fails_the_deploy_and_installs_nothing(env):
    r, calls = configure_calls(
        env, {"STATE_PLUGINS_MISSING": "searxng", "PLUGINS_LIST_BROKEN": "1"}
    )
    assert "the gateway's plugin list could not be read; none checked" in r.stderr
    assert not any(" plugins install " in c for c in calls)
    assert recreates(calls) == []


YT_PAYLOAD = b"#!/usr/bin/env python3\nprint('yt-dlp stub')\n"


def post_up_ytt(env, tmp_path, yt_sha=None, blocks=None, doc_door=None):
    """Run the post_up phase against a scratch repo; return (result, failures, state).

    The scratch repo carries the real skills, the real reconciler and
    ensure-skills.sh, and the real manifest minus its upstream rows (the
    network), with youtube-transcript's yt-dlp fetch served from a local file
    holding YT_PAYLOAD and pinned to `yt_sha` (YT_PAYLOAD's sum by default). It
    also carries the real shared persona block installer and its blocks, or
    `blocks` as the installer's body, and `doc_door` as the doc-door job
    script's body. The gateway state dir holds a stale copy
    of the skill and an openclaw.json.
    """
    bin_dir = Path(env["PATH"].split(":")[0])
    stub(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")
    payload = tmp_path / "yt-payload"
    if not payload.exists():
        payload.write_bytes(YT_PAYLOAD)
    fake = tmp_path / "ytt-repo"
    shutil.copytree(REPO / "skills", fake / "skills", dirs_exist_ok=True)
    (fake / "scripts/skills").mkdir(parents=True, exist_ok=True)
    shutil.copy(REPO / "scripts/skills/reconcile.py", fake / "scripts/skills")
    rows = yaml.safe_load((REPO / "scripts/skills/manifest.yaml").read_text())["skills"]
    rows = [r for r in rows if "upstream" not in r]
    for r in rows:
        if r["name"] == "youtube-transcript":
            (fetch,) = r["fetch"]
            fetch["url"] = payload.as_uri()
            fetch["sha256"] = yt_sha or hashlib.sha256(YT_PAYLOAD).hexdigest()
    (fake / "scripts/skills/manifest.yaml").write_text(yaml.safe_dump({"skills": rows}))
    for name in (
        "ensure-skills.sh",
        "ensure-dev-problem-block.sh",
    ):
        shutil.copy(REPO / "scripts" / name, fake / "scripts" / name)
    if blocks is not None:
        stub(fake / "scripts/ensure-dev-problem-block.sh", blocks)
    shutil.copytree(
        REPO / "defaults/agents", fake / "defaults/agents", dirs_exist_ok=True
    )
    (fake / "scripts/lib").mkdir(parents=True, exist_ok=True)
    shutil.copy(GATEWAY_LIB, fake / "scripts/lib/openclaw-gateway.sh")
    # The scratch repo is no git checkout; the stamp has its own tests.
    stub(fake / "scripts/lib/install-stamp.sh", "#!/bin/sh\nexit 0\n")
    # The doc-door script drives the gateway container; its own tests cover it.
    # So do the declared agents' (their own tests: test_agents_reconcile.py),
    # and the intake door's (test_intake_door.py).
    for name in (
        "ensure-doc-door.sh",
        "ensure-agents.sh",
        "ensure-intake-door.sh",
    ):
        (fake / "scripts" / name).write_text("#!/bin/sh\nexit 0\n")
        (fake / "scripts" / name).chmod(0o755)
    if doc_door is not None:
        stub(fake / "scripts/ensure-doc-door.sh", doc_door)
    state = tmp_path / "gw-state"
    (state / "skills/youtube-transcript").mkdir(parents=True, exist_ok=True)
    (state / "skills/youtube-transcript/SKILL.md").write_text("stale\n")
    (state / "openclaw.json").write_text('{"agents": {"entries": {}}}\n')
    script_text = f"""
set -euo pipefail
source {LIB}
source {OPENCLAW}
openclaw_phase_post_up
printf 'failure: %s\\n' "${{DEPLOY_FAILURES[@]}}"
"""
    r = subprocess.run(
        ["bash", "-c", script_text],
        env={
            **env,
            "REPO_DIR": str(fake),
            "OPENCLAW_CONFIG_DIR": str(state),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    failures = [
        line[len("failure: ") :]
        for line in r.stdout.splitlines()
        if line.startswith("failure: ") and line != "failure: "
    ]
    return r, failures, state


def test_post_up_installs_the_declared_youtube_transcript_skill_into_the_shared_dir(
    env, tmp_path
):
    r, failures, state = post_up_ytt(env, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert failures == []
    dest = state / "skills/youtube-transcript"
    for f in ("SKILL.md", "transcript.py", "media.py"):
        assert (dest / f).read_bytes() == (
            REPO / "skills/youtube-transcript" / f
        ).read_bytes()
    assert (dest / "yt-dlp").read_bytes() == YT_PAYLOAD
    # The deploy never writes an allowlist; openclaw.json stays as it was.
    assert (state / "openclaw.json").read_text() == '{"agents": {"entries": {}}}\n'


def test_post_up_installs_the_skills_before_the_doc_door_job_and_the_health_checks(
    env, tmp_path
):
    # The doc-door job's gate needs door.py in the reader's workspace, and
    # doctor must see the current skills.
    (tmp_path / "gw-state/agents/reader/workspace").mkdir(parents=True)
    door = "$OPENCLAW_CONFIG_DIR/agents/reader/workspace/skills/doc-door/door.py"
    r, _, _ = post_up_ytt(
        env,
        tmp_path,
        doc_door=f'#!/bin/sh\ntest -f "{door}" && echo "doc-door job: door.py present" '
        '>> "$DOCKER_CALL_LOG"\nexit 0\n',
    )
    # The scratch box runs no gateway, so doc-door's setup steps report a
    # failure; its files are copied first, and the phase goes on.
    assert r.returncode == 0, r.stdout + r.stderr
    out = r.stdout
    # The declared agents (their workspaces) go in before the skills.
    assert (
        out.index("declared agents ->")
        < out.index("declared skills ->")
        < out.index("doc-door job ->")
        < out.index("openclaw doctor")
    )
    calls = Path(env["DOCKER_CALL_LOG"]).read_text()
    assert calls.index("doc-door job: door.py present") < calls.index(
        "openclaw-cli doctor"
    )


def test_post_up_installs_the_video_eval_skill_into_kits_workspace(env, tmp_path):
    kit = tmp_path / "gw-state/agents/kit/workspace"
    kit.mkdir(parents=True)
    (kit / "SOUL.md").write_text("# SOUL.md - Kit\n")
    r, failures, _ = post_up_ytt(env, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert failures == []
    for f in ("SKILL.md", "video.py", "rubric.md"):
        assert (kit / "skills/video-eval" / f).read_bytes() == (
            REPO / "skills/video-eval" / f
        ).read_bytes()


def test_post_up_skips_kits_skills_on_a_box_without_kit(env, tmp_path):
    r, failures, state = post_up_ytt(env, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert failures == []
    assert "video-eval: skip, no workspace for agent kit" in r.stdout
    assert not (state / "agents").exists()


def test_post_up_youtube_transcript_install_converges_without_a_download(env, tmp_path):
    post_up_ytt(env, tmp_path)
    (tmp_path / "yt-payload").unlink()  # a second download would fail
    (tmp_path / "yt-payload").write_bytes(b"not yt-dlp")
    r, failures, state = post_up_ytt(env, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert failures == []
    assert (state / "skills/youtube-transcript/yt-dlp").read_bytes() == YT_PAYLOAD


def test_post_up_skill_install_failure_fails_the_deploy_but_not_the_phase(
    env, tmp_path
):
    # A download that fails the pinned checksum.
    r, failures, state = post_up_ytt(env, tmp_path, yt_sha="0" * 64)
    assert r.returncode == 0, r.stdout + r.stderr
    assert failures == ["skill install failed (output above)"]
    assert not (state / "skills/youtube-transcript/yt-dlp").exists()
    # The rest of post_up still ran.
    calls = Path(env["DOCKER_CALL_LOG"]).read_text()
    assert "openclaw-cli channels status" in calls


SHARED_BLOCKS = ("dev-problems", "a2a-envelope", "receipts", "standing-intents")


def test_post_up_installs_the_shared_persona_blocks_then_checks_them(env, tmp_path):
    # Kit's live SOUL.md held none of the shared blocks (issue 729): the deploy
    # now installs them for every agent with a door and checks the result.
    kit = tmp_path / "gw-state/agents/kit/workspace"
    kit.mkdir(parents=True)
    (kit / "SOUL.md").write_text("# SOUL.md - Kit\n\nSharp, terse.\n")
    r, failures, _ = post_up_ytt(env, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert failures == []
    soul = (kit / "SOUL.md").read_text()
    assert soul.startswith("# SOUL.md - Kit\n\nSharp, terse.\n")
    for name in SHARED_BLOCKS:
        assert soul.count(f"<!-- lifekit:{name}:begin -->") == 1, name
    out = r.stdout
    # Install, then the check finds every block in place.
    assert out.count("agent 'kit': receipts block installed") == 1
    assert out.count("agent 'kit': receipts block unchanged") == 1
    assert out.index("block installed") < out.index("block unchanged")
    # After the agent installs that rewrite a SOUL.md, before the health checks.
    assert out.index("declared skills ->") < out.index("shared persona blocks ->")
    calls = Path(env["DOCKER_CALL_LOG"]).read_text()
    assert "openclaw-cli doctor" in calls


def test_post_up_skips_the_shared_persona_blocks_on_a_box_without_agents(env, tmp_path):
    r, failures, state = post_up_ytt(env, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert failures == []
    assert "shared persona blocks: no agent workspace under" in r.stdout
    assert not (state / "agents").exists()


def test_a_failed_shared_persona_block_install_fails_the_deploy_not_the_phase(
    env, tmp_path
):
    # A workspace with no SOUL.md: the installer reports it and exits 1.
    (tmp_path / "gw-state/agents/kit/workspace").mkdir(parents=True)
    r, failures, _ = post_up_ytt(env, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert failures == ["shared persona blocks install failed (output above)"]
    assert "agent 'kit': no SOUL.md" in r.stderr
    calls = Path(env["DOCKER_CALL_LOG"]).read_text()
    assert "openclaw-cli channels status" in calls


def test_shared_persona_block_drift_after_the_install_fails_the_deploy(env, tmp_path):
    (tmp_path / "gw-state/agents/kit/workspace").mkdir(parents=True)
    log = tmp_path / "blocks.log"
    r, failures, _ = post_up_ytt(
        env,
        tmp_path,
        blocks=f'#!/bin/sh\necho "blocks $*" >> "{log}"\n[ "$1" != --check ]\n',
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert failures == [
        "shared persona blocks: installed, but --check still reports drift"
        " (output above)"
    ]
    assert log.read_text().splitlines() == ["blocks ", "blocks --check"]


def after_up_lookup(line):
    # The one-time log-opts recreate's lookup of running containers, which
    # follows the up (recreate_predating_log_opts, test_docker_builder_gc.py).
    return line.startswith("ps -q ") and "com.docker.compose.oneoff=False" in line


def cutover_calls(env):
    return [
        line
        for line in Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()
        if not after_up_lookup(line)
        and line.split()[0] in {"stop", "rm", "ps"}
        or line.startswith("compose -p openclaw ")
        and " up " in f" {line} "
    ]


def test_cutover_removes_only_the_old_openclaw_containers_before_the_new_up(env):
    legacy = (
        "openclaw-cli=c1 openclaw-cli=c2 openclaw-gateway=g1 google-workspace-mcp=m1"
    )
    r = run_phases(env, ["up"], {"LEGACY_CONTAINERS": legacy})
    assert r.returncode == 0, r.stdout + r.stderr
    calls = cutover_calls(env)
    lookups = [c for c in calls if c.startswith("ps ")]
    assert lookups == [
        "ps -a -q --filter label=com.docker.compose.project=proj "
        f"--filter label=com.docker.compose.service={svc}"
        for svc in OPENCLAW_SERVICES
    ]
    assert [c for c in calls if not c.startswith("ps ")] == [
        "stop c1 c2",
        "rm c1 c2",
        "stop g1",
        "rm g1",
        "stop m1",
        "rm m1",
        f"compose -p openclaw --env-file {env['ENV_FILE']} "
        f"-f {REPO}/compose/openclaw/docker-compose.yml up -d",
    ]


CREDS_TARGET = "/home/app/.google_workspace_mcp/credentials"

# Replaces the shared docker stub: the openclaw project's `config` lists the
# two Workspace connectors with $KIT_CREDS / $FLEET_CREDS as their credentials
# bind sources (the platform project's `config` still only names the project);
# `docker run` (the folder creator) exits $RUN_RC.
CREDS_DOCKER_STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "$DOCKER_CALL_LOG"
case " $* " in
  *" -p openclaw "*" config --format json "*)
    cat <<JSON
{"name":"openclaw","services":{
 "openclaw-gateway":{"image":"gw:local","volumes":[
   {"type":"bind","source":"/srv/openclaw/config","target":"/home/node/.openclaw"}]},
 "google-workspace-mcp":{"image":"upstream:2.1.0","volumes":[
   {"type":"bind","source":"$KIT_CREDS","target":"$CREDS_TARGET"}]},
 "google-workspace-mcp-fleet":{"image":"upstream:2.1.0","volumes":[
   {"type":"bind","source":"$FLEET_CREDS","target":"$CREDS_TARGET"}]}}}
JSON
    ;;
  *" config --format json "*) echo '{"name":"proj"}' ;;
  " run "*) exit "${RUN_RC:-0}" ;;
esac
exit 0
"""


def creds_up(env, tmp_path, fleet_exists, run_rc=0):
    stub(Path(env["PATH"].split(":")[0]) / "docker", CREDS_DOCKER_STUB)
    kit = tmp_path / "srv/google-workspace-mcp/credentials"
    kit.mkdir(parents=True)
    fleet = tmp_path / "srv/google-workspace-mcp-fleet/credentials"
    if fleet_exists:
        fleet.mkdir(parents=True)
    r = run_phases(
        env,
        ["up"],
        {
            "KIT_CREDS": str(kit),
            "FLEET_CREDS": str(fleet),
            "CREDS_TARGET": CREDS_TARGET,
            "RUN_RC": str(run_rc),
        },
    )
    calls = Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()
    return r, [c for c in calls if not after_up_lookup(c)], fleet


def test_up_creates_a_missing_connector_credentials_folder_before_compose_up(
    env, tmp_path
):
    # Issue 495: a bind source Docker had to create is root-owned and the
    # connector (uid 1000) cannot write it. The throwaway container makes it for
    # `app` first, from the connector's own image, and only for the missing one.
    r, calls, fleet = creds_up(env, tmp_path, fleet_exists=False)
    assert r.returncode == 0, r.stdout + r.stderr
    runs = [c for c in calls if c.startswith("run ")]
    assert runs == [
        f"run --rm --user 0:0 --entrypoint sh -v {tmp_path}/srv:/host upstream:2.1.0 "
        '-c install -d -o app -g app -m 0700 "/host/$1" sh '
        "google-workspace-mcp-fleet/credentials"
    ]
    up = next(
        i
        for i, c in enumerate(calls)
        if c.endswith("openclaw/docker-compose.yml up -d")
    )
    assert calls.index(runs[0]) < up


def test_up_leaves_existing_writable_credentials_folders_alone(env, tmp_path):
    r, calls, _ = creds_up(env, tmp_path, fleet_exists=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert not [c for c in calls if c.startswith("run ")]


def test_a_failed_credentials_folder_create_warns_and_still_brings_the_stack_up(
    env, tmp_path
):
    r, calls, _ = creds_up(env, tmp_path, fleet_exists=False, run_rc=1)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "could not create it" in r.stderr
    assert calls[-1].endswith("openclaw/docker-compose.yml up -d")


# The identity check reads the openclaw project's compose config twice:
# resolved ($RESOLVED_JSON) and with --no-interpolate ($RAW_JSON).
IDENTITY_DOCKER_STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "$DOCKER_CALL_LOG"
case " $* " in
  *" -p openclaw "*" config --no-interpolate --format json "*) cat "$RAW_JSON" ;;
  *" -p openclaw "*" config --format json "*) cat "$RESOLVED_JSON" ;;
  *" config --format json "*) echo '{"name":"proj"}' ;;
esac
exit 0
"""
KIT_ACCOUNT = "owner.personal@example.com"
FLEET_ACCOUNT = "fleet.drive@example.com"
KIT_ENV = {
    "USER_GOOGLE_EMAIL": KIT_ACCOUNT,
    "GOOGLE_OAUTH_CLIENT_ID": "1234-kit.apps.googleusercontent.com",
    "GOOGLE_OAUTH_CLIENT_SECRET": "GOCSPX-kit",
}
FLEET_ENV = {
    "FLEET_GOOGLE_EMAIL": FLEET_ACCOUNT,
    "FLEET_GOOGLE_OAUTH_CLIENT_ID": "5678-fleet.apps.googleusercontent.com",
    "FLEET_GOOGLE_OAUTH_CLIENT_SECRET": "GOCSPX-fleet",
}


def identity_up(env, tmp_path, stack_env, master_names, fleet_grant=FLEET_ACCOUNT):
    """The up phase over the two connectors as the real compose file declares them.

    The raw environment is the compose file's own; the resolved one fills each
    ${VAR:-} from stack_env, as compose does from the env file. Kit's folder holds
    Kit's grant, the fleet's the grant of fleet_grant (none when empty); the
    scratch master file holds only the key names in master_names."""
    doc = yaml.load(
        (REPO / "compose/openclaw/docker-compose.yml").read_text(), Loader=ComposeLoader
    )
    raw, resolved = {}, {}
    for name, grant in (
        ("google-workspace-mcp", KIT_ACCOUNT),
        ("google-workspace-mcp-fleet", fleet_grant),
    ):
        folder = tmp_path / "srv" / name / "credentials"
        folder.mkdir(parents=True)
        if grant:
            (folder / f"{grant}.json").write_text('{"refresh_token": "1//stored"}')
        declared = doc["services"][name]["environment"]
        bind = [{"type": "bind", "source": str(folder), "target": CREDS_TARGET}]
        raw[name] = {"environment": declared}
        resolved[name] = {
            "image": "upstream:2.1.0",
            "volumes": bind,
            "environment": {
                k: re.sub(
                    r"\$\{([A-Z_][A-Z0-9_]*):-\}",
                    lambda m: stack_env.get(m[1], ""),
                    str(v),
                )
                for k, v in declared.items()
            },
        }
    repo = tmp_path / "repo"
    (repo / "secrets").mkdir(parents=True)
    (repo / "secrets/lifekit.env.sops").write_text(
        "".join(
            f"{n}=ENC[AES256_GCM,data:x,iv:y,tag:z,type:str]\n" for n in master_names
        )
    )
    (tmp_path / "resolved.json").write_text(json.dumps({"services": resolved}))
    (tmp_path / "raw.json").write_text(json.dumps({"services": raw}))
    stub(Path(env["PATH"].split(":")[0]) / "docker", IDENTITY_DOCKER_STUB)
    r = run_phases(
        env,
        ["up"],
        {
            "REPO_DIR": str(repo),
            "RESOLVED_JSON": str(tmp_path / "resolved.json"),
            "RAW_JSON": str(tmp_path / "raw.json"),
        },
    )
    calls = Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()
    return r, calls


def test_a_connector_holding_a_grant_without_its_account_fails_the_deploy(
    env, tmp_path
):
    # The fleet connector's grant was stored with none of its three master-file
    # values set, so every Drive call of the document door was refused with
    # "user_google_email Missing required argument" (the server keeps that
    # argument required without USER_GOOGLE_EMAIL). Kit's is set up and passes.
    r, calls = identity_up(env, tmp_path, KIT_ENV, master_names=KIT_ENV)
    assert r.returncode == 0, r.stdout + r.stderr
    failures = [line for line in r.stderr.splitlines() if "✗" in line]
    assert len(failures) == 3, r.stderr
    assert all(
        "google-workspace-mcp-fleet holds a stored Google grant" in f for f in failures
    )
    for var in FLEET_ENV:
        assert any(f"set {var} in the master file" in f for f in failures), var
    assert "USER_GOOGLE_EMAIL is empty, so every tool call is refused" in r.stderr
    # The deploy goes on: the stack still comes up, and no address is printed.
    assert any(c.endswith("openclaw/docker-compose.yml up -d") for c in calls)
    assert "@example.com" not in r.stdout + r.stderr


def test_values_in_the_master_file_but_not_yet_rendered_warn_with_the_render_step(
    env, tmp_path
):
    # The deploy right after a merged master-file change runs before its render.
    r, _ = identity_up(env, tmp_path, KIT_ENV, master_names={**KIT_ENV, **FLEET_ENV})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "✗" not in r.stderr
    for var in FLEET_ENV:
        assert f"{var} is in the master file but not in the rendered env" in r.stderr
    assert "sudo bash scripts/secrets/render-stack-env.sh" in r.stderr


@pytest.mark.parametrize(
    "stack_env, fleet_grant",
    [({**KIT_ENV, **FLEET_ENV}, FLEET_ACCOUNT), (KIT_ENV, "")],
    ids=["set up and rendered", "fleet not signed in yet"],
)
def test_a_set_up_or_not_yet_signed_in_connector_reports_nothing(
    env, tmp_path, stack_env, fleet_grant
):
    r, _ = identity_up(env, tmp_path, stack_env, stack_env, fleet_grant=fleet_grant)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "google-workspace-mcp" not in r.stderr


def test_an_account_with_no_stored_grant_fails_the_deploy(env, tmp_path):
    # The account names another address than the grant the sign-in stored.
    r, _ = identity_up(
        env,
        tmp_path,
        {**KIT_ENV, **FLEET_ENV},
        {**KIT_ENV, **FLEET_ENV},
        fleet_grant="another.account@example.com",
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert (
        "✗ google-workspace-mcp-fleet: USER_GOOGLE_EMAIL names no stored grant"
        in r.stderr
    )
    assert "@example.com" not in r.stdout + r.stderr


def test_cutover_is_a_no_op_once_the_old_containers_are_gone(env):
    r = run_phases(env, ["up"])
    assert r.returncode == 0, r.stdout + r.stderr
    calls = cutover_calls(env)
    assert not [c for c in calls if c.split()[0] in {"stop", "rm"}]
    assert calls[-1].endswith("compose/openclaw/docker-compose.yml up -d")
    assert "cutover" not in r.stdout


def test_cutover_never_touches_the_openclaw_projects_own_containers(env, tmp_path):
    # A platform project that is itself named `openclaw` has no legacy copies.
    bin_dir = Path(env["PATH"].split(":")[0])
    (bin_dir / "docker").write_text(
        DOCKER_STUB.replace('{"name":"proj"}', '{"name":"openclaw"}')
    )
    r = run_phases(env, ["up"], {"LEGACY_CONTAINERS": "openclaw-gateway=g1"})
    assert r.returncode == 0, r.stdout + r.stderr
    calls = cutover_calls(env)
    assert not [c for c in calls if c.split()[0] in {"stop", "rm", "ps"}]


def test_version_bump_on_the_cutover_deploy_reads_and_stops_the_old_gateway(env):
    # The deploy that moves OpenClaw also bumps it: the running version comes
    # from the platform project's gateway, which is stopped before migrating.
    stub_path = Path(env["PATH"].split(":")[0]) / "docker"
    stub_path.write_text(
        DOCKER_STUB.replace(
            '  *" exec -T openclaw-gateway openclaw --version "*) echo "OpenClaw $RUNNING_VER (abc)" ;;\n',
            '  " exec g1 openclaw --version ") echo "OpenClaw $RUNNING_VER (abc)" ;;\n',
        )
    )
    r = build_phase(
        env,
        {"LEGACY_CONTAINERS": "openclaw-gateway=g1", "NO_PROJECT_GATEWAY": "1"},
    )
    assert r.returncode == 0, r.stdout + r.stderr
    calls = Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()
    assert "inspect --format {{.Image}} g1" in calls
    assert "tag lifekit-openclaw:pin lifekit-openclaw:prev" in calls
    assert image_tags(env)["lifekit-openclaw:prev"] == env["RUN_IMAGE"]
    assert calls.index("stop g1") < next(
        i for i, c in enumerate(calls) if "doctor --fix" in c
    )


# ─── the OpenClaw gate: scripts/lib/openclaw-paths.sh ────────────────────────

PATHS_LIB = REPO / "scripts/lib/openclaw-paths.sh"
GATE_REF = "refs/lifekit/last-deployed"


@pytest.mark.parametrize(
    "path,expected",
    [
        ("compose/openclaw-gateway/Dockerfile", True),
        ("compose/openclaw-gateway/platform.patch.json", True),
        ("compose/openclaw/docker-compose.yml", True),
        ("defaults/modules.yaml", True),
        ("skills/notes/SKILL.md", True),
        ("platform.patch.json", True),
        ("elsewhere/platform.patch.json", True),
        ("scripts/deploy-openclaw.sh", True),
        ("scripts/deploy-trusted-proxies.sh", True),
        ("scripts/memory-audit/run.sh", True),
        ("scripts/ensure-skills.sh", True),
        ("scripts/skills/manifest.yaml", True),
        ("scripts/skills/reconcile.py", True),
        ("scripts/check-skill-declarations.sh", False),
        ("skills/video-eval/video.py", True),
        ("skills/video-eval/rubric.md", True),
        ("scripts/ensure-video-drop-door.sh", True),
        ("scripts/ensure-agents.sh", True),
        ("scripts/agents/manifest.yaml", True),
        ("scripts/agents/reconcile.py", True),
        ("scripts/check-agent-declarations.sh", False),
        ("scripts/ensure-doc-door.sh", True),
        ("defaults/agents/reader/agent.json", True),
        ("scripts/reader-canary/run.sh", False),
        ("scripts/ensure-dev-problem-block.sh", True),
        ("compose/openclaw-gateway/plugins/video-drop-door/index.js", True),
        ("compose/openclaw-gateway/plugins/intake-door/door.js", True),
        ("scripts/ensure-intake-door.sh", True),
        ("scripts/openclaw-smoke-verdict.py", True),
        ("scripts/openclaw-secrets-audit.py", True),
        ("skills/youtube-transcript/transcript.py", True),
        ("skills/youtube-transcript/media.py", True),
        ("skills/youtube-transcript/SKILL.md", True),
        ("secrets/lifekit-gateway.env.sops", True),
        ("secrets/lifekit.env.sops", False),
        ("compose/docker-compose.yml", False),
        ("compose/observability/prometheus/prometheus.yml", False),
        ("compose/notify-relay/server.js", False),
        ("scripts/deploy.sh", False),
        ("scripts/memory-audit-cron.sh", False),
        ("scripts/yt-tunnel/yt-relay.py", False),
        ("docs/runbook.md", False),
        ("README.md", False),
        (".github/workflows/ci.yml", False),
    ],
)
def test_openclaw_path_matches(path, expected):
    r = subprocess.run(
        ["bash", "-c", f"source {PATHS_LIB}; openclaw_path_matches '{path}'"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (r.returncode == 0) is expected


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
        },
    ).stdout.strip()


def commit(repo: Path, rel: str) -> str:
    f = repo / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(f.read_text() + "x\n" if f.exists() else "x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", rel)
    return git(repo, "rev-parse", "HEAD")


def decide(repo: Path, mode: str | None) -> tuple[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "LIFEKIT_DEPLOY_OPENCLAW"}
    if mode is not None:
        env["LIFEKIT_DEPLOY_OPENCLAW"] = mode
    r = subprocess.run(
        [
            "bash",
            "-c",
            f'set -euo pipefail; source {PATHS_LIB}; openclaw_gate_decide; echo "$OPENCLAW_GATE_RUN|$OPENCLAW_GATE_REASON"',
        ],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0, r.stderr
    run, reason = r.stdout.strip().split("|", 1)
    return run, reason


@pytest.fixture
def gate_repo(tmp_path):
    repo = tmp_path / "gate-repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    base = commit(repo, "README.md")
    git(repo, "update-ref", GATE_REF, base)
    return repo


def test_gate_default_mode_runs_everything(gate_repo):
    commit(gate_repo, "docs/runbook.md")
    assert decide(gate_repo, None)[0] == "1"
    assert decide(gate_repo, "always")[0] == "1"


def test_gate_auto_skips_when_only_platform_paths_changed(gate_repo):
    commit(gate_repo, "compose/observability/prometheus/prometheus.yml")
    commit(gate_repo, "docs/runbook.md")
    run, reason = decide(gate_repo, "auto")
    assert run == "0"
    assert "no OpenClaw path changed" in reason


def test_gate_auto_runs_when_any_commit_in_the_range_touched_openclaw(gate_repo):
    # A superseded run never advanced the ref: its OpenClaw change is still in
    # the range even though the newest commit is platform-only.
    commit(gate_repo, "skills/notes/SKILL.md")
    commit(gate_repo, "docs/runbook.md")
    run, reason = decide(gate_repo, "auto")
    assert run == "1"
    assert "skills/notes/SKILL.md" in reason


def test_gate_auto_runs_when_nothing_is_recorded(gate_repo):
    git(gate_repo, "update-ref", "-d", GATE_REF)
    run, reason = decide(gate_repo, "auto")
    assert run == "1"
    assert "no record" in reason


def test_gate_auto_runs_when_last_deployed_is_not_an_ancestor(gate_repo):
    git(gate_repo, "checkout", "-q", "-b", "other")
    git(gate_repo, "update-ref", GATE_REF, commit(gate_repo, "docs/other.md"))
    git(gate_repo, "checkout", "-q", "main")
    commit(gate_repo, "docs/runbook.md")
    run, reason = decide(gate_repo, "auto")
    assert run == "1"
    assert "not an ancestor" in reason


def test_gate_auto_runs_when_the_recorded_commit_is_missing(gate_repo):
    ref = gate_repo / ".git" / GATE_REF
    ref.write_text("0" * 39 + "1\n")
    assert decide(gate_repo, "auto")[0] == "1"


def test_gate_unknown_mode_runs_everything(gate_repo):
    run, reason = decide(gate_repo, "bogus")
    assert run == "1"
    assert "unknown" in reason


# ─── deploy.sh with the gate on / off ────────────────────────────────────────

PLATFORM_ORDER = [m for m in DEPLOY_ORDER if not m.startswith("openclaw:")]


def run_gated_deploy(env, tmp_path, mode, touched):
    """deploy.sh against a scratch git repo whose last commit touched `touched`."""
    fake = tmp_path / "repo"
    (fake / "scripts/lib").mkdir(parents=True)
    shutil.copy(REPO / "scripts/deploy.sh", fake / "scripts/deploy.sh")
    shutil.copy(LIB, fake / "scripts/lib/deploy-common.sh")
    shutil.copy(PATHS_LIB, fake / "scripts/lib/openclaw-paths.sh")
    shutil.copy(STATE_LIB, fake / "scripts/lib/deploy-state.sh")
    stub(
        fake / "scripts/deploy-openclaw.sh",
        "".join(
            f'openclaw_phase_{p}() {{ echo "openclaw:{p}" >> "$DOCKER_CALL_LOG"; }}\n'
            for p in PHASES
        ),
    )
    stub(fake / "scripts/deploy-embed-origin.sh", LOGGING_SH % "embed-origin")
    stub(fake / "scripts/deploy-grafana-oidc.sh", "#!/bin/sh\nexit 0\n")
    stub(fake / "scripts/render-heartbeat.sh", LOGGING_SH % "render-heartbeat")
    stub(fake / "scripts/check-cron-declarations.sh", CRON_SWEEP_SH)
    stub(fake / "scripts/check-skill-declarations.sh", SKILL_SWEEP_SH)
    stub(fake / "scripts/check-agent-declarations.sh", AGENT_SWEEP_SH)
    stub(fake / "scripts/check-health-declarations.sh", HEALTH_SWEEP_SH)
    stub(fake / "scripts/check-persona-layers.py", PERSONA_LAYERS_PY)
    stub(fake / "scripts/docker-builder-gc.sh", LOGGING_SH % "builder-gc")
    stub(fake / "scripts/oc-relay/install-oc-relay.sh", "#!/bin/sh\nexit 0\n")
    stub(fake / "scripts/tmp-scratch-policy.sh", LOGGING_SH % "tmp-scratch")
    stub(fake / "scripts/ledger-persona/ledger-persona.py", LEDGER_PERSONA_PY)
    stub(
        fake / "scripts/platform-contract.py",
        "import os, sys\n"
        "sys.stdin.read()  # drain, like the real one: a writer must not hit a closed pipe\n"
        'open(os.environ["DOCKER_CALL_LOG"], "a").write("contract-" + sys.argv[1].lstrip("-") + "\\n")\n',
    )
    stub(
        fake / "scripts/check-wger-compose.py",
        "import sys\nsys.stdin.read()  # drain, like the real one\n",
    )
    alert_dir = fake / "compose/observability/grafana/provisioning/alerting"
    alert_dir.mkdir(parents=True)
    (alert_dir / "contact-points.yml.tmpl").write_text("chat: __TELEGRAM_CHAT_ID__\n")
    (fake / "compose/docker-compose.yml").write_text("")
    (fake / ".gitignore").write_text("contact-points.yml\n")
    git(fake, "init", "-q", "-b", "main")
    base = commit(fake, "README.md")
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
    stub(bin_dir / "curl", '#!/bin/sh\necho "curl $*" >> "$DOCKER_CALL_LOG"\n')
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    Path(env["ENV_FILE"]).write_text("LIFEKIT_TELEGRAM_CHAT=123\n")
    r = subprocess.run(
        ["bash", str(fake / "scripts/deploy.sh")],
        env={
            **env,
            "REPO_DIR": str(fake),
            "LIFEKIT_DEPLOY_REEXEC": "1",
            "LIFEKIT_DEPLOY_OPENCLAW": mode,
            "LIFEKIT_STATE_DIR_HOST": str(state_dir),
            "DOCKER_GID": "999",
        },
        cwd=fake,
        capture_output=True,
        text=True,
        check=False,
    )
    return r, fake, head


def test_gate_off_skips_every_openclaw_phase_and_leaves_the_gateway_out_of_up(
    env, tmp_path
):
    r, fake, head = run_gated_deploy(
        env, tmp_path, "auto", "compose/observability/prometheus/prometheus.yml"
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "OpenClaw phases: SKIPPED" in r.stdout
    trace = Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()
    assert [m for m in map(marker, trace) if m] == PLATFORM_ORDER
    assert not [line for line in trace if line.startswith("openclaw:")]
    # The platform project defines no OpenClaw service, so its plain `up` cannot
    # touch the gateway, and nothing brings the openclaw project up (the
    # edge's traefik is not the gateway).
    up = [line for line in trace if " up " in line and " -p edge " not in line]
    assert len(up) == 1 and up[0].endswith(
        f"-f {fake}/compose/docker-compose.yml up -d --build"
    )
    assert git(fake, "rev-parse", GATE_REF) == head


def test_gate_on_runs_every_openclaw_phase_in_order(env, tmp_path):
    r, fake, head = run_gated_deploy(env, tmp_path, "auto", "defaults/modules.yaml")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "OpenClaw phases: RUN (defaults/modules.yaml changed" in r.stdout
    trace = Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()
    assert [m for m in map(marker, trace) if m] == DEPLOY_ORDER
    # Every service is named implicitly: no service list on the up.
    assert [line for line in trace if "up -d --build" in line][0].endswith(
        "up -d --build"
    )
    assert git(fake, "rev-parse", GATE_REF) == head


def test_gate_always_runs_every_phase_even_for_a_platform_only_change(env, tmp_path):
    r, _, _ = run_gated_deploy(env, tmp_path, "always", "docs/runbook.md")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "OpenClaw phases: RUN (mode 'always'" in r.stdout
    trace = Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()
    assert [m for m in map(marker, trace) if m] == DEPLOY_ORDER


# ─── post-upgrade smoke checks, end of the smoke phase ───────────────────────

# Stands in for scripts/upgrade-smoke/openclaw.sh: logs its arguments, prints
# a summary line and exits like the real one, per $OPENCLAW_SMOKE.
OPENCLAW_SMOKE_SH = """#!/bin/sh
echo "openclaw-smoke $*" >> "$DOCKER_CALL_LOG"
echo "upgrade-smoke openclaw: ${OPENCLAW_SMOKE:-PASS} version=2026.9.5"
[ "${OPENCLAW_SMOKE:-PASS}" = PASS ] || exit 1
"""
PATCH = "compose/openclaw-gateway/platform.patch.json"
PINS = ("compose/openclaw-gateway/Dockerfile", "compose/openclaw-gateway/package.json")


@pytest.fixture
def smoke_repo(tmp_path):
    """A scratch git repo holding what the smoke phase reads, with the real
    claude-code.sh (piped into the gateway) and a stub openclaw.sh."""
    fake = tmp_path / "smoke-repo"
    for rel in (
        *PINS,
        "scripts/openclaw-smoke-verdict.py",
        "scripts/lib/cron-model.sh",
        "compose/openclaw-gateway/platform.patch.json",
    ):
        (fake / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, fake / rel)
    (fake / "scripts/upgrade-smoke").mkdir(parents=True)
    shutil.copy(
        REPO / "scripts/upgrade-smoke/claude-code.sh",
        fake / "scripts/upgrade-smoke/claude-code.sh",
    )
    stub(fake / "scripts/upgrade-smoke/openclaw.sh", OPENCLAW_SMOKE_SH)
    git(fake, "init", "-q")
    git(fake, "add", "-A")
    git(fake, "commit", "-q", "-m", "base")
    return fake


def smoke_phase(env, repo, extra_env=None):
    """Run the smoke phase under set -euo pipefail; return (result, upgrade-smoke
    failures queued, docker calls, the script piped into the gateway)."""
    stdin = repo.parent / "claude-smoke-stdin"
    script = f"""
set -euo pipefail
source {LIB}
source {OPENCLAW}
rc=0
openclaw_phase_smoke || rc=$?
echo "rc=$rc"
for f in "${{DEPLOY_FAILURES[@]}}"; do echo "failure: $f"; done
"""
    r = subprocess.run(
        ["bash", "-c", script],
        env={
            **env,
            "REPO_DIR": str(repo),
            "CLAUDE_SMOKE_STDIN": str(stdin),
            **(extra_env or {}),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "rc=0" in r.stdout.splitlines()
    failures = [
        line.removeprefix("failure: ")
        for line in r.stdout.splitlines()
        if line.startswith("failure: upgrade smoke")
    ]
    calls = Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()
    return r, failures, calls, stdin.read_text() if stdin.exists() else None


def claude_exec(calls):
    return [c for c in calls if " exec -T openclaw-gateway bash -s " in f" {c} "]


def test_the_smoke_turn_runs_on_the_policy_model(env, smoke_repo):
    policy = json.loads((REPO / PATCH).read_text())["agents"]["defaults"]["model"][
        "primary"
    ]
    _, _, calls, _ = smoke_phase(env, smoke_repo)
    [turn] = [c for c in calls if " openclaw agent " in f" {c} "]
    argv = turn.split()
    assert argv[argv.index("--model") + 1] == policy
    assert argv[argv.index("--agent") + 1] == "kit"


def test_smoke_runs_both_checks_when_no_complete_deploy_is_recorded(env, smoke_repo):
    r, failures, calls, piped = smoke_phase(env, smoke_repo)
    assert failures == []
    assert "upgrade-smoke openclaw: PASS" in r.stdout
    assert "upgrade-smoke claude-code: PASS" in r.stdout
    # OpenClaw: the version the build phase just built is the one expected.
    assert "openclaw-smoke --expect-version 2026.9.5" in calls
    # Claude Code: the real script runs inside the gateway, version only (the
    # smoke turn is the deploy's one real turn), against the package.json pin.
    pin = json.loads((smoke_repo / PINS[1]).read_text())["dependencies"][
        "@anthropic-ai/claude-code"
    ]
    [call] = claude_exec(calls)
    assert call.endswith(
        f"exec -T openclaw-gateway bash -s -- --no-call --expect-version {pin}"
    )
    assert piped == (REPO / "scripts/upgrade-smoke/claude-code.sh").read_text()


@pytest.mark.parametrize(
    ("check", "extra"),
    [
        ("openclaw", {"OPENCLAW_SMOKE": "FAIL"}),
        ("claude-code", {"CLAUDE_SMOKE": "FAIL"}),
    ],
)
def test_a_failing_check_fails_the_deploy_naming_it(env, smoke_repo, check, extra):
    r, failures, _, _ = smoke_phase(env, smoke_repo, extra)
    # Queued, not aborted: deploy.sh exits 1 at its end and lists it.
    assert failures == [f"upgrade smoke {check}: FAIL (summary line above)"]
    assert f"upgrade-smoke {check}: FAIL" in r.stdout
    assert f"✗ upgrade smoke {check}: FAIL" in r.stderr


@pytest.mark.parametrize(
    ("changed", "openclaw", "claude"),
    [
        (None, False, False),
        (PINS[0], True, False),
        (PINS[1], False, True),
    ],
)
def test_smoke_checks_only_the_pins_changed_since_the_last_complete_deploy(
    env, smoke_repo, changed, openclaw, claude
):
    git(smoke_repo, "update-ref", GATE_REF, "HEAD")
    if changed:
        commit(smoke_repo, changed)
    _, failures, calls, _ = smoke_phase(env, smoke_repo)
    assert failures == []
    assert any(c.startswith("openclaw-smoke") for c in calls) is openclaw
    assert bool(claude_exec(calls)) is claude


def test_a_failed_upgrade_is_checked_again_on_the_next_deploy(env, smoke_repo):
    # The bump deploy failed its check, so the ref stayed before the bump: the
    # next deploy, with the new version already running, still checks it.
    git(smoke_repo, "update-ref", GATE_REF, "HEAD")
    commit(smoke_repo, PINS[0])
    commit(smoke_repo, "docs/runbook.md")
    _, failures, _, _ = smoke_phase(env, smoke_repo, {"OPENCLAW_SMOKE": "FAIL"})
    assert failures == ["upgrade smoke openclaw: FAIL (summary line above)"]


REMINDER_PREFIX = "compose -p reminder-bot --env-file {env} -f {fake}/compose/reminder-bot/docker-compose.yml "


def reminder_calls(env, trace, fake):
    prefix = REMINDER_PREFIX.format(env=env["ENV_FILE"], fake=fake)
    return [
        line[len(prefix) :] if line.startswith(prefix) else line
        for line in trace
        if line.startswith(prefix) or line == "reminder-check"
    ]


def test_reminder_bot_is_declared_but_skipped_until_its_token_is_rendered(
    env, tmp_path
):
    r, trace, fake = full_deploy(env, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert reminder_calls(env, trace, fake) == ["config --format json"]
    assert "REMINDER_BOT_TOKEN is not in" in r.stderr


def test_reminder_bot_comes_up_once_its_token_is_rendered_and_image_built(
    env, tmp_path
):
    r, trace, fake = full_deploy(
        env, tmp_path, env_text="LIFEKIT_TELEGRAM_CHAT=123\nREMINDER_BOT_TOKEN=abc\n"
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert reminder_calls(env, trace, fake) == [
        "config --format json",
        "reminder-check",
        "up -d --wait --wait-timeout 120",
    ]


def test_reminder_bot_missing_image_goes_red_without_stopping_other_projects(
    env, tmp_path
):
    r, trace, fake = full_deploy(
        {**env, "REMINDER_IMAGE_MISSING": "1"},
        tmp_path,
        env_text="LIFEKIT_TELEGRAM_CHAT=123\nREMINDER_BOT_TOKEN=abc\n",
    )
    assert r.returncode != 0
    assert "reminder-bot:abc1234 is not built" in r.stderr
    assert "bash scripts/reminder-bot/build-image.sh" in r.stderr
    assert reminder_calls(env, trace, fake) == [
        "config --format json",
        "reminder-check",
    ]
    # Everything after the reminder-bot step still ran.
    assert "builder-gc" in trace
    assert "✓ deploy complete." not in r.stdout


LEARN_MCP_PREFIX = "compose -p learn-mcp --env-file {env} -f {fake}/compose/learn-mcp/docker-compose.yml "
LEARN_MCP_ENV = "LIFEKIT_TELEGRAM_CHAT=123\nLEARN_MCP_TOKEN=t\n"


def learn_mcp_calls(env, trace, fake):
    prefix = LEARN_MCP_PREFIX.format(env=env["ENV_FILE"], fake=fake)
    return [line[len(prefix) :] for line in trace if line.startswith(prefix)]


def learn_mcp_targets(tmp_path):
    return tmp_path / "repo/compose/observability/prometheus/learn-mcp-targets.json"


def test_learn_mcp_is_declared_but_not_touched_until_its_token_is_rendered(
    env, tmp_path
):
    learn_mcp_targets(tmp_path).parent.mkdir(parents=True)
    learn_mcp_targets(tmp_path).write_text("[]")
    r, trace, fake = full_deploy(env, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert learn_mcp_calls(env, trace, fake) == ["config --format json"]
    assert "learn-mcp: LEARN_MCP_TOKEN is not in" in r.stderr
    assert not learn_mcp_targets(tmp_path).exists()


def test_learn_mcp_comes_up_and_is_scraped_once_its_token_is_rendered(env, tmp_path):
    learn_mcp_targets(tmp_path).parent.mkdir(parents=True)
    r, trace, fake = full_deploy(env, tmp_path, env_text=LEARN_MCP_ENV)
    assert r.returncode == 0, r.stdout + r.stderr
    assert learn_mcp_calls(env, trace, fake) == [
        "config --format json",
        "up -d --build --wait --wait-timeout 120",
    ]
    assert json.loads(learn_mcp_targets(tmp_path).read_text()) == [
        {"targets": ["learn-mcp:8099"]}
    ]
    assert "contract-enforce" in trace


def test_learn_mcp_that_does_not_come_up_goes_red_and_is_not_scraped(env, tmp_path):
    learn_mcp_targets(tmp_path).parent.mkdir(parents=True)
    learn_mcp_targets(tmp_path).write_text("[]")
    failing = {**env, "PATH": f"{tmp_path}/failbin:{env['PATH']}"}
    (tmp_path / "failbin").mkdir()
    docker = tmp_path / "failbin/docker"
    docker.write_text(
        '#!/bin/sh\ncase "$*" in *"-p learn-mcp"*" up "*) exit 1 ;; esac\n'
        f'exec {tmp_path}/bin/docker "$@"\n'
    )
    docker.chmod(0o755)
    r, trace, fake = full_deploy(failing, tmp_path, env_text=LEARN_MCP_ENV)
    assert r.returncode != 0
    assert "learn-mcp: project learn-mcp did not come up healthy" in r.stderr
    assert not learn_mcp_targets(tmp_path).exists()
    assert "builder-gc" in trace
