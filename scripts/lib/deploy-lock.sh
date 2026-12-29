# shellcheck shell=bash
# scripts/lib/deploy-lock.sh — the one host lock taken by every script that
# deploys to the box or rehearses against its live state: scripts/deploy.sh,
# scripts/deploy-openclaw.sh and scripts/deploy-project.sh (each through scripts/lib/deploy-common.sh), and
# scripts/rehearse-openclaw-bump.sh.
#
# Sourced, never executed; sourcing only defines.
#
# A host lock, not a shared GitHub concurrency group: GitHub keeps one pending
# run per group and cancels it when another run queues, whatever
# cancel-in-progress says. When the bump rehearsal shared deploy.yml's group, a
# pull request's rehearsal cancelled main's pending Deploy run 51739410984 and
# nothing red said so. Each workflow keeps a group of its own
# (scripts/tests/test_workflow_concurrency.py); this lock orders runs of
# different workflows, and runs by hand on the box.
#
# The lock is an flock on one file, held on fd 9 until the process exits or
# calls deploy_lock_release. The deploy scripts hold it to the end. The bump
# rehearsal releases it once it has copied the live state, so a deploy waits for
# that copy, not for the whole rehearsal (an hour at its job's cap).
# deploy.sh re-execs itself after its git pull: the fd survives the exec, and
# LIFEKIT_DEPLOY_LOCK_HELD stops the second pass from waiting on its own lock.
# A child inherits fd 9 as well, so a background process left running past the
# script would keep the lock held. While held, the file names its holder for
# whoever waits. A wait past LIFEKIT_DEPLOY_LOCK_WAIT seconds (default 3600)
# exits 1 before the script has started its work, instead of queueing forever.

DEPLOY_LOCK_FILE="${LIFEKIT_DEPLOY_LOCK:-${LIFEKIT_STATE_DIR_HOST:-/var/lib/lifekit}/deploy.lock}"
deploy_lock_acquire() {
  [[ -z "${LIFEKIT_DEPLOY_LOCK_HELD:-}" ]] || return 0
  local wait="${LIFEKIT_DEPLOY_LOCK_WAIT:-3600}" holder
  mkdir -p "$(dirname "${DEPLOY_LOCK_FILE}")" 2>/dev/null || true
  if ! exec 9>>"${DEPLOY_LOCK_FILE}"; then
    printf 'deploy lock: cannot open %s as %s\n' "${DEPLOY_LOCK_FILE}" "$(id -un)" >&2
    exit 1
  fi
  if ! flock -n 9; then
    holder="$(cat "${DEPLOY_LOCK_FILE}" 2>/dev/null || true)"
    printf 'deploy lock: waiting up to %ss for %s, held by %s\n' \
      "${wait}" "${DEPLOY_LOCK_FILE}" "${holder:-another deploy or rehearsal}" >&2
    if ! flock -w "${wait}" 9; then
      printf 'deploy lock: %s stayed held for %ss; %s did not start\n' \
        "${DEPLOY_LOCK_FILE}" "${wait}" "${0##*/}" >&2
      exit 1
    fi
  fi
  printf '%s pid %s%s since %s\n' "${0##*/}" "$$" "${GITHUB_RUN_ID:+ (run ${GITHUB_RUN_ID})}" \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"${DEPLOY_LOCK_FILE}"
  export LIFEKIT_DEPLOY_LOCK_HELD=1
  DEPLOY_LOCK_TAKEN=1
}

# Releases only a lock this shell took. One it inherited through
# LIFEKIT_DEPLOY_LOCK_HELD shares its parent's open file, so unlocking fd 9 here
# would release the parent's lock while the parent still works. The unlock comes
# before the close because a child started under the lock may still hold a copy
# of fd 9, and the lock lasts until every copy is closed.
deploy_lock_release() {
  [[ -n "${DEPLOY_LOCK_TAKEN:-}" ]] || return 0
  flock -u 9
  exec 9>&-
  unset LIFEKIT_DEPLOY_LOCK_HELD DEPLOY_LOCK_TAKEN
}
