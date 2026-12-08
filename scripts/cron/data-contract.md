# Data contracts: the declared cron rows

One section per row of `scripts/cron/manifest.yaml`. A row runs as an agent, so it writes
only stores its agent's contract (`defaults/agents/<id>/data-contract.md`) declares; a row
the manifest gives no agent names it in a `Runs as:` line. Store names and paths are rows of
the vault's Data flow table; `scripts/lint/actor-contracts.py` checks this file
(docs/runbook.md, "Actor data contracts"). A section with no table reads and writes no store.

## planning-reminder

A fixed `echo`: no store.

## learnclaw-weekcount

### Reads

| Store | Path | Format |
| --- | --- | --- |
| learning-record | `/srv/memory/domains/learning.md` | md table |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| learnclaw-weekcount | `learnclaw/workspace/weekly-count.json` | json | skills/leetcode-daily/daily.py weekfile |

## learnclaw-morning

### Reads

| Store | Path | Format |
| --- | --- | --- |
| learnharness-mirror | `openclaw agents/learnclaw/workspace/learnharness-mirror` | json |
| learning-record | `/srv/memory/domains/learning.md` | md table |
| learnclaw-weekcount | `learnclaw/workspace/weekly-count.json` | json |

## leetcode-daily

### Reads

| Store | Path | Format |
| --- | --- | --- |
| leetcode-daily | `learnclaw skills/leetcode-daily/problems.json` | json |
| learning-record | `/srv/memory/domains/learning.md` | md table |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| learning-record | `/srv/memory/domains/learning.md` | md table | skills/leetcode-daily/daily.py next --record (through record.py) |

## memory-vault-cleanup

Paused (`enabled: false`, issue 801): its writes are the vault's pages, which kit does not
declare and the gateway mounts read-only. The lint notes a paused row's undeclared writes
instead of failing on them; enabling the row again fails the lint until the pass has a vault
write path of its own.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| vault | `/srv/memory` | md |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| vault | `/srv/memory` | md | |
| kit-needs-you | `kit/workspace/needs-you/{open.json,closed.jsonl}` | json, jsonl | skills/needs-you/needs_you.py |

## doc-door

### Reads

| Store | Path | Format |
| --- | --- | --- |
| doc-door | `/var/lib/lifekit/doc-door` | files |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| doc-door | `/var/lib/lifekit/doc-door` | files | skills/doc-door/door.py |

### Pending writes

| Store | Path | Format | Writer | Reason |
| --- | --- | --- | --- | --- |
| vault | `/srv/memory/log.md` | md | vault bin/log.sh (skills/doc-door/door.py flush_logs; appends the line and commits it to the vault git) | blocked: the gateway mounts the vault read-only; issue 917 routes vault log lines through a host writer. door.py keeps the record `logged: false` and retries each scan |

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
| learning-record | `/srv/memory/domains/learning.md` | md table |

## today-brief

Runs as: kit

The repo owns the fleet step of the owner's prompt, which reads the fleet view.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| kit-state | `kit/workspace/state/{deadlines,heartbeat,scouts}.json` | json |
| fleet-view | `/var/lib/lifekit-fleet` | fleet-status-page.v1 |
