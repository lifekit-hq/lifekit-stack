#!/usr/bin/env bash
# deploy-project-changed.sh - decide whether a project's deploy workflow must
# deploy, on a GitHub-hosted runner (the VPS runner is only for the deploy
# itself). Run by .github/workflows/deploy-project.yml in a full-history
# checkout of main's tip; the diff ends at HEAD_SHA, the commit CI passed on.
#
# Environment: PROJECT (a key of deployed-projects.json "deploys"), WORKFLOW
# (the calling workflow's file name), HEAD_SHA, MODE (`auto`, or `always` for a
# dispatch), GH_TOKEN, GITHUB_REPOSITORY; GITHUB_OUTPUT receives
# `deploy=true|false` and `reason=...`.
#
# `auto` compares HEAD_SHA with the commit this workflow's own last green run
# deployed, not with the previous push: a run that failed, was cancelled or was
# superseded (the deploy workflow cancels a superseded run, so it is never
# green) never advances the base, so its change stays inside the next diff.
# The deployed commit is read from the run's title, which each caller's
# run-name ends with it: a run's headSha is main's tip when the run was
# triggered, which is newer than the commit it deployed whenever a merge landed
# while CI was still running. No base, a base that is not an ancestor of
# HEAD_SHA, or a diff that cannot be read all deploy: a redundant deploy is
# idempotent, a missed one is not.
set -euo pipefail

: "${PROJECT:?}" "${WORKFLOW:?}" "${HEAD_SHA:?}"
MODE="${MODE:-auto}"
OUT="${GITHUB_OUTPUT:-/dev/stdout}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

decide() {
  printf 'deploy=%s\nreason=%s\n' "$1" "$2" >>"${OUT}"
  echo "deploy ${PROJECT}: $1 ($2)"
  exit 0
}

[[ "${MODE}" != always ]] || decide true "dispatched: a dispatch always deploys"

title="$(gh run list --repo "${GITHUB_REPOSITORY}" --workflow "${WORKFLOW}" --branch main \
  --status success --limit 1 --json displayTitle --jq '.[0].displayTitle // empty')" \
  || decide true "cannot read the last green run of ${WORKFLOW}"
[[ -n "${title}" ]] || decide true "no green run of ${WORKFLOW} yet"
base="$(grep -oE '[0-9a-f]{40}' <<<"${title}" | tail -1 || true)"
[[ -n "${base}" ]] || decide true "the last green run of ${WORKFLOW} names no deployed commit"
git cat-file -e "${base}^{commit}" 2>/dev/null || decide true "last green commit ${base:0:7} is not in this checkout"
git merge-base --is-ancestor "${base}" "${HEAD_SHA}" 2>/dev/null \
  || decide true "last green commit ${base:0:7} is not an ancestor of ${HEAD_SHA:0:7}"

mapfile -t paths < <(python3 "${HERE}/lib/deployed_projects.py" files "${PROJECT}") \
  || decide true "cannot read the file list of ${PROJECT}"
((${#paths[@]})) || decide true "${PROJECT} lists no files"
changed="$(git diff --name-only "${base}" "${HEAD_SHA}" -- "${paths[@]}")" \
  || decide true "cannot diff ${base:0:7}..${HEAD_SHA:0:7}"
if [[ -n "${changed}" ]]; then
  decide true "$(head -1 <<<"${changed}") changed since the last green run ${base:0:7}"
fi
decide false "no ${PROJECT} file changed since the last green run ${base:0:7}"
