# Data contract: vault-writer

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.
The gateway mounts the vault read-only; these units are its writers for the model pass and
doc-door's log lines (issue 917).

## lifekit-vault-model-pass.service

One `claude -p` turn in the vault on the findings the weekly audit wrote today, committed as
`memory-model`. It has no docker socket and never reaches Kit: it lists its owner calls in
`audits/m6-calls.json` for lifekit-vault-owner-calls.service. Claude Code's home is runtime.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| vault | `/srv/memory` | md |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| vault | `/srv/memory` | md | model_pass.py (the turn's `model:` commits, bin/log.sh audit lines, audits/m6-calls.json, .model-pass) |

### Never touches

| Store | Path |
| --- | --- |
| learning-record | `/srv/memory/domains/learning/learning.md` |
| intake | `/var/lib/lifekit/intake` |
| doc-door | `/var/lib/lifekit/doc-door` |

## lifekit-vault-owner-calls.service

`model_pass.py relay`, started when the model pass's unit succeeds; no model runs here. It sends
each call in `audits/m6-calls.json` that `audits/m6-decided.json` does not hold as settled through
`kit.py` over `docker exec`: the relay `decide` runs Kit's `secondmate-relay` skill in the gateway
(fleet-policy writes its own `p16.jsonl`), and a filed call is recorded by Kit's `needs_you.py` in
the gateway. It commits `audits/m6-decided.json` as `memory-model`, keeping a recorded self call's
`answer`, the one edit the next week's turn may make for it.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| vault | `/srv/memory` | md |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| vault | `/srv/memory` | md | model_pass.py relay (audits/m6-decided.json, .model-pass) |
| kit-needs-you | `kit/workspace/needs-you/{open.json,closed.jsonl}` | json, jsonl | skills/needs-you/needs_you.py (in the gateway, through kit.py) |

### Never touches

| Store | Path |
| --- | --- |
| learning-record | `/srv/memory/domains/learning/learning.md` |
| intake | `/var/lib/lifekit/intake` |
| doc-door | `/var/lib/lifekit/doc-door` |

## lifekit-vault-log-flush.service

Runs `door.py log-flush` from the deploy checkout: door.py stays the one reader and writer of its
state. Skips while the model pass holds `.model-pass`. Its sandbox makes the learning record's
directory read-only (`ReadOnlyPaths=`), so the vault write cannot reach it (issue 959).

### Reads

| Store | Path | Format |
| --- | --- | --- |
| doc-door | `/var/lib/lifekit/doc-door` | files |
| vault | `/srv/memory` | md |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| vault | `/srv/memory` | md | vault bin/log.sh (skills/doc-door/door.py log-flush; appends the line to log.md and commits it to the vault git) |
| doc-door | `/var/lib/lifekit/doc-door` | files | skills/doc-door/door.py |

### Never touches

| Store | Path |
| --- | --- |
| learning-record | `/srv/memory/domains/learning/learning.md` |
| intake | `/var/lib/lifekit/intake` |
