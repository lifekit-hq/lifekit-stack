# Data contract: deploy-state

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-host-steps-inbox.service

Reads the last deploy's state file (`/var/lib/lifekit/deploy-state.json`) and the install stamps
(`/var/lib/lifekit/installed/<component>`), both world-readable, and sends one note per pending
host step through `/usr/local/libexec/kit-relay` to the Infinitary Inbox. It installs nothing.
With no state file yet (a host before its first deploy) it sends nothing.

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| kit-relay | `~/.local/state/lifekit-kit-relay` | files | kit-relay (the sender's sent request ids and lock) |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
