#!/usr/bin/env bash
# ensure-lobster-gate.sh - install the lobster-gate gateway plugin
# (compose/openclaw-gateway/plugins/lobster-gate) and, with --check, prove the
# running gateway has it enabled and loaded (scripts/lib/gateway-plugin.sh).
#
# The plugin lets only agent kit run the listed Lobster workflow files and resume
# only a run its own session started (docs/runbook.md, "Lobster gate").
# platform.patch.json allows and enables it; this script carries its files. A
# gate that is not loaded refuses nothing, and Lobster steps run with the
# gateway's whole environment, so the deploy runs --check after the platform
# patch and goes red when the gate is off.
#
# By hand, on the VPS host as lifekit, from the repo checkout:
#   /srv/lifekit-stack/scripts/ensure-lobster-gate.sh [--check]
set -euo pipefail
# shellcheck source=scripts/lib/gateway-plugin.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/gateway-plugin.sh"

ensure_gateway_plugin lobster-gate "Lobster gate" "Lobster calls are not held" \
  index.js gate.js openclaw.plugin.json package.json -- "$@"
# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/lib/install-stamp.sh" lobster-gate
