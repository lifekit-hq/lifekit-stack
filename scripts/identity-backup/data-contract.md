# Data contract: identity-backup

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-identity-backup.service

Dumps the identity postgres (`app-dbs`) with `pg_dumpall` over `docker exec`.

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| identity-backups | `/srv/openclaw/backups/identity` | sql.gz | lifekit-identity-backup.sh (keeps 14) |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
