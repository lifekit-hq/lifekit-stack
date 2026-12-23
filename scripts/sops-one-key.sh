#!/usr/bin/env bash
# sops-one-key.sh - run sops with exactly one age key, the one named.
#
#   SOPS_AGE_KEY=<key text> scripts/sops-one-key.sh <sops arguments>
#   scripts/sops-one-key.sh --key-file <path> <sops arguments>
#
# sops loads every age key it can find and takes the first that opens the file:
# SOPS_AGE_KEY, SOPS_AGE_KEY_FILE, SOPS_AGE_KEY_CMD, the default keys.txt under
# the config home, and (3.10+) ~/.ssh/id_ed25519 and id_rsa plus the
# SOPS_AGE_SSH_PRIVATE_KEY_* sources. No version has a switch to skip them. On a
# box where the admin account holds the owner's key, a deploy that names its own
# key would still open the file through the owner's entry and never test its own.
# This helper unsets every other source and points HOME and XDG_CONFIG_HOME at
# an empty scratch folder, so a key that does not open the file fails.
#
# The key file is read as sops reads it, so a path under the real HOME works.
# Exit codes: sops's own, or 64 usage, 65 no key named, 66 sops not found.
# Docs: docs/platform-contract.md, "Decrypting with your own key".

set -euo pipefail

key_file=""
if [[ "${1:-}" == --key-file ]]; then
  [[ -n "${2:-}" ]] || { echo "sops-one-key: --key-file needs a path" >&2; exit 64; }
  key_file="$2"
  shift 2
fi
[[ $# -gt 0 ]] || { echo "sops-one-key: no sops arguments" >&2; exit 64; }

if [[ -n "${key_file}" ]]; then
  [[ -r "${key_file}" ]] || { echo "sops-one-key: cannot read key file ${key_file}" >&2; exit 65; }
  key_file="$(cd "$(dirname "${key_file}")" && pwd)/$(basename "${key_file}")"
else
  [[ -n "${SOPS_AGE_KEY:-}" ]] || { echo "sops-one-key: name a key: SOPS_AGE_KEY or --key-file" >&2; exit 65; }
fi

# Found before HOME changes: sops is often in the account's ~/.local/bin.
sops_bin="$(PATH="${PATH}:${HOME:-}/.local/bin" command -v sops || true)"
[[ -n "${sops_bin}" ]] || { echo "sops-one-key: sops not found" >&2; exit 66; }

scratch="$(mktemp -d)"
trap 'rm -rf -- "${scratch}"' EXIT

# Not exec: the scratch folder is removed after sops returns.
if [[ -n "${key_file}" ]]; then
  env -u SOPS_AGE_KEY -u SOPS_AGE_KEY_FILE -u SOPS_AGE_KEY_CMD \
    -u SOPS_AGE_SSH_PRIVATE_KEY_FILE -u SOPS_AGE_SSH_PRIVATE_KEY_CMD \
    HOME="${scratch}" XDG_CONFIG_HOME="${scratch}" SOPS_AGE_KEY_FILE="${key_file}" \
    "${sops_bin}" "$@"
else
  env -u SOPS_AGE_KEY_FILE -u SOPS_AGE_KEY_CMD \
    -u SOPS_AGE_SSH_PRIVATE_KEY_FILE -u SOPS_AGE_SSH_PRIVATE_KEY_CMD \
    HOME="${scratch}" XDG_CONFIG_HOME="${scratch}" \
    "${sops_bin}" "$@"
fi
