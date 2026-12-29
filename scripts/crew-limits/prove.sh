#!/usr/bin/env bash
# prove.sh — proves install-crew-limits.sh and crew_limits.py against a real,
# throwaway Docker daemon: install the service, check what it limits and what it
# leaves alone, then uninstall and check new containers start unlimited again.
# CI runs it on a GitHub-hosted runner (own Docker daemon and systemd, discarded
# after the job) before the service is installed on lifekit-vps.
#
#   prove.sh            full run: needs root (or passwordless sudo), systemd, Docker
#   CREW_PROVE_SYSTEMD=0 prove.sh
#                       limiter only, started by hand against $DOCKER_HOST (a
#                       docker:dind daemon): no install, check or uninstall steps
#
# Weights are read from the cgroup, not from `docker inspect`: the conversion from
# --cpu-shares to cgroup v2 weight belongs to runc, and the goal is weight 20.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SYSTEMD="${CREW_PROVE_SYSTEMD:-1}"
IMAGE="${CREW_PROVE_IMAGE:-alpine:3.21}"
SUDO=""
[[ "$(id -u)" == 0 ]] || SUDO="sudo --preserve-env=DOCKER_HOST"
PREFIX="crewprove$$"
FAILED=0
WATCH_PID=""

say() { printf '\n\033[1;34m→ %s\033[0m\n' "$*"; }
ok() { printf '  ok   %s\n' "$*"; }
bad() {
  printf '  FAIL %s\n' "$*"
  FAILED=1
}

expect() { # expect <label> <actual> <wanted>
  if [[ "$2" == "$3" ]]; then ok "$1: $2"; else bad "$1: got '$2', wanted '$3'"; fi
}

field() { docker inspect --format "$2" "${PREFIX}-$1"; }

weight() {
  local id dir
  id="$(docker inspect --format '{{.Id}}' "${PREFIX}-$1")"
  dir="$(find /sys/fs/cgroup -type d \( -name "docker-${id}.scope" -o -name "${id}" \) 2>/dev/null | head -1)"
  [[ -n "${dir}" ]] && cat "${dir}/cpu.weight" || echo unreadable
}

start() { # start <name> [docker run args...]
  local name="$1"
  shift
  docker run -d --name "${PREFIX}-${name}" "$@" "${IMAGE}" sleep 600 >/dev/null
}

# The limiter updates a container just after its start event, in three calls
# whose last sets the memory: wait for it, at most 30 s, so no check reads a
# container between two of them.
settle() {
  for _ in $(seq 1 30); do
    [[ "$(field "$1" '{{.HostConfig.Memory}}')" == 0 ]] || return 0
    sleep 1
  done
}

cleanup() {
  [[ -z "${WATCH_PID}" ]] || kill "${WATCH_PID}" 2>/dev/null || true
  docker ps -aq --filter "name=${PREFIX}-" | xargs -r docker rm -f >/dev/null 2>&1 || true
  if [[ "${SYSTEMD}" == 1 ]]; then ${SUDO} bash "${HERE}/install-crew-limits.sh" --uninstall >/dev/null 2>&1 || true; fi
}
trap cleanup EXIT

docker pull --quiet "${IMAGE}" >/dev/null

# runc 1.3.2 and later convert --cpu-shares 126 to cgroup v2 weight 20; an older
# runc reads it as 5. Say so, rather than blame the limiter for the runtime.
start ref --cpu-shares 126
if [[ "$(weight ref)" != 20 ]]; then
  echo "this runc reads --cpu-shares 126 as cpu.weight $(weight ref), not 20; the conversion is runc's, so the weight checks fail here"
  FAILED=1
fi
docker rm -f "${PREFIX}-ref" >/dev/null

if [[ "${SYSTEMD}" == 1 ]]; then
  say "install"
  ${SUDO} bash "${HERE}/install-crew-limits.sh"
  ${SUDO} bash "${HERE}/install-crew-limits.sh" # a second run changes nothing
  if ${SUDO} bash "${HERE}/install-crew-limits.sh" --check; then ok "--check passes after install"; else bad "--check after install"; fi
else
  say "limiter started by hand"
  python3 "${HERE}/crew_limits.py" watch &
  WATCH_PID=$!
  sleep 3
fi

say "containers started while the limiter runs"
LABEL_PROJECT="com.docker.compose.project"
LABEL_ONEOFF="com.docker.compose.oneoff"
PROJECT="$(python3 "${HERE}/../lib/deployed_projects.py" projects | head -1)"
# The limiter handles start events in order, so once the last container is
# limited the earlier ones have been looked at too.
start lower --memory 512m --cpus 2 --cpu-shares 50
start service --label "${LABEL_PROJECT}=${PROJECT}" --label "${LABEL_ONEOFF}=False"
start noswap --memory 512m --memory-swap 512m
start oneoff --label "${LABEL_PROJECT}=${PROJECT}" --label "${LABEL_ONEOFF}=True"
# A `docker run` of an image compose built: the image's project and service
# labels, and no oneoff label, which only compose sets.
start imagerun --label "${LABEL_PROJECT}=${PROJECT}" --label "com.docker.compose.service=svc"
start high --memory 6g --cpu-shares 1024
start quota --cpu-quota 800000
start crew
settle crew

GIB=1073741824
for c in crew oneoff imagerun; do
  expect "${c} memory" "$(field "${c}" '{{.HostConfig.Memory}}')" "$((3 * GIB))"
  expect "${c} swap total" "$(field "${c}" '{{.HostConfig.MemorySwap}}')" "$((4 * GIB))"
  expect "${c} nano cpus" "$(field "${c}" '{{.HostConfig.NanoCpus}}')" 4000000000
  expect "${c} cpu weight" "$(weight "${c}")" 20
done
expect "service (listed project, not one-off) memory" "$(field service '{{.HostConfig.Memory}}')" 0
expect "service nano cpus" "$(field service '{{.HostConfig.NanoCpus}}')" 0
expect "service cpu weight" "$(weight service)" 100
expect "higher memory cut to the cap" "$(field high '{{.HostConfig.Memory}}')" "$((3 * GIB))"
expect "higher swap cut to 1 GiB above the cap" "$(field high '{{.HostConfig.MemorySwap}}')" "$((4 * GIB))"
expect "higher shares cut: cpu weight" "$(weight high)" 20
expect "quota alone cut to 4 periods" "$(field quota '{{.HostConfig.CpuQuota}}')" 400000
expect "quota alone: no --cpus conflict" "$(field quota '{{.HostConfig.NanoCpus}}')" 0
expect "quota alone still gets the weight" "$(weight quota)" 20
expect "lower memory kept" "$(field lower '{{.HostConfig.Memory}}')" 536870912
expect "lower cpus kept" "$(field lower '{{.HostConfig.NanoCpus}}')" 2000000000
expect "lower shares kept" "$(field lower '{{.HostConfig.CpuShares}}')" 50
expect "lower swap total: its own 2x memory is under the 1 GiB cap" "$(field lower '{{.HostConfig.MemorySwap}}')" 1073741824
expect "no-swap container keeps no swap" "$(field noswap '{{.HostConfig.MemorySwap}}')" 536870912
expect "no-swap container cpu" "$(field noswap '{{.HostConfig.NanoCpus}}')" 4000000000

say "a container already running when the limiter starts is swept"
if [[ "${SYSTEMD}" == 1 ]]; then
  ${SUDO} systemctl stop lifekit-crew-limits.service
  start before
  expect "unlimited while the limiter is stopped" "$(field before '{{.HostConfig.Memory}}')" 0
  ${SUDO} systemctl start lifekit-crew-limits.service
  settle before
  expect "swept memory" "$(field before '{{.HostConfig.Memory}}')" "$((3 * GIB))"
  expect "swept cpu weight" "$(weight before)" 20
fi

if [[ "${SYSTEMD}" == 1 ]]; then
  say "uninstall"
  ${SUDO} bash "${HERE}/install-crew-limits.sh" --uninstall
  ${SUDO} bash "${HERE}/install-crew-limits.sh" --uninstall # a second run changes nothing
  if [[ -e /etc/systemd/system/lifekit-crew-limits.service ]]; then bad "unit still present"; else ok "unit removed"; fi
  if systemctl is-active --quiet lifekit-crew-limits.service; then bad "service still active"; else ok "service not active"; fi
  if ${SUDO} bash "${HERE}/install-crew-limits.sh" --check >/dev/null 2>&1; then bad "--check passes after uninstall"; else ok "--check fails after uninstall"; fi
  start after
  sleep 5
  expect "after uninstall memory" "$(field after '{{.HostConfig.Memory}}')" 0
  expect "after uninstall cpu weight" "$(weight after)" 100
fi

if [[ "${FAILED}" == 0 ]]; then echo "crew limits: all checks passed"; else
  echo "crew limits: checks failed"
  exit 1
fi
