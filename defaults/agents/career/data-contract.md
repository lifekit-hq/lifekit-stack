# Data contract: career

Store names and paths are rows of the vault's Data flow table (`system/system-map.md`
`## Data flow`); a store without a row is a provisional row in
`scripts/lint/data-flow-allowlist.yaml` until the vault has it. `scripts/lint/actor-contracts.py`
checks this file (docs/runbook.md, "Actor data contracts"). Writer is the script that does the
write; empty means the agent writes with its own tools.

## career

### Reads

| Store | Path | Format |
| --- | --- | --- |
| vault | `/srv/memory` | md |
| agent-notes | `/srv/openclaw/config/agents/career/workspace/memory` | md |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| agent-notes | `/srv/openclaw/config/agents/career/workspace/memory` | md | |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
