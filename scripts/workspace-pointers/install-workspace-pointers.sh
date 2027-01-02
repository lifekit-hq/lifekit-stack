#!/usr/bin/env bash
# install-workspace-pointers.sh — converge each listed OpenClaw agent's
# workspace MEMORY.md, and the one USER.md every agent shares, on the vault's
# memory layers. MEMORY.md is the pointer in defaults/workspace-pointers/: the
# vault is the one memory store. USER.md is the profile layer: the text of the
# vault page domains/profile.md, frontmatter stripped, written once into the
# shared folder (USER_DIR) that each agent's `sharedUserDir` names
# (defaults/agents/<id>/agent.json); OpenClaw reads it on every turn in place of
# the workspace copy, which it then ignores. Both load as bootstrap files.
#
# No backup is kept: the text is the vault page's, and the git history of the
# retired lifekit-hq/openclaw-config repo holds every version mirrored before. An agent joins
# MEMORY_AGENTS only once the facts in its MEMORY.md are confirmed in the vault.
#
# Runs as the account that owns the workspaces (lifekit): deploy-openclaw.sh runs it on
# every deploy, so a hand edit or an agent-written fact is rewritten, and an edit
# to the profile page lands with the next deploy. Idempotent; it prints one line
# per file it changed.
#
# A profile page that is missing, empty or not under USER_LIMIT characters
# leaves the shared USER.md as it is and exits 1.
#
# Env overrides (tests): LIFEKIT_AGENTS_DIR (default /srv/openclaw/config/agents),
# LIFEKIT_LIFE_DIR (the vault, default /srv/memory), OPENCLAW_SHARED_USER_DIR
# (the shared folder, default /srv/openclaw/user; the gateway mounts it
# read-only at /home/node/openclaw-user).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="${HERE}/../../defaults/workspace-pointers"
AGENTS_DIR="${LIFEKIT_AGENTS_DIR:-/srv/openclaw/config/agents}"
PROFILE="${LIFEKIT_LIFE_DIR:-/srv/memory}/domains/profile.md"
MEMORY_AGENTS=(kit career finance learnclaw)
USER_DIR="${OPENCLAW_SHARED_USER_DIR:-/srv/openclaw/user}"
# Made before anything can fail: the gateway mounts it, and a mount of a missing
# folder makes one the deploy account cannot write.
install -d -m 755 "${USER_DIR}"
# OpenClaw's character budget for USER.md.
USER_LIMIT=4000

converge() { # $1 = source file, $2 = agent, $3 = file name
  local ws="${AGENTS_DIR}/$2/workspace"
  [[ -d "${ws}" ]] || return 0
  cmp -s "$1" "${ws}/$3" && return 0
  install -m 644 "$1" "${ws}/.$3.tmp"
  mv -f "${ws}/.$3.tmp" "${ws}/$3"
  echo "workspace pointers: wrote ${ws}/$3"
}

for agent in "${MEMORY_AGENTS[@]}"; do
  converge "${SRC}/MEMORY.md" "${agent}" MEMORY.md
done

# The page without its frontmatter and the blank lines that follow it.
user="$(mktemp)"
trap 'rm -f "${user}"' EXIT
if [[ -r "${PROFILE}" ]]; then
  awk 'NR == 1 && $0 == "---" { front = 1; next }
       front { if ($0 == "---") front = 0; next }
       !body && $0 == "" { next }
       { body = 1; print }' "${PROFILE}" >"${user}"
fi
chars="$(LC_ALL=C.UTF-8 wc -m <"${user}")"
if ((chars == 0)); then
  echo "workspace pointers: ${PROFILE} is missing, unreadable or has no text; shared USER.md left as it is" >&2
  exit 1
fi
if ((chars >= USER_LIMIT)); then
  echo "workspace pointers: ${PROFILE} is ${chars} characters, USER.md must stay under ${USER_LIMIT}; shared USER.md left as it is" >&2
  exit 1
fi
if ! cmp -s "${user}" "${USER_DIR}/USER.md"; then
  install -m 644 "${user}" "${USER_DIR}/.USER.md.tmp"
  mv -f "${USER_DIR}/.USER.md.tmp" "${USER_DIR}/USER.md"
  echo "workspace pointers: wrote ${USER_DIR}/USER.md"
fi

# Record the installed commit (issue 689; the release gauge reads it).
bash "${HERE}/../lib/install-stamp.sh" workspace-pointers
