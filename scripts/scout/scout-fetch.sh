#!/usr/bin/env bash
# scout-fetch.sh - daily fetch step of the generic scouting pipeline.
#
# Runs feed2exec over the feed list of every vault lens page with `scout: on`,
# keeps only items it has not seen before and writes them to a candidates file.
# It sends no note for items. Its only Inbox notes are alerts, to the Infinitary Inbox
# through kit-relay as sender `scout`: a lens skipped as broken, a feed with no
# new item for QUIET_DAYS days, a failed copy of the candidates and a launch
# message notify-relay did not take. Besides the
# alerts, a run whose new candidates hold a launch sends one Telegram message
# through notify-relay (scout_launch.py); a normal run otherwise sends nothing.
# See scripts/scout/README.md.
#
# The last SHARE_DAYS days of candidates are also copied to SCOUT_SHARE_DIR,
# which the OpenClaw gateway mounts; Kit's Monday ai-brief and the weekly
# Freshness rule read them there.
#
# A feed seen for the first time (not yet in the lens database at its url: a new
# lens, a source just added to one, or a section whose url changed) is caught up
# before the normal fetch, so its back catalogue is recorded as seen instead of
# reaching the readers as a backlog.
# Each lens's items are written grouped by feed, newest first, at most LENS_CAP
# per lens and day, shared fairly between its feeds.
#
#   scout-fetch.sh            normal run (the timer)
#   scout-fetch.sh --catchup  record everything currently in the feeds as seen;
#                             sends nothing (reset a lens by hand)
#
# Environment (all optional):
#   SCOUT_RELAY     the Inbox relay       (default /usr/local/libexec/kit-relay)
#   SCOUT_LENS_DIR  lens pages            (default /srv/memory/system/scout)
#   SCOUT_STATE_DIR state + candidates    (default ~/.local/state/lifekit-scout)
#   SCOUT_SHARE_DIR the copy Kit reads    (default /var/lib/lifekit/state/scout-candidates;
#                   the deploy creates it, scripts/deploy-openclaw.sh)
#   FEED2EXEC       the feed2exec binary  (default feed2exec)
#   SCOUT_SEED_RETRY_WAITS  seconds before each new try of a first-sighting fetch
#                   answered 429 or 5xx (default "10 60"; scout_order.py)
#   SCOUT_DATE      override the UTC date (tests)

set -uo pipefail

CATCHUP=0
case "${1:-}" in
  "") ;;
  --catchup) CATCHUP=1 ;;
  *) echo "usage: scout-fetch.sh [--catchup]" >&2; exit 2 ;;
esac

LENS_DIR="${SCOUT_LENS_DIR:-/srv/memory/system/scout}"
STATE="${SCOUT_STATE_DIR:-$HOME/.local/state/lifekit-scout}"
FEED2EXEC="${FEED2EXEC:-feed2exec}"
TODAY="${SCOUT_DATE:-$(date -u +%F)}"
LENS_CAP=60  # the rest go to candidates/<date>.overflow
SHARE="${SCOUT_SHARE_DIR:-/var/lib/lifekit/state/scout-candidates}"
SHARE_DAYS=14
QUIET_DAYS=14  # a feed with no new item this long, from its first day, is reported
RELAY="${SCOUT_RELAY:-/usr/local/libexec/kit-relay}"
HERE="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
CAND="$STATE/candidates"

command -v "$FEED2EXEC" >/dev/null 2>&1 || { echo "scout-fetch: $FEED2EXEC not found (run scripts/scout/install-scout.sh)" >&2; exit 2; }
[[ -d "$LENS_DIR" ]] || { echo "scout-fetch: no lens directory $LENS_DIR; nothing to do" >&2; exit 0; }

mkdir -p "$STATE/db" "$STATE/broken" "$STATE/feeds" "$CAND"
exec 9>"$STATE/lock"
flock -n 9 || { echo "scout-fetch: another run holds the lock" >&2; exit 0; }
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# One alert to the Inbox as kit-relay's `scout` sender (ids start scout-). The
# env is cut to what the relay reads; it picks the sender from its argument, the
# way lifekit-expiry-inbox.service does. Fails when the Inbox did not confirm.
note() {  # <request-id> <text>
  printf '%s\n' "$2" | env -i "HOME=$HOME" PATH=/usr/local/bin:/usr/bin:/bin \
    "SSH_ORIGINAL_COMMAND=note $1" timeout 60 "$RELAY" scout >/dev/null
}

# Value of a frontmatter key; fails when the page has no frontmatter, prints
# nothing when the key is absent. Unterminated frontmatter returns 3.
fm_get() {  # <file> <key>
  awk -v key="$2" '
    NR == 1 { if ($0 != "---") exit 1; next }
    $0 == "---" { closed = 1; exit }
    !done && index($0, key ":") == 1 { sub(/^[^:]*:[ \t]*/, ""); print; done = 1 }
    END { if (NR >= 1 && !closed && NR > 1) exit 3 }' "$1"
}

# The first fenced ini block under `## Sources`.
sources_block() {
  awk '/^## Sources[ \t]*$/ { s = 1; next }
       s && /^## / { exit }
       s && !f && /^```ini[ \t]*$/ { f = 1; next }
       f && /^```[ \t]*$/ { exit }
       f { print }' "$1"
}

# Why a Sources block cannot be fed to feed2exec safely; prints nothing if fine.
validate_ini() {  # <ini>
  local ini="$1" ph
  grep -Eq '^[[:space:]]*url[[:space:]]*=' "$ini" || { echo "no feed with a url in the Sources block"; return; }
  if grep -Eq '^[[:space:]]*output[[:space:]]*=' "$ini" \
    && grep -E '^[[:space:]]*output[[:space:]]*=' "$ini" | grep -Evq '=[[:space:]]*feed2exec\.plugins\.echo[[:space:]]*$'; then
    echo "output plugin other than feed2exec.plugins.echo"; return
  fi
  while IFS= read -r ph; do
    case "$ph" in
      '{item.link}' | '{item.title}') ;;
      *) echo "unsupported args placeholder $ph (only {item.link} and {item.title})"; return ;;
    esac
  done < <(grep -E '^[[:space:]]*args[[:space:]]*=' "$ini" | grep -Eo '\{[^}]*\}')
  if grep -E '^[[:space:]]*args[[:space:]]*=' "$ini" | grep -Eq '=[[:space:]]*\{'; then
    echo "args must start with a literal source tag"
  fi
}

# The alert goes once per breakage, on the transition. The marker is rewritten
# on every run the lens stays broken: its reason is this run's and its last line
# names the day it was first reported and the day it was last tried, so a lens
# whose failed first catch-up is tried again each run can be told from one left
# alone. A marker from before that line takes its file's day as the first.
report_broken() {  # <lens> <reason>
  local lens="$1" reason="$2" marker="$STATE/broken/$1" since
  ((CATCHUP)) && return
  if [[ -e "$marker" ]]; then
    since="$(sed -n 's/^reported \([0-9-]*\), .*/\1/p' "$marker")"
    [[ -n "$since" ]] || since="$(date -u -r "$marker" +%F)"
    printf '%s\nreported %s, last tried %s\n' "$reason" "$since" "$TODAY" >"$marker"
    return
  fi
  if note "scout-broken-$lens-$TODAY" "scout: lens '$lens' skipped, $reason"; then
    printf '%s\nreported %s, last tried %s\n' "$reason" "$TODAY" "$TODAY" >"$marker"
  fi
}

# A feed that yields nothing is not a failed run, so nothing else would tell:
# each feed's last new-item day is kept in $STATE/feeds/<lens>.tsv, and one that
# has given none for QUIET_DAYS days (counted from its added day, which a url
# change under the same name moves to that day) is reported once per quiet
# streak; a new item clears it.
report_quiet() {  # <lens> <had-db 0|1>; stdin: the run's scout_echo lines
  local lens="$1" legacy="$2" feed since id
  ((CATCHUP)) && return
  python3 "$HERE/scout_order.py" quiet "$WORK/$lens.ini" "$STATE/feeds/$lens.tsv" "$TODAY" "$QUIET_DAYS" "$CAND" "$legacy" \
    >"$WORK/$lens.quiet" || { echo "scout-fetch: cannot update the feed state of lens $lens" >&2; return; }
  while IFS=$'\t' read -r feed since; do
    id="scout-quiet-$lens-$feed-$TODAY"
    id="${id//[^A-Za-z0-9._:-]/_}"
    if note "${id:0:126}" "scout: feed '$feed' of lens '$lens' has given no new item for $QUIET_DAYS days (last new item: $since)"; then
      python3 "$HERE/scout_order.py" quiet-sent "$STATE/feeds/$lens.tsv" "$feed" "$TODAY" || true
    fi
  done <"$WORK/$lens.quiet"
}

for page in "$LENS_DIR"/*.md; do
  [[ -f "$page" ]] || continue
  lens="$(basename "$page" .md)"
  fm_get "$page" scout >"$WORK/scout" 2>/dev/null; rc=$?
  if ((rc == 3)); then report_broken "$lens" "frontmatter is not closed"; continue; fi
  ((rc == 0)) || continue                        # no frontmatter: not a lens page
  [[ "$(tr -d '"\047 ' <"$WORK/scout")" == on ]] || continue # off, or the key is absent

  sources_block "$page" >"$WORK/$lens.ini"
  [[ -s "$WORK/$lens.ini" ]] || { report_broken "$lens" "no ini block under '## Sources'"; continue; }
  reason="$(validate_ini "$WORK/$lens.ini")"
  [[ -z "$reason" ]] || { report_broken "$lens" "$reason"; continue; }

  db="$STATE/db/$lens.sqlite"
  had_db=0; [[ -f "$db" ]] && had_db=1
  if ((CATCHUP)); then
    "$FEED2EXEC" -v --config "$WORK/$lens.ini" --database "$db" fetch --catchup \
      >/dev/null 2>"$WORK/$lens.err"; rc=$?
  else
    # First sighting: catch up the feeds not seen yet at their url, so a new
    # source's back catalogue is recorded as seen, not offered. scout_order.py
    # fetches each one itself, asking again within the run after a 429 or 5xx,
    # and hands feed2exec a local copy only when the answer was a 2xx feed: an
    # error page must not count as caught up.
    python3 "$HERE/scout_order.py" seed "$WORK/$lens.ini" "$db" "$WORK/$lens.seed" >"$WORK/$lens.seed.ini" \
      || { report_broken "$lens" "cannot read its feed config or database"; continue; }
    if [[ -s "$WORK/$lens.seed.ini" ]]; then
      if ! "$FEED2EXEC" -v --config "$WORK/$lens.seed.ini" --database "$db" fetch --catchup \
        >/dev/null 2>"$WORK/$lens.err"; then
        report_broken "$lens" "first-sighting catch-up failed ($(tail -n1 "$WORK/$lens.err" | cut -c1-160))"
        continue
      fi
      python3 "$HERE/scout_order.py" seeded "$WORK/$lens.seed.ini" "$WORK/$lens.ini" "$db" \
        || { report_broken "$lens" "cannot record its caught-up feeds"; continue; }
    fi
    # The normal fetch covers only feeds seen before: one whose catch-up
    # failed is reported below and caught up on a later run.
    python3 "$HERE/scout_order.py" config "$WORK/$lens.ini" "$db" >"$WORK/$lens.fetch.ini" \
      || { report_broken "$lens" "cannot read its feed config or database"; continue; }
    rc=0
    : >"$WORK/$lens.out"
    if [[ -s "$WORK/$lens.fetch.ini" ]]; then
      PYTHONPATH="$HERE${PYTHONPATH:+:$PYTHONPATH}" "$FEED2EXEC" -v --config "$WORK/$lens.fetch.ini" \
        --database "$db" fetch >"$WORK/$lens.out" 2>"$WORK/$lens.err"; rc=$?
    fi
    # feed2exec has already marked whatever it printed as seen, so the printed
    # lines are the only copy: keep every one, even when the run then failed.
    if grep -q '[^[:space:]]' "$WORK/$lens.out"; then
      have=0  # a later same-day run spends what is left of the lens's cap
      [[ -f "$CAND/$TODAY.txt" ]] && have="$(awk -F'\t' -v l="$lens" '$1 == l { n++ } END { print n + 0 }' "$CAND/$TODAY.txt")"
      budget=$((LENS_CAP > have ? LENS_CAP - have : 0))
      if ! python3 "$HERE/scout_order.py" order "$lens" "$budget" "$CAND/$TODAY.overflow" \
        <"$WORK/$lens.out" >"$WORK/$lens.cand"; then
        echo "scout-fetch: ordering lens $lens failed; keeping its items in feed order" >&2
        grep '[^[:space:]]' "$WORK/$lens.out" | cut -f3- | sed "s/^/$lens\t/" >"$WORK/$lens.cand"
      fi
      if [[ -s "$WORK/$lens.cand" ]]; then
        cat "$WORK/$lens.cand" >>"$CAND/$TODAY.txt"
      fi
    fi
  fi
  ((CATCHUP)) || report_quiet "$lens" "$had_db" <"$WORK/$lens.out"
  if ((rc != 0)); then
    report_broken "$lens" "feed2exec failed ($(tail -n1 "$WORK/$lens.err" | cut -c1-160))"
    continue
  fi
  if [[ -s "$WORK/$lens.seed/failed" ]]; then
    report_broken "$lens" "first-sighting catch-up failed for $(cut -c1-300 "$WORK/$lens.seed/failed")"
    continue
  fi
  rm -f "$STATE/broken/$lens"
done

((CATCHUP)) && { echo "scout-fetch: catch-up done, nothing sent"; exit 0; }

# Copy each day's candidates into SHARE and drop copies older than SHARE_DAYS.
# Only <date>.txt files: overflow, re-offer files and markers stay here. A copy
# is renamed into place, so a reader never sees half a file.
share_candidates() {
  local cutoff f day failed=0
  if [[ ! -d "$SHARE" ]]; then
    echo "scout-fetch: no $SHARE; candidates not copied for Kit (scripts/deploy-openclaw.sh creates it)" >&2
    return 0
  fi
  cutoff="$(date -u -d "$TODAY -$((SHARE_DAYS - 1)) days" +%F)" || return 1
  for f in "$CAND"/????-??-??.txt; do
    [[ -f "$f" ]] || continue
    day="$(basename "$f" .txt)"
    [[ "$day" < "$cutoff" ]] && continue
    cmp -s "$f" "$SHARE/$day.txt" && continue
    if ! { cp "$f" "$SHARE/.$day.tmp" && chmod 644 "$SHARE/.$day.tmp" && mv -f "$SHARE/.$day.tmp" "$SHARE/$day.txt"; }; then
      echo "scout-fetch: cannot copy $f to $SHARE" >&2
      failed=1
    fi
  done
  for f in "$SHARE"/????-??-??.txt; do
    [[ -f "$f" && "$(basename "$f" .txt)" < "$cutoff" ]] || continue
    rm -f "$f" || failed=1
  done
  return "$failed"
}

# Launches go to the owner's Telegram through notify-relay, one message per run
# (scout_launch.py). A relay that is down leaves them unsent for the next run and
# never fails this one.
# A send that fails is reported once per streak, like a failed copy, and the
# marker clears on any run whose send exits 0, even one with nothing left to send.
if python3 "$HERE/scout_launch.py" send "$CAND" "$STATE/launches-sent.txt" "$TODAY"; then
  rm -f "$STATE/launch-failed"
else
  echo "scout-fetch: launch message not sent; the next run offers it again" >&2
  if [[ ! -e "$STATE/launch-failed" ]] \
    && note "scout-launch-failed-$TODAY" "scout: the launch message could not be sent to notify-relay; launches stay unsent and are dropped after 3 days"; then
    : >"$STATE/launch-failed"
  fi
fi

# A failed copy turns the run red and is reported once, on the transition, like
# a broken lens; a copy that works again clears the marker.
if share_candidates; then
  rm -f "$STATE/copy-failed"
  exit 0
fi
if [[ ! -e "$STATE/copy-failed" ]] \
  && note "scout-copy-failed-$TODAY" "scout: the candidates could not be copied to $SHARE; Kit's brief and the Freshness rule read stale files"; then
  : >"$STATE/copy-failed"
fi
exit 1
