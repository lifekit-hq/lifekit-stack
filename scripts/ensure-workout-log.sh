#!/usr/bin/env bash
# ensure-workout-log.sh — install the workout-log skill (skills/workout-log)
# into kit's workspace, and report whether kit's skill allowlist carries it.
#
# The skill logs a session from one line through the workout-claw CLI baked
# into the gateway image (compose/openclaw-gateway/package.json; docs/runbook.md,
# "Kit's workout log"); wger.py is Kit's wger client (write a routine, nutrition plan,
# profile and logged sessions, read workout logs; docs/runbook.md, "Kit and wger"), whose token reaches it through the
# skill's apiKey SecretRef in platform.patch.json. Kit's allowlist (agents.entries.kit.skills)
# is host state, so this script only reads it; adding the skill is an operator step.
# The skill has no cron: the gym-day nudge and the evening day check were
# retired (issue 840).
#
# Run on the VPS host as lifekit, from the repo checkout:
#   /srv/lifekit-stack/scripts/ensure-workout-log.sh
#
# Re-running converges (the files are overwritten in place). The gateway's
# skill watcher picks up a new SKILL.md; if kit does not see it, force-recreate
# the gateway:
#   cd /srv/lifekit-stack/compose/openclaw && docker compose -p openclaw \
#     --env-file /srv/lifekit-secrets/stack.env -f docker-compose.yml \
#     up -d --force-recreate openclaw-gateway
#
# Env overrides:
#   WORKOUT_LOG_AGENT    agent whose workspace gets the skill (default: kit)
#   OPENCLAW_CONFIG_DIR  host path of the gateway state dir
#                        (default: /srv/openclaw/config, as in compose)
set -euo pipefail
# The production gateway container, never a second labelled one (issue 716).
# shellcheck source=scripts/lib/openclaw-gateway.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/openclaw-gateway.sh"

AGENT="${WORKOUT_LOG_AGENT:-kit}"
SKILL=workout-log
repo_root="$(cd "$(dirname "$0")/.." && pwd)"
skill_src="${repo_root}/skills/${SKILL}"
workspace="${OPENCLAW_CONFIG_DIR:-/srv/openclaw/config}/agents/${AGENT}/workspace"
skill_dest="${workspace}/skills/${SKILL}"

[ -d "$workspace" ] || { echo "no workspace for agent '$AGENT' at $workspace" >&2; exit 1; }

install -D -m 0644 "$skill_src/SKILL.md" "$skill_dest/SKILL.md"
install -D -m 0755 "$skill_src/wger.py" "$skill_dest/wger.py"
echo "skill installed -> $skill_dest"

GATEWAY="$(openclaw_gateway_id_lenient)" || exit 1
if [ -z "$GATEWAY" ]; then
  echo "no running openclaw-gateway container; allowlist not checked"
  exit 0
fi

# Read-only: is the skill on the agent's allowlist? An agent with a `skills`
# list sees only what the list names.
listed="$(docker exec -e AGENT="$AGENT" -e SKILL="$SKILL" "$GATEWAY" node -e '
const c = require(process.env.OPENCLAW_CONFIG_PATH);
const s = ((c.agents || {}).entries || {})[process.env.AGENT]?.skills;
process.stdout.write(!Array.isArray(s) ? "unfiltered" : s.includes(process.env.SKILL) ? "yes" : "no");
' 2>/dev/null || echo unknown)"
case "$listed" in
  yes) echo "allowlist: '$SKILL' is on agent '$AGENT''s skills list" ;;
  unfiltered) echo "allowlist: agent '$AGENT' has no skills list; the skill is visible" ;;
  no) echo "allowlist: '$SKILL' is NOT on agent '$AGENT''s skills list - apply the allowlist patch (docs/runbook.md, \"Kit's workout log\")" ;;
  *) echo "allowlist: could not read agent '$AGENT''s skills list" ;;
esac

# Read-only: is the wger token wired? The platform patch (applied by the deploy) gives the
# skill an apiKey SecretRef; its value is never read here, only whether the ref is set.
wired="$(docker exec "$GATEWAY" node -e '
const c = require(process.env.OPENCLAW_CONFIG_PATH);
const k = ((c.skills || {}).entries || {})["workout-log"]?.apiKey;
process.stdout.write(k && typeof k === "object" && k.id ? k.id : "none");
' 2>/dev/null || echo unknown)"
case "$wired" in
  wger-api-token) echo "wger: the skill's apiKey SecretRef is wired (wger-api-token)" ;;
  none) echo "wger: the skill has no apiKey SecretRef - the deploy applies platform.patch.json (docs/runbook.md, \"Kit and wger\")" ;;
  *) echo "wger: could not read the skill's apiKey (got '$wired')" ;;
esac

# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/lib/install-stamp.sh" workout-log
