#!/usr/bin/env bash
# scout-judge.sh - judge every announced scout day on the day, from a timer.
#
# scout-fetch.sh announces a candidates day with `candidates/<day>.sent`, which
# only says a note was written for a firstmate home; nothing there says anyone
# took the day (lifekit-stack#794). This is the consumer side: under one lock
# per scout state it runs the judge for each announced day that has no judged
# record yet, that day alone, and on success writes one line
# `<day><TAB>scout-judge<TAB>judged <n>` to the judging home's
# data/scout/judged.tsv: the record the fleet publisher's stalled rule reads.
# See scripts/scout/README.md "Judge".
#
#   scout-judge.sh            every announced, unjudged day of the last SCOUT_JUDGE_DAYS
#   scout-judge.sh <day>      that day only, even one the retry limit gave up on
#
# A day that fails (the judge exits non-zero, times out, or leaves no
# manifest.tsv and counts.txt) is tried once more by the next run; after a second
# failure the day is given up (its tries file says so) and stays unjudged, which
# the publisher shows as a stalled row after scout.judge_hours. Exit 1 when any
# day failed.
#
# Environment:
#   SCOUT_JUDGE_HOME   the judging firstmate home (default FM_INBOX_HOME)
#   SCOUT_STATE_DIR    state + candidates   (default ~/.local/state/lifekit-scout)
#   SCOUT_JUDGE_CMD    the judge, run as `CMD <day> <candidates file> <work dir>`
#                      (default judge-run.sh beside this file)
#   SCOUT_JUDGE_DAYS   how many days back to look (default 7)
#   SCOUT_JUDGE_TIMEOUT  seconds one day's judge may run (default 1500)
#   FM_INBOX_BIN / FM_INBOX_HOME  hand the work to firstmate to file (optional)
#   SCOUT_DATE         override the UTC date (tests)

set -uo pipefail

HERE="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
STATE="${SCOUT_STATE_DIR:-$HOME/.local/state/lifekit-scout}"
CAND="$STATE/candidates"
JUDGE_HOME="${SCOUT_JUDGE_HOME:-${FM_INBOX_HOME:-}}"
JUDGE_CMD="${SCOUT_JUDGE_CMD:-$HERE/judge-run.sh}"
WINDOW_DAYS="${SCOUT_JUDGE_DAYS:-7}"
TIMEOUT="${SCOUT_JUDGE_TIMEOUT:-1500}"
TODAY="${SCOUT_DATE:-$(date -u +%F)}"
MAX_TRIES=2
DAY_RE='^[0-9]{4}-[0-9]{2}-[0-9]{2}$'

ONLY="${1:-}"
if [[ -n "$ONLY" && ! "$ONLY" =~ $DAY_RE ]]; then
  echo "usage: scout-judge.sh [YYYY-MM-DD]" >&2
  exit 2
fi
[[ -n "$JUDGE_HOME" ]] || { echo "scout-judge: SCOUT_JUDGE_HOME (or FM_INBOX_HOME) is not set" >&2; exit 2; }
[[ "$WINDOW_DAYS" =~ ^[0-9]+$ && "$TIMEOUT" =~ ^[0-9]+$ ]] || { echo "scout-judge: SCOUT_JUDGE_DAYS and SCOUT_JUDGE_TIMEOUT are whole numbers" >&2; exit 2; }
[[ -d "$CAND" ]] || { echo "scout-judge: no candidates directory $CAND; nothing to do" >&2; exit 0; }

RECORD="$JUDGE_HOME/data/scout"
JUDGED="$RECORD/judged.tsv"
mkdir -p "$STATE/judge" "$RECORD"
# An empty record still counts as read: the publisher shows an unjudged day stalled
# instead of calling the judging home unread.
[[ -e "$JUDGED" ]] || : >"$JUDGED"
exec 9>"$STATE/judge/lock"
flock -n 9 || { echo "scout-judge: another run holds the lock" >&2; exit 0; }

# The fleet publisher's own rule (fleet_status.py scout_judge_stalls): a day is
# judged once judged.tsv holds a row dated that day or digest/<day>.md exists.
judged() {  # <day>
  [[ -e "$RECORD/digest/$1.md" ]] && return 0
  [[ -f "$JUDGED" ]] && awk -F'\t' -v d="$1" '$1 == d { f = 1 } END { exit !f }' "$JUDGED"
}

# Cutoff day: SCOUT_JUDGE_DAYS before today. ISO dates compare as strings.
CUTOFF="$(date -u -d "$TODAY -$WINDOW_DAYS days" +%F)"

failed_days=0

judge_day() {  # <day>
  local day="$1" file="$CAND/$1.txt"
  local work="$RECORD/work/$day" tries="$STATE/judge/$day.tries" n=0 rc reason picks videos

  [[ -f "$tries" ]] && n="$(cat "$tries")"
  [[ "$n" =~ ^[0-9]+$ ]] || n=0
  [[ -n "$ONLY" ]] && n=0
  # Gave up after the retry; shown stalled; `scout-judge.sh <day>` reruns it.
  ((n >= MAX_TRIES)) && return 0

  mkdir -p "$work"
  rm -f "$work/manifest.tsv" "$work/counts.txt"
  timeout "$TIMEOUT" "$JUDGE_CMD" "$day" "$file" "$work" >"$STATE/judge/$day.log" 2>&1; rc=$?
  if ((rc == 0)) && [[ -f "$work/manifest.tsv" && -f "$work/counts.txt" ]]; then
    picks="$(grep -c '[^[:space:]]' "$work/manifest.tsv" || true)"
    videos="$(grep -c '[^[:space:]]' "$work/videos.txt" 2>/dev/null || true)"
    # One line per day judged, dated that day, whichever days this run covers.
    printf '%s\tscout-judge\tjudged %s\n' "$day" "${picks:-0}" >>"$JUDGED"
    rm -f "$tries"
    if [[ -n "${FM_INBOX_BIN:-}" ]] && ((${picks:-0} > 0 || ${videos:-0} > 0)); then
      FM_HOME="${FM_INBOX_HOME:-$JUDGE_HOME}" "$FM_INBOX_BIN" note --request-id "scout-judged-$day" -- \
        "scout: $day judged by the timer job, ${picks:-0} picks; work: $work; file and act per scout-pipeline sections 3-6 (no judge to dispatch)" \
        >/dev/null 2>&1 || echo "scout-judge: could not hand $day to firstmate for filing" >&2
    fi
    return 0
  fi

  if ((rc == 124)); then reason="judge timed out after ${TIMEOUT}s"
  elif ((rc != 0)); then reason="judge exited $rc ($(tail -n1 "$STATE/judge/$day.log" | cut -c1-160))"
  else reason="judge left no manifest.tsv and counts.txt"; fi
  failed_days=$((failed_days + 1))
  n=$((n + 1))
  printf '%s\n' "$n" >"$tries"
  if ((n >= MAX_TRIES)); then
    echo "scout-judge: $day failed twice ($reason); giving up, the stalled rule shows it" >&2
  else
    echo "scout-judge: $day failed ($reason); the next run retries it" >&2
  fi
}

shopt -s nullglob
for sent in "$CAND"/*.sent; do
  day="$(basename "$sent" .sent)"
  [[ "$day" =~ $DAY_RE ]] || continue
  if [[ -n "$ONLY" ]]; then
    [[ "$day" == "$ONLY" ]] || continue
  else
    [[ "$day" < "$CUTOFF" ]] && continue
  fi
  [[ -s "$CAND/$day.txt" ]] || continue
  judged "$day" && continue
  judge_day "$day"
done

((failed_days == 0))
