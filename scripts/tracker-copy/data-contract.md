# Data contract: tracker-copy

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers and repo code are not stores and are named in prose.

## tracker-copy.service

Reduces career-ops' application tracker to company, role, date, score, status and a ready flag
(`tracker-copy.py`), then puts the file in Kit's state for the morning brief's goal step. The data
root is host config (`@DATA@`, filled in by the installer), a read-only mount of the unit.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| career-ops-data | `@DATA@/data/applications.md` | md table |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| tracker-copy | `/var/lib/lifekit/career-tracker/career-tracker.json` | json | tracker-copy.py |
| kit-state | `kit/workspace/state/career-tracker.json` | json | install (ExecStartPost) |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
