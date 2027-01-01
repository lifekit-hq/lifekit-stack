# shellcheck shell=bash
# scripts/lib/deploy-common.sh — config defaults and helpers shared by
# scripts/deploy.sh, scripts/deploy-openclaw.sh and scripts/deploy-project.sh.
#
# Sourced, never executed. Sourcing it a second time is a no-op, so each
# script sources it without resetting the step name or the queued failures.

[[ -z "${_LIFEKIT_DEPLOY_COMMON:-}" ]] || return 0
_LIFEKIT_DEPLOY_COMMON=1
# shellcheck source=scripts/lib/docker-inspect-listed.sh
source "$(dirname "${BASH_SOURCE[0]}")/docker-inspect-listed.sh"
# shellcheck source=scripts/lib/deploy-lock.sh
source "$(dirname "${BASH_SOURCE[0]}")/deploy-lock.sh"
# shellcheck source=scripts/lib/env-files.sh
source "$(dirname "${BASH_SOURCE[0]}")/env-files.sh"

REPO_DIR="${REPO_DIR:-/srv/lifekit-stack}"
# Each compose project interpolates only its own env file, which
# scripts/secrets/render-stack-env.sh writes with the keys
# scripts/secrets/env-files.txt routes to it; a project never sees another's
# secrets. Every compose call and every read of a project's settings below
# takes its project's file.
# shellcheck disable=SC2034  # used by the scripts that source this file
PLATFORM_ENV_FILE="$(env_file_of compose)"
OPENCLAW_ENV_FILE="$(env_file_of openclaw)"
IDENTITY_ENV_FILE="$(env_file_of identity)"
EDGE_ENV_FILE="$(env_file_of edge)"
WGER_ENV_FILE="$(env_file_of wger)"
LEARN_MCP_ENV_FILE="$(env_file_of learn-mcp)"
MEMORY_MCP_ENV_FILE="$(env_file_of memory-mcp)"
BUGSINK_ENV_FILE="$(env_file_of bugsink)"
REMINDER_BOT_ENV_FILE="$(env_file_of reminder-bot)"
OPENCLAW_CONFIG_DIR="${OPENCLAW_CONFIG_DIR:-/srv/openclaw/config}"
# Outside the state dir: the full pre-bump archives (deploy-openclaw.sh build phase).
OPENCLAW_BACKUP_DIR="${OPENCLAW_BACKUP_DIR:-$(dirname "${OPENCLAW_CONFIG_DIR}")/backups}"
# shellcheck disable=SC2034  # used by the scripts that source this file
COMPOSE_FILE="${REPO_DIR}/compose/docker-compose.yml"
# OpenClaw (gateway, cli, google-workspace-mcp) is its own compose project,
# apart from the platform project in COMPOSE_FILE. Every OpenClaw compose call
# goes through openclaw_compose, so the project name, file and env file are
# decided in one place.
OPENCLAW_PROJECT="openclaw"
OPENCLAW_COMPOSE_FILE="${REPO_DIR}/compose/openclaw/docker-compose.yml"
# The gateway's auth mode picks the compose shape. In `token` mode (today's,
# and every fresh host's) the gateway publishes 127.0.0.1:18789 and holds the
# shared token. In `trusted-proxy` mode (OpenClaw behind the sign-in gate,
# docs/runbook.md "OpenClaw behind the sign-in gate") the gateway refuses to
# start while any shared token is configured, and only the edge may reach it,
# so compose/openclaw/trusted-proxy.yml blanks the token, adds the local
# password and drops the published port. The mode is read from the live
# openclaw.json on every call, so the deploy follows whatever the operator's
# cutover or rollback left there; OPENCLAW_COMPOSE_AUTH_MODE overrides it.
OPENCLAW_TRUSTED_PROXY_FILE="${OPENCLAW_TRUSTED_PROXY_FILE:-${REPO_DIR}/compose/openclaw/trusted-proxy.yml}"
openclaw_auth_mode() {
  if [[ -n "${OPENCLAW_COMPOSE_AUTH_MODE:-}" ]]; then
    printf '%s\n' "${OPENCLAW_COMPOSE_AUTH_MODE}"
    return 0
  fi
  python3 - "${OPENCLAW_CONFIG_DIR}/openclaw.json" <<'PY'
import json, re, sys
path = sys.argv[1]
try:
    with open(path) as f:
        raw = f.read()
except FileNotFoundError:  # first deploy: onboard writes a token-mode config
    print("token")
    sys.exit()
except OSError as e:
    print(f"cannot read {path} ({e.strerror}); run as the deploy account (lifekit) or root", file=sys.stderr)
    sys.exit(1)
try:
    mode = ((json.loads(raw).get("gateway") or {}).get("auth") or {}).get("mode")
except ValueError:  # a hand edit left JSON5; the mode string is still there
    mode = "trusted-proxy" if re.search(r"""["']?mode["']?\s*:\s*["']trusted-proxy["']""", raw) else None
print("trusted-proxy" if mode == "trusted-proxy" else "token")
PY
}
# Full verified backup of the state before a version-changing OpenClaw deploy
# stops the gateway: openclaw_full_backup <running version> <built version>.
openclaw_full_backup() {
  local UPGRADE_BACKUP_NAME old
  # The one full, verified copy of the state that matches the old release: the
  # rollback after a migrating bump restores it with the :prev image
  # (docs/runbook.md "Rolling back OpenClaw"). `backup create` is built to run
  # while the gateway serves, so it runs before the stop and adds no downtime.
  # The archive goes to a host folder outside the state dir (mounted only for
  # this run, so it never lands in a later backup or rehearsal copy); a failed
  # backup or verify stops the deploy with the gateway untouched. One archive
  # FILE path per run: backup create refuses to overwrite an existing one.
  say "OpenClaw ${1} -> ${2}: full verified backup of the state, gateway still serving"
  mkdir -p "${OPENCLAW_BACKUP_DIR}"
  UPGRADE_BACKUP_NAME="openclaw-full-${1}-to-${2}-$(date -u +%Y%m%dT%H%M%SZ).tar.gz"
  # OpenClaw's backup docs: a file that changes during the backup can fail the
  # command, and the answer is to retry it. One retry, after removing the
  # partial archive, before refusing.
  # It runs on lifekit-openclaw:prev, the release being left (just built from
  # the running image): the release that writes the archive is the one that
  # restores it. Workspaces stay out, as in the restore steps: a bump migrates
  # config and databases, and the restore keeps the newest workspaces.
  upgrade_backup_once() {
    OPENCLAW_GATEWAY_IMAGE=lifekit-openclaw:prev openclaw_compose \
      run --rm --no-deps -T -v "${OPENCLAW_BACKUP_DIR}:/backups" --entrypoint openclaw openclaw-gateway \
        backup create --verify --no-include-workspace --output "/backups/${UPGRADE_BACKUP_NAME}"
  }
  if ! upgrade_backup_once; then
    rm -f "${OPENCLAW_BACKUP_DIR}/${UPGRADE_BACKUP_NAME}"
    say "the full state backup failed; retrying once"
    if ! upgrade_backup_once; then
      rm -f "${OPENCLAW_BACKUP_DIR}/${UPGRADE_BACKUP_NAME}"
      echo "OpenClaw ${1} -> ${2}: the full state backup failed or did not verify twice (output above). Refusing to migrate without a rollback point; the gateway was not touched." >&2
      return 1
    fi
  fi
  # Keep the last two full archives (this one and the one before it).
  # shellcheck disable=SC2012  # names are ours: letters, digits, dots, dashes
  ls -1t "${OPENCLAW_BACKUP_DIR}"/openclaw-full-*.tar.gz 2>/dev/null | tail -n +3 | while read -r old; do
    say "removing older full backup ${old##*/}"
    rm -f -- "${old}"
  done || true
}

openclaw_compose() {
  local mode files=(-f "${OPENCLAW_COMPOSE_FILE}")
  mode="$(openclaw_auth_mode)" || return 1
  if [[ "${mode}" == "trusted-proxy" ]]; then
    files+=(-f "${OPENCLAW_TRUSTED_PROXY_FILE}")
  fi
  # The ISO week rebuilds the signed-in browser's image weekly (the deploy
  # workflow's Monday run is what makes it happen).
  KIT_BROWSER_BUILD_WEEK="$(date -u +%G-W%V)" \
    docker compose -p "${OPENCLAW_PROJECT}" --env-file "${OPENCLAW_ENV_FILE}" "${files[@]}" "$@"
}

# The cross-project seam: every compose project in this repo that talks across
# a project boundary (platform, openclaw, edge, learn-mcp) declares it
# external, and so do the product projects deployed from their own repos.
# This repo owns it: created here, before the OpenClaw prepare phase's onboard
# `run` and every `up`, by every script that runs an `up` of a project that
# declares it (deploy.sh and deploy-openclaw.sh, and deploy-project.sh for learn-mcp and memory-mcp). A plain bridge with Docker's default address pool,
# neither internal nor labelled, the shape the network has on the box.
# Created outside compose, so no compose project's `down` can remove it.
LIFEKIT_SHARED_NETWORK="lifekit-shared"
lifekit_shared_network_ensure() {
  docker network inspect "${LIFEKIT_SHARED_NETWORK}" >/dev/null 2>&1 \
    || docker network create "${LIFEKIT_SHARED_NETWORK}" >/dev/null
}
# The network between Grafana and error-door (compose/docker-compose.yml,
# compose/bugsink/docker-compose.yml) for the service-level alerts' webhook. Internal
# (no route out); only those two containers join it. Created by deploy.sh and
# deploy-project.sh bugsink, whichever runs first.
ERRORS_HOOK_NETWORK="errors-hook"
errors_hook_network_ensure() {
  docker network inspect "${ERRORS_HOOK_NETWORK}" >/dev/null 2>&1 \
    || docker network create --internal "${ERRORS_HOOK_NETWORK}" >/dev/null
}
# The one network between the edge's Traefik and the gateway
# (compose/edge/docker-compose.yml, compose/openclaw/docker-compose.yml).
# Internal (no route out), and Traefik's address on it is pinned: in
# trusted-proxy mode it is the gateway's only gateway.trustedProxies entry, so
# no other container can present a signed-in identity. Created once, before
# either project's `up`, like identity-oidc.
OPENCLAW_INGRESS_NETWORK="openclaw-ingress"
OPENCLAW_INGRESS_SUBNET="10.231.78.0/28"
OPENCLAW_INGRESS_IP_RANGE="10.231.78.8/29"
# shellcheck disable=SC2034  # used by deploy-trusted-proxies.sh and openclaw-sso.sh
OPENCLAW_EDGE_IP="10.231.78.2"
openclaw_ingress_network_ensure() {
  docker network inspect "${OPENCLAW_INGRESS_NETWORK}" >/dev/null 2>&1 \
    || docker network create --internal \
      --subnet "${OPENCLAW_INGRESS_SUBNET}" --ip-range "${OPENCLAW_INGRESS_IP_RANGE}" \
      "${OPENCLAW_INGRESS_NETWORK}" >/dev/null
}
# The one network between the OpenClaw gateway and wger's nginx
# (compose/wger/docker-compose.yml, compose/openclaw/docker-compose.yml), so Kit's
# wger client reaches http://wger-nginx-1:8080. Internal (no route out); nothing but
# those two containers joins it. Created once, before either project's `up`, by
# deploy-openclaw.sh (the gateway side) and deploy-project.sh wger.
WGER_GATEWAY_NETWORK="wger-gateway"
wger_gateway_network_ensure() {
  docker network inspect "${WGER_GATEWAY_NETWORK}" >/dev/null 2>&1 \
    || docker network create --internal "${WGER_GATEWAY_NETWORK}" >/dev/null
}
# The watch list of standing intents (docs/runbook.md, "The watch list: standing
# intents in scheduled runs"), copied to the one path Kit's today brief and
# needs-you digest and the ledger-pulse gate run it from. The gateway cannot see
# the repo, so a copy made on every deploy is the one that cannot go stale. A
# state dir with no agents yet has no store for it to read.
watch_list_install() {
  [ -d "${OPENCLAW_CONFIG_DIR}/agents" ] || return 0
  install -D -m 0755 "${REPO_DIR}/scripts/standing-intents/watch.py" \
    "${OPENCLAW_CONFIG_DIR}/gates/watch-list/watch.py"
  # The Sunday review's intents line runs ending.py from Kit's workspace, where
  # Kit's exec allowlist names it; it imports watch.py from the gates folder.
  [ -d "${OPENCLAW_CONFIG_DIR}/agents/kit/workspace" ] || return 0
  install -D -m 0755 "${REPO_DIR}/scripts/standing-intents/ending.py" \
    "${OPENCLAW_CONFIG_DIR}/agents/kit/workspace/scripts/standing-intents-ending.py"
}
# Kit's needs-you digest as a Lobster workflow (docs/runbook.md, "Lobster digest
# workflow"): the workflow file and a copy of the two skill scripts it calls, in
# one folder outside Kit's workspace. Kit can write its own skills folder, where
# the originals live, so the workflow calls only these copies and the
# lobster-gate lets only this one file run. The third script, watch.py, is the
# copy watch_list_install makes. Made on every deploy, like watch_list_install.
needs_you_workflow_install() {
  [ -d "${OPENCLAW_CONFIG_DIR}/agents" ] || return 0
  local dest="${OPENCLAW_CONFIG_DIR}/gates/needs-you-digest"
  install -D -m 0644 "${REPO_DIR}/scripts/needs-you-digest/needs-you-digest.lobster" \
    "${dest}/needs-you-digest.lobster"
  install -D -m 0755 "${REPO_DIR}/skills/needs-you/needs_you.py" "${dest}/needs_you.py"
  install -D -m 0755 "${REPO_DIR}/skills/secondmate-relay/needs-you-digest.mjs" \
    "${dest}/needs-you-digest.mjs"
}
# The copies of the vault pages Kit reads (scripts/vault-pages), which the
# gateway mounts read-only into Kit's workspace. Made on every deploy, gated or
# not, before anything runs the gateway's image, so the bind source exists and
# holds each page's current text. Between deploys lifekit-vault-pages.path
# copies a page when it is saved. A page not copied leaves Kit its last copy;
# the check after the `up` turns that red.
vault_pages_sync() {
  bash "${REPO_DIR}/scripts/vault-pages/vault-pages.sh" sync \
    || warn "vault pages: a page Kit reads was not copied (lines above); Kit reads its last copy (docs/runbook.md \"Kit's vault pages\")"
}
# True while the project's gateway container is running. OpenClaw >= 2026.10.2
# refuses CLI calls that read or write live gateway state from a one-shot
# `run --rm` container ("cannot verify Gateway ownership from this process
# (different PID namespace)"); those calls use `exec` into this container
# instead, and check this first so a missing gateway is a clear failure.
openclaw_gateway_running() {
  [[ -n "$(openclaw_compose ps -q --status running openclaw-gateway 2>/dev/null)" ]]
}

# Makes the image tag $1 names lifekit-openclaw:prev, carrying the keep label
# scripts/docker-prune-policy.sh skips (the value is the one there);
# deploy-openclaw.sh calls it on a version change. The label marks the
# rollback role, so it goes on here and not in the gateway Dockerfile, where
# every build would carry it and no other gateway tag would ever age out. An
# image's labels cannot change, so this builds a new image from $1 with only
# the label added: the same layers, the same config otherwise. BuildKit takes
# FROM by name only, and finds a local-only name in the image store without a
# pull.
openclaw_tag_prev() {
  printf 'FROM %s\nLABEL lifekit.keep=rollback\n' "$1" |
    docker build -q -t lifekit-openclaw:prev - >/dev/null
}

# The org identity provider (Logto + its Postgres) is compose project
# `identity` (compose/identity/), brought up by deploy.sh once its secret is
# in IDENTITY_ENV_FILE. Same one-place rule as openclaw_compose.
IDENTITY_PROJECT="identity"
IDENTITY_COMPOSE_FILE="${REPO_DIR}/compose/identity/docker-compose.yml"
identity_compose() {
  docker compose -p "${IDENTITY_PROJECT}" --env-file "${IDENTITY_ENV_FILE}" -f "${IDENTITY_COMPOSE_FILE}" "$@"
}

# The tailnet sign-in gate (Traefik + oauth2-proxy, an OIDC client of the
# identity project) is compose project `edge` (compose/edge/), brought up by
# deploy.sh once identity is up and the edge's secrets are in EDGE_ENV_FILE.
EDGE_PROJECT="edge"
EDGE_COMPOSE_FILE="${REPO_DIR}/compose/edge/docker-compose.yml"
edge_compose() {
  docker compose -p "${EDGE_PROJECT}" --env-file "${EDGE_ENV_FILE}" -f "${EDGE_COMPOSE_FILE}" "$@"
}

# The reminder bot (one Telegram long-polling worker) is compose project
# `reminder-bot` (compose/reminder-bot/). Its image is built by an operator
# (scripts/reminder-bot/build-image.sh), not by the deploy; the compose file
# takes the tag from REMINDER_BOT_TAG, which reminder_bot_compose sets from that script.
REMINDER_BOT_PROJECT="reminder-bot"
REMINDER_BOT_COMPOSE_FILE="${REPO_DIR}/compose/reminder-bot/docker-compose.yml"
REMINDER_BOT_BUILD="${REPO_DIR}/scripts/reminder-bot/build-image.sh"
reminder_bot_compose() {
  REMINDER_BOT_TAG="$(bash "${REMINDER_BOT_BUILD}" --tag)" \
    docker compose -p "${REMINDER_BOT_PROJECT}" --env-file "${REMINDER_BOT_ENV_FILE}" -f "${REMINDER_BOT_COMPOSE_FILE}" "$@"
}

# The workout manager (wger: app, nginx, Postgres, Redis) is compose project
# `wger` (compose/wger/, docs/runbook.md "Workout manager (wger)"), brought up
# by scripts/deploy-project.sh once WGER_SECRET_KEY and WGER_DB_PASSWORD are in WGER_ENV_FILE. Its
# public URL is the tailnet name on the Serve port, unless WGER_SITE_URL is set.
WGER_PROJECT="wger"
WGER_COMPOSE_FILE="${REPO_DIR}/compose/wger/docker-compose.yml"
WGER_PORT=8480
wger_compose() {
  docker compose -p "${WGER_PROJECT}" --env-file "${WGER_ENV_FILE}" -f "${WGER_COMPOSE_FILE}" "$@"
}
# Prints the site URL, or nothing when it cannot be decided.
wger_site_url() {
  local set name
  set="$(sed -nE "s/^[[:space:]]*WGER_SITE_URL=[\"']?([^\"']*)[\"']?[[:space:]]*\$/\1/p" "${WGER_ENV_FILE}" 2>/dev/null | head -1)"
  if [[ -n "${set}" ]]; then printf '%s\n' "${set}"; return 0; fi
  name="$(tailscale status --json 2>/dev/null | python3 -c '
import json, re, sys
try:
    name = json.load(sys.stdin)["Self"]["DNSName"].rstrip(".").lower()
except Exception:
    sys.exit()
if re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+", name):
    print(name)
' 2>/dev/null || true)"
  [[ -z "${name}" ]] || printf 'https://%s:%s\n' "${name}" "${WGER_PORT}"
}

# learn-mcp, the study coach's claude.ai connector (compose/learn-mcp/,
# docs/runbook.md "learn-mcp (the study coach's connector)"), is compose
# project `learn-mcp`, brought up by scripts/deploy-project.sh once LEARN_MCP_TOKEN is in
# LEARN_MCP_ENV_FILE. Until then the project is not touched: merging the files starts
# nothing.
LEARN_MCP_PROJECT="learn-mcp"
LEARN_MCP_COMPOSE_FILE="${REPO_DIR}/compose/learn-mcp/docker-compose.yml"
# Prometheus file_sd targets for it, rendered only while it runs
# (compose/observability/prometheus/prometheus.yml job `learn-mcp`). A static
# target for an absent service would fire the critical target-down alert.
# shellcheck disable=SC2034 # used by deploy-project.sh, which sources this file
LEARN_MCP_TARGETS_FILE="${REPO_DIR}/compose/observability/prometheus/learn-mcp-targets.json"
learn_mcp_compose() {
  docker compose -p "${LEARN_MCP_PROJECT}" --env-file "${LEARN_MCP_ENV_FILE}" -f "${LEARN_MCP_COMPOSE_FILE}" "$@"
}

# memory-mcp, the chat apps' one door into Infinitary (compose/memory-mcp/,
# docs/runbook.md "memory-mcp (the chat apps' connector)"), is compose project
# `memory-mcp`, brought up by scripts/deploy-project.sh once MEMORY_MCP_TOKEN is in MEMORY_MCP_ENV_FILE and
# its relay key is installed. Until then the project is not touched.
MEMORY_MCP_PROJECT="memory-mcp"
MEMORY_MCP_COMPOSE_FILE="${REPO_DIR}/compose/memory-mcp/docker-compose.yml"
# shellcheck disable=SC2034 # used by deploy-project.sh, which sources this file
MEMORY_MCP_TARGETS_FILE="${REPO_DIR}/compose/observability/prometheus/memory-mcp-targets.json"
memory_mcp_compose() {
  docker compose -p "${MEMORY_MCP_PROJECT}" --env-file "${MEMORY_MCP_ENV_FILE}" -f "${MEMORY_MCP_COMPOSE_FILE}" "$@"
}

# The error tracker and its door (compose/bugsink/, docs/runbook.md "Error
# tracker and its door"), compose project `bugsink`, brought up by
# scripts/deploy-project.sh once BUGSINK_SECRET_KEY is in BUGSINK_ENV_FILE and
# the door's relay key is installed. Until then the project is not touched.
BUGSINK_PROJECT="bugsink"
BUGSINK_COMPOSE_FILE="${REPO_DIR}/compose/bugsink/docker-compose.yml"
# shellcheck disable=SC2034 # used by deploy-project.sh, which sources this file
BUGSINK_TARGETS_FILE="${REPO_DIR}/compose/observability/prometheus/bugsink-targets.json"
bugsink_compose() {
  docker compose -p "${BUGSINK_PROJECT}" --env-file "${BUGSINK_ENV_FILE}" -f "${BUGSINK_COMPOSE_FILE}" "$@"
}

# CURRENT_STEP is read by the callers' EXIT traps.
# shellcheck disable=SC2034
CURRENT_STEP="startup"
DEPLOY_FAILURES=()
# shellcheck disable=SC2034
say() { CURRENT_STEP="$*"; printf '\n\033[1;34m→ %s\033[0m\n' "$*"; }
# Post-deploy assertions do not abort mid-flight (a half-deployed box is
# worse than a deployed one with a red log); they queue here and fail the
# run at the end so CI goes red and the log says exactly what is wrong.
fail_later() { DEPLOY_FAILURES+=("$*"); printf '\033[1;31m✗ %s\033[0m\n' "$*" >&2; }
warn() { printf '\033[1;33m! %s\033[0m\n' "$*" >&2; }

# The learning page's own directory is the one read-write vault bind of the
# gateway, the CLI and learn-mcp (issue 918). docker compose would create a
# missing bind source empty and root-owned inside the vault, so the deploy
# creates it as the vault's owner first. A missing page only costs learnclaw's
# record, with a warning; every phase still runs.
learning_dir_ensure() {
  local dir="${LIFEKIT_LIFE_DIR:-/srv/memory}/domains/learning"
  if ! mkdir -p "${dir}"; then
    fail_later "learning record: could not create ${dir}, the gateway's read-write bind (docs/runbook.md \"Actor data contracts\", the learning page's directory)"
  elif [[ ! -f "${dir}/learning.md" ]]; then
    warn "learning record: ${dir}/learning.md is missing; learnclaw's record writes fail until the page moves there (docs/runbook.md \"Actor data contracts\", the learning page's directory)"
  fi
}

# Resets the checkout to the commit being deployed. DEPLOY_REF pins it to the
# commit the workflow started from (deploy.sh's "Pull latest" explains why);
# unset, it follows the remote's default branch. With `--forward-only` the
# checkout is never moved backward: the workflows of the platform and of each
# project are not ordered against each other, so one pinned to an older commit
# can start after another has already put a newer one on disk, and resetting to
# the older one would put older platform files and host-timer scripts back.
# `--exact` (deploy.sh) resets to the ref whatever HEAD is.
deploy_pull_ref() {
  local default ref
  default="$(git remote show origin | sed -n 's/.*HEAD branch: //p' | head -1)"
  default="${default:-main}"
  git fetch -q origin "${default}"
  ref="${DEPLOY_REF:-origin/${default}}"
  # Only a HEAD that is itself on the default branch counts as newer: a box
  # left on an unmerged commit must go back to the pinned one, never run it.
  if [[ "${1:-}" == --forward-only ]] \
    && git merge-base --is-ancestor "${ref}" HEAD 2>/dev/null \
    && git merge-base --is-ancestor HEAD "origin/${default}" 2>/dev/null; then
    say "checkout already at or past ${ref:0:7}; not moving it back"
    ref=HEAD
  fi
  git reset -q --hard "${ref}"
  deploy_repo_share
}

# The checkout's .git is written by two accounts: the deploy account
# (LIFEKIT_USER) and the admin account, a member of its group
# (bootstrap-vps.sh). Each writes under its own umask, and the deploy runner's
# is 022, so without core.sharedRepository a directory or file one account's
# git creates is not group-writable, and the other account's next fetch cannot
# add objects to it (git unpack-objects fails) or rewrite FETCH_HEAD. With
# core.sharedRepository=group git itself makes each directory it creates 2775
# and each file it creates group-writable, whichever account runs it. This sets
# the key and brings what is already there to the same modes. It runs after the
# pull: git leaves a FETCH_HEAD it creates to the umask, and the next account's
# fetch rewrites that file in place. As the deploy account it can change only
# the paths it owns, which is every path while deploy_check_repo_owner passes.
deploy_repo_share() {
  local git_dir="${REPO_DIR}/.git" uid rc=0
  # A checkout whose .git is a file (a linked worktree) has no object store of its own.
  [[ -d "${git_dir}" ]] || return 0
  if [[ "$(git -C "${REPO_DIR}" config --get core.sharedRepository || true)" != group ]]; then
    git -C "${REPO_DIR}" config core.sharedRepository group || rc=1
  fi
  uid="$(id -u)"
  find "${git_dir}" -type d -user "${uid}" ! -perm 2775 -exec chmod 2775 {} + || rc=1
  # Objects and packs are read-only (0444) and stay so, as git leaves them.
  find "${git_dir}" -type f -user "${uid}" -perm -u+w ! -perm -g+w -exec chmod g+w {} + || rc=1
  # What stops this, such as a directory another account made unreadable, is
  # what deploy_check_repo_owner fails the run on, so here it costs a warning
  # and never the deploy.
  ((rc == 0)) || warn "checkout sharing: ${git_dir} is not fully shared (lines above); see docs/runbook.md \"Shared checkout\""
}

# deploy_check_repo_owner: every path in the checkout's .git belongs to the
# deploy account. A path another account owns means git ran in the checkout as
# that account. The sharing keeps the fetch working past such a path, but
# deploy_repo_share can bring only the deploy account's own paths back to the
# shared modes, so the run fails to have the account mix undone.
deploy_check_repo_owner() {
  local git_dir="${REPO_DIR}/.git" owner="${LIFEKIT_USER:-lifekit}" found
  [[ -d "${git_dir}" ]] || return 0
  # find's own errors, such as an unreadable directory or an unknown account,
  # count as findings: either way the deploy account cannot vouch for the tree.
  found="$(find "${git_dir}" -not -user "${owner}" 2>&1)" || true
  if [[ -n "${found}" ]]; then
    head -n 10 <<<"${found}" | sed 's/^/  /' >&2
    fail_later "checkout ownership: find ${git_dir} -not -user ${owner} printed $(grep -c '' <<<"${found}") line(s), first ones above; git ran in the checkout as another account. As root: sudo chown -R ${owner}:${owner} ${git_dir}, and run git there only as sudo -n -u ${owner} git (docs/runbook.md \"Shared checkout\")"
  fi
}

# deploy_export_release <path> [<path> ...]: LIFEKIT_RELEASE, the release every service
# of this deploy names in its error reports (compose files read it as
# ${LIFEKIT_RELEASE}): the newest commit that touched the paths. `.` gives the
# commit the deploy runs; a deploy that runs on every merge (the platform) names
# what its services are built from, so a merge that changes none of it does not
# change their environment and so recreate them.
deploy_export_release() {
  LIFEKIT_RELEASE="$(git -C "${REPO_DIR}" log -1 --format=%H -- "$@")"
  export LIFEKIT_RELEASE
}

# deploy_require_env_file <file> [<file> ...]: the env files this deploy reads.
deploy_require_env_file() {
  local f missing=()
  for f in "$@"; do
    [[ -f "${f}" ]] || missing+=("${f}")
  done
  if ((${#missing[@]})); then
    echo "Missing ${missing[*]}. Render the env files from the master secrets boundary:" >&2
    echo "  sudo bash scripts/secrets/render-stack-env.sh" >&2
    exit 1
  fi
}

# Private, empty Docker config for every docker call from here on. The
# dashboard and devclaw deploy jobs `docker login ghcr.io` with their
# job-scoped GITHUB_TOKEN into the shared lifekit config and never log out;
# once that token expires every ghcr pull through that config fails with
# "failed to fetch oauth token: denied" (2026-09-15/16). All images this
# stack pulls are public, so anonymous pulls are enough. The caller's EXIT
# trap removes DEPLOY_DOCKER_CONFIG.
#
# Buildx's default provenance attestation wraps every build's output in a
# fresh manifest list carrying a build timestamp, so even a 100%-cache-hit
# rebuild (no Dockerfile/context/base-image change) gets a new top-level
# digest and `up -d --build` recreates the container on every deploy
# (lifekit-stack fm/ls-deploy-no-rebuild investigation: CI runs
# 36536047624/36474931829/36452583710/36550718880 each showed every layer
# CACHED yet a new attestation + manifest list every time). Suppressing it
# here - rather than a compose-file `build.provenance: false` key - because
# the GitHub-hosted CI runner's older docker compose rejects that key as an
# unknown schema property (#221); this env var is honored by `docker compose
# build`/`up --build` themselves (verified with a throwaway-tag build, not
# just bare `docker buildx build`), covering both the gateway build in
# deploy-openclaw.sh and deploy.sh's `up -d --build`.
deploy_private_docker_config() {
  DEPLOY_DOCKER_CONFIG="$(mktemp -d)"
  export DOCKER_CONFIG="${DEPLOY_DOCKER_CONFIG}"
  export BUILDX_NO_DEFAULT_ATTESTATIONS=1
}

# Recreate a project's running containers that predate the daemon's log-opts
# (scripts/docker-builder-gc.sh, docs/runbook.md "Applying the Docker builder
# cache cap"). Log opts apply at container creation only, so after the operator
# restarts dockerd with them a container keeps its old log config until
# something recreates it, and `up` alone never does when its compose config is
# unchanged. Called right after a project's own `up`, in the deploy's project
# order, with the compose function that brought it up; optional service names
# limit the candidates (the edge's traefik-only path). A container without the
# log tag is recreated only once a container created now would get it
# (`--log-opts-live`, asked once per deploy): before the restart, recreating
# changes nothing, so the deploy prints the gap and moves on. Once every
# container carries the tag this is one `docker ps` per project and no-op.
DEPLOY_LOG_OPTS_LIVE=""
recreate_predating_log_opts() {
  local project="$1" compose_fn="$2" ids services live_status=0
  shift 2
  ids="$(docker ps -q --filter "label=com.docker.compose.project=${project}" \
    --filter "label=com.docker.compose.oneoff=False" 2>/dev/null || true)"
  [[ -n "${ids}" ]] || return 0
  # shellcheck disable=SC2086 # one id per word
  mapfile -t services < <(docker_inspect_listed ${ids} 2>/dev/null | python3 -c '
import json, sys
only = set(sys.argv[1:])
for c in json.load(sys.stdin):
    log = c["HostConfig"]["LogConfig"]
    svc = (c["Config"].get("Labels") or {}).get("com.docker.compose.service")
    if log.get("Type") == "json-file" and "tag" not in (log.get("Config") or {}) \
            and svc and (not only or svc in only):
        print(svc)' "$@" 2>/dev/null | sort -u)
  ((${#services[@]})) || return 0
  if [[ -z "${DEPLOY_LOG_OPTS_LIVE}" ]]; then
    bash "${REPO_DIR}/scripts/docker-builder-gc.sh" --log-opts-live || live_status=$?
    DEPLOY_LOG_OPTS_LIVE="${live_status}"
  fi
  if [[ "${DEPLOY_LOG_OPTS_LIVE}" != 0 ]]; then
    warn "${project}: ${services[*]} predate the daemon's log opts, and the running daemon does not apply them yet; not recreated (docs/runbook.md \"Applying the Docker builder cache cap\")"
    return 0
  fi
  say "${project}: recreating ${services[*]} for the daemon's log opts (created before them)"
  "${compose_fn}" up -d --no-deps --force-recreate "${services[@]}" \
    || fail_later "${project}: recreating ${services[*]} for the daemon's log opts failed (output above)"
}

# A compose service that reads a bind-mounted file only when it starts names
# that file in its `lifekit.config-files` label: paths relative to the compose
# file's folder, space-separated. `up -d` recreates a service only when its
# compose definition changes, never when a mounted file's content does (nor
# for a top-level `configs:` file), and a single-file bind mount keeps the old
# inode after git replaces the file; a merged edit would sit unread until an
# unrelated recreate. Git rewrites a file only when its content changes, so a
# declared file newer than the container's start is one it has not read.
# Call after the project's `up -d`; a container `up` just made is newer than
# every file and is left alone, and one removed since the listing is skipped.
# A service that depends on a recreated one with
# `restart: true` is recreated with it: Compose restarts such a dependent only
# when the same `up` includes it, which --no-deps prevents, and wger's nginx
# resolves `web` once at start, so it would keep proxying to the removed
# container. scripts/tests/test_recreate_on_config_change.py fails for a
# mounted repo file that no label declares and no reload covers.
recreate_on_config_change() {
  local project="$1" compose_fn="$2" ids stale services dependents also
  ids="$(docker ps -q --filter "label=com.docker.compose.project=${project}" \
    --filter "label=com.docker.compose.oneoff=False" \
    --filter "label=lifekit.config-files" 2>/dev/null || true)"
  [[ -n "${ids}" ]] || return 0
  # shellcheck disable=SC2086 # one id per word
  if ! stale="$(docker_inspect_listed ${ids} | python3 -c '
import json, os, sys
from datetime import datetime

bad = []
for c in json.load(sys.stdin):
    labels = c["Config"].get("Labels") or {}
    svc = labels.get("com.docker.compose.service")
    base = labels.get("com.docker.compose.project.working_dir", "")
    for rel in labels.get("lifekit.config-files", "").split():
        path = os.path.join(base, rel)
        if not os.path.isfile(path):
            bad.append(f"{svc}: {path}")
        elif os.stat(path).st_mtime > datetime.fromisoformat(c["State"]["StartedAt"]).timestamp():
            print(svc)
for b in bad:
    print(f"lifekit.config-files names a missing file - {b}", file=sys.stderr)
sys.exit(1 if bad else 0)')"; then
    fail_later "${project}: could not check the lifekit.config-files of its services (output above)"
  fi
  mapfile -t services < <(sort -u <<<"${stale}" | sed '/^$/d')
  ((${#services[@]})) || return 0
  if ! dependents="$("${compose_fn}" config --format json | python3 -c '
import json, sys

services = json.load(sys.stdin).get("services") or {}
todo = sys.argv[1:]
seen = set(todo)
while todo:
    parent = todo.pop()
    for name, svc in services.items():
        if name not in seen and ((svc.get("depends_on") or {}).get(parent) or {}).get("restart"):
            seen.add(name)
            todo.append(name)
            print(name)' "${services[@]}")"; then
    fail_later "${project}: could not read which services restart with ${services[*]} (output above)"
    dependents=""
  fi
  mapfile -t also < <(sed '/^$/d' <<<"${dependents}" | sort)
  say "${project}: recreating ${services[*]}: a mounted config file changed since it started"
  ((${#also[@]} == 0)) || echo "${project}: also recreating ${also[*]}, which depend on it with restart: true"
  "${compose_fn}" up -d --no-deps --force-recreate "${services[@]}" "${also[@]}" \
    || fail_later "${project}: recreating ${services[*]} ${also[*]} for a changed config file failed (output above)"
}

# deploy_funnel_check: compare the live Funnel with compose/edge/funnel.json
# (scripts/funnel/install-funnel.sh --check, read-only, any account). Applying
# it needs root, since tailscaled takes a path handler from root only, so it is
# the `funnel` host step, which installed-behind.sh lists whenever the
# declaration changed on main after its last apply. A declared path that is
# not public, Funnel off on a declared port, anything public that is not
# declared, or another target behind a path adds the same step to
# ${INSTALLED_STEPS} and counts it in ${HOST_STEPS}, so the deploy ends in
# "needs host step" and the step reaches the inbox: a hand-run `tailscale
# serve` that drops a path or turns Funnel off is never a silent green deploy.
# A check that cannot read either side only warns.
deploy_funnel_check() {
  local status=0 count
  local command="sudo bash ${LIFEKIT_STACK_DIR:-/srv/lifekit-stack}/scripts/funnel/install-funnel.sh"
  bash "${REPO_DIR}/scripts/funnel/install-funnel.sh" --check || status=$?
  if [[ "${status}" == 0 ]]; then
    return 0
  elif [[ "${status}" != 1 ]]; then
    warn "public Funnel: could not compare the live Funnel with compose/edge/funnel.json (lines above); drift undetermined"
    return 0
  fi
  printf '\033[1;31m✗ public Funnel: the live Funnel differs from compose/edge/funnel.json (lines above); see docs/runbook.md "Public Funnel"\033[0m\n' >&2
  count="$(python3 - "${INSTALLED_STEPS}" "${HOST_STEPS}" "${command}" << 'PY'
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
  )" || count=""
  if [[ "${count}" =~ ^[0-9]+$ ]]; then
    HOST_STEPS="${count}"
  else
    warn "public Funnel: could not record its host step in the deploy state"
  fi
}
