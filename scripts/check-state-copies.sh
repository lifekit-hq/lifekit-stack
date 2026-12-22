#!/usr/bin/env bash
# Fails when a hand-made copy sits in the gateway state folder. Hand-made copies
# (`*.bak`, `*.bak-*`, `*.bak.*`) hold old keys and chats that the secrets audit
# never reads. A copy of an agent's bootstrap file is one too, whatever its
# suffix (`AGENTS.md.pre-*`, `AGENTS.md.orig`): it sits where the agent reads
# its live file. Usage:
#   check-state-copies.sh <state-dir>
# Exit 0: no hand-made copy. Exit 1: one or more listed; each path is printed.
# Exit 2: the folder is missing or could not be read, so nothing was judged.
set -euo pipefail

state_dir="${1:?usage: check-state-copies.sh <state-dir>}"
[[ -d "$state_dir" ]] || { echo "check-state-copies: not a directory: $state_dir" >&2; exit 2; }

# OpenClaw's bootstrap file names, as in scripts/ledger-drift's allowlist.
persona=()
for name in AGENTS SOUL IDENTITY USER MEMORY HEARTBEAT TOOLS BOOTSTRAP; do
  persona+=(-o -name "${name}.md.*")
done

# OpenClaw writes these itself and rotates them; they are not hand-made:
# its config ring, its per-agent models.json backup (`models.json.bak-<ms>`),
# and its migration originals, which its own cleanup protects until a later
# completed update. find's status is kept apart from the list so an unreadable
# folder exits 2 and never reads as a hit.
found=$(find "$state_dir" -type f \
  \( -name '*.bak' -o -name '*.bak-*' -o -name '*.bak.*' "${persona[@]}" \) \
  ! -name 'openclaw.json.bak' \
  ! -name 'openclaw.json.bak.[0-9]' \
  ! -name 'models.json.bak-[0-9]*' \
  ! -name '*pre-startup-migration*' \
  ! -name '*auth-profile-migration*' \
  ! -name '*doctor-cron*' \
  -print) || { echo "check-state-copies: could not read $state_dir" >&2; exit 2; }

if [[ -n "$found" ]]; then
  printf 'check-state-copies: hand-made copy in the state folder (docs/runbook.md "Keep no hand-made copies"):\n%s\n' "$(sort <<<"$found")" >&2
  exit 1
fi
