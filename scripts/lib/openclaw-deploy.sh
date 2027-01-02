# shellcheck shell=bash
# scripts/lib/openclaw-deploy.sh - the body of scripts/deploy-openclaw.sh when
# it runs as the OpenClaw deploy: the seven phases in order, around the checks
# that used to sit in deploy.sh, and the phases' wait for a gateway that has
# just started (openclaw_await_gateway_started). Sourced by deploy-openclaw.sh,
# which defines the phases; sourcing only defines.
#
# The checks (declarations, persona, vault pages, relay key, contract) always
# run, so drift shows within one merge. The phases run only when the gate
# (scripts/lib/openclaw-paths.sh) says an OpenClaw path changed since
# refs/lifekit/last-deployed, which only this deploy advances, and only when
# every step and check passed.

# shellcheck source=scripts/lib/openclaw-gateway.sh
source "$(dirname "${BASH_SOURCE[0]}")/openclaw-gateway.sh"

DEPLOY_COMPLETE=0
DEPLOY_ASSERTIONS_REPORTED=0

openclaw_deploy_on_exit() {
  local code=$?
  if [[ "${DEPLOY_COMPLETE}" != "1" ]]; then
    printf '\n\033[1;31m✗ DEPLOY OF OPENCLAW FAILED (exit %s) during: %s\033[0m\n' "${code}" "${CURRENT_STEP}" >&2
    if [[ "${DEPLOY_ASSERTIONS_REPORTED}" != "1" ]]; then
      printf '\033[1;31m  Every step after that one did NOT run.\033[0m\n' >&2
      deploy_state_write failed "" "died during: ${CURRENT_STEP}"
    fi
    printf '\033[1;31m  Fix the failure and re-run deploy-openclaw.sh - it is idempotent.\033[0m\n' >&2
  fi
  if [[ -n "${DEPLOY_DOCKER_CONFIG:-}" ]]; then rm -rf "${DEPLOY_DOCKER_CONFIG}"; fi
}

# One call per phase at its point in the sequence; a gated-off phase is a no-op.
openclaw_phase() {
  if [[ "${OPENCLAW_GATE_RUN}" == "1" ]]; then "openclaw_phase_$1"; fi
}

# Every compose service declares how it meets the platform contract in
# lifekit.contract.* labels; one with a missing or inconsistent declaration
# never reaches `up` (docs/platform-contract.md). `--profile '*'` only widens
# the render; the `up` names no profile.
openclaw_check_contract_declared() {
  say "platform contract: declarations of ${OPENCLAW_PROJECT}"
  openclaw_compose --profile '*' config --format json \
    | python3 "${REPO_DIR}/scripts/platform-contract.py" --static -
}

# After the smoke turns on purpose: they are real traffic, so the gateway has
# logged traced work.
openclaw_check_contract_running() {
  say "platform contract: running containers of ${OPENCLAW_PROJECT}"
  python3 "${REPO_DIR}/scripts/platform-contract.py" --project "${OPENCLAW_PROJECT}" --enforce "${OPENCLAW_PROJECT}" \
    || fail_later "platform contract: ${OPENCLAW_PROJECT} containers fail it (table above)"
}

# scripts/ledger-persona/ledger-persona.py composes the finance agent's
# AGENTS.md from the finance-sentry commit in scripts/ledger-persona/PIN.
# `install` is idempotent, so a PIN bump or a hand edit is corrected without an
# operator step; a failed install (fetch, pin, oversize or workspace error)
# fails the deploy. `check` then verifies it: exit 1 can only be a retired
# big-picture copy in host-state files (the deploy does not own those), so it
# prints in red and never fails the deploy; exit 2 (could not run) fails it.
openclaw_check_ledger_persona() {
  local persona="${REPO_DIR}/scripts/ledger-persona/ledger-persona.py" status=0
  say "ledger persona: install, then check"
  if python3 "${persona}" install; then
    python3 "${persona}" check || status=$?
    case "${status}" in
      0) ;;
      1) printf '\033[1;31m✗ ledger persona: installed, but the check still reports drift or a retired big-picture copy (lines above); clear the stale files per docs/runbook.md "Ledger persona from finance-sentry"\033[0m\n' >&2 ;;
      *) fail_later "ledger persona: the check could not run (exit ${status}, output above)" ;;
    esac
  else
    fail_later "ledger persona: install failed (output above); the live persona is not the pinned one"
  fi
}

# The installers of scripts/release-gauge/deploy-installs.txt are stamped, so a
# second run after deploy.sh's is a no-op. They run here as well because
# several converge cron rows and agent files, and the declaration checks below
# must read the result: the two deploys are separate runs in no fixed order.
openclaw_install_host_components() {
  say "host components the deploy installs (no root)"
  OPENCLAW_CONFIG_DIR="${OPENCLAW_CONFIG_DIR}" ENV_FILE="${OPENCLAW_ENV_FILE}" \
    bash "${REPO_DIR}/scripts/release-gauge/deploy-install.sh" "${REPO_DIR}" \
    || warn "host components: not every no-root installer ran clean (output above)"
}

# A merged change to a cron row goes live here: apply converges only the rows
# whose declaration (or a file it reads) changed since the last green deploy,
# so a row the owner edited by hand and the repo did not touch is left alone
# and still shows as drift in the check below. It runs gate or not: a
# scripts/cron change is no OpenClaw path. With no recorded deploy nothing is
# applied; the check then reports what differs.
openclaw_apply_changed_cron_rows() {
  local base
  base="$(git rev-parse --verify -q "${OPENCLAW_LAST_DEPLOYED_REF}^{commit}")" \
    || { warn "cron rows: no record of a previous deploy, none applied (the check below reports drift)"; return 0; }
  say "cron rows: apply those changed since ${base:0:7}"
  ENV_FILE="${OPENCLAW_ENV_FILE}" OPENCLAW_CONFIG_DIR="${OPENCLAW_CONFIG_DIR}" \
    python3 "${REPO_DIR}/scripts/cron/reconcile.py" apply --since "${base}" \
    || fail_later "cron rows: applying the changed rows failed (output above); see docs/runbook.md \"Cron declarations check\""
}

# Each check is read-only and runs on every deploy, gate or not: a live row, an
# allowlist or an agent entry can change by hand without a repo change.
openclaw_check_declarations() {
  say "cron declarations: declared jobs match live"
  ENV_FILE="${OPENCLAW_ENV_FILE}" OPENCLAW_CONFIG_DIR="${OPENCLAW_CONFIG_DIR}" \
    bash "${REPO_DIR}/scripts/check-cron-declarations.sh" \
    || fail_later "cron declarations: a cron row does not match scripts/cron/manifest.yaml (table above); run python3 scripts/cron/reconcile.py apply or fix the manifest per docs/runbook.md \"Cron declarations check\""

  say "skill declarations: declared skills match live"
  OPENCLAW_CONFIG_DIR="${OPENCLAW_CONFIG_DIR}" \
    bash "${REPO_DIR}/scripts/check-skill-declarations.sh" \
    || fail_later "skill declarations: a skill does not match scripts/skills/manifest.yaml (table above); run bash scripts/ensure-skills.sh, apply the printed allowlist patch, or fix the manifest per docs/runbook.md \"Skill declarations check\""

  say "agent declarations: declared agents match live"
  OPENCLAW_CONFIG_DIR="${OPENCLAW_CONFIG_DIR}" \
    bash "${REPO_DIR}/scripts/check-agent-declarations.sh" \
    || fail_later "agent declarations: an agent does not match scripts/agents/manifest.yaml (table above); run bash scripts/ensure-agents.sh, re-apply the agent's defaults/agents/<id>/agent.json, undo a live tools.allow edit or refresh scripts/agent-canary/global-tools.json once the canaries pass (a global-tools line), or fix the manifest per docs/runbook.md \"Agent declarations check\""
}

# Kit's vault pages: a stale page goes red; a check that could not run (no
# gateway, no vault) only warns. It prints page names, never text: this log is
# public. The path, timer and service that keep the copies current between
# deploys are a root step (docs/runbook.md "Kit's vault pages").
openclaw_check_vault_pages() {
  local status=0
  say "Kit's vault pages: Kit sees each page's current text"
  bash "${REPO_DIR}/scripts/vault-pages/vault-pages.sh" run || status=$?
  case "${status}" in
    0) ;;
    2) warn "Kit's vault pages: Kit's view was not checked (lines above)" ;;
    *) fail_later "Kit's vault pages: Kit does not see a vault page's current text (lines above); see docs/runbook.md \"Kit's vault pages\"" ;;
  esac
  bash "${REPO_DIR}/scripts/vault-pages/install-vault-pages.sh" --check \
    || printf "\033[1;31m✗ Kit's vault pages: the box has not converged on the repository units, so a saved page reaches Kit only at the next deploy; apply them with the root step in docs/runbook.md \"Kit's vault pages\"\033[0m\n" >&2
}

# AGENTS.md and SOUL.md hold rules only. Prints file, line and kind, never the
# match: this log is public.
openclaw_check_persona_layers() {
  say "persona layers: AGENTS.md and SOUL.md hold rules only"
  python3 "${REPO_DIR}/scripts/check-persona-layers.py" \
    || fail_later "persona layers: a workspace AGENTS.md or SOUL.md is not rules-only (lines above); move the fact to the vault, per docs/runbook.md \"Persona layer check\""
}

# The gateway mounts ${LIFEKIT_SECRETS_DIR}/oc-relay: its key for kit-relay's
# `openclaw` sender. The deploy cannot create it (no sudo; the line goes into
# the admin account's authorized_keys), so Docker leaves the directory empty
# (issue 813) and this goes red with the one root step it names.
openclaw_check_relay_key() {
  say "gateway relay key: ssh_config in place"
  bash "${REPO_DIR}/scripts/oc-relay/install-oc-relay.sh" --check \
    || fail_later "gateway relay: the gateway cannot reach kit-relay (no ssh_config, key or pinned host key, lines above); as root: sudo ADMIN_USER=<admin account> bash /srv/lifekit-stack/scripts/oc-relay/install-oc-relay.sh (docs/runbook.md \"openclaw sender\")"
}

# Everything below is a `main` body for the reason deploy.sh's is: bash parses
# a function whole before running it, so the git reset inside cannot rewrite
# the script under a running read. $1 is the path of the script to re-exec.
openclaw_deploy_main() {
  local self="$1"
  # shellcheck disable=SC2034  # read by deploy_state_write
  DEPLOY_STATE_FILE="${LIFEKIT_DEPLOY_STATE:-${LIFEKIT_STATE_DIR_HOST:-/var/lib/lifekit}/deploy-state-openclaw.json}"
  trap openclaw_deploy_on_exit EXIT

  cd "${REPO_DIR}" || exit 1
  deploy_require_env_file "${OPENCLAW_ENV_FILE}" "${PLATFORM_ENV_FILE}"
  deploy_lock_acquire

  say "git pull"
  # The workflows of the platform and of each project are not ordered against
  # each other, so never move the checkout back to an older commit.
  deploy_pull_ref --forward-only
  if [[ -z "${LIFEKIT_DEPLOY_REEXEC:-}" ]]; then
    say "re-executing deploy-openclaw.sh at $(git rev-parse --short HEAD) (post-pull)"
    export LIFEKIT_DEPLOY_REEXEC=1
    exec bash "${self}"
  fi

  # Decided after the re-exec, so the path list is the one being deployed.
  openclaw_gate_decide
  if [[ "${OPENCLAW_GATE_RUN}" == "1" ]]; then
    say "OpenClaw phases: RUN (${OPENCLAW_GATE_REASON})"
  else
    say "OpenClaw phases: SKIPPED (${OPENCLAW_GATE_REASON}); the gateway is left untouched"
  fi

  # The seams the gateway declares external, before `prepare`'s onboard `run`
  # and the `up`. wger-gateway is shared with deploy-project.sh wger.
  lifekit_shared_network_ensure
  openclaw_ingress_network_ensure
  wger_gateway_network_ensure
  learning_dir_ensure
  # One file copy and one page sync, so every run makes them, gated or not.
  watch_list_install
  needs_you_workflow_install
  vault_pages_sync
  openclaw_phase prepare
  openclaw_phase modules

  say "lifekit Claude Code home (vault harness)"
  bash "${REPO_DIR}/scripts/claude-home/install-claude-home.sh" \
    || warn "claude home: install-claude-home.sh failed (lines above)"
  say "OpenClaw workspace memory files (vault pointer and profile)"
  bash "${REPO_DIR}/scripts/workspace-pointers/install-workspace-pointers.sh" \
    || warn "workspace pointers: install-workspace-pointers.sh failed (lines above)"
  # The folder is mounted into the gateway, so it exists before `up`; a failed
  # install leaves agents without the shared blocks and the plugin not fail-closed.
  say "OpenClaw shared persona blocks (Agent Guidance files)"
  bash "${REPO_DIR}/scripts/ensure-agent-guidance.sh" \
    || fail_later "agent guidance: ensure-agent-guidance.sh failed (lines above)"

  openclaw_check_contract_declared
  deploy_private_docker_config
  openclaw_phase build
  openclaw_phase up
  openclaw_phase configure
  openclaw_phase post_up

  say "container status: ${OPENCLAW_PROJECT}"
  openclaw_compose ps
  openclaw_phase smoke

  openclaw_check_contract_running
  openclaw_check_ledger_persona
  openclaw_install_host_components
  openclaw_apply_changed_cron_rows
  openclaw_check_declarations
  openclaw_check_vault_pages
  openclaw_check_persona_layers
  openclaw_check_relay_key

  if ((${#DEPLOY_FAILURES[@]})); then
    say "post-deploy assertions failed"
    printf '  - %s\n' "${DEPLOY_FAILURES[@]}" >&2
    DEPLOY_ASSERTIONS_REPORTED=1
    deploy_state_write failed "" "${DEPLOY_FAILURES[@]}"
    exit 1
  fi

  DEPLOY_COMPLETE=1
  # The next gate diffs from here, so a failed or superseded run never hides
  # its OpenClaw change. A run that skipped the phases records it as well: the
  # checks passed on this commit.
  git update-ref "${OPENCLAW_LAST_DEPLOYED_REF}" HEAD \
    || warn "could not record ${OPENCLAW_LAST_DEPLOYED_REF}; the next deploy runs the OpenClaw phases"
  deploy_state_write ok ""
  say "✓ OpenClaw deploy complete."
}

# Polls a gateway probe (a node one-liner of lib/openclaw-gateway.sh, run in the
# gateway container) every 2s until it exits 0: returns 0 then, 1 when `seconds`
# pass or the gateway is not running. The try count bounds it too, so a stubbed
# sleep cannot spin a test for the whole deadline.
openclaw_poll_gateway_probe() {
  local probe="$1" seconds="$2" i deadline=$((SECONDS + $2))
  openclaw_gateway_running || return 1
  for ((i = 0; i < seconds / 2; i++)); do
    if openclaw_compose exec -T openclaw-gateway node -e "${probe}" >/dev/null 2>&1; then
      return 0
    fi
    if ((SECONDS >= deadline)); then return 1; fi
    sleep 2
  done
  return 1
}

# Sets GATEWAY_STARTED to 1 once the running gateway has finished starting
# (OPENCLAW_STARTUPZ_PROBE, lib/openclaw-gateway.sh, polled for up to 120s),
# else to 0, as for a gateway that is not running. A compose recreate returns
# long before the gateway has started, and every CLI call that touches live
# state needs a started gateway: the platform config apply right after the
# OpenClaw 2026.11.9 -> 2026.12.2 bump's restart was refused ("Cannot admit
# config patch ... The state owner has no Gateway listener", deploy of PR 867),
# and the PR 231 deploy hit ECONNREFUSED 4s after a recreate. A listener is not
# enough: on the deploy of 042a669 (OpenClaw 2026.12.14), a `secrets reload`
# sent 5s after /healthz answered was "superseded by a newer config write" of
# the gateway's own startup, 14s before it logged ready.
# shellcheck disable=SC2034  # GATEWAY_STARTED is read by deploy-openclaw.sh
openclaw_await_gateway_started() {
  GATEWAY_STARTED=0
  openclaw_gateway_running || return 0
  say "waiting for the gateway to finish starting (up to 120s)"
  if openclaw_poll_gateway_probe "${OPENCLAW_STARTUPZ_PROBE}" 120; then GATEWAY_STARTED=1; fi
}
