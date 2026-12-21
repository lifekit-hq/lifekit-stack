# lifekit-stack

Personal AI stack on your own VPS: OpenClaw and lifekit in Docker Compose, reached over your tailnet.

`lifekit-stack` is a starter template that deploys a personal-AI environment to a fresh VPS in about 15 minutes. It runs [OpenClaw](https://openclaw.ai/), the runtime gateway, and [lifekit](https://github.com/lifekit-hq/lifekit), the framework that owns your `~/.life/` knowledge layer, with workspace skills, Docker Compose and one bash bootstrap script. Nothing is exposed publicly except one opt-in Tailscale Funnel path for learn-mcp; the stack only dials out.

The service inventory, monitoring, the VPS accounts and the reference deployment are in [`docs/stack-reference.md`](./docs/stack-reference.md). The adapter ports that make each component swappable are in [`docs/architecture.md`](./docs/architecture.md).

## Install

Have these ready before you start the wizard:

- **A VPS.** Any Debian or Ubuntu 24.04+ host with at least 2GB RAM. The [reference deployment](./docs/stack-reference.md#reference-deployment) names the host the maintainer tests against.
- **A mesh-VPN account** with an unattended-join auth key.
- **A chat-transport bot** that supports long-polling (or webhook) delivery, plus your own user ID for the owner allowlist.
- **Anthropic auth.** Either an active Claude CLI login (`claude login`) or an API key.
- **Optional:** an OpenAI API key (Codex CLI integration) and provider keys for the finance skills.

```bash
git clone https://github.com/lifekit-hq/lifekit-stack.git
cd lifekit-stack
lifekit init-stack
```

The wizard prompts for tokens and identity, generates the configs, bootstraps the VPS, starts the stack and verifies a Telegram round-trip. The copy-paste walkthrough for the tested combination is [`docs/quickstart.md`](./docs/quickstart.md).

## Usage

To update a running stack:

```bash
cd lifekit-stack
git pull
lifekit init-stack --target <your-host>   # idempotent: reapplies templates and restarts services
```

The wizard saves your choices to `wizard.yaml` on the first run, so re-runs are non-interactive. When it works, your chat transport answers and the dashboard is reachable on your tailnet.

## Services

Compose project `compose` ([`compose/docker-compose.yml`](./compose/docker-compose.yml)) defines these services. OpenClaw, identity and edge run as their own compose projects; the reference lists them.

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
