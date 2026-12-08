# Data contract: intake-to-vault

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-intake-to-vault.service

Skips while the vault's `.model-pass` marker is under an hour old.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| intake | `/var/lib/lifekit/intake` | md |
| vault | `/srv/memory` | md |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| vault | `/srv/memory` | md | intake_to_vault.py (sources/, index.md, log.md through bin/log.sh, which commits) |

### Never touches

| Store | Path |
| --- | --- |
| intake | `/var/lib/lifekit/intake` |
| learning-record | `/srv/memory/domains/learning/learning.md` |
