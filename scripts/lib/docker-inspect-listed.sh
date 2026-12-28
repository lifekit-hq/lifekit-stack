# shellcheck shell=bash
# scripts/lib/docker-inspect-listed.sh - `docker inspect` of the containers a
# `docker ps` just listed. Every script that lists containers and then inspects
# the ids it got goes through docker_inspect_listed, never its own
# `docker inspect $ids`.
#
# A listed container can be removed before the inspect: test containers start
# and end all day on the box. Docker 29.8.2 then still prints every other
# container on stdout but exits 1, with one stderr line per removed id:
#   Error response from daemon: No such container: <id>
# (the `--type container` wording; without --type it reads "error: no such
# object: <id>", the same as for a missing image or network). A removed
# container is skipped as if the listing never showed it: the function prints
# the JSON array docker printed, writes one note per skipped id on stderr and
# returns 0, also when every listed container is gone (`[]`). Any other docker
# error, such as an unreachable daemon, returns docker's status with its stderr
# unchanged, so each caller still fails the way it did.
#
# Sourced by the shell callers:   json="$(docker_inspect_listed $ids)" || ...
# Flags before the ids pass to docker inspect: with --format it prints one
# formatted line per container still there instead of the array.
# Executed by the Python callers: bash scripts/lib/docker-inspect-listed.sh <id>...
# Uses $DOCKER (default docker). scripts/tests/test_docker_inspect_listed.py.

docker_inspect_listed() {
  local err rc=0 line others=0 removed=()
  # docker's stdout goes straight to ours through fd 3; only its stderr is held.
  { err="$("${DOCKER:-docker}" inspect --type container "$@" 2>&1 >&3 3>&-)" || rc=$?; } 3>&1
  ((rc)) || return 0
  while IFS= read -r line; do
    if [[ "${line}" =~ ^Error\ response\ from\ daemon:\ No\ such\ container:\ ([^[:space:]]+)$ ]]; then
      removed+=("${BASH_REMATCH[1]}")
    elif [[ -n "${line//[[:space:]]/}" ]]; then
      others=1
    fi
  done <<<"${err}"
  if ((others || ${#removed[@]} == 0)); then
    [[ -z "${err}" ]] || printf '%s\n' "${err}" >&2
    return "${rc}"
  fi
  printf 'docker inspect: %s was removed after it was listed; skipped\n' "${removed[@]}" >&2
}

if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
  set -euo pipefail
  docker_inspect_listed "$@"
fi
