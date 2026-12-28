# Data contract: openclaw-auth

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-claude-auth-expiry.service

Runs `claude auth status` and `openclaw models status` in the gateway over `docker exec`, and
`grant_refresh.py` in the gateway and the two Google Workspace connectors, which reads each
container's own stored grant and asks Google's token endpoint whether it refreshes. It writes
nothing there, and only a one-word verdict comes back.

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| gauges | `/var/lib/node_exporter/textfile` | prom text | lifekit-claude-auth-expiry.sh (claude_auth_expiry.prom; the sandbox grants the directory) |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |

## lifekit-openclaw-spend-guard.service

Its auth-mode switch patches the gateway's config with `openclaw config patch` and
`openclaw secrets apply` inside the gateway (docker), not by a host write.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| openclaw-spend | `/var/lib/lifekit-openclaw-spend` | json, jsonl |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| gauges | `/var/lib/node_exporter/textfile/openclaw_api_spend.prom` | prom text | lifekit-openclaw-spend-guard.sh |
| openclaw-spend | `/var/lib/lifekit-openclaw-spend/{ledger.jsonl,fallback.json,backoff.json,verify-mode.json,last-mode.json}` | jsonl, json | lifekit-openclaw-spend-guard.sh |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
