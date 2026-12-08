# Data contract: alert-inbox

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## alert-inbox.service

Reads Prometheus and Loki over HTTP and the repo's alert rules.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| alert-inbox-state | `~/.local/state/lifekit-alert-inbox/state.json` | json |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| alert-inbox-state | `~/.local/state/lifekit-alert-inbox/state.json` | json | poll_alerts.py |
| fm-inbox | `<home>/state/inbox/*.note` | note files | fm-inbox.sh note (only for a Prometheus or Loki outage) |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
