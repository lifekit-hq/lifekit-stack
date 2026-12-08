# Data contract: rotate

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## memory-rotate.service

Rotates by logrotate (copytruncate) and `rotate-state.py`; reads the agents' session logs for
the footprint report.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| openclaw-runtime | `/srv/openclaw/config/agents/*/sessions` | jsonl |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| rotation-log | `/var/lib/lifekit/rotation/run-log.jsonl` | jsonl | memory-rotate.sh |
| rotation-log | `/var/lib/lifekit/rotation` | txt | logrotate (state), memory-rotate.sh (heartbeat) |
| morning-brief-inbox | `/var/lib/lifekit/morning-brief` | md | rotate-state.py |
| openclaw-runtime | `/srv/openclaw/config/agents/*/sessions` | jsonl | rotate-state.py (gzips or deletes old trajectories) |
| agent-scout-log | `/srv/openclaw/config/agents/*/workspace/scout` | jsonl | logrotate (copytruncate) |
| vault | `/srv/memory/system/scout_log.jsonl` | jsonl | logrotate (copytruncate) |

### Never touches

| Store | Path |
| --- | --- |
| learning-record | `/srv/memory/domains/learning/learning.md` |
