# Data contract: ready-gauge

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-ready-gauge.service

Reads docker inspect and HTTP probes only.

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| gauges | `/var/lib/node_exporter/textfile` | prom text | lifekit-ready-gauge.sh (lifekit_ready.prom; the sandbox grants the directory) |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
