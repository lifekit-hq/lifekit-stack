# Data contract: learnharness-sync

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## learnharness-sync.service

Pulls learnharness-pc from the PC with rsync over ssh, indexes the sessions, then copies the same files into
learnclaw's workspace (`@MIRROR@`, the learnharness-mirror path).

### Reads

| Store | Path | Format |
| --- | --- | --- |
| learnharness-copy | `/var/lib/lifekit/learnharness/data` | json |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| learnharness-copy | `/var/lib/lifekit/learnharness` | json | rsync |
| learnharness-copy | `/var/lib/lifekit/learnharness/data/index.md` | markdown | index.py (ExecStartPost) |
| learnharness-mirror | `openclaw agents/learnclaw/workspace/learnharness-mirror` | json | rsync (ExecStartPost) |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
