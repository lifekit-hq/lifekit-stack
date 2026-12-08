# Data contract: kit

Store names and paths are rows of the vault's Data flow table (`system/system-map.md`
`## Data flow`); a store without a row is a provisional row in
`scripts/lint/data-flow-allowlist.yaml` until the vault has it. `scripts/lint/actor-contracts.py`
checks this file (docs/runbook.md, "Actor data contracts"). Writer is the script that does the
write; empty means the agent writes with its own tools.

## kit

### Reads

| Store | Path | Format |
| --- | --- | --- |
| vault | `/srv/memory` | md |
| kit-needs-you | `kit/workspace/needs-you/{open.json,closed.jsonl}` | json, jsonl |
| kit-state | `kit/workspace/state/{deadlines,heartbeat,scouts}.json` | json |
| kit-routines | `kit/workspace/routines/{gym,wger-routine,meals}.json` | json |
| workout-log | `/var/lib/lifekit/state/workout-claw/logs` | json per day |
| nutrition | `/var/lib/lifekit/state/nutrition-claw` | json, txt |
| life-state | `/var/lib/lifekit/state/life-state` | json per day |
| intake | `/var/lib/lifekit/intake` | md |
| job-queue | `/var/lib/lifekit/job-queue` | jobq files |
| leetcode-daily | `learnclaw skills/leetcode-daily/problems.json` | json |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| vault | `/srv/memory/agents/kit/memory` | md | session-memory (the gateway, on /new and /reset) |
| kit-needs-you | `kit/workspace/needs-you/{open.json,closed.jsonl}` | json, jsonl | skills/needs-you/needs_you.py |
| kit-state | `kit/workspace/state/{deadlines,heartbeat,scouts}.json` | json | |
| kit-routines | `kit/workspace/routines/{gym,wger-routine,meals}.json` | json | |
| workout-log | `/var/lib/lifekit/state/workout-claw/logs` | json per day | skills/workout-log |
| nutrition | `/var/lib/lifekit/state/nutrition-claw` | json, txt | nutrition-claw |
| life-state | `/var/lib/lifekit/state/life-state` | json per day | life-state |
| intake | `/var/lib/lifekit/intake` | md | skills/video-eval/video.py |
| job-queue | `/var/lib/lifekit/job-queue` | jobq files | skills/job-queue/jobq.py |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory/system` |
| learning-record | `/srv/memory/domains/learning/learning.md` |
| finance-agent | `openclaw agents/finance/state` |
