# Data contract: scout

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-scout.service

Fetches feeds with feed2exec (network). Sends its alerts to the Infinitary Inbox through
`/usr/local/libexec/kit-relay` (a local program, no store). Sends one Telegram message per run
that holds a launch to notify-relay (`compose/notify-relay`, level `info`, source `scout`) with
`docker exec` into its container, like `scripts/ledger-persona/drift-alert.py` (the Docker
API, not a store); the links already sent are kept in `launches-sent.txt` in the scout state.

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

`launches-sent.txt` is one link per line, in the scout state path above.

The candidates line format is `lens TAB source-tag link 'title' ['summary=...'] [category=...]`:
the summary is the item's own feed summary (no HTML or control characters, at most 200
characters) and the category its first one; both are left out when the feed gives none.

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
