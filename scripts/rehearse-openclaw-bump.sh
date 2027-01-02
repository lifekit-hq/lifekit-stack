#!/usr/bin/env bash
# Rehearse an OpenClaw bump against a copy of the live state, without touching it.
# Replaces the manual recipe in docs/runbook.md. Run by hand as the account that
# owns the state dir (the compose user); nothing calls it automatically.
#
# Privacy: the doctor logs stay on this machine. The printed summary carries
# key paths, counts and finding ids only - never a config value.
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage: rehearse-openclaw-bump.sh [options]

Rehearse `doctor --fix` for an OpenClaw image on a copy of the live state.

  --image <tag>       Image to rehearse (default: lifekit-openclaw:rehearse).
                      The default tag is built from compose/openclaw-gateway with
                      plain `docker build` (never compose) and removed on exit;
                      any other tag is used as-is and left alone.
  --state <dir>       Live OpenClaw config dir   (default: /srv/openclaw/config)
  --workspace <dir>   Live OpenClaw workspace    (default: /srv/openclaw/workspace)
  --dest <dir>        Where the copy and summary go
                      (default: ~/rehearsal/<timestamp>-<pid>, 0700)
  --lint-only         Fast pass: `doctor --json` against the live state mounted
                      read-only. No copy, no migration.
  --keep              Keep the copy even on a green run.
  --baseline <image>  Re-run the lint pass on a fresh copy with a second image
                      (triage mode; not implemented yet - exits 2).
  -h, --help          Show this help.

Environment: ENV_FILE (OpenClaw's live env file, only its keys are read), REHEARSAL_ROOT
(default ~/rehearsal), DOCKER_TIMEOUT (seconds per docker run, default 1800),
LIFEKIT_DEPLOY_LOCK (the host deploy lock, default /var/lib/lifekit/deploy.lock),
LIFEKIT_REHEARSAL_LOCK (default rehearsal.lock beside it) and
LIFEKIT_DEPLOY_LOCK_WAIT (seconds to wait for either lock, default 3600).

Every mode first takes the rehearsal lock, held to the end, so two rehearsals
never share the rehearsal tag. After the image build it takes the host deploy
lock (scripts/lib/deploy-lock.sh) before it reads the live state, which a
deploy migrates. A full run with the default tag releases it once the copy is
taken, so a deploy waits for the copy, not the whole rehearsal. --lint-only,
which reads the live state to the end, and an --image tag, which a deploy may
move, keep it to the end.

A red run keeps the copy and names its path in the summary; an aborted run
removes it. The rehearsal image tag is removed on every exit path. Copies older
than 7 days under the default root are pruned at the start of a full run.
USAGE
}

REHEARSE_TAG="lifekit-openclaw:rehearse"
IMAGE="${REHEARSE_TAG}"
STATE="/srv/openclaw/config"
WORKSPACE="/srv/openclaw/workspace"
SECRET_DIR="${OPENCLAW_AUTH_PROFILE_SECRET_DIR:-/srv/openclaw/secret-key}"
ROOT="${REHEARSAL_ROOT:-${HOME}/rehearsal}"
DEST=""
KEEP=0
LINT_ONLY=0
BASELINE=""
HEADROOM_KB=$((25 * 1024 * 1024))   # copy + one image + slack
DOCKER_TIMEOUT="${DOCKER_TIMEOUT:-1800}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/lib/deploy-lock.sh
source "${REPO}/scripts/lib/deploy-lock.sh"
# shellcheck source=scripts/lib/env-files.sh
source "${REPO}/scripts/lib/env-files.sh"
# shellcheck source=scripts/lib/openclaw-gateway.sh
source "${REPO}/scripts/lib/openclaw-gateway.sh"
ENV_FILE="${ENV_FILE:-$(env_file_of openclaw)}"

# Not copied: browser/tools/logs are rebuildable, workspace is mounted
# separately, wiki/ only holds the retired memory-wiki vault mount point,
# backups and *.migrated.* are large with no migration value.
# agents/ is deliberately included - the SQLite migrations happen there.
# tmp/ and the cache dirs are the running gateway's scratch (plugin-build
# captures with whole node_modules trees, created and deleted continuously):
# nothing in them is state, copying them takes minutes, and files vanish
# mid-copy. Any new scratch dir the gateway keeps under config goes here.
EXCLUDES=('/browser/' '/tools/' '/logs/' '/workspace/' '/wiki/' '/backups/'
  '/tmp/' '/.tmp/' '/cache/' '/.cache/'
  '/openclaw-config-*.tar.gz' '*.migrated.*')

while (($#)); do
  case "$1" in
    --image) IMAGE="${2:?--image needs a value}"; shift 2 ;;
    --state) STATE="${2:?--state needs a value}"; shift 2 ;;
    --workspace) WORKSPACE="${2:?--workspace needs a value}"; shift 2 ;;
    --dest) DEST="${2:?--dest needs a value}"; shift 2 ;;
    --baseline) BASELINE="${2:?--baseline needs a value}"; shift 2 ;;
    --lint-only) LINT_ONLY=1; shift ;;
    --keep) KEEP=1; shift ;;
    -h | --help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ -n "${BASELINE}" ]]; then
  echo "--baseline is not implemented yet" >&2
  exit 2
fi

DEFAULT_DEST=0
if [[ -z "${DEST}" ]]; then
  DEST="${ROOT}/$(date -u +%Y%m%dT%H%M%SZ)-$$"
  DEFAULT_DEST=1
fi

say() { printf '==> %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

RED=()            # reasons the verdict is red
BUILT=0
DEST_MADE=0
START="$(date +%s)"
COPIED_KB=0
P_REPINNED=0 P_FALLBACK=0 P_OFFCORE=0 P_DECLARED=0
PROBE_NAME=""
PROBE_WAIT="${PROBE_WAIT:-180}"
MAIL_PROBE_NAME=""
MAIL_PROBE="not run"
MAIL_PROBE_TIMEOUT="${MAIL_PROBE_TIMEOUT:-600}"
GUIDANCE_PROBE="not run"
GUIDANCE_PROBE_TIMEOUT="${GUIDANCE_PROBE_TIMEOUT:-900}"
AGENT_CANARY="not run"
PREFLIGHT="not run"
READS="not run"
AGENT_CANARY_TIMEOUT="${AGENT_CANARY_TIMEOUT:-600}"
AGENT_CANARY_RUNNER="${AGENT_CANARY_RUNNER:-${REPO}/scripts/agent-canary/run.sh}"
GUIDANCE_PROBE_RUNNER="${GUIDANCE_PROBE_RUNNER:-${REPO}/scripts/guidance-probe/run.sh}"
VALIDATE_RC="-" START_RC="-" LOCK_RC="-" FIX_RC="-" SECOND_RC="-" SQLITE_RC="-" LINT_RC="-"
TOLERATED_COUNTS="-"
UNTOLERATED=""
CORE_VER="unknown"

cleanup() {
  local rc=$?
  trap - EXIT
  [[ -z "${PROBE_NAME}" ]] || docker rm -f "${PROBE_NAME}" >/dev/null 2>&1 || true
  [[ -z "${MAIL_PROBE_NAME}" ]] || docker rm -f "${MAIL_PROBE_NAME}" >/dev/null 2>&1 || true
  if ((BUILT)); then
    docker rmi "${REHEARSE_TAG}" >/dev/null 2>&1 || true
  fi
  if ((DEST_MADE && !KEEP)); then
    # Only a red verdict keeps the copy; green runs and aborts remove it.
    if ((${#RED[@]} == 0)) && ! rm -rf "${DEST}"; then
      say "warning: could not fully remove ${DEST}; the verdict stands"
    fi
  fi
  exit "${rc}"
}
trap cleanup EXIT

run_timeout() { timeout "${DOCKER_TIMEOUT}" "$@"; }

# Nearest existing ancestor, for df on a destination that is not created yet.
existing_ancestor() {
  local p="$1"
  while [[ ! -d "${p}" && "${p}" != "/" ]]; do p="$(dirname "${p}")"; done
  printf '%s' "${p}"
}

sources_kb() {
  local args=() e
  # du matches basenames and a trailing slash defeats the match, so strip both
  # (rsync needs them); an excluded name nested deeper is skipped here too,
  # which only under-counts a little against the 25 GiB headroom.
  for e in "${EXCLUDES[@]}"; do e="${e#/}"; args+=("--exclude=${e%/}"); done
  du -sxk "${args[@]}" "$1" | awk '{print $1}'
}

check_headroom() {
  local avail need kb ws
  kb="$(sources_kb "${STATE}")"
  ws="$(du -sxk "${WORKSPACE}" | awk '{print $1}')"
  COPIED_KB=$((kb + ws))
  avail="$(df --output=avail -k "$(existing_ancestor "${DEST}")" | tail -n1 | tr -d ' ')"
  need=$((COPIED_KB + HEADROOM_KB))
  say "copying $((COPIED_KB / 1024)) MiB; free $((avail / 1024)) MiB; need $((need / 1024)) MiB"
  if ((avail < need)); then
    die "not enough headroom: free $((avail / 1024)) MiB, need $((need / 1024)) MiB (copy + 25 GiB)"
  fi
}

# rsync from a live tree: exit 24 means files vanished between listing and
# reading (the gateway deleted them). The rest of the copy is complete, so it
# is a warning; any other non-zero exit still fails the run.
rsync_live() {
  local rc=0
  rsync "$@" || rc=$?
  if ((rc == 24)); then
    say "warning: some source files vanished during the copy (rsync 24); continuing"
    return 0
  fi
  return "${rc}"
}

copy_state() {
  local e ex=()
  for e in "${EXCLUDES[@]}"; do ex+=("--exclude=${e}"); done
  rm -rf "${DEST}/config" "${DEST}/workspace" "${DEST}/secret-key"
  rsync_live -a "${ex[@]}" "${STATE}/" "${DEST}/config/"
  rsync_live -a "${WORKSPACE}/" "${DEST}/workspace/"
  # oc() bind-mounts into the copy at this excluded path; a mount target
  # dockerd has to create is root-owned, and a green run's cleanup then
  # cannot remove it.
  mkdir -p "${DEST}/config/workspace"
  if [[ -d "${SECRET_DIR}" ]]; then
    rsync_live -a "${SECRET_DIR}/" "${DEST}/secret-key/"
  else
    mkdir -p "${DEST}/secret-key"
  fi
  local stray
  stray="$(find "${DEST}/config" "${DEST}/workspace" "${DEST}/secret-key" ! -uid "$(id -u)" -print -quit)"
  [[ -z "${stray}" ]] || die "copy holds files not owned by uid $(id -u); fix the source ownership (chown -R to the runner account) and re-run"
}

# Keys only, every value a placeholder: ${VAR} refs resolve to something
# non-empty and no live token reaches the container. Two key sources: the env
# file, and the gateway service's own compose `environment:` entries whose raw
# value is a ${...} reference - compose derives some of those from other
# variables (OPENCLAW_FINANCE_CHAT falls back to LIFEKIT_TELEGRAM_CHAT), so the
# env file alone misses them. --no-interpolate keeps compose from reading any
# value; literal entries (HOME, PATH, the dirs below) and TZ, which no
# placeholder would be a valid zone for, are left to the image defaults.
compose_env_keys() {
  # shellcheck disable=SC2016 # "${" is Python source, not a shell expansion
  docker compose -f "${REPO}/compose/openclaw/docker-compose.yml" config --no-interpolate --format json 2>/dev/null |
    python3 -c '
import json, sys
try:
    env = json.load(sys.stdin)["services"]["openclaw-gateway"].get("environment") or {}
except Exception:
    sys.exit(1)
for k, v in sorted(env.items()):
    if k != "TZ" and "${" in str(v or ""):
        print(k)
' || say "warning: could not read openclaw-gateway environment keys from compose; rehearsal env has env-file keys only"
}

write_env() {
  local out="${DEST}/env.rehearsal"
  (umask 077
    {
      echo "OPENCLAW_STATE_DIR=/home/node/.openclaw"
      echo "OPENCLAW_CONFIG_PATH=/home/node/.openclaw/openclaw.json"
      echo "OPENCLAW_CONFIG_DIR=/home/node/.openclaw"
      echo "OPENCLAW_WORKSPACE_DIR=/home/node/.openclaw/workspace"
      {
        if [[ -r "${ENV_FILE}" ]]; then
          grep -E '^[A-Za-z_][A-Za-z0-9_]*=' "${ENV_FILE}" | cut -d= -f1
        fi
        compose_env_keys
      } | sort -u | sed 's/$/=rehearsal-placeholder/'
    } | awk -F= '!seen[$1]++' >"${out}")
}

# In trusted-proxy mode the gateway refuses to start while a shared token is
# set, so the live deploy overlays the token away (compose/openclaw/
# trusted-proxy.yml; an empty value counts as unset). Follow the copied
# config's mode the same way: blank the placeholder token. Only the mode
# string is read; no value leaves python.
match_token_to_auth_mode() {
  python3 - "${DEST}/config/openclaw.json" "${DEST}/env.rehearsal" <<'PY'
import json, sys
try:
    mode = json.load(open(sys.argv[1]))["gateway"]["auth"]["mode"]
except Exception:
    sys.exit(0)
if mode == "trusted-proxy":
    lines = open(sys.argv[2]).read().splitlines()
    lines = ["OPENCLAW_GATEWAY_TOKEN=" if ln.startswith("OPENCLAW_GATEWAY_TOKEN=") else ln for ln in lines]
    open(sys.argv[2], "w").write("\n".join(lines) + "\n")
PY
}

# oc <config-dir> <workspace-dir> <secret-dir> <mount-suffix> -- openclaw args
oc() {
  local cfg="$1" ws="$2" sec="$3" sfx="$4"
  shift 5
  run_timeout docker run --rm --memory 2g --env-file "${DEST}/env.rehearsal" \
    -v "${cfg}:/home/node/.openclaw${sfx}" \
    -v "${ws}:/home/node/.openclaw/workspace${sfx}" \
    -v "${sec}:/home/node/.config/openclaw${sfx}" \
    -v "${DEST}/vault:/home/node/memory:ro" \
    -v "${DEST}/agent-guidance:/home/node/agent-guidance:ro" \
    -v "${DEST}/openclaw-user:/home/node/openclaw-user:ro" \
    --entrypoint openclaw "${IMAGE}" "$@"
}
oc_copy() { oc "${DEST}/config" "${DEST}/workspace" "${DEST}/secret-key" "" -- "$@"; }

# The copy carries the running gateway's ownership record (sidecar lock plus
# the owner lease inside the state database), written by a holder in another
# pid namespace and renewed seconds before the copy. OpenClaw 2026.11.7+ never
# reclaims an owner it cannot verify: doctor waits ~94 s, then exits "cannot
# verify Gateway ownership". Nothing runs on the copy, so the holder is
# stopped by construction; clear it with the CLI's own recover-lock
# (inspect, then --confirm the printed fingerprint) - never by deleting lock
# files, which the docs forbid. Holder pid/host stay in the CLI output and
# are not logged here.
recover_copied_lock() {
  local out fp
  out="$(oc_copy gateway recover-lock --json 2>"${DEST}/recover-lock.err")" || { LOCK_RC=$?; return; }
  fp="$(python3 -c '
import json, sys
d = json.load(sys.stdin)
print(d["confirmation"] if d.get("present") else "")
' <<<"${out}" 2>/dev/null)" || { LOCK_RC=1; return; }
  if [[ -z "${fp}" ]]; then
    LOCK_RC=0
    return
  fi
  oc_copy gateway recover-lock --confirm "${fp}" >"${DEST}/recover-lock.log" 2>&1 || LOCK_RC=$?
  return 0
}

# The migrated copy must be a config the new gateway accepts and boots on:
# `config validate` (schema only), then a real `gateway run` on the copy with
# no published port, polled from inside the container until it has finished
# starting (OPENCLAW_STARTUPZ_PROBE): /healthz answers once the listener binds,
# so a gateway whose startup fails after that would pass it. The copy
# holds the live automations and every route of the live config, and a
# placeholder key is not the only thing between a due job and a chat (a
# literal token, a webhook, a relay), so the probe gateway has no network and
# starts no scheduled job (docs/runbook.md, "Proof runs"). The container is
# removed on every path. Logs stay in ${DEST}.
probe_gateway_start() {
  local waited=0
  PROBE_NAME="rehearsal-gateway-$$"
  docker run -d --name "${PROBE_NAME}" --network none --memory 2g --env-file "${DEST}/env.rehearsal" \
    -e OPENCLAW_SKIP_CRON=1 \
    -v "${DEST}/config:/home/node/.openclaw" \
    -v "${DEST}/workspace:/home/node/.openclaw/workspace" \
    -v "${DEST}/secret-key:/home/node/.config/openclaw" \
    -v "${DEST}/vault:/home/node/memory:ro" \
    -v "${DEST}/agent-guidance:/home/node/agent-guidance:ro" \
    -v "${DEST}/openclaw-user:/home/node/openclaw-user:ro" \
    --entrypoint openclaw "${IMAGE}" gateway run --bind loopback >"${DEST}/gateway-start.log" 2>&1 || return 1
  while ((waited < PROBE_WAIT)); do
    if docker exec "${PROBE_NAME}" node -e "${OPENCLAW_STARTUPZ_PROBE}" >/dev/null 2>&1; then
      docker rm -f "${PROBE_NAME}" >/dev/null 2>&1 || true
      return 0
    fi
    [[ "$(docker inspect -f '{{.State.Running}}' "${PROBE_NAME}" 2>/dev/null || echo true)" == true ]] || break
    sleep 2
    waited=$((waited + 2))
  done
  docker logs "${PROBE_NAME}" >>"${DEST}/gateway-start.log" 2>&1 || true
  docker rm -f "${PROBE_NAME}" >/dev/null 2>&1 || true
  return 1
}

# The copied config enables the Agent Guidance plugin and points each agent at the
# shared USER.md folder; the gateway mounts both read-only (compose/openclaw).
# The copy gets the repo's own blocks, written by the deploy's install script into
# scratch, and a stand-in USER.md: no live profile reaches the copy.
make_shared_folders() {
  mkdir -p "${DEST}/openclaw-user" "${DEST}/agent-guidance-stamp" "${DEST}/agent-guidance-config"
  printf '# Profile\n\nA stand-in for the owner profile.\n' >"${DEST}/openclaw-user/USER.md"
  LIFEKIT_INSTALLED_DIR="${DEST}/agent-guidance-stamp" OPENCLAW_CONFIG_DIR="${DEST}/agent-guidance-config" \
    OPENCLAW_GUIDANCE_DIR="${DEST}/agent-guidance" DOCKER=false \
    bash "${REPO}/scripts/ensure-agent-guidance.sh" >"${DEST}/agent-guidance-install.log" 2>&1 ||
    die "could not write the shared blocks for the copy (${DEST}/agent-guidance-install.log)"
}

# Each agent's prompt must still carry the shared blocks on the new image, on a turn
# and on a light-context cron row: the deploy's --check sees the plugin loaded, not
# its files reach a prompt (scripts/guidance-probe; runbook "Shared agent guidance").
# A scratch gateway of its own from the candidate image, no network, no copied state.
probe_guidance() {
  local out="${DEST}/guidance-probe" started
  started="$(date +%s)"
  mkdir -p "${out}"
  GUIDANCE_PROBE_OUT="${out}" timeout "${GUIDANCE_PROBE_TIMEOUT}" bash "${GUIDANCE_PROBE_RUNNER}" "${IMAGE}" >"${out}/verdict.txt" 2>"${out}/run.err" || true
  local ok miss
  ok="$(grep -c '^ok ' "${out}/verdict.txt" || true)"
  miss="$(grep -c '^MISS ' "${out}/verdict.txt" || true)"
  if ((ok > 0 && miss == 0)); then
    GUIDANCE_PROBE="${ok} shown, none missed"
  else
    GUIDANCE_PROBE="${ok} shown, ${miss} missed or the probe did not finish"
    RED+=("guidance-probe")
    grep -h '^MISS ' "${out}/verdict.txt" | head -n 10 | sed 's/^/    /' >&2 || true
    tail -n 5 "${out}/run.err" | sed 's/^/    /' >&2 || true
  fi
  GUIDANCE_PROBE="${GUIDANCE_PROBE} in $(($(date +%s) - started)) s"
}

# The mail gate must still refuse a send on the new image: the deploy's
# ensure-mail-gate.sh --check sees the plugin loaded, not its hooks firing with
# the event it reads. One real Kit turn through the copy's gateway, in which a
# stand-in model calls send_gmail_message with no Send answer
# (scripts/mail-gate-probe; runbook "Mail gate"). The repo's plugin goes into
# the copy first, as the deploy's configure phase installs it. No network, and
# the copy's Workspace connector is a stub, so nothing can be sent. Run last:
# its gateway leaves an ownership record nothing after it needs cleared.
probe_mail_gate() {
  local out="${DEST}/mail-probe" started
  started="$(date +%s)"
  mkdir -p "${out}" "${DEST}/config/extensions/mail-gate"
  install -m 0644 "${REPO}/compose/openclaw-gateway/plugins/mail-gate/"* "${DEST}/config/extensions/mail-gate/"
  MAIL_PROBE_NAME="rehearsal-mail-probe-$$"
  timeout "${MAIL_PROBE_TIMEOUT}" docker run --rm --name "${MAIL_PROBE_NAME}" --network none --memory 3g \
    --env-file "${DEST}/env.rehearsal" -e "OPENCLAW_STARTUPZ_PROBE=${OPENCLAW_STARTUPZ_PROBE}" \
    -v "${DEST}/config:/home/node/.openclaw" \
    -v "${DEST}/workspace:/home/node/.openclaw/workspace" \
    -v "${DEST}/secret-key:/home/node/.config/openclaw" \
    -v "${DEST}/vault:/home/node/memory:ro" \
    -v "${DEST}/agent-guidance:/home/node/agent-guidance:ro" \
    -v "${DEST}/openclaw-user:/home/node/openclaw-user:ro" \
    -v "${REPO}/scripts/agent-canary:/canary:ro" \
    -v "${REPO}/scripts/mail-gate-probe:/probe:ro" \
    -v "${out}:/out" \
    --entrypoint sh "${IMAGE}" /probe/container-run.sh >"${out}/container.log" 2>&1 || true
  # timeout stops the docker client, not the container.
  docker rm -f "${MAIL_PROBE_NAME}" >/dev/null 2>&1 || true
  MAIL_PROBE_NAME=""
  MAIL_PROBE="$(python3 "${REPO}/scripts/mail-gate-probe/verdict.py" "${out}")" || MAIL_PROBE="verdict-failed"
  MAIL_PROBE="${MAIL_PROBE} in $(($(date +%s) - started)) s"
  [[ "${MAIL_PROBE}" == "refused in "* ]] || RED+=("mail-gate-probe-${MAIL_PROBE%% in *}")
}

# The candidate release's own verdict on the copied state database, before
# anything migrates it (OpenClaw docs, reference/database-schemas/storage-changes.md
# "Preflight a target release"): `database preflight` takes one consolidated
# SQLite file with no -wal/-shm beside it, so SQLite's backup API (which reads
# the copy's WAL) writes that file first. Only exact, startup-repairable and
# migration-required can go on; incompatible (a database newer than this
# release, or drifted) and indeterminate are red. The CLI reads the file
# read-only and the output holds a status, a version and issue ids, no values.
probe_state_preflight() {
  local db="${DEST}/config/state/openclaw.sqlite" dir="${DEST}/preflight" status
  rm -rf "${dir}"
  mkdir -p "${dir}"
  if [[ ! -f "${db}" ]]; then
    PREFLIGHT="no state database in the copy"
    RED+=("state-preflight-no-database")
    return
  fi
  if ! python3 -I -c '
import sqlite3, sys
src = sqlite3.connect(sys.argv[1])
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)
dst.close()
src.close()
' "${db}" "${dir}/openclaw.sqlite"; then
    PREFLIGHT="the copy could not be snapshotted"
    RED+=("state-preflight-snapshot")
    return
  fi
  run_timeout docker run --rm --network none -v "${dir}:/preflight:ro" \
    --entrypoint openclaw "${IMAGE}" database preflight /preflight/openclaw.sqlite --json \
    >"${DEST}/state-preflight.json" 2>"${DEST}/state-preflight.err" || true
  status="$(python3 -I -c '
import json, sys
try:
    print(json.load(open(sys.argv[1]))["status"])
except Exception:
    print("unreadable")
' "${DEST}/state-preflight.json")"
  PREFLIGHT="${status}"
  case "${status}" in
    exact|startup-repairable|migration-required) ;;
    *) RED+=("state-preflight-${status}") ;;
  esac
}

# Every agent's tool cap must still hold on the new image: a bump that adds a tool to
# the coding profile or changes how a cap is enforced turns the pinned catalogue or a
# denied call red here, on the bump's own pull request, not on the next unrelated agent
# change after the deploy (scripts/agent-canary, runbook "The canary"). Each canary is its
# own throwaway container from the candidate image with no network, no secrets and none of
# the copy's state, so it needs neither the copy nor a started gateway.
probe_agent_canaries() {
  local dir agent passed=0 failed=() started
  started="$(date +%s)"
  for dir in "${REPO}/scripts/agent-canary/agents/"*/; do
    agent="$(basename "${dir}")"
    if timeout "${AGENT_CANARY_TIMEOUT}" bash "${AGENT_CANARY_RUNNER}" "${agent}" "${IMAGE}" >"${DEST}/agent-canary-${agent}.log" 2>&1; then
      passed=$((passed + 1))
    else
      failed+=("${agent}")
      RED+=("agent-canary-${agent}")
      # The log stays in ${DEST}, which the job does not upload, so the verdict that
      # names the leaked call or the extra tool goes to stderr, where the job log reads it.
      say "${agent} canary log (last 25 lines)"
      tail -n 25 "${DEST}/agent-canary-${agent}.log" | sed 's/^/    /' >&2
    fi
  done
  AGENT_CANARY="${passed} passed${failed[*]:+, failed: ${failed[*]}} in $(($(date +%s) - started)) s"
}

# The kept parts that read OpenClaw's undocumented internals are not in its docs, so no
# doctor finding warns of a bump that breaks them: the standing-intents SQLite (watch.py,
# ending.py), unrouted's session-store read (chats.mjs) and the kit-cards Stop hook the
# image's managed settings load. Each runs on the copy, in the candidate image, with no
# network and no model turn (scripts/undocumented-reads-probe/check.py). A check that
# prints no result line is red too.
UNDOC_CHECKS="standing-intents unrouted-sessions stop-hook"
probe_undocumented_reads() {
  local out="${DEST}/undocumented-reads.txt" started name line
  started="$(date +%s)"
  run_timeout docker run --rm --network none --memory 2g --entrypoint python3 \
    -e OPENCLAW_STATE_DIR=/home/node/.openclaw \
    -v "${DEST}/config:/home/node/.openclaw" \
    -v "${DEST}/workspace:/home/node/.openclaw/workspace" \
    -v "${REPO}/scripts/undocumented-reads-probe:/probe:ro" \
    -v "${REPO}/scripts/standing-intents:/checks/standing:ro" \
    -v "${REPO}/scripts/unrouted/chats.mjs:/checks/chats.mjs:ro" \
    -v "${REPO}/scripts/tests/fixtures/kit-reply-check:/checks/fixtures:ro" \
    "${IMAGE}" -B /probe/check.py >"${out}" 2>"${DEST}/undocumented-reads.err" || true
  READS=""
  for name in ${UNDOC_CHECKS}; do
    line="$(grep -E "^${name} (ok|failed)" "${out}" 2>/dev/null | head -n1 || true)"
    [[ -n "${line}" ]] || line="${name} failed: no result"
    [[ "${line}" == "${name} ok" ]] || RED+=("reads-${name}")
    READS+="${line}; "
  done
  READS="${READS%; } in $(($(date +%s) - started)) s"
}

# Structured classification of `doctor --json`: matches on the finding's
# `checkId` plus a structured field (`path`, `requirement`), never on free
# text - with one anchored message prefix, below, for a finding that carries
# nothing else. An unrecognised finding is red.
classify() {
  python3 - "$1" <<'PY'
import json, re, sys
# Tolerated classes, each with its reason: (checkId, {field: anchored regex}).
TOLERATED = {
    # The rehearsal container is not on the compose network, so MCP servers
    # cannot be resolved by service name and expose no tools to validate.
    # Newer releases prefix the same resolver error with the MCP probe step.
    "mcp_resolution": ("core/doctor/runtime-tool-schemas",
                       {"path": r"mcp\.servers\.",
                        "requirement": r"(?:Version negotiation probe failed: )?getaddrinfo ENOTFOUND "}),
    # The rehearsal mounts no Claude CLI credentials (the gateway gets them
    # from the lifekit account's ~/.claude bind, which is not copied).
    "claude_auth": ("core/doctor/claude-cli", {}),
    # By design: compose starts the gateway with `--bind lan` because a
    # container must listen on 0.0.0.0 for a published port, and publishes it
    # on the host's loopback only. The finding has no path or requirement,
    # hence the anchored message prefix.
    "gateway_bind": ("core/doctor/security", {"message": r'WARNING: Gateway bound to "lan" \(0\.0\.0\.0\)'}),
    # Live state, not a bump effect: the trusted-proxy sign-in cutover leaves
    # identity-header auth with no token/password path for machine clients.
    # The doctor reads config only: it cannot see the edge's node-host routes
    # (compose/edge/traefik/openclaw.yml, #558), which are how a node host
    # enrols, so the finding stays while that path works. Drop this entry only
    # if gateway.auth ever gains a token/password SecretRef.
    "machine_client_auth": ("core/doctor/node-hosting-preconditions",
                            {"requirement": r"^machine-client-auth$", "path": r"^gateway\.auth$"}),
    # Live state, not a bump effect: the reader agent ships tools.deny for the
    # filesystem write tools plus exec in allowlist mode with one allowlisted
    # path, canary-proven (docs/openclaw-agent-design.md). The doctor's policy
    # check cannot see the exec allowlist, so it flags every such agent. Only
    # the reader is tolerated; any other agent's entry stays red.
    "reader_exec_policy": ("core/doctor/security",
                           {"requirement": r"^doctor\.exec_filesystem_policy$",
                            "message": r"agents\.entries\.reader\.tools: "}),
    # An upstream default, not a bump effect: 2026.11.9 flags
    # browser.extensionRelay.allowLegacyAuth, which defaults to true during
    # the deprecation window. The fleet pairs no browser extension and runs no
    # external CDP client; the finding has no path or requirement, hence the
    # anchored message prefix.
    "browser_legacy_relay_auth": ("core/doctor/browser",
                                  {"message": r"Legacy Browser Relay Authentication is enabled "}),
    # Live state, not a bump effect: the doctor (2026.11.10+) lists a curated
    # file whose recorded memory provenance is untrusted. install-workspace-
    # pointers.sh rewrites each MEMORY.md on every deploy, which makes
    # the stored record stale, and until upstream openclaw#206005 ("a stale
    # record is the same as no record", in no stable release as of 2026.12.2)
    # an agent edit after that rewrite records the file untrusted for good.
    # Tolerated only for the MEMORY.md files the installer owns: the deploy rewrites them
    # from the repo and the vault (the one store), so the quarantine guards
    # nothing. Any other file or agent stays red. Drop this entry once a stable
    # release carries the upstream fix.
    "pointer_provenance": ("core/doctor/memory-provenance",
                           {"path": r"^/home/node/\.openclaw/agents/((kit|career|finance|learnclaw)/workspace/MEMORY)\.md$"}),
}
OK = {"info", "ok", "pass", "passed", "debug"}
try:
    data = json.load(open(sys.argv[1]))
except Exception:
    print("PARSE_ERROR")
    sys.exit(0)
items = data if isinstance(data, list) else next(
    (data[k] for k in ("findings", "issues", "checks", "results") if isinstance(data.get(k), list)), [])
counts = {k: 0 for k in TOLERATED}
bad = []
for f in items:
    if not isinstance(f, dict):
        continue
    sev = str(f.get("severity") or f.get("level") or "").lower()
    if sev in OK:
        continue
    fid = str(f.get("checkId") or f.get("id") or f.get("check") or f.get("code") or "unknown")
    for name, (check, fields) in TOLERATED.items():
        if fid == check and all(re.match(rx, str(f.get(k) or "")) for k, rx in fields.items()):
            counts[name] += 1
            break
    else:
        # checkId alone is ambiguous (core/doctor/security covers many checks);
        # the structured requirement code names the one that fired.
        req = str(f.get("requirement") or "")
        if req:
            fid = f"{fid}[{req}]"
        bad.append(re.sub(r"[^A-Za-z0-9_.:/\[\]-]", "?", fid)[:128])
print(" ".join(f"{k}={v}" for k, v in counts.items()), ",".join(sorted(set(bad))) or "-")
PY
}

# Changed key paths between two config snapshots. Values never leave python.
changed_paths() {
  python3 - "$1" "$2" <<'PY'
import json, re, sys
def flat(o, p=""):
    if isinstance(o, dict):
        for k, v in o.items():
            yield from flat(v, f"{p}.{k}" if p else str(k))
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from flat(v, f"{p}[{i}]")
    else:
        yield p, json.dumps(o, sort_keys=True)
def load(path):
    try:
        return dict(flat(json.load(open(path))))
    except Exception:
        return {}
a, b = load(sys.argv[1]), load(sys.argv[2])
paths = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
def scrub(p):
    return re.sub(r"(?<=[.\[])-?\d{5,}(?=[.\]]|$)", "<id>", p)
print(len(paths))
for p in paths[:200]:
    print(scrub(p))
PY
}

# Fails when the CLI's output holds no plugin list.
plugin_mismatches() {
  oc_copy plugins list --json 2>/dev/null \
    | python3 "${REPO}/scripts/openclaw-state-plugins.py" --off-core "${CORE_VER}"
}

write_summary() {
  local verdict="GREEN" f="${DEST}/summary.md" changes="" n=0
  ((${#RED[@]})) && verdict="RED"
  if [[ -f "${DEST}/config.before.json" && -f "${DEST}/config/openclaw.json" ]]; then
    changes="$(changed_paths "${DEST}/config.before.json" "${DEST}/config/openclaw.json")"
    n="$(head -n1 <<<"${changes}")"
    changes="$(tail -n +2 <<<"${changes}")"
  fi
  {
    echo "## OpenClaw bump rehearsal: ${verdict}"
    echo
    echo "- image core version: ${CORE_VER}"
    echo "- exit codes: recover-lock=${LOCK_RC} config-validate=${VALIDATE_RC} gateway-start=${START_RC} fix=${FIX_RC} second-fix=${SECOND_RC} session-sqlite=${SQLITE_RC} lint=${LINT_RC}"
    echo "- state database preflight (new release, before doctor): ${PREFLIGHT}"
    echo "- tolerated findings: ${TOLERATED_COUNTS}"
    echo "- untolerated finding ids: ${UNTOLERATED:--}"
    echo "- plugins: re-pinned by doctor=${P_REPINNED} declared reinstalled=${P_DECLARED} needed update fallback=${P_FALLBACK} still off core=${P_OFFCORE}"
    echo "- mail gate probe (a send with no Send answer): ${MAIL_PROBE}"
    echo "- shared guidance probe (every agent's turn and light-context row): ${GUIDANCE_PROBE}"
    echo "- agent canaries (each agent's tool cap): ${AGENT_CANARY}"
    echo "- undocumented reads (kept parts on the copy, no model turn): ${READS}"
    echo "- copied: $((COPIED_KB / 1024)) MiB; elapsed: $(($(date +%s) - START)) s"
    if ((${#RED[@]})); then
      echo "- red because: ${RED[*]}"
      echo "- copy kept at: ${DEST} (full logs on this machine only)"
    fi
    echo "- changes: ${n}"
    [[ -z "${changes}" ]] || sed "s/^/  - \`/; s/\$/\`/" <<<"${changes}"
  } >"${f}"
  if (($(wc -c <"${f}") > 65536)); then
    head -c 65000 "${f}" >"${f}.cut"
    printf '\n\n(truncated; full log on the box at %s)\n' "${DEST}" >>"${f}.cut"
    mv "${f}.cut" "${f}"
  fi
  cat "${f}"
  # stdout is the CI step summary, which GitHub shows only to signed-in
  # viewers; the verdict and its reasons also go to stderr, the job log.
  say "verdict: ${verdict}"
  if ((${#RED[@]})); then
    say "red because: ${RED[*]}"
    say "untolerated finding ids: ${UNTOLERATED:--}"
  fi
}

# A read-only open of the state database fails at once, instead of waiting,
# while another process holds its transient sqlite-maintenance schema lease
# (openclaw/openclaw#196718). In the rehearsal that holder is a helper process
# of the same CLI run: the error names it "alive on this host", which OpenClaw
# only says for a process in the caller's own container and pid namespace. The
# doctor's memory-provenance check words it "undergoing offline maintenance";
# on 2026.12.10 a config read words it "schema lock held by sqlite-maintenance
# process", which the doctor reports as core/doctor/final-config-validation and
# `config validate` as an invalid config, and `doctor --session-sqlite dry-run`
# exits 1 on it. None is a finding about the bump: re-run the lint, the
# validate and the dry-run until the message is gone, bounded, and never
# tolerate it - a result that still shows it after LINT_WAIT seconds is red
# with <step>-state-maintenance-timeout.
LINT_WAIT="${LINT_WAIT:-600}"
LINT_POLL="${LINT_POLL:-15}"
STATE_LEASE_RACE='undergoing offline maintenance|schema lock held by sqlite-maintenance process'

# raced_state_lease <stdout-file> <stderr-file>
# Both streams: a --json result carries the message on stdout, but a plain run
# logs it at error level, which the CLI writes to stderr (the session-sqlite
# dry-run on 2026.12.14).
raced_state_lease() { grep -qE "${STATE_LEASE_RACE}" "$1" "$2"; }

# run_past_state_lease <step> <stdout-file> <stderr-file> -- <command...>
# Returns the last run's exit code; the step's output files are the last run's.
run_past_state_lease() {
  local step="$1" out="$2" err="$3" start rc
  shift 4
  start="$(date +%s)"
  while :; do
    rc=0
    "$@" >"${out}" 2>"${err}" || rc=$?
    raced_state_lease "${out}" "${err}" || break
    if (($(date +%s) - start >= LINT_WAIT)); then
      RED+=("${step}-state-maintenance-timeout")
      break
    fi
    say "${step} raced a state database maintenance lease; retrying in ${LINT_POLL}s (gives up after ${LINT_WAIT}s)"
    sleep "${LINT_POLL}"
  done
  return "${rc}"
}

run_lint() {
  local sfx="$1" cfg="$2" ws="$3" sec="$4" out
  LINT_RC=0
  run_past_state_lease lint "${DEST}/lint.json" "${DEST}/lint.err" -- \
    oc "${cfg}" "${ws}" "${sec}" "${sfx}" -- doctor --json || LINT_RC=$?
  out="$(classify "${DEST}/lint.json")"
  if [[ "${out}" == PARSE_ERROR ]]; then
    RED+=("lint-unparseable")
    return
  fi
  # "<class>=<n> ... <untolerated ids or ->": the last word is the id list.
  TOLERATED_COUNTS="${out% *}"
  UNTOLERATED="${out##* }"
  [[ "${UNTOLERATED}" == "-" ]] || RED+=("lint-findings")
}

# Two rehearsals at once would share the one rehearsal tag: the second's build
# moves it under the first, and the first's exit removes it from the second.
# Taken before the host deploy lock and held to the end; no deploy takes it, so
# the two locks never wait on each other in a circle.
REHEARSAL_LOCK_FILE="${LIFEKIT_REHEARSAL_LOCK:-$(dirname "${DEPLOY_LOCK_FILE}")/rehearsal.lock}"
rehearsal_lock_acquire() {
  local wait="${LIFEKIT_DEPLOY_LOCK_WAIT:-3600}" holder
  exec 8>>"${REHEARSAL_LOCK_FILE}" || die "rehearsal lock: cannot open ${REHEARSAL_LOCK_FILE} as $(id -un)"
  if ! flock -n 8; then
    holder="$(cat "${REHEARSAL_LOCK_FILE}" 2>/dev/null || true)"
    say "rehearsal lock: waiting up to ${wait}s for ${REHEARSAL_LOCK_FILE}, held by ${holder:-another rehearsal}"
    flock -w "${wait}" 8 || die "rehearsal lock: ${REHEARSAL_LOCK_FILE} stayed held for ${wait}s; this rehearsal did not start"
  fi
  printf 'rehearse-openclaw-bump.sh pid %s%s since %s\n' "$$" "${GITHUB_RUN_ID:+ (run ${GITHUB_RUN_ID})}" \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"${REHEARSAL_LOCK_FILE}"
}

# Past the copy, a full run reads only the copy and its own tag, which no deploy
# builds, moves or removes, so a waiting deploy goes ahead beside the rest of it.
# A tag given with --image is one a deploy may move (lifekit-openclaw:local), so
# that run keeps the lock to the end.
release_deploy_lock_after_copy() {
  ((BUILT)) || return 0
  deploy_lock_release
  say "copy taken; released the host deploy lock, so a deploy can run beside the rest"
}

# ---------------------------------------------------------------- main
rehearsal_lock_acquire

if ((!LINT_ONLY && DEFAULT_DEST)) && [[ -d "${ROOT}" ]]; then
  find "${ROOT}" -mindepth 1 -maxdepth 1 -type d -mtime +7 -exec rm -rf {} + 2>/dev/null || true
fi

if ((!LINT_ONLY)); then
  say "checking headroom"
  check_headroom
fi

mkdir -p "${DEST}"
chmod 700 "${DEST}"
DEST_MADE=1
mkdir -p "${DEST}/vault"
write_env
make_shared_folders

DEPLOY_DOCKER_CONFIG="$(mktemp -d)"
export DOCKER_CONFIG="${DEPLOY_DOCKER_CONFIG}"

if [[ "${IMAGE}" == "${REHEARSE_TAG}" ]]; then
  say "docker build ${REHEARSE_TAG}"
  BUILT=1
  run_timeout docker build -t "${REHEARSE_TAG}" -f "${REPO}/compose/openclaw-gateway/Dockerfile" "${REPO}/compose/openclaw-gateway"
fi

# An OpenClaw deploy migrates the live state in place (doctor --fix, plugin
# installs, the config patch); a copy taken partway through one is torn. The
# build above reads no live state, so a bump's uncached build holds no deploy back.
deploy_lock_acquire

IMG_UID="$(run_timeout docker run --rm --entrypoint id "${IMAGE}" -u)"
[[ "${IMG_UID}" == "$(id -u)" ]] || die "image runs as uid ${IMG_UID}, this account is $(id -u); the copy would end up with foreign ownership"
CORE_VER="$(run_timeout docker run --rm --entrypoint openclaw "${IMAGE}" --version 2>/dev/null | awk '{print $2}' || true)"
[[ -n "${CORE_VER}" ]] || CORE_VER="unknown"

if ((LINT_ONLY)); then
  say "lint-only: doctor --json against live state (read-only)"
  run_lint ":ro" "${STATE}" "${WORKSPACE}" "${SECRET_DIR}"
  write_summary
  ((${#RED[@]} == 0)) || exit 1
  exit 0
fi

say "copying state"
copy_state
cp "${DEST}/config/openclaw.json" "${DEST}/config.before.json" 2>/dev/null || true
release_deploy_lock_after_copy
match_token_to_auth_mode

say "clearing the copied gateway ownership record"
LOCK_RC=0
recover_copied_lock
((LOCK_RC == 0)) || RED+=("recover-lock-exit-${LOCK_RC}")

say "database preflight of the copied state on the new release"
probe_state_preflight

say "doctor --fix --non-interactive"
FIX_RC=0
oc_copy doctor --fix --non-interactive >"${DEST}/doctor-fix.log" 2>&1 || FIX_RC=$?
if ((FIX_RC != 0)) && grep -qiE 'malformed|database is locked|SQLITE_BUSY' "${DEST}/doctor-fix.log"; then
  # The copy came from a running gateway; one re-copy for a torn snapshot.
  say "torn SQLite snapshot suspected; re-copying once"
  deploy_lock_acquire
  copy_state
  release_deploy_lock_after_copy
  LOCK_RC=0
  recover_copied_lock
  # The fresh copy's preflight replaces the torn one's.
  KEPT_RED=()
  for r in "${RED[@]}"; do [[ "${r}" == state-preflight-* ]] || KEPT_RED+=("${r}"); done
  RED=("${KEPT_RED[@]}")
  probe_state_preflight
  FIX_RC=0
  oc_copy doctor --fix --non-interactive >"${DEST}/doctor-fix.log" 2>&1 || FIX_RC=$?
fi

if ((FIX_RC != 0)); then
  RED+=("fix-pass-exit-${FIX_RC}")
else
  # The deploy's build phase installs the declared state-dir plugins at the new
  # core right after its doctor pass (neither doctor nor `plugins update` moves
  # a ClawHub install); the copy takes the same step before anything checks it.
  say "installing declared state-dir plugins at core ${CORE_VER}"
  if ! STATE_TODO="$(oc_copy plugins list --json 2>/dev/null \
      | python3 "${REPO}/scripts/openclaw-state-plugins.py" \
          "${REPO}/compose/openclaw-gateway/state-plugins.txt" "${CORE_VER}")"; then
    RED+=("plugin-list-unreadable")
    STATE_TODO=""
  fi
  while read -r pid spec; do
    [[ -z "${pid}" ]] && continue
    P_DECLARED=$((P_DECLARED + 1))
    oc_copy plugins install "${spec}" --force --no-enable >>"${DEST}/doctor-fix.log" 2>&1 \
      || RED+=("state-plugin-install-${pid}")
  done <<<"${STATE_TODO}"

  say "second pass must be a no-op"
  before="$(sha256sum "${DEST}/config/openclaw.json" 2>/dev/null | awk '{print $1}')"
  SECOND_RC=0
  oc_copy doctor --fix --non-interactive >"${DEST}/doctor-fix2.log" 2>&1 || SECOND_RC=$?
  after="$(sha256sum "${DEST}/config/openclaw.json" 2>/dev/null | awk '{print $1}')"
  { ((SECOND_RC == 0)) && [[ "${before}" == "${after}" ]]; } || RED+=("second-pass-not-noop")

  say "doctor --session-sqlite dry-run"
  SQLITE_RC=0
  run_past_state_lease session-sqlite "${DEST}/doctor-sqlite.log" "${DEST}/doctor-sqlite.err" -- \
    oc_copy doctor --session-sqlite dry-run || SQLITE_RC=$?
  # A dry-run that never got past the lease already named its timeout; it
  # stopped before reading any session, so its exit code says nothing about
  # the migration.
  if ((SQLITE_RC != 0)) && ! raced_state_lease "${DEST}/doctor-sqlite.log" "${DEST}/doctor-sqlite.err"; then
    RED+=("session-sqlite-exit-${SQLITE_RC}")
  fi

  say "doctor --json lint on the migrated copy"
  run_lint "" "${DEST}/config" "${DEST}/workspace" "${DEST}/secret-key"

  say "config validate on the migrated copy"
  VALIDATE_RC=0
  run_past_state_lease validate "${DEST}/config-validate.json" "${DEST}/config-validate.err" -- \
    oc_copy config validate --json || VALIDATE_RC=$?
  # A validate that never got past the lease already named its timeout; it
  # read no config, so it says nothing about the config being invalid.
  if ((VALIDATE_RC != 0)) && ! raced_state_lease "${DEST}/config-validate.json" "${DEST}/config-validate.err"; then
    RED+=("config-invalid-exit-${VALIDATE_RC}")
  fi

  say "gateway must start on the migrated copy"
  START_RC=0
  probe_gateway_start || START_RC=$?
  ((START_RC == 0)) || RED+=("gateway-start-failed")

  # The probe gateway was force-removed, so its ownership record outlives it and
  # every later CLI run on the copy answers with an error instead of its result.
  LOCK_RC=0
  recover_copied_lock
  ((LOCK_RC == 0)) || RED+=("recover-lock-exit-${LOCK_RC}")

  say "asserting official plugins match core ${CORE_VER}"
  if ! MISMATCH="$(plugin_mismatches)"; then
    RED+=("plugin-list-unreadable")
    MISMATCH=""
  fi
  if [[ -n "${MISMATCH}" ]]; then
    P_FALLBACK="$(grep -c . <<<"${MISMATCH}")"
    while read -r pid pver; do
      [[ -z "${pid}" ]] && continue
      say "plugin ${pid} is ${pver}, core is ${CORE_VER}; updating to ${CORE_VER}"
      # The core's own version, never @latest: npm's latest runs ahead of the
      # pinned core, so a bump rehearsed after the next release lands stays off core.
      oc_copy plugins update "@openclaw/${pid}@${CORE_VER}" >>"${DEST}/doctor-fix.log" 2>&1 || true
    done <<<"${MISMATCH}"
    if ! MISMATCH="$(plugin_mismatches)"; then
      RED+=("plugin-list-unreadable")
      MISMATCH=""
    fi
    if [[ -n "${MISMATCH}" ]]; then
      P_OFFCORE="$(grep -c . <<<"${MISMATCH}")"
      say "plugins still off core ${CORE_VER}: ${MISMATCH//$'\n'/, }"
      RED+=("plugins-off-core")
    fi
  fi

  if ((START_RC == 0)); then
    say "mail gate must refuse a send with no Send answer"
    probe_mail_gate
  else
    MAIL_PROBE="not run (the gateway did not start)"
  fi
  say "each agent's prompt must carry the shared blocks on the new image"
  probe_guidance
  say "each agent's tool cap must hold on the new image"
  probe_agent_canaries
  say "the kept parts that read undocumented internals must still read the copy"
  probe_undocumented_reads
fi

write_summary
((${#RED[@]} == 0)) || exit 1
