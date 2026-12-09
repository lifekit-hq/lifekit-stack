#!/usr/bin/env bash
# scripts/lib/deploy-state.sh - how the last deploy ended, for the fleet page
# (issue 844). Sourced by deploy.sh.
#
# A deploy ends in one of three states:
#   ok               every assertion passed and no host installer is pending
#   needs-host-step  everything the deploy owns passed, but a host installer
#                    has not run since its component changed on main or was
#                    never stamped: a root `install-*.sh` the deploy cannot run,
#                    or a no-root one that did not complete in this deploy
#                    (issue 845); it lists the exact commands and ends exit 0
#   failed           a post-deploy assertion failed, or the deploy died mid-way
#
# deploy_state_write <state> [<steps.json> [<failure> ...]] records it, atomically, in
# $LIFEKIT_DEPLOY_STATE (default /var/lib/lifekit/deploy-state.json), as
#   {"state", "commit", "at" (epoch), "steps": [{component, why, kind, command}],
#    "failures": ["..."]}
# The fleet publisher reads it (scripts/fleet-publisher/fleet_status.py,
# FLEET_DEPLOY_STATE): `needs-host-step` is a stalled row until the next deploy
# rewrites the file. A write that cannot happen warns and never fails the
# deploy: the state is a report about the deploy, not part of it.

DEPLOY_STATE_FILE="${LIFEKIT_DEPLOY_STATE:-/var/lib/lifekit/deploy-state.json}"

deploy_state_write() {
  local state="$1" steps="${2:-}" commit tmp
  shift $(($# > 1 ? 2 : 1))
  commit="$(git -C "${REPO_DIR:-.}" rev-parse --verify --quiet 'HEAD^{commit}' 2> /dev/null || true)"
  tmp="$(mktemp "${DEPLOY_STATE_FILE}.XXXXXX" 2> /dev/null)" || {
    warn "deploy state: cannot write ${DEPLOY_STATE_FILE} as $(id -un); the fleet page keeps the previous state"
    return 0
  }
  if python3 - "${state}" "${commit}" "${steps}" "$@" > "${tmp}" << 'PY'
import json
import sys
import time

state, commit, steps_path, *failures = sys.argv[1:]
steps = []
if steps_path:
    try:
        with open(steps_path) as f:
            steps = json.load(f)
    except (OSError, ValueError):
        steps = []
print(
    json.dumps(
        {
            "state": state,
            "commit": commit,
            "at": int(time.time()),
            "steps": steps,
            "failures": failures,
        }
    )
)
PY
  then
    chmod 644 "${tmp}"
    mv -f "${tmp}" "${DEPLOY_STATE_FILE}" || {
      rm -f "${tmp}"
      warn "deploy state: cannot replace ${DEPLOY_STATE_FILE}"
    }
  else
    rm -f "${tmp}"
    warn "deploy state: could not render the state record"
  fi
  return 0
}
