# Quickstart

This walks you through deploying `lifekit-stack` to one fresh Debian-family VPS. The repository is the platform layer for that one server, not a one-command installer: setting it up is a manual process, and [`docs/runbook.md`](./runbook.md) covers what comes after the first deploy. The [Reference walkthrough](#reference-walkthrough) at the bottom lists the exact host, mesh VPN and chat transport the maintainer runs.

> **Status:** pre-release. Each capability carries a tier (production, experimental or paper) in the [main README](../README.md#status).

## Before you start

You'll need:

1. **A VPS** running Debian (Debian 13 is the reference) that you can reach over SSH, with enough memory for the compose projects. The [Reference walkthrough](#reference-walkthrough) names the host the maintainer runs.
2. **A tailnet account** and an unattended-join auth key for the host. Ephemeral or reusable, your call.
3. **The age key** that decrypts `secrets/`, and the API credentials the services need. [`docs/secrets.md`](./secrets.md) lists them.
4. **A Telegram bot** and your numeric Telegram user ID for the owner allowlist. The Reference walkthrough has the steps.
5. **Anthropic auth:** a Claude CLI login or an Anthropic API key.

## Step 1 — Clone the repository on the host

```bash
git clone https://github.com/lifekit-hq/lifekit-stack.git /srv/lifekit-stack
cd /srv/lifekit-stack
```

## Step 2 — Bootstrap the host

```bash
sudo TAILSCALE_AUTH_KEY=<auth-key> TAILSCALE_HOSTNAME=<host-name> ./scripts/bootstrap-vps.sh
```

The script installs what is missing: Docker, the Tailscale client, the nftables host firewall and the directories the stack writes to. It changes nothing destructive, so re-running it is safe. Set `RUNNER_REG_TOKEN` as well if you want it to install the GitHub Actions self-hosted runner that runs the `deploy` job. It gets the label `lifekit-deploy`, which the deploy jobs ask for; a runner you registered yourself needs that label too ([`runbook.md`](./runbook.md) "Runner lanes").

## Step 3 — Render the environment file

Restore the age key that decrypts `secrets/`, then render the compose projects' env files from the encrypted secrets:

```bash
./scripts/secrets/render-stack-env.sh
```

The script writes one file per compose project, `/srv/lifekit-secrets/env/<project>.env`, each holding only the keys that project reads (`scripts/secrets/env-files.txt`). The files are readable by the deploy account and mounted into no container.

## Step 4 — Deploy

```bash
./scripts/deploy.sh
./scripts/deploy-openclaw.sh
```

Both deploys are idempotent. `deploy.sh` deploys the platform, identity and edge; `deploy-openclaw.sh` deploys OpenClaw. On a host with no OpenClaw deploy yet, its phases run in full. Once the deploy is green, the steps after the first deploy (sign-in, Funnel paths, first checks) are in [`docs/runbook.md`](./runbook.md).

## Updating

Every merge to `main` deploys through the `deploy` and `deploy-openclaw` workflows on the host's self-hosted runner, so an updated host needs no manual step. To deploy by hand, run the same commands as the jobs:

```bash
cd /srv/lifekit-stack
git pull --ff-only
./scripts/deploy.sh
./scripts/deploy-openclaw.sh
```

[`docs/runbook.md`](./runbook.md) covers rollbacks and the OpenClaw upgrade procedure.

## Troubleshooting

See [`docs/runbook.md`](./runbook.md) for common issues: failed mesh-VPN joins, OpenClaw not starting, chat-transport silence, and the rest.

## Getting help

- [GitHub Issues](https://github.com/lifekit-hq/lifekit-stack/issues): bugs and feature requests.
- [OpenClaw docs](https://docs.openclaw.ai/): for runtime-specific questions.

## Reference walkthrough

The exact provider and tooling combination the maintainer runs and tests against. Each of these is a swap-point via the adapter ports in [`docs/architecture.md`](./architecture.md#2-adapter-pattern-for-every-replaceable-component); the rest of the stack doesn't know or care which provider sits behind the port.

### Host — arm64 VPS

An arm64 VPS (10 vCPU / 15.6 GiB RAM), Debian 13. Provision it through your provider's console or CLI, with your SSH key, then run through Steps 1 to 4 above.

### Mesh VPN — Tailscale

[Tailscale](https://tailscale.com/), with an [auth key](https://login.tailscale.com/admin/settings/keys) (ephemeral or reusable, your call). `bootstrap-vps.sh` reads the key from `TAILSCALE_AUTH_KEY` and joins the host to your tailnet headlessly.

### Chat transport — Telegram

Telegram long-polling: the gateway dials out to Telegram, so no inbound webhook is needed.

- DM [@BotFather](https://t.me/BotFather), send `/newbot`, choose a name. Save the token.
- DM [@userinfobot](https://t.me/userinfobot) to get your own numeric Telegram user ID. Save it; it becomes the owner allowlist.

That is the full tested path. Other hosts, mesh VPNs and chat transports are not officially supported in v0.x.
