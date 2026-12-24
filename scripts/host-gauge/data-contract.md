# Data contract: host-gauge

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-gauges.service

Reads /sys/fs/cgroup, /proc, `df /tmp` and systemctl; the install stamps under
`/var/lib/lifekit/installed` and the repo checkout's `origin/main` (no Data flow row); the
Claude Code session logs (`~/.claude/projects`, the gateway's through `docker exec`; no Data
flow row); the gateway's setup token through `docker exec` (the SOPS resolver, SCR-225; held in
memory for one quota-axi call, never written); the intake door's spool count through `docker exec` (`spool.mjs count` in the
gateway); OpenClaw's two audit reports through `docker exec` (`security audit --deep` and
`secrets audit` in the gateway; no Data flow row); the provider through quota-axi (which keeps its own response cache, a cache and not
a store) and GitHub over `gh`.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| fleet-view | `/var/lib/lifekit-fleet/unrouted/unrouted.json` | fleet-status-page.v1 |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| gauges | `/var/lib/node_exporter/textfile` | prom text | lifekit-gauges.sh (host_group, tmp_usage, host_unit, lifekit_installed, claude_quota, claude_quota_share, weekly_release, lifekit_unrouted, lifekit_intake_spool and lifekit_openclaw_audit .prom) |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |

## lifekit-disk-owner.service

Reads the Docker API through `docker system df` and `docker inspect` (not a store), and the
sizes of the home folders, `/srv` and `/tmp` through `du` (file sizes only, never contents; no
Data flow row). Runs as root at idle I/O priority because the home folders and `/srv/openclaw`
are unreadable to the admin account.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| deployed projects | `/usr/local/lib/lifekit/deployed-projects.json` | json (root-owned copy of the repo's project list) |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| gauges | `/var/lib/node_exporter/textfile` | prom text | lifekit-gauges.sh (disk_owner .prom) |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
