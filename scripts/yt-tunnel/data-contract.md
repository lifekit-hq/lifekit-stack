# Data contract: yt-tunnel

Reads from, writes to and never touches, per host unit beside it, in the words of the
vault's Data flow table (store, path, format). `scripts/lint/actor-contracts.py` fails when the
unit file grants or names a write this file does not declare (docs/runbook.md, "Actor data
contracts"). Network peers, the Docker API and repo code are not stores and are named in prose.

## yt-relay.service

An allow-list SOCKS relay (network only): no store.

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |

## yt-tunnel.service

An ssh SOCKS tunnel to the PC (network only): no store.

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
