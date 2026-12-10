#!/usr/bin/env bash
# Publish the fleet summary for the dashboard and Prometheus. Runs from
# lifekit-fleet-publisher.timer every minute as the account that owns the
# fleet homes, same shape as scripts/host-gauge/lifekit-gauges.sh.
#
#   arg 1  OUT_DIR       world-readable dir for the summary (default /var/lib/lifekit-fleet)
#   arg 2  TEXTFILE_DIR  node-exporter textfile directory (default /var/lib/node_exporter/textfile)
#
# Inputs (env): FM_HOMES is the space-separated list of fleet homes (absolute
# paths), default FM_HOME alone. A home's id is its directory's basename and
# must be unique. Each home's summary, ledger and data are its
# state/home-summary.json, state/fleet-ledger.jsonl and data/; its
# captain-hold CLI is its bin/fm-captain-hold.sh, and finished report_path
# values are relative to the home. For the first home only, SUMMARY_FILE,
# LEDGER_FILE, DATA_DIR, CAPTAIN_HOLD and REPORT_ROOT override those (tests,
# and a single-home run without FM_HOME). TASKS_AXI (default: tasks-axi on
# PATH, resolved to an absolute path) is a read-only CLI that runs from each
# home, where it finds that home's backlog. REPORT_URL_BASE (default
# "reports") prefixes published report URLs. LAVISH_STATE defaults to
# ~/.lavish-axi/state.json. FLEET_NOW pins the clock for tests. The fleet
# homes are only ever read, except for two opt-in writes: with FLEET_LAVISH_AXI
# set to the absolute path of lavish-axi, an open decision that has an ask with
# options and no board gets one (data/<decision id>/.lavish/board.html, opened
# as a Lavish session and bound to the decision; call_boards.py). With
# FLEET_LEDGER_ROTATE set to the absolute path of ledger-rotate.sh (installed
# as lifekit-fleet-ledger-rotate.sh), each run first hands it every home, and
# once per UTC month it moves a home's ledger records older than 35 days
# (except each call's first needs-decision record) into
# state/fleet-ledger-archive/ under the home's ledger lock, before any ledger
# is read this run (README "Ledger rotation").
#
# Writes OUT_DIR/home-summary.json (contract in README.md): every home's
# list fields concatenated, each item tagged with home_id; board_url on every
# open decision (an open Lavish session fed by its home's captain-hold
# binding, else the one whose file lives under that home's
# data/<decision id>/, else an http(s) address in the item's question, reason,
# summary or status text (a Lavish /session/<id> one first), else null), open_url
# the same way on active_children, queued and holds items, report_url on every
# landed item (the finished report.md copied to OUT_DIR/reports/<id>/report.md, else null),
# homes[] and published_epoch. A decision a home folds in from a child home
# this run also publishes (its id is a secondmate id in the home's
# data/secondmates.md whose "home:" path is a published home) is left out: the
# child's own summary is authoritative, so the owner's wait is counted once:
# the home's counts.decisions_open drops those items too, so it matches what is
# listed. counts also gains queued_open, the queued items with no hold. A
# queued list the home summary cut at its cap (an omitted "queued" entry) is
# completed from the home's backlog, read with its bin/fm-fleet-snapshot.sh
# --contribution-input, so every queued item, aged captain calls included, is
# listed.
# With one home every other field is its summary
# unchanged; with more, generated_epoch, valid, reason and counts are
# aggregated and the rest are the first home's.
# Also writes OUT_DIR/metrics/daily.jsonl: each home's
# data/fleet-metrics/daily.jsonl rows (schema fleet-metrics-daily.v1), validated
# and merged by (date, home) with the last row winning, so a rerun replaces a
# day and never duplicates it. Invalid rows are skipped and counted on stderr;
# a missing source leaves the output as it was.
# Items also gain started_at (active_children: the home ledger's latest
# task.dispatched), landed_at (landed: its task.merged, else task.cleaned_up)
# and priority (queued: the backlog line's "(priority: N)"); decisions_open
# items the snapshot gives no ask gain the validated data/<id>/ask.json (with
# its optional detail text when that is a string of at most 8000 characters).
# A remote home (the PC) appears in homes[] from its secondmate summary as
# state and last-seen only: the fresher of the copy this publisher reads from
# the PC itself on the slow "pc" cadence and a fleet home's cached copy. OUT_DIR/metrics also gets
# quota.jsonl and quota-snapshot.json: percentages and reset times only, never
# an account identifier (contract in README.md).
# status_page holds the living status page's sections, from fleet_status.py
# beside this script (FLEET_STATUS overrides; installed as
# lifekit-fleet-status.py): each on-host home's backlog records whole, a
# per-repo rollup, queue, intake depth, how-it-works links and the Grafana box
# dashboard link (FLEET_GRAFANA_URL; the host and quota series live there). It is
# null when the helper fails; the rest of the summary publishes regardless.
# Also writes OUT_DIR/taken-for-you.json, the "Taken for you" feed (contract in
# README.md): the last 200 actions the fleet took under a standing ruling,
# newest first, from the read-only fleet-policy logs in FLEET_POLICY_DIR
# (default ~/.local/state/fleet-policy), built by taken_feed.py beside this
# script (FLEET_TAKEN overrides; installed as lifekit-fleet-taken.py).
# Also writes OUT_DIR/screen-changes.json and OUT_DIR/screen-changes/<id>/*.png,
# the "Screen changes" feed (contract in README.md): the open or recently merged PRs that change a
# screen-baseline image, from screen_changes.py beside this script
# (FLEET_SCREENS overrides; installed as lifekit-fleet-screens.py).
# Also writes OUT_DIR/journal/activity.jsonl (one row per finished UTC day, a
# date already stored is never rewritten) and OUT_DIR/journal/retro/ (a board per
# 14 journal days), from activity_journal.py beside this script (FLEET_JOURNAL
# overrides; installed as lifekit-fleet-journal.py); contract in README.md.
# scheduled is the fleet's scheduled work as one list (README "Scheduled work"),
# built every run by scheduled.py beside this script (FLEET_SCHEDULED
# overrides; installed as lifekit-fleet-scheduled.py) from the repo's declared
# timers and cron rows (FLEET_SCHEDULED_MANIFEST, default the installed
# lifekit-fleet-scheduled.json beside the script), systemd, and the gateway's
# cron rows and Kit and Ledger standing intents cached in the state dir by the
# slow "scheduled" section; [] when it cannot be built.
# queue_runway weighs the workable queue against what the weekly quota still
# buys (README "Queue runway"), from queue_runway.py beside this script
# (FLEET_QUEUE_RUNWAY overrides; installed as lifekit-fleet-runway.py); null
# when the helper fails, and an unusable input is a named unknown, never zero.
# After the publish, queue_truth_alert.py (FLEET_QUEUE_TRUTH_ALERT overrides;
# installed as lifekit-fleet-queue-truth-alert.py) warns through notify-relay
# when a status_page.queue_truth count has been above zero for a day.
# The dashboard never reads Lavish or fleet-home state. Writes TEXTFILE_DIR/fleet.prom:
#   fleet_workers{state}                          active children by state, all homes
#   fleet_decisions_open                          open captain decisions (aged ones too), all homes
#   fleet_oldest_decision_age_seconds             0 when none are open
#   fleet_usage_limit_events_1h                   ledger lines naming a usage limit in the last hour
#   fleet_summary_valid                           1 when every home's summary calls itself valid
#   fleet_summary_generated_timestamp_seconds     the oldest home's generated_epoch
#   fleet_home_summary_valid{home}                the same per home; 0 for one not published
#   fleet_home_summary_generated_timestamp_seconds{home}
#   fleet_home_summary_invalid_reason{home,kind}  1 per invalid home, info-style: kind is the summary's
#                                                 invalidity.kind (unpublished / unspecified when it has none);
#                                                 the reason text is the homes[] row's, on the fleet page
#   fleet_scout_judge_lag_days                    days since the oldest announced scout day newer than the newest
#                                                 judged day was announced, 0 when the judge is current; absent
#                                                 when the judge is not read
#   fleet_stalled_items{source="note"}            fm-inbox notes past inbox.hours, all homes; absent when unread
#   fleet_stalled_oldest_age_seconds{source="note"}  the oldest of them, 0 when none
#   fleet_publisher_last_success_timestamp_seconds
# Both files are replaced atomically. Every run owns a private working
# directory under OUT_DIR (.work.*), never /tmp, so nothing else on a busy host
# can clear it mid-run; one a killed run left behind is removed after a day.
# Cadence: the summary, fleet.prom (the freshness stamp), daily metrics, quota and
# the taken feed run every run, status_page is rebuilt every run too. The two
# slow helpers run on a slower cadence, after the stamp is already written:
# the screen changes feed (gh, tens of seconds) every FLEET_SCREENS_EVERY seconds
# (default 300) and the activity journal (a row per finished day) every
# FLEET_JOURNAL_EVERY seconds (default 900), and the gateway read behind
# scheduled (openclaw cron list, ~10 s and ~9 CPU seconds) every
# FLEET_SCHEDULED_EVERY seconds (default 900, issue 890), and the PC's own summary read (ssh, bounded by
# PC_FETCH_TIMEOUT, default 45) every PC_FETCH_EVERY seconds (default 300);
# none starts once the run is
# FLEET_SLOW_BUDGET seconds old (default 120), it stays due for the next run.
# A section not due leaves its previous output as it was. Cadence stamps live in
# the state dir (cadence-<section>), measured on the run's own clock (FLEET_NOW in
# tests). A run that dies before fleet.prom is replaced still refreshes
# its freshness gauges (fleet_summary_valid, fleet_summary_generated_*,
# fleet_home_summary_*) in place from each readable home's own summary, so a
# failed publish never leaves the stamp to age out on its own. Each run ends
# with one stderr "timings_ms" line (seconds per section, and which sections the
# cadence or the budget skipped), which lands in the unit's journal.
# A home whose summary is missing,
# malformed, or looks like it carries a credential is left out and listed in
# homes[] as unpublished; the others still publish, and the run exits nonzero
# so the unit's failure shows. When no home can be published nothing is
# written, so the stale-file rules fire instead of the dashboard showing an
# empty fleet.
set -euo pipefail
OUT_DIR="${1:-/var/lib/lifekit-fleet}"
TEXTFILE_DIR="${2:-/var/lib/node_exporter/textfile}"
TASKS_AXI="${TASKS_AXI:-$(command -v tasks-axi || true)}"
REPORT_URL_BASE="${REPORT_URL_BASE:-reports}"
LAVISH_STATE="${LAVISH_STATE:-$HOME/.lavish-axi/state.json}"
NOW="${FLEET_NOW:-$(date +%s)}"
CREDENTIAL_RE='sk-ant-|gh[pousr]_[A-Za-z0-9]{20}|github_pat_|xox[abprs]-|tskey-|AKIA[0-9A-Z]{16}|BEGIN [A-Z ]*PRIVATE KEY|bot[0-9]{6,}:[A-Za-z0-9_-]{20,}|eyJ[A-Za-z0-9_-]{10,}\.eyJ'
SLUG_RE='^[A-Za-z0-9][A-Za-z0-9._-]*$'
DAILY_SCHEMA='fleet-metrics-daily.v1'
DAILY_MAX_BYTES=4194304
ASK_MAX_BYTES=65536
PC_HOME_ID="${PC_HOME_ID:-pc}"
PC_STALE_SECONDS="${PC_STALE_SECONDS:-1200}"
STATE_DIR="${FLEET_STATE_DIR:-${STATE_DIRECTORY:-$HOME/.local/state/lifekit-fleet-publisher}}"
SCREENS_EVERY="${FLEET_SCREENS_EVERY:-300}"
JOURNAL_EVERY="${FLEET_JOURNAL_EVERY:-900}"
SCHEDULED_EVERY="${FLEET_SCHEDULED_EVERY:-900}"
SLOW_BUDGET="${FLEET_SLOW_BUDGET:-120}"
PC_FETCH_EVERY="${PC_FETCH_EVERY:-300}"
PC_FETCH_TIMEOUT="${PC_FETCH_TIMEOUT:-45}"
PC_FETCH_MAX_BYTES=1048576
WORK_STALE_MINUTES=1440

read -r -a homes <<< "${FM_HOMES:-${FM_HOME:-}}"
if ((${#homes[@]} == 0)); then
  [[ -n "${SUMMARY_FILE:-}" ]] || {
    echo "fleet-publisher: set FM_HOMES or FM_HOME (or SUMMARY_FILE)" >&2
    exit 2
  }
  homes=("")
fi
ids=()
for home in "${homes[@]}"; do
  [[ -z "$home" || "$home" == /* ]] || {
    echo "fleet-publisher: fleet home $home is not an absolute path" >&2
    exit 2
  }
  id="$(basename "${home:-$(dirname "$(dirname "$(realpath -m "$SUMMARY_FILE")")")}")"
  [[ "$id" =~ $SLUG_RE && " ${ids[*]} " != *" $id "* ]] || {
    echo "fleet-publisher: fleet home ${home:-$SUMMARY_FILE} needs a unique id; $id is not one" >&2
    exit 2
  }
  ids+=("$id")
done

# summary_problem <summary file>: why the summary cannot be published, else nothing.
summary_problem() {
  if ! jq -e '(.schema // "" | startswith("fm-secondmate-home-summary.")) and (.generated_epoch | type == "number")' \
    "$1" > /dev/null 2>&1; then
    echo "summary is missing or not a home summary"
  # The summary carries task names and reasons only. Refuse to publish
  # world-readable if a credential ever lands in it.
  elif grep -Eq "$CREDENTIAL_RE" "$1"; then
    echo "summary looks like it holds a credential"
  fi
}

# Per-section timing and cadence (header "Cadence"). tick <section> closes the
# section that began at the previous tick; a section that did not run is listed
# in skipped as <section>:<why>.
timings=() skipped=()
last_tick="${EPOCHREALTIME/[.,]/}"
run_start="$last_tick"
tick() {
  local n="${EPOCHREALTIME/[.,]/}"
  timings+=("$1 $(((n - last_tick) / 1000))")
  last_tick="$n"
}
# section_due <section> <every seconds>: true when it last started at least that
# long ago on the run's clock (never, or a stamp from the future, counts as due).
section_due() {
  local last=0
  [[ ! -r "$STATE_DIR/cadence-$1" ]] || read -r last < "$STATE_DIR/cadence-$1" || true
  [[ "$last" =~ ^[0-9]+$ ]] || last=0
  ((NOW - last >= $2 || last > NOW))
}
# run_slow <screens|journal|scheduled|pc> <every seconds>: runs the section's function when it is
# due and the run is still inside SLOW_BUDGET seconds, and returns its
# status; otherwise records the skip and returns 0, leaving the section's
# previous output in place. The cadence stamp is written when the section starts,
# so a failing helper is retried on cadence, not every minute.
run_slow() {
  local section="$1" every="$2" status=0
  if ! section_due "$section" "$every"; then
    skipped+=("$section:cadence")
  elif ((SECONDS > SLOW_BUDGET)); then
    skipped+=("$section:budget")
  else
    if install -d -m 700 "$STATE_DIR"; then printf '%s\n' "$NOW" > "$STATE_DIR/cadence-$section" || true; fi
    case "$section" in
      screens) publish_screens || status=$? ;;
      journal) publish_journal || status=$? ;;
      scheduled) refresh_scheduled_gateway || status=$? ;;
      pc) fetch_pc_summary || status=$? ;;
    esac
  fi
  tick "$section"
  return "$status"
}

# refresh_stamp: a run that dies before fleet.prom is replaced still moves the
# freshness gauges. They are rewritten in place from each readable home's own
# summary (its real generated_epoch, so a home whose loop died still ages);
# every other line, and fleet_publisher_last_success, stay as the last good run
# left them. With no home readable nothing changes, so the stale-file rules fire.
# shellcheck disable=SC2317,SC2329 # runs from the EXIT trap
refresh_stamp() {
  local prom="$TEXTFILE_DIR/fleet.prom" tmp i src id problem epoch kind min="" all_valid=1 lines=()
  [[ -r "$prom" ]] || return 0
  for i in "${!homes[@]}"; do
    src="${homes[$i]}/state/home-summary.json"
    ((i != 0)) || src="${SUMMARY_FILE:-$src}"
    id="${ids[$i]}"
    problem="$(summary_problem "$src")"
    if [[ -n "$problem" ]]; then
      all_valid=0
      lines+=("fleet_home_summary_valid{home=\"$id\"} 0" "fleet_home_summary_invalid_reason{home=\"$id\",kind=\"unpublished\"} 1")
      continue
    fi
    epoch="$(jq -r '.generated_epoch | floor' "$src")"
    if [[ "$(jq -r '.valid == true' "$src")" == true ]]; then
      lines+=("fleet_home_summary_valid{home=\"$id\"} 1")
    else
      all_valid=0
      lines+=("fleet_home_summary_valid{home=\"$id\"} 0")
      kind="$(jq -r '(.invalidity.kind? // "unspecified") | tostring | gsub("[^A-Za-z0-9_]"; "_")' "$src")"
      lines+=("fleet_home_summary_invalid_reason{home=\"$id\",kind=\"$kind\"} 1")
    fi
    lines+=("fleet_home_summary_generated_timestamp_seconds{home=\"$id\"} $epoch")
    [[ -n "$min" ]] && ((min <= epoch)) || min="$epoch"
  done
  [[ -n "$min" ]] || return 0
  tmp="$(mktemp "$TEXTFILE_DIR/.fleet.XXXXXX")" || return 0
  {
    grep -Ev '^fleet_(summary_valid|summary_generated_timestamp_seconds|home_summary_valid\{|home_summary_invalid_reason\{|home_summary_generated_timestamp_seconds\{)' "$prom" || true
    printf 'fleet_summary_valid %s\n' "$all_valid"
    printf 'fleet_summary_generated_timestamp_seconds %s\n' "$min"
    printf '%s\n' "${lines[@]}"
  } > "$tmp"
  if chmod 644 "$tmp" && mv -f "$tmp" "$prom"; then :; else rm -f "$tmp"; fi
  echo "fleet-publisher: the run ended before fleet.prom was replaced; its freshness gauges were refreshed from the homes' own summaries" >&2
}

# write_timings: one stderr line for the unit's journal.
# shellcheck disable=SC2317,SC2329 # runs from the EXIT trap
write_timings() {
  local entry total=$(((${EPOCHREALTIME/[.,]/} - run_start) / 1000))
  local line="fleet-publisher: timings_ms total=$total"
  for entry in "${timings[@]}"; do line+=" ${entry% *}=${entry##* }"; done
  ((${#skipped[@]} == 0)) || line+=" skipped=$(IFS=,; echo "${skipped[*]}")"
  echo "$line" >&2
}

# The run owns everything it creates, from the first line to its exit: the
# working directory sits beside the output, where no /tmp cleaner reaches it.
summary_tmp="" prom_tmp="" work="" reports_tmp="" core_done=0
# shellcheck disable=SC2317,SC2329 # runs from the EXIT trap
on_exit() {
  local status=$?
  trap - EXIT
  set +e
  ((core_done)) || refresh_stamp
  write_timings
  rm -rf "$summary_tmp" "$prom_tmp" "$work" "$reports_tmp"
  exit "$status"
}
trap 'on_exit' EXIT
find "$OUT_DIR" -maxdepth 1 \( -name '.work.*' -o -name '.reports.*' -o -name '.home-summary.*' \) \
  -mmin "+$WORK_STALE_MINUTES" -exec rm -rf {} + 2> /dev/null || true
work="$(mktemp -d "$OUT_DIR/.work.XXXXXX")"
summary_tmp="$(mktemp "$OUT_DIR/.home-summary.XXXXXX")"
prom_tmp="$(mktemp "$TEXTFILE_DIR/.fleet.XXXXXX")"
reports_tmp="$(mktemp -d "$OUT_DIR/.reports.XXXXXX")"
# read_lavish: snapshot the Lavish sessions for this run; a missing or broken
# state file is an empty one.
read_lavish() {
  { [[ -r "$LAVISH_STATE" ]] && jq -c 'objects' "$LAVISH_STATE" 2> /dev/null; } > "$work/lavish.json" || true
}
read_lavish
for f in homes.jsonl published.jsonl metrics.jsonl reports.tsv daily-source.jsonl quota-source.jsonl; do : > "$work/$f"; done

# Everything below is read-only access to the fleet homes. A source that is
# missing or fails only drops the field it feeds; it never fails the publish.
# daily_rows <home id or "">: stdin is JSONL; prints each valid
# fleet-metrics-daily.v1 row projected to the published fields. With a home id
# the row's home must match it; "" accepts any well-formed home id. Counts are
# non-negative integers; the nullable gauges may be null or absent.
daily_rows() {
  jq -cR --arg schema "$DAILY_SCHEMA" --arg slug "$SLUG_RE" --arg hid "$1" '
    def count: type == "number" and . >= 0 and . == floor;
    def amount: type == "number" and . >= 0;
    def nullable: . == null or amount;
    fromjson? | objects
    | select(.schema == $schema
        and (.date | type == "string" and test("^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$"))
        and (.home | type == "string" and test($slug) and ($hid == "" or . == $hid))
        and (.computed_at | type == "string")
        and (.partial | type == "boolean") and (.backfilled | type == "boolean")
        and all(.runs, .first_pass_runs, .fix_rounds, .merged_prs, .weighted_tokens, .peak_workers,
                .asks_avoidable; count)
        and (.stall_task_hours | amount)
        and (.asks_new | type == "object" and all(.t0, .t1, .t2, .untiered; count))
        and all(.ask_answer_hours_median, .allowance_week_pct, .five_hour_peak_pct, .mem_available_min,
                .swap_used_max, .psi_some_max; nullable)
        and (.by_tier | type == "object"
             and all(.[]; type == "object" and (.runs | count) and (.first_pass | count))))
    | {schema, date, home, computed_at, partial, backfilled, runs, first_pass_runs, fix_rounds,
       merged_prs, weighted_tokens, stall_task_hours,
       asks_new: (.asks_new | {t0, t1, t2, untiered}), asks_avoidable,
       ask_answer_hours_median, allowance_week_pct, five_hour_peak_pct, by_tier: (.by_tier | map_values({runs, first_pass})), peak_workers,
       mem_available_min, swap_used_max, psi_some_max}'
}

# quota_rows <slot map file>: stdin is quota.jsonl; prints each usable row
# reduced to percentages, reset times and a slot number. The file holds
# "<account key>=<slot>" entries; the key is looked up there and never printed,
# a row whose key has no slot is skipped, and every other field is dropped.
quota_rows() {
  jq -cRs --rawfile map "$1" '
    def pct: if . == null then null elif type == "number" and . >= 0 and . <= 100 then . else error("pct") end;
    def window: (if type == "object" then . else {} end)
      | {percent_used: (.percent_used | pct),
         resets_at: (.resets_at | if type == "string" and test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+(Z|[+-][0-9:]+)$") then . else null end)};
    ($map | split("\\s+"; null) | map(select(contains("=")) | split("=") | {(.[0]): (.[1] | tonumber? // null)}) | add // {}) as $given
    | [split("\n")[] | fromjson? | objects | select(.ts | type == "number")][]
    | (.account_key // "") as $k
    | try ({ts: (.ts | floor),
            slot: (if $k == "" then null else ($given[$k] // error("slot")) end),
            five_hour: (.five_hour | window), seven_day: (.seven_day | window), fable_week: (.fable_week | window)}) catch empty'
}

# assign_quota_slots <map file>: writes the slot map quota_rows reads. Each
# account key in the quota source gets the next free slot the first time it is
# seen, recorded by the key's sha256 in a ledger under the publisher's own state
# directory (FLEET_STATE_DIR, else STATE_DIRECTORY, else
# ~/.local/state/lifekit-fleet-publisher), never under OUT_DIR, and never
# reassigned. QUOTA_SLOT_MAP ("<account key>=<slot> ...") pins keys and wins.
assign_quota_slots() {
  local state="${FLEET_STATE_DIR:-${STATE_DIRECTORY:-$HOME/.local/state/lifekit-fleet-publisher}}"
  local ledger="$state/quota-slots" next=1 key hash pin h s
  local -A known=() pinned=()
  if [[ -r "$ledger" ]]; then
    while read -r h s; do
      [[ "$h" =~ ^[0-9a-f]{64}$ && "$s" =~ ^[0-9]+$ ]] || continue
      known[$h]="$s"
      ((s < next)) || next=$((s + 1))
    done < "$ledger"
  fi
  for pin in ${QUOTA_SLOT_MAP:-}; do
    [[ "$pin" =~ ^([^=]+)=([0-9]+)$ ]] || continue
    pinned[${BASH_REMATCH[1]}]="${BASH_REMATCH[2]}"
    ((BASH_REMATCH[2] < next)) || next=$((BASH_REMATCH[2] + 1))
  done
  : > "$1"
  while read -r key; do
    [[ -n "$key" && -z "${pinned[$key]-}" ]] || continue
    hash="$(printf %s "$key" | sha256sum)"
    hash="${hash%% *}"
    if [[ -z "${known[$hash]-}" ]]; then
      install -d -m 700 "$state" || return 1
      known[$hash]="$next"
      printf '%s %s\n' "$hash" "$next" >> "$ledger" || return 1
      chmod 600 "$ledger" || return 1
      next=$((next + 1))
    fi
    printf '%s=%s\n' "$key" "${known[$hash]}" >> "$1"
  done < <(jq -Rrs '
    [split("\n")[] | fromjson? | objects | select(.ts | type == "number")] | sort_by(.ts)
    | reduce (.[].account_key | strings | select(test("^[A-Za-z0-9._:-]+$"))) as $k ([]; if index($k) == null then . + [$k] else . end)
    | .[]' "$work/quota-source.jsonl")
  for key in "${!pinned[@]}"; do printf '%s=%s\n' "$key" "${pinned[$key]}" >> "$1"; done
}

tsv_to_object() { jq -Rn '[inputs | split("\t") | select(length == 2) | {(.[0]): .[1]}] | add // {}'; }

# The counts a home publishes, as a jq function over its whole summary:
# decisions_open loses the items this home folds in from a child home that is
# also published (the list drops them below), so the count matches the listed
# items instead of double-counting the child's own; queued_open is the queued
# items nobody holds (no hold_kind and no hold_bucket), which counts.queued
# includes. Both come from the capped lists, so a count beyond the cap is only
# reduced by the folded items that are listed.
read -r -d '' PUBLISHED_COUNTS <<'JQ' || true
def published_counts($folded):
  (.decisions_open // []) as $dec
  | .queued as $queued
  | .counts
  | if type != "object" then .
    else
      (if (.decisions_open | type) == "number" then
         .decisions_open = ([.decisions_open - ([$dec[] | select(.id as $i | $folded | index($i))] | length), 0] | max)
       else . end)
      | (if ($queued | type) == "array" then
           .queued_open = ([$queued[] | select(type == "object" and (.hold_kind // null) == null and (.hold_bucket // null) == null)] | length)
         else . end)
    end;
JQ

# ensure_call_boards <home dir> <data dir> <captain-hold> <published rows file>
# Opens a Lavish board for each open decision in the rows that has an ask with
# options and no board (call_boards.py, beside this script or installed as
# lifekit-fleet-boards.py), and refreshes the Lavish snapshot. Returns 0 only
# when a board was opened, so the caller rebuilds the rows. Off unless
# FLEET_LAVISH_AXI names an executable lavish-axi: it is the one place this
# script writes into a fleet home (data/<decision id>/.lavish/board.html) and
# starts a Lavish session, so a box opts in. A failure is logged and never
# fails the publish.
ensure_call_boards() {
  local home="$1" data_dir="$2" hold="$3" rows="$4" helper here created=""
  [[ -n "${FLEET_LAVISH_AXI:-}" ]] || return 1
  [[ -x "$FLEET_LAVISH_AXI" ]] || {
    echo "fleet-publisher: FLEET_LAVISH_AXI $FLEET_LAVISH_AXI is not executable; no call boards" >&2
    return 1
  }
  [[ -x "$hold" ]] || hold=""
  here="$(dirname "$(realpath "$0")")"
  for helper in "$here/call_boards.py" "$here/lifekit-fleet-boards.py" ""; do
    [[ -z "$helper" || -r "$helper" ]] && break
  done
  [[ -n "$helper" ]] || {
    echo "fleet-publisher: no call_boards.py; no call boards" >&2
    return 1
  }
  jq -c '(.decisions_open // [])[]
    | select(type == "object" and .board_url == null and (.ask | type) == "object" and ((.ask.options // []) | length) > 0)
    | {id, ask}' "$rows" > "$hw/needs-board.jsonl" 2> /dev/null || return 1
  [[ -s "$hw/needs-board.jsonl" ]] || return 1
  created="$(timeout 150 python3 -I "$helper" --data-dir "$data_dir" --lavish-axi "$FLEET_LAVISH_AXI" \
    ${hold:+--hold "$hold"} ${home:+--home "$home"} < "$hw/needs-board.jsonl")" \
    || echo "fleet-publisher: $id: call boards: the helper failed" >&2
  [[ -n "$created" ]] || return 1
  read_lavish
}

# publish_home <home dir> <home id> <summary> <ledger> <data dir> <captain-hold> <report root>
# Writes the home's published summary, metrics and homes[] entry under $work
# and copies its reports into $reports_tmp.
publish_home() {
  local home="$1" id="$2" summary_file="$3" ledger_file="$4" data_dir="$5" hold="$6" report_root="$7"
  local hw="$work/home-$id" seg origin out listed data_real src path rid seen kept
  mkdir "$hw"
  # Secondmate ids whose home is another published home: their decisions are
  # that home's own, folded into this one by the parent.
  jq -Rn --slurpfile pub "$work/publishable.json" --arg self "$home" '
    [inputs
     | capture("^- (?<id>[A-Za-z0-9][A-Za-z0-9._-]*) - .*(\\(|; )home: (?<home>[^;)]+)[;)]")?
     | select(.home as $h | $h != $self and ($pub[0] | index($h)))
     | .id]' "$data_dir/secondmates.md" > "$hw/folded.json" 2> /dev/null || echo '[]' > "$hw/folded.json"
  # The ledger is megabytes: hand it to jq as files, never as arguments.
  : > "$hw/ledger.jsonl"
  [[ -r "$ledger_file" ]] && jq -cR 'fromjson? | objects' "$ledger_file" > "$hw/ledger.jsonl"

  # The summary lists at most its cap of queued rows (an omitted "queued"
  # entry counts the rest), and the cut ones are the oldest: an aged captain
  # call or a priority-0 row past the cap would not be on the page. Then the
  # home's own backlog read (bin/fm-fleet-snapshot.sh --contribution-input:
  # the summary's parser and hold classifier, no workers observed, nothing
  # written but its temp files, which go under $hw) supplies every queued row
  # the list lacks, in the summary's row shape and order, and the omitted
  # entry goes. A read that fails leaves the list as the summary gave it.
  if [[ -n "$home" ]] && jq -e 'any((.omitted | arrays | .[]); .surface? == "queued")' "$summary_file" > /dev/null 2>&1; then
    if [[ ! -x "$home/bin/fm-fleet-snapshot.sh" ]]; then
      echo "fleet-publisher: $id: no bin/fm-fleet-snapshot.sh; queued rows past the summary's cap are not listed" >&2
    elif ! FM_HOME="$home" TMPDIR="$hw" timeout 20 "$home/bin/fm-fleet-snapshot.sh" --contribution-input \
      > "$hw/backlog.json" 2> "$hw/backlog.err"; then
      echo "fleet-publisher: $id: backlog read failed: $(head -c 200 "$hw/backlog.err")" >&2
    elif jq --slurpfile b "$hw/backlog.json" '
        def trunc($n): tostring | gsub("\\s+"; " ") | if length > $n then .[:$n] + "…" else . end;
        def opt($n): if . == null then null else trunc($n) end;
        def filed_epoch:
          (.since // null) as $f
          | if ($f | type) != "string" then null
            elif ($f | test("T")) then try ($f | fromdateiso8601) catch null
            else try (($f + "T00:00:00Z") | fromdateiso8601) catch null end;
        def newest_filed_first:
          to_entries
          | sort_by((.value | filed_epoch) as $e | if $e == null then [1, 0, .key] else [0, -$e, .key] end)
          | map(.value);
        ([(.queued | arrays | .[]) | objects | .id | strings]) as $listed
        | ([(.active_children | arrays | .[]) | objects | .id | strings]) as $working
        | ([$b[0].backlog.records | arrays | .[] | objects
            | select(.structured == true and (.id | type) == "string" and (.id as $i | $listed | index($i) | not)
                and (.hold_bucket != null or .state == "queued"
                     or (.state == "in_flight" and .current_role == "held" and (.id as $i | $working | index($i) | not))))
            | {id: (.id | trunc(120)), title: (.title | trunc(120)),
               question: (if .hold_kind == "captain" then (.title + ": " + .hold_reason) else null end),
               blocked_by: (.blocked_by | opt(120)),
               blocked_by_ids: ((.blocked_by_ids // []) | map(trunc(120))),
               unresolved_blocker_ids: ((.unresolved_blocker_ids // []) | map(trunc(120))),
               blocked_reason: (.blocked_reason | opt(160)), hold_reason: (.hold_reason | opt(160)),
               hold_kind: (.hold_kind | opt(40)), hold_until: (.hold_until | opt(40)),
               hold_bucket: (.hold_bucket // null), hold_age_days: (.hold_age_days // null),
               captain_actionable: (.captain_actionable // false),
               repo: (.repo | opt(120)), kind: (.kind | opt(40)), since: (.since | opt(40))}]) as $missing
        | .queued = ((.queued | arrays) // []) + ($missing | map(select(.captain_actionable != true)) | newest_filed_first)
            + ($missing | map(select(.captain_actionable == true)) | newest_filed_first)
        | .omitted |= map(select(.surface? != "queued"))' "$summary_file" > "$hw/full.json" 2> "$hw/full.err"; then
      # The summary passed the credential check, so a match is in a row read here.
      if grep -Eq "$CREDENTIAL_RE" "$hw/full.json"; then
        echo "fleet-publisher: $id: a queued row past the cap looks like it holds a credential; those rows are not listed" >&2
      else
        summary_file="$hw/full.json"
      fi
    else
      echo "fleet-publisher: $id: queued rows past the cap not added: $(head -c 200 "$hw/full.err")" >&2
    fi
  fi

  # Captain calls older than the snapshot's aging threshold: the summary
  # buckets an undated captain hold that old as "aged" and leaves it out of
  # decisions_open, though the captain still owes it. Its queued row carries it;
  # it joins decisions_open (and counts.decisions_open) in the snapshot's own
  # captain-hold shape. Every call then gets days_waited: whole days since its
  # ledger needs-decision line, else its hold_age_days plus the whole days since
  # the summary was generated, so the number grows with the publisher's clock.
  jq --slurpfile ledger "$hw/ledger.jsonl" --argjson now "$NOW" '
    def later: [((($now - .generated_epoch) / 86400) | floor), 0] | max;
    def opened($d):
      [$ledger[] | select(.task == $d.id and .key != null and .key == $d.key and .state == "needs-decision") | .ts | numbers] | min;
    def waited($later):
      (opened(.) as $o | if $o != null then [((($now - $o) / 86400) | floor), 0] | max else null end)
      // (if (.hold_age_days | type) == "number" then (.hold_age_days | floor) + $later else null end);
    later as $later
    | ((.decisions_open | arrays) // []) as $dec
    | [$dec[] | objects | .id] as $listed
    | [(.queued | arrays | .[]) | objects
       | select(.hold_bucket == "aged" and (.id | type) == "string" and (.id as $i | $listed | index($i) | not))
       | {id, key: .id, verb: "captain-hold", summary: .title, reason: .hold_reason,
          question: (.question // .title), hold_until: (.hold_until // null), hold_bucket,
          hold_age_days: (.hold_age_days // null), source: "backlog"}] as $aged
    | if (.decisions_open | type) == "array" or ($aged | length) > 0 then
        .decisions_open = [($dec + $aged)[] | if type == "object" then . + {days_waited: waited($later)} else . end]
      else . end
    | if ($aged | length) > 0 and (.counts | type) == "object" and (.counts.decisions_open | type) == "number"
      then .counts.decisions_open += ($aged | length) else . end' \
    "$summary_file" > "$hw/summary.json" 2> "$hw/aged.err" \
    || { echo "fleet-publisher: $id: aged captain calls not read: $(head -c 200 "$hw/aged.err")" >&2
         cp "$summary_file" "$hw/summary.json"; }
  summary_file="$hw/summary.json"

  # Start and land times from the ledger: the latest dispatch of each task, and
  # its merge (else its cleanup) as the landing.
  jq -n 'reduce (inputs | select((.task | type) == "string" and (.ts | type) == "number"
                                 and (.event == "task.dispatched" or .event == "task.merged" or .event == "task.cleaned_up"))) as $e
      ({started: {}, merged: {}, cleaned: {}};
       if $e.event == "task.dispatched" then .started[$e.task] = ([.started[$e.task], $e.ts] | max)
       elif $e.event == "task.merged" then .merged[$e.task] = ([.merged[$e.task], $e.ts] | max)
       else .cleaned[$e.task] = ([.cleaned[$e.task], $e.ts] | max) end)
      | {started, landed: (.cleaned + .merged)}' "$hw/ledger.jsonl" > "$hw/times.json" 2> /dev/null \
    || echo '{"started":{},"landed":{}}' > "$hw/times.json"

  # Backlog priority per task id: the "(priority: N)" on its "- [ ] <id> - ..." line.
  jq -Rn '[inputs
      | capture("^- \\[.\\] (?<id>[A-Za-z0-9][A-Za-z0-9._-]*) - .*\\(priority: (?<p>[0-9]+)\\)")?
      | {(.id): (.p | tonumber)}] | add // {}' "$data_dir/backlog.md" > "$hw/priority.json" 2> /dev/null \
    || echo '{}' > "$hw/priority.json"

  # Structured asks: data/<decision id>/ask.json, read under the guards the
  # reports use, for the decisions the snapshot gives no ask. One that fails a
  # check is skipped and logged, never fatal.
  : > "$hw/asks.tsv"
  data_real="$(realpath -e "$data_dir" 2> /dev/null || true)"
  while IFS= read -r rid; do
    [[ "$rid" =~ $SLUG_RE && "$rid" != *..* && -n "$data_real" ]] || continue
    src="$(realpath -e "$data_dir/$rid/ask.json" 2> /dev/null)" || continue
    [[ "$src" == "$data_real"/* && -f "$src" && -s "$src" ]] || continue
    if [[ $(stat -c %s "$src") -gt $ASK_MAX_BYTES ]]; then
      echo "fleet-publisher: $id: $rid/ask.json is over $ASK_MAX_BYTES bytes; not read" >&2
    elif grep -Eq "$CREDENTIAL_RE" "$src"; then
      echo "fleet-publisher: $id: $rid/ask.json looks like it holds a credential; not read" >&2
    elif out="$(jq -c --arg slug "$SLUG_RE" '
        select(type == "object"
          and (.question | type == "string" and length > 0 and length <= 2000)
          and (.options | type == "array" and length <= 6
               and all(.[]; type == "object" and (.id | type == "string" and test($slug) and length <= 64)
                            and (.label | type == "string" and length > 0 and length <= 200)
                            and ((.recommended // false) | type == "boolean"))
               and ([.[] | select(.recommended == true)] | length <= 1)
               and (length == 0 or ([.[] | select(.recommended == true)] | length) == 0 or .[0].recommended == true))
          and (.free_text_allowed | type == "boolean")
          and ((.link // null) | . == null or (type == "string" and test("^https://[^ ]+$") and length <= 500)))
        | {question, options: [.options[] | {id, label, recommended: (.recommended // false)}],
           free_text_allowed, link: (.link // null)}
          + (if .detail | type == "string" and length > 0 and length <= 8000 then {detail} else {} end)' "$src" 2> /dev/null)" && [[ -n "$out" ]]; then
      printf '%s\t%s\n' "$rid" "$out" >> "$hw/asks.tsv"
    else
      echo "fleet-publisher: $id: $rid/ask.json is not a valid ask; not read" >&2
    fi
  done < <(jq -r '(.decisions_open // [])[] | select(.ask == null) | .id | strings' "$summary_file")
  jq -Rn '[inputs | split("\t") | select(length == 2) | {(.[0]): (.[1] | fromjson)}] | add // {}' < "$hw/asks.tsv" > "$hw/asks.json"

  # Open Lavish sessions this home's captain-hold binding feeds: session -> origin.
  # Source id convention: lavish-<last segment of the session url>. The CLI
  # takes its home from FM_HOME, so each call names this one.
  : > "$hw/bound.tsv"
  if [[ -n "$hold" && -x "$hold" ]]; then
    while IFS= read -r seg; do
      [[ "$seg" =~ $SLUG_RE ]] || continue
      origin="$(FM_HOME="${home:-${FM_HOME:-}}" timeout 10 "$hold" binding "lavish-$seg" 2> /dev/null)" || continue
      printf '%s\t%s\n' "$seg" "${origin:-(any)}" >> "$hw/bound.tsv"
    done < <(jq -r '(.sessions // {}) | to_entries[] | .value
      | select(.status != "ended" and (.url | type == "string")) | .url | split("/") | last' "$work/lavish.json")
  fi
  tsv_to_object < "$hw/bound.tsv" > "$hw/bound.json"

  # A bound board need not live under the decision's own directory: the hold
  # records the origin task whose directory holds it. Look that up only for
  # decisions the directory lookup cannot place, and only when a board is
  # bound. tasks-axi finds the backlog from its working directory, so it runs
  # from the home. A decision with no backlog record in this home is normal and
  # is not asked about: show runs only for ids the home's own list returned. A
  # failed list or show is logged and the decision falls back to the directory
  # lookup.
  : > "$hw/origins.tsv"
  if [[ -s "$hw/bound.tsv" ]]; then
    if [[ -z "$home" || ! -x "$TASKS_AXI" ]]; then
      echo "fleet-publisher: $id: no home or executable TASKS_AXI; hold origins are not looked up" >&2
    elif ! listed="$(cd "$home" && FM_HOME="$home" PATH="$(dirname "$TASKS_AXI"):$PATH" timeout 20 "$TASKS_AXI" list --limit 1000 --fields priority 2> "$hw/tasks-axi.err")"; then
      echo "fleet-publisher: $id: tasks-axi list failed: $(head -c 200 "$hw/tasks-axi.err")" >&2
    else
      # Row ids lead their line and are slugs; titles are quoted, never at the margin.
      sed -n 's/^  \([A-Za-z0-9][A-Za-z0-9._-]*\),.*/\1/p' <<< "$listed" > "$hw/backlog-ids.txt"
      while IFS= read -r rid; do
        grep -Fxq -- "$rid" "$hw/backlog-ids.txt" || continue
        if out="$(cd "$home" && FM_HOME="$home" PATH="$(dirname "$TASKS_AXI"):$PATH" timeout 10 "$TASKS_AXI" show "$rid" --full 2> "$hw/tasks-axi.err")"; then
          origin="$(sed -n 's/.*Captain hold origin: \([A-Za-z0-9._-]*\).*/\1/p' <<< "$out" | head -n 1)"
          [[ -z "$origin" ]] || printf '%s\t%s\n' "$rid" "$origin" >> "$hw/origins.tsv"
        else
          echo "fleet-publisher: $id: tasks-axi show $rid failed: $(head -c 200 "$hw/tasks-axi.err")" >&2
        fi
      done < <(jq -r --slurpfile lavs "$work/lavish.json" --arg data "$data_dir" '
        ($lavs[0].sessions // {} | [.[] | select(.status != "ended" and (.file | type == "string")) | .file]) as $files
        | (.decisions_open // [])[] | .id as $id | select(($files | map(select(startswith($data + "/" + $id + "/"))) | length) == 0) | $id' \
        "$summary_file" | grep -E "$SLUG_RE" || true)
    fi
  fi
  tsv_to_object < "$hw/origins.tsv" > "$hw/origins.json"

  # Finished reports: copy each landed item's report into OUT_DIR/reports/<id>/
  # so a browser can open it. Only a regular .md file inside the home's data
  # directory, free of credential patterns, is served. Report ids share one
  # namespace: on a clash between homes the first home listed keeps it.
  : > "$hw/reports.tsv"
  data_real="$(realpath -e "$data_dir" 2> /dev/null || true)"
  while IFS=$'\t' read -r rid path; do
    [[ "$rid" =~ $SLUG_RE && "$rid" != *..* && -n "$data_real" && "$path" == *.md && "$path" != /* && "/$path/" != *"/../"* ]] || continue
    src="$(realpath -e "$report_root/$path" 2> /dev/null)" || continue
    [[ "$src" == "$data_real"/* && -f "$src" && -s "$src" && $(stat -c %s "$src") -le 2097152 ]] || continue
    if [[ -e "$reports_tmp/$rid" ]]; then
      cut -f1 "$hw/reports.tsv" | grep -qxF -- "$rid" \
        || echo "fleet-publisher: $id: report $rid clashes with an earlier home's; not served" >&2
      continue
    fi
    mkdir -p "$reports_tmp/$rid"
    cp "$src" "$reports_tmp/$rid/report.md"
    if grep -Eq "$CREDENTIAL_RE" "$reports_tmp/$rid/report.md"; then
      rm -rf "${reports_tmp:?}/$rid"
      continue
    fi
    printf '%s\t%s\n' "$rid" "${REPORT_URL_BASE%/}/$rid/report.md" >> "$hw/reports.tsv"
  done < <(jq -r '(.landed // [])[] | select((.report_path | type) == "string") | [.id, .report_path] | @tsv' "$summary_file")
  cat "$hw/reports.tsv" >> "$work/reports.tsv"
  tsv_to_object < "$hw/reports.tsv" > "$hw/reports.json"

  # Daily fleet metrics: the home's data/fleet-metrics/daily.jsonl, read under
  # the same guards as reports. Bad rows and an unusable file are skipped
  # here, never fatal.
  src="$(realpath -e "$data_dir/fleet-metrics/daily.jsonl" 2> /dev/null || true)"
  if [[ -n "$data_real" && "$src" == "$data_real"/* && -f "$src" && -s "$src" ]]; then
    if [[ $(stat -c %s "$src") -gt $DAILY_MAX_BYTES ]]; then
      echo "fleet-publisher: $id: fleet-metrics/daily.jsonl is over $DAILY_MAX_BYTES bytes; not read" >&2
    elif grep -Eq "$CREDENTIAL_RE" "$src"; then
      echo "fleet-publisher: $id: fleet-metrics/daily.jsonl looks like it holds a credential; not read" >&2
    else
      daily_rows "$id" < "$src" > "$hw/daily.jsonl" || : > "$hw/daily.jsonl"
      seen="$(grep -c '[^[:space:]]' "$src" || true)"
      kept="$(wc -l < "$hw/daily.jsonl")"
      ((seen == kept)) || echo "fleet-publisher: $id: skipped $((seen - kept)) invalid fleet-metrics/daily.jsonl row(s)" >&2
      cat "$hw/daily.jsonl" >> "$work/daily-source.jsonl"
    fi
  fi

  # Quota history: the home's data/fleet-metrics/quota.jsonl under the same
  # guards, sanitised when it is published.
  src="$(realpath -e "$data_dir/fleet-metrics/quota.jsonl" 2> /dev/null || true)"
  if [[ -n "$data_real" && "$src" == "$data_real"/* && -f "$src" && -s "$src" ]]; then
    if [[ $(stat -c %s "$src") -gt $DAILY_MAX_BYTES ]]; then
      echo "fleet-publisher: $id: fleet-metrics/quota.jsonl is over $DAILY_MAX_BYTES bytes; not read" >&2
    else
      cat "$src" >> "$work/quota-source.jsonl"
      [[ -z "$(tail -c1 "$src")" ]] || echo >> "$work/quota-source.jsonl"
    fi
  fi

  # The decisions' rows, joined to their boards. Run again after a call board
  # is opened, so the new board is in this run's summary.
  published_rows() {
    jq -c --slurpfile lavs "$work/lavish.json" --arg data "$data_dir" --arg hid "$id" \
      --slurpfile folded "$hw/folded.json" --slurpfile bound "$hw/bound.json" --slurpfile origins "$hw/origins.json" \
      --slurpfile reports "$hw/reports.json" --slurpfile times "$hw/times.json" --slurpfile prio "$hw/priority.json" \
      --slurpfile asks "$hw/asks.json" "$PUBLISHED_COUNTS"'
      ($lavs[0] // {}) as $lav
      | $bound[0] as $bound | $origins[0] as $origins | $reports[0] as $reports
      | $times[0] as $times | $prio[0] as $prio | $asks[0] as $asks
      | def open_sessions:
        [($lav.sessions // {}) | to_entries[] | .value
         | select(.status != "ended" and (.file | type == "string") and (.url | type == "string"))];
      def newest: sort_by(.updated_at // "") | last | .url // null;
      def under($s; $dir): $s.file | startswith($data + "/" + $dir + "/");
      def seg: .url | split("/") | last;
      # A bound session feeds the hold it is bound to, or the hold whose origin
      # task it is bound to or lives under; the directory lookup is the fallback.
      def board($id):
        ($origins[$id] // null) as $o
        | ([open_sessions[] | select($bound[seg] != null)
            | select(($bound[seg] == $id) or ($o != null and ($bound[seg] == $o or under(.; $o))))] | newest)
          // ([open_sessions[] | select(under(.; $id))] | newest);
      # An http(s) address the record itself carries: its question, reason,
      # summary, status or ask question. A Lavish session address
      # (/session/<id> on a host the Lavish sessions use, any host when none is
      # known) wins over any other link; trailing punctuation is not part of the
      # address.
      def lavish_hosts:
        [($lav.sessions // {}) | to_entries[] | .value.url | strings
         | capture("^https?://(?<h>[^/]+)/") | .h];
      def text_url:
        lavish_hosts as $hosts |
        [.question, .reason, .summary, .status, (.ask | objects | .question)]
        | [.[] | strings | scan("https?://[^\\s<>\"\u0027)\\]]+") | sub("[.,;:!?]+$"; "") | select(length <= 500)]
        | ([.[] | select(test("^https?://[^/]+/session/[A-Za-z0-9._-]+(?:[/?#]|$)"))
            | select(($hosts | length) == 0 or (capture("^https?://(?<h>[^/]+)/") | .h | IN($hosts[])))] + .) | first // null;
      def board_addr: ((.id | strings | board(.)) // null) // text_url;
      (if (.counts | type) == "object" then .counts = published_counts($folded[0]) else . end)
      | .decisions_open |= map(select(.id as $i | $folded[0] | index($i) | not) | . + {board_url: board_addr}
          | if (.ask == null) and ($asks[.id] // null) != null then . + {ask: $asks[.id]} else . end
          | if (.ask | type) == "object" and .ask.link == null and .board_url != null
            then .ask.link = .board_url else . end)
      | with_entries(if (.key | IN("active_children", "queued", "holds")) and (.value | type) == "array"
          then .value |= map(if type == "object" and board_addr != null then . + {open_url: board_addr} else . end) else . end)
      | if (.active_children | type) == "array" then .active_children |= map(
          if type == "object" and ($times.started[.id // ""] // null) != null then . + {started_at: $times.started[.id]} else . end) else . end
      | if (.queued | type) == "array" then .queued |= map(
          if type == "object" and ($prio[.id // ""] // null) != null then . + {priority: $prio[.id]} else . end) else . end
      | if (.landed | type) == "array" then .landed |= map(. + {report_url: ($reports[.id] // null)}
          | if type == "object" and ($times.landed[.id // ""] // null) != null then . + {landed_at: $times.landed[.id]} else . end) else . end
      # Every listed item names the home it came from, so an answer can go back there.
      | with_entries(if (.value | type) == "array"
          then .value |= map(if type == "object" then . + {home_id: $hid} else . end) else . end)' \
      "$summary_file"
  }
  published_rows > "$hw/published.jsonl"
  if ensure_call_boards "$home" "$data_dir" "$hold" "$hw/published.jsonl"; then
    published_rows > "$hw/published.jsonl"
  fi
  cat "$hw/published.jsonl" >> "$work/published.jsonl"

  jq -c --slurpfile ledger "$hw/ledger.jsonl" --slurpfile folded "$hw/folded.json" --argjson now "$NOW" --arg hid "$id" --arg path "$home" "$PUBLISHED_COUNTS"'
    def opened($d):
      [$ledger[] | select(.task == $d.id and .key != null and .key == $d.key and .state == "needs-decision") | .ts] | min;
    def age($d):
      (opened($d) | if . != null then $now - . else null end)
      // (if $d.hold_age_days != null then $d.hold_age_days * 86400 else null end);
    [(.decisions_open // [])[] | select(.id as $i | $folded[0] | index($i) | not)] as $dec
    | {id: $hid,
       workers: [(.active_children // [])[] | .state],
       decisions: ($dec | length),
       oldest: ([$dec[] | age(.) | numbers] | max),
       usage: ([$ledger[]
         | select(.event == "task.status" and .ts >= ($now - 3600) and .ts <= $now
                  and (((.text // "") + " " + (.key // "")) | test("usage[ -]limit"; "i")))] | length)},
      {id: $hid, path: (if $path == "" then null else $path end), published: true, schema, generated_epoch,
       valid, reason, state, counts: (if (.counts | type) == "object" then published_counts($folded[0]) else .counts end),
       invalidity: .invalidity}' \
    "$summary_file" > "$hw/rows.jsonl"
  head -n 1 "$hw/rows.jsonl" >> "$work/metrics.jsonl"
  tail -n 1 "$hw/rows.jsonl" >> "$work/homes.jsonl"
}

rc=0
ledger_files=()
# Ledger rotation (README "Ledger rotation"): before any ledger is read, so
# this run and the next read either the whole ledger or the rotated one. A
# home not due costs the helper one glob; a failure is logged, fails the run
# (the unit shows it) and is tried again next run.
if [[ -n "${FLEET_LEDGER_ROTATE:-}" ]]; then
  rotate_homes=()
  for home in "${homes[@]}"; do [[ -z "$home" ]] || rotate_homes+=("$home"); done
  if ((${#rotate_homes[@]})) && ! timeout 300 "$FLEET_LEDGER_ROTATE" --now "$NOW" "${rotate_homes[@]}"; then
    echo "fleet-publisher: a ledger was not rotated; it is tried again next run" >&2
    rc=1
  fi
  tick ledgers
fi
unpublished() { # <home id> <home dir> <exit code> <reason>
  jq -cn --arg id "$1" --arg path "$2" --arg reason "$4" \
    '{id: $id, path: (if $path == "" then null else $path end), published: false, valid: false, reason: $reason}' \
    >> "$work/homes.jsonl"
  ((rc = $3 > rc ? $3 : rc)) || true
}
# Paths of the homes this run publishes, so a parent's decisions about one of
# them are dropped only while that child's own summary is going out.
sources=() problems=()
for i in "${!homes[@]}"; do
  sources[i]="${homes[$i]}/state/home-summary.json"
  ((i != 0)) || sources[i]="${SUMMARY_FILE:-${sources[i]}}"
  problems[i]="$(summary_problem "${sources[$i]}")"
done
for i in "${!homes[@]}"; do
  if [[ -z "${problems[$i]}" && -n "${homes[$i]}" ]]; then printf '%s\n' "${homes[$i]}"; fi
done | jq -Rn '[inputs]' > "$work/publishable.json"
for i in "${!homes[@]}"; do
  home="${homes[$i]}" id="${ids[$i]}" summary_file="${sources[$i]}"
  ledger_file="$home/state/fleet-ledger.jsonl"
  data_dir="$home/data" hold="$home/bin/fm-captain-hold.sh" report_root="$home"
  if ((i == 0)); then
    ledger_file="${LEDGER_FILE:-$ledger_file}"
    data_dir="${DATA_DIR:-$data_dir}" hold="${CAPTAIN_HOLD:-${home:+$hold}}"
    report_root="${REPORT_ROOT:-${home:-$(dirname "$data_dir")}}"
  fi
  ledger_files+=("$ledger_file")
  if [[ -n "${problems[$i]}" ]]; then
    if [[ "${problems[$i]}" == *credential* ]]; then
      echo "fleet-publisher: $summary_file looks like it holds a credential; not publishing" >&2
      unpublished "$id" "$home" 3 "${problems[$i]}"
    else
      echo "fleet-publisher: $summary_file is not a home summary" >&2
      unpublished "$id" "$home" 1 "${problems[$i]}"
    fi
    continue
  fi
  publish_home "$home" "$id" "$summary_file" "$ledger_file" "$data_dir" "$hold" "$report_root"
done
[[ -s "$work/published.jsonl" ]] || exit "$rc"
tick homes

# A remote home (the PC) is not a fleet home this host owns: only its state
# and last-seen time are published, from its secondmate summary. It is appended to homes[] after the aggregation, so it never
# changes the fleet's valid, reason, counts or generated_epoch, and it is
# "off" rather than an error when its cache is missing, stale or unreadable.
# PC_SUMMARY_FILE names the only source; unset, there are two: the copy the
# slow "pc" section last read from the PC itself (STATE_DIR/pc-summary.json)
# and the first home in FM_HOMES order whose state/secondmate-summary-cache/
# holds exactly one *.json (a home with none, or several, is skipped; that
# cache is written only by a firstmate fleet snapshot, which nothing runs on a
# schedule). The readable one with the newer generated_epoch wins; with
# neither readable, the first that exists is read (and so is "off").
publish_remote_home() {
  local file="${PC_SUMMARY_FILE:-}" home cache found=() candidates=() c epoch best=-1
  echo '[]' > "$work/remote.json"
  [[ " ${ids[*]} " != *" $PC_HOME_ID "* && "$PC_HOME_ID" =~ $SLUG_RE ]] || return 0
  if [[ -z "$file" ]]; then
    [[ ! -e "$STATE_DIR/pc-summary.json" ]] || candidates+=("$STATE_DIR/pc-summary.json")
    for home in "${homes[@]}"; do
      [[ -n "$home" ]] || continue
      cache="$home/state/secondmate-summary-cache"
      [[ -d "$cache" ]] || continue
      found=("$cache"/*.json)
      if [[ ${#found[@]} -eq 1 && -f "${found[0]}" ]]; then
        candidates+=("${found[0]}")
        break
      fi
    done
    for c in "${candidates[@]}"; do
      [[ -n "$file" ]] || file="$c"
      [[ -r "$c" && -z "$(summary_problem "$c")" ]] || continue
      epoch="$(jq -r '.generated_epoch | floor' "$c" 2> /dev/null)" || continue
      [[ "$epoch" =~ ^[0-9]+$ ]] && ((epoch > best)) && best="$epoch" file="$c"
    done
  fi
  [[ -n "$file" ]] || return 0
  jq -n --arg id "$PC_HOME_ID" --argjson now "$NOW" --argjson stale "$PC_STALE_SECONDS" --slurpfile s <(
    if [[ -r "$file" ]] && ! grep -Eq "$CREDENTIAL_RE" "$file"; then jq -c 'objects' "$file" 2> /dev/null || true; fi
  ) '
    ($s[0] // {}) as $s
    | (if ($s.schema // "" | startswith("fm-secondmate-home-summary.")) and ($s.generated_epoch | type) == "number"
       then $s.generated_epoch else null end) as $seen
    | [{id: $id, path: null, published: true, remote: true, valid: true, reason: null,
        last_seen_epoch: $seen,
        state: (if $seen == null or ($now - $seen) > $stale then "off"
                elif ((($s.counts.active_children // ($s.active_children | length? // 0)) // 0) > 0) then "working"
                else "idle" end)}]' \
    > "$work/remote.json" || echo '[]' > "$work/remote.json"
}
publish_remote_home

# The living status page's sections (README "Status page sections"): records,
# projects, queue, intake, how-it-works and the box dashboard link, built by
# fleet_status.py beside this script (FLEET_STATUS overrides it) from each
# on-host home's backlog, gh, the job queue and the daily metrics. The PC is
# never read here. A helper that fails or
# overruns, or output that looks like a credential, publishes status_page as
# null; it never stops the summary.
publish_status_page() {
  local here helper="${FLEET_STATUS:-}" args=() i
  here="$(dirname "$(realpath "$0")")"
  echo '[]' > "$work/status.json"
  if [[ -z "$helper" ]]; then
    for helper in "$here/fleet_status.py" "$here/lifekit-fleet-status.py" ""; do
      [[ -z "$helper" || -r "$helper" ]] && break
    done
  fi
  [[ -n "$helper" ]] || {
    echo "fleet-publisher: no fleet_status.py; status_page not published" >&2
    return 0
  }
  for i in "${!homes[@]}"; do
    [[ -n "${homes[$i]}" ]] && args+=(--home "${ids[$i]}=${homes[$i]}")
  done
  # The release gauge's installed-vs-main file (issue 689) sits beside fleet.prom.
  CREDENTIAL_RE="$CREDENTIAL_RE" TASKS_AXI="$TASKS_AXI" \
    FLEET_INSTALLED_PROM="${FLEET_INSTALLED_PROM-$TEXTFILE_DIR/lifekit_installed.prom}" \
    FLEET_DEPLOY_STATE="${FLEET_DEPLOY_STATE-/var/lib/lifekit/deploy-state.json}" \
    FLEET_INTAKE_INDEX="${FLEET_INTAKE_INDEX-/var/lib/lifekit/intake/index.md}" \
    FLEET_OPS_SPOOL_DIR="${FLEET_OPS_SPOOL_DIR-/var/lib/lifekit/ops-door/escalations}" \
    FLEET_LEARNHARNESS_SYNCED="${FLEET_LEARNHARNESS_SYNCED-/var/lib/lifekit/learnharness/data/.synced-at}" \
    timeout 50 python3 "$helper" "${args[@]}" \
    --now "$NOW" --state-dir "$STATE_DIR" \
    --daily "$OUT_DIR/metrics/daily.jsonl" --daily "$work/daily-source.jsonl" \
    > "$work/status.out" || {
    echo "fleet-publisher: fleet_status.py failed; status_page not published" >&2
    return 0
  }
  if grep -Eq "$CREDENTIAL_RE" "$work/status.out"; then
    echo "fleet-publisher: status_page looks like it holds a credential; not publishing it" >&2
  elif ! jq -c 'objects | [.]' "$work/status.out" > "$work/status.json" 2> /dev/null; then
    echo "fleet-publisher: fleet_status.py printed no JSON object; status_page not published" >&2
    echo '[]' > "$work/status.json"
  fi
}
publish_status_page
tick status_page

# Scheduled work (README "Scheduled work"): scheduled.py beside this script
# (FLEET_SCHEDULED overrides; installed as lifekit-fleet-scheduled.py). Every
# run joins the installed manifest of declared timers and cron rows to systemd
# and to the gateway rows the slow "scheduled" section last cached; a cached
# part read more than three cadences ago lists its rows as unknown. A helper
# that fails, or output that looks like a credential, publishes [].
scheduled_helper() {
  local here helper="${FLEET_SCHEDULED:-}"
  here="$(dirname "$(realpath "$0")")"
  if [[ -z "$helper" ]]; then
    for helper in "$here/scheduled.py" "$here/lifekit-fleet-scheduled.py" ""; do
      [[ -z "$helper" || -r "$helper" ]] && break
    done
  fi
  printf '%s' "$helper"
}
publish_scheduled() {
  local helper here manifest
  here="$(dirname "$(realpath "$0")")"
  manifest="${FLEET_SCHEDULED_MANIFEST:-$here/lifekit-fleet-scheduled.json}"
  echo '[]' > "$work/scheduled.json"
  helper="$(scheduled_helper)"
  [[ -n "$helper" ]] || {
    echo "fleet-publisher: no scheduled.py; scheduled not published" >&2
    return 0
  }
  timeout 40 python3 -I "$helper" build --manifest "$manifest" \
    --gateway "$STATE_DIR/scheduled-gateway.json" --now "$NOW" \
    --max-age "$((3 * SCHEDULED_EVERY))" > "$work/scheduled.out" || {
    echo "fleet-publisher: scheduled.py failed; scheduled not published" >&2
    return 0
  }
  if grep -Eq "$CREDENTIAL_RE" "$work/scheduled.out"; then
    echo "fleet-publisher: scheduled looks like it holds a credential; not publishing it" >&2
  elif ! jq -c 'arrays' "$work/scheduled.out" > "$work/scheduled.json" 2> /dev/null ||
    [[ ! -s "$work/scheduled.json" ]]; then
    echo "fleet-publisher: scheduled.py printed no JSON list; scheduled not published" >&2
    echo '[]' > "$work/scheduled.json"
  fi
}
publish_scheduled
tick scheduled

# Queue runway (README "Queue runway"): queue_runway.py beside this script
# (FLEET_QUEUE_RUNWAY overrides; installed as lifekit-fleet-runway.py) weighs the
# workable queue from this run's status page records against the merges in each
# home's ledger and the quota copies this publisher last wrote (at most one run
# old). An unusable input is a null field named in the block's `unknown`; a
# helper that fails, or output that looks like a credential, publishes null.
publish_queue_runway() {
  local here helper="${FLEET_QUEUE_RUNWAY:-}" args=() i
  here="$(dirname "$(realpath "$0")")"
  echo '[]' > "$work/runway.json"
  if [[ -z "$helper" ]]; then
    for helper in "$here/queue_runway.py" "$here/lifekit-fleet-runway.py" ""; do
      [[ -z "$helper" || -r "$helper" ]] && break
    done
  fi
  [[ -n "$helper" ]] || {
    echo "fleet-publisher: no queue_runway.py; queue_runway not published" >&2
    return 0
  }
  for i in "${!ids[@]}"; do args+=(--ledger "${ids[$i]}=${ledger_files[$i]}"); done
  timeout 30 python3 -I "$helper" --now "$NOW" --status "$work/status.json" "${args[@]}" \
    --quota-snapshot "$OUT_DIR/metrics/quota-snapshot.json" \
    --quota-history "$OUT_DIR/metrics/quota.jsonl" > "$work/runway.out" || {
    echo "fleet-publisher: queue_runway.py failed; queue_runway not published" >&2
    return 0
  }
  if grep -Eq "$CREDENTIAL_RE" "$work/runway.out"; then
    echo "fleet-publisher: queue_runway looks like it holds a credential; not publishing it" >&2
  elif ! jq -c 'objects | [.]' "$work/runway.out" > "$work/runway.json" 2> /dev/null; then
    echo "fleet-publisher: queue_runway.py printed no JSON object; queue_runway not published" >&2
    echo '[]' > "$work/runway.json"
  fi
}
publish_queue_runway
tick queue_runway

# One home: its summary as-is. More: the lists concatenated, and the fields
# that describe the whole fleet aggregated over every home.
jq -s --slurpfile homes "$work/homes.jsonl" --slurpfile remote "$work/remote.json" \
  --slurpfile status "$work/status.json" --slurpfile scheduled "$work/scheduled.json" \
  --slurpfile runway "$work/runway.json" --argjson now "$NOW" '
  . as $parts
  | if ($homes | length) == 1 then $parts[0]
    else ([$parts[] | to_entries[] | select(.value | type == "array") | .key] | unique) as $lists
      | $parts[0]
      + (reduce $lists[] as $k ({}; .[$k] = [$parts[] | .[$k] | arrays | .[]]))
      + {generated_epoch: ([$parts[].generated_epoch] | min),
         valid: all($homes[]; .valid == true),
         reason: ([$homes[] | select((.reason // "") != "") | "\(.id): \(.reason)"]
                  | if length == 0 then null else join("; ") end)}
      | if any($parts[]; .counts | type == "object") then
          .counts = reduce ($parts[].counts | objects | to_entries[] | select(.value | type == "number")) as $e
            ({}; .[$e.key] += $e.value)
        else . end
    end
  | .homes = ($homes + $remote[0]) | .published_epoch = $now
  | .status_page = ($status[0][0] // null)
  | .scheduled = ($scheduled[0] // [])
  | .queue_runway = ($runway[0][0] // null)' "$work/published.jsonl" > "$summary_tmp"
grep -Eq "$CREDENTIAL_RE" "$summary_tmp" && {
  echo "fleet-publisher: the published summary looks like it holds a credential; not publishing" >&2
  exit 3
}

jq -rn --slurpfile m "$work/metrics.jsonl" --slurpfile s "$summary_tmp" --argjson now "$NOW" '
  $s[0] as $s
  | ([$m[].workers[]]) as $kids
  | (["working", "idle", "blocked", "paused", "needs-decision"] + $kids | unique) as $states
  | "# TYPE fleet_workers gauge",
    ($states[] as $st | "fleet_workers{state=\"\($st)\"} \([$kids[] | select(. == $st)] | length)"),
    "fleet_decisions_open \([$m[].decisions] | add)",
    "fleet_oldest_decision_age_seconds \([$m[].oldest | numbers] | max // 0)",
    "fleet_usage_limit_events_1h \([$m[].usage] | add)",
    "fleet_summary_valid \(if $s.valid == true then 1 else 0 end)",
    "fleet_summary_generated_timestamp_seconds \($s.generated_epoch)",
    ($s.homes[] | select(.remote != true) | "fleet_home_summary_valid{home=\"\(.id)\"} \(if .valid == true then 1 else 0 end)"),
    ($s.homes[] | select(.remote != true and .valid != true)
      | "fleet_home_summary_invalid_reason{home=\"\(.id)\",kind=\"\(if .published then ((.invalidity.kind? // "unspecified") | tostring | gsub("[^A-Za-z0-9_]"; "_")) else "unpublished" end)\"} 1"),
    ($s.homes[] | select(.published and .remote != true) | "fleet_home_summary_generated_timestamp_seconds{home=\"\(.id)\"} \(.generated_epoch)"),
    ($s.status_page.stalled_sources.scout_judge? // {} | select(.read == true and (.lag_days | type) == "number")
      | "fleet_scout_judge_lag_days \(.lag_days)"),
    ($s.status_page.stalled_sources.inbox? // {} | select(.read == true and (.stalled | type) == "number")
      | "fleet_stalled_items{source=\"note\"} \(.stalled)",
        "fleet_stalled_oldest_age_seconds{source=\"note\"} \(if .oldest_stalled == null then 0 else ([$now - .oldest_stalled, 0] | max) end)"),
    "fleet_publisher_last_success_timestamp_seconds \($now)"' > "$prom_tmp"

chmod 644 "$summary_tmp" "$prom_tmp"
# Served reports first, so the summary never names a report that is not there.
# Files are replaced one rename at a time and only unlisted ids are removed, so
# a report the previous summary linked is never briefly missing.
if [[ -s "$work/reports.tsv" ]]; then
  install -d -m 755 "$OUT_DIR/reports"
  while IFS=$'\t' read -r id _; do
    install -d -m 755 "$OUT_DIR/reports/$id"
    install -m 644 "$reports_tmp/$id/report.md" "$OUT_DIR/reports/$id/.report.md.new"
    mv -f "$OUT_DIR/reports/$id/.report.md.new" "$OUT_DIR/reports/$id/report.md"
  done < "$work/reports.tsv"
  for stale in "$OUT_DIR"/reports/*/; do
    [[ -d "$stale" ]] || continue
    stale_id="$(basename "$stale")"
    cut -f1 "$work/reports.tsv" | grep -qxF -- "$stale_id" || rm -rf "$stale"
  done
else
  rm -rf "$OUT_DIR/reports"
fi
mv -f "$summary_tmp" "$OUT_DIR/home-summary.json"
mv -f "$prom_tmp" "$TEXTFILE_DIR/fleet.prom"
core_done=1
tick publish

# Queue truth notice (README "Queue truth"): queue_truth_alert.py beside this
# script (FLEET_QUEUE_TRUTH_ALERT overrides; installed as
# lifekit-fleet-queue-truth-alert.py) keeps a clock per count of the summary's
# status_page.queue_truth in STATE_DIR/queue-truth-alert.json and sends one
# `wait` envelope through notify-relay once a count has been above zero for a
# day, then again each day it stays so. A failure is logged, never fatal.
notify_queue_truth() {
  local helper="${FLEET_QUEUE_TRUTH_ALERT:-}" here
  here="$(dirname "$(realpath "$0")")"
  if [[ -z "$helper" ]]; then
    for helper in "$here/queue_truth_alert.py" "$here/lifekit-fleet-queue-truth-alert.py" ""; do
      [[ -z "$helper" || -r "$helper" ]] && break
    done
  fi
  [[ -n "$helper" ]] || {
    echo "fleet-publisher: no queue_truth_alert.py; the queue truth notice is off" >&2
    return 0
  }
  timeout 150 python3 -I "$helper" --summary "$OUT_DIR/home-summary.json" \
    --state "$STATE_DIR/queue-truth-alert.json" --now "$NOW" ||
    echo "fleet-publisher: the queue truth notice failed" >&2
}
notify_queue_truth
tick queue_truth

# Daily metrics: the rows already published plus this run's, one per (date,
# home), the later row winning, sorted by date. Nothing read this run leaves the
# file untouched. A failure here is logged, never fatal to the summary.
publish_daily_metrics() {
  local dir="$OUT_DIR/metrics" tmp
  [[ -s "$work/daily-source.jsonl" ]] || return 0
  install -d -m 755 "$dir" || return 1
  tmp="$(mktemp "$dir/.daily.XXXXXX")" || return 1
  {
    if [[ -r "$dir/daily.jsonl" ]]; then daily_rows "" < "$dir/daily.jsonl" || true; fi
    cat "$work/daily-source.jsonl"
  } | jq -sc 'reduce .[] as $r ({}; .["\($r.date)|\($r.home)"] = $r) | [.[]] | sort_by([.date, .home])[]' > "$tmp" \
    || { rm -f "$tmp"; return 1; }
  if grep -Eq "$CREDENTIAL_RE" "$tmp"; then
    rm -f "$tmp"
    echo "fleet-publisher: the daily metrics look like they hold a credential; not publishing" >&2
    return 1
  fi
  if cmp -s "$tmp" "$dir/daily.jsonl"; then
    rm -f "$tmp"
    return 0
  fi
  chmod 644 "$tmp"
  mv -f "$tmp" "$dir/daily.jsonl" || { rm -f "$tmp"; return 1; }
}
if ! publish_daily_metrics; then
  echo "fleet-publisher: daily metrics were not published" >&2
  ((rc != 0)) || rc=1
fi
tick daily
# Quota history and snapshot, beside the daily metrics. Percentages, reset
# times and a slot number only: no account key, email, plan detail or error
# text. Slot numbers are stable (assign_quota_slots). The
# snapshot is the quota gauge's textfile (QUOTA_PROM, default
# TEXTFILE_DIR/claude_quota.prom), which already holds numbers only.
publish_quota() {
  local dir="$OUT_DIR/metrics" tmp seen prom="${QUOTA_PROM:-$TEXTFILE_DIR/claude_quota.prom}"
  if [[ -s "$work/quota-source.jsonl" ]]; then
    install -d -m 755 "$dir" || return 1
    assign_quota_slots "$work/quota-slots" || return 1
    tmp="$(mktemp "$dir/.quota.XXXXXX")" || return 1
    {
      if [[ -r "$dir/quota.jsonl" ]]; then jq -c 'objects | select(.ts | type == "number")' "$dir/quota.jsonl" 2> /dev/null || true; fi
      quota_rows "$work/quota-slots" < "$work/quota-source.jsonl"
    } | jq -sc 'reduce .[] as $r ({}; .["\($r.ts)|\($r.slot)"] = $r) | [.[]] | sort_by([.ts, (.slot // 0)])[]' > "$tmp" \
      || { rm -f "$tmp"; return 1; }
    if grep -Eq "$CREDENTIAL_RE" "$tmp"; then
      rm -f "$tmp"
      echo "fleet-publisher: the quota history looks like it holds a credential; not publishing" >&2
      return 1
    fi
    if [[ ! -s "$tmp" ]] || cmp -s "$tmp" "$dir/quota.jsonl"; then
      rm -f "$tmp"
    else
      chmod 644 "$tmp"
      mv -f "$tmp" "$dir/quota.jsonl" || { rm -f "$tmp"; return 1; }
    fi
  fi
  [[ -r "$prom" ]] || return 0
  install -d -m 755 "$dir" || return 1
  tmp="$(mktemp "$dir/.quota-snapshot.XXXXXX")" || return 1
  seen="$(stat -c %Y "$prom")"
  jq -Rn --argjson seen "$seen" '
    [inputs
     | capture("^claude_quota_(?<name>[a-z_]+)(\\{(?<label>[a-z_]+)=\"(?<value>[A-Za-z0-9_:.-]*)\"\\})? (?<n>[0-9.eE+-]+)$")?
     | . + {n: (.n | tonumber)}] as $m
    | def plain($n): [$m[] | select(.name == $n and .label == null) | .n] | first;
      def tag($n; $label): [$m[] | select(.name == $n and .label == $label) | .value] | first;
      ([$m[] | select(.label == "window" and .name != "limiting_window")] | group_by(.value)
       | map({key: .[0].value,
              value: (map({key: .name, value: .n}) | from_entries
                      | {percent_remaining, burn_multiple, reserve_percent_points, resets_at: .resets_at_seconds})})
       | from_entries) as $windows
    | {schema: "fleet-quota-snapshot.v1", generated_epoch: $seen, windows: $windows,
       runway_seconds: plain("runway_seconds"), projected_exhausted_at: plain("projected_exhausted_at_seconds"),
       runway_status: tag("runway_status"; "status"), limiting_window: tag("limiting_window"; "window")}' < "$prom" > "$tmp" \
    || { rm -f "$tmp"; return 1; }
  if cmp -s "$tmp" "$dir/quota-snapshot.json"; then
    rm -f "$tmp"
    return 0
  fi
  chmod 644 "$tmp"
  mv -f "$tmp" "$dir/quota-snapshot.json" || { rm -f "$tmp"; return 1; }
}
if ! publish_quota; then
  echo "fleet-publisher: quota metrics were not published" >&2
  ((rc != 0)) || rc=1
fi
tick quota
# The "Taken for you" feed, beside home-summary.json: taken_feed.py beside this
# script (FLEET_TAKEN overrides; installed as lifekit-fleet-taken.py) reads the
# fleet-policy audit logs in FLEET_POLICY_DIR (default
# ~/.local/state/fleet-policy) read-only and prints the feed. Neither log
# readable (the helper exits 3) leaves the previous feed as it was; any other
# failure, or output that looks like a credential, is logged and fails the run;
# a missing helper is only logged, as for the status page.
publish_taken() {
  local helper="${FLEET_TAKEN:-}" here tmp status=0
  here="$(dirname "$(realpath "$0")")"
  if [[ -z "$helper" ]]; then
    for helper in "$here/taken_feed.py" "$here/lifekit-fleet-taken.py" ""; do
      [[ -z "$helper" || -r "$helper" ]] && break
    done
  fi
  [[ -n "$helper" ]] || {
    echo "fleet-publisher: no taken_feed.py; the taken feed is not published" >&2
    return 0
  }
  tmp="$(mktemp "$OUT_DIR/.taken.XXXXXX")" || return 1
  CREDENTIAL_RE="$CREDENTIAL_RE" timeout 20 python3 -I "$helper" --now "$NOW" > "$tmp" || status=$?
  if ((status == 3)); then
    rm -f "$tmp"
    return 0
  elif ((status != 0)) || ! jq -e 'objects and (.items | type == "array")' "$tmp" > /dev/null 2>&1; then
    rm -f "$tmp"
    return 1
  elif grep -Eq "$CREDENTIAL_RE" "$tmp"; then
    rm -f "$tmp"
    echo "fleet-publisher: the taken feed looks like it holds a credential; not publishing" >&2
    return 1
  fi
  chmod 644 "$tmp"
  mv -f "$tmp" "$OUT_DIR/taken-for-you.json" || { rm -f "$tmp"; return 1; }
}
if ! publish_taken; then
  echo "fleet-publisher: the taken feed was not published" >&2
  ((rc != 0)) || rc=1
fi
tick taken
# The "Screen changes" feed, beside home-summary.json: screen_changes.py beside
# this script (FLEET_SCREENS overrides; installed as lifekit-fleet-screens.py)
# lists the open (and last 7 days' merged) PRs of the FLEET_SCREEN_REPOS repos through gh, copies the
# baseline images they change to OUT_DIR/screen-changes/ and writes
# screen-changes.json itself (atomically, images first). A helper that reads
# nothing (exit 3, e.g. FLEET_GH empty) leaves the previous feed as it was; any
# other failure is logged, leaves the previous feed, and fails the run; a
# missing helper is only logged. Items belong to home FLEET_SCREEN_HOME
# (default: the first home's id).
publish_screens() {
  local helper="${FLEET_SCREENS:-}" here status=0
  here="$(dirname "$(realpath "$0")")"
  if [[ -z "$helper" ]]; then
    for helper in "$here/screen_changes.py" "$here/lifekit-fleet-screens.py" ""; do
      [[ -z "$helper" || -r "$helper" ]] && break
    done
  fi
  [[ -n "$helper" ]] || {
    echo "fleet-publisher: no screen_changes.py; the screen changes feed is not published" >&2
    return 0
  }
  CREDENTIAL_RE="$CREDENTIAL_RE" timeout 60 python3 -I "$helper" --now "$NOW" --out-dir "$OUT_DIR" \
    --state-dir "$STATE_DIR" \
    --home-id "${FLEET_SCREEN_HOME:-${ids[0]}}" || status=$?
  ((status == 0 || status == 3))
}
if ! run_slow screens "$SCREENS_EVERY"; then
  echo "fleet-publisher: the screen changes feed was not published" >&2
  ((rc != 0)) || rc=1
fi
# The activity journal and the two-weekly retro board, under OUT_DIR/journal:
# activity_journal.py beside this script (FLEET_JOURNAL overrides; installed as
# lifekit-fleet-journal.py) appends one row per finished UTC day and writes a
# board when 14 journal days have passed (README "Activity journal and retro
# board"). A source it cannot read writes "unavailable" into the row, it never
# stops the row; a missing helper is only logged, a write failure fails the run.
publish_journal() {
  local helper="${FLEET_JOURNAL:-}" here args=() l
  here="$(dirname "$(realpath "$0")")"
  if [[ -z "$helper" ]]; then
    for helper in "$here/activity_journal.py" "$here/lifekit-fleet-journal.py" ""; do
      [[ -z "$helper" || -r "$helper" ]] && break
    done
  fi
  [[ -n "$helper" ]] || {
    echo "fleet-publisher: no activity_journal.py; the journal is not written" >&2
    return 0
  }
  for l in "${ledger_files[@]}"; do args+=(--ledger "$l"); done
  for l in "${ids[@]}"; do args+=(--home "$l"); done
  CREDENTIAL_RE="$CREDENTIAL_RE" timeout 120 python3 -I "$helper" --now "$NOW" --out-dir "$OUT_DIR" \
    --daily "$OUT_DIR/metrics/daily.jsonl" "${args[@]}"
}
if ! run_slow journal "$JOURNAL_EVERY"; then
  echo "fleet-publisher: the activity journal was not written" >&2
  ((rc != 0)) || rc=1
fi
# The gateway side of scheduled: `scheduled.py gateway` reads the cron rows and
# Kit's and Ledger's active and recently expired standing intents (names,
# owners, schedules, times and results only) into
# STATE_DIR/scheduled-gateway.json, which the next
# run's summary joins. A read that fails keeps that part of the previous cache
# and is logged; it never fails the run.
refresh_scheduled_gateway() {
  local helper cache="$STATE_DIR/scheduled-gateway.json"
  helper="$(scheduled_helper)"
  [[ -n "$helper" ]] || return 0
  install -d -m 700 "$STATE_DIR" || return 0
  timeout 90 python3 -I "$helper" gateway > "$work/scheduled-gateway.out" || {
    echo "fleet-publisher: scheduled.py gateway failed; the cached gateway rows stay" >&2
    return 0
  }
  jq -r '.errors[]? | "fleet-publisher: scheduled gateway read: \(.)"' \
    "$work/scheduled-gateway.out" >&2 2> /dev/null || true
  if grep -Eq "$CREDENTIAL_RE" "$work/scheduled-gateway.out"; then
    echo "fleet-publisher: the gateway rows look like they hold a credential; not cached" >&2
    return 0
  fi
  # This read's parts replace the cached ones, each stamped with this run's
  # clock; a part it could not read stays with the stamp of its last read.
  jq -s --argjson now "$NOW" '(.[1] // {} | objects) as $old | .[0] as $new
    | reduce ("cron", "intents") as $k ({};
        if $new | has($k) then .[$k] = $new[$k] | .[$k + "_read_epoch"] = $now
        elif $old | has($k) then .[$k] = $old[$k] | .[$k + "_read_epoch"] = $old[$k + "_read_epoch"]
        else . end)' \
    "$work/scheduled-gateway.out" <(cat "$cache" 2> /dev/null || true) > "$work/scheduled-gateway.json" 2> /dev/null &&
    mv -f "$work/scheduled-gateway.json" "$cache" ||
    echo "fleet-publisher: scheduled.py gateway printed no JSON object; the cached gateway rows stay" >&2
}
run_slow scheduled "$SCHEDULED_EVERY" || true
# The PC's own summary, read from the PC (README "The PC (remote home)") so its
# row follows the PC without anyone running a fleet snapshot. The read goes
# through the fleet home that registers the PC as a second mate (PC_FETCH_HOME,
# else the first home in FM_HOMES order with an executable bin/fm-on.sh and a
# "- <PC_HOME_ID> - " line in data/secondmates.md): its fm-on.sh runs
# fm-remote-file.sh on the PC over ssh, bounded by PC_FETCH_TIMEOUT seconds and
# PC_FETCH_MAX_BYTES. A home summary with no credential replaces
# STATE_DIR/pc-summary.json (mode 600) atomically, which the next run's
# publish_remote_home reads. A PC that is off fails the read: that is logged,
# the previous copy stays and ages, and the run never fails for it.
pc_fetch_home() {
  local home
  if [[ -n "${PC_FETCH_HOME:-}" ]]; then
    printf '%s' "$PC_FETCH_HOME"
    return 0
  fi
  for home in "${homes[@]}"; do
    [[ -n "$home" && -x "$home/bin/fm-on.sh" && -r "$home/data/secondmates.md" ]] || continue
    if grep -Fq -- "- $PC_HOME_ID - " "$home/data/secondmates.md"; then
      printf '%s' "$home"
      return 0
    fi
  done
  return 1
}
fetch_pc_summary() {
  local home out status=0 bytes problem
  home="$(pc_fetch_home)" || return 0
  install -d -m 700 "$STATE_DIR" || return 0
  # The temporary copy sits beside its destination so the rename is atomic.
  out="$(umask 077 && mktemp "$STATE_DIR/.pc-summary.XXXXXX")" || return 0
  (cd "$home" && FM_HOME="$home" timeout "$PC_FETCH_TIMEOUT" "$home/bin/fm-on.sh" "$PC_HOME_ID" \
    fm-remote-file.sh get state/home-summary.json "$PC_FETCH_MAX_BYTES") \
    < /dev/null > "$out" 2> "$work/pc-fetch.err" || status=$?
  bytes="$(wc -c < "$out")"
  if ((status != 0)); then
    echo "fleet-publisher: the PC summary read failed (exit $status); the previous copy stays" >&2
  elif ((bytes > PC_FETCH_MAX_BYTES)); then
    echo "fleet-publisher: the PC summary is over $PC_FETCH_MAX_BYTES bytes; the previous copy stays" >&2
  elif problem="$(summary_problem "$out")" && [[ -n "$problem" ]]; then
    echo "fleet-publisher: the PC summary was not kept: $problem" >&2
  elif chmod 600 "$out" && mv -f "$out" "$STATE_DIR/pc-summary.json"; then
    return 0
  fi
  rm -f "$out"
  return 0
}
run_slow pc "$PC_FETCH_EVERY" || true
exit "$rc"
