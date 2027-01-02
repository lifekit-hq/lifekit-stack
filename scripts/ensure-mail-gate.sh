#!/usr/bin/env bash
# ensure-mail-gate.sh - install the mail-gate gateway plugin
# (compose/openclaw-gateway/plugins/mail-gate) and, with --check, prove the
# running gateway has it enabled and loaded (scripts/lib/gateway-plugin.sh).
#
# The plugin holds every send_gmail_message call to an address off the trusted
# list, or with an attachment, on OpenClaw's plugin approval naming each
# address (docs/runbook.md, "Mail gate"). platform.patch.json allows and enables it; this script carries its
# files. A gate that is not loaded refuses nothing, so the deploy runs --check
# after the platform patch and goes red when the gate is off.
#
# By hand, on the VPS host as lifekit, from the repo checkout:
#   /srv/lifekit-stack/scripts/ensure-mail-gate.sh [--check]
set -euo pipefail
# shellcheck source=scripts/lib/gateway-plugin.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/gateway-plugin.sh"

ensure_gateway_plugin mail-gate "mail gate" "Gmail sends are not held" \
  index.js gate.js openclaw.plugin.json package.json -- "$@"
# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/lib/install-stamp.sh" mail-gate
