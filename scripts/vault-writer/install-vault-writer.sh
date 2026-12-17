#!/usr/bin/env bash
# install-vault-writer.sh - install the host's vault writer (root): the weekly
# vault model pass (with the unit that sends its owner calls to Kit) and the
# hourly doc-door log flush, the two host timers that write the vault the
# gateway mounts read-only (docs/runbook.md "Vault writer
# (host timers)", lifekit-stack#917):
#
#   sudo bash /srv/lifekit-stack/scripts/vault-writer/install-vault-writer.sh
#
# Only the five unit files are installed: the services run the model pass and
# door.py from the deploy checkout, so a merge is live on the next run. All
# three services skip while /srv/memory has no clone. A timer new to the host is
# enabled and started; a re-run leaves a timer that is already installed and
# disabled off (scripts/lib/timers.sh), so a disabled model pass stays disabled.
#
# CLAUDE_BIN (optional) is the absolute path of Claude Code; unset, it is looked
# up as the admin account (login shell, then an interactive one). No Claude
# Code, no install. REPO_DIR is the deploy checkout the model pass runs from
# (default /srv/lifekit-stack).
#
# Tests set INSTALL_ROOT (a prefix for every installed path), SYSTEMCTL, SU and
# ADMIN_USER; an INSTALL_ROOT run needs no root.

set -euo pipefail

INSTALL_ROOT="${INSTALL_ROOT:-}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
SU="${SU:-su}"
ADMIN_USER="${ADMIN_USER:-denys}"
REPO_DIR="${REPO_DIR:-/srv/lifekit-stack}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/timers.sh
source "$HERE/../lib/timers.sh"

if [[ -z "$INSTALL_ROOT" && $EUID -ne 0 ]]; then
  echo "Must run as root (sudo)." >&2
  exit 1
fi
[[ "$REPO_DIR" =~ ^/[A-Za-z0-9._/-]+$ ]] || {
  echo "REPO_DIR must be an absolute path of [A-Za-z0-9._/-]" >&2
  exit 1
}
ADMIN_HOME="$(getent passwd "$ADMIN_USER" | cut -d: -f6 || true)"
[[ -n "$INSTALL_ROOT" && -z "$ADMIN_HOME" ]] && ADMIN_HOME="/home/$ADMIN_USER"
[[ "$ADMIN_HOME" =~ ^/[A-Za-z0-9._/-]+$ ]] || {
  echo "no home directory for $ADMIN_USER" >&2
  exit 1
}

# A system unit's PATH lacks ~/.local/bin: resolve Claude Code as the admin
# account, as the unrouted check's installer does.
lookup() {
  local tool="$1" found=""
  if [[ -n "$INSTALL_ROOT" && "$SU" == su ]]; then
    found="$(command -v "$tool" || true)"
  else
    found="$("$SU" - "$ADMIN_USER" -c "command -v $tool" 2> /dev/null || true)"
    [[ "$found" == /* ]] ||
      found="$("$SU" - "$ADMIN_USER" -c "bash -ic \"command -v $tool\"" 2> /dev/null | tail -n 1 || true)"
  fi
  [[ "$found" == /* ]] && printf '%s\n' "$found"
}
CLAUDE_BIN="${CLAUDE_BIN:-$(lookup claude || true)}"
[[ "$CLAUDE_BIN" =~ ^/[A-Za-z0-9._/-]+$ ]] || {
  echo "Claude Code not found for $ADMIN_USER; set CLAUDE_BIN to its absolute path of [A-Za-z0-9._/-]" >&2
  exit 1
}
UNIT_PATH="${CLAUDE_BIN%/*}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

UNIT_DIR="$INSTALL_ROOT/etc/systemd/system"
TIMERS=(lifekit-vault-model-pass.timer lifekit-vault-log-flush.timer)
off="$(timers_off "$UNIT_DIR" "${TIMERS[@]}")"
install -d -m 755 "$UNIT_DIR"
for unit in lifekit-vault-model-pass.service lifekit-vault-owner-calls.service; do
  sed -e "s|__ADMIN_USER__|${ADMIN_USER}|g" -e "s|__ADMIN_HOME__|${ADMIN_HOME}|g" \
    -e "s|__UNIT_PATH__|${UNIT_PATH}|" -e "s|__CLAUDE_BIN__|${CLAUDE_BIN}|" \
    -e "s|__REPO_DIR__|${REPO_DIR}|" \
    "$HERE/$unit" > "$UNIT_DIR/$unit"
  chmod 644 "$UNIT_DIR/$unit"
done
for unit in lifekit-vault-model-pass.timer lifekit-vault-log-flush.service lifekit-vault-log-flush.timer; do
  install -m 644 "$HERE/$unit" "$UNIT_DIR/$unit"
done
"$SYSTEMCTL" daemon-reload
timers_enable "$off" "${TIMERS[@]}"
echo "vault writer installed: lifekit-vault-model-pass.timer, lifekit-vault-log-flush.timer"

# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/../lib/install-stamp.sh" vault-writer
