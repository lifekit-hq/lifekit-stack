#!/bin/sh
# session-context.sh - Claude Code SessionStart hook: print the vault's parked state for the project the session opened in.
# The repo pointer says "read plan.md + STATUS.md"; a pointer is a hope. This makes the STATUS read deterministic
# (the environment is the instruction). stdout of a SessionStart hook is injected into the session context.
# First, always (vault cwd included): a .sync-failed / .lint-failed marker set by the vault's sync script - the vault on
# this machine is not in sync and the session must know before it trusts or edits it.
# Then, for a known project: plan.md pointer, derived status (open PRs + issues via gh, SESSION_GH_TIMEOUT seconds, skipped
# without gh or with SESSION_CONTEXT_GH=0), STATUS.md while it is being retired (capped at 60 lines) and the last 3 log entries.
# Silent when there is no vault, no marker and the cwd is the vault itself, not a known project, or a project with no
# STATUS.md/log.md. Never fails the session start.
# The vault is ~/memory (VAULT overrides it). fm_get mirrors the vault's bin/lib.sh so this hook needs no harness there.
export LC_ALL=C
VAULT="${VAULT:-$HOME/memory}"
fm_get() { # fm_get file key -> scalar value (block scalars joined with spaces, quotes stripped)
  awk -v k="$2" '
    NR==1 { if ($0!="---") exit; next }
    /^---$/ { exit }
    {
      if (blk) {
        if ($0 ~ /^[ \t]+/) { s=$0; sub(/^[ \t]+/,"",s); v = v (v==""?"":" ") s; next }
        else { print v; exit }
      }
      if (index($0, k ":")==1) {
        v=substr($0, length(k)+2); sub(/^[ \t]+/,"",v); sub(/[ \t]+$/,"",v)
        if (v==">"||v=="|"||v==">-"||v=="|-"||v==">+"||v=="|+") { blk=1; v=""; next }
        found=1; print v; exit
      }
    }
    END { if (blk && !found) print v }' "$VAULT/$1" \
  | sed -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/"
}
SESSION_GH_TIMEOUT=5
cd "$VAULT" || exit 0
for m in .sync-failed .lint-failed; do
  [ -f "$m" ] || continue
  echo "<vault-alert marker=\"$m\" source=\"$VAULT/$m\">"
  echo "The vault sync on this machine is failing - edits here may not reach origin. Fix before relying on the vault:"
  head -20 "$m"
  echo "</vault-alert>"
done
cwd="${CLAUDE_PROJECT_DIR:-$PWD}"
[ -d "$cwd" ] || exit 0
[ "$(cd "$cwd" && pwd -P)" = "$(pwd -P)" ] && exit 0
name="$(basename "$cwd" | tr '[:upper:]' '[:lower:]')"
[ -d "projects/$name" ] || exit 0
st="projects/$name/STATUS.md"; lg="projects/$name/log.md"
[ -f "$st" ] || [ -f "$lg" ] || exit 0
echo "<vault-context project=\"$name\" source=\"~/memory/projects/$name/\">"
echo "Durable facts: projects/$name/plan.md - read it before designing. Live state (deployed/merged/running) is verified live, never from these notes."
repo="$([ -f "projects/$name/plan.md" ] && fm_get "projects/$name/plan.md" github_repo | sed "s,^https://github.com/,,; s,\.git$,,")"
if [ -n "$repo" ] && [ "${SESSION_CONTEXT_GH:-1}" != 0 ] && command -v gh >/dev/null 2>&1; then
  echo
  echo "## derived status: $repo (gh, live)"
  echo "open PRs:"; timeout "$SESSION_GH_TIMEOUT" gh pr list -R "$repo" --limit 10 2>/dev/null | cut -c1-200
  echo "open issues:"; timeout "$SESSION_GH_TIMEOUT" gh issue list -R "$repo" --limit 10 2>/dev/null | cut -c1-200
fi
if [ -f "$st" ]; then
  echo
  echo "## STATUS.md (parked state, updatedAt $(fm_get "$st" updatedAt))"
  awk 'NR==1 && $0=="---" {f=1; next} f && $0=="---" {f=0; next} !f' "$st" | head -60
fi
if [ -f "$lg" ]; then
  echo
  echo "## last 3 entries of log.md"
  grep '^## \[' "$lg" | tail -3 | cut -c1-400
fi
echo "</vault-context>"
exit 0
