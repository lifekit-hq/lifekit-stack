# Data contract: study-panel

Store names and paths are rows of the vault's Data flow table (`system/system-map.md`
`## Data flow`); a store without a row is a provisional row in
`scripts/lint/data-flow-allowlist.yaml` until the vault has it. `scripts/lint/actor-contracts.py`
checks this file (docs/runbook.md, "Actor data contracts"). Writer is the script that does the
write; empty means the agent writes with its own tools.
The study panel reads and writes nothing: agent.json denies every file tool.

## study-panel

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
| learning-record | `/srv/memory/domains/learning.md` |
