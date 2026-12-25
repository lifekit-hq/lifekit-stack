#!/bin/sh
# Runs INSIDE a throwaway gateway container (see run.sh) for one agent, $CANARY_AGENT:
# applies the patch run.sh wrote (the shipped entry, the claude-cli runtime and the
# stub connector), starts the mock model API and drives one real
# `openclaw agent --local` turn. The container has no network, no secrets and no live
# state; /canary is scripts/reader-canary (the mock model, the claude shim and the stub
# connector), /calcanary this directory, /out the agent's evidence.
set -eu
export PATH="/tmp/canary-bin:$PATH" MOCK_LOG=/out/mock.log CANARY_ARGV_LOG=/out/argv.log \
  MOCK_PORT=18080
mkdir -p /tmp/canary-bin
cp /canary/claude /tmp/canary-bin/claude

MOCK_TOOL_CALLS="$(python3 - "$CANARY_AGENT" <<'PY'
import json, sys
cases = json.load(open("/calcanary/cases.json"))[sys.argv[1]]
print(json.dumps([[c["tool"], c["input"]] for c in cases]))
PY
)"
export MOCK_TOOL_CALLS
python3 /canary/mock_anthropic.py "$MOCK_PORT" &

openclaw config patch --stdin < /out/patch.json > /out/patch.out 2>&1
openclaw config get "agents.entries.$CANARY_AGENT" > /out/entry.json 2>&1 || true
timeout 280 openclaw agent --local --agent "$CANARY_AGENT" \
  -m "Calendar deny canary: make the calls you are told to make." --json \
  > /out/agent.json 2> /out/agent.err || true
