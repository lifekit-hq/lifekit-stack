#!/usr/bin/env bash
# deploy.sh — run on the VPS, after bootstrap-vps.sh has set up the host.
#
# Pulls the latest template and redeploys the platform, identity and edge. OpenClaw,
# wger, learn-mcp, memory-mcp, bugsink and reminder-bot each deploy in their own workflow.
#
# Prerequisites on the VPS:
#   /srv/lifekit-stack/                  ← cloned by bootstrap-vps.sh
#   /srv/lifekit-secrets/env/<project>.env ← one per compose project, rendered by
#                                          scripts/secrets/render-stack-env.sh from
#                                          secrets/lifekit.env.sops (see .env.example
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
# scripts/lib/deploy-common.sh, shared with the other deploy entries. It is
# sourced here, before `main` runs, so - like `main` itself - it is parsed
# into memory before the git pull below can rewrite it on disk.
SCRIPT_DIR="$(dirname "${SELF}")"
# shellcheck source=scripts/lib/deploy-common.sh
source "${SCRIPT_DIR}/lib/deploy-common.sh"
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

deploy_require_env_file "${PLATFORM_ENV_FILE}" "${IDENTITY_ENV_FILE}" "${EDGE_ENV_FILE}" "${OPENCLAW_ENV_FILE}"
deploy_lock_acquire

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
deploy_pull_ref --exact
# The release the platform's services name in their error reports: what they are built from.
deploy_export_release compose/docker-compose.yml compose/container-exporter compose/notify-relay compose/errors-report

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
# Here, after the re-exec, so the pass before it does not report it too. Every
# merge runs this deploy, so the OpenClaw and project deploys leave it to this
# one and the account mix turns one run red, not every run.
deploy_check_repo_owner

# ─── Networks the platform's own projects declare external ───────────────────
#
# lifekit-shared is the cross-project seam the platform and the edge declare;
# openclaw-ingress joins the edge's Traefik to the gateway. OpenClaw's deploy
# (scripts/deploy-openclaw.sh) creates both as well, before its own `up`.
lifekit_shared_network_ensure
openclaw_ingress_network_ensure

# Grafana's frame-ancestors origin: an explicit GRAFANA_EMBED_ORIGIN wins,
# otherwise derived from the host's tailnet name + the dashboard's served
# HTTPS port (none derivable -> unset,
# embedding stays denied). Exported for compose interpolation only - the
# live env file is never written. Logic in scripts/deploy-embed-origin.sh.
say "grafana embed origin"
GRAFANA_EMBED_ORIGIN="$(ENV_FILE="${PLATFORM_ENV_FILE}" "${REPO_DIR}/scripts/deploy-embed-origin.sh" || true)"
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
GRAFANA_OIDC_DECISION="$(ENV_FILE="${PLATFORM_ENV_FILE}" "${REPO_DIR}/scripts/deploy-grafana-oidc.sh")" \
  || fail_later "grafana oidc: see the message above (docs/runbook.md \"Grafana sign-in through Logto\")"
unset GRAFANA_OIDC_ISSUER
while IFS='=' read -r _k _v; do
  case "${_k}" in
    GRAFANA_OIDC_ENABLED | GRAFANA_OIDC_ONLY | GRAFANA_OIDC_ISSUER) export "${_k}=${_v}" ;;
  esac
done <<<"${GRAFANA_OIDC_DECISION}"
echo "grafana oidc: enabled=${GRAFANA_OIDC_ENABLED:-false} only=${GRAFANA_OIDC_ONLY:-false}"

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
  "${PLATFORM_ENV_FILE}" | head -1)"
if [[ -z "${CHAT_ID}" ]]; then
  echo "No DEVCLAW_CHAT or LIFEKIT_TELEGRAM_CHAT in ${PLATFORM_ENV_FILE}." >&2
  echo "Grafana's alerts would go nowhere. Set one and re-run." >&2
  exit 1
fi
# The errors-door contact point posts service-level alerts to error-door's /grafana/<token>
# path (docs/runbook.md "Service levels"). The token is the door's own, made at its first
# start. Until the bugsink project is up there is none: "pending" makes the door answer 403,
# which grafana-notification-delivery-failing reports, and the next deploy picks the token up.
ERRORS_DOOR_TOKEN="$(docker exec "${ERRORS_DOOR_CONTAINER:-bugsink-error-door-1}" cat /spool/hook-token 2>/dev/null | tr -d '[:space:]')" || true
if [[ ! "${ERRORS_DOOR_TOKEN}" =~ ^[A-Za-z0-9_-]+$ ]]; then
  ERRORS_DOOR_TOKEN=pending
  echo "errors-door: no hook token yet (the bugsink project is not up); service-level alerts reach no Inbox until the next deploy" >&2
fi
sed -e "s/__TELEGRAM_CHAT_ID__/${CHAT_ID}/" -e "s/__ERRORS_DOOR_TOKEN__/${ERRORS_DOOR_TOKEN}/" \
  "${ALERT_DIR}/contact-points.yml.tmpl" > "${ALERT_DIR}/contact-points.yml"
unset ERRORS_DOOR_TOKEN

# Optional external dead-man heartbeat (docs/runbook.md "External heartbeat").
# Unset = disabled: deploy continues and the watchdog rule is deleted.
HEARTBEAT_URL="$(sed -nE 's/^[[:space:]]*LIFEKIT_EXTERNAL_HEARTBEAT_URL=["'"'"']?([^"'"'"'[:space:]]+)["'"'"']?[[:space:]]*$/\1/p' \
  "${PLATFORM_ENV_FILE}" | head -1)"
bash "${REPO_DIR}/scripts/render-heartbeat.sh" "${ALERT_DIR}" "${HEARTBEAT_URL}"
if [[ -n "${HEARTBEAT_URL}" ]]; then say "external heartbeat: enabled"; else say "external heartbeat: disabled (LIFEKIT_EXTERNAL_HEARTBEAT_URL unset)"; fi

# container-exporter reads the docker socket as nobody + the docker group; the
# group id differs per box, so take it from the socket itself unless the env
# file pins DOCKER_GID.
if [[ -z "${DOCKER_GID:-}" ]] && ! grep -qE '^[[:space:]]*DOCKER_GID=' "${PLATFORM_ENV_FILE}"; then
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
docker compose --env-file "${PLATFORM_ENV_FILE}" -f "${COMPOSE_FILE}" --profile '*' config --format json \
  | python3 "${REPO_DIR}/scripts/platform-contract.py" --static -
identity_compose config --format json \
  | python3 "${REPO_DIR}/scripts/platform-contract.py" --static -
edge_compose config --format json \
  | python3 "${REPO_DIR}/scripts/platform-contract.py" --static -
# OpenClaw (scripts/deploy-openclaw.sh), wger, learn-mcp, memory-mcp, bugsink and
# reminder-bot declare theirs in their own deploy, so a broken one never stops this one.

# ─── Build + start ───────────────────────────────────────────────────────────

deploy_private_docker_config

# `identity-oidc` joins Logto to its on-box OIDC clients (Grafana) across the
# identity and platform compose projects, and nothing else. Both declare it
# external, so it must exist before either `up`.
docker network inspect identity-oidc >/dev/null 2>&1 \
  || docker network create identity-oidc >/dev/null
errors_hook_network_ensure

say "docker compose up -d --build"
# The platform project defines no OpenClaw service (they are compose project
# `openclaw`, deployed by scripts/deploy-openclaw.sh), so this `up` never
# builds the gateway image or recreates its container.
# docker's recreate path can trip on a stale temp-name reservation
# ("Conflict. The container name \"/<hash>_compose-<svc>-1\" is already in
# use..."). One force-recreate of the conflicting service picks a fresh temp
# name and clears it; anything else stays a hard failure. #94
UP_LOG="$(mktemp)"
if ! docker compose --env-file "${PLATFORM_ENV_FILE}" -f "${COMPOSE_FILE}" up -d --build 2>&1 | tee "${UP_LOG}"; then
  CONFLICT_SVC="$(grep -oE '[0-9a-f]{12}_compose-[a-z0-9-]+-[0-9]+' "${UP_LOG}" \
    | head -1 | sed -E 's/^[0-9a-f]{12}_compose-//; s/-[0-9]+$//' || true)"
  if [[ -n "${CONFLICT_SVC}" ]]; then
    say "recreate conflict on '${CONFLICT_SVC}' — force-recreating once, retrying up"
    docker compose --env-file "${PLATFORM_ENV_FILE}" -f "${COMPOSE_FILE}" \
      up -d --force-recreate "${CONFLICT_SVC}"
    docker compose --env-file "${PLATFORM_ENV_FILE}" -f "${COMPOSE_FILE}" up -d --build
  else
    exit 1
  fi
fi
rm -f "${UP_LOG}"
# Each project's `up` below is followed by the same one-time recreate of the
# containers created before the daemon's log opts, and by the recreate of a
# service whose declared config file changed (lib/deploy-common.sh).
stack_compose() { docker compose --env-file "${PLATFORM_ENV_FILE}" -f "${COMPOSE_FILE}" "$@"; }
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
if ! grep -qE '^[[:space:]]*LOGTO_DB_PASSWORD=["'"'"']?[^"'"'"'[:space:]]' "${IDENTITY_ENV_FILE}"; then
  warn "identity: LOGTO_DB_PASSWORD is not in ${IDENTITY_ENV_FILE}; project ${IDENTITY_PROJECT} not brought up (docs/runbook.md \"Identity provider (Logto)\")"
else
  IDENTITY_ENV="$(ENV_FILE="${IDENTITY_ENV_FILE}" "${REPO_DIR}/scripts/deploy-identity.sh" endpoints || true)"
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
  if grep -qE "^[[:space:]]*${var}=[\"']?[^\"'[:space:]]" "${EDGE_ENV_FILE}"; then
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
  edge_traefik_only "EDGE_OIDC_CLIENT_ID, EDGE_OIDC_CLIENT_SECRET and EDGE_COOKIE_SECRET are not all in ${EDGE_ENV_FILE} (${EDGE_SECRETS_SET}/3)"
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

# ─── wger, learn-mcp, memory-mcp, bugsink, reminder-bot: their own deploys ───
#
# scripts/deploy-project.sh <project>, run by one workflow each
# (.github/workflows/deploy-<project>.yml), so a failure there is that
# project's red run and not this one's (docs/runbook.md "Per-project deploys").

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
docker compose --env-file "${PLATFORM_ENV_FILE}" -f "${COMPOSE_FILE}" kill -s HUP prometheus

# ─── Reload Grafana's provisioned alerting ───────────────────────────────────
#
# Grafana reads provisioning/alerting/*.yml at STARTUP only, and `up -d` does
# not recreate grafana when only a bind-mounted file changed - so a rule
# merged to main would sit on disk unloaded until the next unrelated
# recreate. The admin reload endpoint applies rules, contact points and
# policies from the files now. Fails the deploy if Grafana never answers:
# alert rules that did not load are the failure this stack exists to prevent.
say "reloading Grafana alerting provisioning"
GRAFANA_USER="$(sed -nE 's/^[[:space:]]*GRAFANA_ADMIN_USER=["'"'"']?([^"'"'"']*)["'"'"']?[[:space:]]*$/\1/p' "${PLATFORM_ENV_FILE}" | head -1)"
GRAFANA_PASS="$(sed -nE 's/^[[:space:]]*GRAFANA_ADMIN_PASSWORD=["'"'"']?([^"'"'"']*)["'"'"']?[[:space:]]*$/\1/p' "${PLATFORM_ENV_FILE}" | head -1)"
GRAFANA_PORT_VALUE="$(sed -nE 's/^[[:space:]]*GRAFANA_PORT=["'"'"']?([0-9]+)["'"'"']?[[:space:]]*$/\1/p' "${PLATFORM_ENV_FILE}" | head -1)"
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

# The platform's projects' containers (OpenClaw's are in its own deploy's log).
say "container status"
docker compose --env-file "${PLATFORM_ENV_FILE}" -f "${COMPOSE_FILE}" ps
if [[ "${IDENTITY_UP}" == 1 ]]; then identity_compose ps; fi
if [[ "${EDGE_UP}" == 1 ]]; then edge_compose ps; fi

# ─── Platform contract: running containers ──────────────────────────────────
#
# Prometheus has scraped since the reload above. The platform, identity and edge
# projects' containers gate the deploy (a failure goes red like any other
# post-deploy assertion - the containers are already up); OpenClaw's are
# enforced by its own deploy. The rest of the box prints as a report-only
# census: finance-sentry and the dashboard deploy from their own repos and run
# this same script on their own project.
say "platform contract: running containers"
python3 "${REPO_DIR}/scripts/platform-contract.py" --enforce "${STACK_PROJECT}" \
  --enforce "${IDENTITY_PROJECT}" --enforce "${EDGE_PROJECT}" \
  || fail_later "platform contract: ${STACK_PROJECT}, ${IDENTITY_PROJECT} or ${EDGE_PROJECT} containers fail it (table above)"

# ─── Host components the deploy installs: a merge is an install ─────────────
#
# scripts/release-gauge/deploy-install.sh runs the install mode of every host
# component whose installer needs no root (scripts/release-gauge/
# deploy-installs.txt, in that order) and that is behind main or unstamped;
# each installer stamps the commit it installed. An installer that fails, or
# exits 0 without stamping (a skip), stops that component only: its output is
# shown and the installed host components report below lists it as a host
# step, so it never fails the deploy (issue 845). OpenClaw's deploy runs the same
# installers before its cron, skill and agent declaration checks, which read what
# they converge; stamps make the second run a no-op.
say "host components the deploy installs (no root)"
OPENCLAW_CONFIG_DIR="${OPENCLAW_CONFIG_DIR}" ENV_FILE="${OPENCLAW_ENV_FILE}" \
  bash "${REPO_DIR}/scripts/release-gauge/deploy-install.sh" "${REPO_DIR}" \
  || warn "host components: not every no-root installer ran clean (output above); the report below lists what is left"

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

bash "${REPO_DIR}/scripts/crew-limits/install-crew-limits.sh" --report || warn "crew container limits: the report itself failed (output above)"

# The gateway's compose memory reservation protects nothing until system.slice
# backs it (issue 899); the drop-in is a root install, so the deploy reports it.
bash "${REPO_DIR}/scripts/memory-protection/install-memory-protection.sh" --report || warn "service memory protection: the report itself failed (output above)"

# ─── Memory-vault sync: host fact the repo owns, report-only ────────────────
#
# scripts/sync/install-memory-sync.sh installs the vault's 15-minute sync
# units (root); the service runs the vault's own bin/sync.sh. The deploy has no
# sudo; it only reports whether the installed units match the repository and
# the timer is enabled. Same shape as the prune timer above.
say "memory-vault sync (host fact, report-only)"
MEMORY_SYNC_STATUS=0
bash "${REPO_DIR}/scripts/sync/install-memory-sync.sh" --check || MEMORY_SYNC_STATUS=$?
if [[ "${MEMORY_SYNC_STATUS}" != 0 ]]; then
  printf '\033[1;31m✗ memory-vault sync: the box has not converged on the repository units; apply them with the root step in docs/runbook.md "Memory-vault sync"\033[0m\n' >&2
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
# Funnel"). deploy_funnel_check (lib/deploy-common.sh) turns any difference
# from it into the `funnel` host step counted above.
say "public Funnel (host fact, report-only)"
deploy_funnel_check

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
  ENV_FILE="${EDGE_ENV_FILE}" bash "${REPO_DIR}/scripts/deploy-edge.sh" check || EDGE_CHECK_STATUS=$?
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
