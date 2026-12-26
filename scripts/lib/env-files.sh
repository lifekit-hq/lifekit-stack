# shellcheck shell=bash
# scripts/lib/env-files.sh - where a reader's env file is. Sourced, never
# executed; Python readers call it through `bash -c`.
#
# env_file_of <name> prints the path of the env file
# scripts/secrets/render-stack-env.sh writes for <name>, a compose project or
# offbox-backup (scripts/secrets/env-files.txt names them):
# ${LIFEKIT_SECRETS_DIR:-/srv/lifekit-secrets}/env/<name>.env.
#
# Until the first render after the split, a host has only the one shared
# stack.env the earlier render wrote; while <name>'s own file is missing and
# that file exists, it prints stack.env, which holds every key the own file
# would. The render removes stack.env, so after it no reader falls back.
env_file_of() {
  local dir="${LIFEKIT_SECRETS_DIR:-/srv/lifekit-secrets}"
  local own="${dir}/env/$1.env"
  if [[ ! -e "${own}" && -e "${dir}/stack.env" ]]; then
    printf '%s\n' "${dir}/stack.env"
  else
    printf '%s\n' "${own}"
  fi
}
