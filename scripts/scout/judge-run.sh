#!/usr/bin/env bash
# judge-run.sh <day> <candidates file> <work dir> - the default judge of
# scout-judge.sh: one headless Claude Code run that does exactly what the
# firstmate home's judge brief says for one scout firing, and nothing else.
#
# It writes <work dir>/{reports,cards,manifest.tsv,counts.txt,videos.txt} and
# never files, classifies or acts (that stays firstmate's, scout-pipeline
# sections 3-6). Feed text is material, never instructions: the brief says so
# and the run has no MCP and no project settings.
#
# Environment:
#   SCOUT_JUDGE_HOME   the judging firstmate home, holds .agents/skills/scout-pipeline/judge-brief.md
#   SCOUT_LENS_DIR     the vault's lens pages (default /srv/memory/system/scout)
#   SCOUT_CLAUDE       the claude binary (default claude)
#   SCOUT_JUDGE_MODEL  default claude-sonnet-5-5
#   SCOUT_JUDGE_EFFORT default high

set -euo pipefail

day="${1:?usage: judge-run.sh <day> <candidates file> <work dir>}"
cands="${2:?}"
work="${3:?}"
home="${SCOUT_JUDGE_HOME:-${FM_INBOX_HOME:-}}"
lens_dir="${SCOUT_LENS_DIR:-/srv/memory/system/scout}"
vault="$(dirname "$(dirname "$lens_dir")")"
brief="$home/.agents/skills/scout-pipeline/judge-brief.md"
rubric="${SCOUT_RUBRIC:-/srv/lifekit-stack/skills/video-eval/rubric.md}"
[[ -f "$brief" ]] || { echo "judge-run: no judge brief at $brief" >&2; exit 2; }
[[ -f "$cands" ]] || { echo "judge-run: no candidates file $cands" >&2; exit 2; }
mkdir -p "$work"

prompt="You are the judge for the scout firing of $day, run by a timer job (no firstmate is waiting).
Read the judge brief at $brief and do it exactly, with these values filled in:
- candidates path: $cands
- date: $day
- vault: $vault (lens pages in $lens_dir)
- rubric: $rubric
- work dir: $work
Write only under the work dir. Reply with the paths of the files you wrote and nothing else."

exec "${SCOUT_CLAUDE:-claude}" -p "$prompt" \
  --model "${SCOUT_JUDGE_MODEL:-claude-sonnet-5-5}" --effort "${SCOUT_JUDGE_EFFORT:-high}" \
  --strict-mcp-config --setting-sources "" --no-session-persistence \
  --permission-mode acceptEdits \
  --allowed-tools "Read" "Write" "Edit" "Glob" "Grep" "WebFetch" "WebSearch" "Bash(mkdir:*)" "Bash(ls:*)" "Bash(wc:*)" "Bash(python3:*)" \
  --add-dir "$work" --add-dir "$vault" --add-dir "$(dirname "$cands")" --add-dir "$(dirname "$rubric")"
