#!/bin/sh
# Runs INSIDE a throwaway gateway container (see run.sh): applies the repo's Agent
# Guidance and agent settings, starts the gateway, and drives one turn per agent and
# one light-context cron row per agent through it, on the claude-cli runtime. The
# model is the canary's mock API (agent-canary/mock_anthropic.py), which logs every
# request it gets, so the system prompt each turn sent is on record. The container
# has no network, no secrets and no live state. /probe is this directory, /canary
# is scripts/agent-canary, /out holds plan.json and collects the evidence.
set -eu
STATE=/home/node/.openclaw
export PATH="/tmp/probe-bin:$PATH" MOCK_LOG=/out/mock.log CANARY_ARGV_LOG=/out/argv.log MOCK_PORT=18080
export OPENCLAW_GATEWAY_TOKEN=probe-token
mkdir -p /tmp/probe-bin
cp /canary/claude /tmp/probe-bin/claude
MOCK_TOOL_CALLS='[]' python3 /canary/mock_anthropic.py "$MOCK_PORT" &

python3 - <<'PY' > /out/patch.json
import json
plan = json.load(open("/out/plan.json"))
patch = plan["patch"]
patch["gateway"] = {"mode": "local", "bind": "loopback"}
print(json.dumps(patch))
PY
openclaw config patch --stdin < /out/patch.json > /out/patch.out 2>&1 || true

# Each agent's workspace: a persona, and a USER.md that is not the shared one, so a
# turn that read it would show.
for agent in $(python3 -c 'import json; print(*[a["id"] for a in json.load(open("/out/plan.json"))["agents"]])'); do
  ws="$STATE/agents/$agent/workspace"
  mkdir -p "$ws"
  printf '# SOUL.md - %s\n\nPersona of the %s probe agent.\n' "$agent" "$agent" > "$ws/SOUL.md"
  printf 'STALE-WORKSPACE-USER-%s\n' "$agent" > "$ws/USER.md"
done

openclaw gateway run --bind loopback >/out/gateway.log 2>&1 &
waited=0
until node -e "$OPENCLAW_STARTUPZ_PROBE" 2>/dev/null; do
  if [ "$waited" -ge 240 ]; then echo "gateway not started after ${waited} s" >/out/probe.err; exit 0; fi
  sleep 2
  waited=$((waited + 2))
done
echo "gateway started after ${waited} s" >/out/probe.err

openclaw plugins list --json > /out/plugins.json 2>&1 || true
for agent in $(python3 -c 'import json; print(*[a["id"] for a in json.load(open("/out/plan.json"))["agents"]])'); do
  openclaw agent --agent "$agent" --session-key "agent:$agent:probe" --timeout 120 --json \
    -m "probe-turn:$agent say done" >"/out/turn-$agent.json" 2>"/out/turn-$agent.err" || true
  openclaw cron add --name "probe-$agent" --agent "$agent" --every 1h --light-context --no-deliver \
    --session isolated --message "probe-cron:$agent say done" >"/out/cron-add-$agent.json" 2>&1 || true
  id="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("id") or d.get("job",{}).get("id",""))' "/out/cron-add-$agent.json" 2>/dev/null || true)"
  [ -z "$id" ] || openclaw cron run "$id" --wait --wait-timeout 150s >"/out/cron-run-$agent.json" 2>&1 || true
done
