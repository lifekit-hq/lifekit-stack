#!/usr/bin/env bash
# prove.sh — proves install-memory-protection.sh against a real, throwaway
# systemd and Docker: install the drop-in, read system.slice's live memory.low,
# check what a container's reservation does to --check, then uninstall and read
# the protection gone. CI runs it on a GitHub-hosted runner (own systemd and
# Docker, discarded after the job) before the drop-in is installed on lifekit-vps.
#
#   prove.sh   needs root (or passwordless sudo), systemd with cgroup v2, Docker
#
# The wanted value is this checkout's own compose reservation, so the proof
# installs exactly what lifekit-vps gets.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALLER="${HERE}/install-memory-protection.sh"
DROPIN=/etc/systemd/system/system.slice.d/50-lifekit-memory-protection.conf
IMAGE="${MEMORY_PROVE_IMAGE:-alpine:3.21}"
SUDO=""
[[ "$(id -u)" == 0 ]] || SUDO="sudo"
NAME="memprove$$"
FAILED=0
STAMPS="$(mktemp -d)"
export LIFEKIT_INSTALLED_DIR="${STAMPS}"

say() { printf '\n\033[1;34m→ %s\033[0m\n' "$*"; }
ok() { printf '  ok   %s\n' "$*"; }
bad() {
  printf '  FAIL %s\n' "$*"
  FAILED=1
}

expect() { # expect <label> <actual> <wanted>
  if [[ "$2" == "$3" ]]; then ok "$1: $2"; else bad "$1: got '$2', wanted '$3'"; fi
}

check_exit() {
  local rc=0
  bash "${INSTALLER}" --check >/dev/null 2>&1 || rc=$?
  echo "${rc}"
}

cleanup() {
  docker rm -f "${NAME}" >/dev/null 2>&1 || true
  ${SUDO} env LIFEKIT_INSTALLED_DIR="${STAMPS}" bash "${INSTALLER}" --uninstall >/dev/null 2>&1 || true
  rm -rf "${STAMPS}"
}
trap cleanup EXIT

# Compose's own reading of the one reservation the checkout declares, in bytes,
# so the proof does not share the installer's parser. A new reservation in
# another compose file fails the install check below until it is added here.
WANT="$(docker compose -f "${HERE}/../../compose/openclaw/docker-compose.yml" config --format json |
  jq -r '.services["openclaw-gateway"].deploy.resources.reservations.memory')"
say "the gateway reserves ${WANT} bytes"
[[ "${WANT}" =~ ^[1-9][0-9]*$ ]] || { bad "no gateway reservation to prove (${WANT})"; exit 1; }

docker pull --quiet "${IMAGE}" >/dev/null

say "before the install"
expect "system.slice memory.low" "$(cat /sys/fs/cgroup/system.slice/memory.low)" 0
expect "--check exit" "$(check_exit)" 1

say "install"
${SUDO} env LIFEKIT_INSTALLED_DIR="${STAMPS}" bash "${INSTALLER}"
expect "system.slice memory.low" "$(cat /sys/fs/cgroup/system.slice/memory.low)" "${WANT}"
expect "systemd MemoryLow" "$(systemctl show -p MemoryLow --value system.slice)" "${WANT}"
expect "--check exit" "$(check_exit)" 0
if [[ -s "${STAMPS}/memory-protection" ]]; then ok "install stamp written"; else bad "no install stamp"; fi

say "install again (idempotent)"
again="$(${SUDO} env LIFEKIT_INSTALLED_DIR="${STAMPS}" bash "${INSTALLER}")"
if [[ "${again}" == *"already matches"* ]]; then ok "second install changes nothing"; else bad "second install rewrote the drop-in"; fi

say "a container reserving what the slice protects"
docker run -d --name "${NAME}" --memory-reservation "${WANT}" "${IMAGE}" sleep 600 >/dev/null
expect "--check exit" "$(check_exit)" 0
docker rm -f "${NAME}" >/dev/null

say "a container reserving more than the slice protects"
docker run -d --name "${NAME}" --memory-reservation "$((WANT + 1073741824))" "${IMAGE}" sleep 600 >/dev/null
expect "--check exit" "$(check_exit)" 1
named="$(bash "${INSTALLER}" --check 2>&1 || true)"
if [[ "${named}" == *"${NAME} reserves"* ]]; then ok "--check names the container"; else bad "--check does not name the container"; fi
docker rm -f "${NAME}" >/dev/null

say "a hand edit of the drop-in"
${SUDO} sed -i 's/^MemoryLow=.*/MemoryLow=1073741824/' "${DROPIN}"
${SUDO} systemctl daemon-reload
expect "--check exit" "$(check_exit)" 1
${SUDO} env LIFEKIT_INSTALLED_DIR="${STAMPS}" bash "${INSTALLER}" >/dev/null
expect "system.slice memory.low after the reinstall" "$(cat /sys/fs/cgroup/system.slice/memory.low)" "${WANT}"

say "uninstall (the undo)"
${SUDO} env LIFEKIT_INSTALLED_DIR="${STAMPS}" bash "${INSTALLER}" --uninstall
expect "system.slice memory.low" "$(cat /sys/fs/cgroup/system.slice/memory.low)" 0
expect "systemd MemoryLow" "$(systemctl show -p MemoryLow --value system.slice)" 0
if [[ ! -e "${DROPIN}" ]]; then ok "drop-in removed"; else bad "drop-in still there"; fi
if [[ ! -e "${STAMPS}/memory-protection" ]]; then ok "install stamp removed"; else bad "install stamp still there"; fi
expect "--check exit" "$(check_exit)" 1

say "uninstall again (idempotent)"
if ${SUDO} env LIFEKIT_INSTALLED_DIR="${STAMPS}" bash "${INSTALLER}" --uninstall >/dev/null; then
  ok "second uninstall exits 0"
else
  bad "second uninstall failed"
fi

if [[ "${FAILED}" != 0 ]]; then
  echo "memory protection proof: FAILED"
  exit 1
fi
echo "memory protection proof: all checks passed"
