#!/bin/sh
# crew-wsl: the one way a crew command enters WSL on a PC where WSL holds the captain's own logins
# (gh, Git Credential Manager, npm tokens, a ~/.local/bin/npm shim that injects `gh auth token`).
# It runs "$@" in a scrubbed environment: no inherited variables, a PATH of the newest nvm node plus
# system directories (never ~/.local/bin, never the /mnt/c Windows PATH), an empty gh config
# directory, no git config or credential helper, and an empty npm user config. A command that needs a
# credential then fails with 401 or "not logged in"; that is the intended refusal, and giving the
# crew a token is the captain's decision, not this script's. The guard hook asks for any other
# `wsl.exe` call (docs/runbook.md, "Guard hook").
# Usage: wsl.exe -e <path>/crew-wsl [--node VERSION] COMMAND [ARGS...]
set -eu

node_version=
if [ "${1:-}" = --node ]; then node_version=${2:?--node needs a version, such as v22.24.0}; shift 2; fi
[ $# -gt 0 ] || { echo 'usage: crew-wsl [--node VERSION] COMMAND [ARGS...]' >&2; exit 64; }

nvm_node="${NVM_DIR:-$HOME/.nvm}/versions/node"
if [ -n "$node_version" ]; then node_bin="$nvm_node/$node_version/bin"
else node_bin=$(find "$nvm_node" -mindepth 2 -maxdepth 2 -type d -path "$nvm_node/v*/bin" 2>/dev/null | sort -V | tail -n 1 || true); fi
path=/usr/local/bin:/usr/bin:/bin
[ -n "$node_bin" ] && [ -d "$node_bin" ] && path="$node_bin:$path"

scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT INT TERM
mkdir "$scratch/gh"
: > "$scratch/user.npmrc"; : > "$scratch/global.npmrc"

# Not exec: the trap must remove the scratch directory after the command ends.
env -i \
  HOME="$HOME" USER="${USER:-$(id -un)}" LOGNAME="${LOGNAME:-$(id -un)}" LANG="${LANG:-C.UTF-8}" TERM="${TERM:-dumb}" \
  PATH="$path" \
  GH_CONFIG_DIR="$scratch/gh" \
  GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0 \
  NPM_CONFIG_USERCONFIG="$scratch/user.npmrc" NPM_CONFIG_GLOBALCONFIG="$scratch/global.npmrc" \
  "$@"
