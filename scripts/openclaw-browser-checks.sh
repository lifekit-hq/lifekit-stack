#!/usr/bin/env bash
# openclaw-browser-checks.sh - what deploy-openclaw.sh asks of the browser
# container after `up`: exit 1 when Chromium cannot launch in it, and only
# warn when its image is over two weeks old (a stale pin is a Dependabot bump to
# merge, not a failed deploy; scripts/openclaw-browser-image-age.sh).
#
# The compose healthcheck reads /pressure, which answers without a browser, so
# a hardening change a bump trips (uid, seccomp, read-only root) stays green
# there while every launch fails. /json/version starts a browser.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT="${OPENCLAW_PROJECT:-openclaw}"

bash "${HERE}/openclaw-browser-image-age.sh" \
  || echo "warning: the browser container's image is over 14 days old or unreadable (docs/runbook.md, \"The browser container\")" >&2

container="$(docker ps -q \
  --filter "label=com.docker.compose.project=${PROJECT}" \
  --filter "label=com.docker.compose.service=openclaw-browser" | head -1)"
if [[ -z "${container}" ]]; then
  echo "the browser container is not running" >&2
  exit 1
fi
for _ in $(seq 1 30); do
  [[ "$(docker inspect -f '{{.State.Health.Status}}' "${container}" 2>/dev/null)" == healthy ]] && break
  sleep 2
done
# -m bounds a /json/version that never answers, so it cannot hold the deploy job.
code="$(docker exec "${container}" curl -s -m 60 -o /dev/null -w '%{http_code}' \
  http://127.0.0.1:3000/json/version 2>/dev/null || true)"
if [[ "${code}" != 200 ]]; then
  echo "the browser container cannot launch Chromium: /json/version answered '${code:-nothing}'" >&2
  exit 1
fi
echo "browser launch: /json/version answered 200"
