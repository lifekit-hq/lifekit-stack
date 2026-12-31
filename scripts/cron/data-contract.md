# Data contracts: the declared cron rows

One section per row of `scripts/cron/manifest.yaml`. A row runs as an agent, so it writes
only stores its agent's contract (`defaults/agents/<id>/data-contract.md`) declares; a row
the manifest gives no agent names it in a `Runs as:` line. Store names and paths are rows of
the vault's Data flow table; `scripts/lint/actor-contracts.py` checks this file
(docs/runbook.md, "Actor data contracts"). A section with no table reads and writes no store.

## ai-brief

Holds `read` only, no exec, message or web_fetch (LIS-410, review of LIS-487): opens no link and writes nothing; its reply is one Markdown message that the announce delivers to the owner (a broken input is the reply `AI brief not built: <reason>`). Kit's file tools stay in its workspace (issue 1096), so the vault pages are read-only copies of the vault's pages there, kept current by `lifekit-vault-pages` (`scripts/vault-pages`).

### Reads

| Store | Path | Format |
| --- | --- | --- |
| scout | `/var/lib/lifekit/state/scout-candidates` | txt |
| vault | `/srv/openclaw/config/agents/kit/workspace/vault-pages/career.md` | md |
| vault | `/srv/openclaw/config/agents/kit/workspace/vault-pages/goals.md` | md |
| vault | `/srv/openclaw/config/agents/kit/workspace/vault-pages/ideas-scout.md` | md |
| vault | `/srv/openclaw/config/agents/kit/workspace/vault-pages/agentic.md` | md |
| vault | `/srv/openclaw/config/agents/kit/workspace/vault-pages/harness.md` | md |
| vault | `/srv/openclaw/config/agents/kit/workspace/vault-pages/web.md` | md |
| vault | `/srv/openclaw/config/agents/kit/workspace/vault-pages/gavin-cook.md` | md |

## evening-journal

Its floors and the day's lines come from `lens.py day`, which reads today's note and the last
14 days' `## Floors` lines of Kit's daily notes, learnclaw's LeetCode record through
`daily.py week`, the LearnHarness mirror's `index.json` and `.synced-at`, the day's sets
through `wger.py logs`, and the day's cards answered and changes merged through `relay.sh day`,
which the host answers from the Infinitary record (Infinitary's own, read through its tools, so
it has no Data flow row), all read-only. Its journal question is the Evening journal section of
the owner's lens page, read through memory_get; its reply is one Markdown message that the cron
announce delivers (no message tool), checked with `card.py check` first; it writes nothing, and
an unreadable page or reader is filed with `file_intake`. The owner's answer reaches Kit's own
chat, where the `lens-replies` skill keeps it in Kit's daily note.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| vault | `/srv/memory/concepts/gavin-cook-lens.md` | md |
| vault | `/srv/memory/agents/kit/memory` | md |
| learning-record | `/srv/memory/domains/learning/learning.md` | md table |
| leetcode-daily | `learnclaw skills/leetcode-daily/problems.json` | json |
| learnharness-mirror | `openclaw agents/learnclaw/workspace/learnharness-mirror` | json |
| wger | `wger-db-1 / wger` | postgres |

## monthly-review

Its counts come from `lens.py month`, which reads the `## Journal` and `## Floors` lines of
the last two months of Kit's daily notes, its lift from `wger.py logs` and the fleet's
closed steps from `relay.sh steps`, which the host answers with two counts a month from the
Infinitary record (Infinitary's own, read through its tools, so it has no Data flow row), all
read-only; its words are the Monthly review section of the owner's lens page and the
sections it names, read through memory_get (the goals page for the quarterly line). It
writes nothing and sends nothing but its reply.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| vault | `/srv/memory/concepts/gavin-cook-lens.md` | md |
| vault | `/srv/memory/agents/kit/memory` | md |
| vault | `/srv/memory/system/goals.md` | md |
| wger | `wger-db-1 / wger` | postgres |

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

## urgent-mail-reader

Reads mail through two Gmail read tools; its summary stays in the row's run history
(`openclaw-runtime`, the gateway's write, not the row's). No store.

## urgent-mail-check

### Reads

| Store | Path | Format |
| --- | --- | --- |
| kit-needs-you | `kit/workspace/needs-you/{open.json,closed.jsonl,shown.json}` | json, jsonl |
| vault | `/srv/memory/domains/profile.md` | md |
| openclaw-runtime | `/srv/openclaw/config/state` | sqlite |
| openclaw-runtime | `/srv/openclaw/config/agents/*/agent/openclaw-agent.sqlite` | sqlite |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| kit-needs-you | `kit/workspace/needs-you/{open.json,closed.jsonl,shown.json}` | json, jsonl | skills/needs-you/fresh.py |

## needs-you-digest

### Reads

| Store | Path | Format |
| --- | --- | --- |
| kit-needs-you | `kit/workspace/needs-you/{open.json,closed.jsonl}` | json |
| vault | `/srv/memory/domains/profile.md` | md |
| openclaw-runtime | `/srv/openclaw/config/state` | sqlite |
| openclaw-runtime | `/srv/openclaw/config/agents/*/agent/openclaw-agent.sqlite` | sqlite |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| kit-needs-you | `kit/workspace/needs-you/{open.json,closed.jsonl}` | json | skills/needs-you/needs_you.py |

## needs-you-push

Its gate (`card.py push --check`) reads the ledger and writes nothing; the turn's `card.py push`
records the decisions it sends as asked today, through the ledger's one writer.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| kit-needs-you | `kit/workspace/needs-you/{open.json,closed.jsonl}` | json |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| kit-needs-you | `kit/workspace/needs-you/{open.json,closed.jsonl}` | json | skills/needs-you/needs_you.py |

## ledger-pulse

Runs as: finance

Its gate reads every agent's standing intents (`watch.py`, read-only) for the watch list
it adds to a wake.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| finance-agent | `openclaw agents/finance/state` | md, jsonl |
| vault | `/srv/memory` | md |
| openclaw-runtime | `/srv/openclaw/config/agents/*/agent/openclaw-agent.sqlite` | sqlite |

## goal-weekly-checkin

Runs as: kit

The repo owns two blocks of the owner's prompt, one phrase and the `exec` and `file_intake` tools: the rich message block, and the week's LeetCode count, read with
`daily.py week`. The rich block has the run reply with the message, which the announce delivers, after `card.py check` (it writes nothing; a failed source is filed with `file_intake`).

### Reads

| Store | Path | Format |
| --- | --- | --- |
| learning-record | `/srv/memory/domains/learning/learning.md` | md table |

## evening-plan-note

Runs as: kit

The repo owns two removals from the owner's prompt: the retired day check, and step 5
(Fleet and week), whose only call is relay.sh status. The week sheet pointer came with
that call and goes with it. The repo also owns step 3, Priorities and rules: the row reads
the two vault pages (`system/goals.md`, `domains/career.md`) through memory_get and runs no
command, since the read tool is confined to the workspace and a cron run cannot ask for exec.
It adds no write.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| vault | `/srv/memory/system/goals.md` | md |
| vault | `/srv/memory/domains/career.md` | md |

## today-brief

Runs as: kit

The repo owns the Google calendar and mail rule of the owner's prompt and takes out
the retired Fleet step (`relay.sh status`, the fleet view) with its outcome and
problems lines; the brief reads no fleet view. It also owns the watch list block,
which reads every agent's standing intents through `watch.py`, read-only, and the
lens block, which reads the owner's lens page through memory_get and follows its
Today brief section and the sections it names. The rich block runs `card.py brief`
once (it reads `state/deadlines.json` and the needs-you ledger, writes the show-once
record and `state/brief-do.json`), checks the draft with `card.py check`, and sends one
Markdown message with the message tool. The goal step block runs `goal_step.py pick`, which reads
the hourly tracker copy and the design progress file and asks `daily.py next` without `--record`
for the LeetCode problem, all read-only; the owner's replies write `goal-step.json` through the
`lens-replies` skill.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| kit-state | `kit/workspace/state/{deadlines,heartbeat,scouts}.json` | json |
| kit-state | `kit/workspace/state/{career-tracker,goal-step}.json` | json |
| leetcode-daily | `learnclaw skills/leetcode-daily/problems.json` | json |
| openclaw-runtime | `/srv/openclaw/config/agents/*/agent/openclaw-agent.sqlite` | sqlite |
| vault | `/srv/memory/concepts/gavin-cook-lens.md` | md |

## ledger-opportunity

Runs as: finance

The repo declares only the row's model. Its prompt lives on the gateway, not in the repo, and the row writes only the stores the finance agent's contract declares (`defaults/agents/finance/data-contract.md`).

## sunday-review

Runs as: kit

The repo declares the row's model, its first step, a phrase fix, two tools (`exec` and `file_intake`) and three blocks. The step runs `gym.py week` and `wger.py meals` and reads the health page (`domains/health.md`) through memory_get. The first block lists the standing intents ending within 7 days, read through `ending.py`, read-only. The lens block runs `lens.py week`, which reads the `## Journal` and `## Floors` lines of the last 14 daily notes and `memory/experiments.md`, all of which the `lens-replies` skill writes, read-only; it then reads the owner's lens page through memory_get and follows its Sunday review section. The rich block has the run reply with the message, which the announce delivers, after `card.py check` (it writes nothing; a failed source is filed with `file_intake`). The rest of the prompt lives on the gateway, and the row writes only the stores the kit agent's contract declares (`defaults/agents/kit/data-contract.md`).

### Reads

| Store | Path | Format |
| --- | --- | --- |
| wger | `wger-db-1 / wger` | postgres |
| openclaw-runtime | `/srv/openclaw/config/agents/*/agent/openclaw-agent.sqlite` | sqlite |
| vault | `/srv/memory/domains/health.md` | md |
| vault | `/srv/memory/concepts/gavin-cook-lens.md` | md |
| vault | `/srv/memory/agents/kit/memory` | md |
