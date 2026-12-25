#!/usr/bin/env bash
# scripts/release-gauge/deploy-install.sh [<deploy checkout>] - install every
# host component the deploy installs itself that is behind main or unstamped
# (issue 845), so a merge is an install.
#
# Which components: installed-behind.sh names every behind or unstamped
# component and its installer (INSTALLED_STEPS_FILE); the ones of kind `deploy`
# are those listed in deploy-installs.txt, whose installers need no root. They
# run in that file's order, each as `bash <checkout>/<installer>` with no
# arguments (its install mode), as the account running this (the deploy's
# lifekit), stdin closed, under a timeout. Each installer stamps its component
# itself (lib/install-stamp.sh) as its last step, only on success. A current
# component is not run: its installed copy already matches main.
#
# A failing installer stops that component only: its output is shown, the rest
# still run, and its stamp is left as it was, so the installed host components
# report that follows lists it with its command and the deploy ends in "needs
# host step" for it. An installer that exits 0 without stamping this checkout's
# HEAD (a skip: no gateway, no workspace, a refused cron update) did not
# install either, and is reported the same way. A component that needs root is
# never run here; that report lists it too.
#
# Exit 0 when every component it ran installed (or none was due), 1 when any
# installer did not complete (failed or skipped), 2 when the stamps could not
# be read (nothing is run).
# deploy.sh and deploy-openclaw.sh treat every exit as report-only.
#
# Env: LIFEKIT_INSTALLED_DIR (the stamps it checks; passed through to installed-behind.sh);
# DEPLOY_INSTALL_TIMEOUT (seconds per installer, default 600); the installers'
# own env (OPENCLAW_CONFIG_DIR, ENV_FILE) is passed through unchanged.
set -euo pipefail

repo="${1:-$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../.." && pwd)}"
order="$repo/scripts/release-gauge/deploy-installs.txt"
limit="${DEPLOY_INSTALL_TIMEOUT:-600}"
stamps="${LIFEKIT_INSTALLED_DIR:-/var/lib/lifekit/installed}"
head="$(git -c safe.directory="$repo" -C "$repo" rev-parse --verify --quiet 'HEAD^{commit}' || true)"

steps="$(mktemp)"
trap 'rm -f "$steps"' EXIT
status=0
LIFEKIT_STACK_DIR="$repo" INSTALLED_STEPS_FILE="$steps" \
  bash "$repo/scripts/release-gauge/installed-behind.sh" "$repo" > /dev/null || status=$?
case "$status" in
  0)
    echo "  every component the deploy installs is current with main"
    exit 0
    ;;
  1) ;;
  *)
    echo "deploy install: could not read the install stamps (output above); installed nothing" >&2
    exit 2
    ;;
esac

# component -> installer path, for the `deploy` steps (command `bash <repo>/<path>`).
declare -A due=()
while IFS=$'\t' read -r c cmd; do
  due["$c"]="${cmd#bash "$repo"/}"
done < <(python3 -c '
import json, sys
for step in json.load(open(sys.argv[1])):
    if step["kind"] == "deploy":
        print(step["component"] + "\t" + step["command"])
' "$steps")

if ((${#due[@]} == 0)); then
  echo "  every component the deploy installs is current with main (the rest are host steps, below)"
  exit 0
fi

failed=()
while read -r c _; do
  [[ -n "$c" && "$c" != \#* && -n "${due[$c]:-}" ]] || continue
  rel="${due[$c]}"
  echo "→ installing $c: bash $rel"
  set +e
  timeout "$limit" bash "$repo/$rel" < /dev/null 2>&1 | sed -u 's/^/    /'
  rc="${PIPESTATUS[0]}"
  set -e
  if [[ "$rc" == 0 && -n "$head" ]] && grep -q "\"commit\": \"$head\"" "$stamps/$c" 2> /dev/null; then
    echo "  ✓ $c installed"
  elif [[ "$rc" == 0 ]]; then
    printf '\033[1;33m  ✗ %s: its installer ran but did not stamp (skipped, see output above); not installed, it needs a host step\033[0m\n' "$c" >&2
    failed+=("$c")
  else
    [[ "$rc" != 124 ]] || echo "    (killed after ${limit}s)"
    printf '\033[1;33m  ✗ %s: its installer failed (exit %s, output above); not installed, it needs a host step\033[0m\n' "$c" "$rc" >&2
    failed+=("$c")
  fi
done < "$order"

if ((${#failed[@]})); then
  echo "deploy install: ${#failed[@]} installer(s) did not complete: ${failed[*]}" >&2
  exit 1
fi
