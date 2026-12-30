#!/usr/bin/env bash
# ensure-dev-problem-block.sh - put the shared persona blocks into the SOUL.md
# of every OpenClaw agent workspace:
#   dev-problems  (defaults/agents/shared/dev-problems.md): file a development-class
#                 problem through devclaw intake and carry on, never telling the owner
#                 (docs/runbook.md, "Development-class problems: file and carry on").
#   a2a-envelope  (defaults/agents/shared/a2a-envelope.md): the one agent-to-agent
#                 envelope and the mandatory ack (docs/runbook.md, "Agent-to-agent
#                 envelope and ack").
#   receipts      (defaults/agents/shared/receipts.md): every owner ask or commitment
#                 gets an intake-store receipt in the same turn, never "saved for later"
#                 (docs/runbook.md, "Owner asks get a receipt in the same turn").
#   standing-intents (defaults/agents/shared/standing-intents.md): Kit and Ledger
#                 only (ids kit and finance, the agents that create standing
#                 intents): every intent gets an end date, past it the intent
#                 expires, renewing is one line (docs/runbook.md, "Standing
#                 intents carry an end date"). Where the markers are absent and
#                 the SOUL.md still holds the one-line rule this block grew from
#                 (LEGACY below), the block replaces that line in place.
#   reply-shape   (defaults/agents/shared/reply-shape.md): Kit only (id kit):
#                 every message has at most 10 lines, the card cap, and a
#                 scheduled run writes no text around its tool calls
#                 (docs/runbook.md, "Kit's chat replies keep the card shape").
#                 It replaces in place the budget line of Kit's "Answer shape"
#                 section (LEGACY below), which it extends; SOUL.md stays under
#                 the persona layer check's size cap that way.
#   reply-format  (defaults/agents/shared/reply-format.md): Kit only (id kit):
#                 bullets are the default answer shape. It replaces in place the
#                 format line of the same section (LEGACY below).
#
# One source per block: the text lives only in its shared file. The script
# finds every workspace under <config>/agents/*/workspace and replaces each
# block between its two marker lines in that workspace's SOUL.md, or appends it
# when the markers are absent. Nothing else in the file is touched, so the
# per-agent persona and Ledger's own notes stay as they are. (Ledger's AGENTS.md
# is composed from finance-sentry and byte-compared by ledger-persona.py; its
# SOUL.md is host state, so the block goes there.)
#
# An agent that can reach no door gets no block and is not checked: its
# defaults/agents/<id>/agent.json denies the devclaw intake tool and ships
# tools.agentToAgent.send []. Every block asks for one of those doors, and such
# an agent (the reader) has a parseable-reply contract and a
# SOUL.md its own ensure script rewrites from git. An agent with no definition
# there, Ledger included, gets the blocks.
#
# Run on the VPS host as lifekit, from the repo checkout:
#   /srv/lifekit-stack/scripts/ensure-dev-problem-block.sh [--check|--dry-run] [agent-id ...]
# With no ids it covers every workspace found, so an agent defined later gets
# the blocks on the next run. --check writes nothing and exits 1 when any
# workspace lacks a block, holds a different text between its markers, has no
# SOUL.md or has a marker problem; each such block is named on stdout.
# The deploy runs it for every workspace and then runs --check
# (deploy-openclaw.sh, post-up phase); either failing fails the deploy.
# scripts/ensure-agents.sh also runs it for an agent whose SOUL.md it rewrites
# from git (learnclaw; the reader has no door and gets no block).
#
# Re-running converges. A workspace with no SOUL.md, or whose SOUL.md has a
# lone or reversed marker, is left untouched and reported, and the exit code
# is 1 once the other workspaces are done.
#
# Env overrides:
#   OPENCLAW_CONFIG_DIR     host path of the gateway state dir
#                           (default: /srv/openclaw/config, as in compose)
#   DEV_PROBLEM_BLOCK_FILE  the dev-problems block to install (default: the shared file)
#   A2A_BLOCK_FILE          the a2a-envelope block to install (default: the shared file)
#   RECEIPTS_BLOCK_FILE     the receipts block to install (default: the shared file)
#   STANDING_INTENTS_BLOCK_FILE  the standing-intents block (default: the shared file)
#   REPLY_SHAPE_BLOCK_FILE  the reply-shape block (default: the shared file)
#   REPLY_FORMAT_BLOCK_FILE the reply-format block (default: the shared file)
#   AGENT_DEFS_DIR          the agent definitions (default: the repo's defaults/agents)
#   DRY_RUN=1               same as --dry-run: report what would change, write nothing
set -euo pipefail

repo_root="$(cd "$(dirname "$0")/.." && pwd)"
config_dir="${OPENCLAW_CONFIG_DIR:-/srv/openclaw/config}"
defs_dir="${AGENT_DEFS_DIR:-${repo_root}/defaults/agents}"
mode=""
[ -z "${DRY_RUN:-}" ] || mode=dry

agents=()
for arg in "$@"; do
  case "$arg" in
    --check) mode=check ;;
    --dry-run) [ "$mode" = check ] || mode=dry ;;
    -*) echo "unknown option: $arg" >&2; exit 2 ;;
    *) agents+=("$arg") ;;
  esac
done

# label|marker name|block file|agent ids (space-separated; empty = every agent
# with a door); the markers are <!-- lifekit:NAME:begin|end -->.
blocks=(
  "dev-problem|dev-problems|${DEV_PROBLEM_BLOCK_FILE:-${repo_root}/defaults/agents/shared/dev-problems.md}|"
  "a2a-envelope|a2a-envelope|${A2A_BLOCK_FILE:-${repo_root}/defaults/agents/shared/a2a-envelope.md}|"
  "receipts|receipts|${RECEIPTS_BLOCK_FILE:-${repo_root}/defaults/agents/shared/receipts.md}|"
  "standing-intents|standing-intents|${STANDING_INTENTS_BLOCK_FILE:-${repo_root}/defaults/agents/shared/standing-intents.md}|kit finance"
  "reply-shape|reply-shape|${REPLY_SHAPE_BLOCK_FILE:-${repo_root}/defaults/agents/shared/reply-shape.md}|kit"
  "reply-format|reply-format|${REPLY_FORMAT_BLOCK_FILE:-${repo_root}/defaults/agents/shared/reply-format.md}|kit"
)
for spec in "${blocks[@]}"; do
  file="${spec%|*}"
  file="${file##*|}"
  [ -f "$file" ] || { echo "no block file at $file" >&2; exit 1; }
done

# The block specs (label|name|file) that apply to agent $1.
blocks_for() {
  local spec only
  for spec in "${blocks[@]}"; do
    only="${spec##*|}"
    if [ -z "$only" ] || [[ " $only " == *" $1 "* ]]; then
      printf '%s\n' "${spec%|*}"
    fi
  done
}

if [ "${#agents[@]}" -eq 0 ]; then
  for ws in "$config_dir"/agents/*/workspace; do
    [ -d "$ws" ] && agents+=("$(basename "$(dirname "$ws")")")
  done
fi
if [ "${#agents[@]}" -eq 0 ]; then
  echo "no agent workspace under ${config_dir}/agents" >&2
  exit 1
fi

# stdout: the ids whose definition closes both doors, one per line.
doorless="$(python3 - "$defs_dir" "${agents[@]}" <<'PY'
import fnmatch, json, sys
from pathlib import Path

defs = Path(sys.argv[1])
for agent in sys.argv[2:]:
    f = defs / agent / "agent.json"
    if not f.is_file():
        continue
    entry = json.loads(f.read_text())["agents"]["entries"].get(agent) or {}
    tools = entry.get("tools") or {}
    sends = (tools.get("agentToAgent") or {}).get("send")
    intake = any(fnmatch.fnmatchcase("devclaw__file_intake", p) for p in tools.get("deny") or [])
    if sends == [] and intake:
        print(agent)
PY
)"

# stdout: one "<label> <verb>" line per block, verb = installed | updated |
# unchanged | would-install | would-update (dry run) | missing | differs
# (check). All blocks are checked before anything is written, so a lone or
# reversed marker for any of them (exit 3) leaves the whole file untouched.
splice() { # $1 = SOUL.md path, $2... = block specs
  python3 - "$1" "$mode" "${@:2}" <<'PY'
import os, sys, tempfile

# The one-line rule a block grew from: replaced in place by the block when the
# markers are absent, so the agent never holds both texts.
LEGACY = {
    "standing-intents": 'A "when X comes up, remind me" ask is a standing intent, not a note:'
    " create it with the `intent` tool (trigger, what to say, expiry). A clock-time"
    " reminder is a scheduled task instead.",
    "reply-shape": "2. Budget: ≤75 words for a reply. A scheduled digest or brief follows its"
    ' own prompt. Go longer only when the owner asks ("detail", "deep dive", "why").',
    "reply-format": "6. Format: bold the answer line at most; bullets only for 3+ parallel"
    " items; no headers or tables in chat.",
}
path, mode = sys.argv[1], sys.argv[2]
dry = bool(mode)
text = open(path, encoding="utf-8").read()
WOULD = {
    "dry": {"installed": "would-install", "updated": "would-update"},
    "check": {"installed": "missing", "updated": "differs"},
}.get(mode)
new, out = text, []
for spec in sys.argv[3:]:
    label, name, block_path = spec.split("|", 2)
    BEGIN, END = f"<!-- lifekit:{name}:begin -->", f"<!-- lifekit:{name}:end -->"
    block = open(block_path, encoding="utf-8").read().strip("\n")
    b, e = new.find(BEGIN), new.find(END)
    if (b < 0) != (e < 0) or new.count(BEGIN) > 1 or new.count(END) > 1 or (b >= 0 and e < b):
        print(f"lone, repeated or reversed {name} marker", file=sys.stderr)
        sys.exit(3)
    legacy = LEGACY.get(name)
    lines = new.split("\n")
    if b >= 0:
        after = new[:b] + block + new[e + len(END):]
        verb = "updated"
    elif legacy and lines.count(legacy) == 1:
        lines[lines.index(legacy)] = block
        after = "\n".join(lines)
        verb = "installed"
    else:
        after = new.rstrip("\n") + ("\n\n" if new.strip() else "") + block + "\n"
        verb = "installed"
    if after == new:
        out.append(f"{label} unchanged")
    else:
        out.append(f"{label} " + (WOULD[verb] if dry else verb))
    new = after
if new != text and not dry:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".soul-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(new)
    os.chmod(tmp, os.stat(path).st_mode & 0o7777)
    os.replace(tmp, path)
print("\n".join(out))
PY
}

rc=0
drift=0
for agent in "${agents[@]}"; do
  if grep -qxF -- "$agent" <<<"$doorless"; then
    echo "agent '$agent': no door reachable (devclaw intake denied, agentToAgent.send []); no shared block"
    continue
  fi
  soul="${config_dir}/agents/${agent}/workspace/SOUL.md"
  if [ ! -f "$soul" ]; then
    echo "agent '$agent': no SOUL.md at $soul; block not installed" >&2
    rc=1
    continue
  fi
  mapfile -t specs < <(blocks_for "$agent")
  if verbs="$(splice "$soul" "${specs[@]}")"; then
    while IFS= read -r line; do
      echo "agent '$agent': ${line% *} block ${line##* } -> $soul"
      case "${line##* }" in missing | differs) drift=1 ;; esac
    done <<<"$verbs"
  else
    echo "agent '$agent': $soul left untouched (block marker problem above)" >&2
    rc=1
  fi
done
if [ "$drift" -eq 1 ]; then
  echo "check failed: a shared persona block is missing or differs; run $(basename "$0") without --check" >&2
  rc=1
fi
# Record the installed commit (issue 689; the release gauge reads it) after a full
# written run (no agent subset, not --check or --dry-run) that passed.
if [ "$rc" = 0 ] && [ -z "$mode" ] && [ "$#" -eq 0 ]; then
  bash "$(dirname "${BASH_SOURCE[0]}")/lib/install-stamp.sh" dev-problem-block
fi
exit "$rc"
