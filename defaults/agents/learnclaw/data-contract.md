# Data contract: learnclaw

Store names and paths are rows of the vault's Data flow table (`system/system-map.md`
`## Data flow`); a store without a row is a provisional row in
`scripts/lint/data-flow-allowlist.yaml` until the vault has it. `scripts/lint/actor-contracts.py`
checks this file (docs/runbook.md, "Actor data contracts"). Writer is the script that does the
write; empty means the agent writes with its own tools.
The learning record is learnclaw's one write in the vault: the gateway mounts the vault
read-only and the page's own directory, `/srv/memory/domains/learning`, read-write for
`record.py`; the other `domains/` pages stay read-only (issue 918).

## learnclaw

### Reads

| Store | Path | Format |
| --- | --- | --- |
| vault | `/srv/memory` | md |
| learning-record | `/srv/memory/domains/learning/learning.md` | md table |
| learnharness-mirror | `openclaw agents/learnclaw/workspace/learnharness-mirror` | json |
| learnharness-copy | `/var/lib/lifekit/learnharness/data` | json |
| leetcode-daily | `learnclaw skills/leetcode-daily/problems.json` | json |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| learning-record | `/srv/memory/domains/learning/learning.md` | md table | skills/learning-record/record.py |
| leetcode-daily | `learnclaw skills/leetcode-daily/problems.json` | json | skills/leetcode-daily/daily.py |
| learnclaw-weekcount | `learnclaw/workspace/weekly-count.json` | json | skills/leetcode-daily/daily.py |
| agent-notes | `/srv/openclaw/config/agents/learnclaw/workspace/memory` | md | |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory/system` |
| vault | `/srv/memory/agents` |
