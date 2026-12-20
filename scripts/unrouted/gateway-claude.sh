#!/usr/bin/env bash
# gateway-claude.sh - Claude Code for the daily unrouted check (UNROUTED_CLAUDE).
# It runs `claude` inside the production OpenClaw gateway, where the image's
# token wrapper puts the agents' setup token in front of Claude Code, so the
# check never uses the admin account's own Claude login (docs/secrets-runbook.md
# "Claude service token"). Stdin and argv pass through unchanged.
#
# DOCKER overrides the docker command (tests).

set -euo pipefail

# shellcheck source=scripts/lib/openclaw-gateway.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/openclaw-gateway.sh"

GATEWAY="$(openclaw_gateway_id)" || exit 1
[ -n "$GATEWAY" ] || {
  echo "gateway-claude: the OpenClaw gateway is not running" >&2
  exit 1
}
# -w /tmp: the gateway's default folder could sit under a project with a CLAUDE.md,
# which Claude Code would read; /tmp holds none.
exec "${DOCKER:-docker}" exec -i -w /tmp "$GATEWAY" claude "$@"
