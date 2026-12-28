#!/usr/bin/env bash
# docker-prune-policy.sh — the repository's one scheduled Docker prune: a
# nightly `docker image prune -af`, a `docker builder prune -af` pass with a
# 14-day age floor and a `docker builder prune -f` pass capping build cache at
# 25 GB, plus
# `docker volume prune -f` (anonymous volumes only), the removal of the crew
# test volumes named in CREW_VOLUME_RE and of exited crew containers (see
# CREW_CONTAINER_AGE_H), run by a systemd timer as root. The image prune also skips every image labelled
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
# so anything a build reached in the last 14 days is outside the filter.
# The 25 GB pass is a second, size-only axis: it counts and removes only records
# no image shares and can evict build cache a next build would reuse, the risk
# docker-builder-gc.sh documents. The age pass cannot evict the hot working
# set; it retires what the cap would otherwise keep until the ceiling is hit. The two compose: the cap bounds the worst
# case, this reclaims the long tail. Caveats that follow from the flags:
#   - `image prune -a` skips any image a container (running or stopped) uses.
#     On the containerd image store `until` tests the image's recorded arrival
#     time on this daemon, not the build time `docker image ls` shows as
#     CREATED. That time is set when the name first arrives here; a re-pull or
#     a rebuild under the same name keeps it, and only a docker tag or a name
#     new to this daemon sets a fresh one. Measured on lifekit-vps on
#     2026-12-24: the nightly selection matched 23 images, all used by a
#     container, and busybox:stable, built in 2023, was not selected.
#     An unused image is removed once its recorded arrival is older than the
#     floor, and is pulled or rebuilt on next use.
#   - `builder prune -a` removes all unused cache, including records shared
#     with images, once they are 14 days idle; a stage nobody has built in
#     two weeks re-runs on the next build.
#   - `volume prune` without --all removes anonymous volumes no container
#     (running or stopped) uses. The crew test volumes matched by
#     CREW_VOLUME_RE are removed when dangling and without a compose project
#     label. Networks and every other named volume are never touched.
#   - Crew containers go first, so an image or anonymous volume only they held
#     goes the same night. Only exited ones, finished over a day ago and not
#     labelled lifekit.keep; a declared service's container is never removed,
#     however long it has been stopped.
#
# Rollback images: `image prune -a` removes every image no container uses,
# which includes lifekit-openclaw:prev (the one-rollback rule) once it is
# older than the age floor. The deploy adds the keep label when it makes
# :prev (openclaw_tag_prev, scripts/lib/deploy-common.sh), so the `label!=`
# filter skips it; no other image gets the label, so a gateway image under
# any other tag ages out like any other image. An unlabelled *:prev is
# refused: the image prune is skipped, the builder and volume prunes still
# run, and the unit fails so the journal says why (docs/runbook.md "Rollback
# images" has the fix).
#
# The filter also skips an image that carries the label but lost its tag,
# such as an old :prev the deploy could not remove. After the image prune,
# `docker rmi` removes each such image that is older than the age floor and
# that no container (running or stopped) uses. A tagged image, :prev
# included, is never a candidate.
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
# Run from the installed copy, every mode but --prune runs the repository copy
# at PRUNE_REPO_COPY instead, so --check compares the installed copy with the
# repository content, not with itself. It exits 2 when that copy is missing.
#
# Nothing here touches /etc/docker/daemon.json or restarts dockerd.
#
# Env overrides (mainly for testing — point these at temp paths to dry-run
# without touching the real host):
#   PRUNE_UNIT_DIR      where the units go (default /etc/systemd/system)
#   PRUNE_BIN           where the prune copy goes (default /usr/local/bin/lifekit-docker-prune.sh)
#   PRUNE_REPO_COPY     the repository copy the installed copy hands its other
#                       modes to (default /srv/lifekit-stack/scripts/docker-prune-policy.sh)
#   DOCKER_PRUNE_UNTIL  age floor passed as the `until` filter (default below)
#   DOCKER_PRUNE_CACHE_CAP  build-cache ceiling of the second builder pass, in bytes (default 25000000000)
#   DOCKER_PRUNE_CONTAINER_AGE_H  hours since an exited crew container finished before it goes (default 24)
#   PRUNE_LIB_DIR       the checkout's scripts/lib the crew container removal reads
#                       (default /srv/lifekit-stack/scripts/lib)

set -euo pipefail

# Two weeks. Comfortably longer than the gap between deploys and build-cache
# reuse on this box, so only long-idle state is retired.
DEFAULT_UNTIL=336h

PRUNE_UNIT_DIR="${PRUNE_UNIT_DIR:-/etc/systemd/system}"
PRUNE_BIN="${PRUNE_BIN:-/usr/local/bin/lifekit-docker-prune.sh}"
# bootstrap-vps.sh clones the repository here and deploy.sh keeps it at main.
PRUNE_REPO_COPY="${PRUNE_REPO_COPY:-/srv/lifekit-stack/scripts/docker-prune-policy.sh}"
PRUNE_UNTIL="${DOCKER_PRUNE_UNTIL:-${DEFAULT_UNTIL}}"
# Build-cache ceiling for the nightly prune. dockerd counts only the cache
# records no image shares (measured: 24.66 GB private under a 25 GB cap while
# 11.84 GB shared stayed), so the total on disk can sit above it. Written in
# bytes: docker builder prune hands --max-used-space to the buildx plugin, which
# reads a GB suffix as GiB (25GB is 26.8 GB), so 25000000000 is the 25 GB meant.
PRUNE_CACHE_CAP="${DOCKER_PRUNE_CACHE_CAP:-25000000000}"
# Named volumes left by crew test runs: no container uses them and no
# compose project owns them. Matched by name; a volume with a compose project
# label is never a candidate, whatever its name.
CREW_VOLUME_RE='^(fs-.*-nuget|nugetcache-.*|nm-trivy-cache)$'
# Exited containers left by crew tests and scratch runs. A container is a
# declared service's, and never a candidate, when its compose project is in
# scripts/lib/deployed-projects.json and its com.docker.compose.oneoff label
# is False: compose created it as that project's service. The paging container
# alerts select by the same two facts (declared_service_selector in
# scripts/lib/deployed_projects.py). Every other container goes once it has
# been exited this many hours: a `docker run`, even of a service's image (whose
# inherited labels name the project and service), a `compose run` one-off, a
# scratch compose project. A container labelled lifekit.keep stays.
CREW_CONTAINER_AGE_H="${DOCKER_PRUNE_CONTAINER_AGE_H:-24}"
# The checkout's scripts/lib, which deploy.sh keeps at main: the project list's
# reader and docker_inspect_listed, read each night rather than copied in, so a
# project that joins the list is protected before the next root apply.
PRUNE_LIB_DIR="${PRUNE_LIB_DIR:-/srv/lifekit-stack/scripts/lib}"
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
Description=Prune Docker images and build cache unused for 14 days, exited crew containers, and anonymous and crew test volumes

[Service]
Type=oneshot
ExecStart=${PRUNE_BIN} --prune
EOF
}

want_timer() {
  cat <<EOF
# Managed by lifekit-stack scripts/docker-prune-policy.sh — do not hand-edit.
[Unit]
Description=Nightly Docker image, build-cache, crew container, anonymous and crew test volume prune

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

# Removes the crew test volumes named above that no container uses. The list
# takes only the dangling filter, which dockerd's volume ls accepts; the
# compose label is read per candidate, since ls rejects a label! filter.
remove_crew_test_volumes() {
  local names name project failed=0
  names="$(docker volume ls --filter dangling=true --format '{{.Name}}')" || return 1
  while read -r name; do
    [[ -n "${name}" && "${name}" =~ ${CREW_VOLUME_RE} ]] || continue
    project="$(docker volume inspect --format '{{index .Labels "com.docker.compose.project"}}' "${name}")" || {
      failed=1
      continue
    }
    [[ -z "${project}" ]] || continue
    echo "docker volume rm ${name}"
    docker volume rm "${name}" 2>&1 | sed 's/^/  [crew-volume] /' || failed=1
  done <<< "${names}"
  return "${failed}"
}

# Removes the exited crew containers described at CREW_CONTAINER_AGE_H. A
# project list that cannot be read, or reads empty, removes nothing: read
# wrong, it would remove the services' stopped containers. `with` prints an
# absent label as nothing; a bare `index` prints "<no value>" for a container.
remove_exited_crew_containers() {
  local projects ids rows id name finished project oneoff keep finished_s cutoff failed=0
  if ! projects="$(python3 -I -B "${PRUNE_LIB_DIR}/deployed_projects.py" projects)" ||
    [[ -z "${projects}" ]]; then
    echo "refusing crew container removal: no deployed projects from ${PRUNE_LIB_DIR}/deployed_projects.py" >&2
    return 1
  fi
  # shellcheck source=scripts/lib/docker-inspect-listed.sh
  source "${PRUNE_LIB_DIR}/docker-inspect-listed.sh" || return 1
  ids="$(docker ps -aq --filter status=exited)" || return 1
  [[ -n "${ids}" ]] || return 0
  # shellcheck disable=SC2086 # one argument per listed id
  rows="$(docker_inspect_listed --format '{{.Id}}|{{.Name}}|{{.State.FinishedAt}}|{{with index .Config.Labels "com.docker.compose.project"}}{{.}}{{end}}|{{with index .Config.Labels "com.docker.compose.oneoff"}}{{.}}{{end}}|{{with index .Config.Labels "'"${KEEP_LABEL_KEY}"'"}}{{.}}{{end}}' ${ids})" ||
    return 1
  cutoff=$(($(date +%s) - CREW_CONTAINER_AGE_H * 3600))
  while IFS='|' read -r id name finished project oneoff keep; do
    [[ -n "${id}" ]] || continue
    if [[ "${oneoff}" == False ]] && grep -qxF -- "${project}" <<<"${projects}"; then
      continue
    fi
    [[ -z "${keep}" ]] || continue
    finished_s="$(date -d "${finished}" +%s)" || {
      failed=1
      continue
    }
    ((finished_s <= cutoff)) || continue
    echo "docker rm ${name#/} (${id:0:12})"
    docker rm "${id}" 2>&1 | sed 's/^/  [crew-container] /' || failed=1
  done <<<"${rows}"
  return "${failed}"
}

prune() {
  local failed=0 bad
  remove_exited_crew_containers || failed=1
  bad="$(unlabelled_rollbacks)"
  if [[ -n "${bad}" ]]; then
    echo "refusing image prune: rollback image(s) without ${KEEP_LABEL}: ${bad//$'\n'/ }" >&2
    failed=1
  else
    run_prune image -af --filter "until=${PRUNE_UNTIL}" --filter "label!=${KEEP_LABEL}" || failed=1
    remove_untagged_kept || failed=1
  fi
  run_prune builder -af --filter "until=${PRUNE_UNTIL}" || failed=1
  # No -a on the cap pass. BuildKit sums only records no image shares toward
  # --max-used-space, but with --all it also deletes shared ones and subtracts
  # their size, so it stops above the cap, and removing a shared leaf turns its
  # parents private. Without --all it deletes only records it counts. Measured
  # on lifekit-vps on 2026-12-24 with -a: 25.58 GB private before, 26.47 after.
  run_prune builder -f --max-used-space "${PRUNE_CACHE_CAP}" || failed=1
  remove_crew_test_volumes || failed=1
  run_prune volume -f || failed=1
  return "${failed}"
}

# The installed copy is this script byte for byte, so its own --check and
# install would compare it with itself and read "matches" after any drift.
if [[ "${1:-}" != --prune && "${SELF}" == "$(realpath -m "${PRUNE_BIN}")" ]]; then
  if [[ ! -f "${PRUNE_REPO_COPY}" || "$(realpath "${PRUNE_REPO_COPY}")" == "${SELF}" ]]; then
    echo "${SELF} is the installed copy and cannot compare with itself;" \
      "no repository copy at ${PRUNE_REPO_COPY} (set PRUNE_REPO_COPY)" >&2
    exit 2
  fi
  echo "${SELF} is the installed copy; running the repository copy ${PRUNE_REPO_COPY}"
  exec bash "${PRUNE_REPO_COPY}" "$@"
fi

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
