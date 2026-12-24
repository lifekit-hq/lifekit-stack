#!/usr/bin/env bash
# deploy.sh — run on the VPS, after bootstrap-vps.sh has set up the host.
#
# Pulls the latest template, rebuilds containers, runs OpenClaw's health checks.
#
# Prerequisites on the VPS:
#   /srv/lifekit-stack/                  ← cloned by bootstrap-vps.sh
#   /srv/lifekit-secrets/stack.env       ← rendered by scripts/secrets/render-stack-env.sh
#                                          from secrets/lifekit.env.sops (see .env.example
#                                          for what belongs in the master boundary)
#   /srv/openclaw/workspace/skills/      ← rsync'd from your laptop's ~/.openclaw/workspace/skills/
#   /srv/memory/                           ← rsync'd from your laptop's ~/memory/
#   /home/lifekit/.claude/, .claude.json ← bind-mount sources for the gateway's Claude CLI home
#                                          (session files only; Anthropic auth is the
#                                          CLAUDE_OAUTH_TOKEN SecretRef, docs/secrets-runbook.md)
#
# Re-runnable. Idempotent. Restarts only the services with changed images/config.

set -euo pipefail

# Resolved before anything below can change this file on disk (see the
# re-exec block after "git pull").
SELF="$(readlink -f "${BASH_SOURCE[0]}" 2>/dev/null || echo "${BASH_SOURCE[0]}")"

# Config defaults and the say / warn / fail_later helpers live in
# scripts/lib/deploy-common.sh, shared with scripts/deploy-openclaw.sh, whose
# OpenClaw phases are functions this script calls between its own. Both are
# sourced here, before `main` runs, so - like `main` itself - they are parsed
# into memory before the git pull below can rewrite them on disk.
SCRIPT_DIR="$(dirname "${SELF}")"
# shellcheck source=scripts/lib/deploy-common.sh
source "${SCRIPT_DIR}/lib/deploy-common.sh"
# shellcheck source=scripts/deploy-openclaw.sh
source "${SCRIPT_DIR}/deploy-openclaw.sh"
# shellcheck source=scripts/lib/openclaw-paths.sh
source "${SCRIPT_DIR}/lib/openclaw-paths.sh"
# shellcheck source=scripts/lib/deploy-state.sh
source "${SCRIPT_DIR}/lib/deploy-state.sh"

DEPLOY_COMPLETE=0
# Set once every step has run and only the queued assertions (fail_later) are
# left to report: the exit trap then says so instead of "every step after that
# one did NOT run", which is false there (issue 844).
DEPLOY_ASSERTIONS_REPORTED=0

# A deploy that dies mid-script must announce it — `set -e` otherwise skips
# every later step with nothing but a log tail to show for it (2026-07-11: a
# compose name conflict aborted the up step; the stack LOOKED deployed while
# three steps never ran). #94
on_exit() {
  local code=$?
  if [[ "${DEPLOY_COMPLETE}" != "1" ]]; then
    printf '\n\033[1;31m✗ DEPLOY FAILED (exit %s) during: %s\033[0m\n' "${code}" "${CURRENT_STEP}" >&2
    if [[ "${DEPLOY_ASSERTIONS_REPORTED}" == "1" ]]; then
      printf '\033[1;31m  Every step ran; the post-deploy assertions listed above failed.\033[0m\n' >&2
    else
      printf '\033[1;31m  Every step after that one did NOT run.\033[0m\n' >&2
      deploy_state_write failed "" "died during: ${CURRENT_STEP}"
    fi
    printf '\033[1;31m  Fix the failure and re-run deploy.sh — it is idempotent.\033[0m\n' >&2
  fi
  if [[ -n "${DEPLOY_DOCKER_CONFIG:-}" ]]; then rm -rf "${DEPLOY_DOCKER_CONFIG}"; fi
  if [[ -n "${INSTALLED_STEPS:-}" ]]; then rm -f "${INSTALLED_STEPS}"; fi
}
trap on_exit EXIT

# Everything that follows is a `main` body: bash must fully parse a function
# definition (matching the closing brace) before it runs any of it, so the
# whole thing — including the git pull below and the re-exec right after it —
# is already in memory as parsed commands before that pull can touch this
# file's bytes on disk. Without this wrapper, a top-level script keeps
# reading itself line-by-line straight off disk as it executes, and a
# `git reset --hard` partway through corrupts whatever runs after it (see the
# re-exec comment below for the incident this fixes).
main() {

cd "${REPO_DIR}"

# ─── Sanity ──────────────────────────────────────────────────────────────────

deploy_require_env_file

# ─── Pull latest ─────────────────────────────────────────────────────────────
#
# fetch + hard-reset is race-proof and branch-agnostic. A bare `git pull
# --ff-only` aborts when the local branch has diverged (e.g. VPS is on
# feat/goalclaw-service while origin/main moved on).
#
# DEPLOY_REF pins the reset target to the commit that triggered the deploy
# (CI passes $GITHUB_SHA) rather than "whatever origin/main is right now" —
# with several deploys queued on the same concurrency group, main can move
# again before an earlier queued run starts, which used to attribute that
# run's changes to the wrong merge (#147). Left unset, it's a self-update to
# the remote's default branch, for running this directly on the VPS.

say "git pull"
STACK_DEFAULT="$(git remote show origin | sed -n 's/.*HEAD branch: //p' | head -1)"
STACK_DEFAULT="${STACK_DEFAULT:-main}"
git fetch -q origin "${STACK_DEFAULT}"
git reset -q --hard "${DEPLOY_REF:-origin/${STACK_DEFAULT}}"

# The `main` wrapper above stops THIS run from corrupting on the hard-reset,
# but it was still parsed from whatever revision was on disk when the caller
# invoked `bash scripts/deploy.sh` — on merge run 35142022831 for #162, that
# was the pre-merge revision, so the rest of this run would silently execute
# stale deploy logic (old smoke block, old fixes) even though the repo is now
# at the merge commit. Re-exec a fresh `bash` on the just-pulled file so the
# actual deploy logic that runs is always the revision this pull just landed.
# Guarded by an env marker so this fires once even though the second pass
# repeats the pull (a no-op — it's already at the target ref).
if [[ -z "${LIFEKIT_DEPLOY_REEXEC:-}" ]]; then
  say "re-executing deploy.sh at $(git rev-parse --short HEAD) (post-pull, run the revision just pulled)"
  export LIFEKIT_DEPLOY_REEXEC=1
  exec bash "${SELF}" "$@"
fi

# ─── OpenClaw gate: run the OpenClaw phases, or leave the gateway alone ──────
#
# scripts/lib/openclaw-paths.sh. CI sets LIFEKIT_DEPLOY_OPENCLAW=auto on a push
# to main, so a platform-only merge skips every openclaw_phase_* call below
# (no doctor, no smoke turns, no gateway build, no `up` of the openclaw
# project). Decided here, after the re-exec, so the path list is
# the one in the revision being deployed.
openclaw_gate_decide
learning_dir_ensure
if [[ "${OPENCLAW_GATE_RUN}" == "1" ]]; then
  say "OpenClaw phases: RUN (${OPENCLAW_GATE_REASON})"
else
  say "OpenClaw phases: SKIPPED (${OPENCLAW_GATE_REASON}); the gateway is left untouched"
fi

# One call per phase at its point in the sequence; a skipped phase is a no-op.
openclaw_phase() {
  if [[ "${OPENCLAW_GATE_RUN}" == "1" ]]; then "openclaw_phase_$1"; fi
}

# ─── OpenClaw: claw state, memory-audit sync, onboard, trustedProxies ────────
#
# scripts/deploy-openclaw.sh, phase `prepare`. Placed BEFORE the compose step
# on purpose so memory-audit script drift heals even on a deploy that fails
# later.
#
# lifekit-shared is the cross-project seam most projects declare external,
# the gateway among them, so it exists before `prepare`'s onboard `run`.
lifekit_shared_network_ensure
# openclaw-ingress joins the edge's Traefik to the gateway (and nothing else).
# The gateway and the edge both declare it external, and `prepare` already
# runs the gateway image, so it is created first, on every deploy, gated or not.
openclaw_ingress_network_ensure
# `wger-gateway` joins the gateway to wger's nginx (and nothing else); both projects
# declare it external, so it exists before either `up`.
wger_gateway_network_ensure
# The watch list script (lib/deploy-common.sh) is one file copy, so every deploy
# makes it, gated or not.
watch_list_install
vault_pages_sync
openclaw_phase prepare

# Grafana's frame-ancestors origin: an explicit GRAFANA_EMBED_ORIGIN wins,
# otherwise derived from the host's tailnet name + the dashboard's served
# HTTPS port (none derivable -> unset,
# embedding stays denied). Exported for compose interpolation only - the
# live env file is never written. Logic in scripts/deploy-embed-origin.sh.
say "grafana embed origin"
GRAFANA_EMBED_ORIGIN="$(ENV_FILE="${ENV_FILE}" "${REPO_DIR}/scripts/deploy-embed-origin.sh" || true)"
if [[ -n "${GRAFANA_EMBED_ORIGIN}" ]]; then
  export GRAFANA_EMBED_ORIGIN
else
  unset GRAFANA_EMBED_ORIGIN
fi

# Grafana sign-in through Logto: GRAFANA_OIDC_* decided before the platform
# `up` (scripts/deploy-grafana-oidc.sh). Incomplete settings leave sign-in
# off and the deploy red; the local admin login is never hidden unless the SSO
# button can work. Exported for compose interpolation only.
say "grafana oidc sign-in"
GRAFANA_OIDC_DECISION="$(ENV_FILE="${ENV_FILE}" "${REPO_DIR}/scripts/deploy-grafana-oidc.sh")" \
  || fail_later "grafana oidc: see the message above (docs/runbook.md \"Grafana sign-in through Logto\")"
unset GRAFANA_OIDC_ISSUER
while IFS='=' read -r _k _v; do
  case "${_k}" in
    GRAFANA_OIDC_ENABLED | GRAFANA_OIDC_ONLY | GRAFANA_OIDC_ISSUER) export "${_k}=${_v}" ;;
  esac
done <<<"${GRAFANA_OIDC_DECISION}"
echo "grafana oidc: enabled=${GRAFANA_OIDC_ENABLED:-false} only=${GRAFANA_OIDC_ONLY:-false}"

# ─── lifekit-dashboard: deployed from its own repo now (decoupling slice 2) ──
#
# The dashboard deploys from lifekit-hq/lifekit-dashboard's own deploy/
# (ghcr image + `dashboard` compose project + workflow_dispatch). This stack
# no longer clones or builds it, and the 5-minute redeploy timer is retired.

# ─── OpenClaw: modules.yaml → /srv/memory/system/ ────────────────────────────
#
# scripts/deploy-openclaw.sh, phase `modules`.
openclaw_phase modules

# Runtime-state dir — split from /srv/memory per proposal
# 2026-05-27-runtime-knowledge-split. Idempotent guard so an in-place upgrade
# (without a fresh bootstrap-vps.sh run) still ends up with the dirs the compose
# bind-mounts expect.
STATE_DIR="${LIFEKIT_STATE_DIR_HOST:-/var/lib/lifekit}"
if [ ! -d "${STATE_DIR}" ]; then
  say "creating ${STATE_DIR} (runtime-state dir, first-time upgrade)"
  sudo install -d -o "$(whoami)" -g "$(whoami)" -m 0750 \
    "${STATE_DIR}" \
    "${STATE_DIR}/tasks" \
    "${STATE_DIR}/.curator-proposed"
fi

# ─── lifekit Claude Code home ─────────────────────────────────────────────────
#
# scripts/claude-home/install-claude-home.sh merges the vault harness into this
# account's ~/.claude (the gateway's): CLAUDE_CODE_DISABLE_AUTO_MEMORY=1, the
# two SessionStart hooks, the CLAUDE.md pointer. Every other settings key is
# kept; a run with nothing to change prints nothing.
say "lifekit Claude Code home (vault harness)"
bash "${REPO_DIR}/scripts/claude-home/install-claude-home.sh" \
  || warn "claude home: install-claude-home.sh failed (lines above)"

# ─── OpenClaw workspace memory files: vault pointer and profile ──────────────
#
# scripts/workspace-pointers/install-workspace-pointers.sh rewrites MEMORY.md to
# the pointer in defaults/workspace-pointers/ (the vault is the one memory store)
# and USER.md to the text of the vault's profile page (domains/profile.md,
# frontmatter stripped). A run with nothing to change prints nothing.
say "OpenClaw workspace memory files (vault pointer and profile)"
bash "${REPO_DIR}/scripts/workspace-pointers/install-workspace-pointers.sh" \
  || warn "workspace pointers: install-workspace-pointers.sh failed (lines above)"

# ─── devclaw: deployed from its own repo now (devclaw spec 005) ─────────────
#
# devclaw is deployed from its own repo now (devclaw spec 005) — see
# devclaw/deploy/. This stack no longer clones/builds devclaw: the whole block
# that resolved DEVCLAW_SHA, rebuilt devclaw-mcp + devclaw-sandbox with
# --no-cache (to dodge the stale git-clone layer), tagged devclaw-sandbox:latest,
# and md5-verified runner.py against GitHub is gone. devclaw-mcp runs in
# devclaw's OWN compose project, and the sandbox image is pulled from ghcr by
# that project. (The ops-agent image this script used to build was retired
# on 2026-09-06; the observability stack in compose/ is the watcher now.)

# ─── Render Grafana's Telegram contact point ─────────────────────────────────
#
# Grafana's provisioning interpolation re-types an all-digit env value as a
# JSON number, and the telegram integration then refuses to start ("cannot
# unmarshal number into Go struct field Config.chatid of type string",
# verified on 11.2.0 — quoting it in the YAML does not help). So the chat id
# is substituted HERE instead of read from the container environment, which
# also keeps the owner's chat id out of git (docs/PRIVATE.md, #132): the
# repo carries only the .tmpl, the rendered .yml is gitignored.
#
# Fails the deploy when the id is missing. A Grafana with no contact point
# starts happily and drops every alert on the floor — the one failure mode
# this whole stack exists to prevent.

say "rendering Grafana contact point"
ALERT_DIR="${REPO_DIR}/compose/observability/grafana/provisioning/alerting"
CHAT_ID="$(sed -nE 's/^[[:space:]]*(DEVCLAW_CHAT|LIFEKIT_TELEGRAM_CHAT)=["'"'"']?([0-9-]+)["'"'"']?[[:space:]]*$/\2/p' \
  "${ENV_FILE}" | head -1)"
if [[ -z "${CHAT_ID}" ]]; then
  echo "No DEVCLAW_CHAT or LIFEKIT_TELEGRAM_CHAT in ${ENV_FILE}." >&2
  echo "Grafana's alerts would go nowhere. Set one and re-run." >&2
  exit 1
fi
sed "s/__TELEGRAM_CHAT_ID__/${CHAT_ID}/" \
  "${ALERT_DIR}/contact-points.yml.tmpl" > "${ALERT_DIR}/contact-points.yml"

# Optional external dead-man heartbeat (docs/runbook.md "External heartbeat").
# Unset = disabled: deploy continues and the watchdog rule is deleted.
HEARTBEAT_URL="$(sed -nE 's/^[[:space:]]*LIFEKIT_EXTERNAL_HEARTBEAT_URL=["'"'"']?([^"'"'"'[:space:]]+)["'"'"']?[[:space:]]*$/\1/p' \
  "${ENV_FILE}" | head -1)"
bash "${REPO_DIR}/scripts/render-heartbeat.sh" "${ALERT_DIR}" "${HEARTBEAT_URL}"
if [[ -n "${HEARTBEAT_URL}" ]]; then say "external heartbeat: enabled"; else say "external heartbeat: disabled (LIFEKIT_EXTERNAL_HEARTBEAT_URL unset)"; fi

# container-exporter reads the docker socket as nobody + the docker group; the
# group id differs per box, so take it from the socket itself unless the env
# file pins DOCKER_GID.
if [[ -z "${DOCKER_GID:-}" ]] && ! grep -qE '^[[:space:]]*DOCKER_GID=' "${ENV_FILE}"; then
  DOCKER_GID="$(stat -c %g /var/run/docker.sock)"
  export DOCKER_GID
fi

# ─── Platform contract: declarations (pre-up gate) ───────────────────────────
#
# Guardrail 1 (2026-09-16): every product meets the platform contract -
# health + readiness, metrics that reach Prometheus, JSON logs with a trace
# id, OTLP traces, behind the edge, owns its topics. No waivers. Each service
# declares how it meets it in lifekit.contract.* labels; a service with a
# missing or inconsistent declaration never reaches `up`. The running
# containers are checked after the smoke turns below. docs/platform-contract.md
say "platform contract: declarations"
# --profile '*' only widens this render so profile-gated services (people-serve)
# get their declaration checked; the `up` below names no profile and starts none.
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" --profile '*' config --format json \
  | python3 "${REPO_DIR}/scripts/platform-contract.py" --static -
openclaw_compose --profile '*' config --format json \
  | python3 "${REPO_DIR}/scripts/platform-contract.py" --static -
identity_compose config --format json \
  | python3 "${REPO_DIR}/scripts/platform-contract.py" --static -
edge_compose config --format json \
  | python3 "${REPO_DIR}/scripts/platform-contract.py" --static -
reminder_bot_compose config --format json \
  | python3 "${REPO_DIR}/scripts/platform-contract.py" --static -
wger_compose config --format json \
  | python3 "${REPO_DIR}/scripts/platform-contract.py" --static -
# Pinned images, persistent database and media, loopback-only ports; and, once
# wger is meant to be up (its signing key is rendered), its secrets all set
# (the JWT pair and the PowerSync storage password among them).
WGER_CHECK_ARGS=()
if grep -qE '^[[:space:]]*WGER_SECRET_KEY=["'"'"']?[^"'"'"'[:space:]]' "${ENV_FILE}" 2>/dev/null; then
  WGER_CHECK_ARGS=(--require-secrets)
fi
wger_compose config --format json | python3 "${REPO_DIR}/scripts/check-wger-compose.py" "${WGER_CHECK_ARGS[@]}" -
learn_mcp_compose config --format json \
  | python3 "${REPO_DIR}/scripts/platform-contract.py" --static -
memory_mcp_compose config --format json \
  | python3 "${REPO_DIR}/scripts/platform-contract.py" --static -

# ─── Build + start ───────────────────────────────────────────────────────────

deploy_private_docker_config

# `identity-oidc` joins Logto to its on-box OIDC clients (Grafana) across the
# identity and platform compose projects, and nothing else. Both declare it
# external, so it must exist before either `up`.
docker network inspect identity-oidc >/dev/null 2>&1 \
  || docker network create identity-oidc >/dev/null

# ─── OpenClaw: gateway image build + version-bump state migration ────────────
#
# scripts/deploy-openclaw.sh, phase `build`. Migrates state BEFORE the new
# gateway boots, so it runs ahead of `up`.
openclaw_phase build

say "docker compose up -d --build"
# The platform project defines no OpenClaw service (they are compose project
# `openclaw`, brought up by the `up` phase below), so this `up` never builds
# the gateway image or recreates its container, whatever the gate decided.
# docker's recreate path can trip on a stale temp-name reservation
# ("Conflict. The container name \"/<hash>_compose-<svc>-1\" is already in
# use..."). One force-recreate of the conflicting service picks a fresh temp
# name and clears it; anything else stays a hard failure. #94
UP_LOG="$(mktemp)"
if ! docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" up -d --build 2>&1 | tee "${UP_LOG}"; then
  CONFLICT_SVC="$(grep -oE '[0-9a-f]{12}_compose-[a-z0-9-]+-[0-9]+' "${UP_LOG}" \
    | head -1 | sed -E 's/^[0-9a-f]{12}_compose-//; s/-[0-9]+$//' || true)"
  if [[ -n "${CONFLICT_SVC}" ]]; then
    say "recreate conflict on '${CONFLICT_SVC}' — force-recreating once, retrying up"
    docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" \
      up -d --force-recreate "${CONFLICT_SVC}"
    docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" up -d --build
  else
    exit 1
  fi
fi
rm -f "${UP_LOG}"
# Each project's `up` below is followed by the same one-time recreate of the
# containers created before the daemon's log opts, and by the recreate of a
# service whose declared config file changed (lib/deploy-common.sh).
stack_compose() { docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" "$@"; }
STACK_PROJECT="$(stack_compose config --format json \
  | python3 -c 'import json, sys; print(json.load(sys.stdin)["name"])')"
recreate_predating_log_opts "${STACK_PROJECT}" stack_compose
recreate_on_config_change "${STACK_PROJECT}" stack_compose

# ─── Identity provider: compose project `identity`, up -d ───────────────────
#
# Logto + its Postgres (compose/identity/, docs/runbook.md "Identity provider
# (Logto)"). Brought up only once LOGTO_DB_PASSWORD is in the rendered env
# file: before the operator has added and rendered it, the project is skipped
# with a warning instead of turning every deploy red. Once it is there, a
# failed `up` (or a service that never turns healthy) goes red like any other
# post-deploy assertion. The issuer URLs come from scripts/deploy-identity.sh
# (explicit, or the tailnet name); Logto never boots with a guessed issuer.
say "identity provider (compose project ${IDENTITY_PROJECT})"
IDENTITY_UP=0
if ! grep -qE '^[[:space:]]*LOGTO_DB_PASSWORD=["'"'"']?[^"'"'"'[:space:]]' "${ENV_FILE}"; then
  warn "identity: LOGTO_DB_PASSWORD is not in ${ENV_FILE}; project ${IDENTITY_PROJECT} not brought up (docs/runbook.md \"Identity provider (Logto)\")"
else
  IDENTITY_ENV="$(ENV_FILE="${ENV_FILE}" "${REPO_DIR}/scripts/deploy-identity.sh" endpoints || true)"
  IDENTITY_ENDPOINT="$(sed -n 's/^IDENTITY_ENDPOINT=//p' <<<"${IDENTITY_ENV}")"
  IDENTITY_ADMIN_ENDPOINT="$(sed -n 's/^IDENTITY_ADMIN_ENDPOINT=//p' <<<"${IDENTITY_ENV}")"
  if [[ -z "${IDENTITY_ENDPOINT}" || -z "${IDENTITY_ADMIN_ENDPOINT}" ]]; then
    fail_later "identity: issuer URL undecidable (no tailnet name, IDENTITY_ENDPOINT / IDENTITY_ADMIN_ENDPOINT unset); project ${IDENTITY_PROJECT} not brought up"
  else
    export IDENTITY_ENDPOINT IDENTITY_ADMIN_ENDPOINT
    echo "identity: issuer ${IDENTITY_ENDPOINT}/oidc, admin console ${IDENTITY_ADMIN_ENDPOINT}"
    if identity_compose up -d --wait --wait-timeout 300; then
      IDENTITY_UP=1
      recreate_predating_log_opts "${IDENTITY_PROJECT}" identity_compose
      recreate_on_config_change "${IDENTITY_PROJECT}" identity_compose
    else
      fail_later "identity: project ${IDENTITY_PROJECT} did not come up healthy (identity_compose ps / logs logto)"
    fi
  fi
fi

# ─── Sign-in gate: compose project `edge`, up -d ────────────────────────────
#
# Traefik + oauth2-proxy in front of the dashboard and the OpenClaw gateway (compose/edge/, docs/runbook.md "Tailnet sign-in
# gate"). Brought up whole only once the identity project is up and the edge's
# client and cookie secrets are in the rendered env file: until the operator
# has registered the client in Logto and rendered them, only traefik comes up,
# with a warning. Up does not move
# any traffic: Tailscale Serve still points at the apps until the operator's
# cutover, which the report-only check below tracks.
say "sign-in gate (compose project ${EDGE_PROJECT})"
EDGE_UP=0
EDGE_SECRETS_SET=0
for var in EDGE_OIDC_CLIENT_ID EDGE_OIDC_CLIENT_SECRET EDGE_COOKIE_SECRET; do
  if grep -qE "^[[:space:]]*${var}=[\"']?[^\"'[:space:]]" "${ENV_FILE}"; then
    EDGE_SECRETS_SET=$((EDGE_SECRETS_SET + 1))
  fi
done
# Traefik alone still comes up when the gate cannot: its internal OpenClaw
# entrypoint carries Prometheus' scrape of the gateway (and finance-sentry's
# calls), which need no sign-in (compose/edge/traefik/openclaw.yml).
edge_traefik_only() {
  warn "edge: $1; project ${EDGE_PROJECT} brought up as traefik only, for OpenClaw's service route (docs/runbook.md \"Tailnet sign-in gate\")"
  if edge_compose up -d --no-deps --wait --wait-timeout 120 traefik; then
    recreate_predating_log_opts "${EDGE_PROJECT}" edge_compose traefik
  else
    fail_later "edge: traefik did not come up healthy; the openclaw scrape target is down (edge_compose ps / logs traefik)"
  fi
}
if [[ "${EDGE_SECRETS_SET}" != 3 ]]; then
  edge_traefik_only "EDGE_OIDC_CLIENT_ID, EDGE_OIDC_CLIENT_SECRET and EDGE_COOKIE_SECRET are not all in ${ENV_FILE} (${EDGE_SECRETS_SET}/3)"
elif [[ "${IDENTITY_UP}" != 1 ]]; then
  edge_traefik_only "the identity project is not up"
else
  EDGE_REDIRECT_DOMAINS="$(IDENTITY_ENDPOINT="${IDENTITY_ENDPOINT}" "${REPO_DIR}/scripts/deploy-edge.sh" domains \
    | sed -n 's/^EDGE_REDIRECT_DOMAINS=//p' || true)"
  if [[ -z "${EDGE_REDIRECT_DOMAINS}" ]]; then
    fail_later "edge: redirect domains undecidable (no tailnet name); oauth2-proxy not brought up"
    edge_traefik_only "redirect domains undecidable"
  else
    export EDGE_REDIRECT_DOMAINS
    echo "edge: OIDC client of ${IDENTITY_ENDPOINT}/oidc, redirects limited to ${EDGE_REDIRECT_DOMAINS}"
    if edge_compose up -d --wait --wait-timeout 120; then
      EDGE_UP=1
      recreate_predating_log_opts "${EDGE_PROJECT}" edge_compose
      recreate_on_config_change "${EDGE_PROJECT}" edge_compose
    else
      fail_later "edge: project ${EDGE_PROJECT} did not come up healthy (edge_compose ps / logs)"
    fi
  fi
fi

# ─── Reminder bot: compose project `reminder-bot`, up -d ────────────────────
#
# One Telegram long-polling worker (compose/reminder-bot/, docs/runbook.md
# "Reminder bot"). Its source repo is private and the deploy account cannot
# read it, so the image is built by an operator (scripts/reminder-bot/
# build-image.sh) and this step only runs the pinned local tag. Until the
# token is rendered the project is skipped with a warning; once it is, a
# missing image or a failed `up` queues a red failure at the end of the
# deploy and leaves every other project as it was.
say "reminder bot (compose project ${REMINDER_BOT_PROJECT})"
if ! grep -qE '^[[:space:]]*REMINDER_BOT_TOKEN=["'"'"']?[^"'"'"'[:space:]]' "${ENV_FILE}"; then
  warn "reminder-bot: REMINDER_BOT_TOKEN is not in ${ENV_FILE}; project ${REMINDER_BOT_PROJECT} not brought up (docs/runbook.md \"Reminder bot\")"
elif ! bash "${REMINDER_BOT_BUILD}" --check; then
  fail_later "reminder-bot: image reminder-bot:$(bash "${REMINDER_BOT_BUILD}" --tag) is not built; project ${REMINDER_BOT_PROJECT} not brought up. As the operator account: bash scripts/reminder-bot/build-image.sh, then redeploy"
elif ! reminder_bot_compose up -d --wait --wait-timeout 120; then
  fail_later "reminder-bot: project ${REMINDER_BOT_PROJECT} did not come up (reminder_bot_compose ps / logs reminder-bot)"
else
  recreate_predating_log_opts "${REMINDER_BOT_PROJECT}" reminder_bot_compose
  recreate_on_config_change "${REMINDER_BOT_PROJECT}" reminder_bot_compose
fi

# ─── Workout manager: compose project `wger`, up -d ─────────────────────────
#
# wger + nginx + Postgres + Redis + the PowerSync sync service (compose/wger/,
# docs/runbook.md "Workout manager (wger)"). Skipped with a warning until WGER_SECRET_KEY and
# WGER_DB_PASSWORD are rendered into the env file. Publishing it on the
# tailnet (`tailscale serve`), the exercise sync and the owner's account are
# operator steps in the runbook; the deploy never runs them.
say "workout manager (compose project ${WGER_PROJECT})"
if ! grep -qE '^[[:space:]]*WGER_SECRET_KEY=["'"'"']?[^"'"'"'[:space:]]' "${ENV_FILE}" \
  || ! grep -qE '^[[:space:]]*WGER_DB_PASSWORD=["'"'"']?[^"'"'"'[:space:]]' "${ENV_FILE}"; then
  warn "wger: WGER_SECRET_KEY / WGER_DB_PASSWORD are not both in ${ENV_FILE}; project ${WGER_PROJECT} not brought up (docs/runbook.md \"Workout manager (wger)\")"
else
  WGER_SITE_URL="$(wger_site_url)"
  if [[ -z "${WGER_SITE_URL}" ]]; then
    fail_later "wger: site URL undecidable (no tailnet name, WGER_SITE_URL unset); project ${WGER_PROJECT} not brought up"
  else
    export WGER_SITE_URL
    echo "wger: site ${WGER_SITE_URL}"
    if wger_compose up -d --wait --wait-timeout 420; then
      recreate_predating_log_opts "${WGER_PROJECT}" wger_compose
      recreate_on_config_change "${WGER_PROJECT}" wger_compose
    else
      fail_later "wger: project ${WGER_PROJECT} did not come up healthy (wger_compose ps / logs web)"
    fi
    # The phone app's sync service, through nginx's /ps/ proxy: live, ready
    # (replicating from Postgres), and wger serving the key it verifies tokens
    # with. Readiness lags `up` on a first start, hence the wait.
    python3 "${REPO_DIR}/scripts/check-wger-powersync.py" "http://127.0.0.1:${WGER_PORT}" --wait 120 \
      || fail_later "wger: the PowerSync endpoint does not answer through nginx (docs/runbook.md \"Workout manager (wger)\", PowerSync; wger_compose logs powersync)"
  fi
fi

# ─── learn-mcp: compose project `learn-mcp`, up -d ──────────────────────────
#
# The study coach's claude.ai connector (compose/learn-mcp/, docs/runbook.md
# "learn-mcp (the study coach's connector)"). Skipped with a warning until
# LEARN_MCP_TOKEN is rendered into the env file, so merging its files starts
# nothing. While it is skipped its Prometheus targets file is removed (a
# target for an absent service would fire target-down); once it is up the
# file is rendered, and file_sd picks it up without a reload. Generating the
# token is an operator step in the runbook. Its public path is declared in
# compose/edge/funnel.json; the "public Funnel" step below checks it.
say "learn-mcp (compose project ${LEARN_MCP_PROJECT})"
if ! grep -qE '^[[:space:]]*LEARN_MCP_TOKEN=["'"'"']?[^"'"'"'[:space:]]' "${ENV_FILE}"; then
  warn "learn-mcp: LEARN_MCP_TOKEN is not in ${ENV_FILE}; project ${LEARN_MCP_PROJECT} not brought up (docs/runbook.md \"learn-mcp (the study coach's connector)\")"
  rm -f "${LEARN_MCP_TARGETS_FILE}"
elif learn_mcp_compose up -d --build --wait --wait-timeout 120; then
  recreate_predating_log_opts "${LEARN_MCP_PROJECT}" learn_mcp_compose
  recreate_on_config_change "${LEARN_MCP_PROJECT}" learn_mcp_compose
  printf '[{"targets": ["learn-mcp:8099"]}]\n' >"${LEARN_MCP_TARGETS_FILE}"
  chmod 644 "${LEARN_MCP_TARGETS_FILE}"
else
  rm -f "${LEARN_MCP_TARGETS_FILE}"
  fail_later "learn-mcp: project ${LEARN_MCP_PROJECT} did not come up healthy (learn_mcp_compose ps / logs learn-mcp)"
fi

# ─── memory-mcp: compose project `memory-mcp`, up -d ────────────────────────
# deploy_memory_mcp (scripts/lib/deploy-common.sh) skips with a warning until its
# token and relay key exist, so merging its files starts nothing.
deploy_memory_mcp

# ─── OpenClaw: move out of the platform project (once), up -d ───────────────
#
# scripts/deploy-openclaw.sh, phase `up`. OpenClaw is its own compose project
# (compose/openclaw/); the platform `up` above no longer defines or starts it.
openclaw_phase up

# ─── OpenClaw: platform config patch + gateway secrets reload/audit ──────────
#
# scripts/deploy-openclaw.sh, phase `configure`.
openclaw_phase configure

# ─── Reload Prometheus' scrape config ────────────────────────────────────────
#
# Same shape as the Grafana reload below: prometheus.yml is bind-mounted, so
# `up -d` leaves the container alone when only the file changed, and
# Prometheus reads its config at startup - the `containers` job merged in
# #139 stayed unscraped until a hand recreate (2026-09-13). SIGHUP is the
# reload path with --web.enable-lifecycle off; it works because the config is
# mounted as a DIRECTORY (a single-file bind mount keeps the old inode after
# git replaces the file, and a reload would re-read the stale copy).
say "reloading Prometheus config"
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" kill -s HUP prometheus

# ─── Reload Grafana's provisioned alerting ───────────────────────────────────
#
# Grafana reads provisioning/alerting/*.yml at STARTUP only, and `up -d` does
# not recreate grafana when only a bind-mounted file changed - so a rule
# merged to main would sit on disk unloaded until the next unrelated
# recreate. The admin reload endpoint applies rules, contact points and
# policies from the files now. Fails the deploy if Grafana never answers:
# alert rules that did not load are the failure this stack exists to prevent.
say "reloading Grafana alerting provisioning"
GRAFANA_USER="$(sed -nE 's/^[[:space:]]*GRAFANA_ADMIN_USER=["'"'"']?([^"'"'"']*)["'"'"']?[[:space:]]*$/\1/p' "${ENV_FILE}" | head -1)"
GRAFANA_PASS="$(sed -nE 's/^[[:space:]]*GRAFANA_ADMIN_PASSWORD=["'"'"']?([^"'"'"']*)["'"'"']?[[:space:]]*$/\1/p' "${ENV_FILE}" | head -1)"
GRAFANA_PORT_VALUE="$(sed -nE 's/^[[:space:]]*GRAFANA_PORT=["'"'"']?([0-9]+)["'"'"']?[[:space:]]*$/\1/p' "${ENV_FILE}" | head -1)"
GRAFANA_URL="http://127.0.0.1:${GRAFANA_PORT_VALUE:-3000}"
for _ in $(seq 1 30); do
  if curl -sf -o /dev/null "${GRAFANA_URL}/api/health"; then break; fi
  sleep 2
done
# Credentials go in through a curl config on stdin: not on the command line
# (visible in `ps`), not in a -u flag (gitleaks' curl-auth-user rule).
if ! curl -sf -o /dev/null -X POST -K - "${GRAFANA_URL}/api/admin/provisioning/alerting/reload" <<CURLCFG
user = "${GRAFANA_USER:-admin}:${GRAFANA_PASS:-admin}"
CURLCFG
then
  echo "Grafana did not reload alerting provisioning at ${GRAFANA_URL}." >&2
  echo "Rules on disk are not the rules loaded. Check the grafana container." >&2
  exit 1
fi

# ─── Reload Grafana's provisioned datasources ────────────────────────────────
#
# Same trap as alerting above: datasources.yml is bind-mounted and Grafana
# reads provisioning/datasources/*.yml at STARTUP only, so the Tempo
# datasource (#144) added to disk would sit unloaded until the next
# unrelated grafana recreate. Same stdin curl-config credential pattern.
say "reloading Grafana datasource provisioning"
if ! curl -sf -o /dev/null -X POST -K - "${GRAFANA_URL}/api/admin/provisioning/datasources/reload" <<CURLCFG
user = "${GRAFANA_USER:-admin}:${GRAFANA_PASS:-admin}"
CURLCFG
then
  echo "Grafana did not reload datasource provisioning at ${GRAFANA_URL}." >&2
  echo "Datasources on disk are not the datasources loaded. Check the grafana container." >&2
  exit 1
fi

# ─── OpenClaw: cli reattach, stuck sessions, skill deps, health checks ───────
#
# scripts/deploy-openclaw.sh, phase `post-up`.
openclaw_phase post_up

# Both projects' containers, after the OpenClaw health checks above.
say "container status"
docker compose --env-file "${ENV_FILE}" -f "${COMPOSE_FILE}" ps
openclaw_compose ps
if [[ "${IDENTITY_UP}" == 1 ]]; then identity_compose ps; fi
if [[ "${EDGE_UP}" == 1 ]]; then edge_compose ps; fi

# ─── OpenClaw: smoke turns ───────────────────────────────────────────────────
#
# scripts/deploy-openclaw.sh, phase `smoke`.
openclaw_phase smoke

# ─── Platform contract: running containers ──────────────────────────────────
#
# After the smoke turns on purpose: they are real traffic, so the gateway has
# logged traced work, and Prometheus has scraped since the reload above. The
# platform and openclaw projects' containers gate the deploy (a failure goes red like any other
# post-deploy assertion - the containers are already up). The rest of the box
# prints as a report-only census: finance-sentry and the dashboard
# deploy from their own repos and run this same script on their own project.
say "platform contract: running containers"
python3 "${REPO_DIR}/scripts/platform-contract.py" --enforce "${STACK_PROJECT}" --enforce "${OPENCLAW_PROJECT}" \
  --enforce "${IDENTITY_PROJECT}" --enforce "${EDGE_PROJECT}" --enforce "${LEARN_MCP_PROJECT}" \
  || fail_later "platform contract: ${STACK_PROJECT}, ${OPENCLAW_PROJECT}, ${IDENTITY_PROJECT}, ${EDGE_PROJECT} or ${LEARN_MCP_PROJECT} containers fail it (table above)"

# ─── Ledger persona: install the pinned finance-sentry persona, then check ──
#
# scripts/ledger-persona/ledger-persona.py composes the finance agent's
# AGENTS.md from the finance-sentry commit in scripts/ledger-persona/PIN. It
# runs as this account (lifekit, no sudo, gh's existing login) on every
# deploy: `install` is idempotent ("unchanged" when the file already matches),
# so a PIN bump or a hand edit is corrected without an operator step. A failed
# install (exit != 0: fetch, pin, oversize or workspace error) goes red after
# the rest of the deploy, like the contract above - the deploy exists to leave
# the persona in sync and did not. `check` then verifies it: exit 1 can only
# be a retired big-picture copy in host-state files (the deploy does not own
# those), so it prints in red and never fails the deploy; exit 2 (the check
# itself could not run) fails it.
say "ledger persona: install, then check"
LEDGER_PERSONA="${REPO_DIR}/scripts/ledger-persona/ledger-persona.py"
if python3 "${LEDGER_PERSONA}" install; then
  LEDGER_CHECK_STATUS=0
  python3 "${LEDGER_PERSONA}" check || LEDGER_CHECK_STATUS=$?
  case "${LEDGER_CHECK_STATUS}" in
    0) ;;
    1) printf '\033[1;31m✗ ledger persona: installed, but the check still reports drift or a retired big-picture copy (lines above); clear the stale files per docs/runbook.md "Ledger persona from finance-sentry"\033[0m\n' >&2 ;;
    *) fail_later "ledger persona: the check could not run (exit ${LEDGER_CHECK_STATUS}, output above)" ;;
  esac
else
  fail_later "ledger persona: install failed (output above); the live persona is not the pinned one"
fi

# ─── Host components the deploy installs: a merge is an install ─────────────
#
# scripts/release-gauge/deploy-install.sh runs the install mode of every host
# component whose installer needs no root (scripts/release-gauge/
# deploy-installs.txt, in that order) and that is behind main or unstamped;
# each installer stamps the commit it installed. An installer that fails, or
# exits 0 without stamping (a skip), stops that component only: its output is
# shown and the installed host components report below lists it as a host
# step, so it never fails the deploy (issue 845). It
# runs before the cron declarations check because several of these installers
# converge cron rows.
say "host components the deploy installs (no root)"
OPENCLAW_CONFIG_DIR="${OPENCLAW_CONFIG_DIR}" ENV_FILE="${ENV_FILE}" \
  bash "${REPO_DIR}/scripts/release-gauge/deploy-install.sh" "${REPO_DIR}" \
  || warn "host components: not every no-root installer ran clean (output above); the report below lists what is left"

# ─── Cron declarations: every declared job matches what runs live ──────────
#
# scripts/check-cron-declarations.sh runs scripts/cron/reconcile.py --check
# (writes nothing): one line per row scripts/cron/manifest.yaml declares, and
# per store-wide rule finding (an enabled row announcing on an unsupported
# channel such as "last", a Kit row off the cron model). It runs on every
# deploy, path gate or not: a live row can drift without a repo change (paused
# by hand, moved to another agent, a refused edit). Drift, or a check that
# could not run, goes red after the rest of the deploy like the contract above;
# the fix is the operator's `reconcile.py apply`, or a manifest change
# (docs/runbook.md, "Cron declarations check").
say "cron declarations: declared jobs match live"
ENV_FILE="${ENV_FILE}" OPENCLAW_CONFIG_DIR="${OPENCLAW_CONFIG_DIR}" \
  bash "${REPO_DIR}/scripts/check-cron-declarations.sh" \
  || fail_later "cron declarations: a cron row does not match scripts/cron/manifest.yaml (table above); run python3 scripts/cron/reconcile.py apply or fix the manifest per docs/runbook.md \"Cron declarations check\""

# ─── Skill declarations: every declared skill is installed and seen ────────
#
# scripts/check-skill-declarations.sh runs scripts/skills/reconcile.py --check
# (writes nothing): one line per skill and agent scripts/skills/manifest.yaml
# declares - its files as git has them, its pinned fetches and upstream copy,
# and what the agent sees (loaded from the declared copy, on the allowlist,
# enabled, every requirement met). It runs on every deploy, path gate or not:
# an allowlist or a skill entry can change by hand. The OpenClaw phase installs
# the skills first (scripts/ensure-skills.sh) when its paths changed; drift
# left after that, or a check that could not run, goes red after the rest of
# the deploy like the cron check above (docs/runbook.md, "Skill declarations
# check").
say "skill declarations: declared skills match live"
OPENCLAW_CONFIG_DIR="${OPENCLAW_CONFIG_DIR}" \
  bash "${REPO_DIR}/scripts/check-skill-declarations.sh" \
  || fail_later "skill declarations: a skill does not match scripts/skills/manifest.yaml (table above); run bash scripts/ensure-skills.sh, apply the printed allowlist patch, or fix the manifest per docs/runbook.md \"Skill declarations check\""

# ─── Agent declarations: every declared agent is live as declared ──────────
#
# scripts/check-agent-declarations.sh runs scripts/agents/reconcile.py --check
# (writes nothing): one line per agent scripts/agents/manifest.yaml declares -
# its live entry (workspace, model, the keys its defaults/agents/<id>/agent.json
# ships), its repo-owned workspace files, its exec allowlist and bindings - and
# one for agent-to-agent (the allow list never reaches the reader). It runs on
# every deploy, path gate or not: an entry can change by hand. The OpenClaw
# phase installs the repo's part first (scripts/ensure-agents.sh) when its paths
# changed; drift left after that, or a check that could not run, goes red after
# the rest of the deploy like the checks above (docs/runbook.md, "Agent
# declarations check").
say "agent declarations: declared agents match live"
OPENCLAW_CONFIG_DIR="${OPENCLAW_CONFIG_DIR}" \
  bash "${REPO_DIR}/scripts/check-agent-declarations.sh" \
  || fail_later "agent declarations: an agent does not match scripts/agents/manifest.yaml (table above); run bash scripts/ensure-agents.sh, re-apply the agent's defaults/agents/<id>/agent.json, or fix the manifest per docs/runbook.md \"Agent declarations check\""

# ─── Health declarations: every copy of a health-page value holds it ───────
#
# scripts/check-health-declarations.sh runs scripts/health/reconcile.py --check
# (writes nothing): one line per copy scripts/health/manifest.yaml declares
# (the wger plan and routine), compared with the block on
# the vault health page. It prints field names and the fix, never a value: this
# log is public. A page edit triggers no deploy, so a daily timer runs the same
# check. Drift, or a check that could not run, goes red after the rest of the
# deploy like the checks above (docs/runbook.md, "Health declarations check").
say "health declarations: copies of health-page values match the page"
bash "${REPO_DIR}/scripts/check-health-declarations.sh" \
  || fail_later "health declarations: a copy does not match the block on the vault health page (lines above); run the printed fix, or correct the block per docs/runbook.md \"Health declarations check\""

# ─── Kit's vault pages: Kit sees each page's current text ────────────────────
#
# scripts/vault-pages/vault-pages.sh run copies the pages Kit reads, compares
# each as Kit sees it inside the gateway with the vault, and copies again. It
# prints page names, never text. A stale page goes red after the rest of the
# deploy; a check that could not run (no gateway, no vault) only warns. The
# path, timer and service that keep the copies current between deploys are a
# root step, reported here like the host facts below (docs/runbook.md "Kit's
# vault pages").
say "Kit's vault pages: Kit sees each page's current text"
VAULT_PAGES_STATUS=0
bash "${REPO_DIR}/scripts/vault-pages/vault-pages.sh" run || VAULT_PAGES_STATUS=$?
case "${VAULT_PAGES_STATUS}" in
  0) ;;
  2) warn "Kit's vault pages: Kit's view was not checked (lines above)" ;;
  *) fail_later "Kit's vault pages: Kit does not see a vault page's current text (lines above); see docs/runbook.md \"Kit's vault pages\"" ;;
esac
bash "${REPO_DIR}/scripts/vault-pages/install-vault-pages.sh" --check \
  || printf "\033[1;31m✗ Kit's vault pages: the box has not converged on the repository units, so a saved page reaches Kit only at the next deploy; apply them with the root step in docs/runbook.md \"Kit's vault pages\"\033[0m\n" >&2

# ─── Persona layers: AGENTS.md and SOUL.md hold rules only ──────────────────
#
# scripts/check-persona-layers.py reads every agent workspace's AGENTS.md and
# SOUL.md (writes nothing) for a date, a state word, a personal identifier from
# the vault profile page, and a size of 8 KB or more. It prints file, line and
# kind, never the match: this log is public. A violation, or a check that could
# not run, goes red after the rest of the deploy like the checks above
# (docs/runbook.md, "Persona layer check").
say "persona layers: AGENTS.md and SOUL.md hold rules only"
python3 "${REPO_DIR}/scripts/check-persona-layers.py" \
  || fail_later "persona layers: a workspace AGENTS.md or SOUL.md is not rules-only (lines above); move the fact to the vault, per docs/runbook.md \"Persona layer check\""

# ─── Gateway relay key: the gateway can reach kit-relay ─────────────────────
#
# The gateway mounts ${LIFEKIT_SECRETS_DIR}/oc-relay at /run/lifekit/oc-relay:
# its key for kit-relay's `openclaw` sender, which the intake door files
# through. The deploy cannot create that key (no sudo, and the line goes into
# the admin account's authorized_keys), so Docker leaves the directory empty
# (issue 813). Without the ssh_config, key and pinned host key this goes red
# like the assertions above; the fix is the one root step it names.
say "gateway relay key: ssh_config in place"
bash "${REPO_DIR}/scripts/oc-relay/install-oc-relay.sh" --check \
  || fail_later "gateway relay: the gateway cannot reach kit-relay (no ssh_config, key or pinned host key, lines above); as root: sudo ADMIN_USER=<admin account> bash /srv/lifekit-stack/scripts/oc-relay/install-oc-relay.sh (docs/runbook.md \"openclaw sender\")"

# ─── Docker builder cache cap + log opts: host fact the repo owns, report-only
#
# scripts/docker-builder-gc.sh carries the cap (builder.gc in daemon.json),
# the containers' log opts (log-opts) and the network address pools
# (default-address-pools), but this account cannot apply them:
# dockerd reads all three at startup only and the deploy has no sudo, so writing
# the file and restarting the daemon is a scheduled operator step (the
# script's own notice). What the deploy can do is stop the record from lying:
# read the policy the running daemon enforces, and every running container's
# log opts, and print, in red, when they are not the repository's values (a
# container of another project needs scripts/docker-log-opts-recreate.py).
# Report-only, like the census above - a host fact never turns the deploy red.
say "docker builder cache cap + log opts (host fact, report-only)"
CAP_STATUS=0
bash "${REPO_DIR}/scripts/docker-builder-gc.sh" --check || CAP_STATUS=$?
case "${CAP_STATUS}" in
  0) ;;
  2) warn "docker builder cache cap: could not read the live GC policy, address pools or the containers' log opts, undetermined (output above)" ;;
  *) printf '\033[1;31m✗ docker builder cache cap: the running daemon or containers do not match the repository daemon.json (cap + live-restore + log opts + address pools); apply it with the operator sequence in docs/runbook.md "Applying the Docker builder cache cap"\033[0m\n' >&2 ;;
esac

# ─── /tmp scratch policy: host fact the repo owns, report-only ──────────────
#
# scripts/tmp-scratch-policy.sh carries the policy (tmp.mount masked, /tmp
# live on disk, no age-only tmpfiles cleanup, liveness-gated sweep timer),
# but this account cannot apply it: moving a live tmpfs /tmp onto disk is a
# deliberate operator step, and the deploy has no sudo. Same
# shape as the Docker builder cache cap above - a host fact never turns the
# deploy red.
say "/tmp scratch policy (host fact, report-only)"
TMP_SCRATCH_STATUS=0
bash "${REPO_DIR}/scripts/tmp-scratch-policy.sh" --check || TMP_SCRATCH_STATUS=$?
case "${TMP_SCRATCH_STATUS}" in
  0) ;;
  2) warn "/tmp scratch policy: could not read the live mount state, undetermined (output above)" ;;
  *) printf '\033[1;31m✗ /tmp scratch policy: the box has not converged on the repository policy (/tmp off tmpfs, masked tmp.mount, liveness-gated scratch sweep); apply it with the operator sequence in docs/runbook.md "Moving /tmp off RAM (agent scratch)"\033[0m\n' >&2 ;;
esac

# ─── Docker prune timer: host fact the repo owns, report-only ───────────────
#
# scripts/docker-prune-policy.sh carries the nightly image, build-cache (14-day
# floor, then a 25 GB cap), anonymous-volume and crew test volume prune; rollback-
# labelled images are kept. The deploy has no sudo, so it cannot install the timer;
# it only reports whether the box has it. Same shape as the two above.
say "docker prune timer (host fact, report-only)"
DOCKER_PRUNE_STATUS=0
bash "${REPO_DIR}/scripts/docker-prune-policy.sh" --check || DOCKER_PRUNE_STATUS=$?
if [[ "${DOCKER_PRUNE_STATUS}" != 0 ]]; then
  printf '\033[1;31m✗ docker prune timer: the box has not converged on the repository policy (installed copy, units, enabled timer); apply it with the root step in docs/runbook.md "Scheduled Docker image and build-cache prune"\033[0m\n' >&2
fi

# ─── Memory-vault sync: host fact the repo owns, report-only ────────────────
#
# scripts/sync/install-memory-sync.sh installs the vault's 15-minute sync
# (script + units, root). The deploy has no sudo; it only reports whether the
# installed copy matches the repository and the timer is enabled. Same shape
# as the prune timer above.
say "memory-vault sync (host fact, report-only)"
MEMORY_SYNC_STATUS=0
bash "${REPO_DIR}/scripts/sync/install-memory-sync.sh" --check || MEMORY_SYNC_STATUS=$?
if [[ "${MEMORY_SYNC_STATUS}" != 0 ]]; then
  printf '\033[1;31m✗ memory-vault sync: the box has not converged on the repository script and units; apply them with the root step in docs/runbook.md "Memory-vault sync"\033[0m\n' >&2
fi

# ─── Runtime-state rotation: host fact the repo owns, report-only ───────────
#
# scripts/rotate/install-memory-rotate.sh installs the monthly memory-rotate
# wrapper and units (root). Same shape as the sync check above.
say "runtime-state rotation (host fact, report-only)"
MEMORY_ROTATE_STATUS=0
bash "${REPO_DIR}/scripts/rotate/install-memory-rotate.sh" --check || MEMORY_ROTATE_STATUS=$?
if [[ "${MEMORY_ROTATE_STATUS}" != 0 ]]; then
  printf '\033[1;31m✗ runtime-state rotation: the box has not converged on the repository wrapper and units; apply them with the root step in docs/runbook.md "Runtime-state rotation"\033[0m\n' >&2
fi

# ─── Host firewall: host fact the repo owns, report-only ────────────────────
#
# scripts/host-firewall.sh carries the nftables baseline (lifekit-firewall
# unit + ruleset). The deploy has no sudo, and a firewall change on a live box
# goes through the timed-rollback cutover, never a deploy; it only reports
# whether the installed copy matches and the unit is enabled and active. Same
# shape as the three above.
say "host firewall (host fact, report-only)"
FIREWALL_STATUS=0
bash "${REPO_DIR}/scripts/host-firewall.sh" --check || FIREWALL_STATUS=$?
if [[ "${FIREWALL_STATUS}" != 0 ]]; then
  printf '\033[1;31m✗ host firewall: the box has not converged on the repository ruleset (installed copy, unit enabled and active, no nftables.service or ufw); apply it with the timed-rollback cutover in docs/runbook.md "Host firewall (nftables)"\033[0m\n' >&2
fi

# ─── Installed host components: the "needs host step" state ────────────────
#
# Every host component stamps /var/lib/lifekit/installed/<component> with the
# commit it installed. This prints one "behind main" line per component whose
# owned paths (scripts/release-gauge/components.txt) changed on main after its
# stamp, and lists the unstamped ones, so a merged-but-never-installed
# component is never silent (issue 734). Same reading as the
# lifekit_installed.prom gauge. It never installs: the step above already ran
# every installer that needs no root, so whatever is left is a host step - a
# root `install-*.sh` (or one run as the admin account) the deploy cannot run,
# or a no-root installer that did not complete above (issue 845). It prints them as one
# batched block with their exact commands, to run on the host in one release
# per merge wave, and when nothing else failed the deploy ends in the distinct
# "needs host step" state (exit 0) rather than failed (issue 844).
say "installed host components (host fact, report-only)"
INSTALLED_STATUS=0
INSTALLED_STEPS="$(mktemp)"
INSTALLED_OUT="$(INSTALLED_STEPS_FILE="${INSTALLED_STEPS}" bash "${REPO_DIR}/scripts/release-gauge/installed-behind.sh" "${REPO_DIR}")" || INSTALLED_STATUS=$?
HOST_STEPS=0
case "${INSTALLED_STATUS}" in
  0) echo "  every installed component is current with main" ;;
  2) warn "installed host components: could not read the install stamps (output above); drift undetermined" ;;
  *)
    printf '\033[1;33m%s\033[0m\n' "${INSTALLED_OUT}" >&2
    HOST_STEPS="$(python3 - "${INSTALLED_STEPS}" << 'PY'
import json
import sys

try:
    steps = json.load(open(sys.argv[1]))
except (OSError, ValueError):
    steps = []
why = {"behind": "behind main", "unstamped": "no install stamp"}
how = {
    "host": "",
    "deploy": "; its installer did not complete in this deploy (failed or skipped, output above): fix that, then as the deploy account",
    "unknown": "",
}
if steps:
    print(
        "  needs host step: run these on the host, in one release for this merge wave"
        ' (docs/runbook.md "Deploy ends needs host step"):',
        file=sys.stderr,
    )
for kind in ("host", "deploy", "unknown"):
    for step in steps:
        if step["kind"] == kind:
            print(f"    # {step['component']}: {why.get(step['why'], step['why'])}{how[kind]}", file=sys.stderr)
            print(f"    {step['command']}", file=sys.stderr)
print(len(steps))
PY
    )" || HOST_STEPS=0
    if [[ "${HOST_STEPS}" != 0 ]]; then
      printf '\033[1;33m◆ installed host components: %s need a host step (block above); with no other assertion failed, the deploy ends in that state, not failed\033[0m\n' "${HOST_STEPS}" >&2
    else
      warn "installed host components: behind or unstamped, but their installer commands could not be read (lines above)"
    fi
    ;;
esac

# ─── Public Funnel: the declaration against the live node, report-only ──────
#
# compose/edge/funnel.json is the whole public Funnel (docs/runbook.md "Public
# Funnel"). Applying it needs root, since tailscaled takes a path handler from
# root only, so it is the `funnel` host step, listed above whenever the
# declaration changed on main after its last apply. This compares the live
# Funnel with the declaration on every deploy. A declared path that is not
# public, Funnel off on a declared port, anything public that is not declared,
# or another target behind a path adds the same host step, so the deploy ends
# in "needs host step" and the step reaches the inbox: a hand-run `tailscale
# serve` that drops a path or turns Funnel off is never a silent green deploy.
say "public Funnel (host fact, report-only)"
FUNNEL_STATUS=0
LIFEKIT_STACK_DIR="${LIFEKIT_STACK_DIR:-/srv/lifekit-stack}"
bash "${REPO_DIR}/scripts/funnel/install-funnel.sh" --check || FUNNEL_STATUS=$?
case "${FUNNEL_STATUS}" in
  0) ;;
  1)
    printf '\033[1;31m✗ public Funnel: the live Funnel differs from compose/edge/funnel.json (lines above); see docs/runbook.md "Public Funnel"\033[0m\n' >&2
    FUNNEL_STEPS="$(python3 - "${INSTALLED_STEPS}" "${HOST_STEPS}" "sudo bash ${LIFEKIT_STACK_DIR}/scripts/funnel/install-funnel.sh" << 'PY'
import json
import sys

path, count, command = sys.argv[1], int(sys.argv[2]), sys.argv[3]
try:
    with open(path) as f:
        steps = json.load(f)
except (OSError, ValueError):
    steps = []
if not any(s.get("component") == "funnel" for s in steps):
    why = "the live Funnel differs from compose/edge/funnel.json"
    steps.append({"component": "funnel", "why": why, "kind": "host", "command": command})
    with open(path, "w") as f:
        json.dump(steps, f)
    count += 1
    print(f"  needs host step:\n    # funnel: {why}\n    {command}", file=sys.stderr)
print(count)
PY
    )" || FUNNEL_STEPS=""
    if [[ "${FUNNEL_STEPS}" =~ ^[0-9]+$ ]]; then
      HOST_STEPS="${FUNNEL_STEPS}"
    else
      warn "public Funnel: could not record its host step in the deploy state"
    fi
    ;;
  *) warn "public Funnel: could not compare the live Funnel with compose/edge/funnel.json (lines above); drift undetermined" ;;
esac

# ─── Identity provider: host facts, report-only ─────────────────────────────
#
# Publishing the identity ports on the tailnet (`tailscale serve`) and the
# first-boot sign-in settings are operator steps (docs/runbook.md "Identity
# provider (Logto)"): the deploy account cannot run them. It reports, in red,
# when Serve does not publish 3001/3002 tailnet-only or when the sign-in mode
# still lets anyone who reaches the page register. Same shape as the four
# above; skipped while the project is not up.
if [[ "${IDENTITY_UP}" == 1 ]]; then
  say "identity provider (host facts, report-only)"
  IDENTITY_CHECK_STATUS=0
  bash "${REPO_DIR}/scripts/deploy-identity.sh" check || IDENTITY_CHECK_STATUS=$?
  if [[ "${IDENTITY_CHECK_STATUS}" != 0 ]]; then
    printf '\033[1;31m✗ identity provider: not yet converged (lines above); apply the operator steps in docs/runbook.md "Identity provider (Logto)"\033[0m\n' >&2
  fi
fi

# ─── Sign-in gate: host facts, report-only ──────────────────────────────────
#
# Pointing the dashboard's tailnet port at the gate
# (`tailscale serve`) is the operator's cutover (docs/runbook.md "Tailnet
# sign-in gate"): the deploy account cannot run it. It reports, in red, while
# Serve still sends the dashboard straight to the app, or when its port is
# public through Funnel. What else Funnel serves is the "public Funnel" step
# above. Same shape as the identity check above; skipped while the project is not up.
if [[ "${EDGE_UP}" == 1 ]]; then
  say "sign-in gate (host facts, report-only)"
  EDGE_CHECK_STATUS=0
  ENV_FILE="${ENV_FILE}" bash "${REPO_DIR}/scripts/deploy-edge.sh" check || EDGE_CHECK_STATUS=$?
  if [[ "${EDGE_CHECK_STATUS}" != 0 ]]; then
    printf '\033[1;31m✗ sign-in gate: not yet converged (lines above); apply the operator steps in docs/runbook.md "Tailnet sign-in gate"\033[0m\n' >&2
  fi
fi

if (( ${#DEPLOY_FAILURES[@]} )); then
  say "post-deploy assertions failed"
  printf '  - %s\n' "${DEPLOY_FAILURES[@]}" >&2
  DEPLOY_ASSERTIONS_REPORTED=1
  deploy_state_write failed "${INSTALLED_STEPS}" "${DEPLOY_FAILURES[@]}"
  exit 1
fi

DEPLOY_COMPLETE=1
# The next auto-mode gate diffs from here. Recorded only on a complete deploy,
# so a failed or superseded run never hides its OpenClaw change.
git update-ref "${OPENCLAW_LAST_DEPLOYED_REF}" HEAD \
  || warn "could not record ${OPENCLAW_LAST_DEPLOYED_REF}; the next deploy runs the OpenClaw phases"
if [[ "${HOST_STEPS}" != 0 ]]; then
  deploy_state_write needs-host-step "${INSTALLED_STEPS}"
  say "✓ deploy complete - needs host step (${HOST_STEPS} installer(s) to run on the host)"
  # The one line a CI run page shows for this state; the commands are in the log above.
  [[ "${GITHUB_ACTIONS:-}" != true ]] \
    || echo "::warning title=Deploy needs host step::${HOST_STEPS} host installer(s) have not run (docs/runbook.md \"Deploy ends needs host step\"); the deploy itself is complete"
else
  deploy_state_write ok "${INSTALLED_STEPS}"
  say "✓ deploy complete."
fi
rm -f "${INSTALLED_STEPS}"

}

main "$@"
