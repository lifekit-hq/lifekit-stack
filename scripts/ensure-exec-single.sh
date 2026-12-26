#!/usr/bin/env bash
# ensure-exec-single.sh - install the exec-single gateway plugin
# (compose/openclaw-gateway/plugins/exec-single) into the gateway's global
# extensions directory, reload it in the running gateway when it changed, and,
# with --check, prove the running gateway has it enabled and loaded.
#
# The plugin refuses, in a scheduled run of an agent with exec_grants, an exec
# line holding shell chaining or a redirect and lists the parts to send one per
# call (docs/runbook.md, "Exec single-command rule"). platform.patch.json allows
# and enables it; this script carries its files. A rule that is not loaded
# refuses nothing, so the deploy runs --check after the platform patch and goes
# red when it is off.
#
# The deploy runs it twice (deploy-openclaw.sh, configure phase): before the
# platform patch, so the restart that patch asks for on first enable finds the
# files, and with --check after it. By hand, on the VPS host as lifekit, from
# the repo checkout:
#   /srv/lifekit-stack/scripts/ensure-exec-single.sh [--check]
#
# The gateway loads a plugin only from files owned by its own uid or root and
# not group- or world-writable, so the files are installed 0644 by the deploy
# account (uid 1000, the gateway's node user). Re-running converges.
#
# Env overrides:
#   OPENCLAW_CONFIG_DIR     host path of the gateway state dir
#                           (default: /srv/openclaw/config, as in compose)
set -euo pipefail
# The production gateway container, never a second labelled one (issue 716).
# shellcheck source=scripts/lib/openclaw-gateway.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/openclaw-gateway.sh"

PLUGIN=exec-single
repo_root="$(cd "$(dirname "$0")/.." && pwd)"
config_dir="${OPENCLAW_CONFIG_DIR:-/srv/openclaw/config}"
src="${repo_root}/compose/openclaw-gateway/plugins/${PLUGIN}"
dest="${config_dir}/extensions/${PLUGIN}"

if [ "${1:-}" = "--check" ]; then
  GATEWAY="$(openclaw_gateway_id)" || exit 1
  if [ -z "$GATEWAY" ]; then
    echo "exec single-command rule: no running openclaw-gateway container; not checked" >&2
    exit 1
  fi
  if ! listing="$(docker exec "$GATEWAY" openclaw plugins list --json 2>/dev/null)"; then
    echo "exec single-command rule: the gateway's plugin list could not be read; not checked" >&2
    exit 1
  fi
  # The listing goes on stdin: the live one is larger than one environment
  # variable or argument may be (about 150 KB with 88 plugins; Linux caps one at 128 KiB).
  check="$(cat <<'PY'
import json, sys
name = sys.argv[1]
try:
    plugins = json.load(sys.stdin).get("plugins", [])
except ValueError:
    sys.exit("exec single-command rule: the gateway's plugin list is not JSON; not checked")
row = next((p for p in plugins if p.get("id") == name), None)
if row is None:
    sys.exit(f"exec single-command rule: {name} is not installed in the gateway; scheduled runs are not told to send one command per call")
enabled, status, error = row.get("enabled"), row.get("status"), row.get("error")
if enabled is not True or status != "loaded" or error:
    sys.exit(f"exec single-command rule: {name} is enabled={enabled} status={status} error={error}; scheduled runs are not told to send one command per call")
print(f"exec single-command rule: {name} is enabled and loaded in the gateway")
PY
)"
  python3 -c "$check" "$PLUGIN" <<<"$listing"
  exit $?
fi

changed=0
for f in index.js rule.js openclaw.plugin.json package.json; do
  if ! cmp -s "$src/$f" "$dest/$f"; then
    install -D -m 0644 "$src/$f" "$dest/$f"
    changed=1
  fi
done
chmod 0755 "$dest"
if [ "$changed" -eq 0 ]; then
  echo "exec single-command rule unchanged -> $dest"
  bash "$(dirname "${BASH_SOURCE[0]}")/lib/install-stamp.sh" exec-single
  exit 0
fi
echo "exec single-command rule installed -> $dest"

GATEWAY="$(openclaw_gateway_id_lenient)" || exit 1
if [ -z "$GATEWAY" ]; then
  echo "no running openclaw-gateway container; it loads the plugin when it starts"
  exit 0
fi
# Before platform.patch.json first allows the plugin there is nothing to
# reload: the restart that patch asks for loads it.
allowed="$(python3 - "${config_dir}/openclaw.json" "$PLUGIN" <<'PY' 2>/dev/null || echo unknown
import json, sys
plugins = json.load(open(sys.argv[1])).get("plugins", {})
on = sys.argv[2] in plugins.get("allow", []) and plugins.get("entries", {}).get(sys.argv[2], {}).get("enabled")
print("yes" if on else "no")
PY
)"
case "$allowed" in
  yes)
    docker exec "$GATEWAY" openclaw plugins reload "$PLUGIN"
    echo "reloaded $PLUGIN in the running gateway"
    ;;
  no) echo "$PLUGIN is not enabled in the live config yet; the platform patch enables it" ;;
  *)
    echo "could not read the live config; reloading $PLUGIN anyway"
    docker exec "$GATEWAY" openclaw plugins reload "$PLUGIN"
    ;;
esac

# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/lib/install-stamp.sh" exec-single
