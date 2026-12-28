#!/bin/sh
# openclaw-door.sh - the gateway image's `openclaw` (/usr/local/bin/openclaw):
# on the live gateway it refuses a command that would put a test into the
# owner's chat, and runs every other command unchanged (docs/runbook.md, "Proof
# runs").
#
# A forced run of a live automation, a turn in an agent's own session and a
# message sent by hand all deliver to the owner's real chat. With
# OPENCLAW_LIVE_DOOR=on, which compose sets on the live gateway and its cli
# service only, this refuses them, naming the proof that reaches no chat:
#
#   cron|automations run <id>   unless --due (the run the schedule would make),
#                               the job is a proof job (name proof-...), or its
#                               latest run failed at the MCP start and so sent
#                               nothing (the runbook's "MCP-start failures"
#                               re-run)
#   agent ...                   unless its session is a proof session
#                               (--session-id proof-|probe|deploy-smoke...) and
#                               it asks for no delivery (--deliver, --to,
#                               --channel, --reply-*); `agent exec` always
#   message <action>            every action but read, search, pins, reactions
#                               and permissions, unless --dry-run
#   system event                unless --session-key names a proof session
#
# OPENCLAW_LIVE_RUN=owner-asked lets a command through, for a live run the owner
# asked for in their own words. Any --help passes. Exit 77 is a refusal.
set -u
REAL=${OPENCLAW_DOOR_REAL:-/app/openclaw.mjs}

[ "${OPENCLAW_LIVE_DOOR:-}" = on ] || exec "$REAL" "$@"
for a in "$@"; do
  case $a in -h | --help) exec "$REAL" "$@" ;; esac
done
if [ "${OPENCLAW_LIVE_RUN:-}" = owner-asked ]; then
  echo "openclaw: OPENCLAW_LIVE_RUN=owner-asked: a live command on the owner's gateway" >&2
  exec "$REAL" "$@"
fi

# The session names the gateway's proof rule holds back (intake-door, proof-run.js).
proof_name() {
  case $1 in
    proof | proof[-_.:]* | probe | probe[-_.:]* | deploy-smoke | deploy-smoke[-_.:]*) return 0 ;;
  esac
  return 1
}
# --session-key takes agent:<id>:<key>, or a key scoped to --agent.
proof_key() {
  k=$1
  case $k in
    agent:*:*)
      k=${k#agent:}
      k=${k#*:}
      ;;
  esac
  proof_name "${k#explicit:}"
}

refuse() { # what, how to prove it instead
  printf '%s\n' \
    "openclaw: refused on the live gateway: $1." \
    "  That reaches the owner's real chat. $2" \
    "  Only for a live run the owner asked for in their own words: docker exec -e OPENCLAW_LIVE_RUN=owner-asked ..." \
    "  lifekit-stack docs/runbook.md, \"Proof runs\"" >&2
  exit 77
}
TURN_PROOF="Prove it with scripts/openclaw-proof.sh turn [--agent <id>] <message>: the gateway delivers nothing from its proof session."

# read_cli name|mcp-start: on `cron get` output, print the job's name; on `cron
# runs` output, exit 0 when its first entry failed as the claude-cli runtime
# started without the OpenClaw MCP server. Such a run ends before any tool, the
# message tool included, so it sent nothing (docs/runbook.md, "MCP-start
# failures"). The CLI may print log lines around its JSON.
read_cli() {
  python3 -c '
import json, sys
mode, text = sys.argv[1], sys.stdin.read()
dec, i = json.JSONDecoder(), 0
while (i := text.find("{", i)) != -1:
    try:
        obj, end = dec.raw_decode(text, i)
    except ValueError:
        i += 1
        continue
    i = end
    if not isinstance(obj, dict):
        continue
    if mode == "name":
        job = obj.get("job", obj)
        if isinstance(job, dict) and isinstance(job.get("name"), str):
            print(job["name"])
            sys.exit(0)
    elif isinstance(obj.get("entries"), list):
        last = (obj["entries"] or [{}])[0]
        failed = last.get("status") == "error"
        sys.exit(0 if failed and "started without the OpenClaw MCP server" in str(last.get("error")) else 1)
sys.exit(1)' "$1"
}

check_cron_run() {
  id='' conn=''
  while [ $# -gt 0 ]; do
    case $1 in
      --due) return 0 ;;
      --url | --port | --token | --password)
        [ $# -ge 2 ] || break
        conn="$conn $1 $2"
        shift 2
        ;;
      --poll-interval | --timeout | --wait-timeout)
        [ $# -ge 2 ] || break
        shift 2
        ;;
      --url=* | --port=* | --token=* | --password=*)
        conn="$conn $1"
        shift
        ;;
      -*) shift ;;
      *)
        [ -n "$id" ] || id=$1
        shift
        ;;
    esac
  done
  [ -n "$id" ] || return 0
  # $conn holds whole option words the caller gave, none with a space.
  # shellcheck disable=SC2086
  name=$("$REAL" cron get "$id" --json $conn 2>/dev/null | read_cli name) ||
    refuse "cron run $id: the automation could not be read, so it may be a live one" \
      "Prove an automation with scripts/openclaw-proof.sh row <id>: it runs a copy that delivers nowhere."
  case $name in proof-*) return 0 ;; esac
  # shellcheck disable=SC2086
  if "$REAL" cron runs "$id" --limit 1 --sort desc --json $conn 2>/dev/null | read_cli mcp-start; then
    echo "openclaw: a re-run of $name ($id), whose latest run failed at the MCP start and sent nothing (docs/runbook.md, \"MCP-start failures\")" >&2
    return 0
  fi
  refuse "cron run of the live automation $name ($id)" \
    "Prove it with scripts/openclaw-proof.sh row $id, which runs a copy that delivers nowhere, or let its schedule run it (cron run --due)."
}

check_agent() {
  session=''
  [ "${1:-}" != exec ] || refuse "agent exec, a headless turn with the gateway's channels" "$TURN_PROOF"
  while [ $# -gt 0 ]; do
    case $1 in
      --deliver) refuse "agent --deliver" "$TURN_PROOF" ;;
      --to | -t | --channel | --reply-to | --reply-channel | --reply-account | \
        --to=* | --channel=* | --reply-to=* | --reply-channel=* | --reply-account=*)
        refuse "agent ${1%%=*}, a turn routed to a chat" "$TURN_PROOF"
        ;;
      --session-id | --session-key)
        [ $# -ge 2 ] || break
        if { [ "$1" = --session-id ] && proof_name "$2"; } || { [ "$1" = --session-key ] && proof_key "$2"; }; then
          session=proof
        else
          session=live
        fi
        shift 2
        ;;
      --session-id=*) if proof_name "${1#*=}"; then session=proof; else session=live; fi; shift ;;
      --session-key=*) if proof_key "${1#*=}"; then session=proof; else session=live; fi; shift ;;
      --agent | --message | -m | --message-file | --model | --thinking | --timeout | --verbose)
        [ $# -ge 2 ] || break
        shift 2
        ;;
      *) shift ;;
    esac
  done
  case $session in
    proof) return 0 ;;
    live) refuse "agent turn in a session that is not a proof session (proof-, probe, deploy-smoke)" "$TURN_PROOF" ;;
    *) refuse "agent turn in the agent's own session, the owner's chat" "$TURN_PROOF" ;;
  esac
}

check_message() {
  prev='' action=''
  for a in "$@"; do
    # --dry-run prints the payload and sends nothing. Right after an option it may be that
    # option's value (--message --dry-run sends the words "--dry-run"), so it counts only after a
    # word or an --option=value.
    case $prev in -*=* | [!-]* | '') [ "$a" != --dry-run ] || return 0 ;; esac
    case $a in -*) ;; *) [ -n "$action" ] || action=$a ;; esac
    prev=$a
  done
  case $action in
    '' | read | search | pins | reactions | permissions) return 0 ;;
  esac
  refuse "message $action" "A proof sends no message: prove what an agent would send with scripts/openclaw-proof.sh turn, or add --dry-run."
}

check_system_event() {
  while [ $# -gt 0 ]; do
    case $1 in
      --session-key)
        [ $# -ge 2 ] && proof_key "$2" && return 0
        break
        ;;
      --session-key=*)
        proof_key "${1#*=}" && return 0
        break
        ;;
      *) shift ;;
    esac
  done
  refuse "system event outside a proof session: it wakes the agent's own session" "$TURN_PROOF"
}

# A function's shifts leave the script's own arguments whole for the exec below.
door() {
  while [ $# -gt 0 ]; do
    case $1 in
      --container | --log-level | --profile)
        [ $# -ge 2 ] || return 0
        shift 2
        ;;
      -*) shift ;;
      *) break ;;
    esac
  done
  [ $# -gt 0 ] || return 0
  case $1 in
    cron | automations) [ "${2:-}" = run ] && shift 2 && check_cron_run "$@" ;;
    agent) shift && check_agent "$@" ;;
    message) shift && check_message "$@" ;;
    system) [ "${2:-}" = event ] && shift 2 && check_system_event "$@" ;;
  esac
  return 0
}

door "$@"
exec "$REAL" "$@"
