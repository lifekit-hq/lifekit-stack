#!/usr/bin/env bash
# auth-mode.sh - the one switch between OpenClaw's two ways of reaching Claude.
#
#   api           anthropic/* models run on OpenClaw's direct runtime (agentRuntime
#                 "openclaw") with the anthropic:api-key profile, a SecretRef to
#                 ANTHROPIC_API_KEY (prepaid Console credit)
#   subscription  anthropic/* models run on the claude-cli runtime: OpenClaw
#                 launches Claude Code, which runs on the setup token through the
#                 image's claude-token-wrapper.py (CLAUDE_CODE_OAUTH_TOKEN in the
#                 Claude Code process only; docs/secrets-runbook.md "Claude
#                 service token"). The setup-token profile is NEVER the fallback: OpenClaw's own
#                 client must not present a subscription OAuth token (Anthropic's
#                 terms), so the fallback is this runtime switch, not a second profile.
#
# Usage:
#   auth-mode.sh status [--json] [--quick]   mode, runtimes, auth.order, per-agent
#                                            key profile, live key probe, spend
#                                            estimate (--quick: no probe, no spend)
#   auth-mode.sh api [--force] [--dry-run]   switch to api mode
#   auth-mode.sh subscription [--reason T] [--dry-run]
#                                            switch to subscription mode
#                                            (--dry-run: print and validate the
#                                            config patch, change nothing)
#   auth-mode.sh mode                        just the mode word (one gateway call)
#   auth-mode.sh probe                       live 1-token key probe, one JSON line
#   auth-mode.sh ensure-profiles             add the SecretRef key profile to every
#                                            agent that lacks it (api does this itself)
#   auth-mode.sh offline-profiles            HOST OPERATOR ONLY, never an agent: the
#                                            same, with the gateway STOPPED (OpenClaw
#                                            2026.11.4 state ownership); it stops
#                                            the gateway and always starts it again;
#                                            run as lifekit or root (reads openclaw.json)
#
# A switch is one `openclaw config patch` inside the gateway; the gateway is
# restarted only when the apply hint says the changed keys need it. It is then
# verified with a real throwaway turn per agent in AUTH_CHECK_AGENTS (default
# "kit"; fresh proof session agent:<id>:proof-auth-check-<time>, deleted after the
# turn) that must be answered by the new
# mode's provider, and rolled back automatically when it is not. Idempotent. No
# key value is ever read or printed; the probe and the SecretRef resolve inside
# the gateway. Runbook: docs/runbook.md "OpenClaw auth mode".
#
# Env: DOCKER (docker), AUTH_CHECK_AGENTS (kit), AUTH_MODE_HEALTH_WAIT (300 s),
#      AUTH_MODE_SLEEP (5 s poll), SPEND_GUARD (path of spend_guard.py),
#      AUTH_MODE_READ_TRIES (3), AUTH_MODE_READ_TIMEOUT (120 s per attempt),
#      AUTH_MODE_READ_RETRY_SLEEP (5 s) - the bounded retry of each live config read,
#      OPENCLAW_SPEND_STATE_DIR (the spend guard's state: its flip back-off in status).
# Exit: 0 done, 1 failed or rolled back, 2 cannot run or refused, 3 the gateway is
#       not reachable right now (container missing, restarting or refusing exec: a
#       deploy restart takes a minute or two; the spend guard holds its last metric
#       on 3 instead of failing its unit).
# A config path OpenClaw reports as "valid but unset" (auth, when never written) is a
# valid read: the runtime default applies. It reads as {}, the mode is resolved from the
# agents as usual, and the one line "auth config unset ... runtime default applies" says
# so on stderr (status --json: authSource "default"). `mode` reads only the agents half:
# the mode never depends on auth, and the spend guard asks for it every 10 minutes, so
# the auth read (a ~9 CPU-second openclaw CLI call) is not made there (issue 890).
set -euo pipefail

DOCKER="${DOCKER:-docker}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/openclaw-gateway.sh
source "$HERE/../lib/openclaw-gateway.sh"
# shellcheck source=scripts/lib/openclaw-session-delete.sh
source "$HERE/../lib/openclaw-session-delete.sh"
SPEND_GUARD="${SPEND_GUARD:-$HERE/spend_guard.py}"
SPEND_STATE_DIR="${OPENCLAW_SPEND_STATE_DIR:-/var/lib/lifekit-openclaw-spend}"
CHECK_AGENTS="${AUTH_CHECK_AGENTS:-kit}"
HEALTH_WAIT="${AUTH_MODE_HEALTH_WAIT:-300}"
POLL="${AUTH_MODE_SLEEP:-5}"
READ_TRIES="${AUTH_MODE_READ_TRIES:-3}"
READ_TIMEOUT="${AUTH_MODE_READ_TIMEOUT:-120}"
READ_RETRY_SLEEP="${AUTH_MODE_READ_RETRY_SLEEP:-5}"
PROFILE="anthropic:api-key"
KEY_REF="anthropic-api-key"

say() { echo "auth-mode: $*" >&2; }
die() {
  say "$*"
  exit 2
}

cmd="${1:-}"
shift || true
json=0 quick=0 force=0 dry=0 reason=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --json) json=1 ;;
    --quick) quick=1 ;;
    --force) force=1 ;;
    --dry-run) dry=1 ;;
    --reason)
      reason="${2:?--reason needs text}"
      shift
      ;;
    *) die "unknown argument: $1" ;;
  esac
  shift
done

cid="$(openclaw_gateway_id)" ||
  die "cannot pick the openclaw-gateway container"
if [[ -z "$cid" ]]; then
  say "gateway unavailable: no running openclaw-gateway container"
  exit 3
fi

oc() { "$DOCKER" exec -i "$cid" openclaw "$@"; }
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# ── live state ────────────────────────────────────────────────────────────────

# Every openclaw CLI call costs ~20 s (CLI start-up against a busy gateway), so
# independent reads run side by side. A busy gateway also fails a read now and
# then (slow SQLite transactions), so each read is retried a bounded number of
# times, each attempt under a timeout, and the last error is kept for the message.
#
# read_config KEY -> $work/KEY.json; on failure $work/KEY.err holds the last error.
# A path that is "valid but unset" reads as {} (marker $work/KEY.unset) and is not retried.
read_config() {
  local key="$1" try=1 rc=0
  while :; do
    timeout "$READ_TIMEOUT" "$DOCKER" exec -i "$cid" openclaw config get "$key" \
      > "$work/$key.json" 2> "$work/$key.err" && return 0
    rc=$?
    if grep -q 'valid but unset' "$work/$key.err"; then
      echo '{}' > "$work/$key.json"
      : > "$work/$key.unset"
      return 0
    fi
    ((rc != 124)) || echo "timed out after ${READ_TIMEOUT}s" >> "$work/$key.err"
    ((try < READ_TRIES)) || return 1
    sleep "$READ_RETRY_SLEEP"
    try=$((try + 1))
  done
}

# last_error KEY -> the last non-empty line of the read's stderr, one line
last_error() { grep -v '^[[:space:]]*$' "$work/$1.err" 2> /dev/null | tail -n 1 | cut -c1-300 || true; }

# read_failed KEY -> exit 3 when the last error says the gateway is restarting or
# refusing exec (container not running), else exit 2 for a real read error
read_failed() {
  local key="$1" msg
  msg="cannot read the live $key config through the gateway (after $READ_TRIES tries): $(last_error "$key")"
  if grep -qiE 'Error response from daemon|is not running|is restarting|No such container' "$work/$key.err"; then
    say "gateway unavailable: $msg"
    exit 3
  fi
  die "$msg"
}

# live_config -> the agents + auth halves of the live config, as one JSON object
# (authSource: "default" when auth was unset and the runtime default applies)
live_config() {
  local pa pb source=config
  rm -f "$work/agents.unset" "$work/auth.unset"
  read_config agents &
  pa=$!
  read_config auth &
  pb=$!
  wait "$pa" || read_failed agents
  wait "$pb" || read_failed auth
  if [[ -e "$work/auth.unset" ]]; then
    source=default
    say "auth config unset: the runtime default applies; the mode is resolved from the agents' runtimes"
  fi
  jq -n -c --arg source "$source" --slurpfile agents "$work/agents.json" --slurpfile auth "$work/auth.json" \
    'if ($agents[0] | type) == "object" and ($auth[0] | type) == "object"
     then {agents: $agents[0], auth: $auth[0], authSource: $source} else error("not objects") end' ||
    die "the live config read through the gateway is not valid"
}

# live_agents -> {agents: ...}, the agents half alone: all mode_of needs
live_agents() {
  read_config agents || read_failed agents
  jq -c 'if type == "object" then {agents: .} else error("not an object") end' "$work/agents.json" ||
    die "the live config read through the gateway is not valid"
}

# api | subscription | mixed | unknown, from the runtime of every anthropic/* model entry
mode_of() {
  jq -r '
    [ (.agents.defaults.models // {}), ((.agents.entries // {}) | to_entries[] | .value.models // {}) ]
    | map(to_entries[] | select(.key | startswith("anthropic/")) | (.value.agentRuntime.id // "default"))
    | if length == 0 then "unknown"
      elif all(. == "openclaw") then "api"
      elif all(. == "claude-cli") then "subscription"
      else "mixed" end' <<< "$1"
}

agent_ids() { jq -r '.agents.entries // {} | keys[]' <<< "$1"; }

# key_states LIVE -> JSON array, per agent {agent, profile: bool, disabled: [reason]}
key_states() {
  local a pid
  local -a pids=()
  for a in $(agent_ids "$1"); do
    oc models status --agent "$a" --json 2> /dev/null | jq -ce --arg p "$PROFILE" --arg a "$a" '
      {agent: $a,
       profile: ([.auth.oauth.profiles[]? | select(.profileId == $p)] | length > 0),
       disabled: [.auth.unusableProfiles[]? | select(.profileId == $p) | (.reason // .classification // "unusable")]}' \
      > "$work/key-$a.json" &
    pids+=("$!")
  done
  for pid in "${pids[@]}"; do
    wait "$pid" || {
      say "cannot read an agent's key state through the gateway"
      return 1
    }
  done
  if ((${#pids[@]} == 0)); then
    echo '[]'
    return 0
  fi
  jq -s -c '.' "$work"/key-*.json
  rm -f "$work"/key-*.json
}

probe_key() {
  "$DOCKER" exec -i "$cid" python3 - < "$HERE/key-probe.py" 2>/dev/null ||
    echo '{"result":"unknown","http":null,"detail":"probe could not run"}'
}

# guard_backoff -> the spend guard's flip back-off {failures, until} while it stands, else null
guard_backoff() {
  jq -c --argjson now "$(date +%s)" \
    'if (.until // null) != null and .until > $now then {failures, until, untilIso: (.until | todate)} else null end' \
    "$SPEND_STATE_DIR/backoff.json" 2> /dev/null || echo 'null'
}

spend_json() {
  python3 "$SPEND_GUARD" report --json 2>/dev/null || echo 'null'
}

build_state() {
  local live agents_state
  live="$(live_config)" || exit $?
  agents_state="$(key_states "$live")" || exit 2
  jq -c -n --argjson live "$live" --arg mode "$(mode_of "$live")" --argjson agents "$agents_state" '
    {mode: $mode, authSource: ($live.authSource // "config"),
     runtimes: ([ ($live.agents.defaults.models // {}), (($live.agents.entries // {}) | to_entries[] | .value.models // {}) ]
       | map(to_entries[] | select(.key | startswith("anthropic/")) | (.value.agentRuntime.id // "default"))
       | group_by(.) | map({key: .[0], value: length}) | from_entries),
     authOrder: ($live.auth.order.anthropic // []),
     agents: $agents,
     billingDisabled: ([$agents[].disabled[]? | select(test("billing"; "i"))] | length > 0)}'
}

cmd_status() {
  local state probe="null" spend="null"
  if ((!quick)); then
    probe_key > "$work/probe.json" &
    spend_json > "$work/spend.json" &
  fi
  state="$(build_state)"
  if ((!quick)); then
    wait
    probe="$(cat "$work/probe.json")"
    spend="$(cat "$work/spend.json")"
  fi
  state="$(jq -c --argjson probe "$probe" --argjson spend "$spend" --argjson backoff "$(guard_backoff)" \
    '. + {probe: $probe, spend: $spend, guardBackoff: $backoff}' <<< "$state")"
  if ((json)); then
    echo "$state"
    return
  fi
  jq -r '
    "mode: \(.mode)",
    "anthropic model runtimes: " + ([.runtimes | to_entries[] | "\(.key) x\(.value)"] | join(", ")),
    "auth.order.anthropic: " + (if .authSource == "default" then "(auth unset, runtime default applies)" elif (.authOrder | length) == 0 then "(empty)" else (.authOrder | join(", ")) end),
    (.agents[] | "agent \(.agent): key profile \(if .profile then "present" else "missing" end)" +
       (if (.disabled | length) > 0 then ", DISABLED (\(.disabled | join(", ")))" else "" end)),
    (if .probe then "key probe: \(.probe.result)" + (if .probe.http then " (http \(.probe.http))" else "" end) else empty end),
    (if .spend then "spend: $\(.spend.since_topup_usd) of $\(.spend.credit_usd) since \(.spend.since) (\(.spend.used_percent)%), this month $\(.spend.month_usd); guard falls back at \(.spend.fallback_percent)%" else empty end),
    (if .guardBackoff then "spend guard: backed off after \(.guardBackoff.failures) failed flips to subscription, no flip attempts until \(.guardBackoff.untilIso)" else empty end)
  ' <<< "$state"
}

# ── switching ─────────────────────────────────────────────────────────────────

# patch_for api|subscription LIVE -> the config patch that puts every anthropic/*
# model the agents use on the target runtime and sets auth.order
patch_for() {
  local runtime=claude-cli order='[]' profiles='{}'
  if [[ "$1" == api ]]; then
    runtime=openclaw
    order="[\"$PROFILE\"]"
    profiles="{\"$PROFILE\": {\"provider\": \"anthropic\", \"mode\": \"api_key\"}}"
  fi
  jq -c --arg rt "$runtime" --argjson order "$order" --argjson profiles "$profiles" '
    def refs(m): if m == null then [] elif (m | type) == "string" then [m]
                 else ([m.primary] + (m.fallbacks // [])) end | map(select(. != null));
    def anth: select(startswith("anthropic/"));
    def rt: {agentRuntime: {id: $rt}};
    (.agents.defaults // {}) as $d | (.agents.entries // {}) as $e
    | ([refs($d.model)[], ($d.models // {} | keys[]), ($d.heartbeat.model // empty),
        ($e | to_entries[] | .value | refs(.model)[], (.heartbeat.model // empty))] | map(anth) | unique) as $used
    | {agents: {
         defaults: {models: ($used | map({key: ., value: rt}) | from_entries)},
         entries: ($e | to_entries
           | map(select(.value.models != null)
                 | {key: .key, value: {models: (([(.value.models | keys[])] + refs(.value.model)) | map(anth) | unique
                                                | map({key: ., value: rt}) | from_entries)}})
           | from_entries)},
       auth: ({order: {anthropic: $order}} + (if ($profiles | length) > 0 then {profiles: $profiles} else {} end))}
    | del(.agents.entries | select(. == {}))' <<< "$2"
}

# Leaf paths of a patch: scalars and arrays (an array replaces whole), never objects.
LEAVES='def lp: path(def r: if type == "object" then .[] | r else . end; r);'

# rollback_for PATCH LIVE -> the patch that undoes PATCH. A leaf whose path exists
# live is set back to its exact live value; where the live config lacks a key (or a
# whole object, e.g. the api-key profile) the rollback deletes the shallowest missing
# ancestor with null, because leaf-by-leaf nulls would leave an empty or partial
# object that fails schema validation.
rollback_for() {
  jq -c --argjson live "$2" "$LEAVES"'
    [lp as $p
     | ([range(1; ($p | length) + 1) as $n | $p[:$n] | . as $q | select(($live | try getpath($q) catch null) == null)] | first // $p)]
    | unique as $t
    | reduce ($t[] | . as $x | select([$t[] | select(length < ($x | length) and $x[:length] == .)] | length == 0)) as $q
        ({}; setpath($q; $live | try getpath($q) catch null))' <<< "$1"
}

# pending_paths PATCH LIVE -> dotted path of every leaf whose live value differs
pending_paths() {
  jq -r --argjson live "$2" "$LEAVES"'
    . as $patch | [lp as $p | select(($live | getpath($p)) != ($patch | getpath($p))) | $p | map(tostring) | join(".")] | .[]' <<< "$1"
}

# gateway_ready -> 0 when the gateway container is healthy (or running with no
# healthcheck) and has finished starting (OPENCLAW_STARTUPZ_PROBE,
# scripts/lib/openclaw-gateway.sh): a healthy gateway may still be starting, and
# a patch, reload or turn sent then can fail.
gateway_ready() {
  local status
  status="$("$DOCKER" inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$cid" 2>/dev/null || true)"
  [[ "$status" == healthy || "$status" == running ]] &&
    "$DOCKER" exec "$cid" node -e "$OPENCLAW_STARTUPZ_PROBE" > /dev/null 2>&1
}

# wait_ready -> 0 once gateway_ready, 1 when it is not within HEALTH_WAIT seconds
wait_ready() {
  local waited=0
  while ((waited <= HEALTH_WAIT)); do
    gateway_ready && return 0
    sleep "$POLL"
    waited=$((waited + POLL + 1))
  done
  return 1
}

# rollback_failed -> say so; exit 3 when the gateway went away under the switch,
# so the caller re-reads the mode once it is back instead of counting a failure
rollback_failed() {
  say "ROLLBACK FAILED: check 'auth-mode.sh status' and the gateway"
  if ! gateway_ready; then
    say "gateway unavailable after the failed rollback; the mode needs a re-read once it is back"
    exit 3
  fi
}

# apply_patch FILE -> 0 applied (restarting the gateway only when asked to)
apply_patch() {
  local log="$work/apply.log"
  oc config patch --stdin --dry-run < "$1" > "$log" 2>&1 || {
    say "config patch dry run rejected the change:"
    sed 's/^/  /' "$log" >&2
    return 1
  }
  oc config patch --stdin < "$1" > "$log" 2>&1 || {
    say "config patch failed:"
    sed 's/^/  /' "$log" >&2
    return 1
  }
  if grep -q 'Restart the gateway to apply' "$log"; then
    say "applied keys need a restart; restarting openclaw-gateway"
    "$DOCKER" restart "$cid" > /dev/null
    wait_ready || {
      say "gateway not healthy or still starting ${HEALTH_WAIT}s after the restart"
      return 1
    }
  else
    say "applied; the running gateway hot-reloads these keys, no restart"
  fi
}

# verify_turns EXPECTED_PROVIDER -> every check agent answers a real turn on it
verify_turns() {
  local a out status provider stamp key why
  # A fresh session per run keeps the check out of the agents' real sessions
  # (as in the deploy smoke). It does not avoid "cli session history refused
  # across auth boundary: reason=auth-unknown": that fires on every claude-cli
  # turn in subscription mode and is expected (docs/runbook.md).
  # --thinking low, not off: claude-opus-5-5 on the direct runtime rejects "off",
  # and low is accepted by every model in both modes.
  stamp="$(date -u +%Y%m%dT%H%M%S)"
  for a in ${CHECK_AGENTS//,/ }; do
    key="agent:$a:proof-auth-check-$stamp"
    out="$(oc agent --agent "$a" --session-key "$key" --message "Reply OK" \
      --thinking low --json --timeout 180 2> /dev/null || true)"
    # The check session is a chat in the agent's list; it goes whatever the turn
    # answered. A failed delete is only said: the switch stands on the turn.
    why="$(openclaw_session_delete "$a" "$key" oc)" || say "$why"
    status="$(jq -r '.status // "none"' <<< "$out" 2> /dev/null || echo none)"
    provider="$(jq -r '.result.meta.executionTrace.winnerProvider // "none"' <<< "$out" 2> /dev/null || echo none)"
    if [[ "$status" != ok || "$provider" != "$1" ]]; then
      say "verification turn on $a: status=$status provider=$provider (wanted ok on $1)"
      return 1
    fi
    say "verification turn on $a: ok on $provider"
  done
}

other_mode() { [[ "$1" == api ]] && echo subscription || echo api; }
provider_of() { [[ "$1" == api ]] && echo anthropic || echo claude-cli; }

# build_plan -> writes $work/plan.json for every agent lacking the key profile;
# returns 3 when none lacks it. Names only the ref id, never a value.
build_plan() {
  local live states a missing targets="[]"
  live="$(live_config)" || exit $?
  states="$(key_states "$live")" || exit 2
  mapfile -t missing < <(jq -r '.[] | select(.profile | not) | .agent' <<< "$states")
  if ((${#missing[@]} == 0)); then
    say "every agent already has $PROFILE"
    return 3
  fi
  say "adding $PROFILE (SecretRef $KEY_REF) to: ${missing[*]}"
  for a in "${missing[@]}"; do
    targets="$(jq -c --arg a "$a" --arg p "$PROFILE" --arg id "$KEY_REF" '. + [{
      type: "auth-profiles.api_key.key", path: "profiles.\($p).key",
      pathSegments: ["profiles", $p, "key"], agentId: $a, authProfileProvider: "anthropic",
      ref: {source: "exec", provider: "sops", id: $id}}]' <<< "$targets")"
  done
  jq -n --argjson t "$targets" \
    '{version: 1, protocolVersion: 1, options: {scrubEnv: false, scrubAuthProfilesForProviderTargets: false}, targets: $t}' > "$work/plan.json"
}

# The one-line command a host operator runs for the offline step.
offline_cmd() { printf 'sudo -u lifekit bash %q offline-profiles' "$HERE/auth-mode.sh"; }

ensure_profiles() {
  local rc=0 log="$work/secrets-apply.log"
  build_plan || { rc=$?; ((rc == 3)) && return 0; exit 2; }
  "$DOCKER" exec -i "$cid" sh -c 'cat > /tmp/auth-mode-plan.json' < "$work/plan.json"
  oc secrets apply --from /tmp/auth-mode-plan.json --allow-exec --dry-run > "$log" 2>&1 &&
    oc secrets apply --from /tmp/auth-mode-plan.json --allow-exec >> "$log" 2>&1 &&
    oc secrets reload > /dev/null 2>&1 || rc=1
  "$DOCKER" exec "$cid" rm -f /tmp/auth-mode-plan.json
  if ((rc != 0)); then
    if grep -qi 'state database is busy' "$log"; then
      # OpenClaw 2026.11.4: secrets apply writes the state database, and a
      # running gateway holds it; there is no gateway route for this command.
      say "the running gateway holds OpenClaw's state database, so secrets apply cannot add the key profile."
      say "the gateway must be stopped for this one step. As a host operator (it stops the gateway; never an agent), run:"
      say "  $(offline_cmd)"
      say "then re-run: bash $HERE/auth-mode.sh api"
    else
      say "secrets apply failed for the key profile"
    fi
  fi
  return "$rc"
}

# offline_profiles: HOST OPERATOR ONLY. Same plan as ensure_profiles, applied by a
# one-shot container while the gateway is stopped, the pattern deploy-openclaw.sh
# uses for its offline steps. The gateway is started again on every exit path.
offline_profiles() {
  local rc=0 i
  stopped=0 # global: the EXIT trap reads it after this function returns
  build_plan || { rc=$?; ((rc == 3)) && return 0; exit 2; }
  REPO_DIR="${REPO_DIR:-$(cd "$HERE/../.." && pwd)}"
  # shellcheck source=../lib/deploy-common.sh disable=SC1091
  source "$HERE/../lib/deploy-common.sh"
  # the shared helpers define their own say/die; keep this script's (stderr)
  say() { echo "auth-mode: $*" >&2; }
  die() {
    say "$*"
    exit 2
  }
  restore_gateway() {
    ((stopped)) || return 0
    stopped=0
    say "starting openclaw-gateway again"
    openclaw_compose up -d openclaw-gateway > /dev/null || say "COULD NOT START THE GATEWAY: run 'docker compose -p openclaw up -d openclaw-gateway'"
  }
  trap 'restore_gateway; rm -rf "$work"' EXIT
  OPENCLAW_COMPOSE_AUTH_MODE="$(openclaw_auth_mode)" || exit 2
  export OPENCLAW_COMPOSE_AUTH_MODE
  local -a one_shot=(run --rm --no-deps -T -v "$work/plan.json:/tmp/auth-mode-plan.json:ro"
    --entrypoint openclaw openclaw-gateway secrets apply --from /tmp/auth-mode-plan.json --allow-exec)
  say "stopping openclaw-cli and openclaw-gateway"
  stopped=1
  openclaw_compose --profile cli stop openclaw-cli openclaw-gateway > /dev/null || rc=1
  ((rc != 0)) || openclaw_compose "${one_shot[@]}" --dry-run > /dev/null || rc=1
  ((rc != 0)) || openclaw_compose "${one_shot[@]}" > /dev/null || rc=1
  restore_gateway
  ((rc == 0)) || {
    say "offline secrets apply failed; the gateway was started again, the key profile is NOT added"
    return 1
  }
  cid=""
  for ((i = 0; i < 30; i++)); do
    cid="$(openclaw_gateway_id)" || return 1
    [[ -z "$cid" ]] || break
    sleep "$POLL"
  done
  if [[ -z "$cid" ]] || ! wait_ready; then
    say "gateway not healthy or still starting ${HEALTH_WAIT}s after the start"
    return 1
  fi
  oc secrets reload > /dev/null 2>&1 || {
    say "secrets reload failed"
    return 1
  }
  say "the key profile is in place; now run: bash $HERE/auth-mode.sh api"
}

# switch_to api|subscription
switch_to() {
  local target="$1" live patch rollback pending changed=0
  live="$(live_config)" || exit $?
  patch="$(patch_for "$target" "$live")"
  rollback="$(rollback_for "$patch" "$live")"
  pending="$(pending_paths "$patch" "$live")"
  if ((dry)); then
    say "dry run for $target mode; pending keys: ${pending:-none}"
    printf '%s\n' "$patch"
    printf '%s\n' "$patch" | oc config patch --stdin --dry-run > /dev/null || return 1
    return 0
  fi
  if [[ -z "$pending" ]]; then
    say "already in $target mode; config unchanged"
  else
    # A gateway in a crash loop (lifekit-stack#775) takes the patch and then
    # dies under the verification turns, so the rollback fails too: refuse
    # before touching the config unless it is healthy and started now.
    gateway_ready || {
      say "gateway unavailable: openclaw-gateway is not healthy or still starting; config unchanged"
      exit 3
    }
    say "$target mode: changing $(wc -l <<< "$pending" | tr -d ' ') config keys${reason:+ ($reason)}"
    printf '%s\n' "$patch" > "$work/patch.json"
    apply_patch "$work/patch.json" || {
      say "rolling back"
      printf '%s\n' "$rollback" > "$work/rollback.json"
      apply_patch "$work/rollback.json" || rollback_failed
      return 1
    }
    changed=1
  fi
  if ! verify_turns "$(provider_of "$target")"; then
    if ((changed)); then
      say "rolling back to $(other_mode "$target") mode"
      printf '%s\n' "$rollback" > "$work/rollback.json"
      apply_patch "$work/rollback.json" || rollback_failed
    fi
    return 1
  fi
  say "now in $target mode"
}

cmd_api() {
  local verdict res pct
  verdict="$(probe_key)"
  res="$(jq -r .result <<< "$verdict")"
  case "$dry:$res" in
    1:*) ;;
    *:rejected | *:exhausted | *:no-key)
      say "the API key is unusable ($res). Create a new Console key and keep it in Infinitary Secrets and publish it to the gateway file (docs/secrets-runbook.md "Replacing a value"), merge, then re-run."
      exit 2
      ;;
  esac
  if ((!force && !dry)); then
    pct="$(spend_json | jq -r 'if . == null then 0 else (.used_percent >= .fallback_percent) end')"
    [[ "$pct" != true ]] || die "estimated spend is past the fallback threshold; top up credit.json first (or --force)"
  fi
  if ((!dry)); then ensure_profiles || exit 1; fi
  switch_to api || exit 1
}

case "$cmd" in
  status) cmd_status ;;
  mode)
    live="$(live_agents)" || exit $?
    mode_of "$live"
    ;;
  probe) probe_key ;;
  api) cmd_api ;;
  subscription) switch_to subscription || exit 1 ;;
  ensure-profiles) ensure_profiles || exit 1 ;;
  offline-profiles) offline_profiles || exit 1 ;;
  *) die "usage: auth-mode.sh status [--json] [--quick] | api [--force] | subscription [--reason TEXT] | mode | probe | ensure-profiles | offline-profiles" ;;
esac
