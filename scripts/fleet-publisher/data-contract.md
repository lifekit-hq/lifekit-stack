# Data contract: fleet-publisher

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-fleet-a2a.service

Reads the agents' sessions over `docker exec` in the gateway.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| fleet-view | `/var/lib/lifekit-fleet/a2a-threads.json` | fleet-status-page.v1 |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| fleet-view | `/var/lib/lifekit-fleet` | fleet-status-page.v1 | lifekit-fleet-a2a.py (a2a-threads.json) |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |

## lifekit-fleet-publisher.service

Also reads, with no Data flow row: `<home>/state/secondmate-summary-cache`,
`<home>/data/secondmates.md`, `<home>/data/fleet-metrics`, `/var/lib/lifekit/deploy-state.json`,
and the PC summary over `fm-on.sh`. Reaches the gateway's intake, job queue, doc door and
agent databases over `docker exec`, and GitHub and Prometheus over the network. Runs the
fleet-policy command's read-only `register --json` for the decision measures. Posts the
queue truth notice (lifekit-fleet-queue-truth-alert.py) to notify-relay over `docker exec`; its
clocks are in the fleet-publisher-cache.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| fm-backlog | `<home>/data/backlog.md` | md table |
| fm-status | `<home>/state/<task>.status` | text lines |
| fm-inbox | `<home>/state/inbox/*.note` | note files |
| fm-home-summary | `<home>/state/home-summary.json` | json |
| fm-ledger | `<home>/state/fleet-ledger.jsonl` | jsonl |
| fm-deliverables | `<home>/data/<task>/{report.md,ask.json}` | md, json |
| fleet-view | `/var/lib/lifekit-fleet` | fleet-status-page.v1 |
| gauges | `/var/lib/node_exporter/textfile/{claude_quota,lifekit_installed}.prom` | prom text |
| fleet-policy | `~/.local/state/fleet-policy` | json, jsonl |
| intake | `/var/lib/lifekit/intake/index.md` | md |
| ops-door-spool | `/var/lib/lifekit/ops-door/escalations` | files |
| kit-needs-you | `kit/workspace/needs-you/{open.json,closed.jsonl}` | json |
| clip-queue | `~/clip-data/queue` | dirs, json, jsonl |
| vault | `/srv/memory` | md |
| lavish | `~/.lavish-axi/state.json` | json |
| scout | `~/.local/state/lifekit-scout` | txt |
| scout-judgments | `<home>/data/scout` | tsv, md |
| kit-held | `~/.local/state/lifekit-kit-held` | json |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| fleet-view | `/var/lib/lifekit-fleet` | fleet-status-page.v1 | lifekit-fleet-publisher.sh |
| gauges | `/var/lib/node_exporter/textfile/fleet.prom` | prom text | lifekit-fleet-publisher.sh |
| fleet-publisher-cache | `~/.local/state/lifekit-fleet-publisher` | json, txt | lifekit-fleet-publisher.sh |
| kit-held | `~/.local/state/lifekit-kit-held` | json | kit_held.py |
| fm-ledger | `<home>/state/fleet-ledger.jsonl` | jsonl | lifekit-fleet-ledger-rotate.sh |
| fm-ledger | `<home>/state/fleet-ledger-archive` | jsonl | lifekit-fleet-ledger-rotate.sh (gzip) |
| fm-deliverables | `<home>/data/<task>/.lavish/board.html` | html | lavish-axi (only with FLEET_LAVISH_AXI set) |
| fm-backlog | `<home>/data/backlog.md` | md table | fm-captain-hold.sh bind (call boards) |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
| openclaw-runtime | `/srv/openclaw/config/state` |
