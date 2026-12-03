#!/usr/bin/env bash
# ensure-needs-you.sh — install the needs-you skill (skills/needs-you) into
# kit's workspace, and check the ledger it writes.
#
# needs_you.py is the one writer of kit's needs-you ledger (needs-you/open.json,
# needs-you/closed.jsonl in kit's workspace): an exclusive lock, an append-only
# closed.jsonl, a receipt per write (docs/runbook.md, "Kit's needs-you decisions
# and the daily digest"). The deploy runs it (deploy-openclaw.sh); by hand, on the
# VPS host as lifekit, from the repo checkout:
#   /srv/lifekit-stack/scripts/ensure-needs-you.sh
#
# Re-running converges. It never writes the ledger: the check is read-only
# (`needs_you.py list` must print "ok": true, the same file the fleet publisher
# reads). A host with no kit workspace skips with a note. Kit's skill allowlist is
# host state, so the script only reports it (adding the skill is an operator patch).
#
# Env overrides:
#   NEEDS_YOU_AGENT         agent whose workspace gets the skill (default: kit)
#   OPENCLAW_CONFIG_DIR     host path of the gateway state dir
#                           (default: /srv/openclaw/config, as in compose)
set -euo pipefail
# shellcheck source=scripts/lib/openclaw-gateway.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/openclaw-gateway.sh"

AGENT="${NEEDS_YOU_AGENT:-kit}"
SKILL=needs-you
repo_root="$(cd "$(dirname "$0")/.." && pwd)"
skill_src="${repo_root}/skills/${SKILL}"
workspace="${OPENCLAW_CONFIG_DIR:-/srv/openclaw/config}/agents/${AGENT}/workspace"
skill_dest="${workspace}/skills/${SKILL}"

if [ ! -d "$workspace" ]; then
  echo "no workspace for agent '$AGENT' at $workspace; ${SKILL} not installed"
  exit 0
fi

install -D -m 0644 "$skill_src/SKILL.md" "$skill_dest/SKILL.md"
install -D -m 0755 "$skill_src/needs_you.py" "$skill_dest/needs_you.py"
echo "skill installed -> $skill_dest"

# Read-only check: the script runs here and reads the ledger the publisher reads.
# Not run when the ledger directory does not exist yet (`list` would create it).
if [ -d "$workspace/needs-you" ]; then
  receipt="$(python3 "$skill_dest/needs_you.py" list)" || {
    echo "needs-you check FAILED: $receipt" >&2
    exit 1
  }
  echo "ledger readable: $(printf '%s' "$receipt" | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["open"]), "open")')"
else
  echo "no ledger yet (created by the first 'needs_you.py open')"
fi

GATEWAY="$(openclaw_gateway_id_lenient)" || exit 1
if [ -z "$GATEWAY" ]; then
  echo "no running openclaw-gateway container; allowlist not checked"
else
  listed="$(docker exec -e AGENT="$AGENT" -e SKILL="$SKILL" "$GATEWAY" node -e '
const c = require(process.env.OPENCLAW_CONFIG_PATH);
const s = ((c.agents || {}).entries || {})[process.env.AGENT]?.skills;
process.stdout.write(!Array.isArray(s) ? "unfiltered" : s.includes(process.env.SKILL) ? "yes" : "no");
' 2>/dev/null || echo unknown)"
  case "$listed" in
    yes) echo "allowlist: '$SKILL' is on agent '$AGENT''s skills list" ;;
    unfiltered) echo "allowlist: agent '$AGENT' has no skills list; the skill is visible" ;;
    no) echo "allowlist: '$SKILL' is NOT on agent '$AGENT''s skills list - apply the allowlist patch (docs/runbook.md, \"Kit's needs-you decisions and the daily digest\")" ;;
    *) echo "allowlist: could not read agent '$AGENT''s skills list" ;;
  esac
fi

bash "$(dirname "${BASH_SOURCE[0]}")/lib/install-stamp.sh" needs-you
