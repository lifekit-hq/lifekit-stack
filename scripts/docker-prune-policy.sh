#!/usr/bin/env bash
# docker-prune-policy.sh — the repository's one scheduled Docker prune: a
# nightly `docker image prune -af` and `docker builder prune -af`, both with a
# 14-day age floor, plus `docker volume prune -f` (anonymous volumes only), run
# by a systemd timer as root. The image prune also skips every image labelled
# lifekit.keep=rollback (see "Rollback images" below).
#
# Evidence: an ordinary `docker image prune` / `docker builder prune` dry
# reading on the box showed ~93 GB reclaimable (images no container uses,
# build cache nothing has touched in weeks), growing with every on-box build.
#
# How this sits next to scripts/docker-builder-gc.sh: that script caps the
# build cache with dockerd's builder.gc, a SIZE ceiling. The danger it
# documents is a ceiling below the image-shared working set, which makes GC
# evict layers the next build needs on every pass. This prune is the other
# axis, AGE: `until=336h` only touches records and images unused for two
# weeks, and BuildKit refreshes a record's last-used time on every cache hit,
# so anything a build reached in the last 14 days is outside the filter. It
# cannot evict the hot working set; it retires what the cap would otherwise
# keep until the ceiling is hit. The two compose: the cap bounds the worst
# case, this reclaims the long tail. Caveats that follow from the flags:
#   - `image prune -a` skips any image a container (running or stopped)
#     uses. On the containerd image store `until` tests the time the daemon
#     recorded for the image name (set when the name first arrives on this
#     daemon, kept by a re-pull, reset by a build or retag to a new digest),
#     not the build time that `docker image ls` shows as CREATED. Measured on
#     lifekit-vps: the nightly selection matched 23 images, all used by a
#     container, and an image built in 2023 but pulled recently was not
#     selected. An unused image is removed only once its recorded time is
#     older than the floor, and is pulled or rebuilt on next use.
#   - `builder prune -a` removes all unused cache, including records shared
#     with images, once they are 14 days idle; a stage nobody has built in
#     two weeks re-runs on the next build.
#   - `volume prune` without --all removes anonymous volumes no container
#     (running or stopped) uses; named volumes and networks are never touched.
#
# Rollback images: `image prune -a` removes every image no container uses,
# which includes lifekit-openclaw:prev (the one-rollback rule) once it is
# older than the age floor. The gateway Dockerfile stamps the keep label on
# the image, so the `label!=` filter skips it and any image that carries the
# label. :prev is a retag of the image that ran the previous version, so it
# carries the label only once that image was built from a Dockerfile that has
# it. An unlabelled *:prev is therefore refused: the image prune is skipped,
# the builder and volume prunes still run, and the unit fails so the journal
# says why.
#
# The label is on every image built from the gateway Dockerfile, so the
# filter also skips the untagged image a gateway rebuild leaves behind. After
# the image prune, `docker rmi` removes each image that carries the label, has
# no tag, is older than the age floor and that no container (running or
# stopped) uses. A tagged image, :prev included, is never a candidate.
#
# Modes:
#   (default)  write the prune copy and units, enable the timer (root;
#              bootstrap-vps.sh runs it). Idempotent. Never prunes.
#   --check    read-only: exit 0 only when the installed copy (same content as
#              this script, executable) and units match and the timer is
#              enabled; 1 on any mismatch. deploy.sh runs it after `up` as a
#              report-only line — the deploy account has no sudo and cannot
#              apply any of this.
#   --prune    run the prunes now and log what each reclaimed (root or a
#              docker-group user; the timer runs it). Exits non-zero when
#              any prune fails or is refused, after attempting the rest.
#
# Nothing here touches /etc/docker/daemon.json or restarts dockerd.
#
# Env overrides (mainly for testing — point these at temp paths to dry-run
# without touching the real host):
#   PRUNE_UNIT_DIR      where the units go (default /etc/systemd/system)
#   PRUNE_BIN           where the prune copy goes (default /usr/local/bin/lifekit-docker-prune.sh)
#   DOCKER_PRUNE_UNTIL  age floor passed as the `until` filter (default below)

set -euo pipefail

# Two weeks. Comfortably longer than the gap between deploys and build-cache
# reuse on this box, so only long-idle state is retired.
DEFAULT_UNTIL=336h

PRUNE_UNIT_DIR="${PRUNE_UNIT_DIR:-/etc/systemd/system}"
PRUNE_BIN="${PRUNE_BIN:-/usr/local/bin/lifekit-docker-prune.sh}"
PRUNE_UNTIL="${DOCKER_PRUNE_UNTIL:-${DEFAULT_UNTIL}}"
# Build-cache ceiling for the nightly prune. dockerd counts only the cache
# records no image shares (measured: 24.66 GB private under a 25 GB cap while
# 11.84 GB shared stayed), so the total on disk can sit above it.
PRUNE_CACHE_CAP="${DOCKER_PRUNE_CACHE_CAP:-25GB}"
# Named volumes left by crew test runs: no container uses them and no
# compose project owns them. Matched by name; a volume with a compose project
# label is never a candidate, whatever its name.
CREW_VOLUME_RE='^(fs-.*-nuget|nugetcache-.*|nm-trivy-cache)$'
PRUNE_UNIT=lifekit-docker-prune
KEEP_LABEL_KEY=lifekit.keep
KEEP_LABEL="${KEEP_LABEL_KEY}=rollback"
SELF="$(realpath "${BASH_SOURCE[0]}")"

say() { printf '\n\033[1;34m→ %s\033[0m\n' "$*"; }

want_prune_bin() { cat "${SELF}"; }

want_service() {
  cat <<EOF
# Managed by lifekit-stack scripts/docker-prune-policy.sh — do not hand-edit.
[Unit]
Description=Prune Docker images and build cache unused for 14 days, and anonymous and crew test volumes

[Service]
Type=oneshot
ExecStart=${PRUNE_BIN} --prune
EOF
}

want_timer() {
  cat <<EOF
# Managed by lifekit-stack scripts/docker-prune-policy.sh — do not hand-edit.
[Unit]
Description=Nightly Docker image, build-cache and anonymous-volume prune

[Timer]
OnCalendar=*-*-* 03:30:00
Persistent=true
RandomizedDelaySec=30m

[Install]
WantedBy=timers.target
EOF
}

MANAGED=(
  "${PRUNE_BIN}:want_prune_bin"
  "${PRUNE_UNIT_DIR}/${PRUNE_UNIT}.service:want_service"
  "${PRUNE_UNIT_DIR}/${PRUNE_UNIT}.timer:want_timer"
)

matches() {
  [[ -f "$1" ]] && diff -q <("$2") "$1" >/dev/null 2>&1 &&
    [[ "$2" != want_prune_bin || -x "$1" ]]
}

check() {
  local mismatch=0 item path gen state
  for item in "${MANAGED[@]}"; do
    path="${item%:*}" gen="${item##*:}"
    if matches "${path}" "${gen}"; then
      echo "  ${path}: matches"
    elif [[ -f "${path}" ]]; then
      echo "  ${path}: present but does not match the repository content"
      mismatch=1
    else
      echo "  ${path}: absent"
      mismatch=1
    fi
  done
  state="$(systemctl is-enabled "${PRUNE_UNIT}.timer" 2>&1 || true)"
  echo "  ${PRUNE_UNIT}.timer: ${state}"
  [[ "${state}" == "enabled" ]] || mismatch=1
  return "${mismatch}"
}

# Every *:prev image that lacks the keep label, one per line.
unlabelled_rollbacks() {
  local ref label
  while read -r ref; do
    [[ -n "${ref}" ]] || continue
    label="$(docker image inspect --format "{{index .Config.Labels \"${KEEP_LABEL_KEY}\"}}" "${ref}" 2>/dev/null || true)"
    [[ "${label}" == rollback ]] || echo "${ref}"
  done < <(docker image ls --filter 'reference=*:prev' --format '{{.Repository}}:{{.Tag}}')
}

# Untagged keep-labelled images past the age floor that no container uses.
remove_untagged_kept() {
  local ids id failed=0
  ids="$(docker image ls --filter dangling=true --filter "label=${KEEP_LABEL}" \
    --filter "until=${PRUNE_UNTIL}" --format '{{.ID}}')" || return 1
  for id in ${ids}; do
    [[ -z "$(docker ps -aq --filter "ancestor=${id}")" ]] || continue
    echo "docker rmi ${id}"
    docker rmi "${id}" 2>&1 | sed 's/^/  [rmi] /' || failed=1
  done
  return "${failed}"
}

# pipefail makes a failed prune count even though sed ends the pipe. Each
# prune prints its own "Total reclaimed space" line; the prefix makes the
# journal entry say which one reclaimed what.
run_prune() {
  local kind="$1"
  shift
  echo "docker ${kind} prune $*"
  docker "${kind}" prune "$@" 2>&1 | sed "s/^/  [${kind}] /"
}

# Removes the crew test volumes named above that no container uses.
remove_crew_test_volumes() {
  local name failed=0
  while read -r name; do
    [[ "${name}" =~ ${CREW_VOLUME_RE} ]] || continue
    echo "docker volume rm ${name}"
    docker volume rm "${name}" 2>&1 | sed 's/^/  [crew-volume] /' || failed=1
  done < <(docker volume ls --filter dangling=true \
    --filter 'label!=com.docker.compose.project' --format '{{.Name}}') || return 1
  return "${failed}"
}

prune() {
  local failed=0 bad
  bad="$(unlabelled_rollbacks)"
  if [[ -n "${bad}" ]]; then
    echo "refusing image prune: rollback image(s) without ${KEEP_LABEL}: ${bad//$'\n'/ }" >&2
    failed=1
  else
    run_prune image -af --filter "until=${PRUNE_UNTIL}" --filter "label!=${KEEP_LABEL}" || failed=1
    remove_untagged_kept || failed=1
  fi
  run_prune builder -af --filter "until=${PRUNE_UNTIL}" --max-used-space "${PRUNE_CACHE_CAP}" || failed=1
  remove_crew_test_volumes || failed=1
  run_prune volume -f || failed=1
  return "${failed}"
}

case "${1:-}" in
  --check)
    status=0
    check || status=$?
    exit "${status}"
    ;;
  --prune)
    status=0
    prune || status=$?
    exit "${status}"
    ;;
esac

UNITS_CHANGED=0
for item in "${MANAGED[@]}"; do
  path="${item%:*}" gen="${item##*:}"
  if matches "${path}" "${gen}"; then
    say "${path} already matches, skipping"
    continue
  fi
  install -d -m 755 "$(dirname "${path}")"
  tmp="$(mktemp "${path}.XXXXXX")"
  trap 'rm -f "$tmp"' EXIT
  "${gen}" >"$tmp"
  if [[ "${gen}" == want_prune_bin ]]; then chmod 755 "$tmp"; else chmod 644 "$tmp"; fi
  mv "$tmp" "${path}"
  trap - EXIT
  say "Wrote ${path}"
  [[ "${path}" != "${PRUNE_UNIT_DIR}"/* ]] || UNITS_CHANGED=1
done

if [[ "${UNITS_CHANGED}" == 1 ]]; then
  systemctl daemon-reload
fi

if [[ "$(systemctl is-enabled "${PRUNE_UNIT}.timer" 2>&1 || true)" == "enabled" ]]; then
  say "${PRUNE_UNIT}.timer already enabled, skipping"
else
  systemctl enable --now "${PRUNE_UNIT}.timer"
  say "Enabled ${PRUNE_UNIT}.timer"
fi
