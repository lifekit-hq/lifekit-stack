# Platform contract (guardrail 1)

Every product on the box meets one contract: **health + readiness, metrics that
reach Prometheus, JSON logs with a trace id, OTLP traces, sits behind the edge,
owns its topics.** Guardrail 1 (adopted 2026-09-16) enforces it at deploy time,
and there are **no waivers**. The checker is
[`scripts/platform-contract.py`](../scripts/platform-contract.py) (stdlib Python,
read-only). Its docstring is the label reference.

## Who runs it

- **This repo's `deploy.sh`** runs it twice on each of its own three compose
  projects, `compose` (the platform), `identity` and `edge`.
  `deploy-openclaw.sh` runs it the same way on `openclaw`, and
  `deploy-project.sh <project>` on wger, learn-mcp, memory-mcp, bugsink and
  reminder-bot, each in its own workflow:
  - Before `up`, `--static` checks the `docker compose config` declaration. A
    service with a missing or inconsistent declaration stops the deploy before
    anything changes.
  - After the OpenClaw smoke turns (or where they would be, on a platform-only
    deploy), the runtime check probes the running containers. A
    failure turns the deploy red; the containers are already up, like every
    other post-deploy assertion. The rest of the box prints as a census that
    never fails this deploy. Undeclared containers of other projects are
    reported only. A container removed between the check's `docker ps` and
    `docker inspect` prints as `ENDED` and is not checked, whatever its
    project; any other `docker inspect` error still fails the run.
- **Each product's deploy** runs the same script on its own project. The call
  lands in the PR that makes that product conform, never before:

  ```bash
  CONTRACT=/srv/lifekit-stack/scripts/platform-contract.py
  # No `|| true` and no existence check that skips: a missing script fails the deploy.
  docker compose -f <compose file> config --format json | python3 "${CONTRACT}" --static -   # before up
  python3 "${CONTRACT}" --project "<compose project>"                                        # after the health wait
  ```

  Both runner users (`lifekit`, `denys`) can read `/srv/lifekit-stack`.

### Decrypting with your own key

A deploy that decrypts a SOPS file calls `/srv/lifekit-stack/scripts/sops-one-key.sh`
instead of `sops`. It runs sops with only the key it names: `SOPS_AGE_KEY=<key>` or
`--key-file <path>`. It drops the other key sources (`SOPS_AGE_KEY_CMD`, the SSH key
sources) and gives sops an empty `HOME` and config home. Plain `sops` also tries
the default `keys.txt` under the config home and, from 3.10, `~/.ssh/id_ed25519`, so
on the admin account a deploy's own key is never tested: the owner's entry opens
the file.

```bash
SOPS_AGE_KEY="$(cat "${KEY_FILE}")" /srv/lifekit-stack/scripts/sops-one-key.sh -d --input-type dotenv --output-type dotenv docker/.env.sops
```

`set-secret.sh` (crew modes), `render-stack-env.sh` and `scripts/identity/fleet-agent.sh`
use it. The owner's key-file mode of `set-secret.sh` and `scripts/secrets/edit.sh`
keep the default key file on purpose.

## Declaring a service

Put service `labels:` in the product's own compose file:

- `lifekit.contract: "v1"` opts a service in. Every container that serves traffic
  is `v1`, including static nginx (it gets `/healthz`, `/readyz` and a JSON
  `log_format`).
- `lifekit.contract: "none"` opts a service out. It is for datastores, platform
  pieces, upstream images we do not change, and one-shot CLIs.
- A `v1` service declares `port`, `health`, `ready`, `metrics` and `ingress`.
- A `v1` service may also declare:
  - `ready.via: edge`: readiness answers only an attributed proxy.
  - `metrics.auth: token`: only Prometheus holds the credential for the metrics
    path.
  - `service`: the OTLP `service.name`.
  - `api: "true"`: the service answers an HTTP API. Its `/metrics` should then serve
    the request-duration histogram the service-level alerts read (`request-duration`
    below); without it the runtime check warns.
- A `v1` service names its error tracker DSN with `lifekit.contract.errors`
  (item `errors`, below): the name of an environment variable in the service's
  own `environment`, or `upstream` (the image is not our code) or `watched` (the
  service is the error path itself, which an alert watches).
- A `v1` service whose code we write logs each request that carries a W3C
  `traceparent` header, health and ready probes included, with that header's
  trace id. The checker's health and ready probes carry one, so that line
  meets the `logs` item on a container the deploy created seconds earlier.
  Probes without a `traceparent` (the Docker healthcheck, the Prometheus
  scrape) can stay out of the log. A service whose only traced lines come from
  real traffic fails the item after each recreate, and whenever untraced lines
  fill the last 300. openclaw-gateway, an upstream image, meets it through the
  deploy's smoke turns instead, which run before the check.

## Classifying a non-product container

A census container with no `lifekit.contract` label is either an undeclared
product (fix: add labels to its own compose file) or not a lifekit product at
all - a third-party tool this repo does not build or deploy, running under a
compose project we don't own. The checker records the second case in
`OUT_OF_CONTRACT` (keyed by compose project, one line reason each) so the
census reports it as classified instead of undeclared. This is a class
judgment about the project, never a per-container relabel: labels on a
running container only take effect on recreate, and there is still no waiver
for anything that IS a lifekit product - a project only belongs in
`OUT_OF_CONTRACT` when nothing it runs is one.

## Known gaps

The one earlier gap, devclaw-mcp, is stopped with devclaw (2026-12-17); its container stays for a restore.

## What each item checks

| Item | Runtime check | Enforced |
| --- | --- | --- |
| health | Unauthenticated GET to the container IP returns 2xx and is not `text/html` (that rules out an SPA fallback page). | yes |
| ready | Same rules as health, on a different path. With `ready.via: edge`, the check is SKIP until the edge lands; it will then probe through Traefik (captain Q7). | yes |
| metrics | GET returns Prometheus text. With `metrics.auth: token`, the up target (next row) counts instead. | yes |
| scraped | A Prometheus target with this container's address and metrics path is `up`, and its last scrape returned samples. A target that is not `up`, or was last scraped before the container started, is judged on the next scrape after the health probe passes, at most one scrape interval plus timeout later. The deploy checks seconds after a recreate, when the last scrape can have hit the old or still-starting container. | yes |
| labels | The scraped target's series export no `job` or `instance` label (checked as `exported_job` / `exported_instance` in Prometheus). One documented per-service exception exists in `LABEL_EXCEPTIONS`, removed once that service renames its label. | yes |
| logs | At least 90% of the last 300 stdout/stderr lines are JSON, and at least one line has a trace id (`trace_id`, `traceId`, `@tr`, `trace.id`, …). The health and ready probes run first and carry a `traceparent`; "probe trace id logged" means the service logged it (see "Declaring a service"). | yes |
| request-duration | Only for a service that declares `lifekit.contract.api: "true"`: its `/metrics` serves the `http_server_request_duration_seconds` histogram (the input of the service-level rules, `docs/runbook.md` "Service levels"). A service with an API and no histogram prints WARN; the item never fails the run. SKIP for a service that declares no API, or whose metrics need a token. | warns |
| traces | Reported only. The trace rule is decided when the collector work settles (Q8). | SKIP |
| edge | `internal` means no host port is published. `edge` means `traefik.enable` is set and no host port is published. | SKIP until Traefik |
| topics | Nothing to check yet. | SKIP until Redpanda |
| errors | Static, on the compose declaration: a `v1` service that runs code we write has `lifekit.contract.errors` naming an environment variable the service declares, which holds its tracker DSN. `upstream` and `watched` name no variable. It prints a warning and passes until finance-sentry and basket report their errors; then `ERRORS_ENFORCED` in the script flips, in the PR that lands the last of the two, and a missing or unmatched declaration fails the deploy like any other. | warns, then yes |

**The errors item** (plan LIS-295). Every kept project's service reports its own errors
to the one shared tracker (docs/runbook.md, "Error tracker and its door") with Sentry's
own SDKs, with the deployed commit as the release and no value of the running service
in an event: the exception's type, its stack and the message template leave; the
exception's message, local variables, request, user and breadcrumbs never do. The
Python services (learn-mcp, memory-mcp, container-exporter) share
`compose/errors-report/errors_report.py`; notify-relay has its Node twin,
`compose/notify-relay/report.js`. The DSN is the service's own secret
(`<SERVICE>_ERRORS_DSN`, docs/secrets.md); with it empty a service reports nothing.

**Why `labels`:** Prometheus reserves `job` and `instance` for the scrape
target. With `honor_labels` unset (correct here; leave it that way), a metric's
own `job` label is silently renamed `exported_job`, so any panel or query that
groups by `job` collapses to one row with no error. Name the label something
else (`kind`, `queue`, ...). Do not set `honor_labels: true` to work around it.

`ENFORCED` in the script grows by one item for each platform piece, in the PR
that ships that piece. SKIP is never set per product.

## This stack's own services

- **notify-relay** meets the contract from its own code:
  - `/ready` is a cached Telegram `getMe`. It fails when the bot token or
    Telegram does, so a Telegram outage during a deploy turns the deploy red.
  - Its `/metrics` is scraped as job `notify-relay`.
  - Its logs are JSON lines that carry the caller's `traceparent` trace id or a
    fresh one.
- **learn-mcp** (its own compose project, enforced by this repo's deploy)
  meets the contract the same way: one JSON access line per request with the
  caller's `traceparent` trace id or a fresh one. A successful `/health`,
  `/ready` or `/metrics` is logged only when it carries a `traceparent`. Its
  connector traffic is rare, so the checker's traced probe is usually the
  line that meets `logs` right after a deploy rebuilds it.
- **memory-mcp** (its own compose project) meets the contract with the same
  gate as learn-mcp (`compose/mcp-gate/gate.py`), so its log, probe and metrics
  behave as described above.
- **bugsink** (its own compose project) holds two services. `error-door` is ours and declares
  `v1` with ingress `internal` (no published port; every container on `lifekit-shared` reaches it, and only Bugsink, which holds its hook token, can post a note); its
  `/metrics` is the last-note gauge the 26-hour alert reads. `bugsink` is an upstream image we
  configure, so it opts out with `none`, as Logto does.
- **openclaw-gateway** meets the contract through one host step and one file
  in this repo:
  1. **Plugins, once per host.** The `diagnostics-prometheus` and
     `diagnostics-otel` plugins must be present in the gateway with `Trust`
     reading `reason=trusted-official` (`openclaw plugins inspect <id>`; the
     install is in `docs/runbook.md`, "The diagnostics-prometheus plugin").
     Prometheus job `openclaw` counts for `metrics` and `scraped` only when
     the last scrape returned samples: an untrusted plugin copy answers with
     an empty body.
  2. **Config keys, from git.** `compose/openclaw-gateway/platform.patch.json`
     carries `logging.consoleStyle: "json"`, `diagnostics.otel` (stdout log
     records, traces to `otel-collector`) and both plugin enables. `deploy-openclaw.sh`
     compares it with the live `openclaw.json`, applies it with
     `openclaw config patch` only when a key differs, and recreates the
     gateway only when the CLI's apply hint says the changed keys need it.
     Nothing is applied by hand.

     **Why two log settings:**
     - `logging.consoleStyle: "json"` is the only switch for the gateway's
       console format. OpenClaw reads it from the config file; there is no
       environment variable for it.
     - `diagnostics.otel` with `logsExporter: "stdout"` (the bundled
       `diagnostics-otel` plugin) adds OTLP log records as JSON lines. Each
       record carries `trace_id` when one is active.
     - `metrics: false` because the collector has no metrics pipeline; metrics
       reach Prometheus through `diagnostics-prometheus`.
     - The entrypoint wraps its (fallback) npm install output as JSON, so the only
       non-JSON lines left are ones OpenClaw writes itself.

  3. Before the gate merges, check the result with
     `python3 scripts/platform-contract.py --project openclaw`.

## Queue rules

The queue rules of the lifekit stack. This section is the one text of each rule: each door and
queue cites it, and none restates it. Each door's repo enforces the rule where its item is made
or claimed. The rules come from the vault's build standards (queue rules, decisions 0016 and 0019).

### Envelope and receipt at every door

Every door accepts one minimal envelope inside its native item: `origin`, `owner`, `class`
(dev, ops, finance, life, unclear), `fingerprint`, `acceptance` (the done-when), `thread`.
State names are the A2A protocol's (submitted, working, input-required, auth-required,
completed, failed, canceled, rejected) and nothing else of A2A is adopted. A door may refuse
an item missing a field.

Every door returns a receipt at once, `{id, url, state}`, and the filer never asks again. A
door that cannot give a receipt is not a door.

Fingerprint per door: development repo plus failure fingerprint, ops alert name plus
identifying labels, intake source URL or title, relay and A2A the `thread` id, unclear class
the origin's own id. A repeat adds a count and the latest occurrence to the open item; a
closed item with the same fingerprint opens a new one referencing it.

The queues stay in their substrates (GitHub issues, the shared job queue, the captain inbox,
OpenClaw `sessions_send`); the item is what is uniform.

### Pull rule at every queue

For every queue: consumers pull; a consumer claims by one atomic mark in the owning store; a
publisher never reaches into a consumer; an offline consumer finds its items when it returns;
nothing in the middle holds them.

- Every routine queue migrates fully onto this rule and the rest of the model, ahead of other
  queued work.
- A flow's repo enforces the rule where its claim is made. The jobq egress pre-check, the clip
  queue returning an egress-only failure to pending without a strike, and the rest of the
  queues below cite this section; none restates it.
- Per queue, as surveyed by the fleet-pipelines scout (2026-11-24). Queues of retired machinery
  are dropped from the table:

| Queue | Publishers (may write) | Consumers (may read or claim) | Claim mark | Offline consumer |
| --- | --- | --- | --- | --- |
| Intake index | `video.py` only (via `video-eval.sh`) | Kit, shaping | row `state` | n/a (file) |
| jobq | doors (plugin, `video-eval.sh`) | Kit drain cron; PC relay | file move plus attempts | egress pre-check; waits for the PC (works today) |
| GitHub issue (dev) | `file_intake`, humans, shaping gate | devclaw tick | assignee or goal ref | pulled by the next tick (works today) |
| Clip per channel | seed commands, scout | `run-queue` (VPS) | `pending` to `running` rename | egress-only failure returns to pending, no strike (works today) |
| Scout candidates | `scout-fetch.sh` | scout judge | `.sent` marker | not enforced (gap G4) |
| Needs-you ledger | digest cron | the captain (Kit app) | `closed.jsonl` | the card waits in the app |
| Finance events | detectors | Ledger pulse; the captain (SPA) | disposition plus verdict | `Attempts` plus digest |
