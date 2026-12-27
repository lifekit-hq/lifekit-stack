#!/usr/bin/env bash
# ensure-video-drop-door.sh - install the video-drop-door gateway plugin
# (compose/openclaw-gateway/plugins/video-drop-door) into the gateway's global
# extensions directory, and reload it in the running gateway when it changed
# (scripts/lib/gateway-plugin.sh).
#
# The plugin answers a bare YouTube or Instagram link, or a video file, sent
# to kit on Telegram with the video-eval skill's retired reply, before kit's
# model sees it (docs/runbook.md, "Video drop door"). platform.patch.json
# allows and enables it; this script only carries its files.
#
# By hand, on the VPS host as lifekit, from the repo checkout:
#   /srv/lifekit-stack/scripts/ensure-video-drop-door.sh
set -euo pipefail
# shellcheck source=scripts/lib/gateway-plugin.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/gateway-plugin.sh"

# Arguments are not passed on: the door has no --check.
ensure_gateway_plugin video-drop-door "video drop door" "" \
  index.js openclaw.plugin.json package.json --
# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/lib/install-stamp.sh" video-drop-door
