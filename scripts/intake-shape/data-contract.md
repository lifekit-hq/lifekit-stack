# Data contract: intake-shape

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-intake-shape.service

Files GitHub issues over `gh`. Its ExecStartPre grants the admin user write on the intake
spool with an ACL.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| intake | `/var/lib/lifekit/intake` | md |
| fm-backlog | `<home>/data/backlog.md` | md table |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| intake | `/var/lib/lifekit/intake/index.md` | md | intake_shape.py (status and ref marks) |
| intake | `/var/lib/lifekit/intake/.shape-since` | txt | intake_shape.py |
| fm-backlog | `<home>/data/backlog.md` | md table | fm-captain-hold.sh, tasks-axi |
| fleet-policy | `~/.local/state/fleet-policy` | jsonl | fleet-policy decide |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
