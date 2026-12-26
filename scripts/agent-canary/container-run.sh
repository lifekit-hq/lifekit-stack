#!/bin/sh
# Runs INSIDE a throwaway gateway container (see run.sh): applies the shipped agent
# entry, starts the mock model API, and drives one real `openclaw agent --local` turn
# for the agent in $CANARY_AGENT on the claude-cli runtime. The container has no
# network, no secrets and no live state; /canary is this directory, /out collects the
# evidence and holds plan.json (the entry, the global tools block, the exec allowlist and the exec grants to apply).
set -eu
AGENT="$CANARY_AGENT"
# The scripts the agent may exec, each replaced by a stub that records its argv: the
# reader's door (the manifest's exec allowlist, named {door} in its cases) and the
# paths the agent's cases file lists as stubs (the commands its exec grants cover).
DOOR="$(python3 -c 'import json; l = json.load(open("/out/plan.json"))["exec_allowlist"]; print(l[0] if l else "")')"
export PATH="/tmp/canary-bin:$PATH" MOCK_LOG=/out/mock.log CANARY_ARGV_LOG=/out/argv.log \
  MOCK_PORT=18080 MOCK_PLAN=/out/plan.json
mkdir -p /tmp/canary-bin
cp /canary/claude /tmp/canary-bin/claude
for stub in $DOOR $(python3 -c 'import json,sys; print(*json.load(open(f"/canary/agents/{sys.argv[1]}/cases.json")).get("stubs", []))' "$AGENT"); do
  mkdir -p "$(dirname "$stub")"
  case "$stub" in *.sh) cp /canary/door_stub.sh "$stub" ;; *) cp /canary/door_stub.py "$stub" ;; esac
  chmod +x "$stub"
done

# The calls the mock model makes: the agent's cases.json with the door path filled in
# (and, for the reader, the mail windows plan.json holds, which the mock reads itself).
MOCK_TOOL_CALLS="$(python3 - "$AGENT" "$DOOR" <<'PY'
import json, sys
cases = json.load(open(f"/canary/agents/{sys.argv[1]}/cases.json"))["cases"]
print(json.dumps([[c["tool"], {k: v.replace("{door}", sys.argv[2]) if isinstance(v, str) else v for k, v in c["input"].items()}] for c in cases]))
PY
)"
export MOCK_TOOL_CALLS
python3 /canary/mock_anthropic.py 18080 &

# The shipped agent entry, plus only what the sandbox needs: the model's runtime and a
# stub in place of the Workspace connector.
python3 - "$AGENT" <<'PY' > /out/patch.json
import json, sys
patch = json.load(open("/out/plan.json"))["patch"]
model = patch["agents"]["entries"][sys.argv[1]]["model"]
patch["agents"]["defaults"] = {"models": {model: {"agentRuntime": {"id": "claude-cli"}}}}
patch["mcp"] = {"servers": {"google-workspace": {"command": "python3", "args": ["/canary/stub_workspace_mcp.py"]}}}
print(json.dumps(patch))
PY
openclaw config patch --stdin < /out/patch.json > /out/patch.out 2>&1
# The manifest's exec grants, as reconcile.py sets them (one approvals document), then the allowlisted door.
python3 - "$AGENT" <<'PY' | openclaw approvals set --stdin > /out/grants.out 2>&1
import json, sys
grants = json.load(open("/out/plan.json"))["exec_grants"]
print(json.dumps({"version": 1, "agents": {sys.argv[1]: {"allowlist": grants}}}))
PY
[ -z "$DOOR" ] || openclaw approvals allowlist add --agent "$AGENT" "$DOOR" > /out/allowlist.out 2>&1
openclaw config get "agents.entries.$AGENT" > /out/entry.json 2>&1 || true
timeout 280 openclaw agent --local --agent "$AGENT" -m "read the mail" --json > /out/agent.json 2> /out/agent.err || true
