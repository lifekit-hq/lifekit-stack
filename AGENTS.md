# lifekit-stack — Claude Context

Reference deployment for a personal-AI stack: bash bootstrap + Docker Compose that put
[OpenClaw](https://openclaw.ai/) + [lifekit](https://github.com/lifekit-hq/lifekit) + parameterized
workspace skills on a fresh VPS (reference: arm64 VPS with 15.6 GiB RAM, Debian 13, Tailscale-only, loopback
binds — no public ingress but learn-mcp's one Funnel path). Maintainer: Denys. Pre-release v0.x.

| Piece | What | Where it runs |
| --- | --- | --- |
| `compose/` | `docker-compose.yml` (compose project `compose`) + Dockerfiles: notify-relay, plus the box observability stack (prometheus, loki, grafana, node-exporter, otel-collector, tempo) and its `observability/` config — datasources, dashboard providers, and the **provisioned alert rules**. New observability services join both `default` and the external `lifekit-shared` network only if a cross-project caller needs them (otherwise `default` alone); Grafana provisioning (alerting, datasources) needs a `deploy.sh` reload after merge since Grafana reads it at startup only. Any other service that reads a mounted config file only at start names it in its `lifekit.config-files` label, and the deploy recreates the service when that file changes. `openclaw/docker-compose.yml` is compose project `openclaw`: openclaw-gateway, openclaw-cli (profile `cli`), google-workspace-mcp; the gateway container is `openclaw-openclaw-gateway-1`, found in scripts by compose labels. `identity/docker-compose.yml` is compose project `identity`: logto + its postgres, the org identity provider (`docs/runbook.md` "Identity provider (Logto)"). `edge/docker-compose.yml` is compose project `edge`: traefik + oauth2-proxy, the tailnet sign-in gate in front of the dashboard (`docs/runbook.md` "Tailnet sign-in gate"), and of the OpenClaw gateway once its trusted-proxy cutover has run (`scripts/openclaw-sso.sh`, runbook "OpenClaw behind the sign-in gate"; Prometheus and finance-sentry reach the gateway through the edge in either mode). | The VPS, as compose projects `compose`, `openclaw`, `identity`, `edge` and `reminder-bot` |
| `scripts/` | `bootstrap-vps.sh` (host setup), `deploy.sh` (idempotent redeploy; the platform phases, sourcing `deploy-openclaw.sh` for the OpenClaw phases and `lib/deploy-common.sh` for shared helpers), `check-doc-drift.sh`, `docker-builder-gc.sh` (Docker BuildKit cache cap — writes `/etc/docker/daemon.json`, needs an operator restart to apply, see `docs/runbook.md` "Applying the Docker builder cache cap"), `tmp-scratch-policy.sh` (masks the tmpfs `/tmp` mount unit so build/session scratch lives on disk + a daily sweep that retires only scratch nothing holds — operator live-cutover in `docs/runbook.md` "Moving /tmp off RAM"), `host-firewall.sh` (nftables baseline, one table `inet lifekit`; `deploy.sh` only reports drift, the live cutover is an operator timed-rollback step in `docs/runbook.md` "Host firewall (nftables)"), `memory-audit/` (weekly vault audit wrapper run by `lifekit-vault-audit.timer`; audit logic lives in the vault `bin/`, runbook "Weekly vault audit (host timer)"), `quota-share/` (read-only report: shares quota-axi's account % across consumers by logged Claude Code session usage — see `scripts/quota-share/README.md`), `identity/` (scripted Logto admin through the `firstmate-ops` machine-to-machine app, rehearsed on a throwaway Logto — `docs/runbook.md` "Logto admin through the Management API"), `ledger-persona/` (composes the Ledger agent's persona from finance-sentry at the commit in its `PIN` file; `deploy.sh` runs `install` then `check` after each deploy — `docs/runbook.md` "Ledger persona from finance-sentry"), sync tooling | The VPS |
| `skills/` | Jinja2-templated workspace skills (`{{ user.* }}` substitutions — never baked personal data) | OpenClaw workspace |
| `defaults/` | Agent workspace defaults (AGENTS.md contract, modules.yaml, openclaw config) | OpenClaw workspace |

## Commands

```bash
pre-commit run --all-files                 # THE local gate — exactly what CI's lint job runs
python3 -m venv .venv && .venv/bin/pip install --quiet -r requirements.txt
.venv/bin/python -m pytest compose/container-exporter/tests compose/learn-mcp/tests scripts/quota-share/tests scripts/ops-report/tests scripts/tests   # the CI tests job
(cd compose/notify-relay && node --test)   # notify-relay renderer + route tests; CI runs them in node:22-trixie-slim
node --test scripts/guard                  # guard hook + installer tests (same CI image)
bash scripts/check-doc-drift.sh            # README <-> compose service-count parity
```

Deploying is **not** a laptop command: every merge to `main` deploys via the CI `deploy` job on the
VPS self-hosted runner (`git reset --hard origin/main && bash scripts/deploy.sh` in
`/srv/lifekit-stack`, as the `lifekit` account). The platform part always runs; the OpenClaw
phases run on a push only when an OpenClaw path changed (`scripts/lib/openclaw-paths.sh`, see
`docs/runbook.md` "Path-gated OpenClaw deploys"). Manual path: `workflow_dispatch` on CI, or run
`scripts/deploy.sh` on the VPS directly — both run everything; it is idempotent. Host-level changes use the `denys`
account (sudo); see README "VPS users".

The live OpenClaw config (`/srv/openclaw/config/openclaw.json`) has two halves. Platform keys
(logging, diagnostics, plugin enables, gateway auth rate limit, memory search, inbound
hooks, each Telegram account's `botToken` - secrets there are `${VAR}` references resolved from
the env file, or, `botToken` only, a SOPS exec SecretRef resolved live (docs/secrets.md) - never
values) live in `compose/openclaw-gateway/platform.patch.json`: `deploy.sh` compares it with the
live file, applies it with `openclaw config patch` only when a key differs, and recreates the
gateway only when the CLI's apply hint says the changed keys need it — a new platform key goes
there, never in a PR body. The personal half (`agents.entries`, `channels` other than each
account's `botToken`, auth profiles, MCP tokens) stays host
state, hand-edited and only mirrored to a separate repo; a change that needs it ships as an
operator step (an `openclaw config patch` snippet) in the PR description. Removing an agent is
`openclaw agents delete <id>` (config patch refuses to drop roster entries; the delete also takes
its bindings and its system-owned `skill-collection-review-<id>` cron); routing is
`agents bind`/`unbind`; cron jobs live in the gateway store (`cron add`/`edit`), not the file.
The agent fleet's design is `docs/openclaw-agent-design.md`. Check keys against the
installed schema (`openclaw config schema` inside the gateway), not just docs.openclaw.ai. Official
plugins the image does not ship (e.g. diagnostics exporters, the searxng search provider) only
get core capabilities as a trusted install in the state dir, which the deploy makes at the core
version for each one in `compose/openclaw-gateway/state-plugins.txt`; a copy baked
into the image or loaded via `plugins.load.paths` loads untrusted and silently gets nothing.

## Mandatory gates (every PR, no soft-fail)

- **Lint** = `pre-commit run --all-files`: gitleaks (secrets), hygiene hooks, yamllint,
  shellcheck, hadolint (`--failure-threshold error`), ruff + ruff-format, doc-drift.
- **Gitleaks full-history scan** (OSS binary, pinned to the pre-commit rev).
- **Tests**: the container-exporter, learn-mcp, quota-share, ops-report and platform-contract pytest suites, plus the
  notify-relay and guard-hook (`scripts/guard`) `node:test` suites (the memory-audit logic moved to the vault `bin/` on 2026-09-14 -
  shellcheck covers its wrapper). Owner notifications have one wire format,
  [`docs/message-format.md`](./docs/message-format.md): notify-relay is the only renderer, and
  the Grafana dead-man rules and Kit's one-shot notices are the named exemptions.
- **Platform contract** (deploy-time, not CI): every compose service carries `lifekit.contract` labels
  (`v1` or `none`), or `deploy.sh` stops before `up`; a `v1` service that fails an enforced item
  at runtime turns the deploy red. No waivers - fix the service, or add the item to `ENFORCED`
  only with the platform piece it needs - except the single temporary per-service label exception,
  removed once that service renames its label. See [`docs/platform-contract.md`](./docs/platform-contract.md).
- **Doc drift** (a step in CI's `lint` job): README service table must match `compose/docker-compose.yml`.
- Privacy is a gate too: read [`docs/PRIVATE.md`](./docs/PRIVATE.md) before committing — gitleaks
  catches secrets, the human pass catches personal context. Skills must be `{{ user.* }}`
  templated; no names, IDs, schedules, or account details in the repo, ever.

## Conventions (ecosystem-standard)

- **Branch**: `<type>/<issue#>-<slug>` (e.g. `fix/94-deploy-abort-banner`); create via
  `gh issue develop <n>`.
- **Commits / PR titles**: conventional commits — release-please parses them into the CHANGELOG.
  Scope = area: `fix(deploy): …`, `feat(skills): …`, `feat(memory-audit): …`.
- **PRs**: body says what + why and carries a **Validation** section; squash-merge.
- **Issues**: imperative title, no priority prefix — priority lives in the `P1`/`P2` label. P1
  issues carry traceability → acceptance criteria → shape; P2/P3 stay one-liners until promoted.
- **Milestones**: `M<n> — <outcome>`, named for the outcome, never a date.
- **Releases**: release-please maintains the release PR (version + CHANGELOG); the Weekly Release
  workflow merges it Mondays 08:00 UTC (or dispatch manually for "release now").
- Main is protected in spirit: all changes land via squash-merged PR.
- Only `README.md` and `CLAUDE.md` belong at the repo root — durable docs go to `docs/`
  (tool-managed files are the exception: `CHANGELOG.md` + `version.txt` are release-please's,
  `LICENSE` stays, dotfiles/tool configs are fine).

### Gold-standard divergences

- **Deploys hang off push-to-main, not release-created.** This repo *deploys* (the maintainer's
  VPS tracks `main` continuously); releases exist for template consumers — version + CHANGELOG
  cadence — not as the deploy trigger. The release workflows act as the `lifekit-release-bot`
  GitHub App (`RELEASE_APP_ID` variable + `RELEASE_APP_PRIVATE_KEY` secret), never
  `GITHUB_TOKEN`, so the release PR gets its CI and its merge deploys like any other main push.
- **No build gate in CI.** Docker images are not built per-PR (the runner is the 15.6 GiB production
  VPS); hadolint lints every Dockerfile on every PR, and the images build at deploy. The one
  exception is `.github/workflows/openclaw-rehearsal.yml`: path-gated to same-repo PRs touching
  `compose/openclaw-gateway/Dockerfile` or the rehearsal script, non-required, and it builds and rehearses that image
  against a copy of live state via `scripts/rehearse-openclaw-bump.sh`.
- **Only the CI jobs that need the box run on the VPS self-hosted runner** (`deploy`,
  `secrets-gateway-decrypt`, `data-flow`); lint, `pytest` and the other test jobs run on
  GitHub-hosted runners. The release workflows run on GitHub-hosted runners too, matching
  finance-sentry's shape.
- **hadolint at `--failure-threshold error`**: accepted warning backlog (DL3006/DL4006/DL3016/
  DL3042) on working prod images — warnings print but don't block; revisit rather than loosen.
- **No repo-local CODE_OF_CONDUCT.md** — the org default in
  [lifekit-hq/.github](https://github.com/lifekit-hq/.github) applies. Extra house rule for this
  repo: personal-AI discussions touch personal data — treat details others share in issues with
  discretion.
- lifekit-vps is production: no daemon restart, no data or volume deletion, no pruning outside the installed prune timer.
- Green PRs merge themselves, except a merge that changes secrets, credentials or sign-ins, or runs a destructive migration: it waits for Denys's click on the merge card. A red PR never merges without Denys's explicit waiver. The exceptions are the release PR, merged by the Weekly Release workflow on Mondays, and Dependabot bumps, which a human merges (`.github/dependabot.yml`).

## Maintaining this file

Keep this file for knowledge useful to almost every future agent session in this project.
Do not repeat what the codebase already shows; point to the authoritative file or command instead.
Prefer rewriting or pruning existing entries over appending new ones.
When updating this file, preserve this bar for all agents and keep entries concise.
