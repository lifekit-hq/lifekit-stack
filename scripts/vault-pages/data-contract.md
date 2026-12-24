# Data contract: vault-pages

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-vault-pages.service

Reads the vault pages `pages.txt` names and copies each changed one into
`/srv/openclaw/cache/kit-vault-pages`, which the gateway mounts read-only at Kit's
`workspace/vault-pages`; then reads Kit's view of them over `docker exec`. No store written:
that folder is a cache of the vault, rebuilt from it on every run (docs/runbook.md, "Kit's
vault pages").

### Reads

| Store | Path | Format |
| --- | --- | --- |
| vault | `/srv/memory` | md |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
