# Data contract: unrouted

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-unrouted.service

Reads chats through `docker exec` and files intake through the gateway's door the same way;
judges with `claude -p`, files with `gh`. Its ExecStartPre grants the admin user write on the
intake spool with an ACL, which its sandbox does not reach.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| intake | `/var/lib/lifekit/intake/index.md` | md |
| kit-held | `~/.local/state/lifekit-kit-held` | json |
| fm-inbox | `<home>/state/inbox/*.note` | note files |
| fm-backlog | `<home>/data/backlog.md` | md table |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| fleet-view | `/var/lib/lifekit-fleet/unrouted` | fleet-status-page.v1 | unrouted.py |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
