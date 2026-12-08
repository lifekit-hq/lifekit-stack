# Data contract: reader

Store names and paths are rows of the vault's Data flow table (`system/system-map.md`
`## Data flow`); a store without a row is a provisional row in
`scripts/lint/data-flow-allowlist.yaml` until the vault has it. `scripts/lint/actor-contracts.py`
checks this file (docs/runbook.md, "Actor data contracts"). Writer is the script that does the
write; empty means the agent writes with its own tools.
Reader holds no file tool (agent.json denies group:fs); its one write is `door.py`, run by exec.

## reader

### Reads

| Store | Path | Format |
| --- | --- | --- |
| doc-door | `/var/lib/lifekit/doc-door` | files |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| doc-door | `/var/lib/lifekit/doc-door` | files | skills/doc-door/door.py |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
