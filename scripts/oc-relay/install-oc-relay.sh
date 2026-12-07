#!/usr/bin/env bash
# install-oc-relay.sh - provision the fleet-gate relay key (docs/runbook.md,
# "openclaw sender (fleet-gate stops)"): the directory the gateway mounts
# read-only at /run/lifekit/oc-relay, holding the SSH key, the pinned host key
# and the ssh_config the fleet-gate plugin files its P16 stops with, and the
# key's authorized_keys line on the admin account. Root, once per host:
#
#   sudo ADMIN_USER=<admin account> bash /srv/lifekit-stack/scripts/oc-relay/install-oc-relay.sh
#
# ADMIN_USER is the account whose authorized_keys takes the key (README "VPS
# users"); the forced command is the root-owned kit-relay with its `openclaw`
# sender (scripts/kit-relay/install-kit-relay.sh, installed with FLEET_POLICY).
# Re-running converges: an existing key is kept, the pinned host key and the
# ssh_config are rewritten, and the authorized_keys line is appended only when
# that key is not authorized yet. The private key is never printed.
#
#   bash install-oc-relay.sh --check
#     no root, writes nothing: exit 1 unless the ssh_config, key and pinned
#     host key are in place. deploy.sh runs it on every deploy.
#
# Env overrides: LIFEKIT_SECRETS_DIR (default /srv/lifekit-secrets, as in
# compose/openclaw/docker-compose.yml), GATEWAY_UID (the gateway's node user,
# default 1000). Tests set INSTALL_ROOT (a prefix for every host path) and
# HOST_KEY_PUB; an INSTALL_ROOT run needs no root.

set -euo pipefail

INSTALL_ROOT="${INSTALL_ROOT:-}"
SECRETS_DIR="${LIFEKIT_SECRETS_DIR:-/srv/lifekit-secrets}"
DIR="${INSTALL_ROOT}${SECRETS_DIR}/oc-relay"
MOUNT=/run/lifekit/oc-relay   # where compose mounts DIR in the gateway

die() { echo "install-oc-relay: $*" >&2; exit 1; }

if [[ "${1-}" == --check ]]; then
  missing=()
  for f in ssh_config id_ed25519 known_hosts; do
    [[ -e "$DIR/$f" ]] || missing+=("$f")
  done
  if [[ -x "$DIR" && ${#missing[@]} -eq 0 ]]; then
    echo "fleet-gate relay key in place -> $DIR"
    exit 0
  fi
  if [[ -d "$DIR" && ! -x "$DIR" ]]; then
    echo "fleet-gate relay key: cannot look inside $DIR as $(id -un)" >&2
  else
    echo "fleet-gate relay key: missing in $DIR: ${missing[*]}" >&2
  fi
  exit 1
fi
[[ $# -eq 0 ]] || die "usage: sudo ADMIN_USER=<admin account> $0 [--check]"

[[ -n "$INSTALL_ROOT" || $EUID -eq 0 ]] || die "must run as root (sudo)"
ADMIN_USER="${ADMIN_USER:?set ADMIN_USER to the account whose authorized_keys takes the key}"
[[ "$ADMIN_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die "ADMIN_USER must be a plain account name"
ADMIN_HOME="$(getent passwd "$ADMIN_USER" | cut -d: -f6)"
[[ -n "$ADMIN_HOME" ]] || die "no account $ADMIN_USER"
GATEWAY_UID="${GATEWAY_UID:-1000}"
[[ "$GATEWAY_UID" =~ ^[0-9]+$ ]] || die "GATEWAY_UID must be a number"
HOST_KEY_PUB="${HOST_KEY_PUB:-/etc/ssh/ssh_host_ed25519_key.pub}"
[[ -r "$HOST_KEY_PUB" ]] || die "cannot read the host key $HOST_KEY_PUB"

# Docker created DIR empty and root-owned when the gateway first mounted it;
# take it over (writable while we work, 0500 at the end).
install -d -m 0700 "$DIR"
chmod 0700 "$DIR"
if [[ ! -f "$DIR/id_ed25519" ]]; then
  ssh-keygen -q -t ed25519 -N '' -C oc-relay@openclaw-gateway -f "$DIR/id_ed25519"
fi
rm -f "$DIR/known_hosts" "$DIR/ssh_config"
printf 'lifekit-vps %s\n' "$(cut -d' ' -f1,2 "$HOST_KEY_PUB")" > "$DIR/known_hosts"
cat > "$DIR/ssh_config" << EOF
Host relay
  HostName host.docker.internal
  HostKeyAlias lifekit-vps
  User ${ADMIN_USER}
  IdentityFile ${MOUNT}/id_ed25519
  IdentitiesOnly yes
  UserKnownHostsFile ${MOUNT}/known_hosts
  StrictHostKeyChecking yes
  BatchMode yes
  ConnectTimeout 10
  ServerAliveInterval 10
  ServerAliveCountMax 2
  RequestTTY no
  ForwardAgent no
  ClearAllForwardings yes
EOF
chmod 0400 "$DIR/id_ed25519"
chmod 0444 "$DIR/id_ed25519.pub" "$DIR/known_hosts" "$DIR/ssh_config"
[[ -n "$INSTALL_ROOT" ]] || chown -R "$GATEWAY_UID:$GATEWAY_UID" "$DIR"
chmod 0500 "$DIR"
echo "fleet-gate relay key installed -> $DIR (owner uid $GATEWAY_UID, mounted at $MOUNT)"

# Authorize it for the admin account: append, never replace; same restrict /
# from= as the other relay keys, only the sender argument differs.
pub="$(cut -d' ' -f1,2 "$DIR/id_ed25519.pub")"
ssh_dir="${INSTALL_ROOT}${ADMIN_HOME}/.ssh"
keys="$ssh_dir/authorized_keys"
if [[ ! -d "$ssh_dir" ]]; then
  install -d -m 0700 "$ssh_dir"
  [[ -n "$INSTALL_ROOT" ]] || chown "$ADMIN_USER:" "$ssh_dir"
fi
if [[ -f "$keys" ]] && grep -qF "$pub" "$keys"; then
  echo "fleet-gate relay key already authorized for $ADMIN_USER"
else
  if [[ ! -f "$keys" ]]; then
    install -m 0600 /dev/null "$keys"
    [[ -n "$INSTALL_ROOT" ]] || chown "$ADMIN_USER:" "$keys"
  fi
  printf 'restrict,command="/usr/local/libexec/kit-relay openclaw",from="172.16.0.0/12" %s oc-relay@openclaw-gateway\n' \
    "$pub" >> "$keys"
  echo "fleet-gate relay key authorized for $ADMIN_USER (kit-relay openclaw)"
fi

# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/../lib/install-stamp.sh" oc-relay
