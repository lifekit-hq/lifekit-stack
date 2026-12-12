#!/usr/bin/env bash
# check-health-declarations.sh - does every copy of a health-page value still
# hold the value? (issue 1039)
#
# The vault health page declares the numeric targets, gym days and exercise
# names in one fenced block, scripts/health/manifest.yaml names the copies, and
# scripts/health/reconcile.py compares them: this runs its --check, which writes
# nothing, prints one line per copy (field names and the fixing command, never a
# value) and exits non-zero on any drift or when the check could not run.
# deploy.sh runs it on every deploy and fails the deploy on a non-zero exit.
# scripts/health/drift-alert.py runs the same check daily.
#
# Usage: scripts/check-health-declarations.sh
# Exit codes: those of reconcile.py (0 ok, 1 drift, 2 usage or a bad manifest,
# 3 the check could not run).
set -uo pipefail

here="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"

[[ $# -eq 0 ]] || { echo "usage: $(basename "$0")" >&2; exit 2; }

python3 "$here/health/reconcile.py" --check
rc=$?
if [ "$rc" -ne 0 ]; then
  echo "health declarations do not match live (exit $rc); run the fix printed above, or change the block on the vault health page (docs/runbook.md, \"Health declarations check\")" >&2
fi
exit "$rc"
