# Data contract: memory-audit

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-vault-audit.service

The audit logic is the vault's own `bin/rotate.sh`, `bin/index.sh` and `bin/report.sh`. Its live data-flow discovery lists
`/var/lib/lifekit*`, `~/.local/state`, `~/clip-data` and each firstmate home's `state/` and
`data/` (names only), and failures go to notify-relay over `docker exec`.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| vault | `/srv/memory` | md |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| vault | `/srv/memory` | md | bin/rotate.sh --apply (rotation), bin/index.sh (index.md), bin/report.sh --log (audits/latest.md, audits/findings.json, log.md line) |

### Never touches

| Store | Path |
| --- | --- |
| intake | `/var/lib/lifekit/intake` |
| learning-record | `/srv/memory/domains/learning/learning.md` |

## lifekit-vault-audit-inbox.service

Started when lifekit-vault-audit.service succeeds; no model runs. Reads the report the audit just
wrote and, when the week has findings or judgment items, sends one note through
`/usr/local/libexec/kit-relay` (its `vault-audit` sender) to the Infinitary Inbox. It never writes
the vault.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| vault | `/srv/memory` | md |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| kit-relay | `~/.local/state/lifekit-kit-relay` | files | kit-relay (the sender's sent request ids and lock) |

### Never touches

| Store | Path |
| --- | --- |
| learning-record | `/srv/memory/domains/learning/learning.md` |
| intake | `/var/lib/lifekit/intake` |
