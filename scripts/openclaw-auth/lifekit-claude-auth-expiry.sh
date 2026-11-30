#!/usr/bin/env bash
# Export the gateway's Claude credential expiries to claude_auth_expiry.prom in
# node-exporter's textfile directory, for the claude-credential-expiring alert
# (7 days; issue 781). Installed to /usr/local/bin by
# scripts/host-gauge/install-host-gauges.sh and run every 10 minutes by
# lifekit-claude-auth-expiry.timer as the admin account (docker group, owns
# the textfile directory). The logic lives in the deployed checkout so a merge
# updates it without reinstalling: scripts/openclaw-auth/claude_auth_expiry.py.
# docs/secrets-runbook.md "Claude service token".
#
# The gateway is found by the shared production resolver (issue 716), never by
# label alone: a rehearsal gateway carries the same compose labels. No gateway
# running: the last textfile stays (textfile-collector-stale notices); more
# than one: exit 1 without writing.
set -euo pipefail
GATEWAY_LIB="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/openclaw-gateway.sh"
[[ -r "$GATEWAY_LIB" ]] || GATEWAY_LIB=/usr/local/lib/lifekit/openclaw-gateway.sh
# shellcheck source=scripts/lib/openclaw-gateway.sh
source "$GATEWAY_LIB"
GATEWAY="$(openclaw_gateway_id)" || exit 1
if [[ -z "$GATEWAY" ]]; then
  echo "claude auth expiry: no production openclaw-gateway running; keeping the last textfile" >&2
  exit 0
fi
exec python3 "${CLAUDE_AUTH_EXPIRY:-/srv/lifekit-stack/scripts/openclaw-auth/claude_auth_expiry.py}" \
  --textfile "${1:-/var/lib/node_exporter/textfile}" --container "$GATEWAY"
