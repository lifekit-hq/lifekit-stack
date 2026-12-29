#!/usr/bin/env bash
# install-errors-relay.sh - provision error-door's relay key (docs/runbook.md,
# "Error tracker and its door"): the directory error-door mounts read-only at
# /run/lifekit/errors-relay, holding the SSH key, the pinned host key and the
# ssh_config for kit-relay's `errors` sender, the key's authorized_keys line on the
# admin account, and Bugsink's data directory with the door's spool inside it.
# Root, once per host:
#
#   sudo ADMIN_USER=<admin account> bash /srv/lifekit-stack/scripts/errors-relay/install-errors-relay.sh
#
# ADMIN_USER is the account whose authorized_keys takes the key (docs/stack-reference.md "VPS
# users"); the forced command is the root-owned kit-relay with its `errors`
# sender (scripts/kit-relay/install-kit-relay.sh).
# Re-running converges: an existing key is kept, the pinned host key and the
# ssh_config are rewritten, and the authorized_keys line is appended only when
# that key is not authorized yet. The private key is never printed.
#
#   bash install-errors-relay.sh --check
#     no root, writes nothing: exit 1 unless the ssh_config, key and pinned
#     host key are in place. deploy-project.sh bugsink runs it on every deploy.
#
# Env overrides: BUGSINK_DATA_DIR (default /srv/bugsink; owner uid 14237, the
# image's own user, and the spool inside it uid DOOR_UID), LIFEKIT_SECRETS_DIR (default /srv/lifekit-secrets, as in
# compose/bugsink/docker-compose.yml), DOOR_UID (error-door's user,
# default 1000). Tests set INSTALL_ROOT (a prefix for every host path) and
# HOST_KEY_PUB; an INSTALL_ROOT run needs no root.

set -euo pipefail

INSTALL_ROOT="${INSTALL_ROOT:-}"
SECRETS_DIR="${LIFEKIT_SECRETS_DIR:-/srv/lifekit-secrets}"
DIR="${INSTALL_ROOT}${SECRETS_DIR}/errors-relay"
DATA="${INSTALL_ROOT}${BUGSINK_DATA_DIR:-/srv/bugsink}"
MOUNT=/run/lifekit/errors-relay   # where compose mounts DIR in error-door

die() { echo "install-errors-relay: $*" >&2; exit 1; }

if [[ "${1-}" == --check ]]; then
  missing=()
  for f in ssh_config id_ed25519 known_hosts; do
    [[ -e "$DIR/$f" ]] || missing+=("$f")
  done
  [[ -d "$DATA/door-spool" ]] || missing+=("$DATA/door-spool")
  if [[ -x "$DIR" && ${#missing[@]} -eq 0 ]]; then
    echo "error door relay key in place -> $DIR"
    exit 0
  fi
  if [[ -d "$DIR" && ! -x "$DIR" ]]; then
    echo "error door relay key: cannot look inside $DIR as $(id -un)" >&2
  else
    echo "error door relay key: missing in $DIR: ${missing[*]}" >&2
  fi
  exit 1
fi
[[ $# -eq 0 ]] || die "usage: sudo ADMIN_USER=<admin account> $0 [--check]"

[[ -n "$INSTALL_ROOT" || $EUID -eq 0 ]] || die "must run as root (sudo)"
ADMIN_USER="${ADMIN_USER:?set ADMIN_USER to the account whose authorized_keys takes the key}"
[[ "$ADMIN_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die "ADMIN_USER must be a plain account name"
ADMIN_HOME="$(getent passwd "$ADMIN_USER" | cut -d: -f6)"
[[ -n "$ADMIN_HOME" ]] || die "no account $ADMIN_USER"
DOOR_UID="${DOOR_UID:-1000}"
[[ "$DOOR_UID" =~ ^[0-9]+$ ]] || die "DOOR_UID must be a number"
HOST_KEY_PUB="${HOST_KEY_PUB:-/etc/ssh/ssh_host_ed25519_key.pub}"
[[ -r "$HOST_KEY_PUB" ]] || die "cannot read the host key $HOST_KEY_PUB"

# Docker created DIR empty and root-owned when error-door first mounted it;
# hand it to the door's uid (writable while we work, 0500 at the end) and
# do everything inside it as that uid, so a re-run never follows a link the
# directory's owner planted there with root's rights.
as_door() {
  if [[ -n "$INSTALL_ROOT" ]]; then
    "$@"
  else
    setpriv --reuid="$DOOR_UID" --regid="$DOOR_UID" --clear-groups "$@"
  fi
}
# Bugsink's data (SQLite) is its own user's; the door's spool is the door's.
# 0711: the deploy account may see that the spool exists (--check), not list the data.
install -d -m 0711 "$DATA"
install -d -m 0700 "$DATA/door-spool"
if [[ -z "$INSTALL_ROOT" ]]; then
  chown 14237:14237 "$DATA"
  chown "$DOOR_UID:$DOOR_UID" "$DATA/door-spool"
fi
install -d -m 0700 "$DIR"
[[ -n "$INSTALL_ROOT" ]] || chown "$DOOR_UID:$DOOR_UID" "$DIR"
as_door chmod 0700 "$DIR"
if ! as_door test -f "$DIR/id_ed25519"; then
  as_door ssh-keygen -q -t ed25519 -N '' -C errors-relay@error-door -f "$DIR/id_ed25519"
fi
as_door rm -f "$DIR/known_hosts" "$DIR/ssh_config"
printf 'lifekit-vps %s\n' "$(cut -d' ' -f1,2 "$HOST_KEY_PUB")" \
  | as_door tee "$DIR/known_hosts" > /dev/null
as_door tee "$DIR/ssh_config" > /dev/null << EOF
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
as_door chmod 0400 "$DIR/id_ed25519"
as_door chmod 0444 "$DIR/id_ed25519.pub" "$DIR/known_hosts" "$DIR/ssh_config"
as_door chmod 0500 "$DIR"
echo "error door relay key installed -> $DIR (owner uid $DOOR_UID, mounted at $MOUNT)"

# Authorize it for the admin account: append, never replace; same restrict /
# from= as the other relay keys, only the sender argument differs. The door's
# uid owns the file it comes from, so it must be one ed25519 key and nothing else.
pub="$(as_door cut -d' ' -f1,2 "$DIR/id_ed25519.pub")"
[[ "$pub" =~ ^ssh-ed25519\ [A-Za-z0-9+/]+=*$ ]] || die "$DIR/id_ed25519.pub is not one ed25519 public key"
ssh_dir="${INSTALL_ROOT}${ADMIN_HOME}/.ssh"
keys="$ssh_dir/authorized_keys"
if [[ ! -d "$ssh_dir" ]]; then
  install -d -m 0700 "$ssh_dir"
  [[ -n "$INSTALL_ROOT" ]] || chown "$ADMIN_USER:" "$ssh_dir"
fi
if [[ -f "$keys" ]] && grep -qF "$pub" "$keys"; then
  echo "error door relay key already authorized for $ADMIN_USER"
else
  if [[ ! -f "$keys" ]]; then
    install -m 0600 /dev/null "$keys"
    [[ -n "$INSTALL_ROOT" ]] || chown "$ADMIN_USER:" "$keys"
  fi
  printf 'restrict,command="/usr/local/libexec/kit-relay errors",from="172.16.0.0/12" %s errors-relay@error-door\n' \
    "$pub" >> "$keys"
  echo "error door relay key authorized for $ADMIN_USER (kit-relay errors)"
fi

# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/../lib/install-stamp.sh" errors-relay
