#!/usr/bin/env bash
# check-agent-declarations.sh - is every agent the repo declares live as
# declared? (issues 842, 913)
#
# scripts/agents/manifest.yaml declares the agents (name, workspace, model,
# tools, enabled), and scripts/agents/reconcile.py compares them: this runs its
# --check, which writes nothing, prints one table line per declared agent and
# one for agent-to-agent, one for global-tools, and exits non-zero on any drift or when the check
# could not run. deploy-openclaw.sh runs it on every deploy and fails the deploy on a
# non-zero exit, so an agent entry that differs from its row or its
# defaults/agents/<id>/agent.json, a repo-owned workspace file that differs from
# git, a tool posture OpenClaw's policy check reports against scripts/agents/policy.jsonc,
# an exec allowlist that is not the declared one, or an agent-to-agent list
# that reaches the reader, or a live tools.allow that differs from the copy the
# agent canaries prove (scripts/agent-canary/global-tools.json), is a red deploy, not a line in a log.
#
# The fix for a workspace, exec allowlist or agent-to-agent line is
# `bash scripts/ensure-agents.sh` (as lifekit, from /srv/lifekit-stack); for a
# global-tools line, undo the live edit or refresh global-tools.json once the
# canaries pass on the new list (ensure-agents.sh does not touch it); for an
# entry line, the operator re-applies the agent's tools file; or a change to the
# manifest when live is the intended design (docs/runbook.md, "Agent
# declarations check").
#
# Usage: scripts/check-agent-declarations.sh [--list]
# --list checks nothing: it prints
# "<agent><TAB><workspace><TAB><model><TAB><tools><TAB><enabled>" per declared agent.
# Exit codes: those of reconcile.py (0 ok, 1 drift, 2 usage or a bad manifest,
# 3 the check could not run).
set -uo pipefail

here="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"

case "${1:-}" in
  --list) exec python3 "$here/agents/reconcile.py" --list ;;
  "") ;;
  *) echo "usage: $(basename "$0") [--list]" >&2; exit 2 ;;
esac

python3 "$here/agents/reconcile.py" --check
rc=$?
if [ "$rc" -ne 0 ]; then
  echo "agent declarations do not match live (exit $rc); run bash scripts/ensure-agents.sh, re-apply the agent's defaults/agents/<id>/agent.json, or change scripts/agents/manifest.yaml (docs/runbook.md, \"Agent declarations check\")" >&2
fi
exit "$rc"
