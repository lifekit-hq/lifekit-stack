# Data contract: ops-door

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## ops-door-escalate.service

### Reads

| Store | Path | Format |
| --- | --- | --- |
| ops-door-spool | `/var/lib/lifekit/ops-door/escalations` | files |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| ops-door-spool | `/var/lib/lifekit/ops-door/escalations` | files | drain-escalations.py (moves a filed one to done/) |
| fleet-policy | `~/.local/state/fleet-policy` | json, jsonl | fleet-policy decide --kind call |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
