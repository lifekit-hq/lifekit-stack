# shellcheck shell=bash
# scripts/lib/gateway-plugin.sh - install one of the repo's gateway plugins
# (compose/openclaw-gateway/plugins/<id>) into the gateway's global extensions
# directory, reload it in the running gateway when it changed, and, with
# --check, prove the running gateway has it enabled and loaded. The one copy of
# that logic, its reload (reload_gateway_plugin) included, which
# scripts/ensure-agent-guidance.sh also calls: each scripts/ensure-<id>.sh names its
# plugin and calls
#
#   ensure_gateway_plugin <id> <label> <off> <file>... -- [--check]
#
#   <label>    starts each line the install and the check print ("mail gate")
#   <off>      ends a failed check's line: what goes unguarded while the plugin
#              is not running ("Gmail sends are not held")
#   <file>...  the plugin files the gateway loads, never its tests
#
# Sourced, never executed, by scripts running under set -euo pipefail: a failed
# copy stops the install there.
#
# The deploy runs each ensure script before the platform patch (deploy-openclaw.sh,
# configure phase), so the restart that patch asks for on first enable finds the
# files, and a gate's with --check after it: a gate that is not loaded refuses
# nothing, so the deploy goes red when it is off.
#
# --check and an install that finds no running gateway exit. Every other install
# returns, and the ensure script then records the installed commit
# (lib/install-stamp.sh <id>, issue 689). The stamp call stays in each ensure
# script because the release gauge's tests read the component name from there
# (scripts/tests/test_release_gauge.py).
#
# The gateway loads a plugin only from files owned by its own uid or root and
# not group- or world-writable, so the files are installed 0644 by the deploy
# account (uid 1000, the gateway's node user). Re-running converges.
#
# Env overrides:
#   OPENCLAW_CONFIG_DIR     host path of the gateway state dir
#                           (default: /srv/openclaw/config, as in compose)

# The production gateway container, never a second labelled one (issue 716).
# shellcheck source=scripts/lib/openclaw-gateway.sh
source "$(dirname "${BASH_SOURCE[0]}")/openclaw-gateway.sh"

ensure_gateway_plugin() {
  local plugin="$1" label="$2" off="$3"
  shift 3
  local -a files=()
  while [ "$#" -gt 0 ] && [ "$1" != -- ]; do
    files+=("$1")
    shift
  done
  [ "$#" -eq 0 ] || shift
  local repo_root config_dir src dest
  repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  config_dir="${OPENCLAW_CONFIG_DIR:-/srv/openclaw/config}"
  src="${repo_root}/compose/openclaw-gateway/plugins/${plugin}"
  dest="${config_dir}/extensions/${plugin}"

  if [ "${1:-}" = "--check" ]; then
    gateway_plugin_check "$plugin" "$label" "$off"
    exit $?
  fi

  local f changed=0
  for f in "${files[@]}"; do
    if ! cmp -s "$src/$f" "$dest/$f"; then
      install -D -m 0644 "$src/$f" "$dest/$f"
      changed=1
    fi
  done
  chmod 0755 "$dest"
  if [ "$changed" -eq 0 ]; then
    echo "$label unchanged -> $dest"
    return 0
  fi
  echo "$label installed -> $dest"

  local rc=0
  reload_gateway_plugin "$plugin" "$config_dir" || rc=$?
  # No running gateway: it loads the plugin when it starts, and the install ends here.
  [ "$rc" -eq 3 ] && exit 0
  [ "$rc" -eq 0 ] || exit "$rc"
}

# reload_gateway_plugin <id> <config dir>: reload the plugin in the running gateway
# once the live config allows and enables it. Returns 0 when it is done or there is
# nothing to reload yet, 3 when no gateway runs, 1 when the gateway cannot be found.
reload_gateway_plugin() {
  local plugin="$1" config_dir="$2" gateway allowed
  gateway="$(openclaw_gateway_id_lenient)" || return 1
  if [ -z "$gateway" ]; then
    echo "no running openclaw-gateway container; it loads the plugin when it starts"
    return 3
  fi
  # Before platform.patch.json first allows the plugin there is nothing to
  # reload: the restart that patch asks for loads it.
  allowed="$(python3 - "${config_dir}/openclaw.json" "$plugin" <<'PY' 2>/dev/null || echo unknown
import json, sys
plugins = json.load(open(sys.argv[1])).get("plugins", {})
on = sys.argv[2] in plugins.get("allow", []) and plugins.get("entries", {}).get(sys.argv[2], {}).get("enabled")
print("yes" if on else "no")
PY
)"
  case "$allowed" in
    yes)
      docker exec "$gateway" openclaw plugins reload "$plugin" || return 1
      echo "reloaded $plugin in the running gateway"
      ;;
    no) echo "$plugin is not enabled in the live config yet; the platform patch enables it" ;;
    *)
      echo "could not read the live config; reloading $plugin anyway"
      docker exec "$gateway" openclaw plugins reload "$plugin" || return 1
      ;;
  esac
}

gateway_plugin_check() { # $1 = id, $2 = label, $3 = off
  local gateway listing check
  gateway="$(openclaw_gateway_id)" || return 1
  if [ -z "$gateway" ]; then
    echo "$2: no running openclaw-gateway container; not checked" >&2
    return 1
  fi
  if ! listing="$(docker exec "$gateway" openclaw plugins list --json 2>/dev/null)"; then
    echo "$2: the gateway's plugin list could not be read; not checked" >&2
    return 1
  fi
  # The listing goes on stdin: the live one is larger than one environment
  # variable or argument may be (about 150 KB with 88 plugins; Linux caps one at 128 KiB).
  check="$(cat <<'PY'
import json, sys
name, label, off = sys.argv[1:4]
try:
    plugins = json.load(sys.stdin).get("plugins", [])
except ValueError:
    sys.exit(f"{label}: the gateway's plugin list is not JSON; not checked")
row = next((p for p in plugins if p.get("id") == name), None)
if row is None:
    sys.exit(f"{label}: {name} is not installed in the gateway; {off}")
enabled, status, error = row.get("enabled"), row.get("status"), row.get("error")
if enabled is not True or status != "loaded" or error:
    sys.exit(f"{label}: {name} is enabled={enabled} status={status} error={error}; {off}")
print(f"{label}: {name} is enabled and loaded in the gateway")
PY
)"
  python3 -c "$check" "$1" "$2" "$3" <<<"$listing"
}
