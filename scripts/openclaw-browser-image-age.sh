#!/usr/bin/env bash
# openclaw-browser-image-age.sh - report how old the browser container's image
# is, and exit 1 when it was built more than MAX_AGE_DAYS (14) days ago or
# cannot be read. Read-only. openclaw-browser-checks.sh runs it after `up` as
# a report-only warning (a stale pin is a Dependabot PR to merge, not a failed
# deploy); docs/runbook.md "The browser container" says what to do about it.
#
# The age is the image's own build time (what `docker image inspect` calls
# Created), not the pull time: an image pulled today but built last month is
# a month old for Chromium's security releases.
set -euo pipefail

MAX_AGE_DAYS="${MAX_AGE_DAYS:-14}"
PROJECT="${OPENCLAW_PROJECT:-openclaw}"

container="$(docker ps -q \
  --filter "label=com.docker.compose.project=${PROJECT}" \
  --filter "label=com.docker.compose.service=openclaw-browser" | head -1)"
if [[ -z "${container}" ]]; then
  echo "browser image: openclaw-browser is not running, age unknown" >&2
  exit 1
fi
image_id="$(docker inspect --format '{{.Image}}' "${container}")"
created="$(docker image inspect --format '{{.Created}}' "${image_id}")"
created_s="$(date -u -d "${created}" +%s)"
age_s=$((${NOW_EPOCH:-$(date -u +%s)} - created_s))
age_days=$((age_s / 86400))

echo "browser image: built ${created}, ${age_days} days old (limit ${MAX_AGE_DAYS})"
((age_s <= MAX_AGE_DAYS * 86400))
