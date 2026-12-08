# Data contract: reply-pusher

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-reply-pusher.service

POSTs to the gateway's hook on loopback.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| reply-pusher | `/var/lib/lifekit-reply-pusher` | json, txt |
| fm-inbox | `<home>/state/inbox/*.note` | note files |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| reply-pusher | `/var/lib/lifekit-reply-pusher` | json, txt | reply_pusher.py (cursor, outbox) |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
