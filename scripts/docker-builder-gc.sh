#!/usr/bin/env bash
# docker-builder-gc.sh — the repository's half of /etc/docker/daemon.json:
# cap BuildKit's on-box build cache via dockerd's own builder.gc policy (a size
# ceiling; the nightly prune in scripts/docker-prune-policy.sh adds an age floor
# and a tighter 25 GB pass, and is the complement, not a substitute), keep containers running across the daemon
# restart that applies it (live-restore), give every container the same
# json-file log opts (log-opts, below), and carve the address space new
# networks come from into /24s (default-address-pools, below). Evidence: 179 GB
# of BuildKit cache accumulated on lifekit-vps from on-box builds by five GitHub
# Actions runners; /etc/docker/daemon.json didn't exist.
#
# Three modes:
#   (default)  merge builder.gc + live-restore + log-opts into daemon.json
#              (root; bootstrap-vps.sh runs it)
#   --check    read-only: compare what the running daemon enforces with the
#              values below — the ceiling from `docker buildx inspect default`,
#              live-restore and the address pools from `docker info`, the log
#              opts from every running json-file container (`docker inspect`) —
#              and require the file itself to be present (a missing daemon.json is the most broken
#              state, not a pass, and decides the verdict even when the live
#              policy cannot be read). Exit 0 match, 1 mismatch, 2 undetermined
#              (nothing definite known). deploy.sh runs it after `up`, as
#              the deploy account, and prints the result as a report-only line —
#              the deploy cannot apply this cap, see below.
#   --log-opts-live
#              read-only: exit 0 when a container created now gets the log
#              opts below, 1 when it does not (the running daemon predates
#              them), 2 undetermined. It creates one throwaway container from
#              an image a running container already uses (never started, no
#              network) and removes it. deploy.sh asks it before recreating
#              containers that predate the opts, so a daemon not yet restarted
#              does not make every deploy recreate them for nothing.
#
# Log opts (issue #786): with no log-opts every container's json-file log grew
# unbounded, and the collector's filelog/docker receiver could only label a
# line with the container id. tag={{.Name}} makes json-file write
# "attrs":{"tag":"<container name>"} on every line, which the receiver turns
# into service.name (compose/observability/otel-collector/
# otel-collector-config.yml); max-size 50m x max-file 3 caps each container at
# ~150 MB, the same policy this repository's compose files already set per
# service, now for every container on the box. A container's compose logging
# options win over these defaults key by key (same json-file driver), so
# compose services get the tag too. Log opts apply at container creation only:
# after the restart below, deploy.sh recreates its own projects' containers
# that predate them; another project's containers are recreated from their
# own saved settings by scripts/docker-log-opts-recreate.py.
#
# Address pools: with no default-address-pools, dockerd hands every new
# network a whole /16 from 172.17-31.0.0 or a /20 from 192.168.0.0/16 - 31
# networks in all, the default bridge included. On 2026-12-16 lifekit-vps held
# 30 of them and a scratch compose project failed with "all predefined address
# pools have been fully subnetted"; one more network would have stopped a
# deploy too. ADDRESS_POOLS keeps exactly those ranges, so anything that
# trusts Docker's addresses by range (the oc-relay key's from="172.16.0.0/12",
# for one) still matches, and cuts them into /24s: 254 addresses per network,
# far above any project on the box, and 4096 networks in all. Existing
# networks keep their subnets and new ones are placed around them. Like the
# log opts, the pools apply only after a restart: on SIGHUP dockerd leaves
# them unchanged (rehearsed on 2026-12-16 in a throwaway docker:29.8.2-dind:
# after the reload `docker info` still showed no pools and the next network
# took a /16; after the restart a container on an old /16 network kept its
# pid and address, and 40 of 40 new networks got non-overlapping /24s).
#
# Why 50GB (retuned from 20GB on 2026-09-20): with no daemon.json the ceiling is
# BuildKit's disk-scaled default Max Used Space — 375.3 GiB on this 503 GB box —
# which is why the cache reached 67.66 GB unchecked. Of that, 26.3 GB was cache
# shared with image layers (52 images, 88 GB) and the rest private, dangling
# records that a manual prune reclaimed. A cap below the image-shared working
# set (the old 20GB) makes GC evict live layer references on every pass, so
# every build re-runs stages that already exist; 50GB keeps that ~27 GB set
# plus ~23 GB of intermediate cache between GC passes (the cache grew ~10 GB in
# the 3 days before 2026-09-20) and is 10% of the disk. Note dockerd parses
# "50GB" with go-units RAM semantics, i.e. as 50 GiB ≈ 53.7 GB, so the steady
# state sits only ~14 GB below the 67.66 GB that motivated this work — that is
# deliberate, not slack: anything nearer the ~27 GB image-shared set trades the
# disk back for re-running build stages on every deploy.
#
# Semantics (moby daemon/internal/builder-next/worker/gc.go + BuildKit
# cache/manager.go, verified against Engine 29.5.2 on this box): a GC rule
# carries a reserved space (what GC never reclaims below) and a max used space
# (the ceiling whose breach triggers a prune) as independent knobs, and dockerd
# fills both from disk-scaled defaults when daemon.json is silent — here
# Reserved Space 47.5 GiB, Max Used Space 375.3 GiB, Min Free Space 94.06 GiB.
# Only the ceiling bounds the cache: the deprecated defaultKeepStorage is an
# alias for the reserved value alone, so setting it would have raised the floor
# 47.5 GiB -> 50 GiB and capped nothing — dockerd had run since 2026-06-12 with
# that floor while the cache grew to 67.66 GB. Hence defaultReservedSpace and
# defaultMaxUsedSpace, both at the value below: GC triggers at 50 GiB and prunes
# back to 50 GiB. `docker buildx inspect default` prints the ceiling as the
# "Max Used Space" of the last (All: true) rule — the field --check compares.
#
# Idempotent: merges builder.gc + live-restore + log-opts + default-address-pools
# into any existing daemon.json without touching unrelated keys (via `jq`; other
# log-opts keys stay too; the pools list is replaced whole), and no-ops (no
# write) if it's already at the desired value.
#
# IMPORTANT: writing this file does not apply it. dockerd only reads
# builder.*, log-opts and default-address-pools at startup (none is on its
# SIGHUP reload list), so applying them requires `systemctl restart docker`.
# Without live-restore that restart stops EVERY container on the host — this
# stack's services run with restart: on-failure and do not come back on their
# own, and the other projects on the box (finance-sentry, devclaw, dashboard,
# xui) go down with them. live-restore IS on the reload list, so the order that
# avoids the outage is: write this file, `systemctl reload docker` (SIGHUP) and
# confirm `docker info` shows live restore enabled, THEN `systemctl restart
# docker` for the cap, log opts and pools. That order was rehearsed on
# 2026-09-20 in a throwaway docker:29.5.2-dind container and held.
# docs/runbook.md "Applying the Docker builder cache cap" owns the operator
# sequence and the evidence behind it, including which part is inferred rather
# than proven. This script never
# reloads or restarts dockerd. The deploy account has no sudo, so deploy.sh
# only checks (--check) and never writes.
#
# Env overrides (mainly for testing — point DOCKER_DAEMON_JSON at a temp path
# to dry-run without touching the real host config):
#   DOCKER_DAEMON_JSON         path to daemon.json (default /etc/docker/daemon.json)
#   DOCKER_BUILDER_CACHE_CAP   the cap written to builder.gc (default below)

set -euo pipefail
# shellcheck source=scripts/lib/docker-inspect-listed.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/docker-inspect-listed.sh"

DEFAULT_CACHE_CAP=50GB
# The json-file defaults every container gets at creation (see Log opts above).
LOG_OPTS='{"tag":"{{.Name}}","max-size":"50m","max-file":"3"}'
# Docker's built-in default ranges (172.17.0.0/16 to 172.31.0.0/16, and
# 192.168.0.0/16) in /24s; see Address pools above.
ADDRESS_POOLS='[{"base":"172.17.0.0/16","size":24},{"base":"172.18.0.0/15","size":24},{"base":"172.20.0.0/14","size":24},{"base":"172.24.0.0/13","size":24},{"base":"192.168.0.0/16","size":24}]'

DAEMON_JSON="${DOCKER_DAEMON_JSON:-/etc/docker/daemon.json}"
CACHE_CAP="${DOCKER_BUILDER_CACHE_CAP:-${DEFAULT_CACHE_CAP}}"

say() { printf '\n\033[1;34m→ %s\033[0m\n' "$*"; }

# Size string -> bytes, the way dockerd parses daemon.json sizes
# (go-units RAMInBytes: GB and GiB are both 1024^3) and the way
# `docker buildx inspect` prints them (46.57GiB, 512MB, ...).
to_bytes() {
  awk -v s="$1" 'BEGIN {
    if (match(s, /^[0-9.]+/) == 0) { exit 1 }
    n = substr(s, 1, RLENGTH); u = toupper(substr(s, RLENGTH + 1))
    sub(/^ +/, "", u); sub(/IB$/, "B", u)
    p = index("BKMGTP", substr(u, 1, 1)) - 1
    if (u == "" ) { p = 0 } else if (p < 0) { exit 1 }
    printf "%.0f\n", n * (1024 ^ p)
  }'
}

UNDETERMINED=2

# Running json-file containers missing any of the log opts' keys, one name per
# line. Key presence, not value: a compose service may set its own max-size and
# still carries the opts; a container on another log driver never gets them. A
# container removed since the listing is skipped.
predating_log_opts() {
  local ids
  ids="$(docker ps -q)" || return 1
  [[ -n "${ids}" ]] || return 0
  # shellcheck disable=SC2086 # one id per word
  docker_inspect_listed ${ids} | jq -r --argjson opts "${LOG_OPTS}" '
    .[] | select(.HostConfig.LogConfig.Type == "json-file")
    | select((.HostConfig.LogConfig.Config // {}) as $c | [$opts | keys[] | in($c) | not] | any)
    | .Name | ltrimstr("/")'
}

# Exit 0 when a container created now gets the log opts, 1 when it does not,
# 2 when no probe could be made.
log_opts_live() {
  local id image probe config
  id="$(docker ps -q 2>/dev/null)" || return "${UNDETERMINED}"
  id="${id%%$'\n'*}"
  [[ -n "${id}" ]] || return "${UNDETERMINED}"
  image="$(docker inspect --format '{{.Image}}' "${id}" 2>/dev/null)" || return "${UNDETERMINED}"
  probe="$(docker create --network none --entrypoint true "${image}" 2>/dev/null)" || return "${UNDETERMINED}"
  config="$(docker inspect --format '{{json .HostConfig.LogConfig}}' "${probe}" 2>/dev/null || true)"
  docker rm -f -v "${probe}" >/dev/null 2>&1 || true
  [[ -n "${config}" ]] || return "${UNDETERMINED}"
  jq -e --argjson opts "${LOG_OPTS}" \
    '.Type == "json-file" and ((.Config // {}) as $c | $opts | to_entries | all($c[.key] == .value))' \
    <<<"${config}" >/dev/null || return 1
}

check() {
  local inspect want live want_b live_b file_ok=1 lr undetermined="${UNDETERMINED}" stale log_ok=1
  local pools pools_ok=1 pools_known=1
  if [[ -f "${DAEMON_JSON}" ]]; then
    echo "  ${DAEMON_JSON}: builder.gc = $(jq -c '.builder.gc // "absent"' "${DAEMON_JSON}" 2>/dev/null || echo unreadable), live-restore = $(jq -c '."live-restore" // "absent"' "${DAEMON_JSON}" 2>/dev/null || echo unreadable), log-opts = $(jq -c '."log-opts" // "absent"' "${DAEMON_JSON}" 2>/dev/null || echo unreadable), default-address-pools = $(jq -c '."default-address-pools" // "absent"' "${DAEMON_JSON}" 2>/dev/null || echo unreadable)"
    if ! jq -e --argjson opts "${LOG_OPTS}" '(."log-opts" // {}) as $c | $opts | to_entries | all($c[.key] == .value)' \
      "${DAEMON_JSON}" >/dev/null 2>&1; then
      echo "  ${DAEMON_JSON}: log-opts is not the repository value ${LOG_OPTS}"
      file_ok=0
      undetermined=1
    fi
    if ! jq -e --argjson want "${ADDRESS_POOLS}" '."default-address-pools" == $want' \
      "${DAEMON_JSON}" >/dev/null 2>&1; then
      echo "  ${DAEMON_JSON}: default-address-pools is not the repository value ${ADDRESS_POOLS}"
      file_ok=0
      undetermined=1
    fi
  else
    echo "  ${DAEMON_JSON}: absent (mismatch: the running daemon's policy is not repository-owned until this file exists)"
    file_ok=0
    undetermined=1
  fi
  if stale="$(predating_log_opts 2>/dev/null)"; then
    if [[ -n "${stale}" ]]; then
      echo "  live containers: $(wc -l <<<"${stale}") running json-file container(s) without the log opts (created before them): $(paste -sd ' ' <<<"${stale}")"
      log_ok=0
      undetermined=1
    else
      echo "  live containers: every running json-file container carries the log opts"
    fi
  else
    echo "  live containers: could not read their log opts"
    log_ok=0
  fi
  lr="$(docker info --format '{{.LiveRestoreEnabled}}' 2>/dev/null || echo unknown)"
  echo "  live daemon: live-restore = ${lr}; repository value = true"
  # docker info spells the keys Base and Size where daemon.json has base and
  # size, and prints null for a daemon started without pools.
  if pools="$(docker info --format '{{json .DefaultAddressPools}}' 2>/dev/null)"; then
    if jq -e --argjson want "${ADDRESS_POOLS}" '[.[]? | {base: .Base, size: .Size}] == $want' \
      <<<"${pools}" >/dev/null 2>&1; then
      echo "  live daemon: default address pools = the repository value"
    else
      echo "  live daemon: default address pools = ${pools}; repository value = ${ADDRESS_POOLS}"
      pools_ok=0
      undetermined=1
    fi
  else
    echo "  live daemon: could not read the default address pools"
    pools_known=0
  fi
  want="${CACHE_CAP}"
  if ! inspect="$(docker buildx inspect default 2>&1)"; then
    echo "  live daemon policy: \`docker buildx inspect default\` failed: ${inspect}"
    return "${undetermined}"
  fi
  # Only the last (All: true) rule's Max Used Space is the ceiling that bounds
  # the cache; the earlier, filtered rules cap unrelated subsets. Scope the
  # read to that rule, so a policy where it carries no ceiling reads as
  # undetermined instead of as some other rule's number.
  live="$(awk '
    /^[[:space:]]*All:/ { in_all = ($2 == "true"); if (in_all) v = ""; next }
    in_all && /^[[:space:]]*Max Used Space:/ { v = $4 }
    END { print v }' <<<"${inspect}")"
  echo "  live daemon policy (docker buildx inspect default): max used space = ${live:-unreadable}; repository cap = ${want}"
  if [[ -z "${live}" ]]; then
    return "${undetermined}"
  fi
  want_b="$(to_bytes "${want}")"
  if ! live_b="$(to_bytes "${live}")"; then
    return "${undetermined}"
  fi
  # buildx prints 2 decimals (46.57GiB, 47.5GiB), so allow 1% rounding.
  awk -v w="${want_b}" -v l="${live_b}" 'BEGIN { d = w - l; if (d < 0) d = -d; exit !(d <= w / 100) }' || return 1
  [[ "${lr}" == "true" && "${file_ok}" == 1 && "${pools_ok}" == 1 ]] || return 1
  [[ "${log_ok}" == 1 && "${pools_known}" == 1 ]] || return "${undetermined}"
}

if [[ "${1:-}" == "--check" ]]; then
  status=0
  check || status=$?
  exit "${status}"
fi

if [[ "${1:-}" == "--log-opts-live" ]]; then
  status=0
  log_opts_live || status=$?
  exit "${status}"
fi

if [[ -f "$DAEMON_JSON" ]]; then
  existing="$(cat "$DAEMON_JSON")"
else
  existing="{}"
fi

merged="$(jq --arg cap "$CACHE_CAP" --argjson logopts "$LOG_OPTS" --argjson pools "$ADDRESS_POOLS" \
  '."live-restore" = true
   | ."default-address-pools" = $pools
   | ."log-opts" = ((."log-opts" // {}) + $logopts)
   | .builder //= {} | .builder.gc //= {}
   | .builder.gc.enabled = true
   | .builder.gc.defaultReservedSpace = $cap
   | .builder.gc.defaultMaxUsedSpace = $cap
   | del(.builder.gc.defaultKeepStorage)' \
  <<<"$existing")"

if [[ "$(jq -Sc . <<<"$existing")" == "$(jq -Sc . <<<"$merged")" ]]; then
  say "Docker builder GC cap + live-restore + log-opts + address pools already configured in $DAEMON_JSON (cap=$CACHE_CAP), skipping"
  exit 0
fi

install -d -m 755 "$(dirname "$DAEMON_JSON")"
tmp="$(mktemp "${DAEMON_JSON}.XXXXXX")"
trap 'rm -f "$tmp"' EXIT
jq . <<<"$merged" >"$tmp"
chmod 644 "$tmp"
mv "$tmp" "$DAEMON_JSON"
trap - EXIT

say "Wrote Docker builder GC cap (cap=$CACHE_CAP) + live-restore + log-opts + address pools to $DAEMON_JSON"
cat <<EOF

NOTE: this only takes effect after dockerd re-reads its config, and the cap,
the log opts and the address pools need a restart. Do not run these here —
schedule them deliberately and run them by hand, in this order (docs/runbook.md):

    systemctl reload docker                              # SIGHUP: live-restore only
    docker info --format '{{.LiveRestoreEnabled}}'       # must print true before going on
    systemctl restart docker                             # applies the cap, log opts and pools; containers stay up

Then a full deploy recreates this repository's containers with the log opts;
scripts/docker-log-opts-recreate.py recreates the other containers --check
names (docs/runbook.md). After that:

    bash scripts/docker-builder-gc.sh --check            # exit 0; Max Used Space at the cap, not 375.3GiB, and the /24 pools live

Restarting BEFORE live-restore reads true stops every container on the host.

EOF
