#!/usr/bin/env bash
# install-crew-limits.sh — installs the crew container limiter
# (scripts/crew-limits/crew_limits.py) as the systemd service
# lifekit-crew-limits, so every container no deployed project owns runs below
# the services: CPU weight 20, at most 4 processors, 3 GiB of memory and 1 GiB
# of swap, keeping any lower limit the container sets. Evidence, 2026-12-20 to
# 24: crew and CI containers used 2.4 cores on average, more than all services
# together, and 284 of 784 .NET containers had no memory limit.
#
# Why a service of its own. Checked first, unchanged:
#   - dockerd has no default CPU or memory limit for containers, and no per-label
#     default; its `cgroup-parent` would put every container, services too,
#     under one parent. Every daemon.json key also needs a dockerd restart.
#   - systemd slices cap a cgroup tree, but a container's cgroup is created by
#     dockerd, so a slice cannot tell a crew container from a service.
#   - The crew's containers are started by other repositories' CI and tests
#     (five of them), so adding limits to each compose file is not one change.
# So the service watches `docker events` and runs `docker update` on each new
# crew container. It needs no dockerd restart.
#
# Modes:
#   (default)   copy the limiter, write the unit, enable and start it (root;
#               bootstrap-vps.sh runs it). Idempotent.
#   --check     read-only: exit 0 only when the installed copy and unit match
#               this checkout, the service is enabled and active, and no running
#               crew container exceeds the limits; 1 otherwise. deploy.sh runs
#               it after `up` as a report-only line.
#   --report    --check for the deploy: when it fails, print one red line saying
#               how to apply the install, and exit 0, so a host fact the deploy
#               has no sudo to fix never fails it
#   --uninstall stop and disable the service, remove the unit, the copy and the
#               install stamp
#               (root). Idempotent. Containers already limited keep their
#               limits until they are recreated; new ones start unlimited.
#
# Env overrides (testing, to dry-run without touching the host):
#   CREW_LIMITS_UNIT_DIR  where the unit goes (default /etc/systemd/system)
#   CREW_LIMITS_BIN       where the limiter copy goes (default /usr/local/lib/lifekit-crew-limits/crew_limits.py)
#   CREW_LIMITS_LIST      the deployed-project list the service reads (default: this checkout's scripts/lib/deployed-projects.json)
#   LIFEKIT_INSTALLED_DIR where the install stamp goes (scripts/lib/install-stamp.sh)

set -euo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE="${SELF_DIR}/crew_limits.py"
UNIT_DIR="${CREW_LIMITS_UNIT_DIR:-/etc/systemd/system}"
BIN="${CREW_LIMITS_BIN:-/usr/local/lib/lifekit-crew-limits/crew_limits.py}"
LIST="${CREW_LIMITS_LIST:-${SELF_DIR}/../lib/deployed-projects.json}"
LIST="$(realpath "${LIST}")"
SERVICE=lifekit-crew-limits
UNIT="${UNIT_DIR}/${SERVICE}.service"

say() { printf '\n\033[1;34m→ %s\033[0m\n' "$*"; }

want_bin() { cat "${SOURCE}"; }

want_unit() {
  cat <<EOT
# Managed by lifekit-stack scripts/crew-limits/install-crew-limits.sh — do not hand-edit.
[Unit]
Description=Hold containers no deployed project owns below the services (docker update on start)
After=docker.service
Requires=docker.service

[Service]
ExecStart=/usr/bin/python3 -B ${BIN} watch --list ${LIST}
Restart=always
RestartSec=5
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=read-only
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
EOT
}

matches() {
  [[ -f "$1" ]] && diff -q <("$2") "$1" >/dev/null 2>&1 &&
    [[ "$2" != want_bin || -x "$1" ]]
}

check() {
  local mismatch=0 enabled active
  if matches "${BIN}" want_bin; then echo "  ${BIN}: matches"; else
    echo "  ${BIN}: absent or does not match the repository content"
    mismatch=1
  fi
  if matches "${UNIT}" want_unit; then echo "  ${UNIT}: matches"; else
    echo "  ${UNIT}: absent or does not match the repository content"
    mismatch=1
  fi
  enabled="$(systemctl is-enabled "${SERVICE}.service" 2>&1 || true)"
  active="$(systemctl is-active "${SERVICE}.service" 2>&1 || true)"
  echo "  ${SERVICE}.service: ${enabled}, ${active}"
  [[ "${enabled}" == enabled && "${active}" == active ]] || mismatch=1
  if [[ -f "${BIN}" ]]; then
    python3 "${BIN}" audit --list "${LIST}" || mismatch=1
  fi
  return "${mismatch}"
}

install_all() {
  local item path gen tmp changed=0
  for item in "${BIN}:want_bin" "${UNIT}:want_unit"; do
    path="${item%:*}" gen="${item##*:}"
    if matches "${path}" "${gen}"; then
      say "${path} already matches, skipping"
      continue
    fi
    install -d -m 755 "$(dirname "${path}")"
    tmp="$(mktemp "${path}.XXXXXX")"
    trap 'rm -f "${tmp}"' EXIT
    "${gen}" >"${tmp}"
    if [[ "${gen}" == want_bin ]]; then chmod 755 "${tmp}"; else chmod 644 "${tmp}"; fi
    mv "${tmp}" "${path}"
    trap - EXIT
    say "Wrote ${path}"
    changed=1
  done
  if [[ "${changed}" == 1 ]]; then
    systemctl daemon-reload
  fi
  systemctl enable "${SERVICE}.service"
  # restart picks up a changed copy; on an unchanged one it only re-sweeps.
  if [[ "${changed}" == 1 ]]; then
    systemctl restart "${SERVICE}.service"
  else
    systemctl start "${SERVICE}.service"
  fi
  say "${SERVICE}.service enabled and running"
  # Record the installed commit (issue 689; the release gauge reads it).
  bash "${SELF_DIR}/../lib/install-stamp.sh" crew-limits
}

uninstall_all() {
  systemctl disable --now "${SERVICE}.service" 2>/dev/null || true
  rm -f "${UNIT}" "${BIN}" "${LIFEKIT_INSTALLED_DIR:-${INSTALL_ROOT:-}/var/lib/lifekit/installed}/crew-limits"
  rmdir "$(dirname "${BIN}")" 2>/dev/null || true
  systemctl daemon-reload
  say "${SERVICE}.service removed"
}

case "${1:-}" in
  --check) check ;;
  --report)
    say "crew container limits (host fact, report-only)"
    check || printf '\033[1;31m✗ crew container limits: the box has not converged on the repository limiter (installed copy, unit, running service, containers within the limits); apply it with the root step in docs/runbook.md "Crew container limits"\033[0m\n' >&2
    ;;
  --uninstall) uninstall_all ;;
  "") install_all ;;
  *)
    echo "usage: $0 [--check|--report|--uninstall]" >&2
    exit 64
    ;;
esac
