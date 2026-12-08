# Data contract: media-prune

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## media-prune.service

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| openclaw-media | `/srv/openclaw/config/media/inbound` | files | media-prune.sh (deletes files older than 7 days) |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
