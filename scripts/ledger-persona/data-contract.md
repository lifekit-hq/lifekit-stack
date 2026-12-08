# Data contract: ledger-persona

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-ledger-persona-check.service

Reads Ledger's composed AGENTS.md in its workspace (no Data flow row) and finance-sentry over
`gh api`; alerts through notify-relay over `docker exec`. No store written.

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
