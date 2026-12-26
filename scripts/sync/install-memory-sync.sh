#!/usr/bin/env bash
# install-memory-sync.sh — install the memory-vault sync units, whose service
# runs the vault's own tick (/srv/memory/bin/sync.sh) every 15 minutes (root).
# bootstrap-vps.sh calls it; on a live box run it alone to refresh the units
# from the repo:
#
#   sudo bash /srv/lifekit-stack/scripts/sync/install-memory-sync.sh
#
# deploy.sh only reports when the installed units drift from the repo
# (`--check`, report-only; the deploy account has no sudo).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UNIT_DIR="${MEMORY_SYNC_UNIT_DIR:-/etc/systemd/system}"
# The script this installer copied before the tick moved into the vault; nothing
# runs it once the new service is in place.
OLD_BIN="${MEMORY_SYNC_OLD_BIN:-/usr/local/bin/memory-sync.sh}"

if [[ "${1:-}" == "--check" ]]; then
  mismatch=0
  for unit in memory-sync.service memory-sync.timer; do
    src="$HERE/$unit" dst="$UNIT_DIR/$unit"
    if cmp -s "$src" "$dst"; then
      echo "  $dst: matches"
    elif [[ -f "$dst" ]]; then
      echo "  $dst: present but does not match the repository content"
      mismatch=1
    else
      echo "  $dst: absent"
      mismatch=1
    fi
  done
  state="$(systemctl is-enabled memory-sync.timer 2>&1 || true)"
  echo "  memory-sync.timer: $state"
  [[ "$state" == "enabled" ]] || mismatch=1
  exit "$mismatch"
fi

if [[ $EUID -ne 0 ]]; then
  echo "Must run as root (sudo)." >&2
  exit 1
fi

install -m 644 "$HERE/memory-sync.service" "$UNIT_DIR/memory-sync.service"
install -m 644 "$HERE/memory-sync.timer" "$UNIT_DIR/memory-sync.timer"
systemctl daemon-reload
# After the reload, so no tick starts from the old unit once its script is gone.
rm -f "$OLD_BIN"
systemctl enable --now memory-sync.timer

# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/../lib/install-stamp.sh" memory-sync
