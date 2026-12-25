#!/usr/bin/env bash
# ensure-skills.sh - install every skill scripts/skills/manifest.yaml declares,
# and stamp the install (issues 842, 912).
#
# Runs `scripts/skills/reconcile.py apply --no-check`: copies each declared
# skill's files from skills/<name> into the gateway state dir (an agent's
# workspace, or the shared skills directory), downloads its pinned fetches and
# upstream copies when their sums do not already match, runs its setup steps in
# the gateway, installs each pinned ClawHub skill (verify, install, pin) after
# writing the install-policy list, and prunes lock records of vanished skills. It never touches an agent's allowlist (host state). Only
# when every step succeeded does it stamp the `skills` component
# (scripts/lib/install-stamp.sh; the release gauge reads it).
#
# The deploy runs it (deploy-openclaw.sh, post-up phase), and deploy-openclaw.sh then
# runs scripts/check-skill-declarations.sh, the read-only check. By hand, on the
# VPS host as lifekit, from the repo checkout:
#   bash /srv/lifekit-stack/scripts/ensure-skills.sh
#
# Exit codes: those of reconcile.py apply (0 installed, 2 a bad manifest, 3 no
# gateway, 4 an install step failed).
#
# Env: OPENCLAW_CONFIG_DIR (default /srv/openclaw/config), DOCKER.
set -euo pipefail

here="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
python3 "$here/skills/reconcile.py" apply --no-check
bash "$here/lib/install-stamp.sh" skills
