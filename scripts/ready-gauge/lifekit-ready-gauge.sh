#!/usr/bin/env bash
# Probe every declared readiness path and export the answer as node-exporter
# textfile metrics. A product declares readiness with the platform-contract
# label `lifekit.contract.ready` in its own compose file
# (scripts/platform-contract.py); the deploy checks it once, at deploy time,
# and the container exporter only sees the Docker healthcheck, which may probe
# a different path (notify-relay's healthcheck is /health), so a service that went
# not-ready between deploys was silent. Atomic write into the textfile
# collector directory (arg 1), same shape as scripts/host-gauge/lifekit-gauges.sh.
# Run from lifekit-ready-gauge.timer (installed by install-host-gauges.sh) -
# see docs/runbook.md "Readiness alert".
#
#   lifekit_ready{project,service}  1 when GET <ready path> on the container's
#                                   own address answered 2xx and not HTML (the
#                                   platform contract's rule), else 0. A
#                                   declared container that is not running
#                                   reads 0: it is not ready.
#
# Declared means a compose-created container (it carries the compose working
# directory label; `compose run` one-offs are not the serving instance) with
# the label, running or not. A path declared `lifekit.contract.ready.via: edge`
# answers only an attributed proxy and is skipped, as in the platform contract.
# Two containers of one service read 1 when either is ready. A container removed
# between the listing and the inspect is skipped (scripts/lib/docker-inspect-listed.sh).
# If docker itself errors the script exits nonzero without touching
# lifekit_ready.prom, so the oneshot goes failed and the textfile-stale rule
# fires instead of a stale file reading as current.
set -euo pipefail
OUT_DIR="${1:-/var/lib/node_exporter/textfile}"
DOCKER="${DOCKER:-docker}"
# The checkout's lib, or where install-host-gauges.sh puts it beside the
# /usr/local/bin copy (/usr/local/lib/lifekit).
HERE="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
INSPECT_LIB="$HERE/../lib/docker-inspect-listed.sh"
[[ -r "$INSPECT_LIB" ]] || INSPECT_LIB="$HERE/../lib/lifekit/docker-inspect-listed.sh"
# shellcheck source=scripts/lib/docker-inspect-listed.sh
source "$INSPECT_LIB"
CURL="${CURL:-curl}"
TIMEOUT="${READY_TIMEOUT:-4}"

ids="$("$DOCKER" ps -aq --filter label=lifekit.contract.ready)" || {
  echo "lifekit-ready-gauge: docker ps failed" >&2
  exit 1
}
rows=""
if [[ -n "$ids" ]]; then
  # shellcheck disable=SC2086 # one id per word
  inspect="$(docker_inspect_listed $ids)" || {
    echo "lifekit-ready-gauge: docker inspect failed" >&2
    exit 1
  }
  # project, service, running, address, port, path; one row per declared container.
  rows="$(jq -r '.[]
    | .Config.Labels as $l
    | select(($l["com.docker.compose.project.working_dir"] // "") != ""
        and ($l["com.docker.compose.oneoff"] // "") != "True"
        and ($l["lifekit.contract.ready.via"] // "") != "edge")
    | [$l["com.docker.compose.project"] // "", $l["com.docker.compose.service"] // "",
       (.State.Running == true),
       ([.NetworkSettings.Networks // {} | .[] | .IPAddress // "" | select(. != "")] | first // ""),
       $l["lifekit.contract.port"] // "", $l["lifekit.contract.ready"] // ""]
    | @tsv' <<< "$inspect")"
fi

declare -A READY=()
while IFS=$'\t' read -r project service running address port path; do
  [[ -n "$project" && -n "$service" ]] || continue
  key="project=\"$project\",service=\"$service\""
  ready=0
  if [[ "$running" == true && -n "$address" && -n "$port" && "$path" == /* ]]; then
    # status and content type; curl prints 000 when nothing answered.
    answer="$("$CURL" -s -o /dev/null --max-time "$TIMEOUT" -w '%{http_code} %{content_type}' \
      "http://$address:$port$path" || true)"
    code="${answer%% *}"
    if [[ "$code" =~ ^2[0-9][0-9]$ && "$answer" != *text/html* ]]; then ready=1; fi
  fi
  if [[ "${READY[$key]:-0}" != 1 ]]; then READY[$key]="$ready"; fi
done <<< "$rows"

tmp="$(mktemp "$OUT_DIR/.lifekit_ready.XXXXXX")"
trap 'rm -f "$tmp"' EXIT
{
  echo "# HELP lifekit_ready 1 when the service's declared readiness path answers 2xx and not HTML, else 0."
  echo "# TYPE lifekit_ready gauge"
  for key in "${!READY[@]}"; do
    echo "lifekit_ready{$key} ${READY[$key]}"
  done | sort
} > "$tmp"
chmod 644 "$tmp"
mv -f "$tmp" "$OUT_DIR/lifekit_ready.prom"
