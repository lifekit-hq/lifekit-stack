#!/usr/bin/env bash
# ledger-rotate.sh - rotate each fleet home's state/fleet-ledger.jsonl once per
# UTC month (README "Ledger rotation"). The publisher runs it at the start of
# every run, before any ledger read, when FLEET_LEDGER_ROTATE names it (the
# installer sets that to /usr/local/bin/lifekit-fleet-ledger-rotate.sh), so the
# publisher is never reading while a ledger is rewritten.
#
#   ledger-rotate.sh [--now EPOCH] [--keep-days N] <fleet home> ...
#
# For each home, unless state/fleet-ledger-archive/ already holds an archive
# from the current UTC month of --now (default: the clock):
#   1. take the home's ledger writer lock, state/.fleet-ledger.lock, through the
#      home's own bin/fm-wake-lib.sh (firstmate's lock owner; every ledger write
#      holds that lock), so no record is appended mid-rotation;
#   2. split the ledger by each record's ts: records older than --keep-days days
#      (default 35) and lines with no numeric ts go to the archive, the rest
#      stay, except that the earliest needs-decision record of each (task, key)
#      stays whatever its age (the publisher's days_waited and oldest-decision
#      age read it). Every line lands on exactly one side, in file order, so the
#      archives and the live file together are the whole history with no overlap;
#   3. write the archive, gzipped, as
#      state/fleet-ledger-archive/fleet-ledger.<YYYY-MM-DD>.jsonl.gz (the
#      rotation's UTC date; an empty archive still marks the month done);
#   4. only then rename the kept records over the ledger (same mode), so a crash
#      between 3 and 4 leaves duplicates, never a loss.
# The kept window covers every windowed reader's lookback: the dashboard's 7-day
# windows, the activity journal's 14-day catch-up plus its 14-day repo lookback,
# and the weekly fleet numbers, so the first week after a rotation computes as
# before. The publisher's decision age looks back without limit, to a call's
# first needs-decision record, which is why that record is kept.
# Firstmate's per-task offsets (state/.<task>.fleet-ledger-offset) are byte
# offsets into each task's status log, not into the ledger, so they stay valid
# and are left alone; resetting one would record that whole log again.
#
# A home with no ledger, or an empty one, is skipped. A home whose ledger is not
# the running account's, or that has no bin/fm-wake-lib.sh, or whose lock is not
# free within LOCK_WAIT seconds (default 30), is skipped with a line on stderr
# and exit 1, and is tried again on the next call.
# One stderr line per rotated home. Exit 0 when nothing failed, 1 otherwise, 2
# on a usage error.
set -u
export LC_ALL=C

usage() {
  echo "usage: ledger-rotate.sh [--now EPOCH] [--keep-days N] <fleet home> ..." >&2
  exit 2
}

now="$(date +%s)"
keep_days=35
while (($#)); do
  case "$1" in
    --now) [[ "${2:-}" =~ ^[0-9]+$ ]] || usage; now="$2"; shift 2 ;;
    --keep-days) [[ "${2:-}" =~ ^[0-9]+$ ]] || usage; keep_days="$2"; shift 2 ;;
    --) shift; break ;;
    -*) usage ;;
    *) break ;;
  esac
done
(($#)) || usage
LOCK_WAIT="${LOCK_WAIT:-30}"
month="$(date -u -d "@$now" +%Y-%m)" || usage
day="$(date -u -d "@$now" +%Y-%m-%d)"
cutoff=$((now - keep_days * 86400))

# split <ledger> <keep out> <archive out>: each line to one side; prints
# "<archived lines> <kept lines>".
split_ledger() {
  python3 -I - "$cutoff" "$@" << 'PY'
import json, sys

cutoff = int(sys.argv[1])


def parse(raw):
    try:
        entry = json.loads(raw)
    except ValueError:
        return None, None
    if not isinstance(entry, dict):
        return None, None
    ts = entry.get("ts")
    if not isinstance(ts, (int, float)) or isinstance(ts, bool):
        return None, None
    if entry.get("state") != "needs-decision" or entry.get("key") is None:
        return ts, None
    return ts, json.dumps([entry.get("task"), entry["key"]], sort_keys=True)


stamps = []
first_open = {}
with open(sys.argv[2], "rb") as src:
    for n, raw in enumerate(src):
        ts, decision = parse(raw)
        stamps.append(ts)
        if decision is not None and (decision not in first_open or ts < first_open[decision][0]):
            first_open[decision] = (ts, n)
pinned = {n for _, n in first_open.values()}

kept = archived = 0
with open(sys.argv[2], "rb") as src, open(sys.argv[3], "wb") as keep, open(sys.argv[4], "wb") as arch:
    for n, raw in enumerate(src):
        if not raw.endswith(b"\n"):
            raw += b"\n"
        ts = stamps[n] if n < len(stamps) else None
        if ts is not None and (ts >= cutoff or n in pinned):
            keep.write(raw)
            kept += 1
        else:
            arch.write(raw)
            archived += 1
print(archived, kept)
PY
}

# rotate_home <home>: runs in a subshell, which holds the home's ledger lock.
rotate_home() (
  home="$1"
  state="$home/state"
  ledger="$state/fleet-ledger.jsonl"
  archive_dir="$state/fleet-ledger-archive"
  id="$(basename "$home")"
  [[ -f "$ledger" && ! -L "$ledger" && -s "$ledger" ]] || exit 0
  compgen -G "$archive_dir/fleet-ledger.$month-*.jsonl.gz" > /dev/null && exit 0
  [[ -O "$ledger" ]] || {
    echo "ledger-rotate: $id: $ledger is not this account's; not rotated" >&2
    exit 1
  }
  [[ -r "$home/bin/fm-wake-lib.sh" ]] || {
    echo "ledger-rotate: $id: no bin/fm-wake-lib.sh to take the ledger lock with; not rotated" >&2
    exit 1
  }
  export FM_ROOT_OVERRIDE="$home" FM_STATE_OVERRIDE="$state"
  unset FM_HOME
  # shellcheck source=/dev/null # the home's own firstmate library
  . "$home/bin/fm-wake-lib.sh" || exit 1
  lock="$state/.fleet-ledger.lock"
  fm_lock_acquire_wait_bounded "$lock" "$LOCK_WAIT" || {
    echo "ledger-rotate: $id: the ledger lock was not free within ${LOCK_WAIT}s; not rotated" >&2
    exit 1
  }
  keep="$state/.fleet-ledger.rotate.keep" arch="$state/.fleet-ledger.rotate.archive"
  archive="$archive_dir/fleet-ledger.$day.jsonl.gz"
  trap 'rm -f "$keep" "$arch" "$archive.tmp"; fm_lock_release "$lock"' EXIT
  counts="$(split_ledger "$ledger" "$keep" "$arch")" || {
    echo "ledger-rotate: $id: the ledger could not be split; not rotated" >&2
    exit 1
  }
  read -r archived kept <<< "$counts"
  if ! {
    install -d -m 700 "$archive_dir" &&
      gzip -9 -c "$arch" > "$archive.tmp" &&
      chmod --reference="$ledger" "$archive.tmp" &&
      mv -f "$archive.tmp" "$archive"
  }; then
    echo "ledger-rotate: $id: the archive could not be written; not rotated" >&2
    exit 1
  fi
  if ! { chmod --reference="$ledger" "$keep" && mv -f "$keep" "$ledger"; }; then
    echo "ledger-rotate: $id: the archive is written but the ledger was not replaced; it rotates again next month" >&2
    exit 1
  fi
  echo "ledger-rotate: $id: archived $archived lines to $archive, kept $kept lines from the last $keep_days days" >&2
)

rc=0
for home in "$@"; do
  [[ "$home" == /* ]] || {
    echo "ledger-rotate: fleet home $home is not an absolute path" >&2
    rc=1
    continue
  }
  rotate_home "$home" || rc=1
done
exit "$rc"
