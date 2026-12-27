#!/usr/bin/env bash
# ensure-exec-single.sh - install the exec-single gateway plugin
# (compose/openclaw-gateway/plugins/exec-single) and, with --check, prove the
# running gateway has it enabled and loaded (scripts/lib/gateway-plugin.sh).
#
# The plugin refuses, in a scheduled run of an agent with exec_grants, an exec
# line holding shell chaining, a redirect or a ~ path and lists the parts to
# send one per call (docs/runbook.md, "Exec single-command rule"). platform.patch.json allows
# and enables it; this script carries its files. A rule that is not loaded
# refuses nothing, so the deploy runs --check after the platform patch and goes
# red when it is off.
#
# By hand, on the VPS host as lifekit, from the repo checkout:
#   /srv/lifekit-stack/scripts/ensure-exec-single.sh [--check]
set -euo pipefail
# shellcheck source=scripts/lib/gateway-plugin.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/gateway-plugin.sh"

ensure_gateway_plugin exec-single "exec single-command rule" \
  "scheduled runs are not told to send one command per call" \
  index.js rule.js openclaw.plugin.json package.json -- "$@"
# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/lib/install-stamp.sh" exec-single
