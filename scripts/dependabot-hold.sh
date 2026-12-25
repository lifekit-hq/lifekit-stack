#!/usr/bin/env bash
# Decide whether a Dependabot pull request may auto-merge here, before the shared rule
# (lifekit-hq/.github dependabot-auto-merge.yml) runs. Used by the Hold job of
# .github/workflows/dependabot-auto-merge.yml.
#
#   UPDATES_JSON  dependabot/fetch-metadata's updated-dependencies-json output
#   AUTO_MERGE    "true" once the auto-merge drill has run here (AGENTS.md Gotchas)
#   HOLD_FILE     held dependency names, one per line (default .github/dependabot-hold.txt)
#
# Prints two lines for $GITHUB_OUTPUT: held=<the held names this pull request updates, space
# separated> and auto-merge=<true only when AUTO_MERGE is true and nothing is held>. An empty
# update list cannot show that nothing is held, so it gives auto-merge=false.
set -euo pipefail

: "${UPDATES_JSON:?UPDATES_JSON is required}"
hold_file=${HOLD_FILE:-.github/dependabot-hold.txt}

hold=$({ grep -vE '^[[:space:]]*(#|$)' "$hold_file" || [[ $? == 1 ]]; } | jq -R . | jq -sc .)

# jq's exit status carries the reading: a malformed document must stop the run, not pass as
# nothing held.
reading=$(jq -r --argjson hold "$hold" '
  if type != "array" then error("updated-dependencies-json is not a list") else . end
  | [length, ([.[].dependencyName | select(. as $n | $hold | index($n))] | unique | join(" "))]
  | @tsv' <<<"$UPDATES_JSON")
count=${reading%%$'\t'*}
held=${reading#*$'\t'}

if [[ -n "$held" ]]; then
  echo "Held for a person: $held ($hold_file)" >&2
  merge=false
elif [[ "$count" == 0 ]]; then
  echo "No update could be read, so none is known to be free of a hold" >&2
  merge=false
else
  merge=${AUTO_MERGE:-false}
  [[ "$merge" == true ]] || merge=false
fi

echo "held=$held"
echo "auto-merge=$merge"
