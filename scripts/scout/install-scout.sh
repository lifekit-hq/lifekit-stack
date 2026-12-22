#!/usr/bin/env bash
# install-scout.sh - install the scout fetch: the Debian feed2exec package and
# the systemd service + timer. It does NOT enable or start the timer: the
# pipeline is switched on only after its measured firing. To enable later:
# systemctl enable --now lifekit-scout.timer
#
#   sudo bash /srv/lifekit-stack/scripts/scout/install-scout.sh
#
# SCOUT_LENS_DIR, when set, is written to /etc/lifekit/scout.env, the unit's
# EnvironmentFile. The unit runs as SCOUT_USER (default ADMIN_USER, then denys).
# Re-running it drops FM_INBOX_BIN, FM_INBOX_HOME and SCOUT_JUDGE_HOME from an
# older env file and removes the retired judge units, which the fetch no longer
# needs: its alerts go to the Infinitary Inbox through kit-relay.
#
# Undo: apt-get remove feed2exec; remove the two units and the env file; delete
# ~/.local/state/lifekit-scout.
#
# Tests set INSTALL_ROOT (a prefix for every installed path), SYSTEMCTL and
# APT_GET; an INSTALL_ROOT run needs no root.

set -euo pipefail

INSTALL_ROOT="${INSTALL_ROOT:-}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
APT_GET="${APT_GET:-apt-get}"
ADMIN_USER="${ADMIN_USER:-denys}"
SCOUT_USER="${SCOUT_USER:-$ADMIN_USER}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="${REPO_DIR:-$(cd "$HERE/../.." && pwd)}"

if [[ -z "$INSTALL_ROOT" && $EUID -ne 0 ]]; then
  echo "Must run as root (sudo)." >&2
  exit 1
fi

"$APT_GET" install -y feed2exec

ENV_DIR="$INSTALL_ROOT/etc/lifekit"
ENV_FILE="$ENV_DIR/scout.env"
if [[ -n "${SCOUT_LENS_DIR:-}" ]]; then
  install -d -m 755 "$ENV_DIR"
  echo "SCOUT_LENS_DIR=$SCOUT_LENS_DIR" > "$ENV_FILE"
  chmod 644 "$ENV_FILE"
elif [[ -f "$ENV_FILE" ]]; then
  # The firstmate inbox is gone; the judge job's home goes with it.
  sed -i -E '/^(FM_INBOX_BIN|FM_INBOX_HOME|SCOUT_JUDGE_HOME)=/d' "$ENV_FILE"
fi

UNIT_DIR="$INSTALL_ROOT/etc/systemd/system"
install -d -m 755 "$UNIT_DIR"
sed -e "s|__SCOUT_USER__|${SCOUT_USER}|g" -e "s|__REPO_DIR__|${REPO_DIR}|g" \
  "$HERE/lifekit-scout.service" > "$UNIT_DIR/lifekit-scout.service"
install -m 644 "$HERE/lifekit-scout.timer" "$UNIT_DIR/lifekit-scout.timer"

# The judge job was removed; a host that still has its units drops them.
if [[ -e "$UNIT_DIR/lifekit-scout-judge.timer" ]]; then
  "$SYSTEMCTL" disable --now lifekit-scout-judge.timer 2> /dev/null || true
fi
rm -f "$UNIT_DIR/lifekit-scout-judge.service" "$UNIT_DIR/lifekit-scout-judge.timer"

"$SYSTEMCTL" daemon-reload
echo "scout: installed; the timer is NOT enabled (lifekit-scout.timer: README)"

# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/../lib/install-stamp.sh" scout
