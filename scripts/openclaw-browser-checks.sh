#!/usr/bin/env bash
# openclaw-browser-checks.sh - what deploy-openclaw.sh asks of the two browser
# containers after `up`.
#
# openclaw-browser (Browserless, public pages): exit 1 when Chromium cannot
# launch in it, and only warn when its image is over two weeks old (a stale pin
# is a bump PR to merge, not a failed deploy; scripts/openclaw-browser-image-age.sh).
#
# kit-browser (the signed-in browser, docs/runbook.md "The signed-in browser"):
# exit 1 when it is not running, when its CDP relay answers anything but 401
# without the token or 200 with it (and 200 for the gateway's own call, by name
# with the token as the Basic password), when Chromium runs with --no-sandbox,
# --headless or --enable-automation, or when its image is over two weeks old
# (it rebuilds weekly, so an old image means the rebuild stopped).
#
# The compose healthcheck reads /pressure, which answers without a browser, so
# a hardening change a bump trips (uid, seccomp, read-only root) stays green
# there while every launch fails. /json/version starts a browser.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT="${OPENCLAW_PROJECT:-openclaw}"
# shellcheck source=scripts/lib/openclaw-gateway.sh
source "${HERE}/lib/openclaw-gateway.sh"

status=0
check_browserless() {
  bash "${HERE}/openclaw-browser-image-age.sh" \
    || echo "warning: the browser container's image is over 14 days old or unreadable (docs/runbook.md, \"The browser container\")" >&2

  container="$(docker ps -q \
    --filter "label=com.docker.compose.project=${PROJECT}" \
    --filter "label=com.docker.compose.service=openclaw-browser" | head -1)"
  if [[ -z "${container}" ]]; then
    echo "the browser container is not running" >&2
    return 1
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
    return 1
  fi
  echo "browser launch: /json/version answered 200"
}
check_browserless || status=1

# ── kit-browser ──────────────────────────────────────────────────────────────
kit="$(docker ps -q \
  --filter "label=com.docker.compose.project=${PROJECT}" \
  --filter "label=com.docker.compose.service=kit-browser" | head -1)"
if [[ -z "${kit}" ]]; then
  echo "the signed-in browser (kit-browser) is not running" >&2
  exit 1
fi
if ! bash "${HERE}/openclaw-browser-image-age.sh" kit-browser; then
  echo "the signed-in browser's image is over 14 days old or unreadable: its weekly rebuild has stopped (docs/runbook.md, \"The signed-in browser\")" >&2
  status=1
fi
for _ in $(seq 1 30); do
  [[ "$(docker inspect -f '{{.State.Health.Status}}' "${kit}" 2>/dev/null)" == healthy ]] && break
  sleep 2
done
# The token is read inside the container, so it never reaches this shell's command line.
code_open="$(docker exec "${kit}" curl -s -m 30 -o /dev/null -w '%{http_code}' \
  http://127.0.0.1:9222/json/version 2>/dev/null || true)"
code_token="$(docker exec "${kit}" bash -c \
  'curl -s -m 30 -o /dev/null -w "%{http_code}" -H "Authorization: Bearer ${OPENCLAW_BROWSER_CDP_AUTH_TOKEN}" http://127.0.0.1:9222/json/version' 2>/dev/null || true)"
if [[ "${code_open}" != 401 || "${code_token}" != 200 ]]; then
  echo "the signed-in browser's CDP relay answered '${code_open:-nothing}' without the token (want 401) and '${code_token:-nothing}' with it (want 200)" >&2
  status=1
fi
# The gateway's own path: by name, so the Host header is a name Chromium itself refuses,
# with the token as the Basic password the profile's cdpUrl carries. The token is
# read from the gateway's environment inside it.
gateway="$(openclaw_gateway_id_lenient 2>/dev/null || true)"
if [[ -z "${gateway}" ]]; then
  echo "the signed-in browser cannot be checked from the gateway: no gateway container is running" >&2
  status=1
else
  code_gateway="$(docker exec "${gateway}" sh -c \
    'curl -s -m 30 -o /dev/null -w "%{http_code}" -u "openclaw:${KIT_BROWSER_CDP_TOKEN}" http://kit-browser:9222/json/version' 2>/dev/null || true)"
  if [[ "${code_gateway}" != 200 ]]; then
    echo "the gateway's call to the signed-in browser by name answered '${code_gateway:-nothing}' (want 200)" >&2
    status=1
  fi
fi
# The Desktop panel's side (docs/runbook.md, "The signed-in browser"): the gateway's
# own loopback 5900, forwarded to kit-browser's x11vnc, must greet with an RFB
# banner. With no password rendered yet the server is off by design, which is a
# note, not a failure.
if [[ -n "${gateway}" ]]; then
  screen="$(docker exec "${gateway}" bash -c \
    '[[ -s /run/secrets/kit-browser-vnc-password ]] || { echo off; exit 0; }; exec 3<>/dev/tcp/127.0.0.1/5900 && timeout 5 head -c 3 <&3' 2>/dev/null || true)"
  case "${screen}" in
    off) echo "signed-in browser: no screen-sharing password rendered, so the Desktop panel has nothing to attach to (docs/runbook.md, \"The signed-in browser\")" ;;
    RFB) ;;
    *)
      echo "the gateway's loopback port 5900 did not answer with an RFB banner ('${screen:-nothing}'): the Desktop panel cannot reach the signed-in browser's screen" >&2
      status=1 ;;
  esac
fi
args="$(docker top "${kit}" 2>/dev/null || true)"
for flag in --no-sandbox --headless --enable-automation; do
  if grep -q -e "${flag}" <<<"${args}"; then
    echo "the signed-in browser runs Chromium with ${flag}" >&2
    status=1
  fi
done
if ! grep -q -e '/usr/lib/chromium/chromium' <<<"${args}" && ! grep -q -e 'chromium' <<<"${args}"; then
  echo "the signed-in browser has no Chromium process" >&2
  status=1
fi
[[ "${status}" == 0 ]] && echo "signed-in browser: relay 401 without the token, 200 with it; no --no-sandbox, --headless or --enable-automation"
exit "${status}"
