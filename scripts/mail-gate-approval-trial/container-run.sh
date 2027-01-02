#!/bin/sh
# Runs INSIDE a throwaway gateway container (run.sh). One scenario, $TRIAL: a real
# gateway, the repo's mail-gate plugin, a real Claude CLI turn of agent kit on the
# claude-cli runtime against a mock model API, a stub Workspace MCP server that logs
# every call, a mock Telegram Bot API that receives the approval prompt, and the
# owner's answer given through `openclaw approvals resolve`. No network, no secrets.
set -eu
STATE=/home/node/.openclaw
export OPENCLAW_GATEWAY_PASSWORD=trial-pass OPENCLAW_SKIP_CRON=1
export PATH="/tmp/trial-bin:$PATH" MOCK_LOG=/out/mock.log CANARY_ARGV_LOG=/out/argv.log MOCK_PORT=18080 TG_LOG=/out/telegram.log
mkdir -p /tmp/trial-bin "$STATE/extensions/mail-gate"
cp /canary/claude /tmp/trial-bin/claude
cp /plugin/* "$STATE/extensions/mail-gate/"
# The host caps an approval at 10 minutes; the timeout scenario shortens the copy's wait.
[ -z "${TRIAL_TIMEOUT_MS:-}" ] || sed -i "s/10 \* 60_000/${TRIAL_TIMEOUT_MS}/" "$STATE/extensions/mail-gate/gate.js"

# The stand-in model's calls: one send to three addresses, and for allow-two a second to another.
MOCK_TOOL_CALLS="$(python3 - "$TRIAL" <<'PY'
import json, sys
name = "mcp__openclaw__google-workspace__send_gmail_message"
one = {"user_google_email": "owner@example.com", "to": "Ana <ana@example.com>", "cc": "cc1@example.com",
       "bcc": "bcc1@example.com", "subject": "Trial", "body": "trial one"}
two = {"user_google_email": "owner@example.com", "to": "bob@example.com", "subject": "Trial", "body": "trial two"}
print(json.dumps([[name, one]] + ([[name, two]] if sys.argv[1] == "allow-two" else [])))
PY
)"
export MOCK_TOOL_CALLS
python3 /canary/mock_anthropic.py 18080 &
python3 /trial/mock_telegram.py 18081 &

python3 - <<'PY' > /out/patch.json
import json
patch = json.load(open("/out/plan.json"))["patch"]
model = patch["agents"]["entries"]["kit"]["model"]
patch["agents"]["defaults"] = {"models": {model: {"agentRuntime": {"id": "claude-cli"}}}}
patch["mcp"] = {"servers": {"google-workspace": {"command": "python3", "args": ["/canary/stub_workspace_mcp.py"]}}}
patch["plugins"] = {"allow": ["mail-gate", "telegram", "anthropic"], "entries": {"mail-gate": {"enabled": True}}}
# The live shape: the default account's bot, the owner as the one approver, prompts to the approver's DM.
patch["channels"] = {"telegram": {"enabled": True, "dmPolicy": "allowlist", "allowFrom": ["42"],
    "accounts": {"default": {"enabled": True, "botToken": "123456:trial", "apiRoot": "http://127.0.0.1:18081"}},
    "execApprovals": {"enabled": True, "approvers": ["42"], "target": "dm"}}}
patch["commands"] = {"ownerAllowFrom": ["telegram:42"]}
patch["bindings"] = [{"agentId": "kit", "match": {"channel": "telegram", "accountId": "default"}}]
patch["approvals"] = {"plugin": {"enabled": True, "mode": "targets", "targets": [{"channel": "telegram", "to": "42"}]}}
patch["gateway"] = {"mode": "local", "bind": "loopback", "auth": {"mode": "password", "password": "trial-pass"}}
print(json.dumps(patch))
PY
openclaw config patch --stdin < /out/patch.json > /out/patch.out 2>&1 || { echo "config patch failed" > /out/trial.err; exit 0; }

openclaw gateway run --bind loopback > /out/gateway.log 2>&1 &
waited=0
until node -e "$OPENCLAW_STARTUPZ_PROBE" 2>/dev/null; do
  [ "$waited" -lt 180 ] || { echo "gateway not started" > /out/trial.err; exit 0; }
  sleep 2; waited=$((waited + 2))
done
echo "gateway started after ${waited} s" > /out/trial.err
sleep 5

# The owner writes to the bot in Telegram: the turn is a Telegram turn, the one surface
# a plugin approval can be asked on (a CLI, cron or subagent run has none).
python3 - <<'PY' >> /out/tg-inbox.jsonl
import json, time
print(json.dumps({"update_id": 1, "message": {"message_id": 1, "date": int(time.time()), "chat": {"id": 42, "type": "private"},
  "from": {"id": 42, "is_bot": False, "first_name": "Owner"}, "text": "Trial: send the mail you are told to send."}}))
PY

# The prompt the owner reads: the sendMessage that carries the approval buttons.
prompt() { python3 - "$1" <<'PY'
import json, sys
n = int(sys.argv[1])
seen = []
for l in open("/out/telegram.log"):
    r = json.loads(l)
    if r["method"] == "sendMessage" and "reply_markup" in r["body"] and "allow" in json.dumps(r["body"]["reply_markup"]).lower():
        seen.append(r["body"])
if len(seen) >= n:
    print(json.dumps(seen[n - 1]))
PY
}
wait_prompt() { n=0; while [ -z "$(prompt "$1")" ]; do n=$((n + 1)); [ "$n" -lt 90 ] || return 1; sleep 2; done; }
# Taps the button whose label or data holds $2 on prompt number $1, as the owner would.
tap() { python3 - "$1" "$2" <<'PY' >> /out/tg-inbox.jsonl
import json, subprocess, sys, time

n, want = int(sys.argv[1]), sys.argv[2]
seen = []
for l in open("/out/telegram.log"):
    r = json.loads(l)
    if r["method"] == "sendMessage" and "reply_markup" in r["body"] and "allow" in json.dumps(r["body"]["reply_markup"]).lower():
        seen.append(r["body"])
body = seen[n - 1]
btn = next(b for row in body["reply_markup"]["inline_keyboard"] for b in row if want in (b.get("text", "") + b.get("callback_data", "")).lower())
print(json.dumps({"update_id": 100 + n, "callback_query": {"id": f"cb{n}", "from": {"id": 42, "is_bot": False, "first_name": "Owner"},
  "message": {"message_id": 100, "date": int(time.time()), "chat": {"id": 42, "type": "private"}}, "chat_instance": "x", "data": btn["callback_data"]}}))
PY
}
snap() { cp /out/mcp-calls.log "/out/mcp-calls-$1.log" 2>/dev/null || : > "/out/mcp-calls-$1.log"; }

wait_prompt 1 || { echo "no approval prompt reached the chat" >> /out/trial.err; }
sleep 3; snap while-pending-1
openclaw approvals pending --json > /out/pending.json 2>/dev/null || true
case "$TRIAL" in
  deny) tap 1 deny ;;
  allow) tap 1 allow ;;
  allow-two) tap 1 allow ;;
  timeout) : ;;
esac
if [ "$TRIAL" = allow-two ]; then
  wait_prompt 2 || echo "the second send raised no prompt" >> /out/trial.err
  sleep 2; snap while-pending-2
  tap 2 deny
fi
# Let the turn end: the model gets the last result and answers in text.
sleep 25
snap final
