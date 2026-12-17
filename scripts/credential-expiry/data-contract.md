# Data contract: credential-expiry

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-credential-expiry.service

Runs `claude auth status --json` as each declared Claude home's user, once more under each
`~/.claude-infinitary-*` folder Infinitary keeps for the admin account, and `cswap list --json` as
the admin account, through `setpriv`; both print the sign-in end date and no token, and only
`loginExpiresAt`, `accounts[].number`, `accounts[].disabled` are read. `cswap list` keeps a usage
cache and lock and a log under its own state directory (a cache and a log, not stores; the sandbox
grants the cache directory and the log file by name), and unlinks its migration flag in
`~/.local/share`, which the sandbox makes an empty private tmpfs (issue 1021).
It also reads the root-owned copy of the repo's declared-dates file (`/usr/local/lib/lifekit/credential-fixed-dates.json`, installed from `fixed-dates.json`): dates and their sources for credentials no command can date, never a token.

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| gauges | `/var/lib/node_exporter/textfile` | prom text | credential_expiry.py (credential_expiry.prom; the sandbox grants the directory) |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |

## lifekit-expiry-inbox.service

Asks Prometheus on loopback which credential rules hold (the queries and thresholds are read from
the deploy checkout's Grafana provisioning) and sends each new warning through
`/usr/local/libexec/kit-relay` to the Infinitary Inbox. It reads no credential.

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| kit-relay | `~/.local/state/lifekit-kit-relay` | files | kit-relay (the sender's sent request ids and lock) |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
