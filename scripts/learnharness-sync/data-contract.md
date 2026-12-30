# Data contract: learnharness-sync

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## learnharness-sync.service

Pulls learnharness-pc from the PC with rsync over ssh, indexes the sessions, then copies the same files into
learnclaw's workspace (`@MIRROR@`, the learnharness-mirror path). Every run, a failed one included, also
writes its result (`.last-result`, the run's time and one word) beside the data and copies that file
alone into the same workspace path.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| learnharness-copy | `/var/lib/lifekit/learnharness/data` | json |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| learnharness-copy | `/var/lib/lifekit/learnharness` | json | rsync |
| learnharness-copy | `/var/lib/lifekit/learnharness/data/index.json` | json | index.py (ExecStartPost) |
| learnharness-mirror | `openclaw agents/learnclaw/workspace/learnharness-mirror` | json | rsync (ExecStartPost, and ExecStopPost for .last-result) |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
