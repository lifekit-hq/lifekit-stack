#!/usr/bin/env bash
# install-host-gauges.sh — install the host's textfile gauges as systemd
# timers (root): the one collector lifekit-gauges (host-group memory, /tmp
# usage, host unit state, installed components behind main, the Claude quota
# and its per-consumer share, the weekly release gauge; issue 839), the Ledger
# finance drift check (scripts/ledger-drift), the OpenClaw API spend guard
# (scripts/openclaw-auth, every 10 minutes, with its state directory) and the
# gateway's Claude credential expiry gauge (scripts/openclaw-auth, every 10
# minutes; issue 781), the readiness probe (scripts/ready-gauge; issue 793) and
# the capability register's smokes (scripts/capability-gauge, hourly;
# issue 796; with the actors' write-contract smokes, issue 918). Every 5
# minutes unless noted, into node-exporter's textfile directory, run as
# ADMIN_USER. It retires the six single-purpose gauge timers lifekit-gauges
# replaced. bootstrap-vps.sh calls it; on a live box run it alone to install or
# update just these timers without the rest of the bootstrap:
#
#   sudo bash /srv/lifekit-stack/scripts/host-gauge/install-host-gauges.sh
#
# Tests set INSTALL_ROOT (a prefix for every installed path); an INSTALL_ROOT
# run needs no root and does not chown.

set -euo pipefail

ADMIN_USER="${ADMIN_USER:-denys}"
INSTALL_ROOT="${INSTALL_ROOT:-}"
# The single-purpose gauges lifekit-gauges replaced (issue 839), removed on install.
RETIRED=(host-group-gauge tmp-usage-gauge unit-gauge lifekit-release-gauge
  claude-quota-gauge claude-quota-share-gauge)
SCRIPTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

owner=(-o "$ADMIN_USER" -g "$ADMIN_USER")
root_owner=(-o root -g root)
if [[ -n "$INSTALL_ROOT" ]]; then
  owner=()
  root_owner=()
elif [[ $EUID -ne 0 ]]; then
  echo "Must run as root (sudo)." >&2
  exit 1
fi
UNIT_DIR="$INSTALL_ROOT/etc/systemd/system"
BIN_DIR="$INSTALL_ROOT/usr/local/bin"
LIB_DIR="$INSTALL_ROOT/usr/local/lib/lifekit"

install -d "${owner[@]}" -m 755 "$INSTALL_ROOT/var/lib/node_exporter/textfile"
# The spend guard's ledger and fallback marker (docs/runbook.md "OpenClaw auth mode").
install -d "${owner[@]}" -m 755 "$INSTALL_ROOT/var/lib/lifekit-openclaw-spend"
install -d -m 755 "$BIN_DIR" "$UNIT_DIR"
for gauge in host-gauge/lifekit-gauges ledger-drift/lifekit-ledger-drift \
  openclaw-auth/lifekit-openclaw-spend-guard openclaw-auth/lifekit-claude-auth-expiry \
  ready-gauge/lifekit-ready-gauge capability-gauge/lifekit-capability-gauge; do
  name="$(basename "$gauge")"
  install -m 755 "$SCRIPTS_DIR/$gauge.sh" "$BIN_DIR/$name.sh"
  sed "s|__ADMIN_USER__|${ADMIN_USER}|g" "$SCRIPTS_DIR/$gauge.service" \
    > "$UNIT_DIR/$name.service"
  install -m 644 "$SCRIPTS_DIR/$gauge.timer" "$UNIT_DIR/$name.timer"
done
# lifekit-ledger-drift.sh, lifekit-claude-auth-expiry.sh and
# lifekit-capability-gauge.sh source the shared gateway resolver (issue 716).
install -D -m 644 "$SCRIPTS_DIR/lib/openclaw-gateway.sh" "$LIB_DIR/openclaw-gateway.sh"
# The capability gauge's root ExecStartPre runs this copy (root-owned, issue 918):
# root never runs code from the checkout, which the deploy account can write.
install -D "${root_owner[@]}" -m 755 "$SCRIPTS_DIR/capability-gauge/write_contract_units.py" \
  "$LIB_DIR/write_contract_units.py"
for name in "${RETIRED[@]}"; do
  systemctl disable --now "$name.timer" 2> /dev/null || true
  rm -f "$UNIT_DIR/$name.timer" "$UNIT_DIR/$name.service" "$BIN_DIR/$name.sh"
done
systemctl daemon-reload
systemctl reset-failed "${RETIRED[@]/%/.service}" 2> /dev/null || true
systemctl enable --now lifekit-gauges.timer lifekit-ledger-drift.timer lifekit-openclaw-spend-guard.timer \
  lifekit-claude-auth-expiry.timer lifekit-ready-gauge.timer lifekit-capability-gauge.timer

# Record the installed commit (issue 689; lifekit-gauges reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/../lib/install-stamp.sh" host-gauges
