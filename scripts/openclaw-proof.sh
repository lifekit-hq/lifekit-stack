#!/usr/bin/env bash
# openclaw-proof.sh - prove an automation or an agent turn on the live gateway
# without a word reaching anyone's chat (docs/runbook.md, "Proof runs").
#
# A forced run of a live automation and a turn in an agent's own session both
# deliver to the owner's real chat. This runs the same work where the gateway
# delivers nothing: intake-door's proof rule holds back every delivery of a proof
# session or a proof- job (the reply, the message tool, an announce, an exec
# approval prompt), and the gateway's `openclaw` refuses the live paths
# (compose/openclaw-gateway/openclaw-door.sh).
#
# Usage (on the VPS host, as lifekit):
#   openclaw-proof.sh row <job-id|job-name>
#       Run a copy of the automation now: same agent, payload, model, tools and
#       session kind, named proof-<name>-<time>, delivering nowhere and with no
#       failure alert. Prints the run's status and the text it would have
#       delivered, then removes the copy. Exit 0 when the run ended ok. The copy
#       does the row's work: what the row records as sent or shown stays recorded.
#   openclaw-proof.sh turn [--agent <id>] [--timeout <s>] <message>
#       One turn in a new proof session (proof-<agent>-<time>), on the agent's own
#       model. Prints the reply, the tools it called and its tokens. A command the
#       turn left running whose exit wakes the session (an exec handed back as a
#       handle) gets its later turn waited for, and that turn's reply is printed
#       too. A stand-in button tap is a turn whose message is the tap's text, such
#       as "callback_data: brief:...". Then deletes the proof session, whatever the
#       turn did, so it leaves no chat in the agent's list. The exit code is the
#       CLI's, or 1 when the session could not be read, a woken turn had not ended
#       by the wait's limit or the session could not be deleted.
#
# Exit 2 is a usage error; any other failure exits 1 with a plain reason.
#
# Both print what the gateway held back from a chat during the proof (the
# intake-door plugin keeps its text, not the chat it was for), then delete it.
#
# Env overrides:
#   OPENCLAW_PROOF_WAIT   how long `row` waits for its run (default: 15m)
#   OPENCLAW_PROOF_FOLLOW seconds `turn` waits, at most, for the turns its
#                         commands' exit wakes (default: the commands' own time
#                         limit plus --timeout)
#   OPENCLAW_PROOF_POLL   seconds between reads of the session while it waits
#                         (default: 10)
#   OPENCLAW_PROOF_HELD   the plugin's held-back dir inside the gateway
#                         (default: /home/node/.openclaw/proof-held)
set -euo pipefail
# The production gateway container, never a second labelled one (issue 716).
# shellcheck source=scripts/lib/openclaw-gateway.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/openclaw-gateway.sh"
# shellcheck source=scripts/lib/openclaw-session-delete.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/openclaw-session-delete.sh"

DOCKER="${DOCKER:-docker}"
WAIT="${OPENCLAW_PROOF_WAIT:-15m}"
FOLLOW="${OPENCLAW_PROOF_FOLLOW:-}"
POLL="${OPENCLAW_PROOF_POLL:-10}"
HELD="${OPENCLAW_PROOF_HELD:-/home/node/.openclaw/proof-held}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"

usage() {
  sed -n '/^# Usage/,/^# Exit 2/p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2
  exit 2
}
die() {
  echo "openclaw-proof: $*" >&2
  exit 1
}

gateway() {
  GATEWAY="$(openclaw_gateway_id)" || die "cannot pick the openclaw-gateway container"
  [ -n "$GATEWAY" ] || die "no running openclaw-gateway container in compose project openclaw"
}
oc() { "$DOCKER" exec "$GATEWAY" openclaw "$@"; }

# pick_json KEY: the first JSON object on stdin carrying KEY (the CLI may
# interleave log lines with its JSON).
pick_json() {
  python3 -c '
import json, sys
key, text = sys.argv[1], sys.stdin.read()
dec, i = json.JSONDecoder(), 0
while (i := text.find("{", i)) != -1:
    try:
        obj, end = dec.raw_decode(text, i)
    except ValueError:
        i += 1
        continue
    if isinstance(obj, dict) and key in obj:
        json.dump(obj, sys.stdout)
        sys.exit(0)
    i = end
sys.exit(1)' "$1"
}

# copy_params JOB STAMP: the cron.add params of the job's proof copy. It keeps
# what the run does and drops where it goes: delivery none, no failure alert, no
# routing key or owner conversation, a schedule a year out so only this script
# runs it. cron.add takes a closed set of fields (OpenClaw 2026.12.14,
# CronAddParamsSchema), and `cron get` adds read-only ones to the job, so the copy
# is built from the fields it keeps. Active hours and idle-only are left out, so
# the proof runs when it is asked for.
copy_params() {
  python3 - "$1" "$2" <<'PY'
import json, sys
from datetime import datetime, timedelta, timezone

job, stamp = json.loads(sys.argv[1]), sys.argv[2]
name = job.get("name") or job.get("id")
target = job.get("sessionTarget") or "isolated"
if target in ("main", "current"):
    agent = job.get("agentId") or "<id>"
    sys.exit(
        f"openclaw-proof: {name} runs in the agent's {target} session, the owner's chat; "
        f"prove its message with: openclaw-proof.sh turn --agent {agent} <message>"
    )
copy_name = f"proof-{name}-{stamp}"
KEPT = ("agentId", "sessionTarget", "wakeMode", "payload", "trigger", "cyberAccessProgram")
copy = {k: job[k] for k in KEPT if job.get(k) is not None}
copy.update(
    name=copy_name,
    displayName=f"Proof of {job.get('displayName') or name}",
    description=f"A proof copy of {name}, delivering nowhere; removed after its run "
    "(scripts/openclaw-proof.sh, lifekit-stack).",
    enabled=True,
    # Kept until its run is read; the script removes it.
    deleteAfterRun=False,
    # The gateway refuses a time more than 10 years away.
    schedule={"kind": "at", "at": (datetime.now(timezone.utc) + timedelta(days=365)).strftime("%Y-%m-%dT%H:%M:%SZ")},
    delivery={"mode": "none"},
    failureAlert=False,
)
# The gateway refuses a trigger on a one-time schedule (cron.add: a trigger needs
# every, cron or stream). A gated row's copy keeps its gate on a cron that is not
# due: 1 January 00:00 UTC, when the script has long removed it.
if job.get("trigger") is not None:
    copy["schedule"] = {"kind": "cron", "expr": "0 0 1 1 *", "tz": "UTC"}
# A session:<id> row keeps its own session between runs; the copy gets its own.
if target.startswith("session:"):
    copy["sessionTarget"] = "session:" + copy_name
print(json.dumps(copy))
PY
}

# run_verdict: the proof copy's last finished run from `cron runs --json` on
# stdin; exit 0 when it ended ok.
run_verdict() {
  python3 -c '
import json, re, sys
runs = [e for e in json.load(sys.stdin)["entries"] if e.get("action", "finished") == "finished"]
if not runs:
    print("no finished run of the proof copy was recorded")
    sys.exit(1)
run = max(runs, key=lambda e: e.get("ts") or 0)
status, delivery, took = run.get("status"), run.get("deliveryStatus"), run.get("durationMs")
print(f"run: status={status}, delivery={delivery}, took {took} ms")
error = run.get("error") or run.get("errorReason")
if error:
    # The gateway names chats in its errors; no chat id is printed.
    print("error: " + re.sub(r"-?\b\d{5,}\b", "<chat-id>", str(error)))
text = run.get("summary") or ""
print("text it would have delivered:\n" + text if text else "no text recorded for the run")
sys.exit(0 if status == "ok" else 1)'
}

# show_held NAME...: print and delete the held-back messages of these proofs
# (intake-door proof-run.js heldFile: job-<id>, session-<name>, lowercased).
show_held() {
  local name file lines=""
  for name in "$@"; do
    file="$HELD/${name,,}.jsonl"
    # shellcheck disable=SC2016 # $1 is expanded by the gateway's sh
    lines+="$("$DOCKER" exec "$GATEWAY" sh -c '[ ! -f "$1" ] || { cat "$1" && rm -f "$1"; }' sh "$file" 2>/dev/null || true)"$'\n'
  done
  python3 -c '
import json, sys
held = []
for line in sys.stdin.read().splitlines():
    try:
        held.append(json.loads(line))
    except ValueError:
        pass
if not held:
    print("held back from a chat: nothing")
    sys.exit(0)
print(f"held back from a chat: {len(held)}")
for m in held:
    channel, at, text = m.get("channel"), m.get("at"), m.get("content")
    print(f"--- to {channel} at {at}")
    print(text if text is not None else "(no text)")' <<<"$lines"
}

# follow_woken KEY TIMEOUT: wait for the turns that the exit of a command
# the proof's turn left running wakes in its session, and print their replies.
# An exec still going when its wait ends returns a handle, and the agent answers
# in the turn its exit starts (docs/runbook.md, "Watching a video"), after the
# CLI has returned. The handles are in chat.history, which also reads a Claude
# CLI transcript; the exit notices only in sessions.get, the gateway's own
# transcript, which chat.history hides them from.
follow_woken() {
  python3 - "$DOCKER" "$GATEWAY" "$1" "$2" "$FOLLOW" "$POLL" <<'PY'
import json, re, subprocess, sys, time

docker, gateway, key, turn_timeout, follow, poll = sys.argv[1:7]
# OpenClaw 2026.12.14's exec result for a handle whose exit wakes the
# conversation, and its exit notice, labelled with the handle's first 8
# characters (dist bash-tools.exec-support and bash-tools.exec-notify).
RUNNING = re.compile(
    r"Command still running \(session ([^,()\s]+), pid [^)]*\)"
    r"(?:, times out in ((?:\d+[dhms])+))?\. Its exit wakes this conversation"
)
NOTICE = re.compile(r"^Exec [a-z ]+ \(([^,()\n]+), [^()\n]*\)", re.M)
UNITS = {"d": 86400, "h": 3600, "m": 60, "s": 1}
# tools.exec.timeoutSeconds' default, for a handle that names no time limit.
EXEC_DEFAULT_S = 1800


def read(method, params):
    r = subprocess.run(
        [docker, "exec", gateway, "openclaw", "gateway", "call", method,
         "--params", json.dumps(params), "--json"],
        capture_output=True, text=True,
    )
    dec, text, i = json.JSONDecoder(), r.stdout, 0
    while (i := text.find("{", i)) != -1:
        try:
            obj, end = dec.raw_decode(text, i)
        except ValueError:
            i += 1
            continue
        if isinstance(obj, dict) and "messages" in obj:
            return obj
        i = end
    lines = (r.stderr or r.stdout).strip().splitlines()
    raise RuntimeError(f"{method}: {lines[-1] if lines else 'no reply'}")


def texts(content):
    if isinstance(content, str):
        yield content
        return
    for part in content or []:
        if part.get("type") == "text":
            yield part.get("text") or ""
        elif part.get("type") == "tool_result":
            yield from texts(part.get("content"))


def results(messages):
    # A Claude CLI turn keeps a tool's result as a tool_result part; the
    # gateway's own runtime as a toolResult message.
    for m in messages:
        if m.get("role") == "toolResult":
            yield from texts(m.get("content"))
        elif isinstance(m.get("content"), list):
            for part in m["content"]:
                if part.get("type") == "tool_result":
                    yield from texts(part.get("content"))


def handles(history):
    for text in results(history["messages"]):
        yield from RUNNING.findall(text)


def woken(messages):
    # Each exit notice, the run that started its commands, and the last reply
    # after it.
    turns = []
    for m in messages:
        provenance = m.get("provenance") or {}
        if provenance.get("sourceTool") == "exec":
            body = "\n".join(texts(m.get("content")))
            turns.append({"notices": [x.group(0) for x in NOTICE.finditer(body)],
                          "labels": NOTICE.findall(body),
                          "launcher": provenance.get("runId"), "reply": None})
        elif turns and m.get("role") == "assistant":
            text = "\n".join(t for t in texts(m.get("content")) if t.strip())
            if text:
                turns[-1]["reply"] = text
    return turns


start = time.monotonic()
limits = {}
try:
    history = read("chat.history", {"sessionKey": key, "limit": 200})
except RuntimeError as e:
    sys.exit(f"openclaw-proof: could not read the proof session, so no reply a command's exit wakes is shown: {e}")
while True:
    for handle, left in handles(history):
        if handle in limits:
            continue
        exec_s = sum(int(n) * UNITS[u] for n, u in re.findall(r"(\d+)([dhms])", left)) or EXEC_DEFAULT_S
        limits[handle] = int(time.monotonic() - start) + exec_s + int(turn_timeout)
        limit = int(follow) if follow else max(limits.values())
        print(f"still running: {handle}, whose exit wakes the session; "
              f"waiting for that turn, at most {limit} s", flush=True)
    if not limits:
        sys.exit(0)
    limit = int(follow) if follow else max(limits.values())
    try:
        # The transcript before the session's state: a woken turn whose notice
        # the transcript shows has ended once the later state says so.
        turns = woken(read("sessions.get", {"key": key, "limit": 200})["messages"])
        history = read("chat.history", {"sessionKey": key, "limit": 200})
        error = None
    except RuntimeError as e:
        turns, error = [], e
    exited = {label for t in turns for label in t["labels"]}
    pending = [h for h in limits if h[:8] not in exited]
    info = history.get("sessionInfo") or {}
    # A woken turn may leave a command of its own running, whose exit wakes
    # another.
    if (not error and not pending and turns and not info.get("hasActiveRun")
            and info.get("lastRunId") != turns[-1]["launcher"]
            and all(h in limits for h, _ in handles(history))):
        # Its reply may have come after the transcript was read.
        try:
            turns = woken(read("sessions.get", {"key": key, "limit": 200})["messages"])
        except RuntimeError:
            pass
        for t in turns:
            print("woken by: " + "; ".join(t["notices"]))
            print("reply:")
            print(t["reply"] or "(no reply text)")
        sys.exit(0)
    if time.monotonic() - start >= limit:
        why = f" ({error})" if error else ""
        sys.exit(f"openclaw-proof: no turn woken by the exit of {', '.join(pending or limits)} "
                 f"had ended in {limit} s{why}; OPENCLAW_PROOF_FOLLOW=<seconds> waits longer")
    time.sleep(float(poll))
PY
}

SESSION_AGENT="" SESSION_KEY=""
remove_session() {
  local why
  [ -n "$SESSION_KEY" ] || return 0
  if why="$(openclaw_session_delete "$SESSION_AGENT" "$SESSION_KEY" oc)"; then
    echo "deleted: proof session $SESSION_KEY"
  else
    echo "openclaw-proof: $why" >&2
    exit 1
  fi
}

COPY_ID=""
remove_copy() {
  [ -n "$COPY_ID" ] || return 0
  if oc cron rm "$COPY_ID" --json >/dev/null 2>&1; then
    echo "removed: proof copy $COPY_ID"
  else
    echo "openclaw-proof: could not remove the proof copy $COPY_ID; remove it with: docker exec $GATEWAY openclaw cron rm $COPY_ID" >&2
  fi
}

cmd_row() {
  if [ $# -ne 1 ] || [ -z "$1" ]; then usage; fi
  local want="$1" job params out runs verdict rc=0
  gateway
  if ! job="$(oc cron get "$want" --json 2>/dev/null | pick_json name)"; then
    job="$(oc cron list --all --json 2>/dev/null | pick_json jobs | python3 -c '
import json, sys
hits = [j for j in json.load(sys.stdin)["jobs"] if j.get("name") == sys.argv[1]]
if len(hits) != 1:
    sys.exit(1)
json.dump(hits[0], sys.stdout)' "$want")" || die "no automation with the id or name '$want'"
  fi
  params="$(copy_params "$job" "$STAMP")" || exit 1

  out="$(oc gateway call cron.add --params "$params" --json 2>&1)" ||
    die "could not add the proof copy: $(pick_json error <<<"$out" | python3 -c 'import json, sys; print(json.load(sys.stdin)["error"].get("message"))' 2>/dev/null || tail -n 3 <<<"$out")"
  COPY_ID="$(pick_json id <<<"$out" | python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])' 2>/dev/null)" ||
    die "the gateway added no proof copy it named: $(tail -n 3 <<<"$out")"
  trap remove_copy EXIT
  echo "proof copy: $COPY_ID of $(python3 -c 'import json, sys; j = json.loads(sys.argv[1]); print(j.get("name"), "(" + str(j.get("id")) + ")")' "$job"), delivering nowhere"

  # The run's own outcome is read from its history below, so a wait that ends
  # first (a long run) still reports what the history holds.
  oc cron run "$COPY_ID" --wait --wait-timeout "$WAIT" --json >/dev/null 2>&1 || true
  runs="$(oc cron runs "$COPY_ID" --json 2>&1)" || die "could not read the run of $COPY_ID: $(tail -n 3 <<<"$runs")"
  verdict="$(pick_json entries <<<"$runs" | run_verdict)" || rc=$?
  [ -n "$verdict" ] || die "could not read the run history of $COPY_ID"
  echo "$verdict"
  show_held "job-$COPY_ID" "session-$(python3 -c 'import json, sys; print(json.loads(sys.argv[1])["name"])' "$params")"
  # Only the delivery is held back: the copy ran the row's own tools and scripts.
  echo "note: the copy did the row's work; whatever it recorded as sent or shown (a ledger, a shown list) stays recorded, though no chat got it"
  return "$rc"
}

cmd_turn() {
  local agent=kit timeout=300 message="" session out rc=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --agent | --timeout)
        [ $# -ge 2 ] || usage
        case "$1" in
          --agent) agent="$2" ;;
          --timeout) timeout="$2" ;;
        esac
        shift 2
        ;;
      --)
        shift
        message="$*"
        break
        ;;
      -*) usage ;;
      *)
        message="$*"
        break
        ;;
    esac
  done
  [ -n "${message//[[:space:]]/}" ] || usage
  [[ "$agent" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || die "not an agent id: $agent"
  gateway
  session="proof-${agent}-${STAMP}"
  echo "proof turn: agent $agent, session $session (the gateway delivers nothing from it)"
  [[ "$timeout" =~ ^[0-9]+$ ]] || die "not a number of seconds: $timeout"
  # The gateway keys an explicit session id lowercased.
  SESSION_AGENT="$agent" SESSION_KEY="agent:${agent}:explicit:${session,,}"
  trap remove_session EXIT
  local -a args=(agent --agent "$agent" --session-id "$session" --timeout "$timeout" --json)
  # The gateway holds back a proof session's exec approval prompt, so a command
  # that needs one waits for an answer nobody is asked for, past the CLI's own
  # --timeout. `timeout` inside the container ends the CLI, and the gateway then
  # denies the approval; one outside would leave the CLI running.
  out="$("$DOCKER" exec "$GATEWAY" timeout "$((timeout + 30))" openclaw "${args[@]}" -m "$message" 2>&1)" || rc=$?
  if [ "$rc" = 124 ]; then
    echo "openclaw-proof: the turn did not end in $((timeout + 30)) s. A command that needs an exec approval waits in a proof turn, since its prompt reaches no chat; prove it with openclaw-proof.sh row, where an automation run denies it at once." >&2
    return 1
  fi
  pick_json result <<<"$out" | python3 -c '
import json, sys
result = json.load(sys.stdin).get("result") or {}
meta = result.get("meta") or {}
texts = [p["text"] for p in result.get("payloads") or [] if p.get("text")]
print("reply:")
print("\n".join(texts) or meta.get("finalAssistantVisibleText") or "(no reply text)")
tools = (meta.get("toolSummary") or {}).get("tools") or []
if tools:
    print("tools called: " + ", ".join(tools))
usage = (meta.get("agentMeta") or {}).get("usage") or {}
total = usage.get("total")
if total is not None:
    parts = [f"{name} {usage.get(key, 0)}" for name, key in
             (("input", "input"), ("output", "output"), ("cache read", "cacheRead"), ("cache write", "cacheWrite"))]
    print("tokens: " + ", ".join(parts) + f"; total {total}")' || tail -n 20 <<<"$out"
  follow_woken "$SESSION_KEY" "$timeout" || rc=$?
  show_held "session-$session"
  return "$rc"
}

[ $# -ge 1 ] || usage
sub="$1"
shift
case "$sub" in
  row) cmd_row "$@" ;;
  turn) cmd_turn "$@" ;;
  *) usage ;;
esac
