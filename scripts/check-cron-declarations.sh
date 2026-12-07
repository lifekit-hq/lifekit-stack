#!/usr/bin/env bash
# check-cron-declarations.sh - does every cron job the repo declares match what
# runs live? (issues 678, 842)
#
# Cron rows live in the gateway's store, not in git. scripts/cron/manifest.yaml
# declares them, and scripts/cron/reconcile.py compares them: this runs its
# --check, which writes nothing, prints one table line per declared row and per
# store-wide rule finding (an enabled row announcing on an unsupported channel
# such as "last", a Kit row off the cron model), and exits non-zero on any
# drift or when the check could not run. deploy.sh runs it on every deploy and
# fails the deploy on a non-zero exit, so a declared job that is missing,
# paused, on another agent, carrying another prompt or routed to an unsupported
# channel is a red deploy, not prose in the runbook.
#
# The fix for a drift line is `python3 scripts/cron/reconcile.py apply` (as
# lifekit, from /srv/lifekit-stack), or a change to the manifest when the live
# row is the intended design (docs/runbook.md, "Cron declarations check").
#
# Usage: scripts/check-cron-declarations.sh [--list]
# --list checks nothing: it prints "<row name><TAB><declarer><TAB><agent>" for
# each declared row, the fleet publisher's list of declared rows
# (scripts/fleet-publisher/README.md, "Scheduled work").
# Exit codes: those of reconcile.py (0 ok, 1 drift, 2 usage or a bad manifest,
# 3 the check could not run).
set -uo pipefail

here="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"

case "${1:-}" in
  --list) exec python3 "$here/cron/reconcile.py" --list ;;
  "") ;;
  *) echo "usage: $(basename "$0") [--list]" >&2; exit 2 ;;
esac

python3 "$here/cron/reconcile.py" --check
rc=$?
if [ "$rc" -ne 0 ]; then
  echo "cron declarations do not match live (exit $rc); run python3 scripts/cron/reconcile.py apply, or change scripts/cron/manifest.yaml (docs/runbook.md, \"Cron declarations check\")" >&2
fi
exit "$rc"
