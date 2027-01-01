# shellcheck shell=bash
# scripts/lib/openclaw-session-delete.sh - delete a check's own session once the
# check ends, so no check leaves a chat in the agent's session list.
#
# Sourced, never executed. The checks that need a real agent turn (the deploy
# smoke turn, `openclaw-proof.sh turn`, auth-mode.sh's verification turn) each run
# it in a session of their own, and the Control UI lists every such session as a
# chat of that agent until it is deleted. This deletes it with the gateway's own
# `openclaw sessions delete`, the operation the Control UI's delete runs: the
# entry leaves the list and the transcript goes to an archive that
# session.maintenance's resetArchiveRetention removes later (docs/runbook.md).
# Memory search never reads it: it indexes transcripts only with
# memory.search.experimental.sessionMemory, which the config leaves off.
#
#   openclaw_session_delete AGENT KEY CMD...
#
# CMD is the caller's way to the gateway's `openclaw` (a docker exec, a function).
# KEY is the full session key; an explicit --session-id <id> is keyed
# agent:<agent>:explicit:<id>. Returns 0 when the session is gone, including
# when the turn never created it; otherwise prints one line on stdout naming the
# session, why, and the command that deletes it, and returns 1. On OpenClaw
# 2026.12.14 the delete also ends a turn still running in the session, so it
# needs no wait after a turn that timed out.

openclaw_session_delete() {
  local agent="$1" key="${2,,}" out why
  shift 2
  # Exits 1 for a key it did not find, so its answer is read, not its status.
  out="$("$@" sessions delete "${key}" --agent "${agent}" --yes --json 2>&1)" || true
  why="$(openclaw_session_delete_verdict "${key}" <<<"${out}")"
  [[ "${why}" != gone ]] || return 0
  printf "could not delete the session %s (%s); it stays in %s's chat list until: openclaw sessions delete %s --agent %s --yes\n" \
    "${key}" "${why}" "${agent}" "${key}" "${agent}"
  return 1
}

# The CLI's --json answer on stdin (log lines may come around it) -> "gone", or
# why the session is not.
openclaw_session_delete_verdict() {
  python3 -I -c '
import json, sys
key, text = sys.argv[1], sys.stdin.read()
dec, i = json.JSONDecoder(), 0
while (i := text.find("{", i)) != -1:
    try:
        answer, end = dec.raw_decode(text, i)
    except ValueError:
        i += 1
        continue
    if isinstance(answer, dict) and ("results" in answer or "error" in answer):
        break
    i = end
else:
    lines = [line for line in text.strip().splitlines() if line.strip()]
    print("no answer from openclaw sessions delete: " + (lines[-1][-300:] if lines else "no output"))
    sys.exit(0)
# A key it found comes back as stored (lowercased), one it did not as asked.
result = next((r for r in answer.get("results") or [] if str(r.get("key")).lower() == key), None)
if result and result.get("status") in ("deleted", "not_found"):
    print("gone")
elif result:
    print(str(result.get("error") or result.get("status")).splitlines()[0][:300])
else:
    print(str((answer.get("error") or {}).get("message") or "no result for the key").splitlines()[0][:300])' "$1"
}
