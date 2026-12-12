#!/usr/bin/env bash
# install-health-declarations.sh — install the daily health declarations check
# as a systemd timer (root). bootstrap-vps.sh calls it; on a live box:
#
#   sudo ENABLE=1 bash /srv/lifekit-stack/scripts/health/install-health-declarations.sh
#
# The unit runs drift-alert.py from the checkout (REPO_DIR, default the repo
# this script sits in) as LIFEKIT_USER. Without ENABLE=1 it installs the units
# and reloads systemd but leaves the timer disabled: a box whose health page
# declares nothing yet has nothing to check (docs/runbook.md "Health
# declarations check" gives the order and the undo). Tests set INSTALL_ROOT (a
# prefix for every installed path) and SYSTEMCTL; an INSTALL_ROOT run needs no
# root.

set -euo pipefail

LIFEKIT_USER="${LIFEKIT_USER:-lifekit}"
INSTALL_ROOT="${INSTALL_ROOT:-}"
ENABLE="${ENABLE:-}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="${REPO_DIR:-$(cd "$HERE/../.." && pwd)}"

if [[ -z "$INSTALL_ROOT" && $EUID -ne 0 ]]; then
  echo "Must run as root (sudo)." >&2
  exit 1
fi

UNIT_DIR="$INSTALL_ROOT/etc/systemd/system"
install -d -m 755 "$UNIT_DIR"
sed -e "s|__LIFEKIT_USER__|${LIFEKIT_USER}|g" -e "s|__REPO_DIR__|${REPO_DIR}|g" \
  "$HERE/lifekit-health-declarations.service" > "$UNIT_DIR/lifekit-health-declarations.service"
install -m 644 "$HERE/lifekit-health-declarations.timer" "$UNIT_DIR/lifekit-health-declarations.timer"
"$SYSTEMCTL" daemon-reload
if [[ "$ENABLE" == "1" ]]; then
  "$SYSTEMCTL" enable --now lifekit-health-declarations.timer
fi

# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/../lib/install-stamp.sh" health-declarations
