#!/usr/bin/env bash
# install-memory-protection.sh — backs the services' compose memory reservations
# with system.slice's own protection, so the kernel takes other memory first.
#
# A compose memory reservation (deploy.resources.reservations.memory) is the
# container's cgroup memory.low. The kernel caps a cgroup's protection at what
# its parent gives it, and a container's parent is system.slice, whose
# MemoryLow is 0 by default: there a reservation protects nothing. This writes a
# drop-in that sets system.slice's MemoryLow to the sum of the reservations the
# compose files of this checkout declare (issue 899: the OpenClaw gateway's
# 3 GiB, docs/runbook.md "Gateway memory protection").
#
# Checked first, unchanged: `systemctl set-property` writes the same setting
# into systemd's own system.control file, which a hand-run set-property also
# writes, so a check could not tell this value from one set by hand; dockerd
# has no option for a slice's protection; and a compose cgroup_parent only
# moves the container under another slice that needs the same setting. So a
# drop-in this script owns, read back from the live cgroup.
#
# Modes:
#   (default)   write the drop-in (or remove it when no reservation is
#               declared), reload systemd, write the live value and read it
#               back (root; bootstrap-vps.sh runs it). Idempotent.
#   --check     read-only: exit 0 only when the drop-in matches this checkout,
#               system.slice's live memory.low equals it, and the running
#               containers reserve no more than it protects; 1 otherwise.
#   --report    --check for the deploy: when it fails, print one red line saying
#               how to apply the install, and exit 0, so a host fact the deploy
#               has no sudo to fix never fails it
#   --uninstall remove the drop-in and the install stamp, reload systemd and
#               write the live value 0 (root). Idempotent. The reservations stay
#               declared and protect nothing again.
#
# Env overrides (testing, to dry-run without touching the host):
#   MEMORY_PROTECTION_DROPIN  the drop-in (default /etc/systemd/system/system.slice.d/50-lifekit-memory-protection.conf)
#   MEMORY_PROTECTION_CGROUP  system.slice's cgroup directory (default /sys/fs/cgroup/system.slice)
#   MEMORY_PROTECTION_COMPOSE where the compose files are read (default: this checkout's compose/)
#   LIFEKIT_INSTALLED_DIR     where the install stamp goes (scripts/lib/install-stamp.sh)

set -euo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DROPIN="${MEMORY_PROTECTION_DROPIN:-/etc/systemd/system/system.slice.d/50-lifekit-memory-protection.conf}"
CGROUP="${MEMORY_PROTECTION_CGROUP:-/sys/fs/cgroup/system.slice}"
COMPOSE="${MEMORY_PROTECTION_COMPOSE:-${SELF_DIR}/../../compose}"

say() { printf '\n\033[1;34m→ %s\033[0m\n' "$*"; }

gib() { awk -v b="$1" 'BEGIN { printf "%.2f GiB", b / 1073741824 }'; }

# The bytes every service in the checkout's compose files reserves, summed.
# Compose writes a size as a number with an optional b, k, m or g unit (kb, mb
# and gb too); a bare number is bytes.
want_bytes() {
  python3 - "${COMPOSE}" <<'PY'
import pathlib, re, sys
import yaml

UNITS = {"": 1, "b": 1, "k": 1024, "m": 1024**2, "g": 1024**3}


def size(v):
    m = re.fullmatch(r"\s*(\d+)\s*([bkmg]?)b?\s*", str(v), re.I)
    if not m:
        sys.exit(f"memory reservation {v!r} is not a size compose reads")
    return int(m.group(1)) * UNITS[m.group(2).lower()]


total = 0
for path in sorted(pathlib.Path(sys.argv[1]).glob("**/docker-compose.yml")):
    doc = yaml.safe_load(path.read_text()) or {}
    for svc in (doc.get("services") or {}).values():
        res = (((svc or {}).get("deploy") or {}).get("resources") or {}).get("reservations") or {}
        if "memory" in res:
            total += size(res["memory"])
        elif "mem_reservation" in (svc or {}):
            total += size(svc["mem_reservation"])
print(total)
PY
}

want_dropin() {
  cat <<EOT
# Managed by lifekit-stack scripts/memory-protection/install-memory-protection.sh — do not hand-edit.
# The sum of the services' compose memory reservations: without it here a
# container's reservation (its cgroup memory.low) protects nothing.
[Slice]
MemoryLow=$1
EOT
}

live_low() {
  if [[ -r "${CGROUP}/memory.low" ]]; then cat "${CGROUP}/memory.low"; else echo unreadable; fi
}

# "<bytes> <name>" for each running container that reserves memory.
reservations() {
  local ids
  ids="$(docker ps -q 2>/dev/null)" || return 1
  [[ -z "${ids}" ]] && return 0
  # A crew container can exit between the list and the inspect; inspect then
  # fails for it alone and still prints the others.
  # shellcheck disable=SC2086 # one argument per container id
  { docker inspect --format '{{.HostConfig.MemoryReservation}} {{.Name}}' ${ids} 2>/dev/null || true; } |
    awk '$1 > 0 { sub(/^\//, "", $2); print $1, $2 }'
}

check() {
  local want low mismatch=0 rows reserved=0
  want="$(want_bytes)"
  if [[ "${want}" == 0 ]]; then
    if [[ -e "${DROPIN}" ]]; then
      echo "  ${DROPIN}: present, but the compose files reserve nothing"
      mismatch=1
    else
      echo "  no compose reservation, no drop-in"
    fi
  elif [[ -f "${DROPIN}" ]] && diff -q <(want_dropin "${want}") "${DROPIN}" >/dev/null 2>&1; then
    echo "  ${DROPIN}: matches (MemoryLow ${want}, $(gib "${want}"))"
  else
    echo "  ${DROPIN}: absent or not MemoryLow ${want} ($(gib "${want}"), the compose reservations' sum)"
    mismatch=1
  fi
  low="$(live_low)"
  if [[ "${low}" == "${want}" ]]; then
    echo "  system.slice memory.low: ${low}"
  else
    echo "  system.slice memory.low: ${low}, want ${want}"
    mismatch=1
  fi
  if ! rows="$(reservations)"; then
    echo "  running containers: docker did not answer"
    return 1
  fi
  while read -r bytes name; do
    [[ -n "${bytes}" ]] || continue
    echo "  ${name} reserves ${bytes} ($(gib "${bytes}"))"
    reserved=$((reserved + bytes))
  done <<<"${rows}"
  if [[ "${low}" =~ ^[0-9]+$ ]] && ((reserved > low)); then
    echo "  running containers reserve ${reserved}, more than system.slice protects (${low}): each gets a share"
    mismatch=1
  fi
  return "${mismatch}"
}

reload_and_verify() {
  local want="$1" low unit
  systemctl daemon-reload
  unit="$(systemctl show -p MemoryLow --value system.slice)"
  if [[ "${unit}" != "${want}" ]]; then
    echo "systemd reads system.slice MemoryLow ${unit} after the reload, want ${want}: another drop-in or a set-property file overrides it (systemctl cat system.slice)" >&2
    return 1
  fi
  # systemd writes a slice's changed MemoryLow into its cgroup only when it next
  # sets the cgroup up (a unit under the slice starting), not on daemon-reload,
  # so the value is written here too; systemd's own later write is the same.
  echo "${want}" >"${CGROUP}/memory.low"
  low="$(live_low)"
  if [[ "${low}" != "${want}" ]]; then
    echo "system.slice memory.low is ${low} after the reload, want ${want}" >&2
    return 1
  fi
  say "system.slice memory.low: ${low} ($(gib "${low}"))"
}

install_all() {
  local want tmp
  want="$(want_bytes)"
  if [[ "${want}" == 0 ]]; then
    say "the compose files reserve no memory: removing any drop-in"
    rm -f "${DROPIN}"
    reload_and_verify 0
  elif [[ -f "${DROPIN}" ]] && diff -q <(want_dropin "${want}") "${DROPIN}" >/dev/null 2>&1; then
    say "${DROPIN} already matches, skipping"
    reload_and_verify "${want}"
  else
    install -d -m 755 "$(dirname "${DROPIN}")"
    tmp="$(mktemp "${DROPIN}.XXXXXX")"
    trap 'rm -f "${tmp}"' EXIT
    want_dropin "${want}" >"${tmp}"
    chmod 644 "${tmp}"
    mv "${tmp}" "${DROPIN}"
    trap - EXIT
    say "Wrote ${DROPIN} (MemoryLow ${want})"
    reload_and_verify "${want}"
  fi
  # Record the installed commit (issue 689; the release gauge reads it).
  bash "${SELF_DIR}/../lib/install-stamp.sh" memory-protection
}

uninstall_all() {
  rm -f "${DROPIN}" "${LIFEKIT_INSTALLED_DIR:-${INSTALL_ROOT:-}/var/lib/lifekit/installed}/memory-protection"
  rmdir "$(dirname "${DROPIN}")" 2>/dev/null || true
  reload_and_verify 0
  say "${DROPIN} removed"
}

case "${1:-}" in
  --check) check ;;
  --report)
    say "service memory protection (host fact, report-only)"
    check || printf '\033[1;31m✗ service memory protection: system.slice does not back the compose memory reservations (drop-in, live memory.low, running reservations); apply it with the root step in docs/runbook.md "Gateway memory protection"\033[0m\n' >&2
    ;;
  --uninstall) uninstall_all ;;
  "") install_all ;;
  *)
    echo "usage: $0 [--check|--report|--uninstall]" >&2
    exit 64
    ;;
esac
