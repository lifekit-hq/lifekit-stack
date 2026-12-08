# Data contract: idle-lanes

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-idle-lanes.service

Pushes to notify-relay over `docker exec`.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| fleet-view | `/var/lib/lifekit-fleet/metrics/quota-snapshot.json` | fleet-status-page.v1 |
| fm-backlog | `<home>/data/backlog.md` | md table |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| fleet-view | `/var/lib/lifekit-fleet/idle-lanes` | fleet-status-page.v1 | lifekit-idle-lanes.py |
| fm-inbox | `<home>/state/inbox/*.note` | note files | fm-inbox.sh note |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
