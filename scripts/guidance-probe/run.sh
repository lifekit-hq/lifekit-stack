#!/usr/bin/env bash
# The guidance probe: does every agent's prompt carry the shared blocks and the
# shared USER.md, on a turn and on a light-context cron row?
#
# A throwaway gateway container from the gateway image (no network, no secrets,
# no live state, and never the live gateway or an owner's chat) gets the repo's own
# install scripts' output: the shared blocks folder (scripts/ensure-agent-guidance.sh)
# and the shared USER.md (scripts/workspace-pointers), mounted where the compose
# file mounts them. container-run.sh then applies platform.patch.json's Agent
# Guidance entry and each shipped agent entry, and runs a claude-cli turn and a
# light-context cron row per agent against a mock model API. verdict.py reads, from
# that API's log, what each request carried.
#
#   scripts/guidance-probe/run.sh [image]   (default: lifekit-openclaw:local)
# Exit 0 when every agent shows what the plan says; 77 when docker or the image is
# missing (a skip, not a pass); 1 otherwise: the output names each block that missed
# and where. GUIDANCE_PROBE_OUT=<dir> keeps the evidence there.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
image="${1:-lifekit-openclaw:local}"
if ! command -v docker >/dev/null 2>&1 || ! docker image inspect "$image" >/dev/null 2>&1; then
  echo "guidance probe: docker or image '$image' not available" >&2
  exit 77
fi
work="$(mktemp -d)"
if [ -n "${GUIDANCE_PROBE_OUT:-}" ]; then
  out="$GUIDANCE_PROBE_OUT"
  mkdir -p "$out"
else
  out="$work/out"
  mkdir -p "$out"
fi
trap 'rm -rf "$work"' EXIT
chmod 777 "$out"
# shellcheck source=scripts/lib/openclaw-gateway.sh
source "$repo/scripts/lib/openclaw-gateway.sh"

mkdir -p "$work/vault/domains" "$work/installed" "$work/config"
printf -- '---\nname: profile\n---\n\n# Profile\n\nSHARED-USER-MARKER: the owner is a probe.\n' > "$work/vault/domains/profile.md"
# The install scripts, against scratch folders: no config file, so the guidance
# script reloads nothing, and no stamp outside the scratch folder.
LIFEKIT_INSTALLED_DIR="$work/installed" OPENCLAW_CONFIG_DIR="$work/config" \
  OPENCLAW_GUIDANCE_DIR="$work/guidance" DOCKER=false \
  bash "$repo/scripts/ensure-agent-guidance.sh" >"$out/install-guidance.txt" 2>&1
LIFEKIT_INSTALLED_DIR="$work/installed" LIFEKIT_AGENTS_DIR="$work/agents" LIFEKIT_LIFE_DIR="$work/vault" \
  OPENCLAW_SHARED_USER_DIR="$work/user" \
  bash "$repo/scripts/workspace-pointers/install-workspace-pointers.sh" >"$out/install-user.txt" 2>&1
python3 "$here/plan.py" "$out/plan.json"

docker run --rm --network none --memory 3g \
  --tmpfs /home/node/.openclaw:exec,uid=1000,gid=1000,mode=755 \
  --tmpfs /home/node/.claude:uid=1000,gid=1000,mode=755 \
  -e OPENCLAW_STARTUPZ_PROBE="$OPENCLAW_STARTUPZ_PROBE" \
  -v "$work/guidance:/home/node/agent-guidance:ro" -v "$work/user:/home/node/openclaw-user:ro" \
  -v "$repo/scripts/agent-canary:/canary:ro" -v "$here:/probe:ro" \
  -v "$out:/out" --entrypoint sh "$image" /probe/container-run.sh \
  || { echo "guidance probe: container run failed" >&2; exit 1; }
python3 "$here/verdict.py" "$out"
