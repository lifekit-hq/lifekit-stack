# Data contract: finance

Store names and paths are rows of the vault's Data flow table (`system/system-map.md`
`## Data flow`); a store without a row is a provisional row in
`scripts/lint/data-flow-allowlist.yaml` until the vault has it. `scripts/lint/actor-contracts.py`
checks this file (docs/runbook.md, "Actor data contracts"). Writer is the script that does the
write; empty means the agent writes with its own tools.
Ledger's session notes stay in its own workspace (issue 801): the vault bind that put them
in `/srv/memory/agents/finance/memory` is gone.

## finance

### Reads

| Store | Path | Format |
| --- | --- | --- |
| vault | `/srv/memory` | md |
| finance-agent | `openclaw agents/finance/state` | md, jsonl |
| agent-notes | `/srv/openclaw/config/agents/finance/workspace/memory` | md |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| finance-agent | `openclaw agents/finance/state` | md, jsonl | |
| agent-notes | `/srv/openclaw/config/agents/finance/workspace/memory` | md | |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
