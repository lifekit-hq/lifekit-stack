#!/usr/bin/env bash
# containerd-prune-proof.sh — proves the nightly image prune reclaims an unused
# image on a Docker daemon that uses the containerd image store, and that the
# old age-floored prune did not. Meant for a throwaway CI runner, never the VPS:
# it restarts dockerd with the containerd snapshotter enabled.
#
#   usage: containerd-prune-proof.sh <old-prune-script> <new-prune-script>
#
# Exits non-zero unless: the daemon reports the containerd snapshotter, the old
# prune leaves the unused image in place (reclaims 0 B), the new prune removes
# it, and the :prev image carrying the keep label survives both.

set -euo pipefail

OLD="$1"
NEW="$2"
LOG_DIR="${PROOF_LOG_DIR:-$(mktemp -d)}"
mkdir -p "${LOG_DIR}"

say() { printf '\n== %s\n' "$*"; }

say "enable the containerd image store on this throwaway daemon"
sudo mkdir -p /etc/docker
echo '{"features":{"containerd-snapshotter":true}}' | sudo tee /etc/docker/daemon.json >/dev/null
sudo systemctl restart docker
docker info --format 'driver={{.Driver}} server={{.ServerVersion}}'
docker info 2>/dev/null | grep -q 'io.containerd.snapshotter.v1' || {
  echo "daemon does not report the containerd snapshotter" >&2
  exit 1
}

WORK="$(mktemp -d)"
trap 'rm -rf "${WORK}"' EXIT

say "build an unused, unlabelled image and a labelled :prev, both younger than 14 days"
printf 'FROM alpine:3.20\nRUN echo unused-proof-image > /marker\n' >"${WORK}/Dockerfile.unused"
printf 'FROM alpine:3.20\nLABEL lifekit.keep=rollback\nRUN echo prev-proof-image > /marker\n' >"${WORK}/Dockerfile.prev"
docker build -q -f "${WORK}/Dockerfile.unused" -t proof/unused:1 "${WORK}" >/dev/null
docker build -q -f "${WORK}/Dockerfile.prev" -t lifekit-openclaw:prev "${WORK}" >/dev/null
docker image ls --format '{{.Repository}}:{{.Tag}} created {{.CreatedSince}}' | grep -E 'proof/unused|lifekit-openclaw'

prune_and_check() {
  local label="$1" script="$2" out
  say "${label}: run ${script##*/} --prune"
  out="$(bash "${script}" --prune 2>&1)" || true
  printf '%s\n' "${out}" | tee "${LOG_DIR}/${label}.log"
  docker image ls --format '{{.Repository}}:{{.Tag}}' >"${LOG_DIR}/${label}-images.txt"
  cat "${LOG_DIR}/${label}-images.txt"
}

prune_and_check before "${OLD}"
grep -q 'proof/unused:1' "${LOG_DIR}/before-images.txt" || {
  echo "the old prune removed the unused image, so the proof does not show the bug" >&2
  exit 1
}
prune_and_check after "${NEW}"
grep -q 'proof/unused:1' "${LOG_DIR}/after-images.txt" && {
  echo "the new prune left the unused image in place" >&2
  exit 1
}
grep -q 'lifekit-openclaw:prev' "${LOG_DIR}/after-images.txt" || {
  echo "the new prune removed :prev" >&2
  exit 1
}
say "proof passed: old prune kept the unused image, new prune removed it, :prev survived"
echo "logs: ${LOG_DIR}"
