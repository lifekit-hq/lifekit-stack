#!/usr/bin/env bash
# install-host-gauges.sh — install the host-group memory gauge, the /tmp
# usage gauge, the host unit-state gauge, the weekly release gauge
# (scripts/release-gauge), the Ledger finance drift check
# (scripts/ledger-drift), the OpenClaw API spend guard
# (scripts/openclaw-auth, every 10 minutes, with its state directory) and the
# gateway's Claude credential expiry gauge (scripts/openclaw-auth, every 10
# minutes; issue 781), the readiness probe (scripts/ready-gauge; issue 793) and
# the capability register's smokes (scripts/capability-gauge, hourly;
# issue 796; with the actors' write-contract smokes, issue 918) as systemd
# timers (root). Same shape as the quota gauge: every 5
# minutes unless noted, into node-exporter's textfile directory, run as ADMIN_USER.
# bootstrap-vps.sh calls it; on a live box run it alone to install or update
# just these timers without the rest of the bootstrap:
#
#   sudo bash /srv/lifekit-stack/scripts/host-gauge/install-host-gauges.sh

set -euo pipefail

ADMIN_USER="${ADMIN_USER:-denys}"
SCRIPTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ $EUID -ne 0 ]]; then
  echo "Must run as root (sudo)." >&2
  exit 1
fi

install -d -o "$ADMIN_USER" -g "$ADMIN_USER" -m 755 /var/lib/node_exporter/textfile
# The spend guard's ledger and fallback marker (docs/runbook.md "OpenClaw auth mode").
install -d -o "$ADMIN_USER" -g "$ADMIN_USER" -m 755 /var/lib/lifekit-openclaw-spend
for gauge in host-gauge/host-group-gauge tmp-gauge/tmp-usage-gauge unit-gauge/unit-gauge \
  release-gauge/lifekit-release-gauge ledger-drift/lifekit-ledger-drift \
  openclaw-auth/lifekit-openclaw-spend-guard openclaw-auth/lifekit-claude-auth-expiry \
  ready-gauge/lifekit-ready-gauge capability-gauge/lifekit-capability-gauge; do
  name="$(basename "$gauge")"
  install -m 755 "$SCRIPTS_DIR/$gauge.sh" "/usr/local/bin/$name.sh"
  sed "s/__ADMIN_USER__/${ADMIN_USER}/" "$SCRIPTS_DIR/$gauge.service" \
    > "/etc/systemd/system/$name.service"
  install -m 644 "$SCRIPTS_DIR/$gauge.timer" "/etc/systemd/system/$name.timer"
done
# lifekit-ledger-drift.sh, lifekit-claude-auth-expiry.sh and
# lifekit-capability-gauge.sh source the shared gateway resolver (issue 716).
install -D -m 644 "$SCRIPTS_DIR/lib/openclaw-gateway.sh" /usr/local/lib/lifekit/openclaw-gateway.sh
# The capability gauge's root ExecStartPre runs this copy (root-owned, issue 918):
# root never runs code from the checkout, which the deploy account can write.
install -D -o root -g root -m 755 "$SCRIPTS_DIR/capability-gauge/write_contract_units.py" \
  /usr/local/lib/lifekit/write_contract_units.py
systemctl daemon-reload
systemctl enable --now host-group-gauge.timer tmp-usage-gauge.timer unit-gauge.timer \
  lifekit-release-gauge.timer lifekit-ledger-drift.timer lifekit-openclaw-spend-guard.timer \
  lifekit-claude-auth-expiry.timer lifekit-ready-gauge.timer lifekit-capability-gauge.timer

# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/../lib/install-stamp.sh" host-gauges
