# Data contract: github-app

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-github-app-mint.service

Signs an App JWT with the key and POSTs one installation-token request per consumer to
api.github.com (network). It reads and writes only the secrets directory `/srv/lifekit-secrets/github-app` (the App key and ids, the per-consumer token files), which is outside the data-flow vocabulary (secrets get no row).

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
