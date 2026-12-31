#!/usr/bin/env bash
# install-tracker-copy.sh - install the hourly read-only copy of career-ops' application tracker
# into Kit's state (state/career-tracker.json, which the gateway sees under Kit's workspace), where
# skills/lens-replies/goal_step.py reads the oldest drafted application for the morning brief.
#
# Run once per host as the admin account (sudo), from the repo checkout:
#   CAREER_OPS_DATA_ROOT=<career-ops data root> CAREER_COPY_USER=<account that owns it> \
#     /srv/lifekit-stack/scripts/tracker-copy/install-tracker-copy.sh
# The data root is host config, never this repository's. Re-running converges; re-run it after any
# change to the unit files, which only this installer puts on the host. --print shows the rendered
# service only.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
: "${CAREER_OPS_DATA_ROOT:?set CAREER_OPS_DATA_ROOT to the career-ops data root}"
: "${CAREER_COPY_USER:?set CAREER_COPY_USER to the account that owns it}"
WORKSPACE_COPY="${KIT_STATE_DIR:-${OPENCLAW_CONFIG_DIR:-/srv/openclaw/config}/agents/kit/workspace/state}/career-tracker.json"
render() {
  sed -e "s#@USER@#${CAREER_COPY_USER}#g" -e "s#@DATA@#${CAREER_OPS_DATA_ROOT}#g" \
    -e "s#@SRC@#${here}#g" -e "s#@WORKSPACE_COPY@#${WORKSPACE_COPY}#g" "$here/tracker-copy.service"
}
if [ "${1:-}" = "--print" ]; then
  render
  exit 0
fi
sudo install -d -o lifekit -g lifekit -m 2775 /var/lib/lifekit/career-tracker
render | sudo tee /etc/systemd/system/tracker-copy.service >/dev/null
sudo install -m 0644 "$here/tracker-copy.timer" /etc/systemd/system/tracker-copy.timer
sudo systemctl daemon-reload
sudo systemctl enable --now tracker-copy.timer
sudo bash "$here/../lib/install-stamp.sh" tracker-copy
echo "installed: tracker-copy.timer (every hour)"
