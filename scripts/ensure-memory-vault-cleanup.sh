#!/usr/bin/env bash
# ensure-memory-vault-cleanup.sh — idempotently declare the weekly
# memory-vault-cleanup cron: the vault's model pass. It runs the model jobs of
# the vault design (M1 distill an oversized page, M2 merge restatements, M3
# resolve contradictions, M4 distill before rotate, M6 prepare owner calls)
# on the findings the weekly memory_vault_audit just wrote, and nothing else.
# Deterministic work (lint, index, rotation, archive moves) stays in the
# vault's scripts; the model only does what needs judgment.
#
# PAUSED (issue 801): the vault is read-only in the gateway, so this pass
# cannot write there. scripts/cron/manifest.yaml declares the row disabled
# and `scripts/cron/reconcile.py apply` disables it. Running this script would
# enable the row again: do not run it until the pass has moved to a host actor
# with its own vault write path.
#
# Why a script and not config: cron jobs live in the gateway's SQLite state,
# not in openclaw.json — same split as ensure-finance-pulse.sh. This script IS the git-side declaration of the
# job: re-running converges it (an existing job gets this message,
# description and delivery mode; schedule and timeout are left alone).
#
# Why an agentTurn on the existing kit agent: the vault (/srv/memory) was
# bind-mounted read-write into the gateway at /home/node/memory
# (compose/openclaw/docker-compose.yml; read-only since issue 801, hence the
# pause above), and kit already owns the command-kind
# memory_vault_audit cron. Nothing is installed into an agent workspace.
#
# Input is a findings list, never "look around": audits/findings.json (the
# lint findings, by rule) plus the contradiction-candidate and Rotation
# sections of audits/latest.md. Findings outside M1-M4 (log-line-too-long,
# say) are left for the scripts or a separate session.
#
# Its own author: every edit is a git commit by `memory-model` with a
# `model:` subject, so the pass is listed apart from the `auto:` sync commits
# and can be reverted. Each finding is its own gate: it lints with
# `bin/lint.sh --changed --tsv`, looks only at the rows for the files it
# changed, and is all-or-nothing per finding: if any of them stays red it
# restores every file the finding touched and names the finding as skipped,
# otherwise it commits them together with
# `git commit --no-verify -- <its paths>`. --no-verify because the vault hook
# lints every changed file on disk, including the red ones memory-sync leaves
# uncommitted, which would refuse the commit for files the job never touched;
# no edit is left on disk for the sync to sweep into an `auto:` commit. When
# bin/log.sh reports its entry uncommitted (the same hook refuses it), the job
# commits that log file itself the same way, as `model: log ...`. A job checks
# `git status --porcelain -- <path>` before editing a file: an already-dirty
# path holds someone else's uncommitted edits (a red file memory-sync kept), so
# the job skips that finding this week, never restores or commits the file, and
# names it in its closing log line; the next week's run retries it.
# Nothing is pushed here — scripts/sync/memory-sync.sh pushes them on its next
# tick. While the pass runs it holds ~/memory/.model-pass,
# and memory-sync skips its ticks while that file is under an hour old, so a
# half-done edit never lands in an `auto:` commit.
#
# Owner calls (M6) go through the kit-relay `decide` verb (fleet-policy's
# decision matrix, actor kit; docs/runbook.md "Decisions through fleet-policy"),
# never notify-relay. A call a matrix row answers is a self call: recorded in
# p16.jsonl and never posted. Only a `filed` verdict reaches the owner, the way
# Kit's AGENTS.md ("Needs you", "Decide first") hands a scheduled run's call to
# its main session: a needs-you ledger entry quoting the call id and rows. Each
# call is decided once: audits/m6-decided.json keeps one {key, verdict, id} per
# decided call, keyed on the finding (docs/runbook.md gives the key) rather
# than the call's wording, so a call reworded the next week is not decided (or
# filed) again.
# The file is new with the decide path: the notify-relay list the job used to
# keep in audits/needs-denys-state.json is never read, so the first run decides
# every current call.
#
# --no-deliver is required, not optional: without it, OpenClaw's own default
# delivery still applies to the job (channel "last", which resolves to
# nothing for an isolated-session job with no prior chat — confirmed live,
# 2026-09-29: cron show reported delivery mode "announce"/channel "last" and
# a deliveryPreview that fail-closes every run: "last -> no route, ...
# requires target <chatId>"). skill-collection-review-kit, the other silent
# agent-turn job on this agent, carries delivery mode "none" for the same
# reason.
#
# Why 20 minutes after memory_vault_audit (host state: "30 3 * * 0"
# Europe/Dublin — see scripts/memory-audit/README.md): the audit itself
# finishes in well under a minute (observed ~38s on this host). The offset
# is buffer, not a measured dependency — the cron store has no cross-job
# "wait for" primitive, so the two jobs are ordered by clock offset alone.
# The prompt checks the findings' date first, so a slow or failed audit run
# is a no-op here, not a race. The audit rotates before this pass runs, so M4
# reads the entries rotation has already moved (see docs/runbook.md).
#
# Run on the VPS host as lifekit, from the repo checkout:
#   /srv/lifekit-stack/scripts/ensure-memory-vault-cleanup.sh
#
# Env overrides:
#   MEMORY_VAULT_CLEANUP_CRON  cron expression (default: "50 3 * * 0")
#   MEMORY_VAULT_CLEANUP_TZ    IANA tz (default: Europe/Dublin — matches
#                               memory_vault_audit)
set -euo pipefail
# The production gateway container, never a second labelled one (issue 716).
# shellcheck source=scripts/lib/openclaw-gateway.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/openclaw-gateway.sh"

# shellcheck source=scripts/lib/cron-check.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/cron-check.sh"
cron_check_args "$@"

# The gateway container of the `openclaw` compose project, found by its
# compose labels rather than a fixed container name.
GATEWAY="$(openclaw_gateway_id)" || cron_check_fail "cannot pick the openclaw-gateway container"
[ -n "$GATEWAY" ] || cron_check_fail "no running openclaw-gateway container in compose project openclaw"
JOB_NAME=memory-vault-cleanup
AGENT=kit
CRON_EXPR="${MEMORY_VAULT_CLEANUP_CRON:-50 3 * * 0}"
CRON_TZ="${MEMORY_VAULT_CLEANUP_TZ:-Europe/Dublin}"

DESCRIPTION="Weekly model pass over the vault: model jobs M1-M4 and M6 on the findings memory_vault_audit just wrote, committed as memory-model with model: subjects; owner calls go through the relay decide, each once. Declared by scripts/ensure-memory-vault-cleanup.sh (source: lifekit-stack)."

MESSAGE="$(cat <<'MSG'
Weekly memory-vault model pass: the model jobs M1-M4 and M6. The vault is mounted at ~/memory; run every command from there.

Input is the script findings the weekly audit just wrote, never a look around the vault: ~/memory/audits/findings.json ({date, findings: [{severity, rule, path, detail}]}) and two sections of ~/memory/audits/latest.md, the contradiction candidates and "Rotation (README Rule 3)". Work only on what those name. Read ~/memory/README.md for the page rules before editing.

Precondition: if findings.json's date is not today's UTC date, the audit did not run this week. Run 'sh bin/log.sh -k audit "skipped: audits/findings.json is stale (<its date>)"' and stop; touch nothing else and notify nothing.

Setup and author. First run 'touch .model-pass'; the host's sync skips its ticks while that file is fresh. Your very last step, also when you stop early or a step fails, is 'rm -f .model-pass'. Prefix every git commit and every bin/log.sh call with GIT_AUTHOR_NAME=memory-model GIT_AUTHOR_EMAIL=memory-model@lifekit.invalid GIT_COMMITTER_NAME=memory-model GIT_COMMITTER_EMAIL=memory-model@lifekit.invalid. Commit each finding as soon as it is done, with its own all-or-nothing gate: run 'sh bin/lint.sh --changed --tsv' and read only the rows (severity, rule, path, detail) whose path is one of the files that finding changed. Red files the sync left on disk are not yours and do not block you. If any of the finding's files has a high or medium row, fix it once; if any is still red, restore every file that finding touched, only your own edits (git checkout -- <path> for a tracked file, rm for a file you created), and name the finding as skipped in your closing log line; a facts-moving split must never land half. When all of its files lint clean, commit them together in one commit, naming only those paths: 'git add -- <paths>' then 'git commit --no-verify -m "model: M<n> <what changed, one line>" -- <paths>'. --no-verify is for this gate only: the vault hook would lint the sync's red files too. Never push, never amend or rewrite history. Never leave any file you changed uncommitted on disk: it is either in a model: commit or restored. bin/log.sh commits its own entry; if it reports that the entry is uncommitted, commit that log file yourself with 'git commit --no-verify -m "model: log <what>" -- <log file>' under the same author, in every place you call it. A log file you appended to for a job counts among that job's paths. Before a job edits any file, run 'git status --porcelain -- <path>'. If the path is already dirty, those are someone else's uncommitted edits (a red file the sync left on disk): leave that finding alone this week, never edit, restore or commit that file, and name the skipped finding in your closing log line. It is retried next week. This is not an M6 owner call.

Jobs, in this order:
- M1, every page-too-long finding: split the page by subject into the pages that own those subjects, keeping every fact; dated narrative goes to the page's log through bin/log.sh.
- M2, every restated-subject finding: replace the restating lines with a link to the owning page the finding names. If the copy carries a newer fact, update the owner first.
- M3, every SUSPECT line among the contradiction candidates: the newest dated evidence wins; fix the losing page to agree with it or link to it. When both sides are the owner's own rulings and no newer evidence settles it, change nothing and make it an M6 call.
- M4, every log item in the Rotation section: read the entries it moved out, where the item says they went, and lift any lasting fact still missing from a page into that page. Never move or delete log lines yourself.
- M6, owner calls: one self-contained line each, with the quotes, dates and page names a reader needs to act on it alone, ending with your recommendation. They are the M3 cases you could not settle and every finding a hard rule below stops you from fixing.

Hard rules: never edit sources/, PLAN.md, audits/ (except the state file below), the index or any generated block between openclaw markers; such a finding becomes an M6 call. Bump a page's updatedAt only when you changed its content. Do not run any vault skill. Leave findings of other rules alone.

Finish: run 'sh bin/lint.sh' and confirm none of the pages you edited carries a high or medium finding. Then append exactly one line with bin/log.sh -k audit, every run: 'model pass: M1 <n>, M2 <n>, M3 <n>, M4 <n>, <n> owner call(s), <n> filed', or 'model pass: nothing to apply'; when you skipped findings, add '; skipped: <rule> <path>, ...' (shortened to fit the log line cap).

Delivery of the M6 calls, through the relay's decide, never notify-relay. Make one call per finding and one per M3 subject, never one call for several, and give each a key. A finding's key is '<rule> <path>' (its rule and path in findings.json), plus ' <name>' when its detail names one thing among several the rule can flag on that path: the adapter or id before the detail's first ':', or the quoted label or [[link]] it names, as in 'adapter-unverified system/adapters.md ChatGPT, outbox write'. An M3 case's key is 'contradiction <subject>', the subject of the latest.md heading its candidate lines sit under, without the mention count, as in 'contradiction career-target'. A key never holds a count or the detail's other wording, and appears at most once in this run's calls. The key, not the wording, says which call it is, in the state file and as the envelope subject 'memory-vault: <key>', so fleet-policy matches a repeat or a ruling to this call alone. Read audits/m6-decided.json, a JSON array of {"key", "verdict", "id"} objects (a missing file is an empty array). A call whose key is in that array was decided on an earlier run: never decide it again, however you word it this week. For each call whose key is not there, read ~/memory/system/decision-matrix.md (rows M1-M20 and H1-H4), build one envelope with jq into a file under /tmp/vault-m6/, run 'sh /home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh decide <file>' and read the one kit-relay-decide.v1 line it prints. When a matrix row answers the call, the envelope is a self call: {"kind":"self","rows":"<the row(s)>","subject":"memory-vault: <key>","question":"<the call>","answer":"<what you take>","record":"<the page or row it rests on>"}. Otherwise it is a call: {"kind":"call","subject":"memory-vault: <key>","title":"<the call, one line>","checked":["<each quote and date it rests on>"],"options":{"a":"<your recommendation>","b":"<the other way>"},"rec":"a"} plus exactly one reason: "conflict":"Mx,My" with "rows":"Mx,My" when two rows disagree, "boundary":"H<n>" with "step" and "rows":"H<n>" when it crosses a hard boundary, or "no_row":"<what it is, which rows you read>" when no row covers it. Act on the verdict. recorded, refused-ruled or refused-repeat: the matrix or his earlier answer settles it, so it never reaches him; when that answer is an edit this job's rules allow, make it under the same per-finding gate and commit, otherwise leave it. filed: the only verdict that reaches him. Record it with 'python3 /home/node/.openclaw/agents/kit/workspace/skills/needs-you/needs_you.py open --id <the verdict id> --ask "<the envelope title>" --option "<option a>" --option "<option b>" --origin main --context "call <the verdict id>, rows <the verdict rows>"' (read "ok": true), then sessions_send to sessionKey "agent:kit:main" with timeoutSeconds 0 and one line naming the call id and its rows, so the main session asks it; with "replay":true follow your AGENTS.md "Decide first". refused: fix the envelope from its message and run decide once more. A refused that stays refused, an error or an unreachable relay is not fatal: leave that call out of the file you write so the next week's run decides it again, note it in your reply, and go on. Then write audits/m6-decided.json: one {"key", "verdict", "id"} object per call of this run, the earlier object unchanged for a key the file held and the verdict and its id for each call decided now, leaving out a refused or error one; a key that is not among this run's calls drops out. Pretty JSON array sorted by key, trailing newline; commit it as 'model: M6 owner calls'.

End with 'rm -f .model-pass' and a short plain-text summary: the commits you made, the log line, and each owner call's verdict, with the id of every filed one. The reply is not delivered anywhere.
MSG
)"

# The gateway CLI may interleave JSON log lines with its result: keep the first
# JSON object that carries the wanted key.
pick_json() { # $1 = key; stdin = CLI output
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

# --check: the row this script converges (agent, message, description, no
# delivery, enabled) must already be live; its schedule and model are not this
# script's (the model is ensure-kit-cron-models.sh's).
if [ "$CRON_CHECK" = 1 ]; then
  jobs="$(docker exec "$GATEWAY" openclaw cron list --all --json 2>/dev/null | pick_json jobs)" \
    || cron_check_fail "could not read the automation list from $GATEWAY"
  existing_id="$(printf '%s' "$jobs" | python3 -c '
import json, sys
for job in json.load(sys.stdin)["jobs"]:
    if job.get("name") == sys.argv[1]:
        print(job["id"])
        break' "$JOB_NAME")"
  [ -n "$existing_id" ] || cron_check_absent "$JOB_NAME"
  printf '%s' "$jobs" | python3 -c '
import json, sys
job_id, agent, description, message = sys.argv[1:5]
job = next((j for j in json.load(sys.stdin)["jobs"] if j.get("id") == job_id), None)
if job is None:
    sys.exit(f"verify: job {job_id} is not listed")
bad = []
if (job.get("agentId") or job.get("agent")) != agent:
    bad.append("agentId=" + repr(job.get("agentId")) + ", want " + repr(agent))
if job.get("enabled") is False:
    bad.append("enabled=False, want enabled")
if (job.get("payload") or {}).get("message") != message:
    bad.append("payload.message is not the declared message")
if job.get("description") != description:
    bad.append("description is not the declared one")
if (job.get("delivery") or {}).get("mode") != "none":
    bad.append("delivery.mode=" + repr((job.get("delivery") or {}).get("mode")) + ", want none")
if bad:
    sys.exit("refusing: memory-vault-cleanup is not the declared row: " + "; ".join(bad))
' "$existing_id" "$AGENT" "$DESCRIPTION" "$MESSAGE" >&2
  cron_check_agrees "$JOB_NAME" "$existing_id"
fi

# Converge, don't just skip, when the job already exists: this message,
# description and delivery mode replace whatever an older run of this script
# (or a manual edit) left; schedule and timeout stay as they are.
existing_id="$(docker exec "$GATEWAY" openclaw cron list --all --json 2>/dev/null \
  | jq -r --arg n "$JOB_NAME" '(if type == "array" then . else (.jobs // []) end) | map(select(.name == $n)) | first | .id // empty')"

if [ -n "$existing_id" ]; then
  docker exec "$GATEWAY" openclaw cron edit "$existing_id" --agent "$AGENT" \
    --description "$DESCRIPTION" --message "$MESSAGE" --no-deliver >/dev/null
  # A row an operator paused is declared enabled again (a no-op when it already is).
  docker exec "$GATEWAY" openclaw cron enable "$existing_id" >/dev/null
  echo "cron '$JOB_NAME' already existed (id $existing_id) — converged its agent, message, description, delivery (--no-deliver) and enabled; schedule left untouched"
  echo "verify: docker exec $GATEWAY openclaw cron show $existing_id   # delivery.mode should read \"none\""
  bash "$(dirname "${BASH_SOURCE[0]}")/lib/install-stamp.sh" memory-vault-cleanup
  exit 0
fi

add_out="$(docker exec "$GATEWAY" openclaw cron add \
  --name "$JOB_NAME" \
  --display-name "Memory vault cleanup" \
  --description "$DESCRIPTION" \
  --cron "$CRON_EXPR" --tz "$CRON_TZ" \
  --agent "$AGENT" --session isolated \
  --message "$MESSAGE" \
  --timeout-seconds 1200 \
  --no-deliver \
  --json)"
echo "$add_out"
job_id="$(printf '%s' "$add_out" | jq -r 'first(.. | objects | .id? // empty)' 2>/dev/null || true)"

echo "created cron '$JOB_NAME' ($CRON_EXPR @ $CRON_TZ, agent:$AGENT) — delivery mode none; each owner call goes through the relay decide, and only a filed one reaches the owner"
if [ -n "$job_id" ]; then
  echo "verify: docker exec $GATEWAY openclaw cron show $job_id   # delivery.mode should read \"none\""
  echo "        docker exec $GATEWAY openclaw cron run $job_id --expect-final --json"
else
  echo "could not parse job id from cron add output — find it with:" >&2
  echo "  docker exec $GATEWAY openclaw cron list --all --json | jq '.jobs[] | select(.name==\"$JOB_NAME\")'" >&2
fi

# Record the installed commit (issue 689; the release gauge reads it).
[ -z "$job_id" ] || bash "$(dirname "${BASH_SOURCE[0]}")/lib/install-stamp.sh" memory-vault-cleanup
