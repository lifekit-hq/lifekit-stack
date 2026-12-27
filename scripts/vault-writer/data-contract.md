# Data contract: vault-writer

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.
The gateway mounts the vault read-only; this unit is its writer for doc-door's log lines (issue 917).

## lifekit-vault-log-flush.service

Runs `door.py log-flush` from the deploy checkout: door.py stays the one reader and writer of its
state. Its sandbox makes the learning record's
directory read-only (`ReadOnlyPaths=`), so the vault write cannot reach it (issue 959).

### Reads

| Store | Path | Format |
| --- | --- | --- |
| doc-door | `/var/lib/lifekit/doc-door` | files |
| vault | `/srv/memory` | md |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| vault | `/srv/memory` | md | vault bin/log.sh (skills/doc-door/door.py log-flush; appends the line to log.md and commits it to the vault git) |
| doc-door | `/var/lib/lifekit/doc-door` | files | skills/doc-door/door.py |

### Never touches

| Store | Path |
| --- | --- |
| learning-record | `/srv/memory/domains/learning/learning.md` |
| intake | `/var/lib/lifekit/intake` |
