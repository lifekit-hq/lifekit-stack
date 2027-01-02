#!/usr/bin/env bash
# ensure-agent-guidance.sh - install the shared persona blocks OpenClaw's own
# Agent Guidance plugin adds to every listed agent's prompt, and, with --check,
# prove the running gateway has the plugin enabled and loaded.
#
# The blocks every agent with a door reads: dev-problems, a2a-envelope and
# receipts (defaults/agents/shared/*.md). The plugin reads its files once at
# registration, so a changed file is followed by `openclaw plugins reload
# agent-guidance` in the running gateway. It is not a fail-closed gate: a file
# that fails to load leaves the agents without the blocks, which is why the
# deploy runs --check after the platform patch (docs/runbook.md, "Shared agent
# guidance").
#
# The copies are plain files in a folder of their own, mounted read-only into
# the gateway (compose/openclaw/docker-compose.yml): the plugin refuses links
# and wants a folder no agent can write. The two marker lines each source file
# carries for the persona blocks that remain in SOUL.md are not copied.
#
# platform.patch.json enables the plugin and lists the agents; the block in
# scripts/ensure-dev-problem-block.sh removes the same three blocks from each
# SOUL.md, so the text reaches a prompt once.
#
# By hand, on the VPS host as lifekit, from the repo checkout:
#   /srv/lifekit-stack/scripts/ensure-agent-guidance.sh [--check]
#
# Env: OPENCLAW_GUIDANCE_DIR (the folder; default /srv/openclaw/guidance),
#      OPENCLAW_CONFIG_DIR (default /srv/openclaw/config).
set -euo pipefail

here="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
repo_root="$(cd "${here}/.." && pwd)"
# shellcheck source=scripts/lib/gateway-plugin.sh
source "${here}/lib/gateway-plugin.sh"

plugin=agent-guidance
blocks=(dev-problems a2a-envelope receipts)
dest="${OPENCLAW_GUIDANCE_DIR:-/srv/openclaw/guidance}"
config_dir="${OPENCLAW_CONFIG_DIR:-/srv/openclaw/config}"

if [ "${1:-}" = "--check" ]; then
  gateway_plugin_check "$plugin" "agent guidance" "the shared persona blocks reach no agent's prompt"
  exit $?
fi

install -d -m 0755 "$dest"
changed=0
tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT
for b in "${blocks[@]}"; do
  grep -v '^<!-- lifekit:[a-z0-9-]*:\(begin\|end\) -->$' "${repo_root}/defaults/agents/shared/${b}.md" >"$tmp"
  [ -s "$tmp" ] || { echo "agent guidance: ${b}.md is empty" >&2; exit 1; }
  if ! cmp -s "$tmp" "${dest}/${b}.md"; then
    install -m 0644 "$tmp" "${dest}/.${b}.md.tmp"
    mv -f "${dest}/.${b}.md.tmp" "${dest}/${b}.md"
    echo "agent guidance: wrote ${dest}/${b}.md"
    changed=1
  fi
done

if [ "$changed" -eq 1 ]; then
  gateway="$(openclaw_gateway_id_lenient)" || exit 1
  if [ -z "$gateway" ]; then
    echo "no running openclaw-gateway container; it reads the files when it starts"
  else
    enabled="$(python3 - "${config_dir}/openclaw.json" "$plugin" <<'PY' 2>/dev/null || echo unknown
import json, sys
plugins = json.load(open(sys.argv[1])).get("plugins", {})
on = sys.argv[2] in plugins.get("allow", []) and plugins.get("entries", {}).get(sys.argv[2], {}).get("enabled")
print("yes" if on else "no")
PY
)"
    case "$enabled" in
      yes)
        docker exec "$gateway" openclaw plugins reload "$plugin"
        echo "reloaded $plugin in the running gateway"
        ;;
      *) echo "$plugin is not enabled in the live config yet; the platform patch enables it" ;;
    esac
  fi
fi
bash "${here}/lib/install-stamp.sh" agent-guidance
