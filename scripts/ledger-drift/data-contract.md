# Data contract: ledger-drift

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-ledger-drift.service

Lists Ledger's memory and workspace inside the gateway over `docker exec`; no host store.

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| gauges | `/var/lib/node_exporter/textfile/ledger_finance_drift.prom` | prom text | lifekit-ledger-drift.sh |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
