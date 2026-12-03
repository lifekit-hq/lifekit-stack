#!/usr/bin/env bash
# ensure-ops-door.sh - assert the ops door is live: the receiver container
# (compose/ops-door/) is up, /ready answers 200 (the queue script runs and the
# fleet store directory takes writes) and the webhook path answers: an empty
# Alertmanager payload is accepted and a malformed one is refused with 400.
# docs/runbook.md "Ops door".
#
# deploy.sh runs it after the platform `up` and turns the deploy red on a
# non-zero exit. It changes nothing: it files no test alert (a real firing and
# its resolve, the live check, is in the runbook), reads no secret and prints
# none - the door holds no credential.
#
# Exit: 0 live; 1 not live (the reason is on stderr).
#
# Env overrides:
#   OPS_DOOR_PROJECT   compose project (default: compose)
#   OPS_DOOR_WAIT      seconds to wait for /ready (default: 40)
set -euo pipefail

PROJECT="${OPS_DOOR_PROJECT:-compose}"
WAIT="${OPS_DOOR_WAIT:-40}"

CONTAINER="$(docker ps -q --filter "label=com.docker.compose.project=${PROJECT}" \
  --filter label=com.docker.compose.service=ops-door 2>/dev/null | head -n 1 || true)"
if [ -z "$CONTAINER" ]; then
  echo "ops-door: no running container in compose project '${PROJECT}'" >&2
  exit 1
fi

# shellcheck disable=SC2016  # JavaScript, not shell
probe='fetch("http://127.0.0.1:8097/ready").then((r) => process.exit(r.ok ? 0 : 1)).catch(() => process.exit(1))'
deadline=$((SECONDS + WAIT))
until docker exec "$CONTAINER" node -e "$probe" >/dev/null 2>&1; do
  if (( SECONDS >= deadline )); then
    echo "ops-door: /ready did not answer 200 within ${WAIT}s - the queue script (skills/job-queue, installed by scripts/ensure-job-queue.sh) or the store directory (/var/lib/lifekit/job-queue) is missing or not writable by the container; see docs/runbook.md \"Ops door\"" >&2
    exit 1
  fi
  sleep 2
done
echo "ops-door: ready (queue script runs, fleet store writable)"

# The webhook receiver, end to end except the write: an empty notice is a
# valid no-op (200, no receipts), a payload with no alerts list is refused
# (400). Neither touches the store.
# shellcheck disable=SC2016  # JavaScript, not shell
webhook='
const post = (body) => fetch("http://127.0.0.1:8097/alerts", { method: "POST", body });
(async () => {
  const empty = await post(JSON.stringify({ alerts: [] }));
  const body = await empty.json();
  if (empty.status !== 200 || !Array.isArray(body.receipts) || body.receipts.length !== 0) process.exit(2);
  if ((await post("{}")).status !== 400) process.exit(3);
})().catch(() => process.exit(1));
'
if ! docker exec "$CONTAINER" node -e "$webhook" >/dev/null 2>&1; then
  echo "ops-door: POST /alerts does not behave as the webhook receiver (empty notice not accepted, or a malformed one not refused); docker logs ${CONTAINER}" >&2
  exit 1
fi
echo "ops-door: webhook receiver answers"
