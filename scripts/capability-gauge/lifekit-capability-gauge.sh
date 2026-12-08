#!/usr/bin/env bash
# Run the capability register's smokes and write lifekit_capability.prom into
# node-exporter's textfile directory (arg 1; issue 796). Installed to
# /usr/local/bin by scripts/host-gauge/install-host-gauges.sh and run hourly by
# lifekit-capability-gauge.timer as the admin account (docker group,
# owns the textfile directory). The register and its smokes live in the
# deployed checkout so a merge updates them without reinstalling:
# scripts/capability-gauge/capability_gauge.py. docs/runbook.md "Capability gauge".
#
# The gateway is found by the shared production resolver (issue 716), never by
# label alone: a rehearsal gateway carries the same compose labels. No gateway
# running: every gateway row reads 0. docker failing, or more than one
# production gateway: exit 1 without writing, so textfile-collector-stale fires.
set -euo pipefail
GATEWAY_LIB="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/openclaw-gateway.sh"
[[ -r "$GATEWAY_LIB" ]] || GATEWAY_LIB=/usr/local/lib/lifekit/openclaw-gateway.sh
# shellcheck source=scripts/lib/openclaw-gateway.sh
source "$GATEWAY_LIB"
GATEWAY="$(openclaw_gateway_id)" || exit 1
exec python3 "${CAPABILITY_GAUGE:-/srv/lifekit-stack/scripts/capability-gauge/capability_gauge.py}" \
  --textfile "${1:-/var/lib/node_exporter/textfile}" --gateway "$GATEWAY"
