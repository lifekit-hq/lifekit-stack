# Resource budget - memory and disk per service group

The box has 15.6 GiB of RAM, 8 GiB of swap (the live `/swapfile`; `scripts/bootstrap-vps.sh`
creates 4 GiB on a fresh host, and the file was grown since) and one 503 GB disk. Every
service group has a written memory budget and a disk budget, so "the box is slow" and "the
disk is filling" each have an owner to look at. A group that stays over its memory budget
for 2 hours, or a group that stays over its disk budget for a day, sends the owner one
message (see Alerts). The memory budgets sum to **12.75 GiB**; the other **2.85 GiB** of the 15.6
GiB is the crew's: crew sessions and crew containers have no budget and never alert. Swap
is the margin behind all of it. The groups do not peak together, and the budgets are
sized for each group's own busiest hours, not for one moment.

The deployed projects are listed once, in `scripts/lib/deployed-projects.json`. The memory
groups of the recording rule, the long-running-container-stopped alert, the disk gauge
and the crew limits all read that file. A project is added there and in the tables
below, and nowhere else (see "Changing a budget").

## What a budget is

A **memory budget** is the group's busiest 2 hours in the 30 days to 2026-12-24 (the
2-hour average of resident memory, excluding reclaimable page cache) plus about 15%,
rounded up to 0.25 GiB. OpenClaw keeps its earlier 3.5 GiB. The Box dashboard's "Memory by
group vs budget" panel
(`compose/observability/grafana/provisioning/dashboards/lifekit/box.json`) draws each
budgeted group's 30-minute average of `lifekit:group_memory_bytes` against its budget and
turns the bar red above it. The average is over the minutes the group had a running
member: a group with none has no series.

- Container groups read `docker_container_memory_usage_bytes` from
  `compose/container-exporter`, which is usage minus `inactive_file` - the number
  `docker stats` shows, without reclaimable cache. Only containers compose created as a
  service count, the exporter's `oneoff="false"`: a `docker compose run` container
  (`oneoff="true"`) and a `docker run` of an image compose built (`oneoff` empty, though it
  inherits the image's project and service labels) belong to crew containers.
- Every container series carries an `image` label (the container's configured image),
  and `docker_container_memory_swap_bytes` gives each running container's swapped-out
  bytes, so an uncapped transient container traces to an owner.
- `docker_container_cpu_seconds_total` is each container's CPU time; its rate is the
  cores it uses (Box dashboard, "CPU by container").
- **Swap is margin, not budget.** Nothing is allotted swap. It is what absorbs a
  breach, so a full swap means the margin is gone; it has its own alert (below).
- A budget is not a cap. Caps are a separate, per-service decision (compose
  `mem_limit`, `docker run --memory`); the crew's sessions and containers and the
  runners and the OS are never capped by a budget, because a cap would kill work in progress.
- A budget is not a protection either. One service has a protection: the OpenClaw gateway
  reserves 3 GiB (compose `deploy.resources.reservations.memory`, its cgroup `memory.low`), so
  under memory pressure the kernel reclaims other groups' memory, the crew's included, before
  the gateway's first 3 GiB (docs/runbook.md "Gateway memory protection", issue 899).

A **disk budget** is the most a group's own files and volumes may hold (see "Disk budgets").

## The budgets

The measured column is the busiest 2 hours (2-hour average) in the 30 days to 2026-12-24, read from
`lifekit:group_memory_bytes`, or from the group's container series where the group has
no history under that name (wger, learn-mcp and reminder-bot).

| Group | Budget (GiB) | Contains | Basis |
| --- | --- | --- | --- |
| openclaw | 3.5 | `openclaw-gateway`, `openclaw-browser`, `searxng`, `google-workspace-mcp` and `google-workspace-mcp-fleet` (compose project `openclaw`), live containers only | Kept at 3.5 by decision. The busiest 2 hours of the 30 days read 4.5 GiB, but that figure counts one-off gateway runs, which no longer count; the group has not yet been measured without them, and the next window does that |
| platform | 1.75 | prometheus, loki, grafana, tempo, otel-collector, node-exporter, container-exporter, notify-relay (compose project `compose`) | busiest 2 hours 1.35 GiB, plus 15% = 1.55, rounded up |
| finance-sentry | 1.5 | api, postgres, mcp, gateway, frontend (compose project `finance-sentry`) | busiest 2 hours 1.22 GiB, plus 15% = 1.40, rounded up |
| identity and edge | 0.5 | logto, postgres (compose project `identity`); traefik and oauth2-proxy (compose project `edge`) | busiest 2 hours 0.29 GiB for the two projects (0.21 + 0.08, so an upper bound), plus 15% = 0.33, rounded up |
| wger | 0.5 | web, nginx, db, cache, powersync (compose project `wger`) | new group; busiest 2 hours 0.37 GiB, plus 15% = 0.42, rounded up |
| basket | 0.25 | the app and its Postgres (compose project `basket`) | busiest 2 hours 0.22 GiB; the plus-15% rule gives 0.26, which rounds up to 0.5, and the budget is 0.25 as set by the plan |
| backstage | 0.25 | the Backstage service and its database (compose project `backstage`) | busiest 2 hours 0.14 GiB, plus 15% = 0.16, rounded up |
| lifekit-dashboard | 0.25 | the dashboard service (compose project `dashboard`) | busiest 2 hours 0.12 GiB, plus 15% = 0.13, rounded up |
| learn-mcp and reminder-bot | 0.25 | learn-mcp (compose project `learn-mcp`) and reminder-bot (compose project `reminder-bot`) | new group; busiest 2 hours 0.09 GiB (0.05 + 0.04, an upper bound), plus 15% = 0.10, rounded up |
| memory-mcp | 0.25 | memory-mcp (compose project `memory-mcp`) | new group, not yet measured: no container has run on the box, so the budget is the service's own 256 MiB memory limit (`compose/memory-mcp/docker-compose.yml`), 0.25 GiB; re-measure after its first 30 days |
| bugsink | 0.5 | `bugsink` (384 MiB limit) and `error-door` (128 MiB limit), the error tracker and its door (compose project `bugsink`); SQLite on `/srv/bugsink` | new group; a local run with the image's four gunicorn workers held Bugsink at 329 MiB and the door at 19 MiB after a handful of events, so the budget is the two services' own memory limits, 512 MiB, taken from the crew's share (3.35 to 2.85 GiB); re-measure after its first 30 days |
| OS and daemons | 1.5 | dockerd, containerd, shims, tailscaled, journald (the `os` host gauge counts only these four units; cron and the other system services, about 80 MiB, are in no group; what a finished cron job or a closed login leaves running has its own gauge and alert, docs/runbook.md "Leftover host processes") | busiest 2 hours 1.29 GiB, plus 15% = 1.48, rounded up |
| CI runners | 1.75 | the CI runner services and their jobs (`actions.runner.*.service`) | busiest 2 hours 1.52 GiB, plus 15% = 1.75, rounded up |
| **Sum** | **12.75** | | |
| crew sessions | none | the crew's login slice (`user-1001.slice`): agent sessions, their browser helpers, tools | holds what the budgets leave of the 15.6 GiB; never alerts. Busiest 2 hours 4.4 GiB |
| crew containers | none | every container no group above claims: `openclaw-cli` and gateway one-off runs, `docker run`s of a service's image such as scratch gateways, rehearsals, CI and worker validation containers, test compose projects, any orphan | holds the rest; never alerts, but runs below the services under the crew limits (below). Busiest 2 hours 2.5 GiB, with one worker container reaching 3164 MiB for a moment |

Membership is by compose project (and, for openclaw, service) from the deployed-project
list, so a container in no listed project is a crew container until its project is
added there.

### Crew limits

Crew containers have no budget, but they do not compete with the services at equal weight.
The `lifekit-crew-limits` service runs `docker update` on every container that starts and
is not a service. A service is a container compose created as a service
(`com.docker.compose.oneoff=False`) of a project in the deployed-project list or named by
`name:` in a `compose/*/docker-compose.yml` of the checkout (so a project deployed before the
list names it is never limited). So a `docker compose run` one-off and a `docker run` of a
service's image, which carries the image's project label but no oneoff label, are crew: CPU
weight 20 (the gateway has 532, other services 100), at most 4 processors, 3 GiB of memory
and 1 GiB of swap. A lower limit the container already sets is kept. Why a service and how
to install, check and undo it: docs/runbook.md "Crew container limits".

## Disk budgets

A group's disk is the named Docker volumes its containers mount plus the `/srv` folders
the project list gives it. Images and the build cache are shared and counted under their
own owners, not under a group. Prometheus is held under the platform budget by its own
size retention (`--storage.tsdb.retention.size=8GB`).

| Group | Budget (GiB) | Contains | Basis |
| --- | --- | --- | --- |
| openclaw | 25 | volumes of the `openclaw` project, `/srv/openclaw`, `/srv/openclaw-config`, `/srv/google-workspace-mcp`, `/srv/google-workspace-mcp-fleet` | set by the plan |
| platform | 10 | volumes of the `compose` project, Prometheus's 8 GB size retention included | set by the plan |
| finance-sentry | 6 | volumes of the `finance-sentry` project, `/srv/finance-sentry` | set by the plan |
| wger | 4 | volumes of the `wger` project | set by the plan |
| identity and edge | 3 | volumes of the `identity` and `edge` projects | set by the plan |
| lifekit-dashboard | 2 | volumes of the `dashboard` project, `/srv/dashboard` | each other service gets 2 |
| backstage | 2 | volumes of the `backstage` project | each other service gets 2 |
| basket | 2 | volumes of the `basket` project | each other service gets 2 |
| learn-mcp | 2 | volumes of the `learn-mcp` project | each other service gets 2 |
| reminder-bot | 2 | volumes of the `reminder-bot` project | each other service gets 2 |
| bugsink | 2 | `/srv/bugsink`: Bugsink's SQLite database and the door's spool (the project has no named volume) | each other service gets 2 |
| memory-mcp | 2 | volumes of the `memory-mcp` project (it has none; its vault and relay key are read-only bind mounts owned elsewhere, so they are not counted) | each other service gets 2 |

**The disk gauge.** `scripts/host-gauge/disk-by-owner.py`, section `disk-owner` of
`lifekit-gauges.sh`, runs once a day from `lifekit-disk-owner.timer` as root with idle I/O
priority (the unit and `ionice -c3`), because it reads every home folder, `/srv`, `/tmp`
and `docker system df -v`. Root, because the home folders and `/srv/openclaw` are not
readable by the admin account. It writes `disk_owner.prom`:

| Series | Meaning |
| --- | --- |
| `disk_owner_bytes{owner}` | where the disk went: `docker-build-cache`, `docker-images`, `docker-volumes`, `home:<account>` for each folder in `/home`, `srv`, `tmp` |
| `disk_group_bytes{group}` | what each disk group above holds, compared with its budget by the alert |

A volume belongs to the compose project of the containers that mount it, not to the
project label on the volume itself: platform's volumes were created by an older project
and carry its label. A volume no container mounts is in `docker-volumes` only.

## Alerts

Grafana rules in `compose/observability/grafana/provisioning/alerting/rules.yml`, group
`memory-budget` (the memory and disk rules both live there), delivered through the existing
contact point in the one message format ([`message-format.md`](./message-format.md) "The
Grafana exemption").

Per-group budget alerts were retired on 2026-10-01 (`project-memory-over-budget`,
`host-group-over-budget`, `burst-pool-over-budget`): they fired three times in one evening
on legitimate work (parallel agent sessions, an image rebuild). The rules below are not
those: they wait 2 hours and a day, leave out the crew, and tell the owner once.

| Rule | Fires when | Severity |
| --- | --- | --- |
| a group is over its memory budget | a budgeted group's 30-minute average memory stays above its budget for 2 hours; crew sessions and crew containers have no budget and never match | warning, sent once |
| a project is over its disk budget | a group's disk use stays above its disk budget for a day (the gauge is daily, so its lowest reading in 24 hours is above) | warning, sent once |
| the disk will fill within 14 days | the root filesystem's free space, extrapolated from the past week's trend, reaches zero within 14 days, for 6 hours; the existing *root filesystem is low on free space* rule keeps the 85%-used line | warning |
| host memory is under pressure | available RAM is under 2 GiB, or swap-in is over 1000 pages/s (15-minute rate), for 15 minutes; the message lists the top three groups by resident memory | warning |
| a container is near its memory cap | a container with a real cap uses over 90% of it, for 10 minutes; containers with no cap are skipped (their reported limit is the whole box) | warning |
| host swap is over 75% used | swap used above 75% of swap total, for 15 minutes, with or without RAM pressure | warning |

**Once.** The notification policy sends a still-firing critical alert again every 4 hours.
The two budget rules carry `notify: once`, which routes them to the same contact point with
a repeat interval of a year, so the owner hears when the breach starts and when it
resolves, and not in between. Both rules read a budget from the recording rules
`lifekit:group_memory_budget_bytes` and `lifekit:group_disk_budget_bytes`, which
`scripts/render-budget-rules.py` writes from the tables above, so the doc is the one place
a budget is typed.

**The 14-day line.** `predict_linear(node_filesystem_avail_bytes{mountpoint="/"}[7d], 14 * 86400) < 0`.
The 85% alert says the disk is full now; this one says when it will be, which is the
warning the 2026-12 growth of 53 GiB in 11 days would have given a week early.

**Why 2 GiB.** Over the 7 days to 2026-10-01 available RAM averaged 7.1 GiB (5th
percentile 5.0 GiB, minimum 0.89 GiB). It was under 1.5 GiB for 35 minutes of that week and
under 2 GiB for 155 minutes. The critical *host RAM available is critically low* rule
already fires under 10% (about 1.56 GiB) after 5 minutes, so a 1.5 GiB threshold would add
nothing; 2 GiB is its earlier sibling that leaves time to act. The swap-in half
catches the slowdown without a RAM shortage showing first (the box swapped in about 68
pages/s at the time of writing, no history yet; 1000 pages/s is about 4 MiB/s held for
15 minutes). The rate window is 15 minutes because the counter is rewritten only every
5 minutes: a shorter window can contain no new value and read as zero, and a 10-minute
window holds only one write if a write drifts by a single scrape. Tune both after a
week of `host_vmstat_pswpin_pages_total`.

**The top three in the message.** The Prometheus recording rule
`lifekit:group_memory_bytes` (`compose/observability/prometheus/rules.yml`) holds one
series per group above - the container groups, crew containers and the host groups - and
the alert ranks it, so the diagnosis is in the alert itself. A group missing from it is
a group with no running member (crew containers is absent while empty).

The existing *host swap and RAM are both under pressure* and *a container was OOM-killed*
rules are unchanged.

**Host groups.** Crew sessions, runners and the OS are not containers, so
the host-group section of `scripts/host-gauge/lifekit-gauges.sh` (a systemd timer, every
5 minutes, installed by `bootstrap-vps.sh`) reads their cgroup v2 memory and writes
`host_group_memory_bytes{group}` for the textfile collector (the per-group swap series
had no reader and was dropped in issue 839). RAM is `memory.current` minus `inactive_file`, the same
"resident, no reclaimable cache" definition as the container groups. The same script
writes `host_vmstat_pswpin_pages_total` (from `/proc/vmstat`; node-exporter's vmstat
collector is off), the swap-in signal above. The groups are:

| `group` | cgroups read |
| --- | --- |
| `operator` (shown as crew sessions) | `user.slice/user-1001.slice` |
| `runners` | `system.slice/actions.runner.*.service` |
| `os` | `system.slice/{docker,containerd,tailscaled,systemd-journald}.service` (never all of `system.slice`: docker's container scopes live there; cron, sshd and the other system services are therefore not counted) |

Per-group swap is margin, not budget, so it is not written: the host-wide
*host swap is over 75% used* rule covers it.

## Changing a budget

A budget is a table row above. `scripts/render-budget-rules.py` reads the tables and the
project list and writes the recording rules `lifekit:group_memory_bytes`,
`lifekit:group_memory_budget_bytes` and `lifekit:group_disk_budget_bytes`
(`compose/observability/prometheus/rules.yml`, generated, never hand-edited). The Box
dashboard's "Memory by group vs budget" panel repeats each memory budget as that group's red
threshold (an override by series name, in bytes: GiB x 1024^3, rounded). So moving a budget
is the row, the threshold and `python3 scripts/render-budget-rules.py`. A budget moves
because measured use moved: check the busiest 2 hours first. A merge to `main` reloads the
Prometheus and Grafana rules on deploy; nothing is recreated.

A **new project**, or a change to a group's members:

1. its entry in `scripts/lib/deployed-projects.json` (compose project, memory group,
   disk group, its `/srv` folders), which also puts it in the long-running-container-stopped
   alert and the crew limits;
2. the group's row in the memory table, in the disk table, and the `Sum` row and the figures
   in the opening paragraph;
3. the group's threshold override on the Box dashboard's memory panel;
4. `python3 scripts/render-budget-rules.py`;
5. the compose-project list in [`runbook.md`](./runbook.md) "Production test for
   containers", which decides what an alert remedy may do to those containers.

`scripts/tests/test_resource_budget.py`, `scripts/tests/test_deployed_projects.py` and
`scripts/tests/test_alert_rules.py` fail when 1-4 disagree, the `Sum` row and the opening
paragraph's figures included, and when the generated rules are stale or the runbook list lacks a
project. They cannot judge whether a budget is right.
