# Data contract: release-gauge

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-release-gauge.service

Also reads the install stamps under `/var/lib/lifekit/installed` and the repo checkout's
`origin/main` (no Data flow row), and GitHub over `gh`.

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| gauges | `/var/lib/node_exporter/textfile/{lifekit_installed,weekly_release}.prom` | prom text | lifekit-release-gauge.sh |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
