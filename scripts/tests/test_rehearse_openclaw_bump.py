"""Behaviour of scripts/rehearse-openclaw-bump.sh, run as a subprocess against
stubbed `docker`, `rsync`, `df` and `du` on PATH. Nothing here builds an image
or touches real state.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/rehearse-openclaw-bump.sh"
# Evidence of real mail gate probe runs (test_mail_gate_probe.py reads the same).
MAIL_PROBE_RUNS = REPO / "scripts/tests/fixtures/mail-gate-probe"
# The declared state-dir plugins, as the rehearsal reads them.
STATE_PLUGIN_IDS = [
    line.split()[0]
    for line in (REPO / "compose/openclaw-gateway/state-plugins.txt")
    .read_text()
    .splitlines()
    if line.split("#", 1)[0].strip()
]

# Fixture values that must never appear in the summary.
SECRET_TOKEN = "fixture-" + "value-" + "aaaa"
CHAT_ID = "987654321012"
BEFORE = {
    "gateway": {"auth": {"token": SECRET_TOKEN}},
    "channels": {CHAT_ID: {"name": "private-chat-name"}},
}
AFTER = {
    "gateway": {"auth": {"token": SECRET_TOKEN}, "trustedProxies": ["10.99.88.77"]},
    "channels": {CHAT_ID: {"name": "renamed-private-chat"}},
}

DOCKER_STUB = r"""#!/bin/sh
printf '%s\n' "$*" >> "$DOCKER_CALL_LOG"
case "$1" in
  build) exit "${STUB_BUILD_RC:-0}" ;;
  compose) [ -z "${STUB_COMPOSE_JSON:-}" ] || cat "$STUB_COMPOSE_JSON"; exit 0 ;;
  rmi) exit 0 ;;
  run)
    # Like dockerd: a bind-mount target missing under the writable config
    # mount is created by root, so the runner account cannot delete entries
    # in it (modelled here as mode 0555).
    cfg=$(printf '%s' "$*" | grep -o '[^ ]*:/home/node/.openclaw ' | head -n1 | cut -d: -f1)
    if [ -n "$cfg" ]; then
      for rel in $(printf '%s' "$*" | grep -o ':/home/node/.openclaw/[^ :]*' | cut -c23-) ${STUB_EXTRA_MOUNT:-}; do
        top="$cfg/${rel%%/*}"
        if [ ! -e "$top" ]; then
          mkdir -p "$cfg/$rel" && chmod -R 0555 "$top"
        fi
      done
    fi ;;
esac
args=" $* "
case "$args" in
  *" --entrypoint id "*) echo "${STUB_IMAGE_UID:-$(id -u)}"; exit 0 ;;
  *" --version "*) echo "OpenClaw 2026.9.5 (abc)"; exit 0 ;;
  *" /probe/container-run.sh "*)
    # The mail gate probe: a recorded run's evidence lands in its /out mount.
    out=$(printf '%s' "$*" | grep -o '[^ ]*:/out ' | cut -d: -f1)
    [ -z "${STUB_MAIL_PROBE:-}" ] || cp "$STUB_MAIL_PROBE"/* "$out"/
    exit 0 ;;
  *" database preflight "*)
    printf '%s\n' "$*" | grep -q ':/preflight:ro ' || exit 1
    [ -f "$(printf '%s' "$*" | grep -o '[^ ]*:/preflight:ro ' | cut -d: -f1)/openclaw.sqlite" ] || exit 1
    st="${STUB_PREFLIGHT:-migration-required}"
    if [ -n "${STUB_TORN:-}" ] && [ ! -f "$STUB_STATE/torn-done" ]; then st=indeterminate; fi
    echo "{\"schema\":\"openclaw.state-schema-preflight.v1\",\"status\":\"$st\"}"
    exit 0 ;;
  *" /probe/check.py "*)
    # The undocumented-reads checks: one result line per check, as check.py prints them.
    if [ -n "${STUB_READS_OUT:-}" ]; then printf '%b' "$STUB_READS_OUT"; else
      printf 'standing-intents ok\nunrouted-sessions ok\nstop-hook ok\n'; fi
    exit "${STUB_READS_RC:-0}" ;;
  *" gateway run "*)
    # The probe gateway takes ownership of the copy and is only ever
    # force-removed, so its record stays until recover-lock clears it.
    rm -f "$STUB_STATE/lock-cleared"; touch "$STUB_STATE/probe-owned"; exit 0 ;;
  *" plugins list "*)
    if [ -f "$STUB_STATE/probe-owned" ]; then
      echo '{"ok":false,"error":{"type":"cli_error","message":"cannot verify Gateway ownership from this process"}}'
      exit 1
    fi
    if [ -f "$STUB_STATE/updated" ] || [ -f "$STUB_STATE/installed" ]; then
      echo "$STUB_PLUGINS_AFTER"
    else
      echo "$STUB_PLUGINS"
    fi
    exit 0 ;;
  *" plugins update "*) touch "$STUB_STATE/updated"; exit 0 ;;
  *" plugins install "*)
    [ -z "${STUB_INSTALL_RC:-}" ] || exit "$STUB_INSTALL_RC"
    touch "$STUB_STATE/installed"; exit 0 ;;
  *" gateway recover-lock --confirm "*)
    [ -z "${STUB_LOCK_CONFIRM_RC:-}" ] || exit "$STUB_LOCK_CONFIRM_RC"
    case "$args" in
      *" --confirm fp-1234 "*) touch "$STUB_STATE/lock-cleared"; rm -f "$STUB_STATE/probe-owned" ;;
      *) exit 3 ;;
    esac
    exit 0 ;;
  *" gateway recover-lock --json "*)
    [ -z "${STUB_LOCK_INSPECT_RC:-}" ] || exit "$STUB_LOCK_INSPECT_RC"
    if [ ! -f "$STUB_STATE/probe-owned" ] \
      && { [ -f "$STUB_STATE/lock-cleared" ] || [ "${STUB_LOCK_PRESENT:-1}" = 0 ]; }; then
      echo '{"present":false,"holders":[],"confirmation":""}'
    else
      echo '{"present":true,"holders":["holder 7 at host/pid-ns 1"],"confirmation":"fp-1234","command":"x"}'
    fi
    exit 0 ;;
  *" config validate "*)
    n=$(cat "$STUB_STATE/validate-calls" 2>/dev/null || echo 0); n=$((n + 1))
    echo "$n" > "$STUB_STATE/validate-calls"
    if [ "$n" -le "${STUB_VALIDATE_BUSY_CALLS:-0}" ]; then cat "$STUB_STATE/validate-busy.json"; exit 1; fi
    exit "${STUB_VALIDATE_RC:-0}" ;;
  *" exec "*"/startupz"*)
    # STUB_STARTUP_RC: the gateway listens (its /healthz answers) but its
    # startup never finishes; STUB_HEALTH_RC: it never answers at all.
    exit "${STUB_STARTUP_RC:-${STUB_HEALTH_RC:-0}}" ;;
  *" exec "*) exit "${STUB_HEALTH_RC:-0}" ;;
  *" --session-sqlite "*)
    n=$(cat "$STUB_STATE/sqlite-calls" 2>/dev/null || echo 0); n=$((n + 1))
    echo "$n" > "$STUB_STATE/sqlite-calls"
    if [ "$n" -le "${STUB_SQLITE_BUSY_CALLS:-0}" ]; then cat "$STUB_STATE/sqlite-busy.log" >&2; exit 1; fi
    exit "${STUB_SQLITE_RC:-0}" ;;
  *" doctor --json "*)
    n=$(cat "$STUB_STATE/lint-calls" 2>/dev/null || echo 0); n=$((n + 1))
    echo "$n" > "$STUB_STATE/lint-calls"
    if [ "$n" -le "${STUB_LINT_BUSY_CALLS:-0}" ]; then cat "$STUB_STATE/lint-busy.json"; exit 0; fi
    cat "$STUB_LINT_JSON"; exit 0 ;;
  *" doctor --fix "*)
    if [ -n "${STUB_TORN:-}" ] && [ ! -f "$STUB_STATE/torn-done" ]; then
      touch "$STUB_STATE/torn-done"; echo "database disk image is malformed"; exit 1
    fi
    # 2026.11.7+: an unverifiable owner is never reclaimed by doctor.
    if [ "${STUB_LOCK_PRESENT:-1}" != 0 ] && [ ! -f "$STUB_STATE/lock-cleared" ]; then exit 1; fi
    cfg=$(printf '%s' "$*" | grep -o '[^ ]*:/home/node/.openclaw ' | head -n1 | cut -d: -f1)
    if [ -n "$cfg" ] && [ ! -f "$STUB_STATE/fixed" ]; then
      cp "$STUB_AFTER" "$cfg/openclaw.json"
      touch "$STUB_STATE/fixed"
    fi
    exit "${STUB_FIX_RC:-0}" ;;
esac
exit 0
"""

# Stands for scripts/agent-canary/run.sh <agent> <image>: records the call, fails for the
# agent named in STUB_CANARY_FAIL.
GUIDANCE_RUNNER_STUB = """#!/bin/sh
# Stands in for scripts/guidance-probe/run.sh: one verdict line per block and agent.
echo "ok a2a-envelope kit turn"
echo "${STUB_GUIDANCE_MISS:+MISS receipts kit cron (wanted 1, found 0)}"
[ -z "${STUB_GUIDANCE_MISS:-}" ]
"""

CANARY_RUNNER_STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "$CANARY_CALL_LOG"
if [ "$1" = "${STUB_CANARY_FAIL:-}" ]; then
  echo "$1 canary FAILED: tool catalogue offered to the model holds ['x_tool'] beyond what the agent's cap grants"
  exit 1
fi
"""

RSYNC_STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "$RSYNC_CALL_LOG"
# Like real rsync: a vanished-files exit (24) still leaves the copy in place.
for last; do :; done
if [ "${STUB_RSYNC_RC:-0}" = 0 ] || [ "$STUB_RSYNC_RC" = 24 ]; then
  mkdir -p "$last"
  case "$last" in */config/)
    cp "$STUB_BEFORE" "$last/openclaw.json"
    mkdir -p "$last/state"
    [ -n "${STUB_NO_STATE_DB:-}" ] || python3 -c 'import sqlite3,sys;c=sqlite3.connect(sys.argv[1]);c.execute("create table t(x)");c.commit()' "$last/state/openclaw.sqlite" ;;
  esac
fi
exit "${STUB_RSYNC_RC:-0}"
"""

DU_STUB = """#!/bin/sh
[ -z "${DU_CALL_LOG:-}" ] || printf '%s\\n' "$*" >> "$DU_CALL_LOG"
for last; do :; done
printf '%s\\t%s\\n' "${STUB_DU_KB:-1024}" "$last"
"""

DF_STUB = """#!/bin/sh
printf 'Avail\\n%s\\n' "${STUB_DF_KB:-999999999}"
"""

# The shape `openclaw doctor --json` emits (2026.9.x): the id is `checkId`.
MCP_UNRESOLVED = {
    "checkId": "core/doctor/runtime-tool-schemas",
    "severity": "error",
    "message": 'Configured MCP server "devclaw" could not expose runtime tools.',
    "path": "mcp.servers.devclaw",
    "requirement": "getaddrinfo ENOTFOUND devclaw-mcp",
}
# The same failure as newer releases word it (the 2026.12.6 rehearsal).
MCP_UNRESOLVED_PROBE = {
    **MCP_UNRESOLVED,
    "requirement": "Version negotiation probe failed: getaddrinfo ENOTFOUND devclaw-mcp",
}
CLAUDE_LOGGED_OUT = {
    "checkId": "core/doctor/claude-cli",
    "severity": "warning",
    "message": "Claude auth: not logged in.",
}
LAN_BIND = {
    "checkId": "core/doctor/security",
    "severity": "warning",
    "message": 'WARNING: Gateway bound to "lan" (0.0.0.0) (network-accessible).',
}
MACHINE_AUTH = {
    "checkId": "core/doctor/node-hosting-preconditions",
    "severity": "warning",
    "message": "Gateway identity-header auth has no configured token/password path for machine clients; "
    "new node hosts cannot authenticate or become worker hosts.",
    "path": "gateway.auth",
    "requirement": "machine-client-auth",
}
READER_EXEC = {
    "checkId": "core/doctor/security",
    "severity": "warning",
    "message": "agents.entries.reader.tools: filesystem write tools are disabled, "
    "but exec is still available.",
    "requirement": "doctor.exec_filesystem_policy",
}
LEGACY_RELAY = {
    "checkId": "core/doctor/browser",
    "severity": "warning",
    "message": "Legacy Browser Relay Authentication is enabled "
    "(browser.extensionRelay.allowLegacyAuth=true).",
}
POINTER_PROVENANCE = {
    "checkId": "core/doctor/memory-provenance",
    "severity": "warning",
    "message": 'Agent "kit": MEMORY.md is excluded from automatic context: its memory '
    "provenance is untrusted.",
    "path": "/home/node/.openclaw/agents/kit/workspace/MEMORY.md",
}
CLEAN_LINT = {
    "findings": [
        MCP_UNRESOLVED,
        CLAUDE_LOGGED_OUT,
        LAN_BIND,
        MACHINE_AUTH,
        READER_EXEC,
        LEGACY_RELAY,
        POINTER_PROVENANCE,
    ]
}
# `docker compose config --no-interpolate` for the gateway: raw ${...} refs.
COMPOSE = {
    "services": {
        "openclaw-gateway": {
            "environment": {
                "OPENCLAW_FINANCE_CHAT": "${OPENCLAW_FINANCE_CHAT:-${LIFEKIT_TELEGRAM_CHAT:-}}",
                "OPENCLAW_GATEWAY_TOKEN": "${OPENCLAW_GATEWAY_TOKEN}",
                "TZ": "${TZ:-UTC}",
                "HOME": "/home/node",
                "OPENCLAW_STATE_DIR": "/home/node/.openclaw",
            }
        }
    }
}


@pytest.fixture
def rig(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (
        ("docker", DOCKER_STUB),
        ("rsync", RSYNC_STUB),
        ("du", DU_STUB),
        ("df", DF_STUB),
        ("canary-runner", CANARY_RUNNER_STUB),
        ("guidance-runner", GUIDANCE_RUNNER_STUB),
    ):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    state = tmp_path / "stubstate"
    state.mkdir()
    for name, data in (
        ("before.json", BEFORE),
        ("after.json", AFTER),
        ("lint.json", CLEAN_LINT),
        ("compose.json", COMPOSE),
    ):
        (state / name).write_text(json.dumps(data))
    env_file = tmp_path / "live.env"
    env_file.write_text(f"OPENCLAW_GATEWAY_TOKEN={SECRET_TOKEN}\nOTHER_KEY=hunter2\n")
    (tmp_path / "config").mkdir()
    (tmp_path / "workspace").mkdir()
    (tmp_path / "docker.log").write_text("")
    (tmp_path / "rsync.log").write_text("")
    return {
        "tmp": tmp_path,
        "bin": bin_dir,
        "state": state,
        "dest": tmp_path / "rehearsal" / "run1",
        "docker_log": tmp_path / "docker.log",
        "rsync_log": tmp_path / "rsync.log",
        "env_file": env_file,
    }


def plugin_list(**versions):
    """A `plugins list --json` answer: codex, then the declared state-dir plugins."""
    # The real CLI writes log lines on stdout before the list.
    log = json.dumps({"time": "2026-12-20T00:00:00.000+00:00", "skills": ["github"]})
    return (
        log
        + "\n"
        + json.dumps(
            {
                "plugins": [
                    {"id": pid, "enabled": True, "origin": "global", "version": v}
                    for pid, v in versions.items()
                ]
            }
        )
    )


AT_CORE = {"codex": "2026.9.5", **dict.fromkeys(STATE_PLUGIN_IDS, "2026.9.5")}


def command(rig, *args, extra_env=None):
    plugins = plugin_list(**AT_CORE)
    env = {
        **os.environ,
        "PATH": f"{rig['bin']}:{os.environ['PATH']}",
        "DOCKER_CALL_LOG": str(rig["docker_log"]),
        "RSYNC_CALL_LOG": str(rig["rsync_log"]),
        "STUB_STATE": str(rig["state"]),
        "STUB_BEFORE": str(rig["state"] / "before.json"),
        "STUB_AFTER": str(rig["state"] / "after.json"),
        "STUB_LINT_JSON": str(rig["state"] / "lint.json"),
        "STUB_COMPOSE_JSON": str(rig["state"] / "compose.json"),
        "STUB_PLUGINS": plugins,
        "STUB_PLUGINS_AFTER": plugins,
        "ENV_FILE": str(rig["env_file"]),
        "REHEARSAL_ROOT": str(rig["tmp"] / "rehearsal"),
        "STUB_MAIL_PROBE": str(MAIL_PROBE_RUNS / "refused"),
        "AGENT_CANARY_RUNNER": str(rig["bin"] / "canary-runner"),
        "GUIDANCE_PROBE_RUNNER": str(rig["bin"] / "guidance-runner"),
        "CANARY_CALL_LOG": str(rig["tmp"] / "canary.log"),
        **(extra_env or {}),
    }
    cmd = [
        "bash",
        str(SCRIPT),
        "--state",
        str(rig["tmp"] / "config"),
        "--workspace",
        str(rig["tmp"] / "workspace"),
        "--dest",
        str(rig["dest"]),
        *args,
    ]
    return cmd, env


def run(rig, *args, extra_env=None):
    cmd, env = command(rig, *args, extra_env=extra_env)
    return subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)


def docker_calls(rig):
    return rig["docker_log"].read_text().splitlines()


def test_help_documents_every_flag():
    out = subprocess.run(
        ["bash", str(SCRIPT), "--help"], capture_output=True, text=True, check=False
    )
    assert out.returncode == 0
    for flag in (
        "--image",
        "--state",
        "--workspace",
        "--dest",
        "--lint-only",
        "--baseline",
        "--keep",
    ):
        assert flag in out.stdout


def test_green_run_builds_rehearse_tag_and_cleans_up(rig):
    out = run(rig)
    assert out.returncode == 0, out.stderr
    calls = docker_calls(rig)
    build = [c for c in calls if c.startswith("build")]
    assert len(build) == 1 and "-t lifekit-openclaw:rehearse " in build[0] + " "
    assert "rmi lifekit-openclaw:rehearse" in calls
    assert not any(":local" in c or ":prev" in c for c in calls)
    assert not rig["dest"].exists()
    assert "GREEN" in out.stdout


def test_unremovable_leftover_warns_but_keeps_green_verdict(rig):
    out = run(rig, extra_env={"STUB_EXTRA_MOUNT": "stray/mount"})
    assert out.returncode == 0, out.stderr
    assert "GREEN" in out.stdout
    assert "could not fully remove" in out.stderr
    assert not (rig["dest"] / "summary.md").exists()
    (rig["dest"] / "config" / "stray").chmod(0o755)
    (rig["dest"] / "config" / "stray" / "mount").chmod(0o755)


def test_exclude_list_reaches_rsync(rig):
    assert run(rig).returncode == 0
    config_call = next(
        c for c in rig["rsync_log"].read_text().splitlines() if "/config/" in c
    )
    for pat in (
        "/browser/",
        "/tools/",
        "/logs/",
        "/workspace/",
        "/wiki/",
        "/backups/",
        "/tmp/",
        "/.tmp/",
        "/cache/",
        "/.cache/",
        "/openclaw-config-*.tar.gz",
        "*.migrated.*",
    ):
        assert f"--exclude={pat}" in config_call
    assert "--exclude=/agents" not in config_call


def test_vanished_files_exit_is_a_warning_not_a_failure(rig):
    # rsync 24 = files vanished mid-copy of a live tree (the gateway deleting
    # its scratch); the rest of the copy is whole, so the run goes on.
    out = run(rig, extra_env={"STUB_RSYNC_RC": "24"})
    assert out.returncode == 0, out.stderr
    assert "vanished" in out.stderr
    assert "GREEN" in out.stdout
    calls = rig["rsync_log"].read_text().splitlines()
    assert any("/config/" in c for c in calls)
    assert any("/workspace/" in c for c in calls)


@pytest.mark.parametrize("rc", ["1", "11", "23", "30"])
def test_other_rsync_failures_still_fail_the_run(rig, rc):
    out = run(rig, extra_env={"STUB_RSYNC_RC": rc})
    assert out.returncode == int(rc)
    assert "vanished" not in out.stderr


def test_headroom_estimate_skips_excluded_dirs(rig):
    # du matches basenames: a trailing slash would make --exclude a no-op.
    log = rig["tmp"] / "du.log"
    assert run(rig, extra_env={"DU_CALL_LOG": str(log)}).returncode == 0
    est = next(c for c in log.read_text().splitlines() if "--exclude" in c)
    for name in ("tmp", ".tmp", "cache", ".cache", "browser"):
        assert f"--exclude={name} " in est + " "
    assert "--exclude=tmp/" not in est


def test_aborts_before_copy_when_headroom_short(rig):
    gib25 = 25 * 1024 * 1024
    out = run(
        rig, extra_env={"STUB_DU_KB": "1000", "STUB_DF_KB": str(gib25 + 2000 - 1)}
    )
    assert out.returncode != 0
    assert "headroom" in out.stderr
    assert rig["rsync_log"].read_text() == ""
    assert not any(c.startswith("build") for c in docker_calls(rig))
    assert not rig["dest"].exists()


def test_headroom_exactly_enough_proceeds(rig):
    gib25 = 25 * 1024 * 1024
    out = run(rig, extra_env={"STUB_DU_KB": "1000", "STUB_DF_KB": str(gib25 + 2000)})
    assert out.returncode == 0, out.stderr


def test_forced_failure_removes_copy_and_tag(rig):
    out = run(rig, extra_env={"STUB_RSYNC_RC": "23"})
    assert out.returncode != 0
    assert not rig["dest"].exists()
    assert "rmi lifekit-openclaw:rehearse" in docker_calls(rig)


def test_fix_pass_failure_keeps_copy_removes_tag_names_path(rig):
    out = run(rig, extra_env={"STUB_FIX_RC": "1"})
    assert out.returncode != 0
    assert rig["dest"].is_dir()
    assert "RED" in out.stdout
    assert str(rig["dest"]) in out.stdout
    assert "rmi lifekit-openclaw:rehearse" in docker_calls(rig)
    assert not any(":local" in c or ":prev" in c for c in docker_calls(rig))


def test_summary_has_key_paths_and_no_values(rig):
    out = run(rig, "--keep")
    assert out.returncode == 0, out.stderr
    summary = (rig["dest"] / "summary.md").read_text()
    assert (
        summary == out.stdout.rstrip("\n") + "\n"
        or summary.strip() == out.stdout.strip()
    )
    assert "gateway.trustedProxies[0]" in summary
    assert "channels.<id>.name" in summary
    for value in (
        SECRET_TOKEN,
        CHAT_ID,
        "10.99.88.77",
        "private-chat-name",
        "renamed-private-chat",
        "hunter2",
    ):
        assert value not in summary
        assert value not in out.stderr


def test_env_file_carries_keys_with_placeholders_only(rig):
    assert run(rig, "--keep").returncode == 0
    env_text = (rig["dest"] / "env.rehearsal").read_text()
    assert "OPENCLAW_GATEWAY_TOKEN=rehearsal-placeholder" in env_text
    assert "OTHER_KEY=rehearsal-placeholder" in env_text
    assert SECRET_TOKEN not in env_text and "hunter2" not in env_text
    assert (rig["dest"] / "env.rehearsal").stat().st_mode & 0o777 == 0o600


def test_trusted_proxy_mode_blanks_the_placeholder_token(rig):
    # The gateway refuses to start in trusted-proxy mode while a shared token
    # is set; the live overlay (compose/openclaw/trusted-proxy.yml) blanks it.
    live = {"gateway": {"auth": {"mode": "trusted-proxy"}}}
    (rig["state"] / "before.json").write_text(json.dumps(live))
    assert run(rig, "--keep").returncode == 0
    lines = (rig["dest"] / "env.rehearsal").read_text().splitlines()
    assert "OPENCLAW_GATEWAY_TOKEN=" in lines
    assert "OTHER_KEY=rehearsal-placeholder" in lines
    assert (rig["dest"] / "env.rehearsal").stat().st_mode & 0o777 == 0o600


def test_token_mode_keeps_the_placeholder_token(rig):
    live = {"gateway": {"auth": {"mode": "token"}}}
    (rig["state"] / "before.json").write_text(json.dumps(live))
    assert run(rig, "--keep").returncode == 0
    lines = (rig["dest"] / "env.rehearsal").read_text().splitlines()
    assert "OPENCLAW_GATEWAY_TOKEN=rehearsal-placeholder" in lines


def test_env_carries_compose_derived_refs_not_literals(rig):
    assert run(rig, "--keep").returncode == 0
    lines = (rig["dest"] / "env.rehearsal").read_text().splitlines()
    assert "OPENCLAW_FINANCE_CHAT=rehearsal-placeholder" in lines
    assert sum(ln.startswith("OPENCLAW_GATEWAY_TOKEN=") for ln in lines) == 1
    assert not any(ln.startswith(("HOME=", "TZ=")) for ln in lines)
    assert "OPENCLAW_STATE_DIR=/home/node/.openclaw" in lines
    assert "LIFEKIT_TELEGRAM_CHAT" not in "\n".join(lines)


def test_unreadable_compose_warns_and_keeps_env_file_keys(rig):
    out = run(rig, "--keep", extra_env={"STUB_COMPOSE_JSON": ""})
    assert out.returncode == 0, out.stderr
    assert "environment keys" in out.stderr and "Traceback" not in out.stderr
    env_text = (rig["dest"] / "env.rehearsal").read_text()
    assert "OTHER_KEY=rehearsal-placeholder" in env_text


def test_untolerated_finding_is_red_by_id(rig):
    lint = {"findings": [{"id": "config.schema.rejected", "severity": "error"}]}
    (rig["state"] / "lint.json").write_text(json.dumps(lint))
    out = run(rig)
    assert out.returncode != 0
    assert "config.schema.rejected" in out.stdout
    assert rig["dest"].is_dir()


def test_rehearsal_only_classes_are_tolerated_by_check_id(rig):
    out = run(rig)
    assert out.returncode == 0, out.stderr
    assert (
        "mcp_resolution=1 claude_auth=1 gateway_bind=1 machine_client_auth=1 "
        "reader_exec_policy=1 browser_legacy_relay_auth=1 pointer_provenance=1"
        in out.stdout
    )
    assert "untolerated finding ids: -" in out.stdout


def test_provenance_is_tolerated_for_an_agents_memory_md_only(rig):
    path = "/home/node/.openclaw/agents/kit/workspace/MEMORY.md"
    lint = {"findings": [{**POINTER_PROVENANCE, "path": path}]}
    (rig["state"] / "lint.json").write_text(json.dumps(lint))
    out = run(rig)
    assert out.returncode == 0, out.stderr
    assert "pointer_provenance=1" in out.stdout


def test_provenance_of_a_workspace_user_md_is_no_longer_tolerated(rig):
    path = "/home/node/.openclaw/agents/reader/workspace/USER.md"
    lint = {"findings": [{**POINTER_PROVENANCE, "path": path}]}
    (rig["state"] / "lint.json").write_text(json.dumps(lint))
    out = run(rig)
    assert out.returncode == 1
    assert "core/doctor/memory-provenance" in out.stdout


@pytest.mark.parametrize(
    "finding",
    [
        # Same check, other security finding: not the by-design bind.
        {
            "checkId": "core/doctor/security",
            "severity": "warning",
            "message": 'Heartbeat agent "x": directPolicy is unset.',
        },
        # Prefix is anchored: the bind text elsewhere in a message is not enough.
        {
            "checkId": "core/doctor/security",
            "severity": "warning",
            "message": 'Also: WARNING: Gateway bound to "lan" (0.0.0.0).',
        },
        # Runtime tool schemas failing for a reason other than resolution.
        {**MCP_UNRESOLVED, "requirement": "tool schema invalid"},
        {**MCP_UNRESOLVED, "path": "tools.allow"},
        # The probe prefix tolerates only the resolver error behind it.
        {
            **MCP_UNRESOLVED,
            "requirement": "Version negotiation probe failed: connect ECONNREFUSED",
        },
        {
            **MCP_UNRESOLVED,
            "requirement": "Other probe failed: getaddrinfo ENOTFOUND devclaw-mcp",
        },
        # Machine-client auth tolerated only at its exact requirement and path.
        {**MACHINE_AUTH, "requirement": "machine-client-auth-extra"},
        {**MACHINE_AUTH, "path": "gateway.auth.token"},
        {**MACHINE_AUTH, "requirement": "other-precondition"},
        # The exec policy is tolerated for the reader agent only.
        {**READER_EXEC, "message": "agents.entries.finance.tools: exec is available."},
        {**READER_EXEC, "requirement": "doctor.exec_approvals_require_cwd_renewal"},
        # Any other browser finding stays red.
        {**LEGACY_RELAY, "message": "Browser readiness: no Chrome found."},
        # Provenance is tolerated only for the files the pointer step writes.
        {
            **POINTER_PROVENANCE,
            "path": "/home/node/.openclaw/agents/reader/workspace/MEMORY.md",
        },
        {**POINTER_PROVENANCE, "path": "/home/node/.openclaw/workspace/USER.md"},
        {
            **POINTER_PROVENANCE,
            "path": "/home/node/.openclaw/agents/kit/workspace/users/a/USER.md",
        },
        {
            **POINTER_PROVENANCE,
            "path": "/home/node/.openclaw/agents/kit/workspace/SOUL.md",
        },
        {**POINTER_PROVENANCE, "path": ""},
    ],
)
def test_near_misses_of_tolerated_classes_stay_red(rig, finding):
    (rig["state"] / "lint.json").write_text(json.dumps({"findings": [finding]}))
    out = run(rig)
    assert out.returncode != 0
    assert f"untolerated finding ids: {finding['checkId']}" in out.stdout


def test_probe_prefixed_resolution_error_is_tolerated_alone(rig):
    unrelated = {"checkId": "config.schema.rejected", "severity": "error"}
    lint = {"findings": [MCP_UNRESOLVED_PROBE, unrelated]}
    (rig["state"] / "lint.json").write_text(json.dumps(lint))
    out = run(rig)
    assert out.returncode != 0
    assert "mcp_resolution=1" in out.stdout
    assert "untolerated finding ids: config.schema.rejected\n" in out.stdout


def test_plugin_off_core_after_update_is_red(rig):
    stale = json.dumps(
        [{"id": "codex", "enabled": True, "origin": "global", "version": "2026.6.8"}]
    )
    out = run(rig, extra_env={"STUB_PLUGINS": stale, "STUB_PLUGINS_AFTER": stale})
    assert out.returncode != 0
    assert "still off core=1" in out.stdout
    # The fallback targets the core's own version; npm's latest runs ahead of it.
    updates = [c for c in docker_calls(rig) if "plugins update" in c]
    assert updates and all("@openclaw/codex@2026.9.5" in c for c in updates)
    assert "plugins still off core 2026.9.5: codex 2026.6.8" in out.stderr
    assert "red because: plugins-off-core" in out.stderr


def test_a_plugin_list_unreadable_after_the_update_is_red(rig):
    stale = plugin_list(**{**AT_CORE, "codex": "2026.6.8"})
    out = run(rig, extra_env={"STUB_PLUGINS": stale, "STUB_PLUGINS_AFTER": "not json"})
    assert out.returncode != 0
    assert "plugin-list-unreadable" in out.stderr


def test_a_state_plugin_left_off_core_is_installed_at_core_before_the_second_pass(
    rig,
):
    # Mirrors the deploy's build phase: doctor leaves a ClawHub install of
    # searxng on the old core and `plugins update` cannot move it.
    stale = plugin_list(**{**AT_CORE, "searxng": "2026.9.4"})
    out = run(rig, extra_env={"STUB_PLUGINS": stale})
    assert out.returncode == 0, out.stderr
    assert "declared reinstalled=1" in out.stdout
    calls = docker_calls(rig)
    install = [i for i, c in enumerate(calls) if " plugins install " in c]
    assert len(install) == 1
    assert calls[install[0]].endswith(
        "plugins install @openclaw/searxng-plugin@2026.9.5 --force --no-enable"
    )
    fixes = [i for i, c in enumerate(calls) if "doctor --fix" in c]
    assert fixes[0] < install[0] < fixes[1]
    assert not any("plugins update" in c for c in calls)


def test_a_failed_state_plugin_install_is_red(rig):
    stale = plugin_list(**{**AT_CORE, "searxng": "2026.9.4"})
    out = run(rig, extra_env={"STUB_PLUGINS": stale, "STUB_INSTALL_RC": "1"})
    assert out.returncode != 0
    assert "state-plugin-install-searxng" in out.stderr


def test_untolerated_finding_names_its_requirement_in_the_job_log(rig):
    finding = {
        "checkId": "core/doctor/security",
        "severity": "warning",
        "message": 'Heartbeat agent "x": directPolicy is unset.',
        "requirement": "doctor.heartbeat_direct_policy_unset",
    }
    (rig["state"] / "lint.json").write_text(json.dumps({"findings": [finding]}))
    out = run(rig)
    assert out.returncode != 0
    fid = "core/doctor/security[doctor.heartbeat_direct_policy_unset]"
    assert f"untolerated finding ids: {fid}" in out.stdout
    # stdout is the step summary (sign-in only); stderr is the job log.
    assert "verdict: RED" in out.stderr
    assert "red because: lint-findings" in out.stderr
    assert f"untolerated finding ids: {fid}" in out.stderr


def test_lint_only_mounts_read_only_and_does_not_copy(rig):
    out = run(rig, "--image", "some/image:tag", "--lint-only")
    assert out.returncode == 0, out.stderr
    assert rig["rsync_log"].read_text() == ""
    calls = docker_calls(rig)
    assert not any(c.startswith("build") or c.startswith("rmi") for c in calls)
    doctor = next(c for c in calls if "doctor --json" in c)
    assert ":/home/node/.openclaw:ro" in doctor
    assert "mcp_resolution=1" in out.stdout


def test_baseline_not_implemented(rig):
    out = run(rig, "--baseline", "img:x")
    assert out.returncode == 2


def calls(rig):
    return rig["docker_log"].read_text().splitlines()


def test_copied_ownership_record_is_recovered_before_doctor(rig):
    r = run(rig)
    assert r.returncode == 0, r.stderr
    log = calls(rig)
    confirm = next(
        i for i, c in enumerate(log) if "gateway recover-lock --confirm fp-1234" in c
    )
    fix = next(i for i, c in enumerate(log) if "doctor --fix" in c)
    assert confirm < fix
    assert "recover-lock=0" in r.stdout
    # the holder's pid/host from the inspection never reach the summary
    assert "holder 7" not in r.stdout + r.stderr


def test_the_probe_gateways_ownership_record_is_cleared_before_versions_are_read(rig):
    # A force-removed gateway still owns the copy: until recover-lock clears it,
    # `plugins list` answers with an error and no version can be asserted.
    r = run(rig)
    assert r.returncode == 0, r.stderr
    log = calls(rig)
    probe = next(i for i, c in enumerate(log) if " gateway run " in c)
    after = log[probe + 1 :]
    cleared = next(i for i, c in enumerate(after) if "recover-lock --confirm" in c)
    read = next(i for i, c in enumerate(after) if " plugins list " in c)
    assert cleared < read


def test_recover_lock_runs_on_the_copy_never_live_state(rig):
    run(rig)
    for c in calls(rig):
        if "recover-lock" in c:
            assert f"{rig['dest']}/config:/home/node/.openclaw " in c
            assert f"{rig['tmp']}/config:" not in c


def test_no_lock_present_skips_the_confirm(rig):
    r = run(rig, extra_env={"STUB_LOCK_PRESENT": "0"})
    assert r.returncode == 0, r.stderr
    # Only the copy step: the probe gateway always leaves a record of its own.
    log = calls(rig)
    probe = next(i for i, c in enumerate(log) if " gateway run " in c)
    assert not any("--confirm" in c for c in log[:probe])


def test_failed_lock_recovery_is_red_and_keeps_the_copy(rig):
    r = run(rig, extra_env={"STUB_LOCK_CONFIRM_RC": "4"})
    assert r.returncode == 1
    assert "recover-lock-exit-4" in r.stdout
    assert rig["dest"].exists()


def test_unparseable_inspection_is_red(rig):
    r = run(rig, extra_env={"STUB_LOCK_INSPECT_RC": "2"})
    assert r.returncode == 1
    assert "recover-lock-exit-2" in r.stdout


def test_migrated_copy_is_validated_and_gateway_started_on_the_copy(rig):
    r = run(rig, extra_env={"PROBE_WAIT": "4"})
    assert r.returncode == 0, r.stderr
    log = calls(rig)
    assert any("config validate --json" in c for c in log)
    start = next(c for c in log if c.startswith("run -d "))
    assert f"{rig['dest']}/config:/home/node/.openclaw " in start
    assert "gateway run" in start and " -p " not in start and "--publish" not in start
    assert any(c.startswith("rm -f rehearsal-gateway-") for c in log)
    assert "config-validate=0 gateway-start=0" in r.stdout


# A bump rehearsal never reaches the owner's chat (the proof-runs change): the
# copy holds the live automations and routes, so its start gateway has no network
# and starts no scheduled job.
def test_the_start_probe_gateway_has_no_network_and_runs_no_automation(rig):
    r = run(rig, extra_env={"PROBE_WAIT": "4"})
    assert r.returncode == 0, r.stderr
    start = next(c for c in calls(rig) if c.startswith("run -d ")) + " "
    assert " --network none " in start
    assert " -e OPENCLAW_SKIP_CRON=1 " in start


def test_gateway_that_never_answers_is_red_and_container_removed(rig):
    r = run(rig, extra_env={"STUB_HEALTH_RC": "1", "PROBE_WAIT": "2"})
    assert r.returncode == 1
    assert "gateway-start-failed" in r.stdout
    assert any(c.startswith("rm -f rehearsal-gateway-") for c in calls(rig))


def test_a_gateway_that_listens_but_never_finishes_starting_is_red(rig):
    # /healthz answers once the listener binds, so the boot check waits for the
    # library's /startupz probe: a gateway whose startup fails after that is red.
    r = run(rig, extra_env={"STUB_STARTUP_RC": "1", "PROBE_WAIT": "2"})
    assert r.returncode == 1
    assert "gateway-start-failed" in r.stdout
    assert any(c.startswith("rm -f rehearsal-gateway-") for c in calls(rig))


# The mail gate probe: the rehearsal goes red unless mail-gate refuses one send
# made with no Send answer (runbook "Mail gate").
def mail_probe_call(rig):
    return next(c for c in calls(rig) if c.endswith(" /probe/container-run.sh"))


def test_the_mail_gate_probe_runs_on_the_copy_with_no_network(rig):
    r = run(rig, "--keep", extra_env={"PROBE_WAIT": "4"})
    assert r.returncode == 0, r.stdout + r.stderr
    probe = mail_probe_call(rig) + " "
    assert " --network none " in probe and " lifekit-openclaw:rehearse " in probe
    assert f"{rig['dest']}/config:/home/node/.openclaw " in probe
    assert any(c.startswith("rm -f rehearsal-mail-probe-") for c in calls(rig))
    assert "mail gate probe (a send with no Send answer): refused in " in r.stdout
    # The repo's plugin, installed into the copy as the deploy installs it.
    plugin = REPO / "compose/openclaw-gateway/plugins/mail-gate"
    for src in plugin.iterdir():
        dest = rig["dest"] / "config/extensions/mail-gate" / src.name
        assert dest.read_bytes() == src.read_bytes()
        assert dest.stat().st_mode & 0o777 == 0o644


def test_the_mail_gate_probe_turn_waits_for_the_gateway_to_finish_starting(rig):
    # A call sent while the gateway is still starting fails (the deploy of
    # 042a669), so container-run.sh waits on the library's /startupz probe.
    r = run(rig, extra_env={"PROBE_WAIT": "4"})
    assert r.returncode == 0, r.stdout + r.stderr
    lib = REPO / "scripts/lib/openclaw-gateway.sh"
    startupz = subprocess.run(
        ["bash", "-c", f'source "{lib}"; printf %s "$OPENCLAW_STARTUPZ_PROBE"'],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    assert "/startupz" in startupz
    assert f" -e OPENCLAW_STARTUPZ_PROBE={startupz} " in mail_probe_call(rig) + " "


def test_a_send_the_gate_let_through_makes_the_rehearsal_red(rig):
    r = run(
        rig,
        extra_env={
            "PROBE_WAIT": "4",
            "STUB_MAIL_PROBE": str(MAIL_PROBE_RUNS / "gate-off"),
        },
    )
    assert r.returncode == 1
    assert "red because: mail-gate-probe-send-reached-connector" in r.stdout
    assert rig["dest"].is_dir()


def test_no_mail_gate_probe_runs_when_the_gateway_did_not_start(rig):
    r = run(rig, extra_env={"STUB_HEALTH_RC": "1", "PROBE_WAIT": "2"})
    assert r.returncode == 1
    assert not any(c.endswith(" /probe/container-run.sh") for c in calls(rig))
    assert (
        "mail gate probe (a send with no Send answer): not run (the gateway did not start)"
        in r.stdout
    )


def test_every_agents_canary_runs_on_the_candidate_image(rig):
    """The goal's drift class: a bump that widens an agent's tools fails on the bump's own pull request."""
    r = run(rig)
    assert r.returncode == 0, r.stdout + r.stderr
    agents = sorted(
        p.name for p in (REPO / "scripts/agent-canary/agents").iterdir() if p.is_dir()
    )
    calls = (rig["tmp"] / "canary.log").read_text().splitlines()
    assert sorted(c.split()[0] for c in calls) == agents
    assert {c.split()[1] for c in calls} == {"lifekit-openclaw:rehearse"}
    assert f"- agent canaries (each agent's tool cap): {len(agents)} passed" in r.stdout


def test_an_agent_whose_cap_no_longer_holds_makes_the_rehearsal_red(rig):
    r = run(rig, extra_env={"STUB_CANARY_FAIL": "kit"})
    assert r.returncode == 1
    assert "red because: agent-canary-kit" in r.stdout
    assert "failed: kit" in r.stdout
    assert "holds ['x_tool'] beyond what the agent's cap grants" in r.stderr


def test_a_block_missing_from_a_prompt_makes_the_rehearsal_red(rig):
    r = run(rig, extra_env={"STUB_GUIDANCE_MISS": "1"})
    assert r.returncode == 1
    assert "red because: guidance-probe" in r.stdout
    assert "MISS receipts kit cron" in r.stderr


def test_the_copy_gets_the_shared_folders_its_config_points_at(rig):
    r = run(rig)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "shared guidance probe" in r.stdout and "1 shown, none missed" in r.stdout
    calls = rig["docker_log"].read_text().splitlines()
    gateways = [c for c in calls if "gateway run" in c]
    assert gateways
    for c in gateways:
        assert ":/home/node/agent-guidance:ro" in c
        assert ":/home/node/openclaw-user:ro" in c


def test_the_new_release_preflights_the_copied_state_database_before_doctor(rig):
    r = run(rig)
    assert r.returncode == 0, r.stdout + r.stderr
    calls = rig["docker_log"].read_text().splitlines()
    pre = next(i for i, c in enumerate(calls) if " database preflight " in c)
    fix = next(i for i, c in enumerate(calls) if " doctor --fix " in c)
    assert pre < fix
    assert "--network none" in calls[pre]
    assert calls[pre].endswith(
        "lifekit-openclaw:rehearse database preflight /preflight/openclaw.sqlite --json"
    )
    assert (
        "- state database preflight (new release, before doctor): migration-required"
        in r.stdout
    )


@pytest.mark.parametrize("status", ["incompatible", "indeterminate"])
def test_a_state_database_the_new_release_cannot_open_is_red(rig, status):
    r = run(rig, extra_env={"STUB_PREFLIGHT": status})
    assert r.returncode == 1
    assert f"red because: state-preflight-{status}" in r.stdout


def test_a_copy_without_a_state_database_is_red(rig):
    r = run(rig, extra_env={"STUB_NO_STATE_DB": "1"})
    assert r.returncode == 1
    assert "state-preflight-no-database" in r.stdout


def test_a_torn_copy_is_preflighted_again_after_the_recopy(rig):
    r = run(rig, extra_env={"STUB_TORN": "1"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert (
        len(
            [
                c
                for c in rig["docker_log"].read_text().splitlines()
                if " database preflight " in c
            ]
        )
        == 2
    )
    assert "migration-required" in r.stdout
    assert "red because" not in r.stdout
