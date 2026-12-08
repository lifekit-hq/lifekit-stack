# Data contract: capability-gauge

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-capability-gauge.service

Also reads the fleet publisher's copy of the PC home summary
(`~/.local/state/lifekit-fleet-publisher/pc-summary.json`, the fleet-publisher-cache row), and
smokes the gateway and learn-mcp containers through `docker exec`.

The write-contract smokes (issue 918) create and remove `.lifekit-contract-smoke` in each
actor's declared write directory and try the same in one it never touches, as that actor: in
the gateway through `docker exec`, or, for a host unit, in a transient unit as its User with its
own sandbox (the root `ExecStartPre`, `write_contract_units.py`, which keeps its results in the
unit's RuntimeDirectory). Those are the probed actors' writes, not this unit's: its own process
writes only the textfile below.

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| gauges | `/var/lib/node_exporter/textfile` | prom text | lifekit-capability-gauge.sh (lifekit_capability.prom; the sandbox grants the directory) |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
