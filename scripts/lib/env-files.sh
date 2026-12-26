# shellcheck shell=bash
# scripts/lib/env-files.sh - where a reader's env file is. Sourced, never
# executed; Python readers call it through `bash -c`.
#
# env_file_of <name> prints the path of the env file
# scripts/secrets/render-stack-env.sh writes for <name>, a compose project or
# offbox-backup (scripts/secrets/env-files.txt names them):
# ${LIFEKIT_SECRETS_DIR:-/srv/lifekit-secrets}/env/<name>.env. The file may
# not exist; each deploy checks for it (deploy_require_env_file), which names
# the render as the fix.
env_file_of() {
  printf '%s\n' "${LIFEKIT_SECRETS_DIR:-/srv/lifekit-secrets}/env/$1.env"
}
