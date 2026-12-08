# Data contract: offbox-backup

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-offbox-backup.service

Streams an age-encrypted set to R2 (network); its SQLite copies sit in a private /tmp. Dumps
the backstage, basket and wger databases (`app-dbs`, `wger`) over `docker exec`. No host
store written.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| identity-backups | `/srv/openclaw/backups/identity` | sql.gz |
| openclaw-runtime | `/srv/openclaw/config/state` | sqlite, jsonl |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |

## lifekit-offbox-verify.service

Restores the newest set from R2 into a private /tmp and compares the secret key's hash; the
verdict goes to notify-relay over `docker exec`. No host store written.

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
