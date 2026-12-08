# Data contract: reader

Store names and paths are rows of the vault's Data flow table (`system/system-map.md`
`## Data flow`); a store without a row is a provisional row in
`scripts/lint/data-flow-allowlist.yaml` until the vault has it. `scripts/lint/actor-contracts.py`
checks this file (docs/runbook.md, "Actor data contracts"). Writer is the script that does the
write; empty means the agent writes with its own tools.
Reader holds no file tool (agent.json denies group:fs); its one write is `door.py`, run by exec.
`door.py` also appends one line per report to the vault's root `log.md` (through the vault's
`bin/log.sh`, which commits it to the vault git); the gateway mounts the vault read-only, so that
write is pending: blocked, kept `logged: false`, until issue 917. That log line is the one
exception to the Never touches row below; the rest of the vault stays never touched.

## reader

### Reads

| Store | Path | Format |
| --- | --- | --- |
| doc-door | `/var/lib/lifekit/doc-door` | files |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| doc-door | `/var/lib/lifekit/doc-door` | files | skills/doc-door/door.py |

### Pending writes

| Store | Path | Format | Writer | Reason |
| --- | --- | --- | --- | --- |
| vault | `/srv/memory/log.md` | md | vault bin/log.sh (skills/doc-door/door.py flush_logs; appends the line and commits it to the vault git) | blocked: the gateway mounts the vault read-only; issue 917 routes vault log lines through a host writer. door.py keeps the record `logged: false` and retries each scan |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
