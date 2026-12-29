#!/usr/bin/env bash
# install-kit-relay.sh — render kit-relay with the paths it may use pinned
# and install it root-owned as the forced command of the Kit relay SSH key
# (docs/runbook.md, "Kit's relay to Infinitary"). Not run by bootstrap or deploy.
#
#   sudo bash /srv/lifekit-stack/scripts/kit-relay/install-kit-relay.sh
#     note and receipts go to the Infinitary Inbox, and steps reads the record,
#     through /usr/bin/infinitary-axi;
#     INFINITARY_AXI=/abs/path/to/infinitary-axi pins another path;
#     app runs the keepalive's copy at /usr/local/lib/lifekit/app_watchdog.py
#     (scripts/app-watchdog/install-app-watchdog.sh installs it);
#     APP_WATCHDOG=/abs/path pins another
#
#   bash install-kit-relay.sh --print
#     render to stdout only (no root, nothing installed) - to diff against the
#     installed copy before replacing it
#
# Root owns the installed copy, so the key's holder cannot rewrite what the
# key runs. Re-running converges.
#
# One installed script serves four authorized keys, told apart by the argument
# pinned in each authorized_keys command=: none (Kit's key, kit- request ids),
# "dashboard" (the dashboard's key, dash- ids), "finance-sentry"
# (finance-sentry's key, fs- ids) or "openclaw" (the gateway's own key, oc- ids).
# Installing does
# not touch authorized_keys; the operator adds each line (runbook).

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST=/usr/local/libexec/kit-relay   # authorized_keys pins this path

die() { echo "install-kit-relay: $*" >&2; exit 1; }

mode=install
case "${1-}" in
  "") ;;
  --print) mode=print ;;
  *) die "usage: [sudo] $0 [--print]" ;;
esac

[[ -z "${FM_HOME:-}${FM_HOME_ALT:-}" ]] \
  || die "FM_HOME and FM_HOME_ALT are no longer pins: notes go to the Infinitary Inbox"
[[ -z "${FLEET_POLICY:-}${TASKS_AXI:-}${DECIDE_HOME:-}${DECIDE_HOME_ALT:-}" ]] \
  || die "FLEET_POLICY, TASKS_AXI, DECIDE_HOME and DECIDE_HOME_ALT are no longer pins: the decide verb is retired"

# A value lands inside single quotes in the script: allow only plain path
# characters, so it can neither break the quoting nor the sed below.
plain_path() {  # <variable name>
  [[ "${!1}" =~ ^/[A-Za-z0-9._/-]+$ ]] || die "$1 must be an absolute path of [A-Za-z0-9._/-]"
}

INFINITARY_AXI="${INFINITARY_AXI:-/usr/bin/infinitary-axi}"
plain_path INFINITARY_AXI
[[ -x "$INFINITARY_AXI" ]] || die "$INFINITARY_AXI is missing or not executable"
# Not required here: the relay refuses app with 75 until the keepalive is installed.
APP_WATCHDOG="${APP_WATCHDOG:-/usr/local/lib/lifekit/app_watchdog.py}"
plain_path APP_WATCHDOG

rendered="$(mktemp)"
trap 'rm -f "$rendered"' EXIT
sed -e "s|__INFINITARY_AXI__|${INFINITARY_AXI}|" -e "s|__APP_WATCHDOG__|${APP_WATCHDOG}|" \
  "$HERE/kit-relay" >"$rendered"
grep -q "^readonly AXI_BIN='${INFINITARY_AXI}'" "$rendered" || die "render did not pin AXI_BIN"
grep -q "^readonly WATCHDOG='${APP_WATCHDOG}'" "$rendered" || die "render did not pin WATCHDOG"
bash -n "$rendered" || die "rendered script does not parse"

if [[ "$mode" == print ]]; then
  cat "$rendered"
  exit 0
fi

[[ $EUID -eq 0 ]] || die "must run as root (sudo); --print renders without installing"
install -d -o root -g root -m 0755 "$(dirname "$DEST")"
install -o root -g root -m 0755 "$rendered" "$DEST"
echo "kit-relay installed -> $DEST (INFINITARY_AXI=$INFINITARY_AXI APP_WATCHDOG=$APP_WATCHDOG)"

# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/../lib/install-stamp.sh" kit-relay
