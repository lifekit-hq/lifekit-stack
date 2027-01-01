#!/usr/bin/env bash
# Trial of OpenClaw's plugin approval for the mail gate, on a scratch gateway that is
# never the live one: a throwaway container from the gateway image, no network, no
# secrets, the real claude binary on a mock model API, a stub Workspace MCP server and
# a mock Telegram Bot API, so no mail leaves and no chat is reached.
#
#   scripts/mail-gate-approval-trial/run.sh <deny|timeout|allow|allow-two> [image]
# Output goes to $TRIAL_OUT (default: a temp dir): telegram.log (what the owner's chat received), mcp-calls*.log (what reached the stub connector, while the approval waited and at the end) and mock.log (what the model was told each call returned).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
trial="${1:?scenario: deny|timeout|allow|allow-two}"
image="${2:-lifekit-openclaw:local}"
out="${TRIAL_OUT:-$(mktemp -d)}"
mkdir -p "$out"
chmod 777 "$out"
grep -q OPENCLAW_STARTUPZ_PROBE "$repo/scripts/lib/openclaw-gateway.sh" || { echo "no startup probe" >&2; exit 1; }
# shellcheck disable=SC1091
source "$repo/scripts/lib/openclaw-gateway.sh"
cp "$repo/scripts/agent-canary/global-tools.json" "$out/global-tools.json"
python3 "$repo/scripts/agent-canary/plan.py" kit "$repo/defaults/agents/kit/agent.json" "$out/global-tools.json" "$out/plan.json"
extra=()
[ "$trial" != timeout ] || extra=(-e TRIAL_TIMEOUT_MS=15_000)
docker run --rm --network none --memory 3g \
  --tmpfs /home/node/.openclaw:exec,uid=1000,gid=1000,mode=755 \
  --tmpfs /home/node/.claude:uid=1000,gid=1000,mode=755 \
  -e TRIAL="$trial" -e "OPENCLAW_STARTUPZ_PROBE=${OPENCLAW_STARTUPZ_PROBE}" "${extra[@]}" \
  -v "$repo/scripts/agent-canary:/canary:ro" -v "$here:/trial:ro" \
  -v "$repo/compose/openclaw-gateway/plugins/mail-gate:/plugin:ro" \
  -v "$out:/out" --entrypoint sh "$image" /trial/container-run.sh
echo "$out"
