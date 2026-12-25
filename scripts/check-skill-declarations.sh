#!/usr/bin/env bash
# check-skill-declarations.sh - is every skill the repo declares installed as
# git has it, and seen by its agents as declared? (issues 842, 912)
#
# scripts/skills/manifest.yaml declares the skills (name, agent, source,
# enabled, files), and scripts/skills/reconcile.py compares them: this runs its
# --check, which writes nothing, prints one table line per declared skill and
# agent, and exits non-zero on any drift or when the check could not run.
# deploy-openclaw.sh runs it on every deploy and fails the deploy on a non-zero exit, so
# a skill whose files differ from git, that an agent does not load or see, or
# that misses a requirement is a red deploy, not a line in a log.
#
# The fix for a file drift line is `bash scripts/ensure-skills.sh` (as lifekit,
# from /srv/lifekit-stack); for an allowlist line, the operator patch the check
# prints; or a change to the manifest when live is the intended design
# (docs/runbook.md, "Skill declarations check").
#
# Usage: scripts/check-skill-declarations.sh [--list]
# --list checks nothing: it prints "<skill><TAB><agents><TAB><source><TAB><enabled>"
# for each declared skill.
# Exit codes: those of reconcile.py (0 ok, 1 drift, 2 usage or a bad manifest,
# 3 the check could not run).
set -uo pipefail

here="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"

case "${1:-}" in
  --list) exec python3 "$here/skills/reconcile.py" --list ;;
  "") ;;
  *) echo "usage: $(basename "$0") [--list]" >&2; exit 2 ;;
esac

python3 "$here/skills/reconcile.py" --check
rc=$?
if [ "$rc" -ne 0 ]; then
  echo "skill declarations do not match live (exit $rc); run bash scripts/ensure-skills.sh, apply the allowlist patch printed above, or change scripts/skills/manifest.yaml (docs/runbook.md, \"Skill declarations check\")" >&2
fi
exit "$rc"
