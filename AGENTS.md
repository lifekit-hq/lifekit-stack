# lifekit-stack

## What this is

A reference deployment of a personal-AI stack: a bash bootstrap and Docker Compose that run
[OpenClaw](https://openclaw.ai/) and [lifekit](https://github.com/lifekit-hq/lifekit) with
parameterized workspace skills on a VPS (reference: arm64, 15.6 GiB RAM, Debian 13, Tailscale-only,
loopback binds, and one Funnel path for learn-mcp). Its maintainer is Denys; the release line is
pre-1.0 (v0.x).

## Commands

```bash
pre-commit run --all-files                 # THE local gate: exactly what CI's lint job runs
python3 -m venv .venv && .venv/bin/pip install --quiet -r requirements.txt
.venv/bin/python -m pytest compose/container-exporter/tests compose/learn-mcp/tests scripts/quota-share/tests scripts/ops-report/tests scripts/tests   # the CI tests job
(cd compose/notify-relay && node --test)   # notify-relay renderer + route tests (CI runs them in node:22-trixie-slim)
(cd scripts/guard && node --test)          # guard hook + installer tests (same CI image)
bash scripts/check-doc-drift.sh            # README <-> compose service-count parity
```

Deploy is not a laptop command. Every merge to `main` deploys through the CI `deploy` job on the
VPS self-hosted runner (`git reset --hard origin/main && bash scripts/deploy.sh` in
`/srv/lifekit-stack`, as the `lifekit` account). The platform part always runs; the OpenClaw phases
run on a push only when an OpenClaw path changed (`scripts/lib/openclaw-paths.sh`, runbook
"Path-gated OpenClaw deploys"). Manual paths: `workflow_dispatch` on CI, or `scripts/deploy.sh` on
the VPS, which runs everything and is idempotent. Host-level changes use the `denys` account (sudo);
see the README's "VPS users".

## Where truth lives

- Domain words: [CONTEXT.md](CONTEXT.md).
- Compose projects (`compose/` holds `compose`; `openclaw/`, `identity/`, `edge/` and `reminder-bot`
  are their own projects on the VPS): the observability stack, the OpenClaw gateway, Logto and the
  tailnet sign-in gate. Grafana reads provisioning at startup only, so provisioning changes need a
  `deploy.sh` reload after merge. Any other service that reads a mounted config file only at start
  names it in its `lifekit.config-files` label, and the deploy recreates the service when that file changes.
- `scripts/`: `deploy.sh` (idempotent redeploy; sources `deploy-openclaw.sh` and
  `lib/deploy-common.sh`), `bootstrap-vps.sh`, `check-doc-drift.sh`, `host-firewall.sh` (nftables,
  runbook "Host firewall (nftables)"), `docker-builder-gc.sh` and `tmp-scratch-policy.sh` (both need
  an operator step, see the runbook), `memory-audit/`, `quota-share/` (read-only report; see its
  README), `identity/` (scripted Logto admin), `ledger-persona/`.
- `skills/`: Jinja2-templated workspace skills (`{{ user.* }}` placeholders, never personal data).
  `defaults/`: agent workspace defaults (the AGENTS.md contract, modules.yaml, openclaw config).
- Runbooks and specs: [docs/runbook.md](docs/runbook.md), [docs/platform-contract.md](docs/platform-contract.md),
  [docs/secrets.md](docs/secrets.md), [docs/secrets-runbook.md](docs/secrets-runbook.md),
  [docs/openclaw-agent-design.md](docs/openclaw-agent-design.md), [docs/message-format.md](docs/message-format.md)
  (the one owner-notification wire format), [docs/PRIVATE.md](docs/PRIVATE.md) (read before committing).
- The live OpenClaw config (`/srv/openclaw/config/openclaw.json`) has two halves. Platform keys
  (logging, diagnostics, plugin enables, auth rate limit, memory search, inbound hooks, each Telegram
  account's `botToken` as a `${VAR}` or SOPS reference) live in `compose/openclaw-gateway/platform.patch.json`.
  `deploy.sh` compares it with the live file and applies it with `openclaw config patch` only when a
  key differs. The personal half (`agents.entries`, channels, auth profiles, MCP tokens) is host state,
  hand-edited and mirrored to a separate repo; a change that needs it ships as an operator step in
  the PR description. Check keys against the installed schema (`openclaw config schema` inside the
  gateway), not only the docs.
- The agent fleet's design is `docs/openclaw-agent-design.md`. Cron jobs live in the gateway store
  (`cron add`/`edit`), not in the config file; agents are removed with `openclaw agents delete <id>`.
- Official plugins the image does not ship (e.g. diagnostics exporters, the searxng search provider) get
  core capabilities only as a trusted install in the state dir, which the deploy makes at the core
  version for each one in `compose/openclaw-gateway/state-plugins.txt`. A copy baked into the image or
  loaded via `plugins.load.paths` loads untrusted and silently gets nothing.

## Held paths

Their merge waits for the owner's click on the merge card, because each changes secrets, credentials
or sign-ins (the rule in the Gotchas below):

- `secrets/**` and `.sops.yaml`: the SOPS-encrypted env files and their key rules.
- `scripts/secrets/**`: the scripts that set and render secrets.
- `compose/openclaw-gateway/sops-resolver.py` and `compose/openclaw-gateway/install-sops.sh`: the
  SOPS resolver and its installer.
- `compose/identity/**` and `scripts/deploy-identity.sh`: the Logto identity provider and its deploy.
- `compose/edge/traefik/dynamic.yml`: the sign-in gate's routing and auth middleware.
- `compose/openclaw-gateway/mcp-servers/google-workspace*.json`: the Google Workspace connector
  settings, and any `WORKSPACE_MCP_*` setting in `.env.example` or the compose files.

A planned move of secrets into a shared secret store may relocate some of these paths; read that plan before changing them.

## Gotchas

- Deploys hang off push to `main`, not off a release. The VPS tracks `main` continuously; release
  PRs and tags are for the template consumers.
- The release workflows sign in as the `lifekit-release-bot` GitHub App (`RELEASE_APP_ID` variable,
  `RELEASE_APP_PRIVATE_KEY` secret), never `GITHUB_TOKEN`: its pushes fire no workflows, so a release
  PR would never get its checks. The weekly release runs Mondays 00:07 UTC.
- Docker images are not built per pull request (the runner is the production VPS). hadolint lints
  every Dockerfile on every PR, and the images build at deploy. The one exception is
  `.github/workflows/openclaw-rehearsal.yml`, which rehearses the gateway image against a copy of live
  state (`scripts/rehearse-openclaw-bump.sh`) and is not a required check.
- Only the jobs that need the box run on the VPS self-hosted runner (`deploy`, `secrets-gateway-decrypt`,
  `data-flow`). Every other job runs on GitHub-hosted runners.
- hadolint runs at `--failure-threshold error`. Its accepted warning backlog (DL3006, DL4006, DL3016,
  DL3042) prints but does not block; revisit it rather than loosen the threshold.
- lifekit-vps is production: no daemon restart, no data or volume deletion, and no pruning outside the
  installed prune timer.
- Green pull requests merge themselves, except one that changes a held path, or runs a destructive
  migration: it waits for the owner's click. A red pull request never merges without the owner's
  explicit waiver. Dependabot bumps are merged by a human, not by the bot.
- Personal-AI discussions touch personal data. Treat details others share in issues with discretion,
  and keep names, IDs, schedules and account details out of the repo: skills are `{{ user.* }}` templated.
