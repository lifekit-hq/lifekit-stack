#!/usr/bin/env bash
# set-secret.sh - write secret values into one of the stack's two SOPS files,
# or into another checkout's docker/.env.sops (finance-sentry's).
#
# Publish and check, the crew's modes, run inside an approved Infinitary Secrets
# run from the root of a checkout (docs/secrets-runbook.md, "Replacing a value"):
#
#   scripts/set-secret.sh --publish <master|gateway> [--add] <NAME>...
#   scripts/set-secret.sh --check   <master|gateway> [--names-to <path>] <NAME>...
#   scripts/set-secret.sh --publish --repo <checkout> [--add] <NAME>...
#   scripts/set-secret.sh --check   --repo <checkout> [--names-to <path>] <NAME>...
#
# --repo takes the place of master|gateway: the file is <checkout>/docker/.env.sops,
# encrypted under <checkout>/.sops.yaml, so its own recipients are kept.
# The age key comes from SOPS_AGE_KEY and each value from the environment
# variable of its NAME. --publish rewrites those entries of the file and does
# nothing else (no git, no network); --add also appends a NAME the file does not
# hold yet. --check writes nothing to the file and compares; --names-to writes
# the names that differ, never a value, to <path>.
# Such a run's output never reaches the caller, so the exit code is the answer:
#   0 done (check: every value is equal)   2 usage
#   10 no SOPS_AGE_KEY                     11 a NAME is unset or empty
#   12 a value has a line break            13 a NAME is not in the file
#   14 SOPS_AGE_KEY does not open the file 15 re-encryption failed its read-back
#   16 the file or its .sops.yaml is missing (not the root of a checkout, or
#      --repo names a folder without docker/.env.sops and .sops.yaml)
#   17 sops is not installed               18 --names-to path already exists
#   20 check: a value differs
#
# Without a flag it is the key-file mode, for an operator who has a key file
# (the captain, with the key from KeePassXC):
#
#   scripts/set-secret.sh gateway ANTHROPIC_API_KEY     # hidden prompt
#   pbpaste | scripts/set-secret.sh gateway ANTHROPIC_API_KEY   # or stdin
#
# <class> is the secrets file: master (secrets/lifekit.env.sops) or gateway
# (secrets/lifekit-gateway.env.sops). NAME must already be a key in it (a new
# name needs an inventory row first: scripts/secrets/edit.sh, docs/secrets.md).
#
# The value comes from a hidden prompt or stdin, never argv, never echoed,
# never written in plaintext anywhere. sops 3.9 `set` takes the value as an
# argument, so it is not used; instead the file is decrypted into a pipe,
# the one line is swapped in bash memory, and the result is re-encrypted from
# a pipe straight into the file. Then: the secrets tests, a branch, a commit,
# a PR, and the next steps. It stops at the open PR and never merges or arms
# auto-merge: CI has not run on the PR yet, and a red PR never merges.
# Needs bash, sops, git, gh.
#
# Test hooks (not for operators): SET_SECRET_ROOT (repo root),
# SET_SECRET_TEST_CMD (replaces the pytest run).

set -euo pipefail
set +x
umask 077

die() { echo "set-secret: $*" >&2; exit 1; }
fail() {
  local code="$1"
  shift
  echo "set-secret: $*" >&2
  exit "${code}"
}

from_env() {
  # dir is empty for the stack's own files and "<checkout>/" for --repo; file is
  # the path inside the checkout, the name its .sops.yaml creation rules match.
  local mode="$1" add=0 names_to="" class="${2:-}" dir="" file name
  shift 2 || fail 2 "usage: ${mode} <master|gateway|--repo <checkout>> <NAME>..."
  case "${class}" in
    master)  file=secrets/lifekit.env.sops ;;
    gateway) file=secrets/lifekit-gateway.env.sops ;;
    --repo)
      [[ -n "${1:-}" ]] || fail 2 "--repo <checkout> names a folder"
      dir="${1%/}/" file=docker/.env.sops
      shift ;;
    *) fail 2 "the first argument is master, gateway or --repo <checkout>" ;;
  esac
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --add) [[ "${mode}" == --publish ]] || fail 2 "--add goes with --publish"; add=1; shift ;;
      --names-to)
        [[ "${mode}" == --check && -n "${2:-}" ]] || fail 2 "--names-to <path> goes with --check"
        names_to="$2"; shift 2 ;;
      *) break ;;
    esac
  done
  [[ $# -gt 0 ]] || fail 2 "name at least one NAME"

  [[ -n "${SOPS_AGE_KEY:-}" ]] || fail 10 "SOPS_AGE_KEY is not set"
  local -A wanted=()
  for name in "$@"; do
    [[ "${name}" =~ ^[A-Z][A-Z0-9_]*$ && "${name}" != SOPS_* ]] || fail 2 "NAME must look like ANTHROPIC_API_KEY"
    [[ -n "${!name:-}" ]] || fail 11 "${name} is unset or empty in the environment"
    [[ "${!name}" != *$'\n'* && "${!name}" != *$'\r'* ]] || fail 12 "${name} has a line break"
    wanted["${name}"]=1
  done

  # A script given to an approved run starts from a private copy, so the
  # checkout is the working folder or --repo, never the folder of $0. The run
  # passes a folder argument as it is, so --repo writes in place.
  # sops-one-key.sh runs sops with SOPS_AGE_KEY alone: a wrong key must not pass
  # because an operator's key file sits at sops's default location. A private
  # copy of this script has no sibling, so the checkout's helper is the fallback.
  local one_key
  one_key="$(dirname "$0")/sops-one-key.sh"
  [[ -x "${one_key}" ]] || one_key="${SET_SECRET_ROOT:-${PWD}}/scripts/sops-one-key.sh"
  [[ -x "${one_key}" ]] || fail 17 "scripts/sops-one-key.sh not found"
  one_key="$(cd "$(dirname "${one_key}")" && pwd)/sops-one-key.sh"
  if [[ -n "${SET_SECRET_ROOT:-}" ]]; then cd "${SET_SECRET_ROOT}"; fi
  local path="${dir}${file}"
  if [[ -z "${dir}" ]]; then
    [[ -s "${path}" && -f .sops.yaml ]] || fail 16 "no ${path} here; run from the root of the checkout"
  else
    [[ -s "${path}" && -f "${dir}.sops.yaml" ]] || fail 16 "no ${file} and .sops.yaml in ${dir%/}"
  fi
  PATH="${PATH}:${HOME:-}/.local/bin"
  command -v sops >/dev/null 2>&1 || fail 17 "sops not on PATH"

  local plain line new="" differs=0
  local -A seen=()
  plain="$("${one_key}" -d --input-type dotenv --output-type dotenv "${path}" 2>/dev/null)" \
    || fail 14 "SOPS_AGE_KEY does not open ${path}"
  # Infinitary hands an existing path to the script as a read-only private
  # copy, where the names would never reach the caller.
  [[ -z "${names_to}" || ! -e "${names_to}" ]] || fail 18 "${names_to} already exists; name a fresh path"
  [[ -z "${names_to}" ]] || : >"${names_to}"
  while IFS= read -r line; do
    name="${line%%=*}"
    if [[ "${line}" == *=* && -n "${name}" && -n "${wanted[${name}]:-}" ]]; then
      seen["${name}"]=1
      if [[ "${mode}" == --publish ]]; then
        line="${name}=${!name}"
      elif [[ "${line}" != "${name}=${!name}" ]]; then
        differs=1
        [[ -z "${names_to}" ]] || printf '%s\n' "${name}" >>"${names_to}"
      fi
    fi
    new+="${line}"$'\n'
  done <<<"${plain}"
  for name in "$@"; do
    [[ -z "${seen[${name}]:-}" ]] || continue
    [[ "${add}" -eq 1 ]] || fail 13 "${name} is not a key in ${path}"
    new+="${name}=${!name}"$'\n'
    seen["${name}"]=1
  done

  if [[ "${mode}" == --check ]]; then
    [[ "${differs}" -eq 0 ]] || fail 20 "a value differs from ${path}"
    echo "set-secret: every named value equals ${path}"
    return
  fi

  local enc back
  enc="$(printf '%s' "${new}" | "${one_key}" -e --config "${dir}.sops.yaml" --filename-override "${file}" \
    --input-type dotenv --output-type dotenv /dev/stdin)" || fail 15 "re-encryption failed; ${path} left untouched"
  # Read back with the same key before writing: a file this key cannot open
  # again, or that lost an entry, must not replace the current one.
  back="$(printf '%s\n' "${enc}" | "${one_key}" -d --input-type dotenv --output-type dotenv /dev/stdin 2>/dev/null)" \
    || fail 15 "the re-encrypted file does not open with SOPS_AGE_KEY; ${path} left untouched"
  [[ "${back}" == "${new%$'\n'}" ]] || fail 15 "the re-encrypted file reads back differently; ${path} left untouched"
  printf '%s\n' "${enc}" >"${path}"
  echo "set-secret: wrote $# value(s) into ${path}"
}

case "${1:-}" in
  --publish|--check) from_env "$@"; exit ;;
esac

ROOT="${SET_SECRET_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
cd "${ROOT}"

# The body is one function, parsed whole before it runs: the branch switch below
# can change or remove this file on disk, and bash must not read it again.
main() {
[[ $# -eq 2 ]] || { echo "usage: $0 <master|gateway> <NAME>   (value from a hidden prompt or stdin)" >&2; exit 2; }
CLASS="$1"
NAME="$2"

case "${CLASS}" in
  master)  FILE=secrets/lifekit.env.sops ;;
  gateway) FILE=secrets/lifekit-gateway.env.sops ;;
  *) echo "usage: $0 <master|gateway> <NAME>" >&2; exit 2 ;;
esac
[[ "${NAME}" =~ ^[A-Z][A-Z0-9_]*$ ]] || die "NAME must look like ANTHROPIC_API_KEY"

for tool in sops git gh; do
  command -v "${tool}" >/dev/null 2>&1 || die "${tool} not on PATH"
done
KEYFILE="${SOPS_AGE_KEY_FILE:-$HOME/.config/sops/age/keys.txt}"
[[ -f "${KEYFILE}" ]] || die "no age key at ${KEYFILE} (restore it from KeePassXC)"
[[ -s "${FILE}" ]] || die "${FILE} does not exist (scripts/secrets/import-legacy-env.sh)"
export SOPS_AGE_KEY_FILE="${KEYFILE}"
[[ -z "$(git status --porcelain)" ]] || die "working tree is not clean; commit or stash first"

# Key names are plaintext in a sops dotenv file: no decryption to check this.
grep -q "^${NAME}=" "${FILE}" || die "${NAME} is not a key in ${FILE} (a new name: scripts/secrets/edit.sh, plus its docs/secrets.md row)"

# --- the value: hidden prompt on a terminal, else stdin ----------------------
if [[ -t 0 ]]; then
  IFS= read -rs -p "Value for ${NAME} (hidden): " VALUE
  echo >&2
else
  VALUE="$(cat)"
fi
[[ -n "${VALUE}" ]] || die "empty value"
if [[ "${VALUE}" == *$'\n'* || "${VALUE}" == *$'\r'* ]]; then
  die "the value has a line break; a dotenv secret is one line"
fi

# --- branch off the current main, then swap the line in memory ---------------
BRANCH="chore/rotate-$(printf '%s' "${NAME}" | tr 'A-Z_' 'a-z-')-$(date +%Y%m%d%H%M%S)"
git fetch --quiet origin main
git switch --quiet -c "${BRANCH}" --no-track origin/main

PLAIN="$(sops -d --input-type dotenv --output-type dotenv "${FILE}")"
NEW=""
FOUND=0
while IFS= read -r line; do
  if [[ "${line%%=*}" == "${NAME}" ]]; then
    line="${NAME}=${VALUE}"
    FOUND=1
  fi
  NEW+="${line}"$'\n'
done <<<"${PLAIN}"
unset PLAIN
[[ "${FOUND}" -eq 1 ]] || die "${NAME} is not a key in ${FILE} on main"

ENC="$(printf '%s' "${NEW}" | sops -e --config "${ROOT}/.sops.yaml" --filename-override "${FILE}" \
  --input-type dotenv --output-type dotenv /dev/stdin)"
unset NEW VALUE
[[ "${ENC}" == *"ENC[AES256_GCM"* ]] || die "re-encryption produced nothing usable; ${FILE} left untouched"
printf '%s\n' "${ENC}" >"${FILE}"
unset ENC

# --- tests, commit, PR -------------------------------------------------------
if [[ -n "${SET_SECRET_TEST_CMD:-}" ]]; then
  bash -c "${SET_SECRET_TEST_CMD}"
elif [[ -x .venv/bin/python ]]; then
  .venv/bin/python -m pytest -q scripts/tests/test_secrets.py
else
  python3 -m pytest -q scripts/tests/test_secrets.py
fi

git add -- "${FILE}"
git commit --quiet -m "chore(secrets): rotate ${NAME}"
git push --quiet -u origin "${BRANCH}"
PR_URL="$(gh pr create --base main --head "${BRANCH}" \
  --title "chore(secrets): rotate ${NAME}" \
  --body "Rotates ${NAME} in ${FILE}. Only the encrypted file changes; the value is in no description, commit or log.")"
cat <<EOF

${NAME} is in place on ${BRANCH}:
  ${PR_URL}
Merge it once CI is green; this script never merges.

EOF
if [[ "${CLASS}" == gateway ]]; then
  cat <<'EOF'
Next, nothing for you to run: the deploy after the merge applies it.
  - the deploy pulls the file and runs `openclaw secrets reload`
  - then check it on the box: bash scripts/openclaw-auth/auth-mode.sh probe
    (one JSON line: ok | rejected | exhausted | limited | unknown | no-key)
EOF
else
  cat <<'EOF'
Next, two manual steps after the merge (the deploy does not render the master file):
  1. render it on the box: sudo bash scripts/secrets/render-stack-env.sh
  2. redeploy for the consumers of this value
     (docs/secrets-runbook.md, "Rotation, one sequence per class")
EOF
fi
}

main "$@"
exit
