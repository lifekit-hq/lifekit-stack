# Data contract: quota-gauge

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## claude-quota-gauge.service

Asks the provider through quota-axi; no host store read.

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| gauges | `/var/lib/node_exporter/textfile/claude_quota.prom` | prom text | claude-quota-gauge.sh |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |

## claude-quota-share-gauge.service

Also reads the Claude Code session logs (`~/.claude/projects`, the gateway's through
`docker exec`; no Data flow row), Prometheus and quota-axi.

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| gauges | `/var/lib/node_exporter/textfile/claude_quota_share.prom` | prom text | claude-quota-share-gauge.sh |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
