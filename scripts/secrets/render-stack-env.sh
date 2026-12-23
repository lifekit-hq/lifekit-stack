#!/usr/bin/env bash
# render-stack-env.sh - decrypt the master file into the compose env file,
# /srv/lifekit-secrets/stack.env (root:lifekit 0640): readable by the deploy
# account for `docker compose --env-file`, mounted into no container, and
# outside the OpenClaw state dir. PARKED_* entries (secrets with no consumer,
# docs/secrets.md) and GITHUB_APP_PRIVATE_KEY (read only by the root-only
# minting step, scripts/github-app/) are dropped on the way: the rendered file
# carries only what compose interpolates.
#
# The operator key, one of:
#   - SOPS_AGE_KEY, which an approved Infinitary Secrets run sets. Run it as
#     the admin account, not under sudo, from the root of the checkout; only
#     the install step goes through `sudo -n`, which never sees the key, and no
#     key file on disk is tried.
#   - a key file, under sudo: `sudo bash scripts/secrets/render-stack-env.sh`
#     reads SOPS_AGE_KEY_FILE, else the INVOKING user's (SUDO_USER)
#     ~/.config/sops/age/keys.txt.
#
# Re-run after every merged change to secrets/lifekit.env.sops, then
# scripts/deploy.sh (or re-run the CI deploy) so the changed services are
# recreated. docs/secrets-runbook.md has the per-class sequence.

set -euo pipefail

# An approved run starts this script from a private copy, away from the
# checkout; the working folder is the checkout then.
checkout="$(cd "$(dirname "$0")/../.." && pwd)"
if [[ -f "${checkout}/secrets/lifekit.env.sops" ]]; then
  cd "${checkout}"
fi

SECRETS_DIR="${LIFEKIT_SECRETS_DIR:-/srv/lifekit-secrets}"
LIFEKIT_USER="${LIFEKIT_USER:-lifekit}"
MASTER=secrets/lifekit.env.sops
OUT="${SECRETS_DIR}/stack.env"

# Unprivileged runs into a scratch directory (the rebuild dry run in
# docs/secrets-runbook.md) keep the mode and skip the ownership; the production
# path is root:lifekit.
INSTALL_OWNER=()
AS_ROOT=()
if [[ $EUID -eq 0 ]]; then
  INSTALL_OWNER=(-o root -g "${LIFEKIT_USER}")
elif [[ "${SECRETS_DIR}" == /srv/* ]] || [[ -d "${SECRETS_DIR}" && ! -w "${SECRETS_DIR}" ]]; then
  if [[ -z "${SOPS_AGE_KEY:-}" ]]; then
    echo "render-stack-env: run with sudo (the file is installed root:${LIFEKIT_USER} 0640)." >&2
    exit 1
  fi
  AS_ROOT=(env -u SOPS_AGE_KEY sudo -n)
  INSTALL_OWNER=(-o root -g "${LIFEKIT_USER}")
fi

SOPS="$(command -v sops || true)"
KEY_ARGS=()
if [[ -n "${SOPS_AGE_KEY:-}" ]]; then
  [[ -n "${SOPS}" ]] || SOPS="${HOME:-}/.local/bin/sops"
else
  if [[ -z "${SOPS_AGE_KEY_FILE:-}" && -n "${SUDO_USER:-}" ]]; then
    SOPS_AGE_KEY_FILE="$(getent passwd "${SUDO_USER}" | cut -d: -f6)/.config/sops/age/keys.txt"
  fi
  SOPS_AGE_KEY_FILE="${SOPS_AGE_KEY_FILE:-/root/.config/sops/age/keys.txt}"
  if [[ ! -r "${SOPS_AGE_KEY_FILE}" ]]; then
    echo "render-stack-env: no operator age key at ${SOPS_AGE_KEY_FILE} (set SOPS_AGE_KEY in an approved run, or restore the captain's key file from KeePassXC)." >&2
    exit 1
  fi
  KEY_ARGS=(--key-file "${SOPS_AGE_KEY_FILE}")
  if [[ -z "${SOPS}" && -n "${SUDO_USER:-}" ]]; then
    SOPS="$(getent passwd "${SUDO_USER}" | cut -d: -f6)/.local/bin/sops"
  fi
fi
[[ -x "${SOPS}" ]] || { echo "render-stack-env: sops not found" >&2; exit 1; }
# The helper finds sops on PATH.
sops_dir="$(dirname "${SOPS}")"
export PATH="${sops_dir}:${PATH}"
# An approved run starts this script from a private copy; the helper is then
# in the working folder's checkout.
ONE_KEY="$(dirname "$0")/../sops-one-key.sh"
[[ -x "${ONE_KEY}" ]] || ONE_KEY="${PWD}/scripts/sops-one-key.sh"
[[ -x "${ONE_KEY}" ]] || { echo "render-stack-env: scripts/sops-one-key.sh not found" >&2; exit 1; }
[[ -s "${MASTER}" ]] || { echo "render-stack-env: ${MASTER} is missing" >&2; exit 1; }

# Decrypted before anything is installed: piped straight into `install`, a key
# that does not open the file would replace stack.env with an empty one.
if ! plain="$("${ONE_KEY}" "${KEY_ARGS[@]}" --decrypt --input-type dotenv --output-type dotenv "${MASTER}")"; then
  echo "render-stack-env: ${MASTER} did not decrypt; ${OUT} left as it was" >&2
  exit 1
fi
rendered="$(grep -v -E '^(PARKED_|GITHUB_APP_PRIVATE_KEY=)' <<<"${plain}")"
unset plain

"${AS_ROOT[@]}" install -d "${INSTALL_OWNER[@]}" -m 0750 "${SECRETS_DIR}"
"${AS_ROOT[@]}" install "${INSTALL_OWNER[@]}" -m 0640 /dev/stdin "${OUT}" <<<"${rendered}"
echo "render-stack-env: wrote ${OUT} ($(grep -c -E '^[A-Z]' <<<"${rendered}") entries, mode 0640)"
