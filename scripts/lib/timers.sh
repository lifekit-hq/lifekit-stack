# shellcheck shell=bash
# scripts/lib/timers.sh - enable a host installer's systemd timers without
# turning back on one that was turned off.
#
# Sourced, never executed. An installer that ends with `systemctl enable --now`
# re-enables, on every re-run, a timer an operator disabled on purpose. Here a
# timer whose unit file is already installed and that systemd reports disabled
# or masked stays off; every other one is enabled and started, a timer new to
# the host included. Read the state before the installer writes its unit files,
# since afterwards a timer new to the host reads disabled too:
#
#   off="$(timers_off "$UNIT_DIR" a.timer b.timer)"
#   ... install the unit files, daemon-reload ...
#   timers_enable "$off" a.timer b.timer
#
# Both run ${SYSTEMCTL:-systemctl}, the variable the installers' tests set.

# Print, one per line, each named timer already in <unit dir> that is disabled
# or masked.
timers_off() { # <unit dir> <timer>...
  local dir="$1" t state
  shift
  for t in "$@"; do
    [[ -e "$dir/$t" ]] || continue
    # is-enabled exits non-zero for every state but enabled; only its word counts.
    state="$("${SYSTEMCTL:-systemctl}" is-enabled "$t" 2> /dev/null || true)"
    case "$state" in
      disabled | masked | masked-runtime) printf '%s\n' "$t" ;;
    esac
  done
}

# Enable and start each named timer that <off> does not list, and say which
# stay off.
timers_enable() { # <off, one timer per line> <timer>...
  local off="$1" t
  local -a on=()
  shift
  for t in "$@"; do
    if grep -qxF -- "$t" <<< "$off"; then
      echo "$t stays off, as it was before this install (to turn it on: systemctl enable --now $t)"
    else
      on+=("$t")
    fi
  done
  if ((${#on[@]} > 0)); then
    "${SYSTEMCTL:-systemctl}" enable --now "${on[@]}"
  fi
}
