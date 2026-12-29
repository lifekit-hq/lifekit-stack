#!/usr/bin/env bash
# deploy-project.sh <project> — deploy one compose project on the VPS, apart
# from the platform: wger, learn-mcp, memory-mcp, bugsink or reminder-bot.
#
# Run by .github/workflows/deploy-<project>.yml (one reusable workflow, five
# thin callers), so a failure here is that project's red run and never
# deploy.sh's. Per project it runs the compose label check, the project's `up`
# with the recreate helpers of scripts/lib/deploy-common.sh, then its own
# post-deploy checks:
#   wger          PowerSync through nginx, the health-page copies
#   learn-mcp     its Prometheus targets file, its platform contract check
#   memory-mcp    its Prometheus targets file
#   bugsink       the error tracker and its door; its Prometheus targets file
#   reminder-bot  its hand-built image (scripts/reminder-bot/build-image.sh)
# A project whose token is not rendered yet is skipped with a warning, so
# merging its files starts nothing. Which compose file and which repo paths
# belong to a project: scripts/lib/deployed-projects.json ("deploys").
#
# Re-runnable and idempotent. The host lock (deploy-common.sh) keeps it from
# overlapping deploy.sh or another project's deploy. Each project keeps its own
# state file, /var/lib/lifekit/deploy-state-<project>.json, so one project's
# failure never overwrites another's record (scripts/lib/deploy-state.sh).

set -euo pipefail

SELF="$(readlink -f "${BASH_SOURCE[0]}" 2>/dev/null || echo "${BASH_SOURCE[0]}")"
SCRIPT_DIR="$(dirname "${SELF}")"

PROJECT="${1:-}"
if [[ -z "${PROJECT}" ]]; then
  echo "usage: deploy-project.sh <project>   (a key of scripts/lib/deployed-projects.json \"deploys\")" >&2
  exit 2
fi
# Before the state library is sourced: it reads this at source time.
export LIFEKIT_DEPLOY_STATE="${LIFEKIT_DEPLOY_STATE:-${LIFEKIT_STATE_DIR_HOST:-/var/lib/lifekit}/deploy-state-${PROJECT}.json}"

# shellcheck source=scripts/lib/deploy-common.sh
source "${SCRIPT_DIR}/lib/deploy-common.sh"
# shellcheck source=scripts/lib/deploy-state.sh
source "${SCRIPT_DIR}/lib/deploy-state.sh"
# The env file the project's compose calls read (deploy-common.sh): each
# project's is named after it.
PROJECT_ENV_FILE="$(env_file_of "${PROJECT}")"

DEPLOY_COMPLETE=0
DEPLOY_ASSERTIONS_REPORTED=0

on_exit() {
  local code=$?
  if [[ "${DEPLOY_COMPLETE}" != "1" ]]; then
    printf '\n\033[1;31m✗ DEPLOY OF %s FAILED (exit %s) during: %s\033[0m\n' "${PROJECT}" "${code}" "${CURRENT_STEP}" >&2
    if [[ "${DEPLOY_ASSERTIONS_REPORTED}" != "1" ]]; then
      printf '\033[1;31m  Every step after that one did NOT run.\033[0m\n' >&2
      deploy_state_write failed "" "died during: ${CURRENT_STEP}"
    fi
    printf '\033[1;31m  Fix the failure and re-run deploy-project.sh %s — it is idempotent.\033[0m\n' "${PROJECT}" >&2
  fi
  if [[ -n "${DEPLOY_DOCKER_CONFIG:-}" ]]; then rm -rf "${DEPLOY_DOCKER_CONFIG}"; fi
}
trap on_exit EXIT

env_has() {
  grep -qE "^[[:space:]]*$1=[\"']?[^\"'[:space:]]" "${PROJECT_ENV_FILE}"
}

# After a project's `up` succeeded: the log-opts recreate, then the recreate of
# a service whose declared config file changed.
after_up() {
  recreate_predating_log_opts "$1" "$2"
  recreate_on_config_change "$1" "$2"
}

# ─── wger ───────────────────────────────────────────────────────────────────
# wger + nginx + Postgres + Redis + the PowerSync sync service (compose/wger/,
# docs/runbook.md "Workout manager (wger)"). Skipped with a warning until
# WGER_SECRET_KEY and WGER_DB_PASSWORD are rendered into the env file.
# Publishing it on the tailnet (`tailscale serve`), the exercise sync and the
# owner's account are operator steps in the runbook; the deploy never runs them.
project_check_wger() {
  wger_compose config --format json \
    | python3 "${REPO_DIR}/scripts/platform-contract.py" --static -
  # Pinned images, persistent database and media, loopback-only ports; and, once
  # wger is meant to be up (its signing key is rendered), its secrets all set
  # (the JWT pair and the PowerSync storage password among them).
  local args=()
  if env_has WGER_SECRET_KEY; then args=(--require-secrets); fi
  wger_compose config --format json | python3 "${REPO_DIR}/scripts/check-wger-compose.py" "${args[@]}" -
}
project_networks_wger() { wger_gateway_network_ensure; }
project_up_wger() {
  if ! env_has WGER_SECRET_KEY || ! env_has WGER_DB_PASSWORD; then
    warn "wger: WGER_SECRET_KEY / WGER_DB_PASSWORD are not both in ${PROJECT_ENV_FILE}; project ${WGER_PROJECT} not brought up (docs/runbook.md \"Workout manager (wger)\")"
    return 0
  fi
  WGER_SITE_URL="$(wger_site_url)"
  if [[ -z "${WGER_SITE_URL}" ]]; then
    fail_later "wger: site URL undecidable (no tailnet name, WGER_SITE_URL unset); project ${WGER_PROJECT} not brought up"
    return 0
  fi
  export WGER_SITE_URL
  echo "wger: site ${WGER_SITE_URL}"
  if wger_compose up -d --wait --wait-timeout 420; then
    after_up "${WGER_PROJECT}" wger_compose
  else
    fail_later "wger: project ${WGER_PROJECT} did not come up healthy (wger_compose ps / logs web)"
  fi
  # The phone app's sync service, through nginx's /ps/ proxy: live, ready
  # (replicating from Postgres), and wger serving the key it verifies tokens
  # with. Readiness lags `up` on a first start, hence the wait.
  python3 "${REPO_DIR}/scripts/check-wger-powersync.py" "http://127.0.0.1:${WGER_PORT}" --wait 120 \
    || fail_later "wger: the PowerSync endpoint does not answer through nginx (docs/runbook.md \"Workout manager (wger)\", PowerSync; wger_compose logs powersync)"
}
# scripts/check-health-declarations.sh compares each copy scripts/health/
# manifest.yaml declares (the wger plan and routine) with the block on the vault
# health page. It prints field names and the fix, never a value: this log is
# public. A page edit triggers no deploy, so a daily timer runs the same check
# (docs/runbook.md, "Health declarations check").
project_post_wger() {
  say "health declarations: copies of health-page values match the page"
  bash "${REPO_DIR}/scripts/check-health-declarations.sh" \
    || fail_later "health declarations: a copy does not match the block on the vault health page (lines above); run the printed fix, or correct the block per docs/runbook.md \"Health declarations check\""
}

# ─── learn-mcp ──────────────────────────────────────────────────────────────
# The study coach's claude.ai connector (compose/learn-mcp/, docs/runbook.md
# "learn-mcp (the study coach's connector)"). Skipped with a warning until
# LEARN_MCP_TOKEN is rendered into the env file. While it is skipped its
# Prometheus targets file is removed (a target for an absent service would fire
# target-down); once it is up the file is rendered, and file_sd picks it up
# without a reload. Generating the token and publishing the Funnel path are
# operator steps in the runbook; the deploy never runs them.
project_check_learn_mcp() {
  learn_mcp_compose config --format json \
    | python3 "${REPO_DIR}/scripts/platform-contract.py" --static -
}
# The networks, and the learning page's directory it binds read-write: compose
# would create it empty and root-owned in the vault (learning_dir_ensure).
project_networks_learn_mcp() {
  lifekit_shared_network_ensure
  learning_dir_ensure
}
project_up_learn_mcp() {
  if ! env_has LEARN_MCP_TOKEN; then
    warn "learn-mcp: LEARN_MCP_TOKEN is not in ${PROJECT_ENV_FILE}; project ${LEARN_MCP_PROJECT} not brought up (docs/runbook.md \"learn-mcp (the study coach's connector)\")"
    rm -f "${LEARN_MCP_TARGETS_FILE}"
  elif learn_mcp_compose up -d --build --wait --wait-timeout 120; then
    after_up "${LEARN_MCP_PROJECT}" learn_mcp_compose
    printf '[{"targets": ["learn-mcp:8099"]}]\n' >"${LEARN_MCP_TARGETS_FILE}"
    chmod 644 "${LEARN_MCP_TARGETS_FILE}"
    LEARN_MCP_UP=1
  else
    rm -f "${LEARN_MCP_TARGETS_FILE}"
    fail_later "learn-mcp: project ${LEARN_MCP_PROJECT} did not come up healthy (learn_mcp_compose ps / logs learn-mcp)"
  fi
}
# Prometheus reads the targets file every 30s (prometheus.yml, refresh_interval)
# and the `scraped` item needs a scrape after that, so a run that has just
# written the file waits one refresh and a scrape before the one retry.
project_post_learn_mcp() {
  [[ "${LEARN_MCP_UP:-0}" == 1 ]] || return 0
  say "platform contract: running containers of ${LEARN_MCP_PROJECT}"
  python3 "${REPO_DIR}/scripts/platform-contract.py" --project "${LEARN_MCP_PROJECT}" --enforce "${LEARN_MCP_PROJECT}" \
    || {
      echo "platform contract: retrying once after Prometheus' targets refresh"
      sleep "${LIFEKIT_CONTRACT_RETRY_SECONDS:-45}"
      python3 "${REPO_DIR}/scripts/platform-contract.py" --project "${LEARN_MCP_PROJECT}" --enforce "${LEARN_MCP_PROJECT}"
    } \
    || fail_later "platform contract: ${LEARN_MCP_PROJECT} containers fail it (table above)"
}

# ─── memory-mcp ─────────────────────────────────────────────────────────────
# The chat apps' one door into Infinitary (compose/memory-mcp/, docs/runbook.md
# "memory-mcp (the chat apps' connector)"). Skipped with a warning until
# MEMORY_MCP_TOKEN is rendered into the env file and the connector's relay key
# is installed (scripts/mcp-relay/install-mcp-relay.sh --check). Its Prometheus
# targets file follows the project, as learn-mcp's. Generating the token,
# installing the key and publishing the Funnel path are operator steps in the
# runbook.
project_check_memory_mcp() {
  memory_mcp_compose config --format json \
    | python3 "${REPO_DIR}/scripts/platform-contract.py" --static -
}
project_networks_memory_mcp() { lifekit_shared_network_ensure; }
project_up_memory_mcp() {
  if ! env_has MEMORY_MCP_TOKEN; then
    warn "memory-mcp: MEMORY_MCP_TOKEN is not in ${PROJECT_ENV_FILE}; project ${MEMORY_MCP_PROJECT} not brought up (docs/runbook.md \"memory-mcp (the chat apps' connector)\")"
    rm -f "${MEMORY_MCP_TARGETS_FILE}"
  elif ! bash "${REPO_DIR}/scripts/mcp-relay/install-mcp-relay.sh" --check; then
    warn "memory-mcp: its relay key is not installed; project ${MEMORY_MCP_PROJECT} not brought up (as root: sudo ADMIN_USER=<admin account> bash /srv/lifekit-stack/scripts/mcp-relay/install-mcp-relay.sh)"
    rm -f "${MEMORY_MCP_TARGETS_FILE}"
  elif memory_mcp_compose up -d --build --wait --wait-timeout 120; then
    after_up "${MEMORY_MCP_PROJECT}" memory_mcp_compose
    printf '[{"targets": ["memory-mcp:8098"]}]\n' >"${MEMORY_MCP_TARGETS_FILE}"
    chmod 644 "${MEMORY_MCP_TARGETS_FILE}"
  else
    rm -f "${MEMORY_MCP_TARGETS_FILE}"
    fail_later "memory-mcp: project ${MEMORY_MCP_PROJECT} did not come up healthy (memory_mcp_compose ps / logs memory-mcp)"
  fi
}
project_post_memory_mcp() { :; }

# ─── bugsink ────────────────────────────────────────────────────────────────
# The error tracker (Bugsink) and its door (compose/bugsink/, docs/runbook.md
# "Error tracker and its door"). Skipped with a warning until BUGSINK_SECRET_KEY
# and BUGSINK_CREATE_SUPERUSER are rendered into the env file and the door's
# relay key is installed (scripts/errors-relay/install-errors-relay.sh --check).
# Its Prometheus targets file follows the project, as memory-mcp's. The first
# account, the Bugsink projects, their DSNs, the relay key and Tailscale Serve
# for the ingest paths are operator steps in the runbook.
project_check_bugsink() {
  bugsink_compose config --format json \
    | python3 "${REPO_DIR}/scripts/platform-contract.py" --static -
}
# The data directory and the door's spool are made by the root installer
# (install-errors-relay.sh), which the deploy account cannot do.
project_networks_bugsink() { lifekit_shared_network_ensure; errors_hook_network_ensure; }
project_up_bugsink() {
  if ! env_has BUGSINK_SECRET_KEY || ! env_has BUGSINK_CREATE_SUPERUSER; then
    warn "bugsink: BUGSINK_SECRET_KEY / BUGSINK_CREATE_SUPERUSER are not both in ${PROJECT_ENV_FILE}; project ${BUGSINK_PROJECT} not brought up (docs/runbook.md \"Error tracker and its door\")"
    rm -f "${BUGSINK_TARGETS_FILE}"
  elif ! bash "${REPO_DIR}/scripts/errors-relay/install-errors-relay.sh" --check; then
    warn "bugsink: the door's relay key is not installed; project ${BUGSINK_PROJECT} not brought up (as root: sudo ADMIN_USER=<admin account> bash /srv/lifekit-stack/scripts/errors-relay/install-errors-relay.sh)"
    rm -f "${BUGSINK_TARGETS_FILE}"
  elif bugsink_compose up -d --build --wait --wait-timeout 180; then
    after_up "${BUGSINK_PROJECT}" bugsink_compose
    printf '[{"targets": ["error-door:8100"]}]\n' >"${BUGSINK_TARGETS_FILE}"
    chmod 644 "${BUGSINK_TARGETS_FILE}"
  else
    rm -f "${BUGSINK_TARGETS_FILE}"
    fail_later "bugsink: project ${BUGSINK_PROJECT} did not come up healthy (bugsink_compose ps / logs bugsink error-door)"
  fi
}
project_post_bugsink() { :; }

# ─── reminder-bot ───────────────────────────────────────────────────────────
# One Telegram long-polling worker (compose/reminder-bot/, docs/runbook.md
# "Reminder bot"). Its source repo is private and the deploy account cannot
# read it, so the image is built by an operator (scripts/reminder-bot/
# build-image.sh) from the commit in scripts/reminder-bot/PIN, and this only
# runs the pinned local tag; a PIN bump is what triggers this deploy. Until the
# token is rendered the project is skipped with a warning; once it is, a missing
# image or a failed `up` is this project's red run.
project_check_reminder_bot() {
  reminder_bot_compose config --format json \
    | python3 "${REPO_DIR}/scripts/platform-contract.py" --static -
}
project_networks_reminder_bot() { :; }
project_up_reminder_bot() {
  if ! env_has REMINDER_BOT_TOKEN; then
    warn "reminder-bot: REMINDER_BOT_TOKEN is not in ${PROJECT_ENV_FILE}; project ${REMINDER_BOT_PROJECT} not brought up (docs/runbook.md \"Reminder bot\")"
  elif ! bash "${REMINDER_BOT_BUILD}" --check; then
    fail_later "reminder-bot: image reminder-bot:$(bash "${REMINDER_BOT_BUILD}" --tag) is not built; project ${REMINDER_BOT_PROJECT} not brought up. As the operator account: bash scripts/reminder-bot/build-image.sh, then redeploy"
  elif ! reminder_bot_compose up -d --wait --wait-timeout 120; then
    fail_later "reminder-bot: project ${REMINDER_BOT_PROJECT} did not come up (reminder_bot_compose ps / logs reminder-bot)"
  else
    after_up "${REMINDER_BOT_PROJECT}" reminder_bot_compose
  fi
}
project_post_reminder_bot() { :; }

# Everything below is a `main` body for the reason deploy.sh's is: bash parses
# a function whole before running it, so the git reset inside cannot rewrite
# the script under a running read.
main() {
  local fn="${PROJECT//-/_}"

  cd "${REPO_DIR}"
  deploy_require_env_file "${PROJECT_ENV_FILE}"
  deploy_lock_acquire

  say "git pull"
  deploy_pull_ref --forward-only
  deploy_export_release .
  # Run the revision just pulled, as deploy.sh does.
  if [[ -z "${LIFEKIT_DEPLOY_REEXEC:-}" ]]; then
    say "re-executing deploy-project.sh at $(git rev-parse --short HEAD) (post-pull)"
    export LIFEKIT_DEPLOY_REEXEC=1
    exec bash "${SELF}" "$@"
  fi

  # The list names the project's compose file, so the helpers of deploy-common.sh
  # drive the file it declares.
  if ! declare -F "project_up_${fn}" >/dev/null; then
    echo "deploy-project.sh: no deploy steps for ${PROJECT}" >&2
    exit 2
  fi
  local compose_file
  compose_file="$(python3 "${REPO_DIR}/scripts/lib/deployed_projects.py" compose-file "${PROJECT}")"
  printf -v "${fn^^}_COMPOSE_FILE" '%s' "${REPO_DIR}/${compose_file}"

  # Every script that runs an `up` against a shared network creates it first.
  "project_networks_${fn}"

  say "compose label check: ${PROJECT}"
  "project_check_${fn}"

  deploy_private_docker_config

  say "${PROJECT}: up"
  "project_up_${fn}"
  "project_post_${fn}"

  say "container status: ${PROJECT}"
  "${fn}_compose" ps

  if ((${#DEPLOY_FAILURES[@]})); then
    say "post-deploy assertions failed"
    printf '  - %s\n' "${DEPLOY_FAILURES[@]}" >&2
    DEPLOY_ASSERTIONS_REPORTED=1
    deploy_state_write failed "" "${DEPLOY_FAILURES[@]}"
    exit 1
  fi
  DEPLOY_COMPLETE=1
  deploy_state_write ok ""
  say "✓ ${PROJECT} deploy complete."
}

main "$@"
