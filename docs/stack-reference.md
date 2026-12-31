# lifekit-stack reference

> The platform layer for one self-hosted VPS that runs a personal-AI setup. It was built against the [lifekit](https://github.com/lifekit-hq/lifekit) framework, now archived.

`lifekit-stack` is the code for that server. It holds these parts:

- **[OpenClaw](https://openclaw.ai/)** — the runtime gateway (the `RuntimeGateway` adapter port). Chat bot, voice, scheduled briefs, conversational agent, workspace skills.
- **[lifekit](https://github.com/lifekit-hq/lifekit)** — the archived Python framework this stack was built against. Nothing here installs it.
- **Workspace skills** — parameterized skill templates (`{{ user.* }}` placeholders, never personal data) in [`skills/`](../skills/).
- **Docker Compose + a single bash bootstrap script** — infrastructure-as-code. Reproducible from `git clone`.
- **Mesh-VPN + loopback-only** — no public ingress but two opt-in Tailscale Funnel paths (learn-mcp, the study coach's connector, and memory-mcp, the chat apps' connector), no domain, no TLS to manage. Outbound long-polling only.

The design is provider-neutral by construction: every swappable component sits behind an adapter port — `RuntimeGateway`, `BuildEngine`, `Sandbox`, `LocalLLM` — documented in [`docs/architecture.md`](./architecture.md). The [Reference deployment](#reference-deployment) section below names the exact tested combination, but each component is a swap-point, not a hard requirement.

Autonomous build/agent workloads (swarm and similar) are explicitly **not** sibling containers here — when they land in a future release, they run *inside* a NemoClaw sandbox spawned per invocation by OpenClaw. See [`docs/architecture.md`](./architecture.md) for the boundary.

## Status

**Pre-release.** Active development. Not yet ready for general adoption; first cohort of users coming soon. Watch the repo or open an issue if you'd like a heads-up.

## Services

[`compose/docker-compose.yml`](../compose/docker-compose.yml), compose project `compose`, defines the services below. OpenClaw's five services run as their own compose project, `openclaw` (see [OpenClaw services](#openclaw-services)). `devclaw-mcp` and the former `devclaw-sandbox` build image moved to the devclaw repo (devclaw spec 005), so they no longer appear below; the `ops-agent` watchdog that used to be built here was retired on 2026-09-06 in favour of the observability stack's alert rules. All long-running services inherit the `x-policy` anchor (see [Uniform service policy](#uniform-service-policy)). The tables name a Docker Hub image without its tag: the compose file pins it, and Dependabot proposes its updates (`docs/runbook.md`, "Updating images (Dependabot)"). Images from other registries keep their tag here, bumped by hand with the compose file.

| Service | Image | Role |
| --- | --- | --- |
| `notify-relay` | `notify-relay:local` (built from `compose/notify-relay/`) | The one renderer of owner notifications: producers `POST /notify` a JSON envelope ([`docs/message-format.md`](./message-format.md)) and it sends Telegram HTML via direct Bot API call. Internal-only on `:8090`. |
| `prometheus` | `prom/prometheus` | Box-level metrics: scrapes finance-sentry's API, the gateway's `/api/diagnostics/prometheus` (bearer token from the `openclaw_gateway_token` compose secret), the observability stack's own `/metrics` - Grafana, Prometheus itself, Loki, Tempo, otel-collector - and the edge's Traefik and oauth2-proxy metrics. 30d / 5GB retention. Loopback `:9090`. |
| `loki` | `grafana/loki` | Structured logs from finance-sentry (fire-and-forget push) and every container's console output via `otel-collector`. ~7d retention, 31d for the Grafana dashboard-opens stream the monthly census counts (`docs/metrics-census.md`). Loopback `:3100`. |
| `grafana` | `grafana/grafana` | Dashboards (this repo's `lifekit` provider: Box at a glance and Claude Code usage, `docs/metrics-census.md`) and the **provisioned alert rules** in `compose/observability/grafana/provisioning/alerting/` — Telegram straight from Grafana, no relay in the path. Loopback `:3000`, fronted by Tailscale Serve. Iframe embedding is allowed only for the single origin in `GRAFANA_EMBED_ORIGIN` (CSP `frame-ancestors`; optional - when unset, deploy derives it from the host's tailnet name and the dashboard's served HTTPS port, and if that fails it stays `'none'`); anonymous access stays off. Optional sign-in through the org identity provider (`GRAFANA_OIDC_ENABLED`, off by default; `docs/runbook.md` "Grafana sign-in through Logto"). |
| `otel-collector` | `otel/opentelemetry-collector-contrib` | OTLP receiver (`:4317` gRPC, `:4318` HTTP) — apps export traces here, the batch processor fans them into Tempo; OTLP metrics (Claude Code's built-in export, `docs/runbook.md` "Claude Code OpenTelemetry") are stamped with their arrival time and go through `deltatocumulative` (so concurrent sessions writing one stream lose no point) to a Prometheus exporter on `:8889`, which the `prometheus` job `otel-collector-metrics` scrapes. Also tails every container's Docker json-file log (`/var/lib/docker/containers`, read-only; offsets in the `otel_filelog_state` volume) and ships it to Loki's OTLP endpoint for crash forensics, together with OTLP logs (Claude Code's events), bounded by a `memory_limiter`. Also serves its own `/metrics` on `:8888` (`service.telemetry.metrics.address` bound to `0.0.0.0`, otherwise loopback-only inside the container) for the `prometheus` scrape job. Same cross-project seam as `loki`/`prometheus`: joins `default` and `lifekit-shared` so finance-sentry-api can reach it. Internal-only except loopback `127.0.0.1:4318`, published for host-side Claude Code sessions. |
| `tempo` | `grafana/tempo` | Trace storage, local backend on a project volume. Retention bounded at `compactor.block_retention: 168h` (7d) — the disk was 83% full at grounding time. Internal-only, no host ports; Grafana reaches it at `tempo:3200`. |
| `people-serve` | `people-serve:local` (built from `compose/people-serve/`) | The people tool (`scripts/people/`) as a JSON API for the lifekit-dashboard People page: invite, resend and status, the owner's email recorded in the Logto admin ledger. **Off by default**: it sits behind the `people` compose profile, so the merge deploy never starts it; turning it on is a runbook step (`docs/runbook.md` "People serve"). Reached only over the internal `lifekit-people` network that the dashboard joins; holds the Logto, Tailscale and SMTP credentials so the dashboard holds none. |
| `container-exporter` | `container-exporter:local` (built from `compose/container-exporter/`) | The Docker daemon's own facts about **every** container on the box - running, restart count, health, exit code, memory, swap, CPU time - as Prometheus metrics, each labelled with its image. The one signal the `box` alert rules read, whichever repo owns the container. Read-only socket access as `nobody` + the docker group; internal-only on `:9417`. |
| `node-exporter` | `prom/node-exporter` | Host metrics - root filesystem free space and memory (filesystem, meminfo, loadavg, pressure and cpu collectors; the rest stay disabled, and the last three were restored with the disk-budget work after the metrics census, `docs/metrics-census.md`, dropped them), the signal that was missing when the box hit 85% used unnoticed, plus the textfile collector for host timers (`scripts/host-gauge/lifekit-gauges.sh` is one collector on one 5-minute timer - `docs/runbook.md` "Host textfile gauges" - and writes the shared Claude account's remaining quota per window and its runway, and each consumer's share of it hourly; `/tmp` size and available bytes, since `/tmp` is tmpfs and node-exporter's own filesystem collector excludes tmpfs; RAM for the operator sessions, CI runners and OS groups; `host_unit_active` / `host_unit_failed` per host systemd unit - the CI runners, tailscaled, docker, containerd, cron, unattended-upgrades, each lifekit timer's service and the memory-sync, memory-rotate, learnharness-sync and media-prune services - read by the *host systemd unit is down or failed* warning and, for the timers, the *host timer has failed or stopped for 2 hours* page; `weekly_release_blocked` per lifekit-hq repo from the admin account's `gh` login, read by the *Weekly Release stopped without merging* alert; `lifekit_component_behind` per installed component (its install stamp against `origin/main`, read by `scripts/release-gauge/installed-behind.sh` - `docs/runbook.md` "Installed components behind main"); and the daily unrouted check's last clean run and the intake door's oldest spooled hand-off, read by the *daily unrouted check has not succeeded for 26 hours* and *intake hand-off has waited in the spool for over 6 hours* alerts - `docs/runbook.md` "Daily unrouted check" and "Intake door"; `scripts/ledger-drift/` writes `ledger_finance_drift_file` per file in the finance agent's auto-memory dir or outside its workspace allowlist every 5 minutes, read by the *Ledger finance drift* alert - `docs/runbook.md` "Ledger finance drift"; `scripts/ready-gauge/` writes `lifekit_ready{project,service}` from each service's declared `lifekit.contract.ready` path every 5 minutes, read by the *service not ready* alert - `docs/runbook.md` "Readiness alert"; `scripts/capability-gauge/` writes `lifekit_capability_declared` / `lifekit_capability_ok{capability,agent,mechanism}` hourly from one smoke per capability in the register, read by the box dashboard's Capabilities table - `docs/runbook.md` "Capability gauge"; Prometheus keeps only the names a reader uses, `docs/metrics-census.md`; all are systemd timers installed by `bootstrap-vps.sh` Read-only root mount. Loopback `:9100`. |

### Uniform service policy

Every service merges the `x-policy` anchor at the top of `compose/docker-compose.yml` (`compose/openclaw/docker-compose.yml`, `compose/identity/docker-compose.yml` and `compose/edge/docker-compose.yml` carry the same anchor):

- `init: true`
- `restart: on-failure:5` — restart loop circuit-breaker; gives up after 5 consecutive failures instead of pinning a CPU forever. Overridden to `unless-stopped` for `openclaw-gateway` (the reason is commented in `compose/openclaw/docker-compose.yml`).
- `logging.driver: json-file` with `max-size: 50m` and `max-file: 3` — caps each service's on-disk log footprint at ~150MB. The daemon's `log-opts` (`scripts/docker-builder-gc.sh`) set the same cap for every container on the box, and a `tag` of the container's name, which Loki's `service_name` label carries.
- `deploy.resources.limits.memory: 1g` — per-service ceiling. Most services override it with their own limit; the compose files are the source for each value. Every service, profile-gated ones included, must resolve to a limit (a container without one reports the host's total RAM as its limit, which breaks any memory-share signal); `scripts/tests/test_memory_limits.py` fails when one does not.
- `deploy.resources.limits.pids: 256` — per-service process cap, sized per service in the compose files like the memory limit.
- `cap_drop: [ALL]` and `security_opt: [no-new-privileges:true]` — no service gets a capability back; each runs as its image's non-root user (otel-collector is the one root process, for the Docker log files it tails). Services also set `read_only: true` where they can; the compose files comment each one that does not.

Rationale lives in the [2026-05-20 VPS-freeze postmortem](#) — an unbounded log + no memory cap on a runaway agent loop ate the disk and pinned RAM until the host froze. The host also gained a `/swapfile` as a second line of defense: `scripts/bootstrap-vps.sh` creates a 4 GiB one on a fresh host (skipped when `/swapfile` is already active), and the reference host currently runs 8 GiB (see [`docs/resource-budget.md`](./resource-budget.md)).

## OpenClaw services

[`compose/openclaw/docker-compose.yml`](../compose/openclaw/docker-compose.yml) runs as its own compose project, `openclaw`, so OpenClaw deploys and recreates apart from the platform. The gateway joins the external `lifekit-shared` network (the cross-project seam, which `deploy.sh` and `deploy-openclaw.sh` create) next to its project's own `default`, so it still reaches notify-relay, otel-collector and the product MCP servers, the internal `openclaw-ingress` network, where the edge's Traefik reaches it, the internal `wger-gateway` network, shared only with wger's nginx for Kit's wger client (`docs/runbook.md` "Kit and wger"), and the `openclaw-browser` network (bridge `lifekit-browser`), shared only with the browser container (`docs/runbook.md` "The browser container"): Prometheus scrapes it through the edge (`compose/edge/traefik/openclaw.yml`). `docs/runbook.md` "OpenClaw behind the sign-in gate" puts the OpenClaw dashboard behind the tailnet sign-in, with the phone app's path unchanged. Scripts find the gateway container (`openclaw-openclaw-gateway-1`) by its compose labels. `docs/runbook.md` "The OpenClaw compose project: cutover and rollback" covers the move.

| Service | Image | Role |
| --- | --- | --- |
| `openclaw-gateway` | `lifekit-openclaw:local` (built from `compose/openclaw-gateway/`) | Runtime gateway — channels, cron, skills, agent. Loopback bind on `127.0.0.1:18789` (not published once behind the sign-in gate). |
| `openclaw-cli` | `lifekit-openclaw:local` | Same image as the gateway, joined into its network and PID namespaces via `network_mode: service:openclaw-gateway` and `pid: service:openclaw-gateway` (the PID namespace keeps a cli command from reclaiming the running gateway's state lock; runbook, "openclaw-cli shares the gateway's PID namespace"). Used for one-shot `openclaw <command>` invocations against the gateway. **On-demand only** — gated behind the `cli` compose profile so `docker compose up -d` does not start it. Invoke from `compose/openclaw/` via `docker compose --profile cli run --rm openclaw-cli <command>` (preferred) or `docker compose --profile cli up -d openclaw-cli` for a persistent session. |
| `google-workspace-mcp` | `ghcr.io/taylorwilsdon/google_workspace_mcp:2.1.0` | Single-user MCP bridge to Gmail/Drive/Calendar/Docs/Sheets/Tasks. Internal-only (`expose: "8000"`, no host port); reached by the gateway via compose DNS at `http://google-workspace-mcp:8000/mcp/`. Kit's personal connector (the owner's account). Read-only except for two write tools, `send_gmail_message` and `manage_event` (`WORKSPACE_MCP_PERMISSIONS` + `WORKSPACE_MCP_DISABLED_TOOLS`): no draft, label, Drive, Docs or Sheets write tools and no other calendar writer, the gateway's `mail-gate` plugin refuses a send the owner did not tap Send for (`docs/runbook.md`, "Mail gate"), and every send and every calendar write pings the owner (`agent-mail-sent` and `agent-calendar-write` alerts). `manage_event` also updates, deletes and answers invitations, and is Kit's alone: every other agent's entry denies it (the reader's cap does not grant it), proved by `scripts/calendar-deny-canary/run.sh`. Fleet Drive writes go through `google-workspace-mcp-fleet` below. See `docs/google-mcp-setup.md`. |
| `google-workspace-mcp-fleet` | `ghcr.io/taylorwilsdon/google_workspace_mcp:2.1.0` | The fleet's own Google identity: a second instance of the same server, signed in as the fleet Gmail account with an OAuth client in the fleet's own Cloud project. Internal-only (`expose: "8000"`, no host port). Drive only, create only (`create_drive_folder`, `create_drive_file`; edit, share, copy and the three `import_to_google_*` tools are blocked by name); every fleet Drive write goes through it, so Kit's connector above is read-only for Drive. See `docs/google-mcp-setup.md`, "The fleet connector". |
| `searxng` | `searxng/searxng` | Self-hosted metasearch behind OpenClaw's `web_search`: the official searxng plugin queries its JSON API at `http://searxng:8080` (compose DNS; `expose: "8080"`, no host port), and it asks Google, Bing and Yahoo. No account, key or stored secret. Kit, confined to its workspace, searches through it; the other agents keep Claude Code's own `WebSearch`. See `docs/runbook.md`, "Web search through SearXNG". |
| `openclaw-browser` | `ghcr.io/browserless/chromium:v2.67.0` (pinned by digest) | The Chromium behind the gateway's browser tool, reached over a remote CDP profile. Chromium's own sandbox on, no mounts, no secrets, downloads in a tmpfs, `expose: "3000"` on a network shared with the gateway and `kit-browser`; the host firewall lets that bridge reach public IPv4 addresses only. See `docs/runbook.md`, "The browser container". |
| `kit-browser` | built at deploy from OpenClaw's sandbox browser recipe at the gateway's tag (`compose/openclaw/kit-browser/`) | The Chromium behind the gateway's `signed-in` browser profile: headed on a virtual display, keeps the owner's site sign-ins on the named volume `kit-browser-profile`, same hardening as `openclaw-browser`, a CDP relay on 9222 that wants a token, and a password-protected screen-sharing server on 5900 (Desktop panel, through `kit-browser-screen`), Europe/Dublin clock. See `docs/runbook.md`, "The signed-in browser". |

## Identity services

[`compose/identity/docker-compose.yml`](../compose/identity/docker-compose.yml) is compose project `identity`: the org identity provider every app on the box signs in through. Tailscale Serve publishes both ports on the host's tailnet name over HTTPS, tailnet-only. `deploy.sh` brings the project up once `LOGTO_DB_PASSWORD` is in the env file. `docs/runbook.md` "Identity provider (Logto)" covers the Serve ports, first boot, clients and backup; "Logto admin through the Management API" covers the scripted admin steps (`scripts/identity/`). Logto and its on-box OIDC clients (Grafana first) share the external `identity-oidc` network, which `deploy.sh` creates; `lifekit-shared` stays off Logto.

| Service | Image | Role |
| --- | --- | --- |
| `logto` | `ghcr.io/logto-io/logto:1.44.0` | OIDC provider and sign-in pages on loopback `:3001` (issuer `https://<name>:3001/oidc`), admin console on loopback `:3002`. Sign-in only (no self-registration): Google and passkeys; email waits for a sending domain. |
| `postgres` | `postgres` | Logto's database, on an internal network with no egress and no host port. Dumped nightly by `scripts/identity-backup/` (host timer). |

## Edge services

[`compose/edge/docker-compose.yml`](../compose/edge/docker-compose.yml) is compose project `edge`: the tailnet sign-in gate. One sign-in with the identity provider covers the OpenClaw dashboard (`docs/runbook.md` "OpenClaw behind the sign-in gate"). finance-sentry is not behind it: it becomes its own Logto client. `deploy.sh` brings the project up once the identity project is up and `EDGE_OIDC_CLIENT_ID`, `EDGE_OIDC_CLIENT_SECRET` and `EDGE_COOKIE_SECRET` are in the env file. Nothing reaches it until the operator points Tailscale Serve at it: `docs/runbook.md` "Tailnet sign-in gate" has the Logto client, the cutover and the rollback.

| Service | Image | Role |
| --- | --- | --- |
| `traefik` | `traefik` | Forward-auth proxy. Loopback entrypoint `:18892` (OpenClaw dashboard, behind Serve's `18789` after its cutover) plus an internal `openclaw-edge:18893` for Prometheus and finance-sentry, a loopback `:18896` that passes only `/mcp` to learn-mcp, one of the two Funnel (public) paths (`docs/runbook.md` "learn-mcp (the study coach's connector)"; the other is memory-mcp on `:18897`), a loopback `:18898` that passes only the error tracker's two ingest paths (`docs/runbook.md` "Error tracker and its door"; a tailnet Serve port, no Funnel path), and an unpublished `:8083` Prometheus metrics entrypoint (job `traefik`). Routes in `compose/edge/traefik/dynamic.yml`, `openclaw.yml`, `learn-mcp.yml` and `errors.yml`. |
| `oauth2-proxy` | `quay.io/oauth2-proxy/oauth2-proxy:v7.15.5` | Confidential OIDC client of Logto. Answers Traefik's check from a 30-day session cookie that it refreshes against Logto hourly. Only users with the Logto role `admin` get through. Reaches Logto's token endpoints over `identity-oidc`. No host port; its metrics listener (`:44180`, job `oauth2-proxy`) is reachable only over `lifekit-shared`. |

## Monitoring

**Alerting is one pipeline for every service on the box**: Prometheus scrapes, Grafana evaluates provisioned rules, Telegram receives the `severity: critical` ones - the same path whether the container belongs to this stack or to finance-sentry. A service does not have to export anything to be covered; it only has to be a container that compose created as a service of a project in `scripts/lib/deployed-projects.json` (on-demand services such as `openclaw-cli` excepted). The paging container rules all carry that one declared-service filter (`declared_service_selector` in `scripts/lib/deployed_projects.py`), so crew containers - a `docker run` of a service's image, a `compose run` one-off, a scratch compose project - never page, and the nightly Docker prune removes them a day after they exit.

- **Box layer - `container-exporter`** (`compose/container-exporter/`, since 2026-09-13): the daemon's own facts about every container, running or not. The `box` rule group in `compose/observability/grafana/provisioning/alerting/rules.yml` reads them: *scrape target is down* (`up` < 1 for 3 min, any job - the old *devclaw is down* folded in), *container exited abnormally* (stopped, non-zero exit, not being restarted, 3 min), *long-running container is stopped or gone* (any exit code, including a clean stop, or a service that had a running series 30 min ago and has none now, for 15 min; a deliberate retirement fires once for about 30 min; the gone leg stays quiet while the exporter's scrape target is down - `scrape target is down`'s job), *container is restart-looping* (more than 2 daemon restarts in 15 min, 5 min), *container healthcheck is failing* (5 min), *docker exporter scrape errors above zero* (the exporter can't read the Docker daemon socket, so every other `box` rule goes blind, 3 min), *a container was OOM-killed* (the kernel killed a process for using too much memory, fires immediately; it replaces the old near-limit ratio rule, which could not fire for uncapped containers), */tmp is nearly full* (`tmp_filesystem_avail_bytes` / `tmp_filesystem_size_bytes` below 20% free, 5 min - `scripts/tmp-gauge/` publishes the two gauges since `/tmp`'s tmpfs is outside node-exporter's own filesystem collector; response is the host cleanup job, see `docs/runbook.md` "`/tmp` usage alert"), *host systemd unit is down or failed* (`host_unit_active` / `host_unit_failed` from `scripts/unit-gauge/`, 10 min), *textfile metrics are stale* (a host-timer gauge older than 15 min) and *textfile collector cannot read a file*. The restart-loop rule is the one that would have reported finance-sentry-mcp's three-day crash loop (2026-09-10..13, 4211 restarts, found by hand). *root filesystem is read-only* was retired 2026-09-28 as a permanent false positive - node-exporter's own read-only `/host` bind is indistinguishable from a genuine remount, see the `deleteRules` entry in `rules.yml`. The separate `agent-mail` group in `rules-agent-mail.yml` is the one log-based rule (Loki): *agent sent an email* fires within about a minute of a `send_gmail_message` call on the google-workspace MCP, with the number of sends in the window (at least N for a burst; the Sent folder has the full list) and no message content; it is `severity: critical` because Gmail is meant to be read-only, so it pages the phone. The `agent-calendar` group in `rules-agent-calendar.yml` is its twin for the calendar: *agent wrote to the calendar* fires on a create, update, delete or invitation answer (`calendar:full` cannot be limited to create), critical, with the count and no event details.
- **Memory budgets** ([`docs/resource-budget.md`](./resource-budget.md)): each project and host group has a documented sustained 30-minute-average budget (who uses what, not an alert threshold); the `memory-budget` rule group has one host-level *memory is under pressure* alert (available RAM under 2 GiB or sustained swap-in, 15 min, listing the top three groups by RSS), plus a capped container passing 90% of its cap and swap alone passing 75%.
- **App layer** - a service that exports its own `/metrics` gets application rules on top: notify-relay's *cannot deliver* (Telegram sends failing with zero successes in the same 15 min window, 5 min - liveness is `scrape target is down`'s job, not this rule's). finance-sentry's API is scraped for its job gauges, read by the `finance-sentry-jobs` group: *backup verification is stale* (no restore-verified backup for over 9 days, or none at all while the API is up, 1h) and *retention run is stale* (a retention run older than 2 days, or no Purge series while the API is up, 1h; an absent Downsample series is deliberately not alerted on) and *finance-sentry job keeps failing* (`finance_job_consecutive_failures` above 1 for a scheduled Hangfire job, i.e. two terminal failures in a row, for 5 min; one alert per job). All three stay quiet when the scrape target is down - `scrape target is down`'s job.
- **OpenClaw layer** - the `diagnostics-prometheus` plugin is an official `openclaw plugins install` in the gateway state dir (same version as the core; only a trusted install gets the internal diagnostics feed, a load-path copy exports an empty body), which `deploy-openclaw.sh` installs and moves to each new core from `compose/openclaw-gateway/state-plugins.txt`. The `openclaw` rule group's *scheduled or background run failed* fires on the first failed agent run in 15 minutes: `error`, `aborted` or `blocked` for cron runs (a timeout reads `aborted`), `error` for every other trigger except `user`. OpenClaw 2026.9.4 exports no cron- or task-ledger series, so command-kind cron jobs and `lost` tasks are not covered. The trigger values seen in OpenClaw 2026.9.4 core are `user`, `cron`, `heartbeat`, `memory`, `overflow`, `manual` and `cli`; interactive turns (`trigger=user`) are excluded on purpose, so background task or subagent runs labelled `user` are not covered either. `openclaw tasks audit` is still the check for those.
- **Observability layer - the stack watching itself** (`prometheus.yml` scrapes Grafana, Prometheus, Loki, Tempo and the otel-collector's own `/metrics`; since 2026-09-25). The `observability` rule group alerts on the alert path's own failure modes: *Grafana alert notification delivery is failing* and *Grafana alert rule evaluation is failing* (5 min each), *Prometheus config reload is not successful* (5 min - a bad `prometheus.yml` would otherwise leave the old config running behind a green deploy), *Prometheus TSDB compaction is failing* and *Prometheus is dropping notifications* (fire immediately).
- **Rules are files, not clicks.** `deploy.sh` reloads them through Grafana's admin API on every deploy (Grafana reads provisioning only at startup, and `up -d` does not recreate it for a changed bind-mounted file). `contact-points.yml` is rendered from the committed `.tmpl` so the owner's chat id never enters git, and the deploy fails when it is unset - a Grafana with no contact point starts happily and drops every alert. Delivery is Telegram straight from Grafana, so a dead `notify-relay` cannot swallow the alarm. `policies.yml.tmpl` pages the phone for `severity: critical` only; `severity: warning` rules are routed but muted, and stay visible in Grafana (a new rule needs one of the two severities - `scripts/tests/test_external_heartbeat.py` enforces it). This replaced the LLM-driven `ops-agent`.
- **Netdata** on the host was the earlier resource layer. It is not running (`systemctl is-active netdata` = `inactive`, verified 2026-09-13) and nothing depends on it; `docker compose logs <service>` and Loki are the log path.
- The `lifekit` provider (`provisioning/dashboards/lifekit/`) holds **Box at a glance** (health and the series count, resources, the shared Claude account, agents, notifications, and the alert-rule list) and **Claude Code usage** (`docs/runbook.md` "Claude Code OpenTelemetry", on trial until the next census). Every panel is pointed at by an alert or a runbook section, and every series Prometheus keeps has a named reader: [`docs/metrics-census.md`](./metrics-census.md), checked by `scripts/lint/metrics-census.py` in the lint job and regenerated monthly (`docs/runbook.md` "Metrics census"). Dashboards nobody opened in 30 days (finance-sentry's, `devclaw`) were removed on 2026-12-07; each dashboard's opens are counted from Grafana's request log, kept 31 days in Loki (`docs/metrics-census.md` "Dashboard opens").
- Data volumes are external (`docker_*`, created by finance-sentry's former project) so the history survived the move; see `.env.example`.

## Platform contract

Every product on the box declares, in `lifekit.contract.*` compose labels, how it meets the platform contract (health + readiness, metrics in Prometheus, JSON logs with a trace id, and - once their platform pieces land - traces, edge, topics). `deploy.sh` refuses to `up` an undeclared service and goes red when a running one fails; product repos run the same `scripts/platform-contract.py` on their own project. No waivers. See [`docs/platform-contract.md`](./platform-contract.md).

## How it fits together

```
                  ┌──────────────────┐
   You (phone) ───┤ Chat transport   │
                  └────────┬─────────┘
                           │ long-polling (or webhook)
                  ┌────────▼─────────────────────────────┐
                  │ Your VPS (Debian/Ubuntu, loopback)   │
                  │                                       │
                  │   ┌─────────────────────────────────┐ │
                  │   │ OpenClaw gateway (loopback)     │ │
                  │   │   channels, cron, skills, agent │ │
                  │   └────┬─────────────────────┬──────┘ │
                  │        │ reads/writes        │ calls   │
                  │        ▼                     ▼         │
                  │   ┌──────────┐                         │
                  │   │ ~/memory/│                         │
                  │   │ (data)   │                         │
                  │   └──────────┘                         │
                  └───────────────────────────────────────┘
                           ▲
                           │ SSHFS over mesh VPN
   You (laptop) ───────────┘
```

Your laptop SSHFS-mounts the VPS's `~/.life/` over a mesh VPN. The VPS is canonical; your laptop is a thin client. The stack survives your laptop being closed.

## Prerequisites

Before you start, have these ready:

- **A VPS.** Any Debian-family host with at least 2GB RAM. (See [Reference deployment](#reference-deployment) for the exact provider/plan we test against.)
- **A mesh-VPN account** with an unattended-join auth key.
- **A chat-transport bot** that supports long-polling (or webhook) delivery, plus your own user ID for the owner allowlist. The [Reference deployment](#reference-deployment) section has the concrete bot-creation steps for the tested transport.
- **Anthropic auth.** Either an active Claude CLI login or an API key.
- **Optional:** OpenAI API key (for Codex CLI integration).

## Quickstart

The flow: clone the repository onto the host, run `scripts/bootstrap-vps.sh`, render the environment file from `secrets/`, then run `scripts/deploy.sh` and `scripts/deploy-openclaw.sh`. The full walkthrough lives in [`docs/quickstart.md`](./quickstart.md).

### Reference walkthrough

The exact commands the maintainer runs against the reference deployment:

```bash
# Clone the repository onto the host
git clone https://github.com/lifekit-hq/lifekit-stack.git /srv/lifekit-stack
cd /srv/lifekit-stack

# Bootstrap the host (idempotent), render the env files, deploy
sudo TAILSCALE_AUTH_KEY=<auth-key> TAILSCALE_HOSTNAME=<host-name> ./scripts/bootstrap-vps.sh
./scripts/secrets/render-stack-env.sh
./scripts/deploy.sh
./scripts/deploy-openclaw.sh
```

Full walkthrough: [`docs/quickstart.md`](./quickstart.md).

## What's inside

```
lifekit-stack/
├── compose/              # docker-compose.yml (platform project), Dockerfiles, OpenClaw sources
│   ├── openclaw/         # docker-compose.yml for compose project `openclaw` (gateway, cli, google-workspace-mcp, searxng, openclaw-browser, kit-browser, kit-browser-screen)
│   ├── identity/         # docker-compose.yml for compose project `identity` (logto, postgres)
│   ├── edge/             # docker-compose.yml for compose project `edge` (traefik, oauth2-proxy: the tailnet sign-in gate)
│   └── observability/    # prometheus + loki config, Grafana provisioning (datasources, dashboard providers, ALERT RULES)
├── scripts/              # bootstrap-vps.sh, deploy.sh, oclaw
├── skills/               # parameterized workspace skills (`{{ user.* }}` placeholders)
├── docs/                 # quickstart, architecture, runbook, google-mcp-setup, customizing-skills, PRIVATE.md (the never-commit audit checklist)
└── .github/workflows/    # CI (pre-commit lint + doc-drift, gitleaks full-history, tests on hosted runners, deploy on the VPS self-hosted runner), release-please + weekly release
```

## VPS users

The reference VPS has two service accounts with different responsibilities — keep them straight when SSH'ing in:

- **`denys`** — the human admin account. Has `NOPASSWD` sudo. Use this for any host-level change (systemd, `apt`, firewall, Netdata config).
- **`lifekit`** — the deploy + automation account. Owns `/srv/lifekit-stack`, `/srv/life`, `/srv/openclaw/*`, the Claude CLI session under `/home/lifekit/.claude/`, and runs the two **GitHub Actions self-hosted runners** that CI jobs in `.github/workflows/` dispatch to: the shared one and the deploy one (`docs/runbook.md` "Runner lanes"). No sudo.

The compose bind-mounts of the Claude session and `.gitconfig` resolve to `/home/lifekit/...` for this reason. The gateway gets no `gh` login: its GitHub access is a read-only App token (`docs/runbook.md` "GitHub App tokens").

## Dashboard access

The lifekit-dashboard web UI is no longer served from this stack. Its code is archived as `lifekit-hq/lifekit-dashboard`, and its public copy is `lifekit-hq/lifekit-dashboard-public`. The stack holds no route, edge entrypoint, Tailscale Serve port or Prometheus job for it. The OpenClaw gateway is the only surface behind the sign-in gate (`docs/runbook.md` "OpenClaw behind the sign-in gate").

## Updating

Run git and the deploy scripts in the checkout as the `lifekit` account; a path in its
`.git` that another account owns fails the next deploy (`docs/runbook.md` "Shared checkout").

```bash
cd /srv/lifekit-stack
sudo -u lifekit ./scripts/deploy.sh   # pulls main itself; idempotent; every merge to main also deploys through CI
sudo -u lifekit ./scripts/deploy-openclaw.sh   # OpenClaw, same
```

## What's NOT in this repo

This repository contains **only code, config templates, and deploy logic**. Personal data and secrets stay out by design — see [`docs/PRIVATE.md`](./PRIVATE.md) for the full audit checklist. Briefly:

- **Your `~/.life/` data** — your journal, domains, knowledge layer. Lives on your VPS. Optionally back it up to your own private git repo, never this one.
- **Secrets** — bot tokens, API keys, encryption keys. Kept only encrypted under `secrets/`, decrypted on the host by `scripts/secrets/render-stack-env.sh`.
- **Anything PII** — names, schedules, locations, dietary constraints, financial details. These are injected into skills at deploy time through their `{{ user.* }}` placeholders, never committed.

Pre-commit hooks ([gitleaks](https://github.com/gitleaks/gitleaks)) catch slip-ups before they push.

## Customizing skills

Each skill in `skills/` is parameterized via Jinja2 templates that read `{{ user.* }}` values. Want to write your own? See [`docs/customizing-skills.md`](./customizing-skills.md).

## Architecture, in depth

See [`docs/architecture.md`](./architecture.md) for adapter choices, port catalog, blast-radius topology, and why we made the trade-offs we did.

## Contributing

Issues and PRs welcome. See [`CONTRIBUTING.md`](../.github/CONTRIBUTING.md).

Setups outside the [Reference deployment](#reference-deployment) are not officially supported in v0.x — pull requests adding adapters (new chat transports, new mesh VPNs, new hosts) are very welcome, but we won't promise responsiveness on issues for setups outside the supported path.

## License

[MIT](../LICENSE) © 2026 Denys Sychov.

## Related

- [lifekit-hq/lifekit](https://github.com/lifekit-hq/lifekit) — the archived Python framework this stack was built against.
- [OpenClaw](https://openclaw.ai/) — the runtime gateway.
- [The story behind it](#) — _coming soon: blog post on building a file-based framework for personal AI memory._

## Reference deployment

The exact combination this stack is tested against. Every component below is a swap-point via the adapter ports in [`docs/architecture.md`](./architecture.md#2-adapter-pattern-for-every-replaceable-component), not a hard dependency — these are simply the ones the maintainer runs in production.

- **Host:** an arm64 VPS (10 vCPU / 15.6 GiB RAM), Debian 13. Any other Debian-family VPS with comparable specs should work; the only setup that gets active issue-tracking is this one.
- **Mesh VPN:** [Tailscale](https://tailscale.com/) with an [unattended-join auth key](https://login.tailscale.com/admin/settings/keys). The host's nftables firewall (`scripts/host-firewall.sh`) closes every public port except Tailscale's WireGuard port and tcp/80+443 for a public edge; admin access (SSH, SSHFS) goes through the mesh.
- **Chat transport:** Telegram long-polling — the gateway dials out to Telegram, no inbound webhook needed. Create a bot via [@BotFather](https://t.me/BotFather) (grab the token), then DM [@userinfobot](https://t.me/userinfobot) to get your own numeric user ID (this becomes the owner allowlist).
- **Monitoring:** [Netdata](https://www.netdata.cloud/) on the host (not containerized). Tailnet-only dashboard at `http://<tailnet-ip>:19999`; alerts to Telegram chat `123456789`.
- **Local LLM:** Anthropic Haiku on the same VPS (CPU-only, no GPU required).

Swap any of these by writing a new adapter against the corresponding port — the rest of the stack doesn't know or care.
