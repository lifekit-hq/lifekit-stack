#!/bin/sh
# npm-shim: installed as ~/.local/bin/npm in a PC's WSL home, where the captain and the crew share one
# account. It runs the npm PATH offers next with the gh login's token as NODE_AUTH_TOKEN (which an .npmrc
# line such as //npm.pkg.github.com/:_authToken=${NODE_AUTH_TOKEN} sends to GitHub Packages), but only
# for the captain's own runs. Inside an Infinitary task it leaves the variable unset and never asks gh,
# so a registry that needs a token answers 401; a token already set, such as one Infinitary Secrets
# hands a run the captain allowed, passes through unchanged.
# docs/runbook.md, "A task that runs inside the PC's WSL".
set -eu

# Infinitary marks a task's processes: every Claude client it starts passes
# CLAUDE_CODE_ENTRYPOINT=infinitary to each command it runs, and every task's shell carries
# INFINITARY_AXI_KEY. A command can drop both (env -i, a build tool's strict environment), so each
# parent's starting environment is read as well; a process that dropped them and also left the task's
# process tree (a new PID namespace, or setsid with env -i) is missed.
marker='^(CLAUDE_CODE_ENTRYPOINT=infinitary|INFINITARY_AXI_KEY=.+)$'
in_task() {
  [ "${CLAUDE_CODE_ENTRYPOINT:-}" = infinitary ] && return 0
  [ -n "${INFINITARY_AXI_KEY:-}" ] && return 0
  pid=$PPID hops=0
  while [ "$pid" -gt 1 ] && [ "$hops" -lt 64 ]; do
    # Another account's parent (sudo) hides its environment; its own parents are still read.
    grep -qzE "$marker" "/proc/$pid/environ" 2>/dev/null && return 0
    read -r stat 2>/dev/null < "/proc/$pid/stat" || return 1
    # The name field may hold spaces and parentheses: the parent's number follows the last ") " and the state.
    rest=${stat##*) }; rest=${rest#* }; pid=${rest%% *}
    case $pid in '' | *[!0-9]*) return 1 ;; esac
    hops=$((hops + 1))
  done
  return 1
}

self=$(readlink -f -- "$0")
is_npm() { [ -f "$1" ] && [ -x "$1" ] && [ "$(readlink -f -- "$1")" != "$self" ]; }
# A PATH directory offers its own npm, or else the npm installed beside the target of its node. npm
# runs on the first node on PATH (its launcher is `env node`), so a home bin that holds this file as
# npm and links node into an nvm version keeps that version's npm; a plain search would run the
# system npm on the nvm node.
real=
IFS=:
set -f
for dir in $PATH; do
  [ -n "$dir" ] || continue
  if is_npm "$dir/npm"; then real=$dir/npm; break; fi
  if [ -x "$dir/node" ]; then
    node=$(readlink -f -- "$dir/node")
    if is_npm "${node%/*}/npm"; then real=${node%/*}/npm; break; fi
  fi
done
set +f
unset IFS
[ -n "$real" ] || { echo "npm: no npm on PATH besides $0" >&2; exit 127; }

if [ -z "${NODE_AUTH_TOKEN:-}" ]; then
  if in_task; then
    # npm scripts call npm again through this file; one note per run is enough.
    if [ -z "${NPM_SHIM_NOTED:-}" ]; then
      echo "npm: inside an Infinitary task NODE_AUTH_TOKEN stays unset, since the gh login here is the captain's; a registry that needs a token answers 401 (lifekit-stack docs/runbook.md, \"A task that runs inside the PC's WSL\")" >&2
      NPM_SHIM_NOTED=1; export NPM_SHIM_NOTED
    fi
  elif token=$(gh auth token 2>/dev/null) && [ -n "$token" ]; then
    NODE_AUTH_TOKEN=$token; export NODE_AUTH_TOKEN
  fi
fi
exec "$real" "$@"
