#!/usr/bin/env bash
# openclaw-browser-image-age.sh - report how old the browser container's image
# is (the service named by the first argument, default openclaw-browser), and
# exit 1 when it was built more than MAX_AGE_DAYS (14) days ago or cannot be read. Read-only. openclaw-browser-checks.sh runs it after `up`: a
# warning for openclaw-browser (a stale pin is a bump PR to merge, not a failed
# deploy) and a failure for kit-browser (its weekly rebuild has stopped);
# docs/runbook.md "The browser container" says what to do about it.
#
# The age is the image's own build time (what `docker image inspect` calls
# Created), not the pull time: an image pulled today but built last month is
# a month old for Chromium's security releases.
set -euo pipefail

MAX_AGE_DAYS="${MAX_AGE_DAYS:-14}"
PROJECT="${OPENCLAW_PROJECT:-openclaw}"
SERVICE="${1:-openclaw-browser}"

container="$(docker ps -q \
  --filter "label=com.docker.compose.project=${PROJECT}" \
  --filter "label=com.docker.compose.service=${SERVICE}" | head -1)"
if [[ -z "${container}" ]]; then
  echo "browser image: ${SERVICE} is not running, age unknown" >&2
  exit 1
fi
image_id="$(docker inspect --format '{{.Image}}' "${container}")"
created="$(docker image inspect --format '{{.Created}}' "${image_id}")"
created_s="$(date -u -d "${created}" +%s)"
age_s=$((${NOW_EPOCH:-$(date -u +%s)} - created_s))
age_days=$((age_s / 86400))

echo "browser image (${SERVICE}): built ${created}, ${age_days} days old (limit ${MAX_AGE_DAYS})"
((age_s <= MAX_AGE_DAYS * 86400))
