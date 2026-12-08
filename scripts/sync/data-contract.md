# Data contract: sync

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## memory-sync.service

The vault's git writer: commits, rebases and pushes it to GitHub, and keeps its
`.sync-failed` and `.lint-failed` markers.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| vault | `/srv/memory` | md |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| vault | `/srv/memory` | md | memory-sync.sh (git) |

### Never touches

| Store | Path |
| --- | --- |
| openclaw-runtime | `/srv/openclaw/config/state` |

## openclaw-config-sync.service

Reads the gateway's live config (`/srv/openclaw/config/openclaw.json`) and the agents' workspace
persona files (no Data flow row) and mirrors them to the private config repo (network).

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| openclaw-config-mirror | `/srv/openclaw-config` | md, json | openclaw-config-sync.sh (git) |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
