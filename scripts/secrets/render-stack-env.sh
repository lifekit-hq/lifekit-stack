#!/usr/bin/env bash
# render-stack-env.sh - decrypt the master file into one env file per reader,
# /srv/lifekit-secrets/env/<name>.env (root:lifekit 0640), for every name
# scripts/secrets/env-files.txt routes a key to: each compose project, and the
# off-box backup's host timers. A file holds only the keys its line names, so a
# project's `docker compose --env-file` interpolates its own keys and no other
# project's. Every file is readable by the deploy account, mounted into no
# container, and outside the OpenClaw state dir. PARKED_* entries (secrets with
# no consumer, docs/secrets.md) and GITHUB_APP_PRIVATE_KEY (read only by the
# root-only minting step, scripts/github-app/) are never written, whatever the
# routing says.
#
# The one shared stack.env earlier versions wrote beside the folder is removed,
# and so is an env/<name>.env no line names any more. No reader opens stack.env
# (scripts/lib/env-files.sh); a copy left behind, such as by an undo's render,
# would only keep every key in one more file.
#
# The operator key, one of:
#   - SOPS_AGE_KEY, which an approved Infinitary Secrets run sets. Run it as
#     the admin account, not under sudo, from the root of the checkout; only
#     the install, remove and stamp steps go through `sudo -n`, which never
#     sees the key, and no key file on disk is tried.
#   - a key file, under sudo: `sudo bash scripts/secrets/render-stack-env.sh`
#     reads SOPS_AGE_KEY_FILE, else the INVOKING user's (SUDO_USER)
#     ~/.config/sops/age/keys.txt.
#
# Re-run after every merged change to secrets/lifekit.env.sops or to
# env-files.txt, then redeploy so the changed services are recreated. A render
# into the production folder stamps component secrets-render
# (scripts/release-gauge/components.txt), so the deploy lists the render as a
# host step whenever main changed one of those since the last one.
# docs/secrets-runbook.md has the per-class sequence.

set -euo pipefail

# An approved run starts this script from a private copy, away from the
# checkout; the working folder is the checkout then.
checkout="$(cd "$(dirname "$0")/../.." && pwd)"
if [[ -f "${checkout}/secrets/lifekit.env.sops" ]]; then
  cd "${checkout}"
fi

SECRETS_DIR="${LIFEKIT_SECRETS_DIR:-/srv/lifekit-secrets}"
ENV_DIR="${SECRETS_DIR}/env"
LEGACY="${SECRETS_DIR}/stack.env"
LIFEKIT_USER="${LIFEKIT_USER:-lifekit}"
MASTER=secrets/lifekit.env.sops
ROUTES=scripts/secrets/env-files.txt

# Unprivileged runs into a scratch directory (the rebuild dry run in
# docs/secrets-runbook.md) keep the mode and skip the ownership; the production
# path is root:lifekit.
INSTALL_OWNER=()
AS_ROOT=()
if [[ $EUID -eq 0 ]]; then
  INSTALL_OWNER=(-o root -g "${LIFEKIT_USER}")
elif [[ "${SECRETS_DIR}" == /srv/* ]] || [[ -d "${SECRETS_DIR}" && ! -w "${SECRETS_DIR}" ]]; then
  if [[ -z "${SOPS_AGE_KEY:-}" ]]; then
    echo "render-stack-env: run with sudo (the files are installed root:${LIFEKIT_USER} 0640)." >&2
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
[[ -s "${ROUTES}" ]] || { echo "render-stack-env: ${ROUTES} is missing" >&2; exit 1; }

# The routing, read before anything is decrypted: name -> its keys.
declare -A keys_of=()
names=()
while read -r key rest; do
  [[ -n "${key}" && "${key}" != \#* ]] || continue
  read -ra files <<<"${rest%%#*}"
  for name in "${files[@]}"; do
    [[ "${name}" == - ]] && continue
    if [[ ! "${name}" =~ ^[a-z0-9][a-z0-9-]*$ ]]; then
      echo "render-stack-env: ${ROUTES}: ${key} names '${name}', not an env file name; nothing written" >&2
      exit 1
    fi
    [[ -n "${keys_of[${name}]+set}" ]] || names+=("${name}")
    keys_of["${name}"]+=" ${key}"
  done
done <"${ROUTES}"
((${#names[@]})) || { echo "render-stack-env: ${ROUTES} names no env file; nothing written" >&2; exit 1; }

# Decrypted before anything is installed: piped straight into `install`, a key
# that does not open the file would replace every env file with an empty one.
if ! plain="$("${ONE_KEY}" "${KEY_ARGS[@]}" --decrypt --input-type dotenv --output-type dotenv "${MASTER}")"; then
  echo "render-stack-env: ${MASTER} did not decrypt; ${ENV_DIR} left as it was" >&2
  exit 1
fi

# Key names only: never a value.
mapfile -t unrouted < <(awk -v routes="$(cut -s -d' ' -f1 <"${ROUTES}" | grep -v '^#' | tr '\n' ' ')" '
  BEGIN { n = split(routes, r, " "); for (i = 1; i <= n; i++) listed[r[i]] = 1 }
  /^[A-Za-z_][A-Za-z0-9_]*=/ {
    k = $0; sub(/=.*/, "", k)
    if (!(k in listed) && k !~ /^PARKED_/ && k != "GITHUB_APP_PRIVATE_KEY") print k
  }' <<<"${plain}")
if ((${#unrouted[@]})); then
  echo "render-stack-env: not in ${ROUTES}, so written to no env file: ${unrouted[*]}" >&2
fi

"${AS_ROOT[@]}" install -d "${INSTALL_OWNER[@]}" -m 0750 "${SECRETS_DIR}"
"${AS_ROOT[@]}" install -d "${INSTALL_OWNER[@]}" -m 0750 "${ENV_DIR}"
summary=()
for name in "${names[@]}"; do
  rendered="$(awk -v want="${keys_of[${name}]}" '
    BEGIN { n = split(want, w, " "); for (i = 1; i <= n; i++) keep[w[i]] = 1 }
    /^[A-Za-z_][A-Za-z0-9_]*=/ {
      k = $0; sub(/=.*/, "", k)
      if ((k in keep) && k !~ /^PARKED_/ && k != "GITHUB_APP_PRIVATE_KEY") print
    }' <<<"${plain}")"
  if [[ -n "${rendered}" ]]; then
    printf '%s\n' "${rendered}" | "${AS_ROOT[@]}" install "${INSTALL_OWNER[@]}" -m 0640 /dev/stdin "${ENV_DIR}/${name}.env"
    summary+=("${name} $(grep -c . <<<"${rendered}")")
  else
    # An empty file still exists, so `--env-file` finds it.
    "${AS_ROOT[@]}" install "${INSTALL_OWNER[@]}" -m 0640 /dev/null "${ENV_DIR}/${name}.env"
    summary+=("${name} 0")
  fi
done
unset plain rendered

declare -A routed=()
for name in "${names[@]}"; do routed["${name}.env"]=1; done
for path in "${ENV_DIR}"/*.env; do
  [[ -e "${path}" && -z "${routed[$(basename "${path}")]+set}" ]] || continue
  "${AS_ROOT[@]}" rm -f -- "${path}"
  echo "render-stack-env: removed ${path}, which no line of ${ROUTES} names"
done
if [[ -e "${LEGACY}" ]]; then
  "${AS_ROOT[@]}" rm -f -- "${LEGACY}"
  echo "render-stack-env: removed the shared ${LEGACY}; each reader has its own file now"
fi

echo "render-stack-env: wrote ${#names[@]} env files in ${ENV_DIR} (mode 0640), entries each: ${summary[*]}"

# Only a render into the production folder, or one that names its own stamp
# folder (a test), records itself: a dry run into a scratch folder must not
# make the box's render read as current.
if [[ -z "${LIFEKIT_SECRETS_DIR:-}" || -n "${LIFEKIT_INSTALLED_DIR:-}" ]]; then
  "${AS_ROOT[@]}" bash "${PWD}/scripts/lib/install-stamp.sh" secrets-render \
    || echo "render-stack-env: the env files are written, but the secrets-render stamp is not; the deploy keeps listing the render as a host step" >&2
fi
