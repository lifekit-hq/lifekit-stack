#!/usr/bin/env bash
# ensure-agents.sh - install what the repo owns of every agent
# scripts/agents/manifest.yaml declares, and stamp the install (issues 842, 913).
#
# Runs `scripts/agents/reconcile.py apply --no-check`: writes each declared
# contract file (defaults/agents/<id>/workspace; learnclaw's and the reader's)
# over the live workspace, keeping the shared persona blocks in SOUL.md, makes
# the declared workspace dirs, adds the declared exec allowlist paths (the
# reader's door script), converges Kit's exec grants (adds the declared ones and
# removes every other row but the owner's allow-always ones), and converges
# agent-to-agent (each live agent's tools.agentToAgent.send, and the global
# allow list when it is on) with `openclaw config patch`. It never creates, edits or deletes an agent entry
# otherwise (host state). Only when every step succeeded does it stamp the
# `agents` component (scripts/lib/install-stamp.sh; the release gauge reads it).
#
# The deploy runs it (deploy-openclaw.sh, post-up phase), and deploy-openclaw.sh then
# runs scripts/check-agent-declarations.sh, the read-only check. By hand, on the
# VPS host as lifekit, from the repo checkout:
#   bash /srv/lifekit-stack/scripts/ensure-agents.sh
#
# Exit codes: those of reconcile.py apply (0 installed, 2 a bad manifest, 4 an
# install step failed).
#
# Env: OPENCLAW_CONFIG_DIR (default /srv/openclaw/config), DOCKER.
set -euo pipefail

here="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
python3 "$here/agents/reconcile.py" apply --no-check
bash "$here/lib/install-stamp.sh" agents
