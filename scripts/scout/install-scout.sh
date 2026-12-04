#!/usr/bin/env bash
# install-scout.sh - install the scout fetch: the Debian feed2exec package and
# the systemd service + timer. It does NOT enable or start the timer: the
# pipeline is switched on only after its measured firing (design report,
# section 8). To enable later: systemctl enable --now lifekit-scout.timer
#
#   sudo FM_INBOX_BIN=/path/to/fm-inbox.sh FM_INBOX_HOME=/path/to/target/home \
#     bash /srv/lifekit-stack/scripts/scout/install-scout.sh
#
# FM_INBOX_BIN / FM_INBOX_HOME (and SCOUT_LENS_DIR when set) are written to
# /etc/lifekit/scout.env, the unit's EnvironmentFile. The unit runs as
# SCOUT_USER (default ADMIN_USER, then denys).
#
# It also installs the judge job (scout-judge.sh, lifekit-scout-judge.service +
# .timer, also NOT enabled): the units run as SCOUT_USER with Claude Code from
# CLAUDE_BIN (default: looked up as that user) and write the judging home's
# data/scout (SCOUT_JUDGE_HOME, else FM_INBOX_HOME). README "Judge" has the
# enable step.
#
# Undo: apt-get remove feed2exec; remove the four units and the env file; delete
# ~/.local/state/lifekit-scout.
#
# Tests set INSTALL_ROOT (a prefix for every installed path), SYSTEMCTL, SU and
# APT_GET; an INSTALL_ROOT run needs no root.

set -euo pipefail

INSTALL_ROOT="${INSTALL_ROOT:-}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
SU="${SU:-su}"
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
if [[ -n "${FM_INBOX_BIN:-}" ]]; then
  install -d -m 755 "$ENV_DIR"
  {
    echo "FM_INBOX_BIN=$FM_INBOX_BIN"
    [[ -n "${FM_INBOX_HOME:-}" ]] && echo "FM_INBOX_HOME=$FM_INBOX_HOME"
    [[ -n "${SCOUT_LENS_DIR:-}" ]] && echo "SCOUT_LENS_DIR=$SCOUT_LENS_DIR"
  } > "$ENV_FILE"
  chmod 644 "$ENV_FILE"
elif [[ ! -f "$ENV_FILE" ]]; then
  echo "scout: FM_INBOX_BIN not set and no $ENV_FILE yet; the units are installed but the run will fail until it exists." >&2
fi

UNIT_DIR="$INSTALL_ROOT/etc/systemd/system"
install -d -m 755 "$UNIT_DIR"
sed -e "s|__SCOUT_USER__|${SCOUT_USER}|g" -e "s|__REPO_DIR__|${REPO_DIR}|g" \
  "$HERE/lifekit-scout.service" > "$UNIT_DIR/lifekit-scout.service"
install -m 644 "$HERE/lifekit-scout.timer" "$UNIT_DIR/lifekit-scout.timer"

# The judge job. Paths that land in a unit are checked, not trusted.
SCOUT_HOME="$(getent passwd "$SCOUT_USER" | cut -d: -f6 || true)"
[[ -n "$INSTALL_ROOT" && -z "$SCOUT_HOME" ]] && SCOUT_HOME="/home/$SCOUT_USER"
JUDGE_HOME="${SCOUT_JUDGE_HOME:-${FM_INBOX_HOME:-}}"
CLAUDE_BIN="${CLAUDE_BIN:-}"
if [[ -z "$CLAUDE_BIN" ]]; then
  if [[ -n "$INSTALL_ROOT" && "$SU" == su ]]; then
    CLAUDE_BIN="$(command -v claude || true)"
  else
    CLAUDE_BIN="$("$SU" - "$SCOUT_USER" -c 'command -v claude' 2> /dev/null || true)"
    [[ "$CLAUDE_BIN" == /* ]] || CLAUDE_BIN="$("$SU" - "$SCOUT_USER" -c 'bash -ic "command -v claude"' 2> /dev/null | tail -n 1 || true)"
  fi
fi
if [[ -z "$JUDGE_HOME" ]]; then
  echo "scout: neither SCOUT_JUDGE_HOME nor FM_INBOX_HOME is set; the judge units are not installed." >&2
elif [[ ! "$CLAUDE_BIN" =~ ^/[A-Za-z0-9._/-]+$ ]]; then
  echo "scout: Claude Code not found for $SCOUT_USER; set CLAUDE_BIN to its absolute path. The judge units are not installed." >&2
else
  INBOX_HOME="${FM_INBOX_HOME:-$JUDGE_HOME}"
  for v in "$SCOUT_HOME" "$JUDGE_HOME" "$INBOX_HOME" "$REPO_DIR"; do
    [[ "$v" =~ ^/[A-Za-z0-9._/-]+$ ]] || { echo "scout: $v must be an absolute path of [A-Za-z0-9._/-]" >&2; exit 1; }
  done
  UNIT_PATH="${CLAUDE_BIN%/*}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
  sed -e "s|__SCOUT_USER__|${SCOUT_USER}|g" -e "s|__REPO_DIR__|${REPO_DIR}|g" \
    -e "s|__SCOUT_HOME__|${SCOUT_HOME}|g" -e "s|__FM_HOME__|${JUDGE_HOME}|g" -e "s|__INBOX_HOME__|${INBOX_HOME}|g" \
    -e "s|__CLAUDE_BIN__|${CLAUDE_BIN}|g" -e "s|__UNIT_PATH__|${UNIT_PATH}|g" \
    "$HERE/lifekit-scout-judge.service" > "$UNIT_DIR/lifekit-scout-judge.service"
  chmod 644 "$UNIT_DIR/lifekit-scout-judge.service"
  if [[ -n "$INSTALL_ROOT" ]]; then
    mkdir -p "$INSTALL_ROOT$JUDGE_HOME/data/scout"
  else
    install -d -o "$SCOUT_USER" "$JUDGE_HOME/data/scout"
  fi
  install -m 644 "$HERE/lifekit-scout-judge.timer" "$UNIT_DIR/lifekit-scout-judge.timer"
  if [[ -n "${SCOUT_JUDGE_HOME:-}" ]] && ! grep -q '^SCOUT_JUDGE_HOME=' "$ENV_FILE" 2> /dev/null; then
    echo "SCOUT_JUDGE_HOME=$SCOUT_JUDGE_HOME" >> "$ENV_FILE"
  fi
fi
"$SYSTEMCTL" daemon-reload
echo "scout: installed; timers NOT enabled (lifekit-scout.timer, lifekit-scout-judge.timer: README)"

# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/../lib/install-stamp.sh" scout
