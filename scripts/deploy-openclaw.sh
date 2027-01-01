#!/usr/bin/env bash
# deploy-openclaw.sh - the OpenClaw deploy: run on the VPS by
# .github/workflows/deploy-openclaw.yml, apart from the platform's deploy.sh, so
# a failure here is OpenClaw's red run and never the platform's.
#
# Run directly it pulls, decides the gate and runs the body in
# scripts/lib/openclaw-deploy.sh: the seven phases below in order, around
# OpenClaw's checks. Sourced it only defines the phases (the tests do).
#
#   prepare    claw state move, memory-audit sync, onboard (first deploy only),
#              gateway.trustedProxies
#   modules    defaults/modules.yaml -> the vault's system/modules.yaml
#   build      build the gateway image; on a version change, migrate its state
#   up         move the services out of the platform project (once), `up -d`
#              the openclaw project, recreate a service whose config changed
#   configure  state-dir plugins, platform.patch.json, gateway secrets
#   post-up    cli reattach, stuck sessions, skills, agents, persona blocks,
#              doctor / health / channels status
#   smoke      one real agent turn per runtime, then the post-upgrade smoke
#
# Re-runnable. Idempotent. Takes the host lock (scripts/lib/deploy-lock.sh).

_oc_lib="$(dirname "$(readlink -f "${BASH_SOURCE[0]}" 2>/dev/null || echo "${BASH_SOURCE[0]}")")/lib"
for _oc_file in deploy-common openclaw-paths deploy-state openclaw-deploy openclaw-session-delete; do
  # shellcheck source=/dev/null
  source "${_oc_lib}/${_oc_file}.sh"
done

# ─── The platform project's copies of the OpenClaw services ─────────────────
#
# Until 2026-09-30 openclaw-gateway, openclaw-cli and google-workspace-mcp ran
# in the platform compose project (COMPOSE_FILE's, `compose` on the box).
# They run in their own project now (OPENCLAW_PROJECT, compose/openclaw/),
# and the deploy that first brings that project up has to take the old
# containers down first: the old gateway holds 127.0.0.1:18789 and the same
# state dir, so the two must never run together. Found by compose project +
# service label, never by container name, so nothing else can match; the
# platform project is never `up --remove-orphans`ed for this, since that
# would also take any other orphan it finds. The cli (one-off `run`
# containers included) goes first, since it lives in the gateway's network
# namespace. On every later deploy the lookup finds nothing and this does
# nothing.
OPENCLAW_SERVICES=(openclaw-cli openclaw-gateway google-workspace-mcp)
# Sets OPENCLAW_PLATFORM_PROJECT once; call it outside a $(...) subshell so
# the value sticks.
openclaw_resolve_platform_project() {
  if [[ -z "${OPENCLAW_PLATFORM_PROJECT:-}" ]]; then
    OPENCLAW_PLATFORM_PROJECT="$(docker compose --env-file "${PLATFORM_ENV_FILE}" -f "${COMPOSE_FILE}" config --format json \
      | python3 -c 'import json, sys; print(json.load(sys.stdin)["name"])')"
  fi
}
# Container ids of one OpenClaw service still held by the platform project.
openclaw_legacy_ids() {
  openclaw_resolve_platform_project
  # A platform project that is itself named `openclaw` would match this
  # project's own containers; nothing is legacy then.
  [[ "${OPENCLAW_PLATFORM_PROJECT}" != "${OPENCLAW_PROJECT}" ]] || return 0
  docker ps -a -q \
    --filter "label=com.docker.compose.project=${OPENCLAW_PLATFORM_PROJECT}" \
    --filter "label=com.docker.compose.service=$1"
}
openclaw_cutover() {
  local svc ids
  openclaw_resolve_platform_project
  for svc in "${OPENCLAW_SERVICES[@]}"; do
    ids="$(openclaw_legacy_ids "${svc}")"
    [[ -n "${ids}" ]] || continue
    say "cutover: removing ${svc} from compose project ${OPENCLAW_PLATFORM_PROJECT} (it runs in project ${OPENCLAW_PROJECT} now)"
    # shellcheck disable=SC2086  # one container id per word
    docker stop ${ids} >/dev/null
    # shellcheck disable=SC2086
    docker rm ${ids} >/dev/null
  done
}

# The Google Workspace connectors bind-mount a host folder for their refresh
# tokens (/home/app/.google_workspace_mcp/credentials). When that folder is
# missing at `up`, Docker creates it root-owned, the connector (uid 1000, `app`)
# cannot write its credentials check and exits at start - the critical
# "container exited abnormally" alert (issue 495, the fleet connector's first
# deploy). The deploy account has no sudo, so a throwaway container from the
# connector's own image creates the folder (and re-owns a root-owned one a
# failed first start left) for `app`, 0700, the same state
# scripts/google-mcp-bootstrap.sh leaves. The folders are read from the
# resolved compose config, so a new connector service is covered by its mount
# alone. A folder the connector can already write is not touched; a failure
# warns and lets `up` go on (the connector then alerts as before).
openclaw_google_creds_dirs() {
  openclaw_compose config --format json 2>/dev/null | python3 -c '
import json, sys

for svc in json.load(sys.stdin).get("services", {}).values():
    for vol in svc.get("volumes") or []:
        src = vol.get("source", "")
        if (
            vol.get("type") == "bind"
            and vol.get("target") == "/home/app/.google_workspace_mcp/credentials"
            and src.startswith("/")
        ):
            print(src + "\t" + svc.get("image", ""))
'
}
openclaw_ensure_google_creds_dirs() {
  local rows src image root
  rows="$(openclaw_google_creds_dirs)" || { warn "google credentials folders: compose config unreadable, skipping"; return 0; }
  while IFS=$'\t' read -r src image; do
    [[ -n "${src}" && -n "${image}" ]] || continue
    if [[ -d "${src}" && -w "${src}" ]]; then
      continue
    fi
    # Two levels up (/srv for /srv/<connector>/credentials): the connector's
    # own folder may not exist either.
    root="$(dirname "$(dirname "${src}")")"
    say "google connector credentials folder ${src} is missing or not writable: creating it for the connector's app user"
    if ! docker run --rm --user 0:0 --entrypoint sh -v "${root}:/host" "${image}" \
      -c 'install -d -o app -g app -m 0700 "/host/$1"' sh "${src#"${root}"/}"; then
      warn "google connector credentials folder ${src}: could not create it (the connector will fail its start check)"
    fi
  done <<<"${rows}"
}

# The connectors run upstream's single-user mode: USER_GOOGLE_EMAIL names the
# account whose stored grant (<address>.json in the credentials folder) every
# call uses. Left empty, upstream 2.1.0 keeps user_google_email a required
# argument of every tool and fills nothing in, so every call from a caller that
# leaves it out - the document door, and every agent rule here - is refused
# with "user_google_email Missing required argument", visible only in the
# connector's own log. An empty OAuth client hides the grant from the expiry watch
# (scripts/openclaw-auth/grant_refresh.py reads it as unset) and leaves no
# client for a new sign-in. So once a connector holds a stored grant, all three
# must resolve: a value still missing from the master file fails the deploy; one
# the master file has but the rendered env lacks warns with the render step,
# the state between a merged master change and its render. Output names
# services and variables only, never an address or a value. A connector with no
# grant yet is the documented state before its sign-in and is left alone.
openclaw_check_google_identity() {
  local findings kind msg
  findings="$(python3 -c '
import json, os, re, sys

KEYS = {
    "USER_GOOGLE_EMAIL": "every tool call is refused with user_google_email Missing required argument",
    "GOOGLE_OAUTH_CLIENT_ID": "the expiry watch cannot test its grant and no new sign-in can start",
    "GOOGLE_OAUTH_CLIENT_SECRET": "the expiry watch cannot test its grant and no new sign-in can start",
}
TARGET = "/home/app/.google_workspace_mcp/credentials"
try:
    resolved = json.loads(sys.stdin.read()).get("services") or {}
except ValueError:
    print("warn\tgoogle connector identity: compose config unreadable, not checked")
    sys.exit(0)
try:
    with os.fdopen(3) as raw_in:
        raw = json.loads(raw_in.read()).get("services") or {}
except (OSError, ValueError):
    raw = {}
try:
    with open(sys.argv[1]) as master_in:
        master = {line.split("=", 1)[0] for line in master_in if "=" in line}
except OSError:
    master = set()
for name, svc in sorted(resolved.items()):
    src = next(
        (
            v.get("source", "")
            for v in svc.get("volumes") or []
            if v.get("type") == "bind" and v.get("target") == TARGET
        ),
        "",
    )
    if not src.startswith("/"):
        continue
    try:
        grants = {f for f in os.listdir(src) if f.endswith(".json")}
    except OSError:
        print(f"warn\t{name}: credentials folder unreadable, identity not checked")
        continue
    if not grants:
        continue
    env = svc.get("environment") or {}
    raw_env = (raw.get(name) or {}).get("environment") or {}
    for key, harm in KEYS.items():
        if env.get(key):
            continue
        m = re.search(r"\$\{([A-Za-z_][A-Za-z0-9_]*)", str(raw_env.get(key, "")))
        var = m[1] if m else key
        if var in master:
            print(
                f"warn\t{name}: {var} is in the master file but not in the rendered env;"
                " render it (sudo bash scripts/secrets/render-stack-env.sh), then redeploy"
            )
        else:
            print(
                f"fail\t{name} holds a stored Google grant but its {key} is empty, so {harm}:"
                f" set {var} in the master file (docs/google-mcp-setup.md)"
            )
    email = env.get("USER_GOOGLE_EMAIL")
    if email and email + ".json" not in grants:
        print(
            f"fail\t{name}: USER_GOOGLE_EMAIL names no stored grant in its credentials"
            " folder, so every call asks for a new sign-in (docs/google-mcp-setup.md)"
        )
' "${REPO_DIR}/secrets/lifekit.env.sops" \
    < <(openclaw_compose config --format json 2>/dev/null) \
    3< <(openclaw_compose config --no-interpolate --format json 2>/dev/null))" || {
    warn "google connector identity: the check could not run"
    return 0
  }
  while IFS=$'\t' read -r kind msg; do
    case "${kind}" in
      fail) fail_later "${msg}" ;;
      warn) warn "${msg}" ;;
    esac
  done <<<"${findings}"
}

# The official plugins compose/openclaw-gateway/state-plugins.txt declares
# that the `openclaw plugins list --json` output on stdin lacks at core version
# $1, one `<id> <package>@<core>` line each. Fails, printing nothing, when stdin
# holds no plugin list.
openclaw_state_plugins_todo() {
  python3 "${REPO_DIR}/scripts/openclaw-state-plugins.py" \
    "${REPO_DIR}/compose/openclaw-gateway/state-plugins.txt" "$1"
}

# ═══ prepare ═════════════════════════════════════════════════════════════════
openclaw_phase_prepare() {
# ─── claw state: /srv/memory/state -> /var/lib/lifekit/state (one-time move) ─────
#
# The claw data stores (nutrition-claw, life-state) are runtime
# state, not knowledge; the vault's README (2026-09-14) evicts them from the
# tracked vault. The compose mounts now point at $LIFEKIT_STATE_DIR_HOST/state.
# Move the existing data once, only when the new location is still empty, so a
# redeploy never overwrites live state. The vault copy is deleted from git
# separately, after this has run.
STATE_DST="${LIFEKIT_STATE_DIR_HOST:-/var/lib/lifekit}/state"
STATE_SRC="${LIFEKIT_LIFE_DIR:-/srv/memory}/state"
for claw in nutrition-claw life-state; do
  if [ -d "${STATE_SRC}/${claw}" ] && [ ! -e "${STATE_DST}/${claw}" ]; then
    say "claw state move: ${STATE_SRC}/${claw} -> ${STATE_DST}/${claw}"
    mkdir -p "${STATE_DST}"
    cp -a "${STATE_SRC}/${claw}" "${STATE_DST}/${claw}"
    chown -R 1000:1000 "${STATE_DST}/${claw}" 2>/dev/null || true
  fi
done

# The scout's candidates for Kit's ai-brief, and their mountpoint in Kit's
# workspace, created before the gateway's `up` so Docker does not create them as
# root. Setgid and group-writable: the scout user (in the lifekit group) writes
# the files, the gateway (lifekit) reads them.
mkdir -p "${STATE_DST}/scout-candidates"
chmod 2775 "${STATE_DST}/scout-candidates"
# Kit's mountpoints, made before the `up` for the same reason: the scout's, the vault-page
# copies (scripts/vault-pages) and the folders its Workspace connector attaches files from.
KIT_WS="${OPENCLAW_CONFIG_DIR}/agents/kit/workspace"
if [ -d "${KIT_WS}" ]; then
  mkdir -p "${KIT_WS}/scout-candidates" "${KIT_WS}/vault-pages" "${KIT_WS}/media/inbound" \
    "${KIT_WS}/.openclaw-cli-images" "${KIT_WS}/.openclaw/tmp"
fi

# ─── memory-audit: sync cron assets to the gateway workspace ─────────────────
#
# The weekly `memory_vault_audit` cron runs INSIDE the gateway container from
# the workspace mount — it cannot see this repo. Without this sync the cron
# keeps executing whatever was last hand-copied (found 2026-08-16: the box ran
# 2-month-stale scripts). Placed BEFORE the compose step on purpose so script
# drift heals even on a deploy that fails later.

say "memory-audit sync (repo -> gateway workspace)"
AUDIT_DST="${OPENCLAW_WORKSPACE_DIR:-/srv/openclaw/workspace}/memory-audit"
mkdir -p "${AUDIT_DST}"
rsync -a --delete --exclude tests/ "${REPO_DIR}/scripts/memory-audit/" "${AUDIT_DST}/"

# ─── OpenClaw onboard (first deploy only) ────────────────────────────────────
#
# A fresh host has no /srv/openclaw/config/openclaw.json — without it the
# gateway can't start. `openclaw onboard` materializes it from OpenClaw's env file using
# the same non-interactive flags that produced a working config on cax11.
# Skipped on every subsequent deploy because the file persists in the
# host-mounted config dir (idempotent).
#
# Why openclaw-gateway and not openclaw-cli: openclaw-cli has
# `network_mode: service:openclaw-gateway`, so running it on a fresh host
# would start (and crash) the gateway as a dependency — the gateway needs the
# very openclaw.json this step generates. openclaw-gateway has the same image
# and the same config-dir bind-mount, no inter-service network dep, and with
# `--no-deps --entrypoint openclaw` we get a one-shot CLI invocation that
# only writes the config file and exits.
if [[ ! -f "${OPENCLAW_CONFIG_DIR}/openclaw.json" ]]; then
  say "openclaw onboard (generating ${OPENCLAW_CONFIG_DIR}/openclaw.json)"
  openclaw_compose \
    run --rm --no-deps --entrypoint openclaw openclaw-gateway \
      onboard \
        --non-interactive \
        --accept-risk \
        --flow quickstart \
        --mode local \
        --auth-choice skip \
        --gateway-auth token \
        --gateway-token-ref-env OPENCLAW_GATEWAY_TOKEN \
        --gateway-bind loopback \
        --gateway-port 18789
fi

# Since OpenClaw 2026.9.x the gateway rejects proxied requests with
# `proxy_attribution_required` unless the proxy's source address is listed
# in gateway.trustedProxies. That address is Docker-assigned at network
# creation, so it can't be pinned in compose/openclaw-gateway/platform.patch.json
# (host-derived, not a static platform key) — it's derived here instead, off
# the OpenClaw project's default network (the script creates it on the first
# deploy of the project, before the gateway starts there).
#
# Runs on every deploy, not just the one that just onboarded: the script
# reads the live value first and writes only when the derived address is
# missing from it, so a deploy that dies between onboard writing
# openclaw.json and this step running still retries it on the next deploy
# instead of leaving the gateway rejecting proxied requests until someone
# sets the key by hand. Logic lives in scripts/deploy-trusted-proxies.sh so
# it can be exercised directly in tests.
#
# The edge's pinned address is appended too, so its internal routes
# (Prometheus' scrape, finance-sentry's /v1/*) work in token mode. In
# trusted-proxy mode the list is exactly the edge's address instead
# (docs/runbook.md "OpenClaw behind the sign-in gate").
say "openclaw trustedProxies"
local auth_mode overlay=""
auth_mode="$(openclaw_auth_mode)"
if [[ "${auth_mode}" == "trusted-proxy" ]]; then
  overlay="${OPENCLAW_TRUSTED_PROXY_FILE}"
fi
ENV_FILE="${OPENCLAW_ENV_FILE}" COMPOSE_FILE="${OPENCLAW_COMPOSE_FILE}" COMPOSE_PROJECT_NAME="${OPENCLAW_PROJECT}" \
  OPENCLAW_CONFIG_DIR="${OPENCLAW_CONFIG_DIR}" OPENCLAW_AUTH_MODE="${auth_mode}" \
  OPENCLAW_EDGE_IP="${OPENCLAW_EDGE_IP}" COMPOSE_OVERLAY_FILE="${overlay}" \
  "${REPO_DIR}/scripts/deploy-trusted-proxies.sh"

}

# ═══ modules ═════════════════════════════════════════════════════════════════
openclaw_phase_modules() {

# ─── modules.yaml → /srv/memory/system/ ───────────────────────────────────────

LIFE_DIR="${LIFEKIT_LIFE_DIR:-/srv/memory}"
say "syncing config/modules.yaml → ${LIFE_DIR}/system/modules.yaml"
mkdir -p "${LIFE_DIR}/system"
cp "${REPO_DIR}/defaults/modules.yaml" "${LIFE_DIR}/system/modules.yaml"

}

# ═══ build ═══════════════════════════════════════════════════════════════════
openclaw_phase_build() {

# ─── OpenClaw version bump: migrate state BEFORE the new gateway boots ───────
#
# OpenClaw's state and config migrations are one-way and the Gateway refuses
# to boot on a config it no longer recognizes (2026.6.11 -> 2026.9.4 dropped
# four keys and re-keyed agents.list). Rehearsed 2026-09-13 on a state copy:
# one `doctor --fix --non-interactive` pass with the NEW image does all of it
# (config rewrite, SQLite migrations, official-plugin re-pin to the new core)
# and a second pass is a no-op. It must run with the old Gateway stopped.
# Gated on an actual version change so ordinary deploys keep zero downtime.
# The full verified state backup is taken first, while the old gateway still
# serves (docs/runbook.md "Rolling back OpenClaw").

# Pin the image the gateway runs BEFORE the build. Under the containerd image
# store (`docker info`: io.containerd.snapshotter.v1) an image id stays
# addressable only while a tag or something else references it: the build
# re-tags lifekit-openclaw:local to the new image, and from then on the old
# image - which the running gateway still uses - is gone for `docker tag`
# ("No such image: sha256:...", the 2026-10-07 deploy of #280). A pin tag
# keeps it addressable across the build; on a version change :prev is built
# from it below, and every deploy removes it once no container uses it. The
# container's own image reference is the source, not :local: :local can
# already point at a build the gateway is not running (an earlier deploy that
# built and then died).
OPENCLAW_PIN_TAG="lifekit-openclaw:pin"
docker rmi "${OPENCLAW_PIN_TAG}" >/dev/null 2>&1 || true
PIN_ID=""
GATEWAY_CTR="$(openclaw_compose ps -a -q openclaw-gateway 2>/dev/null | head -1 || true)"
if [[ -z "${GATEWAY_CTR}" ]]; then
  # The deploy that moves OpenClaw into its own project: the running
  # gateway is still the platform project's.
  GATEWAY_CTR="$(openclaw_legacy_ids openclaw-gateway | head -1 || true)"
fi
if [[ -n "${GATEWAY_CTR}" ]]; then
  GATEWAY_IMAGE="$(docker inspect --format '{{.Image}}' "${GATEWAY_CTR}" 2>/dev/null || true)"
  if [[ -n "${GATEWAY_IMAGE}" ]] && docker tag "${GATEWAY_IMAGE}" "${OPENCLAW_PIN_TAG}" 2>/dev/null; then
    PIN_ID="${GATEWAY_IMAGE#sha256:}"
    PIN_ID="${PIN_ID:0:12}"
    say "pinned running gateway image ${PIN_ID} as ${OPENCLAW_PIN_TAG}"
  fi
fi

say "docker compose build"
openclaw_compose build openclaw-gateway; openclaw_compose build kit-browser || fail_later "kit-browser did not build (output above; docs/runbook.md, \"The signed-in browser\")"

RUNNING_VER="$(openclaw_compose \
  exec -T openclaw-gateway openclaw --version 2>/dev/null | awk '{print $2}' || true)"
# On the deploy that moves OpenClaw into its own project the running gateway
# is still the platform project's; read its version there, so a version bump
# landing on that same deploy still migrates state.
LEGACY_GATEWAY=""
if [[ -z "${RUNNING_VER}" ]]; then
  openclaw_resolve_platform_project
  LEGACY_GATEWAY="$(openclaw_legacy_ids openclaw-gateway | head -1)"
  if [[ -n "${LEGACY_GATEWAY}" ]]; then
    RUNNING_VER="$(docker exec "${LEGACY_GATEWAY}" openclaw --version 2>/dev/null | awk '{print $2}' || true)"
  fi
fi
BUILT_VER="$(docker run --rm --entrypoint openclaw lifekit-openclaw:local --version 2>/dev/null | awk '{print $2}' || true)"
if [[ -n "${RUNNING_VER}" && -n "${BUILT_VER}" && "${RUNNING_VER}" != "${BUILT_VER}" ]]; then
  # Keep the image that ran the OLD version reachable as :prev, and only
  # :prev - the one-rollback rule (docs/runbook.md "Rolling back OpenClaw").
  # Ad-hoc pre-<version> tags used to pile up one per bump, at ~14 GB each,
  # never cleaned up; moving :prev now also drops the image the old :prev
  # pointed to, once nothing else tags or runs it. Retag itself is gated on
  # a version change: 2026-09-13 the unconditional retag ran on three queued
  # deploys in a row and :prev ended up pointing at the new version.
  # The pin was taken before the build (above). With no pin the running image
  # is no longer addressable (or there is no gateway container to read it
  # from). That is acceptable only when :prev already holds the version that
  # runs - the one-time recovery after the 2026-10-07 failure, and a re-run
  # after one. Otherwise stop here, before the gateway is touched, rather
  # than swap it without a rollback image.
  if [[ -z "${PIN_ID}" ]]; then
    PREV_VER="$(docker run --rm --entrypoint openclaw lifekit-openclaw:prev --version 2>/dev/null | awk '{print $2}' || true)"
    if [[ -z "${PREV_VER}" || "${PREV_VER}" != "${RUNNING_VER}" ]]; then
      echo "OpenClaw ${RUNNING_VER} -> ${BUILT_VER}: the running gateway image cannot be pinned, and lifekit-openclaw:prev is ${PREV_VER:-missing}, not ${RUNNING_VER}." >&2
      echo "Refusing to replace the gateway without a rollback image; the gateway was not touched. Make lifekit-openclaw:prev" >&2
      echo "an image of ${RUNNING_VER} (docs/runbook.md \"Rolling back OpenClaw\"), then re-run." >&2
      exit 1
    fi
    say "running image not pinnable; keeping existing :prev (OpenClaw ${PREV_VER}) as the rollback image"
  else
    OLD_PREV_IMAGE="$(docker images -q lifekit-openclaw:prev 2>/dev/null || true)"
    say "keeping running image ${PIN_ID} as :prev, with the rollback keep label"
    if ! openclaw_tag_prev "${OPENCLAW_PIN_TAG}"; then
      echo "OpenClaw ${RUNNING_VER} -> ${BUILT_VER}: could not build lifekit-openclaw:prev from the running image ${PIN_ID} (output above). Refusing to replace the gateway without a rollback image; the gateway was not touched." >&2
      exit 1
    fi
    # :prev is built from the pin, so the pin is the running image's last tag:
    # docker keeps it while the gateway uses it, and the next deploy removes it.
    docker rmi "${OPENCLAW_PIN_TAG}" >/dev/null 2>&1 || true
    if [[ -n "${OLD_PREV_IMAGE}" && "${OLD_PREV_IMAGE}" != "$(docker images -q lifekit-openclaw:prev 2>/dev/null)" ]]; then
      OLD_PREV_TAGS="$(docker inspect --format '{{json .RepoTags}}' "${OLD_PREV_IMAGE}" 2>/dev/null || echo '[]')"
      OLD_PREV_IN_USE="$(docker ps -a -q --filter "ancestor=${OLD_PREV_IMAGE}" 2>/dev/null || true)"
      if [[ "${OLD_PREV_TAGS}" == "[]" && -z "${OLD_PREV_IN_USE}" ]]; then
        say "removing image ${OLD_PREV_IMAGE:0:12} the old :prev pointed to (now untagged, unused)"
        docker rmi "${OLD_PREV_IMAGE}" 2>/dev/null || true
      fi
    fi
  fi
  # Every file under the state dir must belong to the container user (uid
  # 1000). Root-owned leftovers from hand edits (.bak-*, sqlite copies) make
  # `backup create` fail with EACCES and stall the Codex session-sidecar
  # migration (2026-09-13). Refuse to migrate over them; the fix is one line.
  say "asserting ${OPENCLAW_CONFIG_DIR} is owned by uid 1000"
  FOREIGN="$(find "${OPENCLAW_CONFIG_DIR}" -xdev ! -uid 1000 \
    -not -path "${OPENCLAW_CONFIG_DIR}/workspace*" -not -path "${OPENCLAW_CONFIG_DIR}/wiki*" \
    2>/dev/null | head -5 || true)"
  if [[ -n "${FOREIGN}" ]]; then
    echo "${FOREIGN}" >&2
    echo "Files not owned by uid 1000 under ${OPENCLAW_CONFIG_DIR}. Fix, then re-run:" >&2
    echo "  sudo find ${OPENCLAW_CONFIG_DIR} -xdev ! -uid 1000 -exec chown 1000:1000 {} +" >&2
    exit 1
  fi

  # The one full, verified copy of the state that matches the old release: the
  # rollback after a migrating bump restores it with the :prev image
  # (docs/runbook.md "Rolling back OpenClaw"). `backup create` is built to run
  # while the gateway serves, so it runs before the stop and adds no downtime.
  # The archive goes to a host folder outside the state dir (mounted only for
  # this run, so it never lands in a later backup or rehearsal copy); a failed
  # backup or verify stops the deploy with the gateway untouched. One archive
  # FILE path per run: backup create refuses to overwrite an existing one.
  say "OpenClaw ${RUNNING_VER} -> ${BUILT_VER}: full verified backup of the state, gateway still serving"
  mkdir -p "${OPENCLAW_BACKUP_DIR}"
  UPGRADE_BACKUP_NAME="openclaw-full-${RUNNING_VER}-to-${BUILT_VER}-$(date -u +%Y%m%dT%H%M%SZ).tar.gz"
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
      echo "OpenClaw ${RUNNING_VER} -> ${BUILT_VER}: the full state backup failed or did not verify twice (output above). Refusing to migrate without a rollback point; the gateway was not touched." >&2
      exit 1
    fi
  fi
  # Keep the last two full archives (this one and the one before it).
  # shellcheck disable=SC2012  # names are ours: letters, digits, dots, dashes
  ls -1t "${OPENCLAW_BACKUP_DIR}"/openclaw-full-*.tar.gz 2>/dev/null | tail -n +3 | while read -r old; do
    say "removing older full backup ${old##*/}"
    rm -f -- "${old}"
  done

  say "OpenClaw ${RUNNING_VER} -> ${BUILT_VER}: stopping gateway, migrating state"
  openclaw_cutover
  openclaw_compose --profile cli \
    stop openclaw-cli openclaw-gateway
  openclaw_compose \
    run --rm --no-deps -T --entrypoint openclaw openclaw-gateway \
      doctor --fix --non-interactive

  # The plugins in compose/openclaw-gateway/state-plugins.txt are ClawHub
  # installs, and neither the doctor pass above nor `plugins update` moves one
  # to a new core (OpenClaw 2026.12.14, on a state copy: doctor left searxng
  # 2026.12.13 under core 2026.12.14, and `plugins update` answers "No tracked
  # plugin" for both @openclaw/searxng and its real package name). The parity
  # check below would then flag them with nothing able to fix them, so each
  # one off the new core, or missing, is installed at the new core here first,
  # offline like the steps above.
  say "installing declared state-dir plugins at core ${BUILT_VER}"
  if ! STATE_PLUGINS_TODO="$(openclaw_compose \
      run --rm --no-deps -T --entrypoint openclaw openclaw-gateway plugins list --json 2>/dev/null \
      | openclaw_state_plugins_todo "${BUILT_VER}")"; then
    fail_later "plugins list could not be read after the upgrade; declared state-dir plugins not installed"
    STATE_PLUGINS_TODO=""
  fi
  while read -r pid spec; do
    [[ -z "${pid}" ]] && continue
    openclaw_compose \
      run --rm --no-deps -T --entrypoint openclaw openclaw-gateway \
        plugins install "${spec}" --force --no-enable \
      || fail_later "plugin ${pid}: install of ${spec} failed"
  done <<< "${STATE_PLUGINS_TODO}"

  # Official plugins installed into the state dir (npm/) carry their own
  # version pin. One built against an older core refuses to load under the
  # new one (codex 2026.6.8 vs core 2026.9.4 on 2026-09-13: the whole codex
  # runtime gone, gateway "healthy"). The doctor pass re-pins them; verify
  # it did, try one explicit update to the core's own version if not (never
  # @latest: npm's latest runs ahead of the pinned core), and flag the deploy
  # otherwise.
  say "asserting official plugins match core ${BUILT_VER}"
  # An unreadable list queues a failure instead of reading as "nothing to fix".
  plugin_mismatches() {
    openclaw_compose \
      run --rm --no-deps -T --entrypoint openclaw openclaw-gateway plugins list --json 2>/dev/null \
    | python3 "${REPO_DIR}/scripts/openclaw-state-plugins.py" --off-core "${BUILT_VER}"
  }
  if ! MISMATCH="$(plugin_mismatches)"; then
    fail_later "plugins list could not be read after the upgrade; official plugin versions not asserted"
    MISMATCH=""
  fi
  if [[ -n "${MISMATCH}" ]]; then
    while read -r pid pver; do
      [[ -z "${pid}" ]] && continue
      warn "plugin ${pid} is ${pver}, core is ${BUILT_VER}; updating"
      openclaw_compose \
        run --rm --no-deps -T --entrypoint openclaw openclaw-gateway \
          plugins update "@openclaw/${pid}@${BUILT_VER}" || true
    done <<< "${MISMATCH}"
    if ! MISMATCH="$(plugin_mismatches)"; then
      fail_later "plugins list could not be re-read after the update; versions not asserted"
      MISMATCH=""
    fi
    # An `if`, not `[[ ]] && fail_later`: a false `[[ ]]` as the last command
    # of this block would return 1 and trip set -e.
    if [[ -n "${MISMATCH}" ]]; then
      fail_later "plugins still off core ${BUILT_VER} after update: ${MISMATCH//$'\n'/, }"
    fi
  fi

else
  say "OpenClaw version unchanged (${BUILT_VER:-unknown}); no state migration"
  # The pin only exists for a version change. If the gateway runs an image
  # nothing else tags (a same-version rebuild), docker refuses to untag it
  # while the container uses it; the next deploy removes it.
  docker rmi "${OPENCLAW_PIN_TAG}" >/dev/null 2>&1 || true
fi

}

# ═══ up ══════════════════════════════════════════════════════════════════════
openclaw_phase_up() {

# ─── Start the openclaw project ─────────────────────────────────────────────
#
# After the platform `up`, like the single `up` both used to share. The
# cutover (top of this file) runs first, so on the deploy that moves the
# services here the old gateway is gone before the new one starts: one
# gateway recreate, as a normal image change would cause. No --build: the
# build phase already built the image. Same one-shot retry as the platform
# `up` for docker's stale temp-name reservation (#94).
openclaw_cutover
openclaw_ensure_google_creds_dirs
openclaw_check_google_identity
say "docker compose -p ${OPENCLAW_PROJECT} up -d"
local up_log conflict_svc
up_log="$(mktemp)"
if ! openclaw_compose up -d 2>&1 | tee "${up_log}"; then
  conflict_svc="$(grep -oE "[0-9a-f]{12}_${OPENCLAW_PROJECT}-[a-z0-9-]+-[0-9]+" "${up_log}" \
    | head -1 | sed -E "s/^[0-9a-f]{12}_${OPENCLAW_PROJECT}-//; s/-[0-9]+\$//" || true)"
  if [[ -z "${conflict_svc}" ]]; then
    rm -f "${up_log}"
    exit 1
  fi
  say "recreate conflict on '${conflict_svc}' — force-recreating once, retrying up"
  openclaw_compose up -d --force-recreate "${conflict_svc}"
  openclaw_compose up -d
fi
rm -f "${up_log}"
# The one-time log-opts recreate (lib/deploy-common.sh); a recreated gateway
# is reattached by post-up like any other gateway recreate.
recreate_predating_log_opts "${OPENCLAW_PROJECT}" openclaw_compose
recreate_on_config_change "${OPENCLAW_PROJECT}" openclaw_compose
[[ "${OPENCLAW_BROWSER_CHECKS:-on}" == off ]] || bash "${REPO_DIR}/scripts/openclaw-browser-checks.sh" || fail_later "a browser container failed its check (output above; docs/runbook.md, \"The browser container\" and \"The signed-in browser\")"
}

# ═══ configure ═══════════════════════════════════════════════════════════════
openclaw_phase_configure() {

# ─── Wait for the gateway to finish starting ─────────────────────────────────
#
# Every step below calls into the gateway, which the up phase may have just
# recreated (on the deploy of 042a669 the mail gate check met its startup
# maintenance). Each reads GATEWAY_STARTED; a recreate below sets it again.
openclaw_await_gateway_started

# ─── mail gate plugins ───────────────────────────────────
#
# Gateway plugins from compose/openclaw-gateway/plugins, enabled by platform.patch.json
# below. They go in first, so the patch's restart on first enable finds the files;
# each reloads only when its files changed (runbook "Mail gate").
for plugin in mail-gate exec-single lobster-gate cron-model-pin; do OPENCLAW_CONFIG_DIR="${OPENCLAW_CONFIG_DIR}" "${REPO_DIR}/scripts/ensure-${plugin}.sh" || fail_later "${plugin} plugin install failed (output above)"; done

# ─── intake door plugin files ────────────────────────────────────────────────
#
# compose/openclaw-gateway/plugins/intake-door (docs/runbook.md, "Intake door")
# carries the `file_intake` tool every agent files through. Its files go in
# before the platform patch for the same reason as the drop door's; its tool joins
# the allow lists after the agent installs (below).
say "intake door plugin files -> ${OPENCLAW_CONFIG_DIR}/extensions"
OPENCLAW_CONFIG_DIR="${OPENCLAW_CONFIG_DIR}" "${REPO_DIR}/scripts/ensure-intake-door.sh" --files \
  || fail_later "intake door plugin install failed (output above)"

# ─── Official plugins in the state dir ───────────────────────────────────────
#
# compose/openclaw-gateway/state-plugins.txt names the official plugins the
# platform patch enables that the gateway image does not ship (docs/runbook.md,
# "Official plugins in the state dir"). Each one the running gateway lacks, or
# holds at another version than its core, is installed here at the core's own
# version, before the patch enables it; --no-enable leaves enablement and the
# allow list to the patch. A running gateway hot-loads a new install
# but does not offer its tools until it restarts (OpenClaw 2026.12.14 on a state
# copy: a new web search provider stayed out of tools.effective after the
# install, the patch and `plugins reload`, and was there after a restart), so
# an install recreates the gateway once, after the patch below.
STATE_PLUGINS_INSTALLED=0
GATEWAY_RECREATED=0
say "official state-dir plugins: comparing compose/openclaw-gateway/state-plugins.txt with the gateway"
if ! openclaw_gateway_running; then
  fail_later "official state-dir plugins: openclaw-gateway is not running; none checked"
elif [[ "${GATEWAY_STARTED}" -ne 1 ]]; then
  fail_later "official state-dir plugins: openclaw-gateway did not finish starting (/startupz) within 120s; none checked"
else
  CORE_VER="$(openclaw_compose \
    exec -T openclaw-gateway openclaw --version 2>/dev/null | awk '{print $2}' || true)"
  if [[ -z "${CORE_VER}" ]]; then
    fail_later "official state-dir plugins: could not read the gateway's OpenClaw version; none checked"
  elif ! STATE_PLUGINS_TODO="$(openclaw_compose \
      exec -T openclaw-gateway openclaw plugins list --json 2>/dev/null \
      | openclaw_state_plugins_todo "${CORE_VER}")"; then
    fail_later "official state-dir plugins: the gateway's plugin list could not be read; none checked"
  elif [[ -z "${STATE_PLUGINS_TODO}" ]]; then
    echo "  all installed at core ${CORE_VER}"
  else
    while read -r pid spec; do
      say "official state-dir plugins: installing ${spec}"
      if openclaw_compose \
          exec -T openclaw-gateway openclaw \
            plugins install "${spec}" --force --no-enable; then
        STATE_PLUGINS_INSTALLED=1
      else
        fail_later "official state-dir plugins: install of ${spec} failed (output above)"
      fi
    done <<< "${STATE_PLUGINS_TODO}"
  fi
fi

# ─── OpenClaw platform config: the repo's half of openclaw.json ──────────────
#
# openclaw.json is host state (agents.entries, channels, auth profiles, MCP
# tokens - mirrored to a private repo, never in this one). But the keys the
# PLATFORM needs from it - JSON console logs and OTLP log records for the
# contract's `logs` item, the diagnostics plugins Prometheus scrapes, the
# gateway auth rate limit, heartbeats off - used to ship as operator steps in
# PR bodies (#160, #161's runbook patch) and were applied by hand, so a green
# PR could sit un-merged until someone patched the box (2026-09-17: the
# contract gate needs logging.consoleStyle=json or every deploy goes red).
# compose/openclaw-gateway/platform.patch.json holds exactly those keys and
# this step applies it with `openclaw config patch` (objects merge, scalars
# replace), so every push to main converges the live file. Personal keys
# never go in that file; a new platform key goes there, not in a PR body.
#
# Secrets in that file are literal ${VAR} references (the hook token, hook
# path and chat id - docs/runbook.md, "Inbound hooks and the finance pulse").
# `config patch` writes the reference back verbatim, never the value, so the
# compare below sees equal strings; and the dry run refuses the patch while a
# referenced variable is missing or empty in the container environment, which
# leaves the gateway alone and turns the deploy red instead of enabling hooks
# without a token.
#
# Idempotency is decided here, not by the CLI. `config patch --dry-run`
# validates the patch against the installed schema but counts every
# assignment as an update whether or not it changes anything, and a real
# `config patch` of an already-applied patch still rewrites the file and
# rotates the .bak ring (both checked against the 2026.9.4 CLI on a scratch
# state dir, 2026-09-17). So the live file is compared with the patch first,
# and an already-converged file skips the write entirely. The gateway is
# force-recreated only when the CLI's apply hint says the changed keys need
# it ("Restart the gateway to apply." - plugins.entries and the other
# restart-only paths); hot-reloadable keys are picked up by the running
# gateway on its own (gateway.reload defaults to hybrid). The one-shot
# CLI calls here are `exec` into the running gateway, not `run --rm` one-shots:
# OpenClaw 2026.10.2 refuses live-state reads and writes from another PID
# namespace ("cannot verify Gateway ownership"; both deploys of 2026-10-19
# went red on it). The upgrade steps above stay `run --rm` - they run with the
# gateway stopped, so there is no owner to verify. The CLI prints JSON lines once consoleStyle=json is live, so the
# hint is matched as a substring, not a whole line.
PLATFORM_PATCH="${REPO_DIR}/compose/openclaw-gateway/platform.patch.json"
say "openclaw platform config: comparing ${PLATFORM_PATCH#"${REPO_DIR}/"} with the live config"
PLATFORM_PENDING="$(python3 - "${PLATFORM_PATCH}" "${OPENCLAW_CONFIG_DIR}/openclaw.json" <<'PY'
import json, sys
patch = json.load(open(sys.argv[1]))
try:
    with open(sys.argv[2]) as f:
        live = json.load(f)
except Exception as e:  # unreadable, or a hand edit left JSON5: let the CLI decide
    print(f"(cannot compare: {e.__class__.__name__} reading the live config; applying unconditionally)")
    sys.exit()
def leaves(node, path=""):
    if isinstance(node, dict) and node:
        for key, value in node.items():
            yield from leaves(value, f"{path}.{key}" if path else key)
    else:
        yield path, node
MISSING = object()
for path, want in leaves(patch):
    cur = live
    for key in path.split("."):
        cur = cur.get(key, MISSING) if isinstance(cur, dict) else MISSING
        if cur is MISSING:
            break
    if want is None:  # null in a patch deletes the path
        pending = cur is not MISSING
    else:
        pending = cur is MISSING or type(cur) is not type(want) or cur != want
    if pending:
        print(path)
PY
)"
if [[ -z "${PLATFORM_PENDING}" ]]; then
  echo "  already applied; nothing to change, gateway left alone"
else
  printf '  pending: %s\n' "${PLATFORM_PENDING//$'\n'/, }"
  if ! openclaw_gateway_running; then
    fail_later "openclaw platform config: openclaw-gateway is not running; ${PLATFORM_PATCH#"${REPO_DIR}/"} not applied"
  else
    # `config patch` is refused while the gateway is still starting (the
    # deploy of PR 867); the top of this phase waited for it to start.
    if [[ "${GATEWAY_STARTED}" -ne 1 ]]; then
      fail_later "openclaw platform config: openclaw-gateway did not finish starting (/startupz) within 120s; ${PLATFORM_PATCH#"${REPO_DIR}/"} not applied"
    else
      say "openclaw platform config: dry run against the installed schema (writes nothing)"
      # --allow-exec: the patch's channels.telegram.accounts.*.botToken values are
      # SOPS exec SecretRefs (docs/secrets.md); the CLI otherwise refuses to
      # validate an exec-sourced reference. Dry-run only: `config patch --help`
      # rejects --allow-exec on the actual apply ("--allow-exec requires
      # --dry-run", OpenClaw 2026.9.5) - the apply below resolves the same refs
      # without the flag.
      if ! openclaw_compose \
          exec -T openclaw-gateway openclaw \
            config patch --stdin --dry-run --allow-exec < "${PLATFORM_PATCH}"; then
        fail_later "openclaw platform config: dry run rejected ${PLATFORM_PATCH#"${REPO_DIR}/"}; not applied"
      else
        say "openclaw platform config: applying"
        PATCH_LOG="$(mktemp)"
        if openclaw_compose \
            exec -T openclaw-gateway openclaw \
              config patch --stdin < "${PLATFORM_PATCH}" 2>&1 | tee "${PATCH_LOG}"; then
          if grep -q 'Restart the gateway to apply' "${PATCH_LOG}"; then
            say "openclaw platform config: applied keys need a restart; recreating openclaw-gateway"
            openclaw_compose \
              up -d --no-deps --force-recreate openclaw-gateway
            GATEWAY_RECREATED=1
          else
            echo "  applied; the running gateway hot-reloads these keys, no recreate"
          fi
        else
          fail_later "openclaw platform config: apply failed (output above); gateway left as deployed"
        fi
        rm -f "${PATCH_LOG}"
      fi
    fi
  fi
fi

if [[ "${STATE_PLUGINS_INSTALLED}" -eq 1 && "${GATEWAY_RECREATED}" -ne 1 ]]; then
  say "official state-dir plugins: recreating openclaw-gateway so it offers the new plugins' tools"
  openclaw_compose up -d --no-deps --force-recreate openclaw-gateway
  GATEWAY_RECREATED=1
fi
# A recreate above starts the gateway again; the checks and reload below need it started.
if [[ "${GATEWAY_RECREATED}" -eq 1 ]]; then openclaw_await_gateway_started; fi
"${REPO_DIR}/scripts/ensure-mail-gate.sh" --check || fail_later "mail gate is not running in the gateway; Gmail sends are not held (output above; runbook \"Mail gate\")"
"${REPO_DIR}/scripts/ensure-exec-single.sh" --check || fail_later "exec single-command rule is not running in the gateway; scheduled runs are not told to send one command per call (output above; runbook \"Exec single-command rule\")"
"${REPO_DIR}/scripts/ensure-lobster-gate.sh" --check || fail_later "Lobster gate is not running in the gateway; add lobster to tools.allow only after this passes (output above; runbook \"Lobster gate\")"
"${REPO_DIR}/scripts/ensure-cron-model-pin.sh" --check || fail_later "cron model pin is not running in the gateway; rows Kit makes in a chat are saved with no model (output above; runbook \"Cron model pin\")"

# ─── Reload and audit the gateway's SOPS-backed secrets ─────────────────────
#
# `secrets reload` re-resolves every exec SecretRef
# (channels.telegram.accounts.*.botToken, docs/secrets.md) against
# secrets/lifekit-gateway.env.sops, so a bot-token rotation in that file takes
# effect without a gateway recreate - unconditional, like deploy.sh's
# Prometheus/Grafana reloads after this phase, since the file can change
# independently of platform.patch.json. Unlike the `run --rm` one-shot calls
# elsewhere in this script, `reload` must reach the ALREADY-RUNNING gateway
# process (it's an RPC against its live in-memory state, not a fresh CLI
# invocation) - `run` starts
# a brand-new one-off container in its own network namespace, so its loopback
# is not the running gateway's and every reload failed with "Gateway not
# reachable at ws://127.0.0.1:18789 (ECONNREFUSED)". `exec` instead runs
# inside the running gateway container itself, sharing its netns, same as the
# stuck-session reset below - no --profile cli / openclaw-cli detour needed
# since exec doesn't need a second container to share that namespace with.
# `secrets audit` proves every SecretRef resolves and lists plaintext
# credentials, never a value, for scripts/openclaw-secrets-audit.py to judge (the
# audit exits 0 on plaintext; pipefail keeps its exit). It also `exec`s into the
# running gateway: from a `run` one-shot, OpenClaw 2026.10.2 fails its
# shared-state read ("cannot verify Gateway ownership", different PID
# namespace). `secrets reload` resolves refs as part of its normal operation and
# does not take --allow-exec (OpenClaw 2026.9.5: "does not recognize option
# --allow-exec"); `secrets audit` does, for the same reason the config patch dry
# run above does.
# A reload sent while the gateway is still starting fails, so it runs only once
# GATEWAY_STARTED (openclaw_await_gateway_started, lib/openclaw-deploy.sh).
if [[ "${GATEWAY_STARTED}" -ne 1 ]]; then
  fail_later "openclaw-gateway is not running or did not finish starting (/startupz) within 120s; secrets reload skipped"
else
  # The CLI gives up after 30s by default, but a reload right after the
  # platform patch's hot config reload took 37s (the 2026-10-07 deploy of PR 305
  # went red on "gateway timeout after 30000ms" while the gateway logged
  # "secrets.reload" succeeded). 120s covers that; a failure past it is real.
  say "reloading gateway secrets (up to 120s)"
  openclaw_compose \
    exec -T openclaw-gateway openclaw \
      secrets reload --timeout 120000 || fail_later "openclaw secrets reload failed"
fi
say "auditing gateway secrets, the auth stores' copies and unused space (no values printed)"
if ! openclaw_gateway_running; then
  fail_later "openclaw secrets audit: openclaw-gateway is not running"
elif ! openclaw_compose exec -T openclaw-gateway openclaw secrets audit --allow-exec --json \
  | python3 "${REPO_DIR}/scripts/openclaw-secrets-audit.py" --state-dir "${OPENCLAW_CONFIG_DIR}"; then
  fail_later "openclaw secrets audit: an audit error or a finding docs/secrets-runbook.md \"Gate\" does not accept"
fi
bash "${REPO_DIR}/scripts/check-state-copies.sh" "${OPENCLAW_CONFIG_DIR}" || fail_later "state-copy check on ${OPENCLAW_CONFIG_DIR}: hand-made copies (docs/runbook.md \"Keep no hand-made copies\") or an unreadable folder; the output above lists them"

}

# ═══ post-up ═════════════════════════════════════════════════════════════════
openclaw_phase_post_up() {

# ─── Reattach openclaw-cli to new gateway network namespace ──────────────────
#
# openclaw-cli uses network_mode: service:openclaw-gateway. A CLI container
# left alive across a gateway recreate kept the old network namespace, so its
# openclaw commands (cron runs, health checks) could not reach the gateway. It
# shares the gateway's PID namespace too now, so a recreate ends it (exit 137;
# its restart cannot join the removed gateway) and this step finds it exited.
#
# Force-recreate whenever the CLI is running (--profile cli covers the
# profile gate; the command is a no-op if the CLI container is stopped).
# Only when the persistent CLI container is actually running. `up -d
# --force-recreate` STARTS the service regardless, and on OpenClaw >= 2026.9
# the bare `openclaw` entrypoint opens a TUI that refuses to start with
# several agents configured ("TUI startup has no explicit owner") - so every
# deploy resurrected a container that died five times and tripped the
# container-exited-abnormally alert (2026-09-13). One-shot `run --rm` calls
# below never needed the persistent container.
# Looked up by compose labels, not container name; `run --rm` one-offs carry
# oneoff=True and are not the persistent container.
CLI_ID="$(docker ps -a -q \
  --filter "label=com.docker.compose.project=${OPENCLAW_PROJECT}" \
  --filter "label=com.docker.compose.service=openclaw-cli" \
  --filter "label=com.docker.compose.oneoff=False" 2>/dev/null | head -1 || true)"
CLI_STATE="absent"
if [[ -n "${CLI_ID}" ]]; then
  CLI_STATE="$(docker inspect "${CLI_ID}" --format '{{.State.Status}}' 2>/dev/null || echo absent)"
fi
if [[ "${CLI_STATE}" == "running" ]]; then
  say "reattaching openclaw-cli to new gateway network namespace"
  openclaw_compose \
    --profile cli up -d --force-recreate openclaw-cli
else
  say "openclaw-cli persistent container is ${CLI_STATE}; not started (on-demand only)"
fi

# ─── Reset stuck agent sessions ───────────────────────────────────────────────
#
# Killing the gateway mid-conversation (every deploy) leaves agent sessions
# as status=running. The next inbound message hits that session key, finds it
# "running", and the gateway won't start a fresh conversation — so the agent
# goes silent until the session is manually cleared. Reset any stuck sessions
# immediately after the gateway starts so the first post-deploy message always
# gets a clean session.
say "resetting stuck agent sessions (running → aborted)"
openclaw_compose exec -T openclaw-gateway \
  python3 -c "
import json, glob, os, sys
stores = glob.glob('/home/node/.openclaw/agents/*/sessions/sessions.json')
total = 0
for path in stores:
    try:
        with open(path) as f:
            data = json.load(f)
        changed = 0
        for key, val in data.items():
            if isinstance(val, dict) and val.get('status') == 'running':
                val['status'] = 'done'
                val['abortedLastRun'] = True
                changed += 1
        if changed:
            with open(path, 'w') as f:
                json.dump(data, f, indent=2)
            agent = os.path.basename(os.path.dirname(os.path.dirname(path)))
            print(f'  {agent}: reset {changed} stuck session(s)')
            total += changed
    except Exception as e:
        print(f'  warning: {path}: {e}', file=sys.stderr)
if total == 0:
    print('  no stuck sessions found')
else:
    print(f'  total: {total} session(s) reset')
" || echo "(session reset reported issues — review above)"

# ─── Skill native-deps install ───────────────────────────────────────────────
#
# Workspace skills are rsync'd from the laptop and may carry a package.json
# with native deps (such as `sharp`, which needs a
# linux-arm64 build on the VPS). Running `npm install --omit=dev` inside the
# gateway container — which now bakes python3/make/g++ — produces
# the correct platform binaries. Source: see proposals/2026-05-19-vps-skill-wrappers.md.
#
# Skills without a package.json are skipped. life-state's CLI binary is
# installed -g separately (see SKILL_CLI_INSTALL below).

SKILLS_DIR="${OPENCLAW_WORKSPACE_DIR:-/srv/openclaw/workspace}/skills"
if [[ -d "${SKILLS_DIR}" ]]; then
  say "Installing skill native deps inside openclaw-gateway"
  # shellcheck disable=SC2016  # expanded by bash inside the container
  openclaw_compose exec -T openclaw-gateway \
    bash -c '
      set -e
      shopt -s nullglob
      for pkg in /home/node/.openclaw/workspace/skills/*/package.json; do
        dir="$(dirname "$pkg")"
        echo "→ npm install --omit=dev in $dir"
        (cd "$dir" && npm install --omit=dev --no-audit --no-fund) \
          || echo "  (npm install failed in $dir — review above)"
      done
    ' || echo "(skill native-dep install reported issues — review above)"
fi

# ─── declared agents ─────────────────────────────────────────────────────────
#
# Every agent is one row of scripts/agents/manifest.yaml (name, workspace,
# model, tools, enabled), and scripts/ensure-agents.sh installs what the repo
# owns of them: the git contract of the agents whose persona changes only
# through this repo (learnclaw, the reader), learnclaw's mirror dir, the
# reader's one exec command (the door script), and agent-to-agent (each live
# agent's send from its defaults/agents/<id>/agent.json, and the global allow
# list, which never reaches the reader). Entries themselves stay host state:
# creating, changing or retiring one is an operator step, and deploy.sh's agent
# check goes red when one differs from its row (docs/runbook.md, "Agent
# declarations check"). It precedes the skills, the doc-door job (moved onto the
# reader only once the reader's check passes) and the shared persona blocks.
say "declared agents -> ${OPENCLAW_CONFIG_DIR}/agents (scripts/agents/manifest.yaml)"
OPENCLAW_CONFIG_DIR="${OPENCLAW_CONFIG_DIR}" "${REPO_DIR}/scripts/ensure-agents.sh" \
  || fail_later "agent install failed (output above)"

# ─── declared skills ─────────────────────────────────────────────────────────
#
# Every skill this repo ships into the gateway is one row of
# scripts/skills/manifest.yaml (name, agent, source, enabled, files), and
# scripts/ensure-skills.sh installs them all: it copies each skill into its
# agent's workspace or the shared skills directory, downloads pinned fetches
# and upstream copies only when their sums do not match, runs each skill's
# setup in the gateway, installs each pinned ClawHub skill (the install policy
# reads the list it writes), prunes lock records of gone skills, skips an agent
# with no workspace, and precedes the doc-door job. It never writes an allowlist
# (host state): deploy.sh's skill check reports it (runbook, "Skill declarations check").
say "declared skills -> ${OPENCLAW_CONFIG_DIR} (scripts/skills/manifest.yaml)"
OPENCLAW_CONFIG_DIR="${OPENCLAW_CONFIG_DIR}" "${REPO_DIR}/scripts/ensure-skills.sh" \
  || fail_later "skill install failed (output above)"

# ─── document door job ───────────────────────────────────────────────────────
#
# The doc-door skill is installed above; the script declares its scheduled job
# on the reader (kit's until the reader is applied: exec only, no delivery,
# verified fail-closed) and installs the job's gate; docs/runbook.md, "Document
# door".
say "doc-door job -> reader"
OPENCLAW_CONFIG_DIR="${OPENCLAW_CONFIG_DIR}" "${REPO_DIR}/scripts/ensure-doc-door.sh" \
  || fail_later "doc-door job failed (output above)"

# ─── shared persona blocks ───────────────────────────────────────────────────
#
# defaults/agents/shared/*.md (dev-problems, a2a-envelope, receipts, and
# standing-intents for kit and finance) go into the SOUL.md of every agent with
# a door; the reader has none and is skipped by the script. It runs after the
# agent installs above, so a SOUL.md one of them just rewrote from git gets its
# blocks back, then `--check` proves every workspace holds the shipped text.
# Either one failing (a missing SOUL.md, a marker problem, drift left after the
# install) fails the deploy after the rest ran; docs/runbook.md,
# "Development-class problems: file and carry on". A box with no agent
# workspace yet skips with a note.
if compgen -G "${OPENCLAW_CONFIG_DIR}/agents/*/workspace" >/dev/null; then
  say "shared persona blocks -> ${OPENCLAW_CONFIG_DIR}/agents/*/workspace/SOUL.md"
  if OPENCLAW_CONFIG_DIR="${OPENCLAW_CONFIG_DIR}" "${REPO_DIR}/scripts/ensure-dev-problem-block.sh"; then
    OPENCLAW_CONFIG_DIR="${OPENCLAW_CONFIG_DIR}" "${REPO_DIR}/scripts/ensure-dev-problem-block.sh" --check \
      || fail_later "shared persona blocks: installed, but --check still reports drift (output above)"
  else
    fail_later "shared persona blocks install failed (output above)"
  fi
else
  say "shared persona blocks: no agent workspace under ${OPENCLAW_CONFIG_DIR}/agents; skipped"
fi

# ─── intake door allow lists ─────────────────────────────────────────────────
#
# compose/openclaw-gateway/plugins/intake-door is the one intake door every
# agent files through: its `file_intake` tool sends an item to the Infinitary
# Inbox and, when that fails, holds it in a local spool it retries, so the door never
# refuses (docs/runbook.md, "Intake door"). Its files went in before the
# platform patch, which allows and enables it; this adds the tool to the global
# allow list and to each installed agent with a door, after the agent installs
# so a new agent's entry is there to receive it.
say "intake door allow lists -> file_intake"
OPENCLAW_CONFIG_DIR="${OPENCLAW_CONFIG_DIR}" "${REPO_DIR}/scripts/ensure-intake-door.sh" \
  || fail_later "intake door install failed (output above)"

# ─── Skill CLIs (life-state) ───────────────────────────────────────────────────
#
# Nothing to install in this script: life-state is entrypoint-installed
# from a host checkout (see compose/openclaw-gateway/Dockerfile).
# The health-claw MCP service no longer exists (removed in the v2 cutover);
# health runs as Kit's workspace skills, not an MCP server.

# ─── Health checks ───────────────────────────────────────────────────────────
#
# Wait 30s instead of 10s: Telegram channels have a 120s connect-grace period
# but are typically connected within 15-20s. 30s gives them time to show as
# "connected" in the channels status output so the deploy log is useful.

say "Waiting 30s for services and Telegram channels to settle"
sleep 30

say "openclaw doctor"
openclaw_compose --profile cli run --rm -T openclaw-cli \
  doctor || echo "(doctor reported issues — review above)"

say "openclaw health"
openclaw_compose --profile cli run --rm -T openclaw-cli \
  health || echo "(health reported issues — review above)"

say "openclaw channels status"
openclaw_compose --profile cli run --rm -T openclaw-cli \
  channels status || echo "(channels status reported issues — review above)"

}

# ═══ smoke ═══════════════════════════════════════════════════════════════════
openclaw_phase_smoke() {

# ─── Smoke turns: one real agent turn per runtime ───────────────────────────
#
# doctor/health/channels all passed on 2026-09-13 while two of three runtimes were dead (claude-cli
# binary without its native part, codex auth expired). The only check that sees that is a real turn:
# `openclaw infer model run --gateway` goes to the provider around the claude-cli runtime, and
# `openclaw models status --check` makes no call (2026.12.14). Keep this list in step with
# agents.entries.*.model when routing changes. Every agent is Claude-primary (agentRuntime.id
# "claude-cli") since the 2026-09-16 all-agents switch, so one kit turn covers the one live runtime.
# Add an agent here only when it runs a different runtime (OpenAI-primary routing returning for any
# agent, say), not per agent.
# A per-agent, per-run session id keeps the turn out of the agents' main sessions (one shared id
# fails: a session is placed with its first agent and the gateway refuses another agent in it) and
# out of any earlier smoke session. It does not avoid "cli session history refused across auth
# boundary: reason=auth-unknown": that line fires on every claude-cli turn in subscription mode and
# is expected (docs/runbook.md "auth-unknown ..."). The Control UI lists that session as one of the
# agent's chats, so it is deleted as soon as the turn ends, whatever the verdict; one that cannot be
# deleted fails the run, so smoke chats never pile up unseen again.
# No --deliver, so nothing reaches Telegram. scripts/openclaw-smoke-verdict.py judges the output:
# status "ok" with a non-empty reply passes, auth and quota errors only warn, anything else fails
# the run.
SMOKE_AGENTS="${SMOKE_AGENTS:-kit}"
SMOKE_RUN="$(date -u +%Y%m%dT%H%M%SZ)"
# The turn only has to prove the runtime answers, so it runs on the repo's cron
# model (scripts/lib/cron-model.sh), never on an agent's own (Opus) default.
# shellcheck source=scripts/lib/cron-model.sh
source "${REPO_DIR}/scripts/lib/cron-model.sh"
SMOKE_MODEL="$(cron_model)" || { fail_later "smoke model: not in modelPolicy.allow"; return 0; }
say "smoke turns (${SMOKE_AGENTS})"
for agent in ${SMOKE_AGENTS}; do
  OUT="$(openclaw_compose exec -T openclaw-gateway \
    openclaw agent --agent "${agent}" --session-id "deploy-smoke-${agent}-${SMOKE_RUN}" --model "${SMOKE_MODEL}" --timeout 150 --json \
      -m "Deploy smoke test: reply with exactly the word pong and nothing else." 2>&1 || true)"
  VERDICT="$(printf '%s' "${OUT}" | python3 "${REPO_DIR}/scripts/openclaw-smoke-verdict.py")"
  case "${VERDICT}" in
    PASS)   echo "  ${agent}: ok" ;;
    WARN*)  warn "${agent}: ${VERDICT#WARN }" ;;
    *)      fail_later "${agent}: ${VERDICT#FAIL }" ;;
  esac
  if WHY="$(openclaw_session_delete "${agent}" "agent:${agent}:explicit:deploy-smoke-${agent}-${SMOKE_RUN}" \
    openclaw_compose exec -T openclaw-gateway openclaw)"; then echo "  ${agent}: smoke session deleted"; else fail_later "${agent}: ${WHY}"; fi
done

# ─── Post-upgrade smoke checks: scripts/upgrade-smoke/ ──────────────────────
#
# The read-only check for each pillar the gateway image carries, run when its
# pin changed: OpenClaw (the Dockerfile's FROM tag) and the Claude Code baked
# into the image (package.json). Each prints its one summary line; PASS is the
# signal that lets routine-upgrade grading treat the upgrade as silent, and a
# FAIL fails the deploy naming the check (scripts/upgrade-smoke/README.md).
# Claude Code runs inside the gateway, as the account that uses it, with
# --no-call: the smoke turn above is this deploy's real Claude turn, so the
# check adds no second paid call and proves only the version.
UPGRADE_SMOKE="${REPO_DIR}/scripts/upgrade-smoke"
if openclaw_pin_changed compose/openclaw-gateway/Dockerfile; then
  say "upgrade smoke: OpenClaw ${BUILT_VER:-}"
  SMOKE_ARGS=()
  [[ -z "${BUILT_VER:-}" ]] || SMOKE_ARGS=(--expect-version "${BUILT_VER}")
  bash "${UPGRADE_SMOKE}/openclaw.sh" "${SMOKE_ARGS[@]}" \
    || fail_later "upgrade smoke openclaw: FAIL (summary line above)"
fi
if openclaw_pin_changed compose/openclaw-gateway/package.json; then
  CLAUDE_PIN="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["dependencies"]["@anthropic-ai/claude-code"])' \
    "${REPO_DIR}/compose/openclaw-gateway/package.json" || true)"
  say "upgrade smoke: Claude Code ${CLAUDE_PIN} (gateway image)"
  SMOKE_ARGS=(--no-call)
  [[ -z "${CLAUDE_PIN}" ]] || SMOKE_ARGS+=(--expect-version "${CLAUDE_PIN}")
  openclaw_compose exec -T openclaw-gateway bash -s -- "${SMOKE_ARGS[@]}" \
    <"${UPGRADE_SMOKE}/claude-code.sh" \
    || fail_later "upgrade smoke claude-code: FAIL (summary line above)"
fi

}

# Exit 0 when the repo-relative path changed since the last complete deploy
# (OPENCLAW_LAST_DEPLOYED_REF, the OpenClaw gate's ref), or when that cannot
# be told. Not the running gateway's version: a deploy whose smoke check
# failed never advances the ref, so the next deploy checks again instead of
# passing on a version that is already running.
openclaw_pin_changed() {
  local ref="${OPENCLAW_LAST_DEPLOYED_REF:-refs/lifekit/last-deployed}" rc=0
  git -C "${REPO_DIR}" rev-parse --verify -q "${ref}^{commit}" >/dev/null 2>&1 || return 0
  git -C "${REPO_DIR}" diff --quiet "${ref}" HEAD -- "$1" 2>/dev/null || rc=$?
  ((rc != 0))
}

# `exit` keeps bash from reading on past this block once the pull has rewritten the file.
if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
  set -euo pipefail
  { openclaw_deploy_main "$(readlink -f "${BASH_SOURCE[0]}")"; exit; }
fi
