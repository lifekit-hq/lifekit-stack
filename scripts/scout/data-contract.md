# Data contract: scout

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-scout.service

Fetches feeds with feed2exec (network).

### Reads

| Store | Path | Format |
| --- | --- | --- |
| vault | `/srv/memory/system/scout` | md |
| scout | `~/.local/state/lifekit-scout` | txt, sqlite |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| scout | `~/.local/state/lifekit-scout` | txt, sqlite | scout-fetch.sh |
| scout | `/var/lib/lifekit/state/scout-candidates` | txt | scout-fetch.sh |
| fm-inbox | `<home>/state/inbox/*.note` | note files | fm-inbox.sh note |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |

## lifekit-scout-judge.service

Judges with `claude -p` (WebFetch, WebSearch) and the repo's video rubric; also reads the
judge brief in the firstmate home's skills (no Data flow row). Its sandbox grants
the whole `<home>/state`, which the inbox note's wake queue and request records need.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| scout | `~/.local/state/lifekit-scout` | txt |
| scout-judgments | `<home>/data/scout` | tsv, md |
| vault | `/srv/memory/system/scout` | md |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| scout | `~/.local/state/lifekit-scout` | txt | scout-judge.sh (judge/) |
| scout-judgments | `<home>/data/scout` | tsv, md | scout-judge.sh |
| fm-inbox | `<home>/state/inbox/*.note` | note files | fm-inbox.sh note |
| fm-home-state | `<home>/state` | files | fm-inbox.sh note (the wake queue and request records beside the inbox) |
| job-queue | `/var/lib/lifekit/job-queue` | jobq files | jobq.py over `docker exec` |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
