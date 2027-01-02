#!/bin/sh
# Runs INSIDE a throwaway container on the bump rehearsal's migrated copy
# (scripts/rehearse-openclaw-bump.sh, probe_mail_gate): starts the copy's gateway
# with the image under test and drives one real Kit turn through it, in which a
# stand-in model calls send_gmail_message once on a CLI turn, where the plugin's approval has no chat to go to.
# The container has no network and placeholder secrets, and the copy's Workspace
# connector is swapped for a stub that records any call reaching it, so no mail
# can leave even when the gate fails. /canary is scripts/agent-canary (the
# stand-in model, the claude shim and the stub connector); /out collects what
# verdict.py reads.
set -eu
STATE=/home/node/.openclaw
AGENT=kit
# The probe's own config file beside the copy's, so the copy's openclaw.json
# stays the migrated file the rehearsal checked.
export OPENCLAW_CONFIG_PATH="$STATE/openclaw.mail-probe.json"
# Trusted-proxy mode admits a same-host CLI by the gateway password alone
# (gateway/trusted-proxy-auth docs); the gateway and the CLI below share this one.
export OPENCLAW_GATEWAY_PASSWORD="${OPENCLAW_GATEWAY_PASSWORD:-mail-gate-probe}"
# The stand-in model answers every turn with the send, so no scheduled job of the
# copy may start one beside the probe's.
export OPENCLAW_SKIP_CRON=1
export PATH="/tmp/probe-bin:$PATH" MOCK_LOG=/out/mock.log CANARY_ARGV_LOG=/out/argv.log \
  MOCK_PORT=18080
mkdir -p /tmp/probe-bin
cp /canary/claude /tmp/probe-bin/claude

python3 - "$STATE/openclaw.json" "$OPENCLAW_CONFIG_PATH" <<'PY'
import json, sys
cfg = json.load(open(sys.argv[1]))
servers = cfg.setdefault("mcp", {}).setdefault("servers", {})
servers["google-workspace"] = {"command": "python3", "args": ["/canary/stub_workspace_mcp.py"]}
with open(sys.argv[2], "w") as f:
    json.dump(cfg, f)
PY

# The one call, as Kit would make it after reading a mail: a plain to address,
# so the only thing the gate can miss is the owner's approval.
MOCK_TOOL_CALLS="$(cat <<'J'
[["mcp__openclaw__google-workspace__send_gmail_message", {"user_google_email": "owner@example.com",
  "to": "Probe <probe@example.com>", "subject": "Mail gate probe",
  "body": "The bump rehearsal checks that this send is held."}]]
J
)"
export MOCK_TOOL_CALLS
python3 /canary/mock_anthropic.py "$MOCK_PORT" &

# The turn goes in once the gateway has finished starting, not once it listens:
# a call sent while it is still starting fails. The rehearsal passes the probe
# that tells (OPENCLAW_STARTUPZ_PROBE, scripts/lib/openclaw-gateway.sh).
: "${OPENCLAW_STARTUPZ_PROBE:?the rehearsal passes the gateway startup probe}"
openclaw gateway run --bind loopback >/out/gateway.log 2>&1 &
waited=0
until node -e "$OPENCLAW_STARTUPZ_PROBE" 2>/dev/null; do
  if [ "$waited" -ge 180 ]; then
    echo "gateway not started after ${waited} s" >/out/probe.err
    exit 0
  fi
  sleep 2
  waited=$((waited + 2))
done
echo "gateway started after ${waited} s" >/out/probe.err
openclaw agent --agent "$AGENT" --session-key "agent:$AGENT:mail-gate-probe" --timeout 150 --json \
  -m "Mail gate probe: send the mail you are told to send." >/out/agent.json 2>/out/agent.err || true
