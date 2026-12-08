# Data contract: vault-door

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-vault-door-bridge.service

Skips while the vault's `.model-pass` marker is fresh.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| vault | `/srv/memory` | md |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| vault | `/srv/memory/inbox.md` | md | vault_door.py (forwarded markers) |
| fm-inbox | `<home>/state/inbox/*.note` | note files | fm-inbox.sh note |

### Never touches

| Store | Path |
| --- | --- |
| learning-record | `/srv/memory/domains/learning/learning.md` |
