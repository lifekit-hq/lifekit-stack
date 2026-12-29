# Data contract: app-watchdog

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## lifekit-app-watchdog.service

Reads the Infinitary app's run unit from the admin account's systemd user manager
(`systemctl --user show`), the app's own `infinitary status --json` (no database or credential)
and the app-door gauge's last read, and asks the user manager to enable, start or restart that
unit. The boot link `systemctl --user enable` asks for is written by the user manager, outside
this sandbox, and the app it starts runs outside it too. No store written.

### Reads

| Store | Path | Format |
| --- | --- | --- |
| gauges | `/var/lib/node_exporter/textfile` | prom text |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
