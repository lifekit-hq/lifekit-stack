#!/usr/bin/env bash
# ensure-learnclaw.sh - install learnclaw's contract (defaults/agents/learnclaw/
# workspace: AGENTS.md, SOUL.md, IDENTITY.md, skills/README.md) into the
# learnclaw workspace. Its skills (learning-record, leetcode-daily and
# LearnHarness's upstream learnharness) are declared in
# scripts/skills/manifest.yaml and installed by scripts/ensure-skills.sh, whose
# check also reports the agent's allowlist (docs/runbook.md, "Skill
# declarations check").
#
# learnclaw owns the learning loop: it reads and appends the artefact record on
# the vault's learning page through the skill, and nothing else writes there
# (docs/runbook.md, "learnclaw (the learning loop)"). Its persona changes only
# through this repo, so the deploy overwrites the live contract files with the
# git ones; edit them here, never under /srv/openclaw. The agent entry and its
# allowlist (agents.entries.learnclaw) are host state; creating the agent is an
# operator step.
#
# The deploy runs it (deploy-openclaw.sh, post-up phase), so a merge that changes
# the contract or this script installs it. By hand, on the VPS host as lifekit,
# from the repo checkout:
#   /srv/lifekit-stack/scripts/ensure-learnclaw.sh
#
# Re-running converges (every file is overwritten in place). A host with no
# learnclaw workspace (the agent not created yet, or retired) skips with a note
# rather than failing the deploy.
#
# Env overrides:
#   OPENCLAW_CONFIG_DIR     host path of the gateway state dir
#                           (default: /srv/openclaw/config, as in compose)
set -euo pipefail

AGENT=learnclaw
repo_root="$(cd "$(dirname "$0")/.." && pwd)"
contract_src="${repo_root}/defaults/agents/${AGENT}/workspace"
workspace="${OPENCLAW_CONFIG_DIR:-/srv/openclaw/config}/agents/${AGENT}/workspace"

if [ ! -d "$workspace" ]; then
  echo "no workspace for agent '$AGENT' at $workspace; contract not installed"
  exit 0
fi

for f in AGENTS.md SOUL.md IDENTITY.md skills/README.md; do
  install -D -m 0644 "$contract_src/$f" "$workspace/$f"
done
echo "contract installed -> $workspace"

# The place learnharness-sync copies the LearnHarness record to, inside the
# workspace: learnclaw-morning has only the read tool, which reaches the
# workspace and not ~/.life-state (#611). Created here so the sync unit's
# sandbox has a path to write; the unit fills it.
install -d -m 0750 "$workspace/learnharness-mirror"

# The shared "Development-class problems" block rides in SOUL.md between its
# markers; the copy above just replaced that file, so put the block back.
"${repo_root}/scripts/ensure-dev-problem-block.sh" "$AGENT"

# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/lib/install-stamp.sh" learnclaw
