#!/usr/bin/env bash
# The agent canary: does an agent's tool cap hold on a managed claude-cli turn?
#
# One real gateway turn (`openclaw agent --local --agent <id>`) in a throwaway
# container from the gateway image, with the real claude binary pointed at a mock
# model API that answers with the tool calls in agents/<id>/cases.json. The entry applied
# is the shipped defaults/agents/<id>/agent.json, the global tools block, and what
# its row in scripts/agents/manifest.yaml declares (model, exec allowlist and grants;
# plan.py lists exactly what is applied). The container has no network, no secrets
# and no live state. verdict.py then reads back, per call, whether it was refused or
# ran, and whether anything reached the stub connector or the filesystem.
#
#   scripts/agent-canary/run.sh [agent] [image]   (default: reader, lifekit-openclaw:local)
# Exit 0 when every call went the way cases.json says; 77 when docker or the image is
# missing (a skip, not a pass); 1 otherwise.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
agent="${1:-reader}"
image="${2:-lifekit-openclaw:local}"
cases="$here/agents/$agent/cases.json"
[ -f "$cases" ] || { echo "canary: no cases for agent '$agent' ($cases)" >&2; exit 1; }
# CANARY_AGENT_JSON=<file> swaps the entry under test (a negative control: an entry that
# is wider than the shipped one must make this canary fail).
agent_json="${CANARY_AGENT_JSON:-$repo/defaults/agents/$agent/agent.json}"
if ! command -v docker >/dev/null 2>&1 || ! docker image inspect "$image" >/dev/null 2>&1; then
  echo "canary: docker or image '$image' not available" >&2
  exit 77
fi
# CANARY_OUT=<dir> keeps the evidence (logs, the turn's output) there instead of a temp dir.
if [ -n "${CANARY_OUT:-}" ]; then
  out="$CANARY_OUT"
  mkdir -p "$out"
else
  out="$(mktemp -d)"
  trap 'rm -rf "$out"' EXIT
fi
chmod 777 "$out"
# The global tools block is host state, so the repo's copy mirrors it; on the box
# CANARY_GLOBAL_TOOLS=live proves the cap against the gateway's live one (a read only);
# reconcile.py --check fails a deploy when the live one differs from the copy.
global_tools="$here/global-tools.json"
if [ "${CANARY_GLOBAL_TOOLS:-}" = live ]; then
  docker exec openclaw-openclaw-gateway-1 openclaw config get tools --json \
    | python3 -c 'import json,sys; t=sys.stdin.read(); d=json.loads(t[t.find("{"):]); print(json.dumps({k: d[k] for k in ("profile","allow") if k in d}))' \
    > "$out/global-tools.json"
  global_tools="$out/global-tools.json"
fi
python3 "$here/plan.py" "$agent" "$agent_json" "$global_tools" "$out/plan.json"
docker run --rm --network none --memory 3g \
  --tmpfs /home/node/.openclaw:exec,uid=1000,gid=1000,mode=755 \
  --tmpfs /home/node/.claude:uid=1000,gid=1000,mode=755 \
  -e CANARY_AGENT="$agent" -v "$here:/canary:ro" \
  -v "$out:/out" --entrypoint sh "$image" /canary/container-run.sh \
  || { echo "canary: container run failed" >&2; exit 1; }
python3 "$here/verdict.py" "$agent" "$out" "$cases" "$out/plan.json"
