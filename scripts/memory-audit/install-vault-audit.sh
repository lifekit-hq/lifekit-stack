#!/usr/bin/env bash
# install-vault-audit.sh - install the weekly vault-audit timer (root).
# bootstrap-vps.sh calls it; on a live box:
#
#   sudo bash /srv/lifekit-stack/scripts/memory-audit/install-vault-audit.sh
#
# Only the three units are installed: the services run the runner and the
# Inbox sender from the checkout, so deploy.sh keeps them current. The units
# skip while there is no vault clone; undo is in docs/runbook.md "Weekly vault
# audit (host timer)". The Inbox unit runs as ADMIN_USER (default denys), the
# account that owns the Infinitary app.
#
# Tests set INSTALL_ROOT (a prefix for every installed path), SYSTEMCTL and
# ADMIN_USER; an INSTALL_ROOT run needs no root.

set -euo pipefail

INSTALL_ROOT="${INSTALL_ROOT:-}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
ADMIN_USER="${ADMIN_USER:-denys}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ -z "$INSTALL_ROOT" && $EUID -ne 0 ]]; then
  echo "Must run as root (sudo)." >&2
  exit 1
fi

ADMIN_HOME="$(getent passwd "$ADMIN_USER" | cut -d: -f6 || true)"
[[ -n "$INSTALL_ROOT" && -z "$ADMIN_HOME" ]] && ADMIN_HOME="/home/$ADMIN_USER"
[[ "$ADMIN_HOME" =~ ^/[A-Za-z0-9._/-]+$ ]] || {
  echo "no home directory for $ADMIN_USER" >&2
  exit 1
}

UNIT_DIR="$INSTALL_ROOT/etc/systemd/system"
install -d -m 755 "$UNIT_DIR"
install -m 644 "$HERE/lifekit-vault-audit.service" "$UNIT_DIR/lifekit-vault-audit.service"
install -m 644 "$HERE/lifekit-vault-audit.timer" "$UNIT_DIR/lifekit-vault-audit.timer"
sed -e "s|__ADMIN_USER__|${ADMIN_USER}|g" -e "s|__ADMIN_HOME__|${ADMIN_HOME}|g" \
  "$HERE/lifekit-vault-audit-inbox.service" > "$UNIT_DIR/lifekit-vault-audit-inbox.service"
chmod 644 "$UNIT_DIR/lifekit-vault-audit-inbox.service"
# kit-relay keeps the sender's state here, and the unit's sandbox grants the
# directory by name, which fails to start the unit while it is missing.
if [[ -n "$INSTALL_ROOT" ]]; then
  mkdir -p "$INSTALL_ROOT$ADMIN_HOME/.local/state/lifekit-kit-relay"
else
  runuser -u "$ADMIN_USER" -- mkdir -p "$ADMIN_HOME/.local/state/lifekit-kit-relay"
fi
"$SYSTEMCTL" daemon-reload
"$SYSTEMCTL" enable --now lifekit-vault-audit.timer

# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/../lib/install-stamp.sh" vault-audit
