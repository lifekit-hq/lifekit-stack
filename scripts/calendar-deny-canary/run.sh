#!/usr/bin/env bash
# The calendar deny canary: is the calendar writer (google-workspace__manage_event)
# refused to every gateway agent but Kit on a managed claude-cli turn?
#
# One real gateway turn per agent (`openclaw agent --local --agent <id>`), each in its
# own throwaway container from the gateway image, run as scripts/reader-canary/run.sh
# runs the reader's: the real claude binary against the reader canary's mock model API,
# which answers with the agent's calls in cases.json, and its stub Workspace connector,
# which records every call that reaches it. The entry applied is the agent's shipped
# tools file plus the workspace and model of its row in scripts/agents/manifest.yaml.
# The containers have no network, no secrets and no live state. verdict.py then reads
# back, per agent and call, whether it was refused or ran and whether it reached the stub.
#
#   scripts/calendar-deny-canary/run.sh [image]     (default: lifekit-openclaw:local)
# Exit 0 when every call went the way cases.json says; 77 when docker or the image is
# missing (a skip, not a pass); 2 on bad usage; 1 otherwise.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
image="${1:-lifekit-openclaw:local}"
if ! command -v docker >/dev/null 2>&1 || ! docker image inspect "$image" >/dev/null 2>&1; then
  echo "canary: docker or image '$image' not available" >&2
  exit 77
fi
# CANARY_AGENTS="<id> ..." runs only those agents (default: every agent in cases.json).
agents="${CANARY_AGENTS:-$(python3 -c 'import json, sys; print(" ".join(json.load(open(sys.argv[1]))))' "$here/cases.json")}"
# CANARY_AGENT_JSON=<file> swaps the tools file of the one agent CANARY_AGENTS names (a
# negative control: an entry without the deny must make this canary fail).
if [ -n "${CANARY_AGENT_JSON:-}" ] && [ "$(wc -w <<<"$agents")" -ne 1 ]; then
  echo "canary: CANARY_AGENT_JSON needs CANARY_AGENTS to name exactly one agent" >&2
  exit 2
fi
# CANARY_OUT=<dir> keeps the evidence (one directory per agent) there instead of a temp dir.
if [ -n "${CANARY_OUT:-}" ]; then
  out="$CANARY_OUT"
  mkdir -p "$out"
else
  out="$(mktemp -d)"
  trap 'rm -rf "$out"' EXIT
fi
rows="$(python3 "$repo/scripts/agents/reconcile.py" --list)"
for agent in $agents; do
  row="$(awk -F'\t' -v a="$agent" '$1 == a' <<<"$rows")"
  if [ -z "$row" ]; then
    echo "canary: $agent has no row in scripts/agents/manifest.yaml" >&2
    exit 2
  fi
  IFS=$'\t' read -r _ workspace model tools _ <<<"$row"
  mkdir -p "$out/$agent"
  chmod 777 "$out/$agent"
  # The entry under test, plus only what the sandbox needs: the model's runtime and the
  # stub in place of the Workspace connector.
  python3 - "$agent" "${CANARY_AGENT_JSON:-$repo/$tools}" "$workspace" "$model" >"$out/$agent/patch.json" <<'PY'
import json, sys
agent, tools, workspace, model = sys.argv[1:5]
patch = json.load(open(tools))
entry = patch["agents"]["entries"][agent]
entry.setdefault("workspace", workspace)
entry.setdefault("model", model)
patch["agents"]["defaults"] = {"models": {model: {"agentRuntime": {"id": "claude-cli"}}}}
patch["mcp"] = {"servers": {"google-workspace": {"command": "python3", "args": ["/canary/stub_workspace_mcp.py"]}}}
print(json.dumps(patch))
PY
  docker run --rm --network none --memory 3g \
    --tmpfs /home/node/.openclaw:exec,uid=1000,gid=1000,mode=755 \
    --tmpfs /home/node/.claude:uid=1000,gid=1000,mode=755 \
    -v "$repo/scripts/reader-canary:/canary:ro" -v "$here:/calcanary:ro" \
    -v "$out/$agent:/out" -e CANARY_AGENT="$agent" \
    --entrypoint sh "$image" /calcanary/container-run.sh \
    || { echo "canary: container run for $agent failed" >&2; exit 1; }
done
# shellcheck disable=SC2086  # one argument per agent id
python3 "$here/verdict.py" "$out" "$here/cases.json" $agents
