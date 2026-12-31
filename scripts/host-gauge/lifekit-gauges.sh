#!/usr/bin/env bash
# lifekit-gauges.sh [--only SECTION[,SECTION...]] [OUT_DIR]
#
# The host's textfile gauges in one collector (issue 839): each section writes
# its own node-exporter textfile into OUT_DIR (default
# /var/lib/node_exporter/textfile) with an atomic temp-file-and-rename, under
# the same file and series names the six separate gauges used before it.
# Runs from lifekit-gauges.timer every 5 minutes as the admin account
# (installed by install-host-gauges.sh) - see docs/runbook.md "Host textfile
# gauges". Read-only on the host apart from those files (and quota-axi's own
# cache).
#
# Sections, in run order:
#   app-door     lifekit_app_door.prom: how long the Infinitary app's local door
#                took to answer, and since when it has not; before the slower
#                sections, so its reads stay about 5 minutes apart
#   host-group   host_group.prom: host_group_memory_bytes{group} and
#                host_vmstat_pswpin_pages_total
#   leftovers    host_leftover.prom: host_leftover_processes{place} and
#                host_leftover_memory_bytes{place,kind}, processes over a day
#                old that a finished cron job or a closed login left behind
#   tmp          tmp_usage.prom: tmp_filesystem_{size,avail}_bytes
#   unit         host_unit.prom: host_unit_{active,failed}{unit,kind}
#   installed    lifekit_installed.prom: lifekit_component_behind{component}
#                and lifekit_component_behind_since_seconds{component}
#   quota        claude_quota.prom: the claude_quota_* window and runway series;
#                hourly - a full run skips it while the file is younger than
#                GAUGES_QUOTA_EVERY_SECONDS (default 3300)
#   quota-share  claude_quota_share.prom: claude_quota_share_percent{consumer};
#                hourly - a full run skips it while the file is younger than
#                GAUGES_SHARE_EVERY_SECONDS (default 3300)
#   release      weekly_release.prom: weekly_release_blocked{repo,pr_url,run_url}
#   unrouted     lifekit_unrouted.prom: when the daily unrouted check last ran
#                cleanly
#   intake-spool lifekit_intake_spool.prom: when the oldest hand-off still
#                waiting in the intake door's spool was spooled
#   openclaw-audit lifekit_openclaw_audit.prom: unsuppressed critical findings
#                of OpenClaw's deep security audit and secrets findings the
#                deploy's list does not accept; hourly like quota-share
#   disk-owner   disk_owner.prom: disk bytes by owner and by budget group; daily,
#                from its own root timer (lifekit-disk-owner.timer) at idle I/O
#                priority, so a full run never runs it (only --only disk-owner)
#
# Every section runs on its own: a failed one leaves its previous file in place
# and the others still write; the script then names each failed section on
# stderr (the journal) and exits 1. The file going stale is the signal: the
# textfile-collector-stale alert fires about 20 minutes later. That covers only
# a section whose file already exists: one that has never written its file (no
# gh login yet on a fresh bootstrap, or quota-axi not installed) shows only in
# the journal and in `systemctl --failed`. The unit's own
# host_unit_failed cannot report it - its unit section samples Result inside
# the next run, already reset to success. --only runs just the
# sections named, quota-share without its hourly skip; deploy.sh runs
# `--only installed` into a temp directory (scripts/release-gauge/installed-behind.sh).
set -euo pipefail

SECTIONS=(app-door host-group leftovers tmp unit installed quota quota-share release unrouted intake-spool openclaw-audit disk-owner)
ONLY=""
if [[ "${1:-}" == --only ]]; then
  [[ -n "${2:-}" ]] || {
    echo "lifekit-gauges: --only needs a section list (of: ${SECTIONS[*]})" >&2
    exit 2
  }
  ONLY=",$2,"
  shift 2
fi
OUT_DIR="${1:-/var/lib/node_exporter/textfile}"
for s in ${ONLY//,/ }; do
  [[ " ${SECTIONS[*]} " == *" $s "* ]] || {
    echo "lifekit-gauges: unknown section '$s' (one of: ${SECTIONS[*]})" >&2
    exit 2
  }
done
for d in "$HOME"/.nvm/versions/node/*/bin; do PATH="$d:$PATH"; done # quota-axi is an nvm-installed npm CLI
# quota-axi's inference read starts Claude Code, which it finds only on PATH, and
# Claude Code's native installer puts `claude` in ~/.local/bin: a systemd unit's
# PATH lacks it, so without this the read fails in the unit while a by-hand run
# from a shell works.
PATH="$HOME/.local/bin:$PATH"

# Each section keeps its temp file in the global `tmp` (and quota-share its
# report in `report`), never a local: its EXIT trap runs after the function has
# returned, when a local is gone. Sections run in their own subshells, so the
# globals never meet.
#
# publish <tmp> <name>: make the finished temp file the live <name>.prom.
publish() {
  chmod 644 "$1"
  mv -f "$1" "$OUT_DIR/$2.prom"
}

# --- host-group: RAM of the host groups that are not containers -------------
# So the operator sessions, CI runners and OS rows of docs/resource-budget.md
# are measurable. Reads cgroup v2 only (memory.current, memory.stat); groups
# (CGROUP_ROOT overrides /sys/fs/cgroup; tests point it at a fixture):
#   operator  the operator's login slice, HOST_GAUGE_OPERATOR_SLICE
#             (default user.slice/user-1001.slice)
#   runners   system.slice/actions.runner.*.service
#   os        the daemon units in HOST_GAUGE_OS_UNITS (default docker,
#             containerd, tailscaled, systemd-journald) under system.slice.
#             Never all of system.slice: docker's container scopes live there.
# RAM is memory.current minus inactive_file - resident memory without
# reclaimable page cache, the budget's own definition. A group with no cgroup
# present reports 0. host_vmstat_pswpin_pages_total is pages swapped in since
# boot, from VMSTAT_FILE (default /proc/vmstat) - node-exporter's vmstat
# collector is disabled, and the host-memory-pressure alert reads its rate as
# the sustained swap-in signal.
section_host_group() {
  local root="${CGROUP_ROOT:-/sys/fs/cgroup}"
  local operator_slice="${HOST_GAUGE_OPERATOR_SLICE:-user.slice/user-1001.slice}"
  local vmstat="${VMSTAT_FILE:-/proc/vmstat}"
  local os_units="${HOST_GAUGE_OS_UNITS:-docker containerd tailscaled systemd-journald}"
  local -a os_dirs=() runner_dirs=()
  local u g ram
  for u in $os_units; do os_dirs+=("$root/system.slice/$u.service"); done
  shopt -s nullglob
  runner_dirs=("$root"/system.slice/actions.runner.*.service)
  shopt -u nullglob

  # sum_ram DIR...: resident bytes summed over the cgroup directories given.
  sum_ram() {
    local total=0 d cur inactive
    for d in "$@"; do
      [[ -r "$d/memory.current" ]] || continue
      cur="$(< "$d/memory.current")"
      inactive="$(awk '$1 == "inactive_file" {print $2}' "$d/memory.stat" 2> /dev/null || true)"
      total=$((total + cur - ${inactive:-0}))
    done
    echo "$total"
  }

  tmp="$(mktemp "$OUT_DIR/.host_group.XXXXXX")"
  trap 'rm -f "$tmp"' EXIT
  {
    echo "# HELP host_group_memory_bytes Resident memory of a host group, page cache excluded."
    echo "# TYPE host_group_memory_bytes gauge"
    for g in operator runners os; do
      case "$g" in
        operator) ram="$(sum_ram "$root/$operator_slice")" ;;
        runners) ram="$(sum_ram "${runner_dirs[@]}")" ;;
        os) ram="$(sum_ram "${os_dirs[@]}")" ;;
      esac
      echo "host_group_memory_bytes{group=\"$g\"} $ram"
    done
    echo "# HELP host_vmstat_pswpin_pages_total Pages swapped in since boot."
    echo "# TYPE host_vmstat_pswpin_pages_total counter"
    echo "host_vmstat_pswpin_pages_total $(awk '$1 == "pswpin" {print $2}' "$vmstat" 2> /dev/null | head -n1 | grep . || echo 0)"
  } > "$tmp"
  publish "$tmp" host_group
}

# --- leftovers: processes nothing cleans up after -----------------------------
# Two places on the box keep a process after what started it has ended, and no
# other gauge reads either: a host unit with KillMode=process (cron.service, as
# Debian ships it), where a job's detached helper lives on after the job; and a
# login session that is closing (logind's KillUserProcesses=no), where whatever
# the login left running stays. In December 2026 four headless browsers and their
# devtools helpers, started from agent sessions in October and November, held
# 2.2 GiB of swap in cron.service unseen for 68 days (docs/runbook.md "Leftover
# host processes"). Per place:
#
#   host_leftover_processes{place}  processes started more than
#       LEFTOVER_MIN_AGE_SECONDS ago (default a day: no host job runs that long),
#       the unit's own main process (the cron daemon) excluded. place is the
#       unit's name without .service, or closed-login for every closing session.
#   host_leftover_memory_bytes{place,kind}  only while the place holds a
#       leftover: its cgroups' anonymous RAM (kind="ram", memory.stat anon) and
#       swap (kind="swap", memory.swap.current) - what only stopping the
#       processes frees. Page cache and kernel memory are left out: the cron
#       jobs' own walks of /tmp charge hundreds of MiB of reclaimable dentries
#       to cron.service.
#
# Inputs (env): LEFTOVER_UNITS (default cron.service), LEFTOVER_MIN_AGE_SECONDS,
# CGROUP_ROOT, PROC_ROOT (default /proc), and SYSTEMCTL and LOGINCTL for tests. A
# unit that is not on this host is skipped. A systemctl or loginctl that fails
# fails the section and keeps the previous file.
section_leftovers() {
  local root="${CGROUP_ROOT:-/sys/fs/cgroup}" proc="${PROC_ROOT:-/proc}"
  local systemctl="${SYSTEMCTL:-systemctl}" loginctl="${LOGINCTL:-loginctl}"
  local min_age="${LEFTOVER_MIN_AGE_SECONDS:-86400}"
  local hz uptime unit main id out key value uid scope state n
  local -a counts=() memory=() dirs=()
  hz="$(getconf CLK_TCK)"
  read -r uptime _ < "$proc/uptime"

  # old_count MAIN_PID DIR...: processes in the cgroups started at least
  # min_age ago, MAIN_PID excluded. A process that exits between the cgroup read
  # and its stat read is skipped. Field 22 of /proc/PID/stat is the start time
  # in clock ticks after boot; it is the 20th field after the ") " that ends
  # the command name, which may itself hold spaces or parentheses.
  old_count() {
    local main="$1" d pid stat starts=""
    shift
    for d in "$@"; do
      [[ -r "$d/cgroup.procs" ]] || continue
      while read -r pid; do
        [[ "$pid" == "$main" ]] && continue
        { read -r stat < "$proc/$pid/stat"; } 2> /dev/null || continue
        starts+="${stat##*) }"$'\n'
      done < "$d/cgroup.procs"
    done
    awk -v up="$uptime" -v hz="$hz" -v min="$min_age" \
      'NF >= 20 && up - $20 / hz >= min { n++ } END { print n + 0 }' <<< "$starts"
  }

  # held PLACE N DIR...: the place's lines; memory only when it holds a leftover.
  held() {
    local place="$1" count="$2" d ram=0 swap=0 anon
    shift 2
    counts+=("host_leftover_processes{place=\"$place\"} $count")
    ((count > 0)) || return 0
    for d in "$@"; do
      anon="$(awk '$1 == "anon" {print $2}' "$d/memory.stat" 2> /dev/null || true)"
      ram=$((ram + ${anon:-0}))
      [[ -r "$d/memory.swap.current" ]] && swap=$((swap + $(< "$d/memory.swap.current")))
    done
    memory+=("host_leftover_memory_bytes{place=\"$place\",kind=\"ram\"} $ram"
      "host_leftover_memory_bytes{place=\"$place\",kind=\"swap\"} $swap")
  }

  for unit in ${LEFTOVER_UNITS:-cron.service}; do
    [[ -d "$root/system.slice/$unit" ]] || continue
    main="$("$systemctl" show -p MainPID --value "$unit")" || {
      echo "lifekit-gauges: leftovers: systemctl show $unit failed" >&2
      exit 1
    }
    n="$(old_count "$main" "$root/system.slice/$unit")"
    held "${unit%.service}" "$n" "$root/system.slice/$unit"
  done

  out="$("$loginctl" list-sessions --no-legend --no-pager)" || {
    echo "lifekit-gauges: leftovers: loginctl list-sessions failed" >&2
    exit 1
  }
  dirs=()
  while read -r id _; do
    [[ -n "$id" ]] || continue
    uid="" scope="" state=""
    # A session that ends between the list and this read is no longer closing.
    while IFS='=' read -r key value; do
      case "$key" in
        User) uid="$value" ;;
        Scope) scope="$value" ;;
        State) state="$value" ;;
      esac
    done < <("$loginctl" show-session -p User -p Scope -p State "$id" 2> /dev/null || true)
    [[ "$state" == closing && -n "$scope" ]] || continue
    dirs+=("$root/user.slice/user-$uid.slice/$scope")
  done <<< "$out"
  n=0
  if ((${#dirs[@]})); then n="$(old_count "" "${dirs[@]}")"; fi
  held closed-login "$n" "${dirs[@]}"

  tmp="$(mktemp "$OUT_DIR/.host_leftover.XXXXXX")"
  trap 'rm -f "$tmp"' EXIT
  {
    echo "# HELP host_leftover_processes Processes over a day old in a place nothing cleans up after: a host unit that keeps its jobs' leftovers (its own main process excluded), or a closing login session."
    echo "# TYPE host_leftover_processes gauge"
    printf '%s\n' "${counts[@]}"
    echo "# HELP host_leftover_memory_bytes Anonymous RAM (kind=ram) and swap (kind=swap) of a place while it holds a leftover process."
    echo "# TYPE host_leftover_memory_bytes gauge"
    if ((${#memory[@]})); then printf '%s\n' "${memory[@]}"; fi
  } > "$tmp"
  publish "$tmp" host_leftover
}

# --- tmp: /tmp usage ---------------------------------------------------------
# node-exporter's own filesystem collector excludes tmpfs (compose/docker-compose.yml
# node-exporter fs-types-exclude), so nothing else on the box reports /tmp when it
# is one - the gap that let /tmp fill to 100% unnoticed on 2026-09-29.
section_tmp() {
  local size avail
  read -r size avail < <(df -B1 --output=size,avail /tmp | tail -n1)
  tmp="$(mktemp "$OUT_DIR/.tmp_usage.XXXXXX")"
  trap 'rm -f "$tmp"' EXIT
  {
    echo "tmp_filesystem_size_bytes $size"
    echo "tmp_filesystem_avail_bytes $avail"
  } > "$tmp"
  publish "$tmp" tmp_usage
}

# --- unit: host systemd unit state -------------------------------------------
# The box's CI runners, tailscaled and the host timers run outside Docker, so
# the container exporter cannot see them. node-exporter's systemd collector
# stays off (it needs the system bus and exports every unit); this reads a
# short allowlist instead (docs/runbook.md "Host unit gauge"; SYSTEMCTL
# overrides the binary for tests).
#
#   host_unit_active{unit,kind}  1 when the unit is active, else 0. For a
#                           watched timer the unit is its service and active
#                           tracks the .timer (the oneshot service is inactive
#                           between runs by design).
#   host_unit_failed{unit,kind}  1 when the unit's state is failed or its last
#                           Result is not success, else 0.
#
# kind is timer for the service of a watched timer and service for a unit
# watched directly. Only kind="timer" pages (host-timer-failed): a scheduled job
# reports a failed run only through its unit, so nothing else would tell.
#
# A unit that is not installed on this host is skipped, not reported down. So
# is a unit that is not enabled and not running (installed but switched off on
# purpose) unless it has failed. If systemctl itself errors the section fails
# without touching host_unit.prom, so the file goes stale instead of an empty
# gauge reading as healthy.
section_unit() {
  local systemctl="${SYSTEMCTL:-systemctl}"
  # Long-running units: a patterns list for list-unit-files, then fixed names.
  local runner_glob='actions.runner.*.service'
  local -a fixed_units=(tailscaled.service docker.service containerd.service cron.service unattended-upgrades.service)
  local timer_glob='lifekit-*.timer'
  # Timers outside the lifekit-* naming: the vault sync and rotation (named
  # before the convention), the learn harness index sync, the media prune and the career tracker copy.
  # test_unit_gauge.py fails when a timer in the repo is neither here nor
  # matched by the glob.
  local -a fixed_timers=(memory-sync.timer memory-rotate.timer learnharness-sync.timer media-prune.timer tracker-copy.timer)
  local -A seen=()
  local -a lines=() units timers
  local LOAD ACTIVE RESULT FILE_STATE u t timer svc runners globbed timer_active timer_file_state

  # state UNIT -> sets LOAD, ACTIVE, RESULT, FILE_STATE (LOAD is not-found for
  # an unknown unit). Exits the section when systemctl itself fails.
  state() {
    LOAD="" ACTIVE="" RESULT="" FILE_STATE=""
    local out key value
    out="$("$systemctl" show -p LoadState -p ActiveState -p Result -p UnitFileState "$1")" || {
      echo "lifekit-gauges: unit: systemctl show $1 failed" >&2
      exit 1
    }
    while IFS='=' read -r key value; do
      case "$key" in
        LoadState) LOAD="$value" ;;
        ActiveState) ACTIVE="$value" ;;
        Result) RESULT="$value" ;;
        UnitFileState) FILE_STATE="$value" ;;
      esac
    done <<< "$out"
  }

  emit() { # label kind active_state result unit_file_state
    local active=0 failed=0
    [[ "$3" == "active" ]] && active=1
    { [[ "$3" == "failed" ]] || { [[ -n "$4" ]] && [[ "$4" != "success" ]]; }; } && failed=1
    [[ "$active" == 0 && "$failed" == 0 && "$5" != "enabled" ]] && return
    lines+=("host_unit_active{unit=\"$1\",kind=\"$2\"} $active" "host_unit_failed{unit=\"$1\",kind=\"$2\"} $failed")
  }

  # list_installed GLOB -> unit names. list-unit-files exits 1 with no output
  # when nothing matches; output on a failing run is systemctl's own error.
  list_installed() {
    local out rc=0
    out="$("$systemctl" list-unit-files --no-legend --no-pager --plain "$1" 2>&1)" || rc=$?
    if [[ "$rc" != 0 && -n "$out" ]]; then
      echo "lifekit-gauges: unit: systemctl list-unit-files $1 failed: $out" >&2
      exit 1
    fi
    awk 'NF {print $1}' <<< "$out"
  }

  units=("${fixed_units[@]}")
  runners="$(list_installed "$runner_glob")"
  while IFS= read -r u; do [[ -n "$u" ]] && units+=("$u"); done <<< "$runners"
  for u in "${units[@]}"; do
    [[ -n "${seen[$u]:-}" ]] && continue
    seen[$u]=1
    state "$u"
    [[ -z "$LOAD" || "$LOAD" == "not-found" ]] && continue
    emit "${u%.service}" service "$ACTIVE" "$RESULT" "$FILE_STATE"
  done

  timers=("${fixed_timers[@]}")
  globbed="$(list_installed "$timer_glob")"
  while IFS= read -r t; do [[ -n "$t" ]] && timers+=("$t"); done <<< "$globbed"
  for timer in "${timers[@]}"; do
    [[ -n "${seen[$timer]:-}" ]] && continue
    seen[$timer]=1
    svc="${timer%.*}.service"
    state "$timer"
    [[ -z "$LOAD" || "$LOAD" == "not-found" ]] && continue
    timer_active="$ACTIVE" timer_file_state="$FILE_STATE"
    state "$svc"
    # A timer whose service is missing is itself broken; report it failed.
    if [[ -z "$LOAD" || "$LOAD" == "not-found" ]]; then RESULT="not-found"; fi
    emit "${svc%.service}" timer "$timer_active" "$RESULT" "$timer_file_state"
  done

  tmp="$(mktemp "$OUT_DIR/.host_unit.XXXXXX")"
  trap 'rm -f "$tmp"' EXIT
  {
    echo "# HELP host_unit_active 1 when the host systemd unit (or a watched timer) is active."
    echo "# TYPE host_unit_active gauge"
    echo "# HELP host_unit_failed 1 when the host systemd unit is failed or its last Result is not success."
    echo "# TYPE host_unit_failed gauge"
    if ((${#lines[@]})); then printf '%s\n' "${lines[@]}" | sort; fi
  } > "$tmp"
  publish "$tmp" host_unit
}

# --- installed: installed components behind main (issue 689) ------------------
# Each install-*/ensure-* script stamps /var/lib/lifekit/installed/<component>
# with the commit it installed (scripts/lib/install-stamp.sh); this compares that
# commit with origin/main of the deploy checkout for the paths the component
# owns (scripts/release-gauge/components.txt, read at origin/main so a new row
# needs no gauge re-install):
#
#   lifekit_component_behind{component}
#       1 when a commit on origin/main that is not in the stamped commit changed
#       a path the component owns (merged, never installed); 0 when none did;
#       -1 unknown: no stamp, an unreadable stamp, or a commit the checkout
#       does not have. Unknown is never current.
#   lifekit_component_behind_since_seconds{component}
#       for a behind component only: the commit time of the oldest such commit
#       (squash merges, so the merge time), i.e. since when it has been behind.
#       installed-behind.sh reads it.
#
# Inputs (env): RELEASE_STACK_REPO (the deploy checkout, default
# /srv/lifekit-stack, read-only), RELEASE_STACK_REF (default origin/main; the
# deploy fetches it on every merge), LIFEKIT_INSTALLED_DIR (default
# /var/lib/lifekit/installed). An unreadable checkout or manifest fails the
# section and leaves lifekit_installed.prom untouched.
section_installed() {
  local stack_repo="${RELEASE_STACK_REPO:-/srv/lifekit-stack}"
  local stack_ref="${RELEASE_STACK_REF:-origin/main}"
  local stamp_dir="${LIFEKIT_INSTALLED_DIR:-/var/lib/lifekit/installed}"
  local manifest_path=scripts/release-gauge/components.txt
  local component_re='^[a-z0-9][a-z0-9-]*$'
  local manifest component paths_line commit since stamp line behind="" sinces=""
  local -a paths

  stack_git() { git -c safe.directory="$stack_repo" -C "$stack_repo" "$@"; }

  manifest="$(stack_git show "$stack_ref:$manifest_path")" || {
    echo "lifekit-gauges: installed: cannot read $manifest_path at $stack_ref in $stack_repo as $(id -un); the account must be in the lifekit group (or run the drift read as lifekit)" >&2
    return 1
  }
  while IFS= read -r line; do
    line="${line%%#*}"
    read -r component paths_line <<< "$line" || true
    [[ -n "$component" ]] || continue
    [[ "$component" =~ $component_re ]] || {
      echo "lifekit-gauges: installed: bad component name '$component' in $manifest_path" >&2
      return 1
    }
    read -r -a paths <<< "$paths_line"
    ((${#paths[@]})) || {
      echo "lifekit-gauges: installed: $component owns no paths in $manifest_path" >&2
      return 1
    }
    stamp="$stamp_dir/$component"
    commit=""
    [[ -r "$stamp" ]] && commit="$(sed -nE 's/.*"commit": *"([0-9a-f]{40})".*/\1/p' "$stamp" | head -n 1)"
    if [[ -z "$commit" ]] || ! stack_git cat-file -e "$commit^{commit}" 2> /dev/null; then
      behind+="lifekit_component_behind{component=\"$component\"} -1"$'\n'
      continue
    fi
    since="$(stack_git log --format=%ct "$commit..$stack_ref" -- "${paths[@]}" \
      | awk 'NR == 1 || $1 < m { m = $1 } END { if (NR) print m }')" || return 1
    if [[ -z "$since" ]]; then
      behind+="lifekit_component_behind{component=\"$component\"} 0"$'\n'
    else
      behind+="lifekit_component_behind{component=\"$component\"} 1"$'\n'
      sinces+="lifekit_component_behind_since_seconds{component=\"$component\"} $since"$'\n'
    fi
  done <<< "$manifest"
  tmp="$(mktemp "$OUT_DIR/.lifekit_installed.XXXXXX")"
  trap 'rm -f "$tmp"' EXIT
  {
    echo "# HELP lifekit_component_behind 1 when origin/main changed a path the component owns after its install stamp, 0 current, -1 unknown (no or unreadable stamp)."
    echo "# TYPE lifekit_component_behind gauge"
    printf '%s' "$behind"
    echo "# HELP lifekit_component_behind_since_seconds Commit time of the oldest origin/main change the behind component has not installed."
    echo "# TYPE lifekit_component_behind_since_seconds gauge"
    printf '%s' "$sinces"
  } > "$tmp"
  publish "$tmp" lifekit_installed
}

# --- quota: the shared Claude account quota ----------------------------------
# One gauge per quota window from `quota-axi --json`, read once an hour (the
# quota_report_once call before the first quota section, shared with
# quota-share). The read runs on the gateway's setup token, not the admin
# account's Claude login: a one-year token has no usage scope, so quota-axi
# reads the quota by a bounded inference request (--allow-claude-inference) and
# falls back to nothing else.
# CLAUDE_CONFIG_DIR points at an empty folder so the admin login is never read.
# Besides the per-window gauges it exports the account-wide runway (all-models
# scope): seconds of usable quota left at the current pace, the projected
# exhaustion time, quota-axi's runway status as a label, and which window limits
# it. Runway lines are simply absent when quota-axi reports none, and so is a
# window's reset line when its resetsAt is null (a window with no use).

# quota_setup_token prints the gateway's Claude setup token (SecretRef
# claude-oauth-token) through the same SOPS resolver the gateway's wrapper uses,
# run inside the production gateway. The value goes only to stdout of this
# function and into the environment of quota-axi, never to argv or a log.
quota_setup_token() {
  local gateway request reply
  local lib
  lib="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/openclaw-gateway.sh"
  [[ -r "$lib" ]] || lib=/usr/local/lib/lifekit/openclaw-gateway.sh
  # shellcheck source=scripts/lib/openclaw-gateway.sh
  source "$lib"
  gateway="$(openclaw_gateway_id)" || return 1
  [[ -n "$gateway" ]] || {
    echo "lifekit-gauges: quota: no production openclaw-gateway running" >&2
    return 1
  }
  request='{"protocolVersion":1,"provider":"sops","ids":["claude-oauth-token"]}'
  reply="$(printf '%s' "$request" | "${DOCKER:-docker}" exec -i \
    -e PATH=/usr/local/bin:/usr/bin:/bin \
    -e LIFEKIT_SOPS_BIN=/usr/local/bin/sops \
    -e LIFEKIT_SOPS_FILE=/run/lifekit/secrets/lifekit-gateway.env.sops \
    -e SOPS_AGE_KEY_FILE=/run/lifekit/gateway/lifekit-gateway.agekey \
    "$gateway" /opt/lifekit-secrets/sops-resolver.py)" || {
    echo "lifekit-gauges: quota: the gateway's setup token did not resolve" >&2
    return 1
  }
  jq -er '.values["claude-oauth-token"] | select(type == "string" and length > 0)' <<< "$reply" || {
    echo "lifekit-gauges: quota: the resolver reply has no setup token" >&2
    return 1
  }
}

# quota_read writes quota-axi's full JSON for the Claude provider to $1, read
# once per hourly run and shared by the quota and quota-share sections.
quota_read() {
  local token empty rc=0
  token="$(quota_setup_token)" || return 1
  empty="$(mktemp -d)"
  CLAUDE_CODE_OAUTH_TOKEN="$token" CLAUDE_CONFIG_DIR="$empty" \
    timeout 120 quota-axi --provider claude --no-credential-refresh \
    --allow-claude-inference --full --json > "$1" || rc=$?
  rm -rf "$empty"
  # quota-axi --json gives its reason in the provider's state on stdout and
  # leaves stderr empty, so without this line the journal names no cause.
  if ((rc != 0)); then
    jq -er --arg rc "$rc" '.providers[]? | select(.provider == "claude") | .state |
      "lifekit-gauges: quota: quota-axi exited \($rc): \(.error // "no error given") (auth \(.authStatus // "unknown"))"' \
      "$1" >&2 2> /dev/null \
      || echo "lifekit-gauges: quota: quota-axi exited $rc with no readable report" >&2
  fi
  return "$rc"
}

section_quota() {
  [[ -n "${QUOTA_REPORT:-}" && -s "$QUOTA_REPORT" ]] || {
    echo "lifekit-gauges: quota: no quota-axi reading this run" >&2
    return 1
  }
  tmp="$(mktemp "$OUT_DIR/.claude_quota.XXXXXX")"
  trap 'rm -f "$tmp"' EXIT
  jq -r '
    def iso: sub("\\.[0-9]+"; "") | sub("\\+00:00$"; "Z") | fromdate;
    .providers[] | select(.provider == "claude") |
    (.windows[] |
      "claude_quota_percent_remaining{window=\"\(.id)\"} \(.percentRemaining | numbers)",
      "claude_quota_burn_multiple{window=\"\(.id)\"} \(.pace.burnMultiple | numbers)",
      "claude_quota_reserve_percent_points{window=\"\(.id)\"} \(.pace.reservePercentPoints | numbers)",
      "claude_quota_resets_at_seconds{window=\"\(.id)\"} \(.resetsAt | strings | iso)"),
    (.quotaSemantics.effectiveAvailability[]? | select(.scope == "all_models") | .runway // empty |
      "claude_quota_runway_seconds \(.usableRunwaySeconds | numbers)",
      (.projectedExhaustedAt | strings | "claude_quota_projected_exhausted_at_seconds \(iso)"),
      (.status | strings | "claude_quota_runway_status{status=\"\(.)\"} 1"),
      (.limitingWindowId | strings | "claude_quota_limiting_window{window=\"\(.)\"} 1"))
  ' "$QUOTA_REPORT" > "$tmp"
  publish "$tmp" claude_quota
}

# --- quota-share: each consumer's share of the weekly quota -------------------
# The numbers come from scripts/quota-share (QUOTA_SHARE, default the deployed
# checkout); its residual consumer is not measured and is skipped. Exit 1 from
# quota_share.py only means "a consumer is over its share" - the report is still
# valid - while 2 means quota-axi could not be read. Whenever the report is not
# a JSON document with a consumers array (a crash also exits 1), or it carries
# warnings (an input source could not be read, so the shares would be wrong),
# the previous file stays in place and the warnings go to stderr.
section_quota_share() {
  local quota_share="${QUOTA_SHARE:-/srv/lifekit-stack/scripts/quota-share/quota_share.py}"
  local rc=0
  tmp="$(mktemp "$OUT_DIR/.claude_quota_share.XXXXXX")"
  report="$(mktemp)"
  trap 'rm -f "$tmp" "$report"' EXIT
  [[ -n "${QUOTA_REPORT:-}" && -s "$QUOTA_REPORT" ]] || {
    echo "lifekit-gauges: quota-share: no quota-axi reading this run" >&2
    return 1
  }
  QUOTA_AXI_REPORT="$QUOTA_REPORT" timeout 300 python3 "$quota_share" --json > "$report" || rc=$?
  if [[ "$rc" -gt 1 ]]; then
    return "$rc"
  fi
  jq -e '.consumers | arrays' "$report" > /dev/null
  if ! jq -e '(.warnings // []) | length == 0' "$report" > /dev/null; then
    jq -r '.warnings[] | "lifekit-gauges: quota-share: " + .' "$report" >&2
    return 1
  fi
  jq -r '.consumers[] | select(.imputedUsedPct != null) |
    "claude_quota_share_percent{consumer=\"\(.name)\"} \(.imputedUsedPct)"' "$report" > "$tmp"
  publish "$tmp" claude_quota_share
}

# hourly_due FILE EVERY_VAR: the hourly quota sections are due when their file is
# missing or at least that many seconds old (GAUGES_*_EVERY_SECONDS, default 3300).
hourly_due() {
  local file="$OUT_DIR/$1" every="${!2:-3300}"
  [[ -e "$file" ]] || return 0
  (($(date +%s) - $(stat -c %Y "$file") >= every))
}

# selected SECTION: whether this run runs the section. --only names them; a full
# run skips the hourly quota sections while their files are fresh.
selected() {
  if [[ -n "$ONLY" ]]; then
    [[ "$ONLY" == *",$1,"* ]]
    return
  fi
  case "$1" in
    quota) hourly_due claude_quota.prom GAUGES_QUOTA_EVERY_SECONDS ;;
    quota-share) hourly_due claude_quota_share.prom GAUGES_SHARE_EVERY_SECONDS ;;
    openclaw-audit) hourly_due lifekit_openclaw_audit.prom GAUGES_SHARE_EVERY_SECONDS ;;
    disk-owner) return 1 ;;
    *) return 0 ;;
  esac
}

# --- release: Weekly Release runs that left their release PR unmerged ---------
# The weekly-release.yml job merges the open "autorelease: pending" Release
# Please PR only after `gh pr checks --watch --fail-fast`, so a failing or
# missing check ends the run red with the PR still open (2026-10-12
# finance-sentry, noticed three days later). The GitHub-hosted release runners
# cannot reach the box, so the box reads GitHub instead: the admin account's
# existing `gh` login, read-only (docs/runbook.md "Weekly release gauge").
#
#   weekly_release_blocked{repo,pr_url,run_url}
#       1 when the repo's latest completed Weekly Release run did not succeed
#       and the pending release PR it should have merged is still open (the PR
#       existed when that run started); pr_url and run_url name them. Else 0
#       with both labels empty: a successful run (merged, or the "no pending
#       release PR" no-op), or a PR opened after the failed run.
#
# Inputs (env): RELEASE_REPOS, the space-separated owner/name list (default the
# three lifekit-hq repos that ship weekly-release.yml). If any read fails the
# section fails without touching weekly_release.prom.
section_release() {
  local repos="${RELEASE_REPOS:-lifekit-hq/finance-sentry lifekit-hq/lifekit-stack}"
  local workflow=weekly-release.yml pending_label="autorelease: pending"
  local slug_re='^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$'
  local url_re='^https://[^"\\[:space:]]+$'
  local repo run conclusion started run_url pr pr_url created blocked url
  tmp="$(mktemp "$OUT_DIR/.weekly_release.XXXXXX")"
  trap 'rm -f "$tmp"' EXIT
  gh_read() { timeout 60 gh "$@"; }

  {
    echo "# HELP weekly_release_blocked 1 when the latest Weekly Release run failed and its release PR is still open."
    echo "# TYPE weekly_release_blocked gauge"
  } > "$tmp"
  for repo in $repos; do
    [[ "$repo" =~ $slug_re ]] || {
      echo "lifekit-gauges: release: $repo is not an owner/name slug" >&2
      return 2
    }
    run="$(gh_read api "repos/$repo/actions/workflows/$workflow/runs?status=completed&per_page=1" \
      --jq '.workflow_runs[0] // empty | [.conclusion // "unknown", .run_started_at, .html_url] | @tsv')"
    IFS=$'\t' read -r conclusion started run_url <<< "$run"
    pr_url="" blocked=0
    case "${conclusion:-success}" in
      success | skipped | neutral) ;;
      *)
        pr="$(gh_read pr list -R "$repo" --state open --label "$pending_label" \
          --json url,createdAt --jq '.[0] // empty | [.url, .createdAt] | @tsv')"
        IFS=$'\t' read -r pr_url created <<< "$pr"
        # ISO-8601 UTC stamps from the same API compare as strings.
        if [[ -n "$pr_url" && ! "$created" > "$started" ]]; then
          blocked=1
        fi
        ;;
    esac
    if ((blocked)); then
      for url in "$pr_url" "$run_url"; do
        [[ "$url" =~ $url_re ]] || {
          echo "lifekit-gauges: release: $repo: unexpected URL '$url'" >&2
          return 1
        }
      done
    else
      pr_url="" run_url=""
    fi
    echo "weekly_release_blocked{repo=\"$repo\",pr_url=\"$pr_url\",run_url=\"$run_url\"} $blocked" >> "$tmp"
  done
  publish "$tmp" weekly_release
}

# --- unrouted: the daily unrouted check's dead-man ----------------------------
# The daily unrouted check (scripts/unrouted/unrouted.py, lifekit-unrouted.timer)
# records the time of its last run that exited 0 as ok_at in its state file; a
# run that exits 1 keeps the earlier ok_at. The unrouted-check-stale alert pages
# once that is 26 hours old: a daily job that missed a day or failed it, so the
# owner's asks and the agents' promises since then wait unchecked
# (docs/runbook.md "Daily unrouted check"). ran_at, which every run moves, is
# never read here: a failed run must age like one that never happened.
#
#   lifekit_unrouted_last_run_timestamp_seconds   ok_at, the last clean run
#   lifekit_unrouted_installed_timestamp_seconds  only while no state file exists:
#       the state directory's mtime (its installer made it), so a check that
#       never runs pages 26 hours after its install
#
# No state directory: the check is not installed on this host, and the file
# carries no series. A state file that cannot be read, or has no positive
# integer ok_at (a first run that failed, or a file written before ok_at), fails
# the section and keeps the previous file, whose time keeps ageing: the alert
# still fires 26 hours after the last good read, or the install.
# Input (env): UNROUTED_STATE (default /var/lib/lifekit-fleet/unrouted, the
# unit's --state).
section_unrouted() {
  local state="${UNROUTED_STATE:-/var/lib/lifekit-fleet/unrouted}"
  local ran="" installed=""
  if [[ -e "$state/unrouted.json" ]]; then
    ran="$(jq -er '.ok_at | select(type == "number" and . > 0 and . == floor)' \
      "$state/unrouted.json")" || {
      echo "lifekit-gauges: unrouted: $state/unrouted.json is unreadable or records no clean run (ok_at)" >&2
      return 1
    }
  elif [[ -d "$state" ]]; then
    installed="$(stat -c %Y "$state")"
  fi
  tmp="$(mktemp "$OUT_DIR/.lifekit_unrouted.XXXXXX")"
  trap 'rm -f "$tmp"' EXIT
  {
    echo "# HELP lifekit_unrouted_last_run_timestamp_seconds When the daily unrouted check last ran cleanly (ok_at in its state file)."
    echo "# TYPE lifekit_unrouted_last_run_timestamp_seconds gauge"
    if [[ -n "$ran" ]]; then echo "lifekit_unrouted_last_run_timestamp_seconds $ran"; fi
    echo "# HELP lifekit_unrouted_installed_timestamp_seconds When the unrouted check's state directory last changed, while it holds no state file."
    echo "# TYPE lifekit_unrouted_installed_timestamp_seconds gauge"
    if [[ -n "$installed" ]]; then echo "lifekit_unrouted_installed_timestamp_seconds $installed"; fi
  } > "$tmp"
  publish "$tmp" lifekit_unrouted
}

# --- intake-spool: hand-offs the intake door holds for retry -------------------
# The intake door (compose/openclaw-gateway/plugins/intake-door) spools a
# hand-off it could not file into the Infinitary Inbox and retries it every ten
# minutes. One still waiting after 6 hours keeps failing, and the owner capture
# it carries reaches nobody: the intake-spool-stuck alert pages then
# (docs/runbook.md "Intake door"). Read with the door's own `spool.mjs count` in
# the production gateway:
#
#   lifekit_intake_spool_oldest_timestamp_seconds  when the oldest hand-off still
#       waiting was spooled; absent while none waits (the file then carries no
#       series, and its mtime still shows the spool was read)
#
# A spool that cannot be read (no running gateway, docker or the count failing,
# an answer that is not the door's count) fails the section and keeps the
# previous file: a spool that was not read is never written as empty.
section_intake_spool() {
  local docker="${DOCKER:-docker}" lib gateway count oldest
  local cli=/home/node/.openclaw/extensions/intake-door/spool.mjs
  # The production gateway resolver (issue 716): beside this script in the repo,
  # or where install-host-gauges.sh puts it beside the /usr/local/bin copy.
  lib="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/openclaw-gateway.sh"
  [[ -r "$lib" ]] || lib=/usr/local/lib/lifekit/openclaw-gateway.sh
  # shellcheck source=scripts/lib/openclaw-gateway.sh
  source "$lib"
  gateway="$(openclaw_gateway_id)" || return 1
  [[ -n "$gateway" ]] || {
    echo "lifekit-gauges: intake-spool: no running openclaw-gateway container" >&2
    return 1
  }
  count="$(timeout 60 "$docker" exec "$gateway" node "$cli" count)" || {
    echo "lifekit-gauges: intake-spool: spool.mjs count failed in the gateway" >&2
    return 1
  }
  oldest="$(jq -er 'select(.schema == "intake-spool-count.v1"
      and (.pending | type == "number" and . >= 0 and . == floor)
      and (.oldest_epoch == null
        or (.oldest_epoch | type == "number" and . > 0 and . == floor)))
    | .oldest_epoch // ""' <<< "$count")" || {
    echo "lifekit-gauges: intake-spool: not an intake spool count: $count" >&2
    return 1
  }
  tmp="$(mktemp "$OUT_DIR/.lifekit_intake_spool.XXXXXX")"
  trap 'rm -f "$tmp"' EXIT
  {
    echo "# HELP lifekit_intake_spool_oldest_timestamp_seconds When the oldest hand-off waiting in the intake door's spool was spooled."
    echo "# TYPE lifekit_intake_spool_oldest_timestamp_seconds gauge"
    if [[ -n "$oldest" ]]; then echo "lifekit_intake_spool_oldest_timestamp_seconds $oldest"; fi
  } > "$tmp"
  publish "$tmp" lifekit_intake_spool
}

# --- openclaw-audit: OpenClaw's own audits, run in the production gateway ----
# `security audit --deep` exits 0 whatever it finds and the deploy's secrets
# audit only runs on a deploy, so a critical finding or a new plaintext secret
# that appears between deploys went unseen (2026-12-21: 4 critical findings,
# nothing noticed). Run both audits hourly and publish what
# scripts/openclaw-audit-gauge.py reads from them (series in its docstring); the
# openclaw-audit-critical and openclaw-audit-plaintext alerts read them
# (docs/runbook.md "OpenClaw audit gauge"). The script is read from the checkout,
# so a change to its list of accepted secrets findings needs no reinstall.
#
# An audit that cannot be read (no running gateway, docker or a CLI failing, an
# answer that is no report) fails the section and keeps the previous file: audits
# that did not run are never written as clean.
section_openclaw_audit() {
  local docker="${DOCKER:-docker}" gateway gauge
  local lib
  lib="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/openclaw-gateway.sh"
  [[ -r "$lib" ]] || lib=/usr/local/lib/lifekit/openclaw-gateway.sh
  # shellcheck source=scripts/lib/openclaw-gateway.sh
  source "$lib"
  # `work` and `tmp` are globals: the EXIT trap runs after this function returned.
  gauge="${OPENCLAW_AUDIT_GAUGE:-/srv/lifekit-stack/scripts/openclaw-audit-gauge.py}"
  gateway="$(openclaw_gateway_id)" || return 1
  [[ -n "$gateway" ]] || {
    echo "lifekit-gauges: openclaw-audit: no running openclaw-gateway container" >&2
    return 1
  }
  work="$(mktemp -d)"
  tmp="$(mktemp "$OUT_DIR/.lifekit_openclaw_audit.XXXXXX")"
  trap 'rm -rf "$work" "$tmp"' EXIT
  timeout 120 "$docker" exec "$gateway" openclaw security audit --deep --json > "$work/security.json" 2> /dev/null || {
    echo "lifekit-gauges: openclaw-audit: security audit failed in the gateway" >&2
    return 1
  }
  timeout 120 "$docker" exec "$gateway" openclaw secrets audit --allow-exec --json > "$work/secrets.json" 2> /dev/null || {
    echo "lifekit-gauges: openclaw-audit: secrets audit failed in the gateway" >&2
    return 1
  }
  python3 "$gauge" "$work/security.json" "$work/secrets.json" > "$tmp" || {
    echo "lifekit-gauges: openclaw-audit: no audit report to read" >&2
    return 1
  }
  publish "$tmp" lifekit_openclaw_audit
}

# --- disk-owner: where the disk went, and each budget group's share --------
# Reads every home folder, /srv, /tmp and `docker system df -v`, which takes
# minutes at idle I/O priority, so it has its own daily root timer
# (lifekit-disk-owner.timer; root because the home folders and /srv/openclaw
# are not readable by the admin account) and a full run skips it. The reader is
# the root-owned copy install-host-gauges.sh makes next to the project list
# (docs/resource-budget.md "Disk budgets"). A failed read keeps yesterday's file.
section_disk_owner() {
  local gauge="${DISK_OWNER_GAUGE:-/usr/local/lib/lifekit/disk-by-owner.py}"
  tmp="$(mktemp "$OUT_DIR/.disk_owner.XXXXXX")"
  trap 'rm -f "$tmp"' EXIT
  python3 "$gauge" > "$tmp" || {
    echo "lifekit-gauges: disk-owner: the disk reading failed" >&2
    return 1
  }
  publish "$tmp" disk_owner
}

# --- app-door: whether the Infinitary app's local door answers -----------------
# Every hand-off from the box to the Infinitary Inbox goes through the running
# app's local door with the person's own `infinitary-axi`: Kit's relay and
# every sender behind it (the intake door, the expiry, host-step and scout
# timers) and the unrouted check's receipts read. The app can keep running
# while its door stops answering (its main thread pinned, docs/runbook.md
# "Infinitary door"); the hand-offs then spool and retry, and nothing paged
# before intake-spool-stuck, 6 hours later. Each run asks the door one read
# that changes nothing - a receipts page past the end of the Inbox - within Kit's
# relay's own 15 seconds (AXI_TIMEOUT in scripts/kit-relay/kit-relay: an answer
# slower than that is one the relay never gets), and writes:
#
#   lifekit_app_door_answer_seconds  how long the read waited: until the app
#       answered, or until it gave up when no answer came
#   lifekit_app_door_unanswered_since_timestamp_seconds  when the first read of
#       the current run of unanswered reads went out; absent while the door answers
#
# Any answer from the app counts, a refusal included (with its Inbox switched
# off it answers `code: REFUSED`, exit 1). NO_CHANNEL - the app closed, or the
# launcher's curl getting no answer - and the limit passing do not. A shell the
# app starts for its own agents carries INFINITARY_AXI_KEY, which the launcher
# refuses before it reads the door, so a run from one fails the section rather
# than read that refusal as an answer.
section_app_door() {
  local axi="${INFINITARY_AXI:-/usr/bin/infinitary-axi}" limit="${APP_DOOR_TIMEOUT:-15}"
  local since="" reason="" started ended out rc=0
  [[ -z "${INFINITARY_AXI_KEY:-}" ]] || {
    echo "lifekit-gauges: app-door: a shell the Infinitary app started cannot read its door (infinitary-axi is the person's own)" >&2
    return 1
  }
  [[ -x "$axi" ]] || {
    echo "lifekit-gauges: app-door: no infinitary-axi at $axi" >&2
    return 1
  }
  if [[ -r "$OUT_DIR/lifekit_app_door.prom" ]]; then
    since="$(awk '$1 == "lifekit_app_door_unanswered_since_timestamp_seconds" {print $2}' \
      "$OUT_DIR/lifekit_app_door.prom")"
  fi
  started="$(date +%s%N)"
  out="$(timeout -k 5 "$limit" "$axi" receipts --after 2147483647 --json 2>&1)" || rc=$?
  ended="$(date +%s%N)"
  # timeout answers 124 when the limit passed and 137 when -k had to kill it.
  if ((rc == 124 || rc == 137)); then
    reason="no answer within ${limit}s"
  elif grep -qx 'code: NO_CHANNEL' <<< "$out"; then
    reason="$(head -n 1 <<< "$out")"
  fi
  if [[ -n "$reason" ]]; then
    since="${since:-$((started / 1000000000))}"
    echo "lifekit-gauges: app-door: the door did not answer: $reason" >&2
  else
    since=""
  fi
  tmp="$(mktemp "$OUT_DIR/.lifekit_app_door.XXXXXX")"
  trap 'rm -f "$tmp"' EXIT
  {
    echo "# HELP lifekit_app_door_answer_seconds How long the last read of the Infinitary app's local door waited for its answer, or until it gave up."
    echo "# TYPE lifekit_app_door_answer_seconds gauge"
    awk -v ns="$((ended - started))" 'BEGIN {printf "lifekit_app_door_answer_seconds %.3f\n", ns / 1e9}'
    echo "# HELP lifekit_app_door_unanswered_since_timestamp_seconds When the first of the door reads that have gone unanswered in a row went out."
    echo "# TYPE lifekit_app_door_unanswered_since_timestamp_seconds gauge"
    if [[ -n "$since" ]]; then echo "lifekit_app_door_unanswered_since_timestamp_seconds $since"; fi
  } > "$tmp"
  publish "$tmp" lifekit_app_door
}

# One quota-axi reading serves both quota sections of a run, so the hourly
# inference read happens once, just before the first of them: up to two minutes
# that would otherwise delay app-door's read and stretch the gap between door
# reads past the five minutes its alert allows for. A failed read leaves both
# sections without a report: each fails and keeps its previous file.
QUOTA_REPORT=""
QUOTA_READ=""
quota_report_once() {
  [[ -z "$QUOTA_READ" ]] || return 0
  QUOTA_READ=1
  QUOTA_REPORT="$(mktemp)"
  trap 'rm -f "$QUOTA_REPORT"' EXIT
  quota_read "$QUOTA_REPORT" || {
    echo "lifekit-gauges: quota: quota-axi reading failed" >&2
    rm -f "$QUOTA_REPORT"
    QUOTA_REPORT=""
  }
}
export QUOTA_REPORT

failed=()
for s in "${SECTIONS[@]}"; do
  selected "$s" || continue
  [[ "$s" != quota && "$s" != quota-share ]] || quota_report_once
  # Each section in its own subshell with errexit on: its traps, exits and
  # failures stay its own, and the next section still runs.
  set +e
  (
    set -e
    "section_${s//-/_}"
  )
  rc=$?
  set -e
  ((rc == 0)) || failed+=("$s (exit $rc)")
done
if ((${#failed[@]})); then
  printf 'lifekit-gauges: section failed: %s\n' "${failed[@]}" >&2
  exit 1
fi
