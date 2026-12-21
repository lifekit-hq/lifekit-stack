#!/usr/bin/env bash
# Fails when a hand-made copy sits in the gateway state folder. Hand-made copies
# (`*.bak`, `*.bak-*`, `*.bak.*`) hold old keys and chats that the secrets audit
# never reads, and they came back after the 2026-09-16 purge. Usage:
#   check-state-copies.sh <state-dir>
# Exit 0: no hand-made copy. Exit 1: one or more listed; each path is printed.
set -euo pipefail

state_dir="${1:?usage: check-state-copies.sh <state-dir>}"
[[ -d "$state_dir" ]] || { echo "check-state-copies: not a directory: $state_dir" >&2; exit 2; }

# OpenClaw writes these itself and rotates them on every config write; they are
# not hand-made, so the check leaves them alone. The migration originals are
# protected by OpenClaw's own cleanup until a later completed update.
found=$(find "$state_dir" -type f \
  \( -name '*.bak' -o -name '*.bak-*' -o -name '*.bak.*' \) \
  ! -name 'openclaw.json.bak' \
  ! -name 'openclaw.json.bak.[0-9]' \
  ! -name '*pre-startup-migration*' \
  ! -name '*auth-profile-migration*' \
  ! -name '*doctor-cron*' \
  -print | sort)

if [[ -n "$found" ]]; then
  printf 'check-state-copies: hand-made copy in the state folder (docs/runbook.md "Keep no hand-made copies"):\n%s\n' "$found" >&2
  exit 1
fi
