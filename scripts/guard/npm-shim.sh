#!/bin/sh
# npm-shim: installed as ~/.local/bin/npm, npx, pnpm and pnpx in a PC's WSL home,
# where the captain and the crew share one account. As npm or npx it runs the one PATH offers next with
# the gh login's token as NODE_AUTH_TOKEN (which an .npmrc line such as
# //npm.pkg.github.com/:_authToken=${NODE_AUTH_TOKEN} sends to GitHub Packages), but only for the
# captain's own runs; as pnpm it runs corepack's pnpm, as the file it replaces did, and never asks gh.
# Inside an Infinitary task it leaves the variable unset and never asks gh, and npm and pnpm read the
# user config without its literal credentials, so a registry that needs a token answers 401; a token
# already set, such as one Infinitary Secrets hands a run the captain allowed, passes through unchanged.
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

# npx is npm's own `npm exec` and reads the same configs. pnpm reads the npm user config itself, not
# through npm; the PC's WSL home ran it as `corepack pnpm` from the file this one replaces, and has no
# pnpm of its own beside node. Any other name, such as the checkout's npm-shim.sh, runs npm.
prog=${0##*/}
# pnpx is the standalone pnpm's own `pnpm dlx`; as pnpx the shim runs `corepack pnpm dlx` and is pnpm in every other way.
dlx=
case $prog in npx) find=npx ;; pnpm) find=corepack ;; pnpx) prog=pnpm dlx=yes find=corepack ;; *) prog=npm find=npm ;; esac
self=$(readlink -f -- "$0")
is_real() { [ -f "$1" ] && [ -x "$1" ] && [ "$(readlink -f -- "$1")" != "$self" ]; }
# A PATH directory offers its own npm (or npx, or corepack), or else the one installed beside the target
# of its node. npm runs on the first node on PATH (its launcher is `env node`), so a home bin that holds
# this file as npm and links node into an nvm version keeps that version's npm; a plain search would run
# the system npm on the nvm node.
real=
IFS=:
set -f
for dir in $PATH; do
  [ -n "$dir" ] || continue
  if is_real "$dir/$find"; then real=$dir/$find; break; fi
  if [ -x "$dir/node" ]; then
    node=$(readlink -f -- "$dir/node")
    if is_real "${node%/*}/$find"; then real=${node%/*}/$find; break; fi
  fi
done
set +f
unset IFS
[ -n "$real" ] || { echo "$prog: no $find on PATH besides $0" >&2; exit 127; }

# npm and pnpm send a token written into the user config to its registry from every process, so inside a
# task they read a copy without the lines npm's own logout clears (less username and email). A line whose
# whole value is a ${VAR} reference stays, since a variable the run carries is a yes, as NODE_AUTH_TOKEN
# is. npm hands its scripts the copy as npm_config_userconfig, so a nested call finds nothing to drop and
# keeps it. The copy is named by its source, so tasks with different user configs never share one.
# pnpm 12.9.1, tried on its real binary, takes pnpm_config_userconfig, then PNPM_CONFIG_USERCONFIG, over
# npm's two, so as pnpm it filters the file its own spelling names, and all four name the copy.
# --userconfig on the command line still wins over every variable. Called outside a condition, so set -e holds inside it and
# a failed write stops the run.
hidden=
hide_credentials() {
  src=${npm_config_userconfig:-${NPM_CONFIG_USERCONFIG:-$HOME/.npmrc}}
  [ "$prog" != pnpm ] || src=${pnpm_config_userconfig:-${PNPM_CONFIG_USERCONFIG:-$src}}
  case $src in \~/*) src=$HOME/${src#\~/} ;; esac
  [ -f "$src" ] || return 0
  cache=${XDG_CACHE_HOME:-$HOME/.cache}/npm-shim
  mkdir -p "$cache"
  copy=$cache/npmrc-$(printf %s "$src" | cksum | cut -d ' ' -f 1)
  tmp=$(mktemp "$copy.XXXXXX")
  status=0
  awk '
    {
      line = $0
      sub(/^[ \t]+/, "", line)
      eq = index(line, "=")
      if (eq > 1 && line !~ /^[;#]/) {
        key = substr(line, 1, eq - 1); value = substr(line, eq + 1)
        gsub(/[ \t"]/, "", key); gsub(/^[ \t]+|[ \t\r]+$/, "", value)
        n = split(key, part, ":"); name = tolower(part[n])
        if (name ~ /^(_auth|_authtoken|-authtoken|_password|certfile|keyfile)$/ && value !~ /^"?\$\{[^}]+\}"?$/) { dropped = 1; next }
      }
      print
    }
    END { exit dropped ? 10 : 0 }' "$src" > "$tmp" || status=$?
  case $status in
    0) rm -f "$tmp"; return 0 ;;
    10) mv -f "$tmp" "$copy" ;;
    # Fails closed: npm or pnpm reading the file unfiltered would send its credentials.
    *) rm -f "$tmp"; echo "$prog: could not read $src to leave its credentials out" >&2; exit 1 ;;
  esac
  NPM_CONFIG_USERCONFIG=$copy npm_config_userconfig=$copy PNPM_CONFIG_USERCONFIG=$copy pnpm_config_userconfig=$copy
  export NPM_CONFIG_USERCONFIG npm_config_userconfig PNPM_CONFIG_USERCONFIG pnpm_config_userconfig
  hidden=yes
}

# pnpm never gets the gh token: the file it replaces never gave it one, and pnpm hands its environment to
# every dependency's install script.
if in_task; then
  hide_credentials
  withheld=
  [ -n "${NODE_AUTH_TOKEN:-}" ] || [ "$prog" = pnpm ] || withheld='NODE_AUTH_TOKEN stays unset'
  reader=npm; [ "$prog" != pnpm ] || reader=pnpm
  [ -z "$hidden" ] || withheld="${withheld:+$withheld and }$reader reads the user config without its credentials"
  # npm scripts call npm again through this file; one note per run is enough.
  if [ -n "$withheld" ] && [ -z "${NPM_SHIM_NOTED:-}" ]; then
    echo "$prog: inside an Infinitary task $withheld, since the logins here are the captain's; a registry that needs a token answers 401 (lifekit-stack docs/runbook.md, \"A task that runs inside the PC's WSL\")" >&2
    NPM_SHIM_NOTED=1; export NPM_SHIM_NOTED
  fi
elif [ "$prog" != pnpm ] && [ -z "${NODE_AUTH_TOKEN:-}" ] && token=$(gh auth token 2>/dev/null) && [ -n "$token" ]; then
  NODE_AUTH_TOKEN=$token; export NODE_AUTH_TOKEN
fi
if [ "$prog" = pnpm ]; then
  if [ -n "$dlx" ]; then set -- pnpm dlx "$@"; else set -- pnpm "$@"; fi
fi
exec "$real" "$@"
