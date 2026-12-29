#!/usr/bin/env bash
# install-app-watchdog.sh — install the Infinitary app's keepalive (root):
# a root-owned copy of app_watchdog.py, which kit-relay's `app` verb runs too,
# and lifekit-app-watchdog.timer, which runs it every 2 minutes as ADMIN_USER
# (docs/runbook.md "Infinitary keepalive"). bootstrap-vps.sh calls it; on a live
# box run it alone:
#
#   sudo bash /srv/lifekit-stack/scripts/app-watchdog/install-app-watchdog.sh
#   sudo bash /srv/lifekit-stack/scripts/app-watchdog/install-app-watchdog.sh --remove
#
# --remove is the undo: it stops and removes the timer, the unit and the copy,
# and the install stamp. The app's own run unit and its boot link stay as they are.
#
# Tests set INSTALL_ROOT (a prefix for every installed path); an INSTALL_ROOT
# run needs no root and does not chown.

set -euo pipefail

ADMIN_USER="${ADMIN_USER:-denys}"
INSTALL_ROOT="${INSTALL_ROOT:-}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NAME=lifekit-app-watchdog
UNIT_DIR="$INSTALL_ROOT/etc/systemd/system"
COPY="$INSTALL_ROOT/usr/local/lib/lifekit/app_watchdog.py"
STAMP="${LIFEKIT_INSTALLED_DIR:-$INSTALL_ROOT/var/lib/lifekit/installed}/app-watchdog"

mode=install
case "${1-}" in
  "") ;;
  --remove) mode=remove ;;
  *)
    echo "usage: [sudo] $0 [--remove]" >&2
    exit 64
    ;;
esac

root_owner=(-o root -g root)
if [[ -n "$INSTALL_ROOT" ]]; then
  root_owner=()
elif [[ $EUID -ne 0 ]]; then
  echo "Must run as root (sudo)." >&2
  exit 1
fi

if [[ "$mode" == remove ]]; then
  systemctl disable --now "$NAME.timer" 2> /dev/null || true
  rm -f "$UNIT_DIR/$NAME.timer" "$UNIT_DIR/$NAME.service" "$COPY" "$STAMP"
  systemctl daemon-reload
  systemctl reset-failed "$NAME.service" 2> /dev/null || true
  echo "install-app-watchdog: removed $NAME.timer, its unit and $COPY"
  exit 0
fi

[[ "$ADMIN_USER" =~ ^[a-z_][a-z0-9_-]*$ ]] || {
  echo "ADMIN_USER must be an account name" >&2
  exit 1
}
# The copy lands before the units, so a timer firing mid-install never runs an
# older copy against a newer unit.
install -D "${root_owner[@]}" -m 755 "$HERE/app_watchdog.py" "$COPY"
install -d -m 755 "$UNIT_DIR"
sed "s|__ADMIN_USER__|${ADMIN_USER}|g" "$HERE/$NAME.service" > "$UNIT_DIR/$NAME.service"
chmod 644 "$UNIT_DIR/$NAME.service"
install -m 644 "$HERE/$NAME.timer" "$UNIT_DIR/$NAME.timer"
systemctl daemon-reload
systemctl enable --now "$NAME.timer"

# Record the installed commit (issue 689; lifekit-gauges reads it).
bash "$HERE/../lib/install-stamp.sh" app-watchdog
