#!/usr/bin/env bash
# ensure-cron-model-pin.sh - install the cron-model-pin gateway plugin
# (compose/openclaw-gateway/plugins/cron-model-pin) and, with --check, prove the
# running gateway has it enabled and loaded (scripts/lib/gateway-plugin.sh).
#
# The plugin saves an automations add by Kit whose agent-turn payload names no
# model on the cron model (docs/runbook.md, "Cron model pin"). platform.patch.json
# allows and enables it; this script carries its files. A pin that is not loaded
# leaves every row Kit makes in a chat with no model, which then runs on whatever
# model OpenClaw picks at run time, and the cron check only notes such a row, so
# the deploy runs --check after the platform patch and goes red when it is off.
#
# By hand, on the VPS host as lifekit, from the repo checkout:
#   /srv/lifekit-stack/scripts/ensure-cron-model-pin.sh [--check]
set -euo pipefail
# shellcheck source=scripts/lib/gateway-plugin.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/gateway-plugin.sh"

ensure_gateway_plugin cron-model-pin "cron model pin" \
  "rows Kit makes in a chat are saved with no model" \
  index.js pin.js openclaw.plugin.json package.json -- "$@"
# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/lib/install-stamp.sh" cron-model-pin
