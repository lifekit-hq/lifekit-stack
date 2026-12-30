#!/usr/bin/env bash
# install-learnharness-sync.sh - install the read-only pull of the owner's
# LearnHarness learning record from the PC into /var/lib/lifekit/learnharness/data,
# which the gateway sees as ~/.life-state/learnharness/data: learnclaw reads it
# with LearnHarness's own learnharness skill (docs/runbook.md, "learnclaw").
#
# Run once per host as the admin account (sudo), from the repo checkout:
#   LH_SYNC_HOST=<PC tailnet name> LH_SYNC_USER=<PC account> \
#     /srv/lifekit-stack/scripts/learnharness-sync/install-learnharness-sync.sh
# It creates the sync key (first run only), renders and enables the system
# units (the pull also refreshes the workspace copy), and prints the one authorized_keys line to add on the PC: rrsync -ro
# limited to the LearnHarness data folder, from the tailnet only. Re-running
# converges; re-run it after any change to the unit files, which only this
# installer puts on the host. A re-run while the PC is off keeps the host key
# already pinned in known_hosts. --print shows the rendered service only.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
: "${LH_SYNC_HOST:?set LH_SYNC_HOST to the PC tailnet name}"
: "${LH_SYNC_USER:?set LH_SYNC_USER to the PC account}"
KEYDIR="${LH_SYNC_KEYDIR:-/srv/lifekit-secrets/learnharness-sync}"
LH_DATA_ON_PC="${LH_DATA_ON_PC:-/mnt/c/Users/<windows user>/AppData/Roaming/LearnHarness/data}"
# Read-only copy of the record inside learnclaw's workspace (the gateway sees
# it as /home/node/.openclaw/agents/learnclaw/workspace/learnharness-mirror).
MIRROR="${LH_MIRROR_DIR:-${OPENCLAW_CONFIG_DIR:-/srv/openclaw/config}/agents/learnclaw/workspace/learnharness-mirror}"
render() {
  sed -e "s#@MIRROR@#${MIRROR}#g" -e "s#@HOST@#${LH_SYNC_HOST}#g" -e "s#@USER@#${LH_SYNC_USER}#g" \
    -e "s#@KEYDIR@#${KEYDIR}#g" -e "s#@SRC@#${here}#g" "$here/learnharness-sync.service"
}
if [ "${1:-}" = "--print" ]; then
  render
  exit 0
fi
sudo install -d -o lifekit -g lifekit -m 0700 "$KEYDIR"
if ! sudo test -f "$KEYDIR/id_ed25519"; then
  sudo -u lifekit ssh-keygen -q -t ed25519 -N '' -C learnharness-sync -f "$KEYDIR/id_ed25519"
fi
sudo -u lifekit bash "$here/../lib/pin-host-key.sh" "$LH_SYNC_HOST" "$KEYDIR/known_hosts" \
  || echo "known_hosts: the pull fails host-key checking until a re-run while the PC is on"
sudo install -d -o lifekit -g lifekit -m 0750 /var/lib/lifekit/learnharness /var/lib/lifekit/learnharness/data
render | sudo tee /etc/systemd/system/learnharness-sync.service >/dev/null
sudo install -m 0644 "$here/learnharness-sync.timer" /etc/systemd/system/learnharness-sync.timer
sudo systemctl daemon-reload
sudo systemctl enable --now learnharness-sync.timer
# Record the installed commit (issue 689; the release gauge reads it).
sudo bash "$here/../lib/install-stamp.sh" learnharness-sync
echo "installed: learnharness-sync.timer (every 10 minutes)"
echo "add this line to ${LH_SYNC_USER}'s ~/.ssh/authorized_keys on the PC:"
# The tailnet range admits a Tailscale running inside WSL. When only Windows runs
# Tailscale and forwards port 22 to 127.0.0.1 (tailscale serve), WSL's sshd sees
# the pull arrive from loopback, and a tailnet-only from= refuses the key with a
# bare "Permission denied (publickey)". Neither path takes a LAN address.
printf 'restrict,from="100.64.0.0/10,127.0.0.1,::1",command="/usr/bin/rrsync -ro %s/" %s\n' \
  "$LH_DATA_ON_PC" "$(sudo cat "$KEYDIR/id_ed25519.pub")"
