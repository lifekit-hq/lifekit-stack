# lifekit-stack

The platform layer for one self-hosted VPS: a bash bootstrap, Docker Compose projects and deploy scripts that run the OpenClaw gateway, sign-in, notifications, metrics, logs and alerting on that box.

## What this repository is

`lifekit-stack` is the code for the server that runs a personal-AI setup. It is reachable only over a tailnet, apart from opt-in Tailscale Funnel paths, and it only dials out. The repository is public so the setup can be read and reused; it is not a one-command installer.

It holds four things:

- **Platform services** in `compose/`: notifications, metrics, logs, traces, alerting, container facts and the edge sign-in gate that every product on the box shares.
- **The OpenClaw gateway** and its agent fleet, in `compose/openclaw/` and `compose/openclaw-gateway/`, with the defaults and workspace skills they load from `defaults/` and `skills/`.
- **Host scripts** in `scripts/`: the one-time bootstrap, the idempotent deploy, the secrets renderer, the firewall, backups and the doc-drift check.
- **Docs** in `docs/`: the reference deployment, the runbook, the secrets procedures and the adapter architecture.

The reference deployment is an arm64 VPS running Debian 13. [`docs/stack-reference.md`](./docs/stack-reference.md) lists its services, accounts and budgets. [`docs/architecture.md`](./docs/architecture.md) explains the design boundaries.

## Compose projects

Each directory under `compose/` is a Docker Compose project with its own file and name, so each deploys and restarts on its own.

| Project | What it runs |
| --- | --- |
| `compose` | The platform services in the table below. |
| `openclaw` | The OpenClaw gateway, its CLI, the Google Workspace MCP service, the search service and the browser. |
| `identity` | The Logto identity provider. |
| `edge` | Traefik and oauth2-proxy: the tailnet sign-in gate in front of the web services. |
| `reminder-bot` | The reminder bot. |
| `learn-mcp`, `memory-mcp` | MCP connectors for the learning and memory tools. |
| `wger` | A self-hosted workout manager. |
| `bugsink` | The error tracker every kept project reports to, and the door that sends each new or returning problem to the Infinitary Inbox. |

## Install

Setting this up is a manual process. Read the runbook first, and expect to adapt it to your own accounts and hosts.

You need:

- A fresh Debian-family VPS that you can reach over SSH.
- A tailnet account and an unattended-join auth key for the host.
- The age key that decrypts `secrets/`, and the API credentials the services need. [`docs/secrets.md`](./docs/secrets.md) lists them.

Then, on the host:

```bash
git clone https://github.com/lifekit-hq/lifekit-stack.git /srv/lifekit-stack
cd /srv/lifekit-stack
sudo TAILSCALE_AUTH_KEY=<auth-key> TAILSCALE_HOSTNAME=<host-name> ./scripts/bootstrap-vps.sh
# Restore the age key, then render the env files from the encrypted secrets:
./scripts/secrets/render-stack-env.sh
./scripts/deploy.sh
./scripts/deploy-openclaw.sh
```

`bootstrap-vps.sh` is idempotent: it installs what is missing and changes nothing destructive. [`docs/runbook.md`](./docs/runbook.md) covers the steps after the first deploy.

## Usage

Every merge to `main` deploys through jobs on the host's self-hosted runner: the platform, OpenClaw and each product project in their own workflows. A manual run of `./scripts/deploy.sh` on the host does the platform's work and is safe to repeat; `./scripts/deploy-openclaw.sh` does OpenClaw's. OpenClaw phases run only when a path they depend on changed; its checks run every time. [`docs/runbook.md`](./docs/runbook.md) covers rollbacks and the OpenClaw upgrade procedure.

## Services

Compose project `compose` ([`compose/docker-compose.yml`](./compose/docker-compose.yml)) defines these services. OpenClaw, identity and edge run as their own compose projects, and so do `wger`, `learn-mcp`, `memory-mcp`, `bugsink` and `reminder-bot`, each deployed by its own workflow so one project's failed deploy never turns another's red; the reference lists them.

| Service | Role |
| --- | --- |
| `notify-relay` | The one renderer of owner notifications, sent to Telegram. |
| `prometheus` | Box-level metrics, 30 days of retention. |
| `loki` | Structured logs, about 7 days. |
| `grafana` | Dashboards and the provisioned alert rules. |
| `otel-collector` | OTLP receiver that fans traces, metrics and logs out to Tempo, Prometheus and Loki. |
| `tempo` | Trace storage, 7 days. |
| `people-serve` | The people tool as a JSON API. Off by default (`people` profile). |
| `container-exporter` | The Docker daemon's facts about every container, as Prometheus metrics. |
| `node-exporter` | Host memory, disk and textfile metrics. |

## Status

**Pre-release.** Active development; not yet ready for general adoption. Each capability carries one tier: production (in real use), experimental (built and working, little use) or paper (specified, not built).

| Capability | Tier |
| --- | --- |
| Platform stack: notifications, metrics, logs, traces and alerting (`compose/`) | production |
| OpenClaw gateway and its MCP services (`compose/openclaw/`) | production |
| Identity provider and tailnet sign-in gate (`compose/identity/`, `compose/edge/`) | production |
| People tool (`people-serve`) | experimental |
| Workspace skills (`skills/`) | experimental |

## Contributing

Issues and pull requests are welcome. See the [contributing guide](./.github/CONTRIBUTING.md) and the [code of conduct](https://github.com/lifekit-hq/.github/blob/main/CODE_OF_CONDUCT.md). Setups outside the [reference deployment](./docs/stack-reference.md#reference-deployment) are not officially supported in v0.x.

## License

[MIT](./LICENSE) © 2026 Denys Sychov.
