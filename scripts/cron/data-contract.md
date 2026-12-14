# Data contracts: the declared cron rows

One section per row of `scripts/cron/manifest.yaml`. A row runs as an agent, so it writes
only stores its agent's contract (`defaults/agents/<id>/data-contract.md`) declares; a row
the manifest gives no agent names it in a `Runs as:` line. Store names and paths are rows of
the vault's Data flow table; `scripts/lint/actor-contracts.py` checks this file
(docs/runbook.md, "Actor data contracts"). A section with no table reads and writes no store.

## ai-brief

Opens each pick's link with web_fetch (network); sends nothing but its reply.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| scout | `/var/lib/lifekit/state/scout-candidates` | txt |
| vault | `/srv/memory/domains/career.md` | md |
| vault | `/srv/memory/system/goals.md` | md |

## learnclaw-morning

### Reads

| Store | Path | Format |
| --- | --- | --- |
| learnharness-mirror | `openclaw agents/learnclaw/workspace/learnharness-mirror` | json |
| learning-record | `/srv/memory/domains/learning/learning.md` | md table |

## leetcode-daily

### Reads

| Store | Path | Format |
| --- | --- | --- |
| leetcode-daily | `learnclaw skills/leetcode-daily/problems.json` | json |
| learning-record | `/srv/memory/domains/learning/learning.md` | md table |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| learning-record | `/srv/memory/domains/learning/learning.md` | md table | skills/leetcode-daily/daily.py next --record (through record.py) |

## doc-door

### Reads

| Store | Path | Format |
| --- | --- | --- |
| doc-door | `/var/lib/lifekit/doc-door` | files |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| doc-door | `/var/lib/lifekit/doc-door` | files | skills/doc-door/door.py |

## needs-you-mail-reader

Reads mail through two Gmail read tools; its summary stays in the row's run history
(`openclaw-runtime`, the gateway's write, not the row's). No store.

## needs-you-digest

### Reads

| Store | Path | Format |
| --- | --- | --- |
| kit-needs-you | `kit/workspace/needs-you/{open.json,closed.jsonl}` | json |
| openclaw-runtime | `/srv/openclaw/config/state` | sqlite |

## job-queue-drain

### Reads

| Store | Path | Format |
| --- | --- | --- |
| job-queue | `/var/lib/lifekit/job-queue` | jobq files |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| job-queue | `/var/lib/lifekit/job-queue` | jobq files | skills/job-queue/jobq.py |

## ledger-pulse

Runs as: finance

### Reads

| Store | Path | Format |
| --- | --- | --- |
| finance-agent | `openclaw agents/finance/state` | md, jsonl |

## goal-weekly-checkin

Runs as: kit

The repo owns one block of the owner's prompt: the week's LeetCode count, read with
`daily.py week`.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| learning-record | `/srv/memory/domains/learning/learning.md` | md table |

## evening-plan-note

Runs as: kit

The repo owns one removal from the owner's prompt (the retired day check); it adds no
read and no write. No store.

## today-brief

Runs as: kit

The repo owns the fleet step of the owner's prompt, which reads the fleet view.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| kit-state | `kit/workspace/state/{deadlines,heartbeat,scouts}.json` | json |
| fleet-view | `/var/lib/lifekit-fleet` | fleet-status-page.v1 |
