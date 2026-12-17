#!/usr/bin/env bash
# install-kit-relay.sh — render kit-relay with the paths it may use pinned
# and install it root-owned as the forced command of the Kit relay SSH key
# (docs/runbook.md, "Kit's relay to Infinitary"). Not run by bootstrap or deploy.
#
#   sudo bash /srv/lifekit-stack/scripts/kit-relay/install-kit-relay.sh
#     note and receipts go to the Infinitary Inbox through /usr/bin/infinitary-axi;
#     INFINITARY_AXI=/abs/path/to/infinitary-axi pins another path
#
#   sudo FLEET_POLICY=/abs/path/to/fleet-policy TASKS_AXI=/abs/path/to/tasks-axi \
#     DECIDE_HOME=/path/to/home [DECIDE_HOME_ALT=/path/to/other/home] bash .../install-kit-relay.sh
#     Optional: pinning FLEET_POLICY turns on the decide verb (a decision filed
#     through `fleet-policy decide` with the key's actor, lifekit-stack#727) for
#     these homes and installs its helper, scripts/kit-relay/kit_decide.py,
#     root-owned under /usr/local/libexec/kit-decide/. Without it decide is
#     refused (exit 78).
#
#   bash install-kit-relay.sh --print
#     render to stdout only (no root, nothing installed) - to diff against the
#     installed copy before replacing it
#
# Root owns the installed copy, so the key's holder cannot rewrite what the
# key runs. Re-running converges.
#
# One installed script serves five authorized keys, told apart by the argument
# pinned in each authorized_keys command=: none (Kit's key, kit- request ids),
# "dashboard" (the dashboard's key, dash- ids), "finance-sentry"
# (finance-sentry's key, fs- ids), "openclaw" (the gateway fleet-gate
# plugin's key, oc- ids) or "devclaw" (devclaw's key, dc- ids). Installing does
# not touch authorized_keys; the operator adds each line (runbook).

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST=/usr/local/libexec/kit-relay   # authorized_keys pins this path
DECIDE_DIR=/usr/local/libexec/kit-decide

die() { echo "install-kit-relay: $*" >&2; exit 1; }

mode=install
case "${1-}" in
  "") ;;
  --print) mode=print ;;
  *) die "usage: [sudo] $0 [--print]" ;;
esac

[[ -z "${FM_HOME:-}${FM_HOME_ALT:-}" ]] \
  || die "FM_HOME and FM_HOME_ALT are no longer pins: notes go to the Infinitary Inbox; decide's homes are DECIDE_HOME and DECIDE_HOME_ALT"

# A value lands inside single quotes in the script: allow only plain path
# characters, so it can neither break the quoting nor the sed below.
plain_path() {  # <variable name>
  [[ "${!1}" =~ ^/[A-Za-z0-9._/-]+$ ]] || die "$1 must be an absolute path of [A-Za-z0-9._/-]"
}

INFINITARY_AXI="${INFINITARY_AXI:-/usr/bin/infinitary-axi}"
plain_path INFINITARY_AXI
[[ -x "$INFINITARY_AXI" ]] || die "$INFINITARY_AXI is missing or not executable"

FLEET_POLICY="${FLEET_POLICY:-}"
TASKS_AXI="${TASKS_AXI:-}"
DECIDE_HOME="${DECIDE_HOME:-}"
DECIDE_HOME_ALT="${DECIDE_HOME_ALT:-}"
DECIDE_BIN=
if [[ -n "$FLEET_POLICY" ]]; then
  plain_path FLEET_POLICY
  [[ -x "$FLEET_POLICY" ]] || die "$FLEET_POLICY is missing or not executable"
  [[ -n "$TASKS_AXI" ]] || die "FLEET_POLICY needs TASKS_AXI pinned too (fleet-policy files a call through tasks-axi)"
  plain_path TASKS_AXI
  [[ -x "$TASKS_AXI" ]] || die "$TASKS_AXI is missing or not executable"
  [[ -n "$DECIDE_HOME" ]] || die "FLEET_POLICY needs DECIDE_HOME pinned too (the home decide files in)"
  plain_path DECIDE_HOME
  [[ -x "$DECIDE_HOME/bin/fm-captain-hold.sh" ]] || die "$DECIDE_HOME/bin/fm-captain-hold.sh is missing or not executable"
  if [[ -n "$DECIDE_HOME_ALT" ]]; then
    plain_path DECIDE_HOME_ALT
    # Clients name a home by basename, so it must be a plain id, distinct from the default's.
    [[ "${DECIDE_HOME_ALT##*/}" =~ ^[a-z0-9][a-z0-9-]{0,63}$ ]] \
      || die "DECIDE_HOME_ALT's last path part must match [a-z0-9][a-z0-9-]{0,63}"
    [[ "${DECIDE_HOME_ALT##*/}" != "${DECIDE_HOME##*/}" ]] || die "DECIDE_HOME and DECIDE_HOME_ALT must differ in their last path part"
  fi
  DECIDE_BIN="$DECIDE_DIR/kit_decide.py"
else
  [[ -z "$TASKS_AXI$DECIDE_HOME$DECIDE_HOME_ALT" ]] || die "TASKS_AXI and DECIDE_HOME are decide's pins; set FLEET_POLICY with them"
fi

rendered="$(mktemp)"
trap 'rm -f "$rendered"' EXIT
pins=(
  "AXI_BIN:__INFINITARY_AXI__:$INFINITARY_AXI"
  "DECIDE_HOME:__DECIDE_HOME__:$DECIDE_HOME"
  "DECIDE_HOME_ALT:__DECIDE_HOME_ALT__:$DECIDE_HOME_ALT"
  "TASKS_AXI_BIN:__TASKS_AXI__:$TASKS_AXI"
  "DECIDE_BIN:__KIT_DECIDE__:$DECIDE_BIN"
  "FLEET_POLICY_BIN:__FLEET_POLICY__:$FLEET_POLICY"
)
args=()
for pin in "${pins[@]}"; do
  IFS=: read -r _ placeholder value <<<"$pin"
  args+=(-e "s|${placeholder}|${value}|")
done
sed "${args[@]}" "$HERE/kit-relay" >"$rendered"
for pin in "${pins[@]}"; do
  IFS=: read -r name _ value <<<"$pin"
  grep -q "^readonly ${name}='${value}'" "$rendered" || die "render did not pin ${name}"
done
bash -n "$rendered" || die "rendered script does not parse"

if [[ "$mode" == print ]]; then
  cat "$rendered"
  exit 0
fi

[[ $EUID -eq 0 ]] || die "must run as root (sudo); --print renders without installing"
install -d -o root -g root -m 0755 "$(dirname "$DEST")"
if [[ -n "$DECIDE_BIN" ]]; then
  install -d -o root -g root -m 0755 "$DECIDE_DIR"
  install -o root -g root -m 0755 "$HERE/kit_decide.py" "$DECIDE_BIN"
fi
install -o root -g root -m 0755 "$rendered" "$DEST"
echo "kit-relay installed -> $DEST (INFINITARY_AXI=$INFINITARY_AXI${FLEET_POLICY:+ FLEET_POLICY=$FLEET_POLICY TASKS_AXI=$TASKS_AXI DECIDE_HOME=$DECIDE_HOME${DECIDE_HOME_ALT:+ DECIDE_HOME_ALT=$DECIDE_HOME_ALT}, decide helper $DECIDE_BIN})"

# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/../lib/install-stamp.sh" kit-relay
