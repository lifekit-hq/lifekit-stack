#!/usr/bin/env bash
# ensure-ai-brief.sh — idempotently declare Kit's weekly AI brief (issue 1077):
# one scheduled agent turn, Monday 08:30 Europe/Dublin, that reads the last 7
# days of scout candidates, keeps at most 8 judged by the shared scout contract
# (system/ideas-scout.md) and the lens pages, and sends them, grouped under four topics
# with the candidates' own links, as one short card
# with buttons (docs/message-format.md, "Agent cards") on Kit's `default` account. An empty week replies NO_REPLY, so nothing
# is sent. The prompt is scripts/cron/messages/ai-brief.md.
#
# The candidates reach the gateway through /var/lib/lifekit/state/scout-candidates
# (scripts/scout/scout-fetch.sh copies them; the gateway mounts that directory
# read-only into Kit's workspace). The deploy creates it
# (scripts/deploy-openclaw.sh); without it this script installs nothing.
#
# Tools: read (the candidates and the vault pages), exec and message (the card:
# card.py builds it, message sends it to the run's own target). No web_fetch.
# Known exposure, accepted by the captain's choice to keep the card and its tools (review of LIS-487): exec carries all of Kit's
# exec grants (scripts/agents/manifest.yaml: summarize on a public address, read-only
# gh, card.py), and Kit's workspace holds the vault-page copies and daily notes, so
# an injected feed title could move workspace text out through those. Kit's read
# once opened gateway config (issue 1094); its file tools are now confined to its
# workspace (test_kits_file_tools_are_confined), which does not cover this. An
# existing live row with another set is converged by the `cron edit --tools` below,
# and the read-back refuses any other set.
#
# Why a script and not config: cron jobs live in the gateway's SQLite state,
# not in openclaw.json — same split as the other ensure-*.sh scripts. This
# script IS the git-side installer of the row scripts/cron/manifest.yaml declares.
#
# Fail closed: after converging, the live row is re-read and the script exits 1
# (naming the field) unless it matches the declaration.
#
# Run on the VPS host as lifekit, from the repo checkout (the deploy does):
#   /srv/lifekit-stack/scripts/ensure-ai-brief.sh
#
# Env overrides:
#   AI_BRIEF_MODEL    the job's model (default: the repo's cron model)
#   AI_BRIEF_CHAT     owner Telegram chat id for delivery and the failure alert
#                     (default: LIFEKIT_TELEGRAM_CHAT from ENV_FILE)
#   SCOUT_SHARE_DIR   the candidates directory on the host
#                     (default: /var/lib/lifekit/state/scout-candidates)
#   ENV_FILE          host env file (default: OpenClaw's, /srv/lifekit-secrets/env/openclaw.env)
set -euo pipefail
# The production gateway container, never a second labelled one (issue 716).
# shellcheck source=scripts/lib/openclaw-gateway.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/openclaw-gateway.sh"

# shellcheck source=scripts/lib/cron-check.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/cron-check.sh"
cron_check_args "$@"

# shellcheck source=scripts/lib/cron-model.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/cron-model.sh"
MODEL="${AI_BRIEF_MODEL:-$(cron_model)}"
JOB_NAME=ai-brief
AGENT=kit
ACCOUNT=default
JOB_TOOLS="read,exec,message"
CRON_EXPR="30 8 * * 1"
CRON_TZ=Europe/Dublin
SHARE="${SCOUT_SHARE_DIR:-/var/lib/lifekit/state/scout-candidates}"
# shellcheck source=scripts/lib/env-files.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/env-files.sh"
ENV_FILE="${ENV_FILE:-$(env_file_of openclaw)}"

CHAT="${AI_BRIEF_CHAT:-}"
if [ -z "$CHAT" ] && [ -r "$ENV_FILE" ]; then
  CHAT="$(sed -nE 's/^[[:space:]]*LIFEKIT_TELEGRAM_CHAT=["'"'"']?([0-9-]+)["'"'"']?[[:space:]]*$/\1/p' \
    "$ENV_FILE" | head -1)"
fi
if [ -z "$CHAT" ]; then
  cron_check_fail "no owner chat id: set AI_BRIEF_CHAT, or LIFEKIT_TELEGRAM_CHAT in $ENV_FILE."
fi

if [ "$CRON_CHECK" = 0 ] && [ ! -d "$SHARE" ]; then
  cron_check_fail "no $SHARE: the deploy creates it (scripts/deploy-openclaw.sh), and the brief has no candidates without it"
fi

GATEWAY="$(openclaw_gateway_id)" || cron_check_fail "cannot pick the openclaw-gateway container"
[ -n "$GATEWAY" ] || cron_check_fail "no running openclaw-gateway container in compose project openclaw"

MESSAGE="$(cat "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/cron/messages/ai-brief.md")"

DESCRIPTION="Monday 08:30: a short card (head, one line per topic, each topic's items behind a button) of at most 8 items under four topics from the last 7 days of scout candidates, judged by the scout contract and the lens pages, with the candidate's own link (no page is opened); an empty week sends nothing. Declared by scripts/ensure-ai-brief.sh (source: lifekit-stack)."

# pick_json: first JSON object carrying the key (the CLI may interleave log lines).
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
live_jobs() {
  docker exec "$GATEWAY" openclaw cron list --all --json 2>/dev/null | pick_json jobs || {
    echo "could not read the automation list from $GATEWAY" >&2; return 1; }
}
find_job_id() { # stdin = jobs JSON; $1 = job name
  python3 -c '
import json, sys
for job in json.load(sys.stdin)["jobs"]:
    if job.get("name") == sys.argv[1]:
        print(job["id"])
        break' "$1"
}

job_id="$(live_jobs | find_job_id "$JOB_NAME")" || cron_check_fail "could not read the automation list from $GATEWAY"
if [ -z "$job_id" ]; then
  cron_check_absent "$JOB_NAME"
  docker exec "$GATEWAY" openclaw cron add \
    --name "$JOB_NAME" \
    --display-name "Weekly AI brief" \
    --description "$DESCRIPTION" \
    --cron "$CRON_EXPR" --tz "$CRON_TZ" --exact \
    --agent "$AGENT" --session isolated \
    --message "$MESSAGE" --model "$MODEL" --tools "$JOB_TOOLS" --light-context \
    --timeout-seconds 900 \
    --announce --channel telegram --account "$ACCOUNT" --to "$CHAT" \
    --json >/dev/null
  job_id="$(live_jobs | find_job_id "$JOB_NAME")" || cron_check_fail "could not read the automation list from $GATEWAY"
  [ -n "$job_id" ] || { echo "cron add ran but no '$JOB_NAME' job is listed" >&2; exit 1; }
  echo "created cron '$JOB_NAME' ($job_id)"
fi

if [ "$CRON_CHECK" = 0 ]; then
  docker exec "$GATEWAY" openclaw cron edit "$job_id" \
    --description "$DESCRIPTION" \
    --cron "$CRON_EXPR" --tz "$CRON_TZ" --exact \
    --agent "$AGENT" --session isolated \
    --message "$MESSAGE" --model "$MODEL" --tools "$JOB_TOOLS" --light-context \
    --timeout-seconds 900 \
    --announce --no-best-effort-deliver \
    --channel telegram --account "$ACCOUNT" --to "$CHAT" \
    --failure-alert --failure-alert-after 1 \
    --failure-alert-mode announce --failure-alert-channel telegram \
    --failure-alert-account-id default --failure-alert-to "$CHAT" \
    >/dev/null
  # A row an operator paused is declared enabled again (a no-op when it already is).
  docker exec "$GATEWAY" openclaw cron enable "$job_id" >/dev/null
fi

# Fail closed: re-read the live row.
jobs="$(live_jobs)" || cron_check_fail "could not read the automation list from $GATEWAY"
printf '%s' "$jobs" | python3 -c '
import json, sys
job_id, agent, account, chat, expr, tz, tools, model, message = sys.argv[1:10]
job = next((j for j in json.load(sys.stdin)["jobs"] if j.get("id") == job_id), None)
if job is None:
    sys.exit(f"verify: job {job_id} is not listed after converging")
bad = []
live_agent = job.get("agentId") or job.get("agent")
if live_agent != agent:
    bad.append("agentId=" + repr(live_agent) + ", want " + repr(agent))
if job.get("enabled") is False:
    bad.append("enabled=False, want enabled")
payload = job.get("payload") or {}
if payload.get("kind") != "agentTurn":
    bad.append("payload.kind=" + repr(payload.get("kind")) + ", want agentTurn")
if payload.get("message") != message:
    bad.append("payload.message is not the declared message")
allow = payload.get("toolsAllow")
if not isinstance(allow, list) or sorted(allow) != sorted(tools.split(",")):
    bad.append("payload.toolsAllow=" + repr(allow) + ", want exactly " + repr(tools.split(",")))
if payload.get("model") != model:
    bad.append("payload.model=" + repr(payload.get("model")) + ", want " + repr(model))
if job.get("sessionTarget") != "isolated" or job.get("sessionKey"):
    bad.append("session " + repr(job.get("sessionKey") or job.get("sessionTarget")) + ", want isolated")
sched = job.get("schedule") or {}
live_expr = sched.get("expr") or sched.get("cron") or job.get("cron")
if live_expr != expr:
    bad.append("schedule " + repr(live_expr) + ", want " + repr(expr))
if sched.get("tz") != tz:
    bad.append("schedule.tz=" + repr(sched.get("tz")) + ", want " + repr(tz))
d = job.get("delivery") or {}
if d.get("mode") != "announce":
    bad.append("delivery.mode=" + repr(d.get("mode")) + ", want announce")
if d.get("channel") != "telegram":
    bad.append("delivery.channel=" + repr(d.get("channel")) + ", want telegram")
if d.get("accountId") != account:
    bad.append("delivery.accountId=" + repr(d.get("accountId")) + ", want " + repr(account))
if d.get("to") != chat:
    bad.append("delivery.to is not the owner chat")
if bad:
    sys.exit("refusing: ai-brief is not the declared row: " + "; ".join(bad))
' "$job_id" "$AGENT" "$ACCOUNT" "$CHAT" "$CRON_EXPR" "$CRON_TZ" "$JOB_TOOLS" "$MODEL" "$MESSAGE" >&2
cron_check_agrees "$JOB_NAME" "$job_id"

echo "cron '$JOB_NAME' ($job_id) converged: $CRON_EXPR @ $CRON_TZ, agent:$AGENT isolated, model $MODEL, tools $JOB_TOOLS, announce -> telegram:$ACCOUNT (verified), failure alert after 1 via telegram:default"
echo "verify: docker exec $GATEWAY openclaw cron show $job_id"
echo "test:   docker exec $GATEWAY openclaw cron run $job_id --expect-final --json   # the brief in Kit's chat, or nothing"

# Record the installed commit (issue 689; the release gauge reads it).
bash "$(dirname "${BASH_SOURCE[0]}")/lib/install-stamp.sh" ai-brief
