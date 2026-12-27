#!/usr/bin/env bash
# install-vault-writer.sh - install the host's vault writer (root): the hourly
# doc-door log flush, the host timer that writes the vault the gateway mounts
# read-only (docs/runbook.md "Vault writer (host timers)", lifekit-stack#917):
#
#   sudo bash /srv/lifekit-stack/scripts/vault-writer/install-vault-writer.sh
#
# Only the two unit files are installed: the service runs door.py from the
# deploy checkout, so a merge is live on the next run. It skips while
# /srv/memory has no clone. A timer new to the host is enabled and started; a
# re-run leaves a timer that is already installed and disabled off
# (scripts/lib/timers.sh).
#
# It also retires the weekly model pass this installer used to install: the
# timer is stopped and disabled, and the three unit files are removed. The
# weekly audit's findings reach the Infinitary Inbox instead
# (scripts/memory-audit, docs/runbook.md "Weekly vault audit (host timer)").
#
# Tests set INSTALL_ROOT (a prefix for every installed path) and SYSTEMCTL; an
# INSTALL_ROOT run needs no root.

set -euo pipefail

INSTALL_ROOT="${INSTALL_ROOT:-}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/timers.sh
source "$HERE/../lib/timers.sh"

if [[ -z "$INSTALL_ROOT" && $EUID -ne 0 ]]; then
  echo "Must run as root (sudo)." >&2
  exit 1
fi

UNIT_DIR="$INSTALL_ROOT/etc/systemd/system"
TIMERS=(lifekit-vault-log-flush.timer)
RETIRED=(lifekit-vault-model-pass.timer lifekit-vault-model-pass.service lifekit-vault-owner-calls.service)
off="$(timers_off "$UNIT_DIR" "${TIMERS[@]}")"
install -d -m 755 "$UNIT_DIR"
for unit in lifekit-vault-log-flush.service lifekit-vault-log-flush.timer; do
  install -m 644 "$HERE/$unit" "$UNIT_DIR/$unit"
done
if [[ -e "$UNIT_DIR/lifekit-vault-model-pass.timer" ]]; then
  "$SYSTEMCTL" disable --now lifekit-vault-model-pass.timer || true
fi
for unit in "${RETIRED[@]}"; do
  rm -f "$UNIT_DIR/$unit"
done
"$SYSTEMCTL" daemon-reload
timers_enable "$off" "${TIMERS[@]}"
echo "vault writer installed: lifekit-vault-log-flush.timer"

# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/../lib/install-stamp.sh" vault-writer
