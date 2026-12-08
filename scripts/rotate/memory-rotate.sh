#!/usr/bin/env bash
# Memory rotation — mechanism half, runtime state only, NO LLM. Two steps:
#   1. logrotate for the append-only .jsonl logs in logrotate-memory.conf;
#   2. delete OpenClaw agent trajectory logs (*.trajectory.jsonl, and the .gz
#      or .deleted.<ms> copies of one) untouched for more than 60 days.
# Trajectories sit in each agent's sessions/ beside the conversation
# transcripts, which OpenClaw keeps for a year (session.maintenance.pruneAfter),
# so a tmpfiles.d age line on that directory would delete idle conversations
# too; this find matches trajectory files by name instead.
# The vault rotates its own pages with its bin/rotate.sh; nothing here edits
# /srv/memory beyond the logrotate list.
#
# The code (this wrapper, logrotate-memory.conf) lives in the lifekit-stack repo
# at scripts/rotate/, pulled to /srv/lifekit-stack; install-memory-rotate.sh
# installs this wrapper and the units. Override paths via env for other layouts.
set -euo pipefail
STATE="${ROTATE_STATE:-/var/lib/lifekit/rotation}"
AGENTS="${OPENCLAW_AGENTS:-/srv/openclaw/config/agents}"
ROTATE_DIR="${ROTATE_DIR:-/srv/lifekit-stack/scripts/rotate}"
LOGROTATE="${LOGROTATE:-/usr/sbin/logrotate}"
"$LOGROTATE" --state "$STATE/logrotate.state" "$ROTATE_DIR/logrotate-memory.conf"
if [[ -d "$AGENTS" ]]; then
  find "$AGENTS" -mindepth 3 -maxdepth 3 -path "$AGENTS/*/sessions/*" -type f -name '*.trajectory.jsonl*' -mtime +60 -delete
fi
