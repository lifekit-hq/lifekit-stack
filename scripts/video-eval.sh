#!/usr/bin/env bash
# video-eval.sh - file judged items from the VPS host into the intake index:
# the same filing kit does (skills/video-eval/video.py), for a producer that is
# not on Telegram, such as firstmate (docs/runbook.md, "Video evaluation"). It
# runs inside the gateway. Video intake is retired: nothing here queues a job.
#
#   video-eval.sh index                      every item judged, one row each
#   video-eval.sh idea [FILE] [ENVELOPE]     file a judged idea's report (FILE,
#                                            else stdin); always origin scout;
#                                            prints its three lines
#   video-eval.sh link [FILE] [--check] [ENVELOPE]  file a judged link's or article's
#                                            report (FILE, else stdin) the same
#                                            way, as VIDEO_EVAL_ORIGIN
#   video-eval.sh note [FILE] [--check] [ENVELOPE]  file a judged text note's report
#                                            (FILE, else stdin) the same way
#   video-eval.sh repo [FILE] [--check] [ENVELOPE]  file a judged repo's or tool's
#                                            report (FILE, else stdin) the same way
#
# ENVELOPE is --owner W --class C --acceptance A [--fingerprint F] [--thread T]
# (class: dev | ops | finance | life | unclear; the origin is VIDEO_EVAL_ORIGIN,
# always scout for idea). With any of them the item is refused (exit 2) when a
# required field is missing, and the last line printed is the receipt
# {"id":...,"url":...,"state":"completed"}, a JSON line: `url` is the report
# path. Without them nothing changes. docs/runbook.md, "Envelope and receipt".
# Each command exits 3 with the reasons when the report does not follow the
# rubric.
#
# Run as a user that may use docker (denys, or lifekit). Paths it prints are
# host paths: the gateway's /home/node/.life-state is /var/lib/lifekit here,
# readable by lifekit.
#
# Env overrides:
#   VIDEO_EVAL_ORIGIN    who is asking, kit | firstmate | scout (default: firstmate;
#                        not used by idea, which is always scout)
#   VIDEO_EVAL_AGENT     agent whose workspace has the skill (default: kit)
#   DOCKER               the docker command (default: docker)
set -euo pipefail
# The production gateway container, never a second labelled one (issue 716).
# shellcheck source=scripts/lib/openclaw-gateway.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/openclaw-gateway.sh"

usage() {
  sed -n '7,26p' "$0" | sed 's/^# \{0,1\}//' >&2
  exit 2
}

ORIGIN="${VIDEO_EVAL_ORIGIN:-firstmate}"
AGENT="${VIDEO_EVAL_AGENT:-kit}"
DOCKER="${DOCKER:-docker}"
SCRIPT="/home/node/.openclaw/agents/${AGENT}/workspace/skills/video-eval/video.py"

[ $# -ge 1 ] || usage
cmd="$1"
shift

GATEWAY="$(openclaw_gateway_id_lenient)" || exit 1
if [ -z "$GATEWAY" ]; then
  echo "video-eval: no running openclaw-gateway container" >&2
  exit 1
fi

host_paths() { sed 's#/home/node/\.life-state/#/var/lib/lifekit/#g'; }

# Splits the envelope flags (each takes a value) from the other arguments:
# envelope=(flag value ...), rest=(everything else, in order).
split_envelope() {
  envelope=() rest=()
  while [ $# -gt 0 ]; do
    case "$1" in
      --owner | --class | --acceptance | --fingerprint | --thread)
        [ $# -ge 2 ] || usage
        envelope+=("$1" "$2")
        shift 2
        ;;
      *)
        rest+=("$1")
        shift
        ;;
    esac
  done
}

video() { $DOCKER exec "$GATEWAY" python3 "$SCRIPT" "$@"; }

case "$cmd" in
  index)
    [ $# -eq 0 ] || usage
    video index | host_paths
    ;;
  idea)
    split_envelope "$@"
    [ "${#rest[@]}" -le 1 ] || usage
    if [ "${#rest[@]}" -eq 1 ] && [ ! -f "${rest[0]}" ]; then
      echo "${rest[0]}: no such file" >&2
      exit 1
    fi
    $DOCKER exec -i "$GATEWAY" python3 "$SCRIPT" idea "${envelope[@]}" \
      <"${rest[0]:-/dev/stdin}" | host_paths
    ;;
  link | note | repo)
    check=() file=""
    split_envelope "$@"
    for a in "${rest[@]}"; do
      case "$a" in
        --check) check=(--check) ;;
        *) [ -z "$file" ] || usage; file="$a" ;;
      esac
    done
    if [ -n "$file" ] && [ ! -f "$file" ]; then
      echo "$file: no such file" >&2
      exit 1
    fi
    $DOCKER exec -i "$GATEWAY" python3 "$SCRIPT" "$cmd" \
      --origin "$ORIGIN" "${check[@]}" "${envelope[@]}" <"${file:-/dev/stdin}" | host_paths
    ;;
  *) usage ;;
esac
