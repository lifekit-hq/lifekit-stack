#!/usr/bin/env bash
# install-host-gauges.sh — install the host's textfile gauges as systemd
# timers (root): the one collector lifekit-gauges (whether the Infinitary app's
# local door answers, host-group memory, processes left behind in cron.service
# or a closed login, /tmp usage, host unit state, installed
# components behind main, the Claude quota and its per-consumer share, the
# weekly release gauge; issue 839; the daily unrouted check's last run and the
# intake door's spool), the Ledger
# finance drift check (scripts/ledger-drift), the OpenClaw API spend guard
# (scripts/openclaw-auth, every 10 minutes, with its state directory) and the
# gateway's Claude credential expiry gauge (scripts/openclaw-auth, every 10
# minutes; issue 781), the host's Infinitary sign-in and declared-date expiry gauge
# (scripts/credential-expiry, hourly, run as root; issue 1011; the admin login is no longer watched), the sender of the
# credential warnings to the Infinitary Inbox (scripts/credential-expiry, hourly), the readiness
# probe (scripts/ready-gauge; issue 793) and the capability register's smokes
# (scripts/capability-gauge, hourly; issue 796; with the actors' write-contract smokes, issue 918). Every 5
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
ADMIN_HOME="$(getent passwd "$ADMIN_USER" | cut -d: -f6 || true)"
[[ -n "$INSTALL_ROOT" && -z "$ADMIN_HOME" ]] && ADMIN_HOME="/home/$ADMIN_USER"
[[ "$ADMIN_HOME" =~ ^/[A-Za-z0-9._/-]+$ ]] || {
  echo "no home directory for $ADMIN_USER" >&2
  exit 1
}
UNIT_DIR="$INSTALL_ROOT/etc/systemd/system"
BIN_DIR="$INSTALL_ROOT/usr/local/bin"
LIB_DIR="$INSTALL_ROOT/usr/local/lib/lifekit"

install -d "${owner[@]}" -m 755 "$INSTALL_ROOT/var/lib/node_exporter/textfile"
# The spend guard's ledger and fallback marker (docs/runbook.md "OpenClaw auth mode").
install -d "${owner[@]}" -m 755 "$INSTALL_ROOT/var/lib/lifekit-openclaw-spend"
# quota-axi's response cache: lifekit-gauges.service is sandboxed (ProtectSystem=strict)
# and grants this directory in ReadWritePaths=, which fails to start the unit
# while it is missing. Created as the admin account so it owns what it already owns.
if [[ -n "$INSTALL_ROOT" ]]; then
  mkdir -p "$INSTALL_ROOT$ADMIN_HOME/.cache/quota-axi"
else
  runuser -u "$ADMIN_USER" -- mkdir -p "$ADMIN_HOME/.cache/quota-axi"
fi
install -d -m 755 "$BIN_DIR" "$UNIT_DIR"
# lifekit-ready-gauge.sh sources the shared inspect of listed containers; it
# lands before the gauge, so a timer firing mid-install never misses it.
install -D -m 644 "$SCRIPTS_DIR/lib/docker-inspect-listed.sh" "$LIB_DIR/docker-inspect-listed.sh"
for gauge in host-gauge/lifekit-gauges ledger-drift/lifekit-ledger-drift \
  openclaw-auth/lifekit-openclaw-spend-guard openclaw-auth/lifekit-claude-auth-expiry \
  ready-gauge/lifekit-ready-gauge capability-gauge/lifekit-capability-gauge; do
  name="$(basename "$gauge")"
  install -m 755 "$SCRIPTS_DIR/$gauge.sh" "$BIN_DIR/$name.sh"
  sed -e "s|__ADMIN_USER__|${ADMIN_USER}|g" -e "s|__ADMIN_HOME__|${ADMIN_HOME}|g" \
    "$SCRIPTS_DIR/$gauge.service" \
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
# The credential-expiry exporter runs as root (it becomes each account to read its
# own login's end date), so root runs a root-owned copy and never the checkout's.
install -D "${root_owner[@]}" -m 755 "$SCRIPTS_DIR/credential-expiry/credential_expiry.py" \
  "$LIB_DIR/credential_expiry.py"
install -D "${root_owner[@]}" -m 644 "$SCRIPTS_DIR/credential-expiry/fixed-dates.json" \
  "$LIB_DIR/credential-fixed-dates.json"
sed -e "s|__ADMIN_USER__|${ADMIN_USER}|g" -e "s|__ADMIN_HOME__|${ADMIN_HOME}|g" \
  "$SCRIPTS_DIR/credential-expiry/lifekit-credential-expiry.service" \
  > "$UNIT_DIR/lifekit-credential-expiry.service"
install -m 644 "$SCRIPTS_DIR/credential-expiry/lifekit-credential-expiry.timer" \
  "$UNIT_DIR/lifekit-credential-expiry.timer"
# kit-relay keeps the sender's state here, and the unit's sandbox grants the
# directory by name, which fails to start the unit while it is missing.
if [[ -n "$INSTALL_ROOT" ]]; then
  mkdir -p "$INSTALL_ROOT$ADMIN_HOME/.local/state/lifekit-kit-relay"
else
  runuser -u "$ADMIN_USER" -- mkdir -p "$ADMIN_HOME/.local/state/lifekit-kit-relay"
fi
sed -e "s|__ADMIN_USER__|${ADMIN_USER}|g" -e "s|__ADMIN_HOME__|${ADMIN_HOME}|g" \
  "$SCRIPTS_DIR/credential-expiry/lifekit-expiry-inbox.service" \
  > "$UNIT_DIR/lifekit-expiry-inbox.service"
install -m 644 "$SCRIPTS_DIR/credential-expiry/lifekit-expiry-inbox.timer" \
  "$UNIT_DIR/lifekit-expiry-inbox.timer"
# The sender of the last deploy's pending host steps to the Inbox; same state path.
sed -e "s|__ADMIN_USER__|${ADMIN_USER}|g" -e "s|__ADMIN_HOME__|${ADMIN_HOME}|g" \
  "$SCRIPTS_DIR/deploy-state/lifekit-host-steps-inbox.service" \
  > "$UNIT_DIR/lifekit-host-steps-inbox.service"
install -m 644 "$SCRIPTS_DIR/deploy-state/lifekit-host-steps-inbox.timer" \
  "$UNIT_DIR/lifekit-host-steps-inbox.timer"
# The daily disk-owner gauge runs as root, so root runs root-owned copies of its
# reader and the project list, never the checkout's (same rule as the capability
# gauge above).
for f in host-gauge/disk-by-owner.py lib/deployed_projects.py; do
  install -D "${root_owner[@]}" -m 755 "$SCRIPTS_DIR/$f" "$LIB_DIR/$(basename "$f")"
done
install -D "${root_owner[@]}" -m 644 "$SCRIPTS_DIR/lib/deployed-projects.json" "$LIB_DIR/deployed-projects.json"
install -m 644 "$SCRIPTS_DIR/host-gauge/lifekit-disk-owner.service" "$UNIT_DIR/lifekit-disk-owner.service"
install -m 644 "$SCRIPTS_DIR/host-gauge/lifekit-disk-owner.timer" "$UNIT_DIR/lifekit-disk-owner.timer"
for name in "${RETIRED[@]}"; do
  systemctl disable --now "$name.timer" 2> /dev/null || true
  rm -f "$UNIT_DIR/$name.timer" "$UNIT_DIR/$name.service" "$BIN_DIR/$name.sh"
done
systemctl daemon-reload
systemctl reset-failed "${RETIRED[@]/%/.service}" 2> /dev/null || true
systemctl enable --now lifekit-gauges.timer lifekit-ledger-drift.timer lifekit-openclaw-spend-guard.timer \
  lifekit-claude-auth-expiry.timer lifekit-credential-expiry.timer lifekit-expiry-inbox.timer lifekit-host-steps-inbox.timer \
  lifekit-ready-gauge.timer \
  lifekit-capability-gauge.timer lifekit-disk-owner.timer

# Record the installed commit (issue 689; lifekit-gauges reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/../lib/install-stamp.sh" host-gauges
