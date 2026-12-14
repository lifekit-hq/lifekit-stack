# Runbook

Operational guide. How to update, roll back, back up, and recover when things break.

> **Status:** pre-release. Some procedures are aspirational until v0.1.0 ships.

## Updating OpenClaw

The OpenClaw version is the `FROM` tag in `compose/openclaw-gateway/Dockerfile`
and nothing else. Dependabot (`.github/dependabot.yml`) watches that tag on
ghcr and opens a `chore(openclaw): bump ...` PR on Mondays, after a 7-day
cooldown so upstream's own hotfix cycle has landed. The loop:

1. Dependabot opens the PR. CI lint runs on it.
2. Skim the upstream release notes it links. Merge (squash).
3. The main-push deploy job runs `scripts/deploy.sh`: builds the new image,
   and because the version changed: tags the running image as
   `lifekit-openclaw:prev` (the [one-rollback rule](#the-one-rollback-rule)),
   stops the gateway, writes a config-only archive
   (`openclaw-config-<old>-to-<new>-<stamp>.tar.gz`) to `/srv/openclaw/config/`,
   which holds `openclaw.json` alone and is not a rollback point, runs
   `doctor --fix --non-interactive` with the new image against the live
   state (config rewrite, SQLite migrations, official-plugin re-pin), then
   recreates the gateway and runs `openclaw doctor`, `health`,
   `channels status`. Read that log.
4. deploy.sh then runs one real agent turn for `kit` (`SMOKE_AGENTS`
   overrides) in a throwaway `deploy-smoke-<agent>` session - one turn per
   runtime, and every agent is Claude-primary since the 2026-09-16 all-agents
   switch (see the smoke-turn comment in `scripts/deploy-openclaw.sh`; the live
   `agents` config sets `agentRuntime.id` `claude-cli` on each Claude model entry; only
   the `openai/gpt-5.5` entry keeps `openclaw`);
   OpenAI/codex is not primary for any agent right now. `fable`, the second
   smoke agent, was retired in the 2026-09 fleet reshape. A runtime error fails the run; auth and quota
   errors (expired OAuth, weekly cap) only warn. A turn whose output holds no reply object (no
   JSON with a `status`: the CLI died or timed out before printing one) fails with the last 400
   characters of its output, not with an empty reply (issue 844). On a version change it also
   refuses to migrate over files not owned by uid 1000 and asserts every
   official plugin matches the core version afterwards (one update attempt,
   then a red run). First real Telegram message + first cron run remain the
   final word.
5. Last, it runs the read-only post-upgrade smoke check
   (`scripts/upgrade-smoke/openclaw.sh --expect-version <new>`, and
   `claude-code.sh --no-call` inside the gateway when the Claude Code pin
   moved) and prints its `upgrade-smoke <pillar>: PASS|FAIL` line. A FAIL
   turns the deploy red, and the next deploy runs the check again
   (`scripts/upgrade-smoke/README.md` "Where each check runs").

Do NOT use the dashboard's "Update now" or `openclaw update` inside the
container. The install is an npm package baked into the image (no git
checkout, so the UI refuses it), and anything it did install would be gone
on the next container recreate while the Dockerfile still says the old
version. The image is the unit of deployment.

To force a version by hand (skip the Dependabot wait): edit the `FROM` tag,
open a PR, merge. Same path, same checks.

The agent CLIs (`claude`, `clawhub`, `summarize`)
are baked into the same image at the exact versions in `compose/openclaw-gateway/package.json`;
Dependabot's npm ecosystem opens their bump PRs. Only those top-level
versions are pinned, not their transitive trees. The entrypoint installs
only remain as a fallback when a command is missing. The other skill CLIs
(`nutrition-claw`, `life-state`) stay entrypoint-installed (host checkouts).

Before any bump that migrates databases, take a full verified state backup,
right before merging it: the migrations are one-way and an older gateway cannot
read the migrated state, so the image tags alone do not roll back, and the
deploy's own config-only archive does not either. A bump migrates databases when
`OPENCLAW_STATE_SCHEMA_VERSION` or `OPENCLAW_AGENT_SCHEMA_VERSION` (upstream
`src/state`) differs between the two release tags; if you have not checked,
assume it does. Roughly 6 GB compressed, 20+ minutes, the gateway can stay up:

```bash
ssh <your-vps-tailscale-name>
sudo docker run -d --name openclaw-backup --entrypoint openclaw \
  -e HOME=/home/node -e OPENCLAW_STATE_DIR=/home/node/.openclaw \
  -e OPENCLAW_CONFIG_PATH=/home/node/.openclaw/openclaw.json \
  --env-file /srv/lifekit-secrets/stack.env \
  -v /srv/openclaw/config:/home/node/.openclaw \
  -v /srv/openclaw/workspace:/home/node/.openclaw/workspace \
  -v /srv/openclaw/backups:/backups \
  lifekit-openclaw:local backup create --output /backups --verify --no-include-workspace
docker logs -f openclaw-backup     # ends with {"ok": true, ...}; then docker rm openclaw-backup
```

Run it detached (`-d`) as above: an SSH session that drops mid-archive
takes a foreground `docker run` with it. Everything under
`/srv/openclaw/config` must be owned by uid 1000 (the container user);
root-owned `.bak-*` leftovers from hand edits make the archive fail with
EACCES and stall the Codex session-sidecar migration. Fix with
`sudo find /srv/openclaw/config ! -user lifekit -exec chown lifekit:lifekit {} +`.

To rehearse a bump without touching live state, run
`scripts/rehearse-openclaw-bump.sh` as the `lifekit` account (`--help` lists
the flags). It builds the image as `lifekit-openclaw:rehearse` (never `:local`
or `:prev`), copies the state and workspace under `~/rehearsal/`, runs
`doctor --fix` twice plus the SQLite dry-run and a `doctor --json` lint on the
copy, checks plugin versions against core, and prints a summary of key paths and
counts with no config values. Before doctor it clears the copied gateway
ownership record with `gateway recover-lock` (inspect, then `--confirm` the
fingerprint; the copy holds the live gateway's owner lease, which 2026.11.7+
doctor will not reclaim from another pid namespace and waits ~94 s on); it
never deletes lock files by hand. After doctor it runs `config validate` and
starts a real gateway on the copy (no published port, `/healthz` polled, container
removed), so a migrated config the new schema rejects is red. `--lint-only` is the quick read-only pass against
live state. The copy skips the gateway's `tmp/` and cache dirs (plugin-build
scratch that is deleted while it copies) and treats rsync exit 24 (files
vanished mid-copy) as a warning; any other rsync failure is red. The full
doctor logs stay in the copy, which a red run keeps (pruned after 7 days) and
a green run removes. If a green run cannot remove everything, it prints a
warning and keeps the verdict; delete the leftover copy by hand.

The lint verdict keys on each finding's `checkId`. Any warning or error is red
except four classes the script tolerates: MCP servers that can't be resolved
(the container is off the compose network), Claude CLI "not logged in" (no
Claude credentials are mounted), the gateway's "lan" bind (by design:
`--bind lan` inside the container, loopback-only publish on the host), and the
node-hosting `machine-client-auth` finding at `gateway.auth` (live state since
the trusted-proxy sign-in cutover: the doctor sees identity-header auth with no
token/password and cannot see the edge's node-host routes, which are how a node
host enrols - [Node host enrolment](#node-host-enrolment-through-the-gateway-edge)). `doctor --fix` writes TOOLS.md
migration backups under
`/srv/openclaw/config/backups/`, so that path must be a directory: a stray
file there fails the migration with ENOTDIR (the 2026-09-29 cleanup). On
2026.9.5 the SQLite dry-run exits 1 on every copy ("archived registry identity
changed"), because a copy can't keep the archived registry's inode. The live
record is intact, and 2026.9.6 reports this as an advisory warning.

The doctor lint can race the gateway's offline sqlite maintenance on the copy:
its memory-provenance check then cannot open the state database and reports
"undergoing offline maintenance" (a `core/doctor/memory-provenance` finding at
an agent workspace directory, not a file). That is a race, not a bump result, so
the script re-runs the lint every `LINT_POLL` s (default 15) until the message is
gone and goes red with `lint-state-maintenance-timeout` after `LINT_WAIT` s
(default 600). The finding is never tolerated, by path or message.

Skill/vault/compose changes without an OpenClaw bump deploy the same way:
merge to `main`, CI deploys. Direct on the VPS only when CI is down:

```bash
ssh <your-vps-tailscale-name>
cd /srv/lifekit-stack && git pull
bash scripts/deploy.sh
```

### The diagnostics-prometheus plugin

`@openclaw/diagnostics-prometheus` is an official plugin installed into the
state dir, at the core's own version, once per host:

```bash
V="$(docker exec openclaw-openclaw-gateway-1 openclaw --version | awk '{print $2}')"
docker exec openclaw-openclaw-gateway-1 openclaw plugins install "@openclaw/diagnostics-prometheus@${V}"
docker exec openclaw-openclaw-gateway-1 openclaw plugins inspect diagnostics-prometheus | grep Trust
```

`Trust` must read `reason=trusted-official`. Do not bake it into the image or
load it through `plugins.load.paths`: OpenClaw only hands the internal
diagnostics feed to bundled or trusted-official installs, so such a copy
loads, answers the scrape with HTTP 200 and an empty body, and no alert can
fire. Being a state-dir install, the deploy's plugin-parity check re-pins it
on a version bump. The host-config patch below enables it.

Prometheus scrapes it as job `openclaw` with the gateway token (compose
secret `openclaw_gateway_token`, from `OPENCLAW_GATEWAY_TOKEN` in the env
file); rotating that token means recreating `prometheus` too. Check it with
`curl -s localhost:9090/api/v1/targets | jq '.data.activeTargets[] | select(.labels.job=="openclaw") | .health'`.

### Host-config patch: the platform half is in git, the per-agent half is not

`/srv/openclaw/config/openclaw.json` has two halves. The platform keys -
`logging.consoleStyle`, `diagnostics.otel`, the `diagnostics-prometheus` and
`diagnostics-otel` plugin enables, memory-core dreaming off, `gateway.auth.rateLimit`, `memory.search`
(`enabled` + `extraPaths`), `tools.codeMode`, the inbound
`hooks` block (with `defaultSessionKey`), `session.maintenance`, the bootstrap limit, the 5.5 default models and the
reading Telegram door (learnclaw's own bot) - live in
`compose/openclaw-gateway/platform.patch.json`. On every OpenClaw deploy (see
[Path-gated OpenClaw deploys](#path-gated-openclaw-deploys)) `deploy.sh`
compares that file with the live config, applies it with
`openclaw config patch` only when a key differs, and force-recreates the
gateway only when the CLI's apply hint says the changed keys need it
(`plugins.entries` and `memory.search.extraPaths` do; the rest hot-reloads
under the default `gateway.reload` hybrid mode). Before the dry run it waits
up to 120s for the gateway's `/healthz`: `config patch` is refused ("The state
owner has no Gateway listener") while a just-restarted gateway is not
listening yet, as on the 2026.12.2 bump deploy. A deploy that finds nothing
to change writes nothing and leaves the gateway alone. A new platform key goes
in that file, never in a PR body; objects merge and scalars replace
(`openclaw config patch --help`), and the file is strict JSON so the deploy
can read it with stdlib Python. Check new keys against the installed schema
(`openclaw config schema`).

`tools.codeMode` is authored as `{ "enabled": "auto", "executor": "quickjs" }`.
OpenClaw runs Code Mode with the key absent too (absent means `"auto"`), but on
the default `node` executor, which uses `node:vm` and is not a security
boundary; Kit reads untrusted mail through google-workspace, so the executor is
pinned to the bundled QuickJS WASM one, and an authored value keeps a version
bump from silently changing the tool surface. Selecting `quickjs` loads the
bundled `code-mode-quickjs` plugin without a `plugins.allow` entry; an engaged
run fails closed if that executor is unavailable. **Undo:** set `executor` back
to `"node"` in the patch file (or delete the `tools` block to return to the
runtime default) and merge; the deploy applies it. Because objects merge, a
deleted block does not remove the live key - also run
`openclaw config unset tools.codeMode` in the gateway container, or use the
`"node"` edit instead.

`session.maintenance` is authored as
`{ "mode": "enforce", "resetArchiveRetention": "14d", "pruneAfter": "365d" }`
(lifekit-stack#780). The usage-cost cache refresh reads every file in each
agent's `agents/<id>/sessions/`, `*.deleted.*` and `*.reset.*` trash archives
included, and an archive that decompresses past its 1257497-byte cap throws
`RangeError ERR_BUFFER_TOO_LARGE` on every refresh (about every 10 minutes);
the trash also feeds the heap growth behind #775. The only retirement for it is
`resetArchiveRetention`, which the gateway applies only in `enforce` mode.
**What is deleted, and when:** a session transcript archive whose file name is
`<id>.jsonl.deleted.<ISO timestamp>Z[.<hash>][.zst]` or the same with `.reset.`,
once that timestamp is more than 14 days old, in each agent's `sessions/`
directory; a pass runs about once a minute, so the backlog goes on the first
pass after the patch applies. Nothing else goes: live transcripts, the session
entries in each agent's SQLite store, trajectory files and the `.bak`/`.migrated`
files stay, and so do archives whose name carries no `Z` timestamp (the
`.deleted.2026-08-16T02-01-15` and `.trajectory.jsonl.deleted.<epoch ms>`
shapes), which the installed parser does not recognize. Enforce mode also applies
`pruneAfter` (default `30d`), `maxEntries` (default `5000`) and `maxDiskBytes`
(default `10gb`), so `pruneAfter` is set to `365d` to keep age pruning from
acting in practice; the live sessions are far under the other two (746 session
entries across all agents against 5000, the largest `sessions/` directory 38 MB
against 10 GB), so they stay at their defaults. If the sessions ever approach either cap, raise it
here rather than let the gateway start archiving conversations. **Undo:** delete
`resetArchiveRetention` with `openclaw config unset session.maintenance.resetArchiveRetention`
in the gateway container (a deleted key in the patch file does not remove the live
key, as for `tools.codeMode`); files already deleted are not restored.

The deploy's CLI calls that touch live gateway state (this patch's dry run and
apply, `secrets audit`, the `gateway.trustedProxies` write) go through
`docker compose exec` into the running gateway, not a `run --rm` one-shot:
OpenClaw 2026.10.2 refuses those from another PID namespace ("cannot verify
Gateway ownership"). With no gateway running, the patch apply and the audit
fail the deploy with a clear message; `deploy-trusted-proxies.sh` falls back to
the one-shot, since there is no owner to verify. The upgrade steps run with the
gateway stopped and stay `run --rm`.

#### DevClaw MCP server (per-agent half)

Kit calls DevClaw's MCP tools (agents file to intake through the intake door instead, see
"Intake door") through `mcp.servers.devclaw`, which lives in the
per-agent half of `openclaw.json` (host state), not in `platform.patch.json`.
Its `url` is `http://devclaw-mcp:8000/mcp`, reached over the external
`lifekit-shared` network that the gateway and `devclaw-mcp` already share, and
its `headers` carry `Authorization: Bearer ${DEVCLAW_MCP_TOKEN}` as an env
template, like finance-sentry's `${FINANCE_SENTRY_MCP_TOKEN}`. The gateway
resolves the template from its own environment, which
`compose/openclaw/docker-compose.yml` fills from `DEVCLAW_MCP_TOKEN` in
`stack.env`; the value never appears in git or in the config file. Check with
`docker exec openclaw-openclaw-gateway-1 openclaw mcp status`
(`mcp probe` needs the gateway stopped since 2026.11.4; `scripts/upgrade-smoke/openclaw.sh`
fetches each server's URL from the gateway instead).

**Undo:** run `openclaw mcp unset devclaw` in the gateway container, then
remove the `DEVCLAW_MCP_TOKEN` line from the gateway's `environment` in
`compose/openclaw/docker-compose.yml` and redeploy. The edge keeps reading the
same token for the devclaw console, so it stays in the master SOPS file.

#### Skill Workshop approval key retired (OpenClaw 2026.10.5)

OpenClaw 2026.10.5 retired Skill Workshop proposals and removed
`skills.workshop.approvalPolicy` (and `maxPending`) from the schema; the patch
dry run rejects it as `Unrecognized key`, and a rejected dry run applies none of
the file. There is no equivalent key: with no proposal flow there is nothing for
the owner to approve, so the platform file sets no `skills` key. Automatic
learning is `skills.workshop.autonomous.mode`, off on this host and host state.

#### Telegram bot tokens: enabled accounts only

The platform file owns every Telegram account's `botToken`: a SOPS exec
SecretRef (`docs/secrets.md`) for an enabled account, and `null` for a disabled
one. In a patch, `null` deletes the key. The gateway resolves secrets only for
enabled accounts, but a Telegram channel restart (any `channels.telegram.*`
edit) stops every configured account, including disabled ones. OpenClaw
2026.9.8 reads the token while stopping an account. A disabled account that
still holds a ref therefore fails the restart with `unresolved SecretRef`, and
hot-reload recovery escalates to a full gateway restart (SIGUSR2). With no ref
on disabled accounts, the same edit restarts only the Telegram channel.

- Disabling an account: set `enabled: false` on the box, and in the same PR set
  the account's `botToken` to `null` here. Until that PR deploys, any Telegram
  edit restarts the gateway.
- Re-enabling an account: in one `openclaw config patch`, set
  `enabled: true` and the ref (copy it from git history), then put the ref back
  here. The next deploy finds the ref already applied. Until the PR merges, a
  deploy deletes the ref again, so merge the PR first or straight after.

#### Vault search for every agent (`memory.search`, in the platform file since 2026-09-23)

Retiring the memory-wiki plugin also retired the only search the agents had
over the vault. `memory.search.extraPaths` is memory-core's own knob for
indexing directories or files outside an agent's workspace, and the platform
file points it at the vault's existing gateway mount
(`compose/openclaw/docker-compose.yml`'s `/home/node/memory` bind for
`openclaw-gateway`), so every agent's `memory_search` covers vault pages
without a second indexer. The same block sets `memory.search.enabled: true`:
the deploy switches memory search on for every agent. The live config had
carried an explicit `enabled: false` since the migration; the 2026-09-18
decision supersedes that, and because `openclaw config patch` merges objects
the platform file has to flip the key itself or the host's `false` would
survive every deploy. To switch search off again, set `enabled` to `false` in
the platform file and let the next deploy converge it - a hand edit on the
host is undone by the following deploy. The index this key builds is a
derived layer: memory-core writes into each agent's own sqlite store under
its workspace, never under the vault, so the index writes nothing there (decision
record: vault `system/proposals.md`, `2026-09-18-memory-engines-as-derived-layers`).
The gateway's `/home/node/memory` bind is read-only since issue 801, with
`domains/learning/` and Kit's `agents/kit/memory` mounted read-write over it (see
[Actor data contracts](#actor-data-contracts)). Applying it needs the gateway
restart `deploy.sh` already triggers for this key (confirmed against the
2026.9.5 schema: this key's apply hint is "Restart the gateway to apply.",
same as `plugins.entries`). After a deploy that changes this key, the owner
verifies on the host: one real agent turn whose tool summary shows a
`memory_search` hit on a vault path, and that the vault's `git status` (or
mirror equivalent) stays clean afterward - the first index over a vault-sized
directory takes a noticeable but bounded amount of time on first run, then
stays incremental.

#### Dreaming off (`plugins.entries.memory-core.config.dreaming.enabled`)

memory-core's dreaming is an upstream feature, on by default, that promotes
agent notes into the workspace `MEMORY.md` on a managed weekly cron ("Memory
Dreaming Promotion"). The vault is the one memory store, and `MEMORY.md` holds
a pointer to it (see [Workspace memory files are pointers](#workspace-memory-files-are-pointers)),
so the platform file sets `enabled: false`. The key is under `plugins.entries`,
so applying it recreates the gateway, and the restart's cron reconcile removes
the managed promotion job (the gateway's `docs/concepts/dreaming.md`: disabling
removes the explicitly declared jobs). The `timezone` and `frequency` already
in the live config stay, because objects merge. Turning dreaming back on is a
platform-file change, never a host edit.

#### Provider plugin allowlist (`plugins.allow`, lifekit-stack#175)

OpenClaw loads every bundled plugin that is enabled by default. That includes
more than two dozen model-provider plugins that nothing here routes to.
`plugins.allow` in the platform file lists the only plugin ids that load:

- **The routed providers.**
  - `anthropic`: every agent's model runs through the Anthropic provider.
  - `openai`: the openai auth profile.
- **Not `codex`.** The codex agent runtime is off: no agent's model, fallback
  or cron job runs on it, and its seven tools had no callers. Dropping it
  from the list changes the plugin set, so the deploy that ships it recreates
  the gateway. Add it back in the same PR that routes an agent to an
  `openai/*` model on that runtime.
- **The non-provider plugins the gateway already runs.** These include
  `telegram`, `memory-core`, both diagnostics exporters, `browser` and
  `github`.

A new upstream default-on plugin stays off until someone adds it here. On
2026.9.8 that is `kie`. The rehearsal on a copy of the live config applied the
key with "Change will apply without restarting the gateway" and stored it
exactly as written, so a later deploy finds nothing to change.

To add a plugin, put its id in the list in the same PR that routes to it, or
that enables it under `plugins.entries`. An entry enabled there but missing
from `allow` never loads, and `scripts/tests/test_platform_patch.py` fails on
it.

#### Inbound hooks and the finance pulse (in the platform file since 2026-09-18)

The same file turns on OpenClaw's inbound HTTP hooks for two callers and two
agents:

- `hooks`: enabled, `allowedAgentIds: ["finance", "kit"]` (the second is the
  firstmate-reply mapping below; it also lets a token holder target kit
  through the direct `/hooks/agent` endpoint, which the token already lets
  them do for finance), caller-supplied session
  keys off, and two mappings. The first: `POST <hook path>/finance-sentry` runs the
  finance agent in an isolated session and delivers to its Telegram chat. The
  template interpolates `kind` and `eventId` only: the push carries
  identifiers, the agent reads the detail back through its MCP tools. The
  template also tells the agent to end its message with the absolute `appUrl`
  that `get_pending_companion_events` returns per event (one bare link per
  line, none for an event without one, never a built or guessed link), so the
  Telegram message is clickable into the app.
  The second, `POST <hook path>/firstmate-reply`, is called by the reply
  pusher (see "Reply pusher"): it runs kit in an isolated session with a
  template that interpolates `home` and `noteId` only, and delivers to the
  owner's Kit DM through an explicit `channel: "telegram"` and
  `to: ${OPENCLAW_KIT_CHAT}`. Kit's persistent main session has no last route
  to that chat, so the mapping never delivers to `"last"`.
- `agents.defaults.heartbeat` and `agents.entries.finance.heartbeat`: **removed
  from the platform file with the 2026.11.9 bump** - that release retired both
  keys (`doctor --fix` migrates them into ordinary automation jobs), so
  `config patch` would re-add keys the schema rejects. The post-deploy doctor
  pass does the migration; the finance agent stays off the heartbeat lane (see
  the fs-685 note below). No `agents.entries` key remains in the platform file;
  every per-agent key is host state.
- **No value is in git or in `openclaw.json`.** The file holds the literal
  references `${OPENCLAW_HOOK_TOKEN}`, `${OPENCLAW_HOOK_PATH}`,
  `${OPENCLAW_FINANCE_CHAT}` and `${OPENCLAW_KIT_CHAT}`; OpenClaw resolves
  them from the container environment, which compose fills from
  `/srv/lifekit-secrets/stack.env` (see `.env.example`). `config patch` writes the reference back verbatim, so the
  deploy's compare sees equal strings and stays idempotent. The hook token is
  its own secret, never the gateway token (the gateway warns at startup if
  they match).
- **No new listener.** Hooks are routes on the gateway's existing 18789
  server: published on `127.0.0.1` only, reachable over the tailnet and from
  containers on the gateway's docker networks (that is how finance-sentry
  calls it), never from the public interface.
- **Order on a host that does not have them yet:** put the three variables in
  the env file first, then deploy. While one is missing or empty the deploy's
  dry run rejects the patch (`SecretRef assignment(s) could not be
  resolved`), nothing is written, the gateway stays as it was and the deploy
  ends red. After hooks are on, do not remove the token: a gateway with
  `hooks.enabled` and no token refuses to start. Rotate by changing the value
  in the env file (and in the caller's) and recreating the gateway.
- These keys hot-reload (`Change will apply without restarting the gateway.`);
  the patch step does not recreate the gateway for them. Adding the variables
  to the compose `environment` does change the service definition, so the
  deploy that first carries them recreates the gateway once in `up -d`.

#### Asking another agent (firstmate to finance or kit)

`scripts/ask-agent/ask-agent.sh <finance|kit> "<question>"` is the outbound half of
agent-to-agent asking; the return half is the relay both agents already have. It
POSTs once to the gateway's direct `/hooks/agent` endpoint (the token already
reaches it; `allowedAgentIds` lists both agents) with `deliver: false`, so nothing
goes to Telegram. The message carries a request id and tells the agent to answer
firstmate with a relay note whose first line is `ask <request id>`; the answer
lands as an ordinary inbox note and the script printed the id to match it. No
queue, no broker, no mapping, no change to the platform file.

The script reads its configuration from the environment: `ASK_AGENT_HOOK_URL` (the
full `/hooks/agent` URL) and `ASK_AGENT_HOOK_TOKEN_FILE` (a path; or
`ASK_AGENT_HOOK_TOKEN`). **Operator step:** the hook credential is provisioned
on the VPS outside any repo after the owner's recorded approval; the script fails
with exit 78 and a message naming the missing setting until then, exit 77 when the
gateway refuses the token. It passes the token to curl on stdin only and never prints it.

The pulse's checklist is not config. It is the `payload.message` of the
`ledger-pulse` cron row: an `agentTurn` run receives only that message (the
per-job scratch, and the workspace `HEARTBEAT.md`, which is a no-op in
2026.9.4, never reach it; see "The finance heartbeat, retired for an isolated
cron job" below for why the pulse is a cron row and not the heartbeat lane).
`scripts/ensure-finance-pulse.sh` declares it from `scripts/finance-pulse.md`:
the message is a short contract preamble (`NO_REPLY` or exactly one message) followed by
the checklist verbatim. The same script declares the row's `payload.timeoutSeconds`
(`TIMEOUT_SECONDS` in the script, with the headroom rationale). Run it on the host
after the `ledger-pulse` row has been created on the gateway; it is idempotent and
rewrites the message with `openclaw cron edit --message` and the timeout with
`--timeout-seconds`, each only when it differs. The edit hot-reloads and
restarts nothing. The checklist's closing `Links:` paragraph has the pulse end
a sent message with the matching app page as a plain URL (`/events`,
`/alerts`, or the single event's own `appUrl`; none for the weekly positioning digest
or a `NO_REPLY`); the app origin is not in git, so the paragraph tells the
agent to take it from a returned `appUrl`.

**The ledger-pulse gate.** The row is gated by a trigger script, so a run with nothing to do costs
no model turn (the token-cost audit, `docs/token-cost-audit.md`: about 0.44 USD a run, most runs ending in
`NO_REPLY`). `scripts/finance-pulse-gate/gate.js` is stored in the row and runs
`pulse_gate.py check` in the gateway; that read-only check calls two finance-sentry MCP tools
(`get_pending_companion_events` with held events included, `get_sync_health`) with the gateway's
`FINANCE_SENTRY_MCP_TOKEN`, and acknowledges or records nothing. It wakes the agent when the run starts at
or before 09:22 Europe/Dublin (the checklist's coverage-memo step, and the Sunday weekly digest), when any
companion event is pending, or when an account provider's last good sync is over 24h old; otherwise the
row fires nothing and leaves no run history, like `job-queue-drain`. A fault (finance-sentry down, token
refused) throws, so the row shows the error and its failure alert fires. What the agent does on a run is
unchanged: the checklist is still its whole task list. `scripts/ensure-finance-pulse.sh` installs the two
gate files to `/srv/openclaw/config/gates/ledger-pulse/` and sets the row's `--trigger-script`, only when
the stored script differs; the same script converges the row's failure alert (`--failure-alert
--failure-alert-after 1 --failure-alert-mode announce --failure-alert-channel telegram
--failure-alert-account-id default --failure-alert-to <chat>`, the chat from `FINANCE_PULSE_ALERT_CHAT` or
`LIFEKIT_TELEGRAM_CHAT` in the host env file), so a gate fault always reaches Telegram; after merge run it on the host as `lifekit`, then check one
gated run: `openclaw cron run <id> --expect-final --json` (afternoon runs with nothing pending report no run). **Undo:**
`openclaw cron edit <id> --clear-trigger`, and keep the script from re-adding it (revert this change).

**The model for recurring jobs and the deploy smoke turn.** One model, defined once: `agents.defaults.model.primary`
in `compose/openclaw-gateway/platform.patch.json`, the same file as `modelPolicy.allow`. `scripts/lib/cron-model.sh`
(`cron_model`) reads it and refuses a model that is not on the allow list. The deploy smoke turn
(`openclaw agent --model`), `ensure-kit-cron-models.sh` (every Kit cron row, strictly: a row on another model,
an older Opus included, is repinned), `scripts/cron/reconcile.py` (every manifest row, the needs-you digest and mail reader included), `ensure-doc-door.sh` and
`ensure-finance-pulse.sh` all take it from there, so no script names a model. `scripts/tests/test_cron_model_policy.py`
fails when a script spells a model out or the policy model leaves the allow list; a dropped `--model` is caught by the
per-script behavioral tests (`test_deploy_openclaw.py`, `test_kit_cron_models.py`, `test_reader_agent.py`,
`test_finance_pulse.py`), which assert the policy model in the stubbed argv. Kit's chat model
is a per-agent entry (host state) and is not covered. The scripts are host steps after the merge: the deploy runs
`ensure-doc-door.sh`, and checks the rest against `scripts/cron/manifest.yaml` ("Cron declarations check"); converge
them as `lifekit` with `python3 scripts/cron/reconcile.py apply` (`--check` first), which also sets the cron model on
every Kit row. No heartbeat runs (2026.11.9 retired the key;
the finance pulse is the gated `ledger-pulse` row above), so it makes no model call.

**Gates for the scheduled mail jobs.** Like `ledger-pulse` and `job-queue-drain`, the doc-door scan and the needs-you mail
reader are gated by a trigger script, so a tick with nothing to do starts no model turn and leaves no run history. Both
gates only ask `door.py` in the reader agent's workspace (`scripts/doc-door-gate/scan.js` runs `door.py check`,
`mail.js` runs `door.py mail-check`; each is one read-only mail search, nothing filed, converted or reported). `check` wakes the
scan when a document waits for its report, a Drive filing or report copy is pending, or the search shows a message
the scan has not seen; `mail-check` wakes the reader when the reader's own search window has mail. Both also wake on a search that
fails or an answer they cannot read, so a fault never silences the job. A skipped reader tick would make the digest read "the mail
read has not run": `mail-check` stamps its last empty check for `door.py mail-idle` to print, but the digest prompt does not read
it, so gating the reader also needs that idle rule added to the prompt. The deploy installs
`scan.js` (`ensure-doc-door.sh`); `mail.js` becomes the reader row's trigger only when `scripts/cron/manifest.yaml` moves that row to the
reader agent ("Inference accounts" under the needs-you digest), with its install entry; until then the row runs every tick, ungated. Check one idle and one busy tick: `openclaw cron run <id> --expect-final --json`. **Undo:**
`openclaw cron edit <id> --clear-trigger`, and revert the script change.

**Lanes for market signals.** finance-sentry delivers a severe intraday move (a held name moving 2x its alert bar) immediately by wake; routine `MarketStructure` and `NewsCluster` signals are held and batched into the three-times-a-day `ledger-pulse`, step 1 of `scripts/finance-pulse.md`.

**The payload is stateless (the rule).** Every `agentTurn` cron run is a fresh
session that receives only its `payload.message`, so a rule that needs to know
what an earlier run sent ("no message in the last 7 days", "not yet delivered",
"since the last digest") is answered by guessing, and the guess is almost always
"nothing sent": the run sends again, every slot. The pulse did exactly that with
the rebalance notice (about three a day for two weeks). A payload may decide only
from its own inputs: acknowledged events, live tool data, the run's own date and
time, or a state file the job itself writes and reads (the memory-vault cleanup's
`audits/m6-decided.json`). So a notice that must reach the operator once
rides on the event finance-sentry emits once per episode (the `RebalanceProposal`
and `ThesisBreak` companion events, relayed and acknowledged in step 1;
finance-sentry classifies a `ThesisBroken` alert as a `ThesisBreak` event, and the
alert's default dedupe (an open alert on the same thesis suppresses a new one, then
a 24 h silence window) gives one alert and one event per break, which step 1 relays
once it is held for the digest or older than 6 h, so a break is never dropped), live
state such as allocation drift is context for a message that is going out anyway,
and a periodic digest is a fixed slot the run reads from its clock (the Sunday
09:20 run, `session_status` for the time). `scripts/tests/test_cron_payloads_stateless.py`
fails on memory-of-delivery phrasing in any declared cron payload
(`scripts/finance-pulse.md`, the `ensure-*.sh` payloads, the runbook's `--message`
examples). The test gate sees phrasing only; the rule is the review question
"could a run with no memory answer this?".

**A timed-out run that already sent is retried (not fixed here).** The scheduler
re-runs a recurring job after an execution error (30 s, 1 m, 5 m backoff) as a new
isolated session, so the retry cannot see that the first run's message settled; on
2026-10-24 a run delivered and was then marked timed out, and the retry sent the
same notice. Checked against OpenClaw 2026.10.5: no `cron` config key or `cron
add`/`edit` flag turns the retry off or makes it conditional on a settled send, and
a payload rule cannot cover it without reading run history, which the stateless rule
forbids. With the repeating steps gone a retry finds less to send, but it can still
resend: after a timed-out run that already sent, events still pending because the
run was cut off between the send and the acknowledgement (the verdict is recorded
before the acknowledge on purpose), and the Sunday digest or the step 7 coverage read when the first run fails
fast near 09:20, since the first retry starts 30 s after a failure, before the
09:22 cutoff of steps 6 and 7. No guarantee covers these until the OpenClaw change below.
Closing the gap properly takes an OpenClaw change: retry only when no outbound
message settled in the failed run.

**Rollout after a change to `scripts/finance-pulse.md`:** nothing to restart. Once
the change is on `main` and deployed, run `/srv/lifekit-stack/scripts/ensure-finance-pulse.sh`
on the host as `lifekit`; it rewrites the row's `payload.message` (hot-reload),
and `docker exec <gateway> openclaw cron show <id>` confirms it. The rebalance
episode already notified stays quiet until finance-sentry opens a new one. The
mail-reader payload of the needs-you digest changed in the same release:
run `python3 scripts/cron/reconcile.py apply` from `/srv/lifekit-stack` too.

A pulse whose message carries no checklist still runs the model (scratch does
not gate an agentTurn run), but only calls the companion pull by chance - the
failure mode of 2026-09-26 to 2026-10-05, when a checklist seeded into the
scratch was never shown to the model and companion events went undelivered.
After any change to `scripts/finance-pulse.md`, re-run the script on the host:

```bash
/srv/lifekit-stack/scripts/ensure-finance-pulse.sh
```

#### The finance heartbeat, retired for an isolated cron job (fs-685, 2026-09-26)

The heartbeat lane above (`agents.entries.finance.heartbeat`) turned out not
to isolate the way its `isolatedSession` key implies. A heartbeat tick is a
system-owned automation row, not a cron job: every tick of a given agent
reuses one persistent session (`agent:<id>:main:heartbeat`), and the row has
no delivery block of its own - `isolatedSession`, `target`/`to` only steer
where a heartbeat *would* deliver, they do not give the tick its own session
or a tracked delivery the way a cron job's `sessionTarget`/`delivery` fields
do. In practice that let a tick's working notes and recaps leak into the
operator's own chat instead of staying confined to one tracked, delivered
message. A cron job with `payload.kind: "agentTurn"` is structurally
different: every run gets a fresh `agent:<id>:cron:<jobId>:run:<uuid>`
session, and its `delivery` block is tracked per run (`deliveryStatus`:
`delivered`/`not-requested`/etc.), the same shape `ledger-opportunity` already
uses.

The fix retires the heartbeat tick (`agents.entries.finance.heartbeat.every`
set to `"0m"` in the platform file, deployed; the key itself is gone since
2026.11.9, see "Inbound hooks and the finance pulse") and replaces it with a new
cron row, `ledger-pulse`, that mirrors `ledger-opportunity`'s shape: isolated
session target, Telegram announce delivery, and a prompt that requires either
exactly one delivered message or a bare `NO_REPLY` with no other output. Both
changes hot-reload - `agents.entries` and cron rows are both "no restart"
categories - so applying either does not recreate the gateway container.

The cron row is host state (like every other `agents.entries` key and every
cron job), so it is not in git; recreate it on a host that does not have it
yet with the gateway CLI, using the env var (never a literal chat id) that
already backs the retired heartbeat:

```bash
docker exec openclaw-openclaw-gateway-1 sh -c '
openclaw cron create --json <<JSON
{
  "name": "ledger-pulse",
  "displayName": "Ledger pulse (finance)",
  "agentId": "finance",
  "schedule": {"kind": "cron", "expr": "20 9,15,21 * * *", "tz": "Europe/Dublin"},
  "sessionTarget": "isolated",
  "payload": {
    "kind": "agentTurn",
    "message": "placeholder - ensure-finance-pulse.sh replaces this with the preamble plus scripts/finance-pulse.md",
    "model": "anthropic/claude-sonnet-5-5",
    "timeoutSeconds": 300,
    "lightContext": true,
    "toolsAllow": ["*"]
  },
  "delivery": {
    "mode": "announce",
    "channel": "telegram",
    "to": "'"$OPENCLAW_FINANCE_CHAT"'",
    "accountId": "finance",
    "bestEffort": true
  }
}
JSON
'
```

Right after creating the row, run `/srv/lifekit-stack/scripts/ensure-finance-pulse.sh`
so the message carries the checklist (the placeholder above does not), the
timeout matches the script's declared value, and the row gets its gate and its
failure alert (the creation payload above sets neither).

**Verify** after creating or after any change to the row: trigger one run
(`openclaw cron run <id> --expect-final --json`) and confirm the result's
`sessionKey` matches `agent:finance:cron:<id>:run:<uuid>` (a fresh uuid per
run, never the old `agent:finance:main:heartbeat`) and `deliveryStatus` is
`delivered` or `not-requested` (a `NO_REPLY` reply sends nothing, so
`not-requested` there is correct, not a failure). `openclaw cron show <id>`
should report the row `enabled` with `sessionTarget: "isolated"`.

**Rollback** (on 2026.11.8 or older; 2026.11.9 rejects the key): restore `agents.entries.finance.heartbeat` to its pre-fs-685
shape (`every: "6h"`, the same `activeHours`/`model`/`lightContext`/
`isolatedSession`/`target`/`to`/`accountId`/`timeoutSeconds` this file carried
before, from git history) and disable or remove the `ledger-pulse` row
(`openclaw cron edit <id> --disable` or `openclaw cron rm <id>`). Both sides
of the rollback hot-reload the same way the fix does.

**Known gap at ship time:** scheduled cron runs on this host currently fail
on an unrelated auth problem (tracked separately, not touched by this
change), so the acceptance criterion of one full day of scheduled wake-ups
observed clean is not yet signed off - it is blocked on that separate fix,
not on this one. The manual trigger above is the isolation/delivery proof
available until scheduled runs are healthy again.

#### The finance agent after `ledger-scan` (retired 2026-09-19)

The push path above and the pulse replace the polling scan. `ledger-scan` (two
parked rows on the finance agent, every 2h 07:00-23:00 Dublin, disabled since
2026-08-31) is retired, not re-enabled: finance-sentry's jobs detect, the hook
wakes the agent with ids, the pulse carries the digest and the weekly
positioning digest. `ledger-lit-digest` (Sunday 20:00 Dublin, two rows) is also parked; it
is neither retired nor revived by this change. Neither the cron store nor the
finance agent's workspace is in git, so this change is three operator steps on
the host. Step 1 ran on 2026-09-19 against the live gateway: the two parked
`ledger-scan` rows are gone from the cron store. Step 3 (the persona) is
done: the Ledger persona is composed from finance-sentry by
`scripts/ledger-persona/` (pinned in `PIN`), so the hand edits below no
longer apply and stay as the record. Step 2 (the skill allowlist) is pending
the finance agent skill cleanup, which runs once the new persona is live: it
removes the retired-scan leftovers (`thesis-tracker`, `catalyst-calendar`,
`idea-generation`) from the allowlist and the workspace, and the stale
`event-log.jsonl` / `learning-journal.jsonl` files from the workspace
`state/`. Once that cleanup has run, steps 2 and 3 are done; the steps stay
listed for a rebuilt host.

1. **Cron store.** Remove the parked `ledger-scan` rows through the gateway's
   own cron command (the ids come from `openclaw cron list --all --json`,
   filtered on `name == "ledger-scan"`):

   ```bash
   docker exec openclaw-openclaw-gateway-1 openclaw cron rm <ledger-scan job id>
   ```

   The scan prompt (`state/ledger-scan.prompt.txt`), its backup and the
   agent-side dedup log (`state/event-log.jsonl`) stay on disk as history; the
   companion `DedupKey` and the hook's `Idempotency-Key` own dedup now.

2. **Skill allowlist.** A wake turn (hook mapping, pulse) loads every assigned
   skill's frontmatter into its bootstrap, and OpenClaw 2026.9.4 has no per-run
   skill filter: `agents.entries.<id>.skills` is the only knob and it applies
   to every turn of that agent. Drop the six deck and model skills from
   Anthropic's `equity-research` marketplace plugin that no wake turn uses
   (`earnings-analysis`, `earnings-preview`, `sector-overview`, `dcf-model`,
   `comps-analysis`, `competitive-analysis`) and the three leftovers of the
   retired scan (`thesis-tracker`, `catalyst-calendar`, `idea-generation`);
   keep `github`, `notion`, `skill-creator`. Arrays replace under
   `config patch`, so the list below is the whole allowlist:

   ```json5
   {
     agents: {
       entries: {
         finance: {
           skills: [
             "github", "notion", "skill-creator",
           ],
         },
       },
     },
   }
   ```

   Dry-run first, then apply, the same two commands as the per-agent patch
   below; `agents.entries` keys hot-reload. Re-assign a deck or model skill
   for an interactive session by adding it back to the list. The current
   full list, with the deck and model skills back, is in
   [Per-agent skill allowlists](#per-agent-skill-allowlists).

3. **Persona.** The finance workspace `AGENTS.md` (host state, 18,667 bytes
   against `bootstrapMaxChars` 20,000) still carries the scan's mechanics.
   Move them out, nothing else:

   - "Research-first mode", first paragraph: replace "it stays in the event
     log. Thresholds live in the `ledger-scan` cron prompt (no config file)."
     with "it stays unsent. Detection and thresholds are server-side in
     finance-sentry: events reach you by push (the finance-sentry hook wakes
     you with ids) and by the 6h pulse; you interpret, you never poll."
   - "On-disk state": delete the `event-log.jsonl` dedup-log bullet and the
     "There is no `config.json`" sentence (the file exists). Keep one line:
     `state/` files (the learning journal) are reached with bash and an
     absolute path, workspace file tools cannot reach them; watchlist, theses,
     quotes and IPS live in Postgres via MCP, not on disk.
   - "Cadence": delete the `ledger-scan` `dry_run` bullet and the
     "Silence-check" bullet (the pulse checklist owns the weekly positioning digest).
     Reword the first bullet to "Event-driven only. No polling scan, no daily
     digest, no morning brief. The pulse (`ledger-pulse` message) carries
     the digest and the Sunday positioning digest." and the THESIS BREAK bullet to
     "always notify - bypasses every silence rule." Keep the Delivery bullet.

   On a scratch copy of the 2026-09-19 file the three edits leave 18,169
   bytes (17,933 characters) - the size step 3 will produce, not the live
   file's: the scan mechanics were about 500 characters of the persona;
   the rest of the bootstrap cut comes from the dropped skills and from
   `lightContext` on the pulse. Anything beyond these three edits is a persona
   rewrite, which this change does not do.

The per-agent half stays host state and is still applied by hand. The patch
below addresses the 2026-09-16 `openclaw security audit` warnings that name
agents (`tools.exec.security_full_configured`,
`tools.exec.agent_skill_mcp_boundary_drift`, `models.weak_tier`); the
platform file above clears `gateway.auth_no_rate_limit`. It is checked
against the 2026.9.4 schema. Save it as `openclaw.patch.json5`:

```json5
{
  agents: {
    defaults: { model: { fallbacks: [] } },
    entries: {
      kit: { model: { fallbacks: [] } },
      career: { model: { fallbacks: [] }, tools: { exec: { mode: "ask" } } },
      fable: { tools: { exec: { mode: "ask" } } },
    },
  },
}
```

Apply it (dry run first). These keys hot-reload: the CLI prints
`Change will apply without restarting the gateway.` and no recreate is
needed (applied this way on 2026-09-17).

```bash
docker exec -i openclaw-openclaw-gateway-1 openclaw config patch --stdin --dry-run < openclaw.patch.json5
docker exec -i openclaw-openclaw-gateway-1 openclaw config patch --stdin < openclaw.patch.json5
```

Exec policy per agent:

- career: set to `ask` - 0 exec calls in 30 days and no domain cron. (learning and
  social had the same setting until they were deleted on 2026-10-07.)
- fable: `full` to `ask` - no sessions ever; its only automated turn is the deploy pong smoke.
- kit keeps `full` - the github skill needs a host binary (145 exec calls in 30 days),
  and since health folded into kit on 2026-10-07 the three claw CLIs are kit's only write path for food,
  workouts and daily state.
- finance keeps `full` - it reaches its `state/` files (the learning journal)
  with bash (2160 exec calls in 30 days, counted before `ledger-scan` was
  retired).

Command-kind crons (`weekly_log_summary`, and `memory_vault_audit` until it moved to a host
timer) bypass exec policy.

Expected `openclaw security audit` after the patch: `gateway.auth_no_rate_limit`
and `models.weak_tier` cleared; `security_full_configured` (devclaw, until it was retired) and
`agent_skill_mcp_boundary_drift` (kit, finance) remain.

Follow-up, out of scope for this change: the boundary-drift remediation
(sandbox those agents, or split the sensitive MCP servers into a separate
gateway).

#### Per-agent skill allowlists

`agents.entries.<id>.skills` is host state. These are the whole lists; arrays
replace under `config patch`, so a change patches the full list for that
agent (dry-run first, the same two commands as above; the keys hot-reload).
Every repo skill `scripts/skills/manifest.yaml` declares enabled for an agent
must be on that agent's list: the deploy's skill check fails otherwise and
prints the patch ("Skill declarations check").

```json5
{
  agents: {
    entries: {
      kit: {
        skills: [
          "github", "skill-vetter", "skill-creator", "secondmate-relay",
          "openai-whisper", "youtube-transcript", "workout-log", "job-queue",
          "video-eval", "needs-you",
        ],
      },
      career: {
        skills: [
          "github", "notion", "browser-automation", "diagram-maker",
          "youtube-transcript",
        ],
      },
      finance: {
        skills: [
          "github", "notion", "skill-creator", "earnings-analysis",
          "earnings-preview", "sector-overview", "dcf-model", "comps-analysis",
          "competitive-analysis", "youtube-transcript",
        ],
      },
    },
  },
}
```

Not on any list:

- `gh-issues`: it tells an agent to spawn fix agents and open PRs; builds go
  through the relay note instead.
- `summarize`, `nutrition-claw`, `life-state`: their
  `skills.entries` are disabled, so an allowlist name shows the model
  nothing. The CLIs stay: Kit runs them by command from its persona and its
  cron prompts, and their workspace directories stay where they are.
- `video-frames`: no skill by that name is installed.

The [openclaw-config mirror](#openclaw-config-mirror) picks up the live lists
on its next run.

### OpenClaw audit bundle A (2026-11, lifekit-stack#530)

One change set from the 2026-11-15 setup audit. The repo carries the platform half; the rest is
host state and runs once, in the order below. The deploy applies the patch and, because the
image tag and compose env changed, recreates the gateway once.

**In git (`platform.patch.json`, compose, Dockerfile):**

- `agents.defaults.bootstrapMaxChars: 24000` - Kit's and finance's `AGENTS.md` are over the 20,000
  default and were truncated in the system prompt.
- Web search is Claude Code's native `WebSearch`: no provider is pinned
  (`tools.web.search.provider: null` deletes the live key) and `duckduckgo` is not in
  `plugins.allow` (its HTML scraping is bot-blocked from the VPS, #1034). `api` auth mode has no
  native search. `lossless-claw`, `codex`, `browser-automation` and `duckduckgo`
  entries are dropped (`null`): `codex` and `browser-automation` were enabled but never in
  `plugins.allow`, so they never loaded, and dropping keeps today's behaviour (`codex` stays out
  on purpose, see `test_platform_patch.py`; `browser` is the allowed one). A `duckduckgo` entry
  left outside the allowlist would log a config warning. `plugins.slots.contextEngine` is
  dropped too: lossless-claw degraded to "legacy" on every turn because the `claude-cli` runtime
  host cannot assemble-before-prompt, compact or call the runtime LLM. The `claude-cli` boundary
  stays.
- `hooks.defaultSessionKey: "hook:lifekit"` (security audit warn; mappings are all `isolated`).
- `agents.defaults.model`, `subagents.model` and `modelPolicy.allow` on
  `anthropic/claude-sonnet-5-5` (plus `anthropic/claude-opus-5-5` allowed for Kit's own chat).
  The needs-you digest takes the same model (`scripts/cron/manifest.yaml`).
- `channels.telegram.accounts.reading.enabled: false`; learnclaw answers through Kit only. (Re-enabled on its own token by the daily LeetCode problem, #594; see "Daily LeetCode problem".)
- Gateway env `NODE_COMPILE_CACHE=/var/tmp/openclaw-compile-cache` (dir made in the image) and
  `OPENCLAW_NO_RESPAWN=1`.
- OpenClaw 2026.10.9 -> 2026.11.3 (Dockerfile tag). The 2026.10.10 changelog has no breaking
  change for these keys; the deploy's upgrade path backs up the config and re-pins official
  plugins as usual.

**Host steps (operator, gateway container `openclaw-openclaw-gateway-1`).** Steps 1 and 2 (per-agent
models, then the cron model scripts) run BEFORE the merge, from a checkout of the PR branch:
`/srv/lifekit-stack` only gets the new `scripts/ensure-kit-cron-models.sh` when the merge deploys. The single
gateway recreate comes last, after the merge deploy; it must not run before steps 1 and 2, because
the new `modelPolicy.allow` lists only the 5.5 models. Steps 3 onward run after the deploy.

1. Per-agent models (host-state half; `openclaw config patch` merges, so unlisted keys stay):
   career, finance and learnclaw `model` -> `anthropic/claude-sonnet-5-5`; Kit's `model` ->
   `anthropic/claude-opus-5-5`. Check the agent ids with `openclaw agents list`.
2. `scripts/ensure-kit-cron-models.sh --check`, then without `--check`: every Kit cron job whose
   `payload.model` is empty or is not the repo's cron model (`agents.defaults.model.primary` in
   `compose/openclaw-gateway/platform.patch.json`, read by `scripts/lib/cron-model.sh`) is pinned to it,
   so a row left on an older Opus (`claude-opus-4-7`) converges too (`openclaw cron list` must then show
   the cron model on each model-running job; `command` jobs run no model and are skipped). Also run
   `python3 scripts/cron/reconcile.py apply`, which declares each manifest row's model from the same
   place.
3. Pin the plugin installs: `openclaw plugins install "@openclaw/diagnostics-prometheus@<core>" --force`
   (the core version is `openclaw --version`); then
   `openclaw plugins inspect <id>` shows the exact version and `openclaw security audit` drops
   the unpinned-spec warning.
4. Tool allow-list: run one verification turn first (`openclaw agent --agent kit -m "list your
   tools" --json`) and confirm the Workspace and finance-sentry MCP tools reach Kit under their
   real names. Only then remove the unknown `tools.allow` names startup warns about (`edit`,
   `process`, `video_generate`, `show_widget`, `progress_card`, `ask_user`, `mcp__*`, `memory_*`,
   `openclaw__*`) and add `intent` to Kit's and finance's allow. `tools.allow` is a replacing
   array, so send the whole list.
5. After Kit's `AGENTS.md` is under the new limit, add one line to it naming what Kit
   backgrounds to a sub-agent (research, long tool work).
6. Firewall on 18789: `gateway.bind` `lan`, `gateway.auth.mode` `trusted-proxy`,
   `gateway.trustedProxies` exactly `10.231.78.2`, and direct access blocked
   (`curl -m 3 http://<host tailnet ip>:18789/healthz` fails; `127.0.0.1:18789` is unpublished in
   trusted-proxy mode). `openclaw security audit` must show no critical finding.

**Acceptance (48 h after):** no "truncating in injected context", no "[context-engine] ...
degraded" and no duckduckgo config warning in the gateway log; one real Kit turn where
`web_search` returns results; `openclaw models status` shows the 5.5 models; `openclaw channels
status` shows `reading` disabled (until the daily LeetCode problem's operator steps enable it again).

### The career weekly cron

Since the 2026-09 fleet reshape (see `docs/openclaw-agent-design.md`), career
has one delivering cron job, `career-weekly`. What each run does is in the
agent's `AGENTS.md` (`defaults/agents/career/workspace/`). It is paused: the
row was disabled on 2026-10-07 until the job hunt restarts, and it comes back
with `openclaw cron enable <id>` (id from `openclaw cron list --all`). Turn
the disabled `career` Telegram account back on first: see "Telegram bot
tokens: enabled accounts only" above. Its
`social-weekly` sibling went with the `social` agent the same day. The rows
are host state in the gateway's store. To recreate the row on a rebuilt host,
use this shape, checked against 2026.9.5. `cron add` has no failure-alert flags, so the alert is a follow-up
`cron edit`. It goes through the kit `default` bot, so a broken domain bot
still reports its own failures. `OWNER_CHAT` is `LIFEKIT_TELEGRAM_CHAT` from
the host env file. Never write the value into git.

```bash
GW=openclaw-openclaw-gateway-1
docker exec "$GW" openclaw cron add --name career-weekly \
  --display-name "Career weekly pulse" --agent career \
  --cron "0 9 * * 1" --tz Europe/Dublin --session isolated \
  --message "Run the weekly career pulse (career-weekly) as your AGENTS.md defines it." \
  --timeout-seconds 600 --announce --channel telegram --account career --to "$OWNER_CHAT" --json
# take "id" from the output, then:
docker exec "$GW" openclaw cron edit <id> --failure-alert --failure-alert-after 1 \
  --failure-alert-channel telegram --failure-alert-account-id default \
  --failure-alert-to "$OWNER_CHAT" --failure-alert-mode announce --no-best-effort-deliver
```

Remove a row with `cron rm <id>`. The
`skill-collection-review-<agent>` rows are system-owned, so `cron rm`
refuses them. `openclaw agents delete <id>` removes them along with the
agent's entry and bindings.

### Take the study panel away (one-time, if it was ever applied)

The `study-panel` agent's definition and its ensure script are gone from the
repo, so the deploy no longer checks its tool cap, and a leftover workspace
would be treated as an agent with a door. Do this once, before or with the
install check on the server. As the admin account, check whether a live entry
or workspace exists:

```bash
GW=$(docker ps -q --filter label=com.docker.compose.project=openclaw \
  --filter label=com.docker.compose.service=openclaw-gateway | head -n 1)
docker exec "$GW" openclaw config get agents.entries.study-panel --json
sudo ls /srv/openclaw/config/agents/study-panel
```

If either one exists, run `docker exec "$GW" openclaw agents delete study-panel`.
It removes the entry, its bindings and its `skill-collection-review-study-panel` cron,
and moves the agent's directories to the trash; afterwards both checks come back empty.
If neither exists, there is nothing to do. Not verified live.

### Vault writer (host timers)

The gateway mounts the vault read-only (issue 801), so the two jobs that wrote it from there are
host timers in `scripts/vault-writer/` (issue 917), each with its section in that directory's
`data-contract.md`:

| Unit | When | Runs as | Does |
| --- | --- | --- | --- |
| `lifekit-vault-model-pass.timer` | Sunday 03:50 London | the admin account | the weekly model pass below: one `claude -p` turn in `/srv/memory` |
| `lifekit-vault-owner-calls.service` | when the pass's unit succeeds | the admin account | sends the owner calls the turn listed to Kit (below) |
| `lifekit-vault-log-flush.timer` | hourly | `lifekit` | `door.py log-flush`: appends each reported document's vault log line ("Document door") |

All run their code from the deploy checkout, so a merge is live on the next run; only the five
unit files are installed. All have `ProtectSystem=strict` with `/srv/memory` their one vault write
path, and skip while `/srv/memory` has no clone.

**The weekly model pass.** It succeeds the `memory-vault-cleanup` Kit cron, paused since issue
801. It runs 20 minutes after the weekly vault audit (`scripts/memory-audit/`, "Weekly vault audit
(host timer)" below) and does the vault design's model jobs, only on the findings that audit just
wrote (`audits/findings.json`, plus the contradiction candidates and the Rotation section of
`audits/latest.md`):

| Job | Input | Does |
| --- | --- | --- |
| M1 | `page-too-long` | splits the page by subject into its owning pages, keeping every fact |
| M2 | `restated-subject` | replaces the copy with a link to the owning page, updating the owner first when the copy is newer |
| M3 | SUSPECT contradiction candidates | the newest dated evidence wins; two owner rulings with nothing newer become an M6 call |
| M4 | log items in the Rotation section | lifts any lasting fact from the moved entries into a page |
| M6 | what M3 cannot settle, findings on files it may not edit | one owner call each through the relay `decide`, with a recommendation |

`scripts/vault-writer/model_pass.py` does what no model turn should decide. A report not dated today
(UTC) gets one `audit | skipped: audits/findings.json is stale (<date>)` line and no turn. Otherwise
it holds `.model-pass` for the whole turn and removes it afterwards, also on a failure. It runs the
turn as `memory-model` (`GIT_AUTHOR_*` and `GIT_COMMITTER_*`). It fails the unit when the turn errors,
times out (25 minutes), leaves no `audit | model pass:` line for today in `log.md` or writes no
`audits/m6-calls.json`, so the unit gauge and the "host systemd unit is down or failed" rule report
it. The turn gets the prompt in `scripts/vault-writer/model-pass.md` on stdin, with Claude Code's
file tools and shell, no MCP server, no settings and no session kept, on the `sonnet` alias
(`MODEL_PASS_MODEL` overrides). The admin account is in the `docker` group, so the unit hides the
docker socket, the account's user-manager bus and its ssh keys (`InaccessiblePaths=/run/docker.sock
/run/user ~/.ssh`): the turn, which reads vault text, has no docker socket, no `systemd-run --user`
and no key for a loopback `ssh` session, the ways to docker or the gateway outside this sandbox. That does not confine
what it writes: the vault is still run later by accounts in the `docker` group (memory-sync's git,
the audit's scripts, the owner-calls unit's commit), and Claude Code's home (`~/.claude`,
`~/.claude.json`) stays writable for its session, so a hook or MCP server written there runs in the
admin's next interactive Claude Code session, outside this sandbox. Its reply goes to the journal:
`journalctl -u lifekit-vault-model-pass.service`.

Deterministic work (lint, index, rotation, archive moves) stays in the vault's
scripts. Every edit is a git commit by `memory-model` with a `model:` subject, so
`git log --author=memory-model` lists the pass and any commit reverts on its own.
Each job gates itself: it runs `bin/lint.sh --changed --tsv`, reads only the rows
for the files a finding changed and is all-or-nothing per finding: if any stays red
it restores every file the finding touched (`git checkout` of a tracked file,
removal of one it created) and names the finding as skipped in its closing log
line, otherwise it commits them together with `git commit --no-verify -- <its
paths>`. The vault hook is skipped because it lints every changed file on
disk, including the red ones memory-sync leaves uncommitted, which would refuse the
commit for files the job never touched. When `bin/log.sh` reports its entry
uncommitted (the same hook refuses it), the job commits that log file itself the
same way, as `model: log ...`. Before editing a file a job runs `git status
--porcelain -- <path>`: a path that is already dirty holds someone else's
uncommitted edits (a red file memory-sync kept), so the job skips that finding
this week, never restores or commits the file, and names it in its closing log
line; the next week's run retries it. No edit is left on disk for memory-sync to
sweep into an `auto:` commit; a crash past the one-hour `.model-pass` window can
still do that, and is a known residual risk. The pass never pushes:
[memory-sync](#memory-vault-sync) pushes its commits on the next tick, and skips
its ticks while the pass holds `/srv/memory/.model-pass` (an hour at most); so do
intake-to-vault and the log flush. It never edits `sources/`, `PLAN.md`, `audits/`
or generated blocks; such a finding becomes an M6 call.

The audit rotates (`bin/audit.sh --rotate`) before this pass runs, so M4 reads
entries rotation has already moved rather than distilling before the move. That
loses nothing once the vault's rotation moves logs verbatim; running M4 before the
move needs the audit to report due rotations without applying them, a vault
change.

**Owner calls go through the relay `decide`, never notify-relay** (lifekit-stack#731).
Each M6 call is one envelope through the kit-relay `decide` verb ("Decisions through
fleet-policy"), so it lands in fleet-policy's `p16.jsonl` with actor `kit`. The pass reaches Kit
through `scripts/vault-writer/kit.py`, which runs Kit's own installed skills in the gateway with
`docker exec`: `kit.py decide <file>` pipes the envelope to `skills/secondmate-relay/relay.sh decide`,
and `kit.py needs-you open ...` runs `skills/needs-you/needs_you.py open`. The turn has no socket,
so it never runs `kit.py`: it lists each call as `{key, envelope}` in `audits/m6-calls.json`, and
`lifekit-vault-owner-calls.service` (`model_pass.py relay`, no model) sends them after it,
holding `.model-pass`. It sends only a well-formed envelope whose subject is `memory-vault: <key>`,
each key once. A call a matrix row answers
is a self call: `recorded` (or `refused-ruled` / `refused-repeat` when a ruling or his earlier
answer settles it), never posted. The relay step makes no edit, so no edit precedes its verdict:
a `recorded` self call's object in `audits/m6-decided.json` keeps the envelope's `answer`, and the
turn makes the edit that stored answer names (never one it rebuilt that week) on the next week's run, and an answer a ruling implies is not applied by the pass. Only a `filed` verdict reaches the owner: a needs-you ledger entry whose id
is the call id, whose ask and options are the envelope's title and options, and whose context quotes
its rows; a filed call the ledger refuses fails the unit and is left out. Kit's main session raises every open entry at its
next needs-you digest; the cron's `sessions_send` to `agent:kit:main` has no host form and is not
needed for that. Each call is decided once: `audits/m6-decided.json` (vault-side state, not a
knowledge page) holds one `{key, verdict, id}` per decided call (plus `answer` for a recorded self
call), and one `{key, verdict: "refused",
message}` per call fleet-policy refused. There is one call per finding, keyed
on its rule and path plus the one thing its detail names when the rule can flag several
on that path (the adapter of an `adapter-unverified` finding), and one per M3 subject,
keyed `contradiction <subject>` on its `audits/latest.md` heading; never on counts or
the call's wording, so a call reworded or recounted the next week is not decided or
filed again, and a new adapter on an already-flagged page still is. The key is also the
envelope subject (`memory-vault: <key>`), so fleet-policy's repeat and ruling checks
match one call, never every call on the same page. A key whose
decide failed is left out so the next week's run retries it; a refused one is kept with the
relay's message, so the next week's turn fixes the envelope from it and the relay sends it once
more. A key no longer among the run's calls drops out. The old notify-relay list in
`audits/needs-denys-state.json` is never read.

**The doc-door log flush.** In the gateway `door.py` files each report and marks its vault log line
pending (`logged: false`); the flush appends every pending line through the vault's `bin/log.sh`
(committed as `Kit (lifekit-vps)`, like intake-to-vault) and marks it logged. It runs as `lifekit`,
the only account that can read the 0700 doc-door state, and does nothing while `.model-pass` is
under an hour old. A line that fails stays pending for the next tick and fails the unit.

**Install** (operator, root; the host step is lifekit-stack#949):

1. The relay `decide` verb must be installed in Kit's workspace first: the model pass's owner calls
   go through it. `sudo -u lifekit bash /srv/lifekit-stack/scripts/ensure-skills.sh` (the deploy runs it; "Skill declarations check"), then
   check that `docker exec "$GW" grep -c decide
   /home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh` is not 0.
2. Rehearse one weekly run on a copy of the vault, as the admin account (below).
3. `sudo bash /srv/lifekit-stack/scripts/vault-writer/install-vault-writer.sh`. It finds Claude
   Code as the admin account (`CLAUDE_BIN` overrides), installs the five units and enables both
   timers.
4. Remove the paused cron row: save it with `docker exec "$GW" openclaw cron list --all --json | jq
   -c '.jobs[] | select(.name == "memory-vault-cleanup")' > ~/cron-retired-917.jsonl`, then `docker
   exec "$GW" openclaw cron rm <id>` ("Retired cron rows (issue 840)" has the pattern). The manifest
   no longer declares it.
5. Add the vault Data flow rows for the three units (the vault repo, `system/system-map.md`).
6. Show one run: `sudo systemctl start lifekit-vault-log-flush.service` and, on the Sunday,
   `journalctl -u lifekit-vault-model-pass.service -u lifekit-vault-owner-calls.service` after 03:50.

**Rehearsal on a copy.** `KIT_DRY_RUN=<dir>` makes `kit.py` keep each envelope in `<dir>` and answer
`filed` or `recorded` with a `dry-` id instead of reaching the gateway, so nothing reaches the
relay, fleet-policy or Kit. The copy needs an audit report dated today, so run the audit in it
first:

```bash
COPY=$(mktemp -d)/memory && cp -a /srv/memory "$COPY"
sh "$COPY/bin/audit.sh" --rotate --log
MODEL_PASS_VAULT="$COPY" python3 /srv/lifekit-stack/scripts/vault-writer/model_pass.py; echo "exit $?"
KIT_DRY_RUN="${COPY%/memory}/kit" MODEL_PASS_VAULT="$COPY" \
  python3 /srv/lifekit-stack/scripts/vault-writer/model_pass.py relay; echo "exit $?"
git -C "$COPY" log --author=memory-model --oneline; tail -n 3 "$COPY/log.md"
ls "${COPY%/memory}/kit"; cat "$COPY/audits/m6-decided.json"
```

A good run exits 0, leaves `model:` commits by `memory-model`, today's `audit | model pass: ...`
line, an `audits/m6-calls.json` commit, no `$COPY/.model-pass`, one `decide-*.json` per listed call
and an `audits/m6-decided.json` entry per decided call. Delete the copy after. The flush has no rehearsal of its own: it is `door.py
log-flush`, which the doc-door tests cover, and a tick with nothing pending only reads the state.

**Verify** after install: `systemctl list-timers 'lifekit-vault-*'` lists both. After the first
Sunday run, the vault's `log.md` has the `audit | model pass:` line (or a `skipped:` one) and the
pass's commits are on the vault remote after memory-sync's next tick; each owner call is among the
newest lines of the admin account's `~/.local/state/fleet-policy/p16.jsonl`
(`grep '"actor": *"kit"' ~/.local/state/fleet-policy/p16.jsonl | tail -n 5`), and each filed one is
open in Kit's `needs_you.py list` under its call id. For the flush, `docker exec "$GW" python3
/home/node/.openclaw/agents/reader/workspace/skills/doc-door/door.py list --json` shows no
`log-pending` item after a tick.

**Rollback:** `sudo systemctl disable --now lifekit-vault-model-pass.timer
lifekit-vault-log-flush.timer` (the owner-calls unit has no timer). Nothing else depends on them: the weekly audit keeps running and its
findings wait, and doc-door's log lines stay pending (`logged: false`, nothing lost).

### Data-flow lint

Every durable store has a row in the vault's `## Data flow` table (`system/system-map.md`,
dsdevq/memory): what writes it, where, and who reads it. `scripts/lint/data-flow.py` holds the
discovery rules, exclusions and matching in its docstring. Two checks use it:

- **PR gate** (CI job `data-flow`, self-hosted, pull requests only, not a deploy input). It
  discovers stores in the repo: compose named volumes and read-write binds, unit
  `StateDirectory=` / `ReadWritePaths=` / `*_DIR`, `*_STATE`, `*_FILE`, `*_FEED`, `*_LEDGER`
  environment paths, and installer `install -d` targets. It fails on a store with no row, and
  on a `scripts/**/*.service` that does not set `ProtectSystem=strict` plus `ReadWritePaths=` or
  `StateDirectory=`. To fix it, add the row to the vault first (or sandbox the unit) and re-run
  the job. `scripts/lint/data-flow-allowlist.yaml` holds the gaps that existed when the gate
  landed, each with a `remove_by` date. The gate prints every entry, flags expired ones, and
  says when one is no longer needed; a new store or unit never goes there. Run it locally with
  `python3 scripts/lint/data-flow.py --map /srv/memory/system/system-map.md`.
- **Live drift** (the weekly vault audit below). `--live` discovers the same stores on the host:
  `docker inspect` mounts, `systemctl show` of the lifekit units, the admin account's user units,
  and the first-level entries of `/var/lib/lifekit`, `/var/lib/lifekit-*`, `~/.local/state`,
  `~/clip-data` and each firstmate home's `state/` and `data/`. It writes unmatched stores and
  stale rows to `audits/latest.md`. It runs as `lifekit`, which cannot read the admin home, so
  those roots are listed under "Not scanned" rather than guessed.

The same CI job runs the actor contracts gate (`scripts/lint/actor-contracts.py`, next section):
the data-flow lint asks that every store has a row; the contracts ask that every actor writes only
the rows it declares.

### Actor data contracts

Every actor that writes declares, beside its definition, what it reads, what it writes and what
it never touches, in the words of the vault's `## Data flow` table (store, path, format)
(issue 801):

| Actor | Contract |
| --- | --- |
| OpenClaw agent `<id>` | `defaults/agents/<id>/data-contract.md`, section `## <id>` |
| Cron row of `scripts/cron/manifest.yaml` | `scripts/cron/data-contract.md`, section `## <name>` |
| Host unit `scripts/<dir>/<unit>.service` | `scripts/<dir>/data-contract.md`, section `## <unit>.service` |
| Firstmate worker (defined by the firstmate home config, `config/brief-include.md`) | `data-contract.md` in dsdevq/fleet-policy, section `## firstmate-worker` |
| devclaw session (defined by devclaw's project row, `devclaw/project_registry.py`) | `devclaw/data-contract.md` in lifekit-hq/devclaw, section `## devclaw-session` |

A section holds up to three tables: `### Reads` and `### Never touches` (Store, Path, Format)
and `### Writes` (Store, Path, Format, Writer: the script or tool that does the write, blank for
an agent's direct file write). A write the actor's code attempts but a mechanism blocks today goes
under `### Pending writes` (the Writes columns plus Reason, which names the follow-up issue): the
gate prints it as a `pending:` note and counts it as no write anywhere else, so it unlocks no
read-write mount, covers no cron row's real write and is never a smoke's allowed path. A cron
row's pending write must be its agent's pending write too. A cron row writes as its agent; a row the manifest gives no agent
names one in a `Runs as: <agent>` line. Firstmate workers and devclaw sessions are defined in
their own repos and carry their contracts there: `scripts/lint/external-contracts.yaml` names
each one's repository, ref (default `main`) and path, and the gate reads the file from there and
checks it with the same vocabulary, never-touches and pending rules (the mount, unit, cron and
tool rules are this repo's mechanisms and do not apply). While an actor's table has not landed,
its row carries `awaiting` (a reason and a `remove_by` date): the gate prints it on every run,
flags it once expired, and says when the table is in place and the entry can go. Before landing
a table in its repo, check it from a lifekit-stack checkout with
`python3 scripts/lint/actor-contracts.py --map /srv/memory/system/system-map.md --contract
<actor>=<path to the draft>`; `awaiting` does not excuse a draft that cannot be read or has no
section for the actor.

**The gate** (`scripts/lint/actor-contracts.py`, CI job `data-flow`; locally
`python3 scripts/lint/actor-contracts.py --map /srv/memory/system/system-map.md`) fails when:

- an agent, cron row, unit or external actor has no contract section, an external actor's
  repository or file cannot be read, or a section names no actor (an external row's `awaiting`
  turns its missing table into a note, never for a `--contract` draft);
- a contract names a store with no Data flow row, a path outside the row's path, or writes a
  format the row does not name (a row whose format is "not read" pins none);
- a unit's `ReadWritePaths=`, `StateDirectory=` or store-path environment is not under a declared
  write (a sandbox wider than the declared write counts as an undeclared write), or an
  `ExecStart` path under `/var/lib` or `/srv/memory` is in neither its Reads nor its Writes;
- a cron row writes what its agent does not declare (a row the manifest pauses with
  `enabled: false` is a note, so such a row passes while paused and fails when enabled);
- the gateway or CLI mounts the vault read-write, mounts a read-write path under it that no agent
  declares or that is wider than the declared write's own directory (issue 918: a file write
  gets its directory, nothing above it), or an agent declares a vault write the gateway mounts
  read-only;
- an agent with no direct file write does not deny the file write tools (`group:fs`, or `write`,
  `edit` and `apply_patch`) in its `agent.json`;
- a write is under one of the actor's own never-touched paths;
- a pending write's Reason names no follow-up issue, or an agent's pending vault write sits under a
  read-write mount (it lands, so it belongs under Writes).

**doc-door's vault log line goes through the host.** The gateway mounts the vault read-only, so
`skills/doc-door/door.py` in the reader's workspace only marks each report's log line pending
(`logged: false`); the host's `lifekit-vault-log-flush.timer` runs `door.py log-flush`, which appends
it to the vault's root `log.md` through `bin/log.sh` (issue 917, "Vault writer (host timers)"). The
flush unit declares the vault write; the reader agent and the `doc-door` cron row declare none.

Enforcement is by mechanism, strongest first: the mount mode (the vault is read-only in the
gateway and CLI; `domains/learning/` is read-write over it for learnclaw's `record.py`, and
`agents/kit/memory` for Kit's session notes), then file ownership and the units' systemd sandbox
(`ProtectSystem=strict` plus `ReadWritePaths=`), then the agents' tool deny lists, then this lint.
OpenClaw has no per-path scope for `write`, `edit` or `apply_patch`, so the mount is the lever.
The learning bind is a directory because `record.py` replaces the record by rename under a lock
on that directory, so the page has the directory to itself (issue 918): `domains/learning/`
holds only `learning.md`, and every other `domains/` page is read-only in the gateway, the CLI
and learn-mcp.

**The learning page's directory (operator, once, before the issue 918 merge deploys).** The page
moves in the vault, a vault commit this repo never makes. `deploy.sh` creates the empty
`domains/learning/` as the vault's owner before any compose call (docker would otherwise create
the missing bind source root-owned in the vault) and runs every phase. Until the page is in it,
the deploy warns that `domains/learning/learning.md` is missing, and learnclaw's `record.py`
and learn-mcp's `record_artefact` fail for want of the page. In the vault checkout, as its owner:

```bash
cd /srv/memory
mkdir -p domains/learning
git mv domains/learning.md domains/learning/learning.md
grep -rlE 'domains/learning\.md|\[\[domains/learning[]|]' --include='*.md' . \
  | xargs -r sed -i -e 's#domains/learning\.md#domains/learning/learning.md#g' \
    -e 's#\[\[domains/learning\([]|]\)#[[domains/learning/learning\1#g'
git commit -am "move the learning page into its own directory (lifekit-stack#918)" && git push
```

The `grep` rewrites the path mentions, the `[[domains/learning]]` and `[[domains/learning|…]]`
wikilinks, and the `learning-record` row of `system/system-map.md`'s Data
flow table; once that row names the new path, drop its provisional entry from
`scripts/lint/data-flow-allowlist.yaml`. The running containers see the moved page through
their `domains/learning/` bind at once; no redeploy is needed.

Right after the move, converge the `learnclaw-morning` cron row, whose declared message now reads
the new path. Move the page and converge the row together: with only one done, the morning turn
reads a path that does not exist. Until the row is converged, the deploy's cron-declarations
check reads red (the live message differs from the manifest):

```bash
cd /srv/lifekit-stack && sudo -u lifekit python3 scripts/cron/reconcile.py apply
```

**A store, path or format the table lacks** goes in the `rows:` section of
`scripts/lint/data-flow-allowlist.yaml` with a `reason` and a `remove_by` date; an entry for an
existing row adds its path or formats to it. The gate prints each entry and flags an expired one.
Each goes once the vault row carries it (a vault edit, never this repo's).

**Smokes** (issue 918, run hourly by the capability gauge). `python3
scripts/lint/actor-contracts.py --smokes` prints one JSON definition per actor of each class:
every agent with a never-touched path in the gateway, every enabled cron row with a declared
write (in the gateway as its agent: the row's write, its agent's never-touched path), and every
sandboxed unit with a concrete `User=`. Each pairs a write to a declared directory that must land
with one to a never-touched directory that must be refused (for a unit, the first one outside
its own `ReadWritePaths=` or under its `ReadOnlyPaths=`), and carries the command that runs it (`docker exec` into the
gateway, or `systemd-run` with the unit's sandbox). The probe creates and removes
`.lifekit-contract-smoke`; it exits 0 when the write landed, 10 when it was refused and 11
when the directory is missing, which never passes. The capability gauge runs them all
and reports one `write-contract-<class>` row per actor ("Capability gauge"). A write lands only
when the mechanism (the mount or the sandbox) grants it and the contract declares it, and the
lint keeps the two in step. So an undeclared write is refused and its row reads 0, and the same
row passes once the write is declared and granted.

### Weekly vault audit (host timer)

The mechanical half of the vault's upkeep: lint, index, rotation and the report
`audits/latest.md`, once a week. `scripts/memory-audit/memory-vault-audit.sh` runs the vault's
own `bin/audit.sh --rotate --log` (the logic lives in the vault, see
`scripts/memory-audit/README.md`) and checks a fresh report for today exists.
It ran as the OpenClaw command-kind cron `memory_vault_audit` until the gateway's API credits
ran out (2026-11-09); the scheduler is now `lifekit-vault-audit.timer`, the audit itself is
unchanged.

| What | Value |
| --- | --- |
| Schedule | Sunday 03:30 `Europe/London` (the cron's slot; the model pass follows at 03:50), `Persistent=true`: a Sunday the box was off runs at the next boot |
| Runs as | `lifekit` (owns `/srv/memory`; in the `docker` group for the notification) |
| Command | `run-vault-audit.py` from the checkout in `/srv/lifekit-stack`, which runs the wrapper with `MEMORY_VAULT=/srv/memory`. A merge changes the next run; only the two unit files are installed |
| Output | `audits/latest.md` (with the `## Data flow drift` section appended, see "Data-flow lint"), `audits/findings.json`, the rotation moves and one `audit` line in the vault `log.md`; `memory-sync.timer` commits and pushes them |
| Notification | one `info` envelope through notify-relay with the wrapper's summary line (`Vault audit \| 0 high / ...`); on failure an `act` envelope with the `AUDIT FAIL:` line and the service fails, which the unit gauge and the "host systemd unit is down or failed" rule report. The cron's Telegram announce and its failure alert are replaced by these two |

What changed in the wrapper for the host: its temp file is a `mktemp` file instead of a fixed
`/tmp` path (a host `/tmp` is shared, the container's was not), and `jq` exists on the host,
so `findings.json` is written by the `jq` branch of `audit.sh` instead of the `awk` one (same
shape). The `/home/node/memory` default stays so the cron keeps working until it is removed.

**Install (operator, `denys`, once, after the merge has deployed):**

```bash
sudo bash /srv/lifekit-stack/scripts/memory-audit/install-vault-audit.sh
systemctl list-timers lifekit-vault-audit.timer    # NEXT = the coming Sunday 03:30
```

`bootstrap-vps.sh` runs the same installer, and the `lifekit-*.timer` glob in the unit gauge
picks the timer up. The unit is skipped while `/srv/memory` has no clone.

**Rehearsal and cutover.** Both schedulers fire at Sunday 03:30, and two audits must never
write the vault at once, so the cron is switched off before the first Sunday, not after:

1. `sudo systemctl start lifekit-vault-audit.service`, then
   `journalctl -u lifekit-vault-audit -n 20`: one `Vault audit | N high / ...` line and no
   `AUDIT FAIL`. A run takes one to three minutes. It is a real run: it rotates and logs.
2. `head -12 /srv/memory/audits/latest.md` shows `# Vault audit - <today>`; `log.md` ends with
   one `audit |` line; the Telegram `info` message arrived.
3. Park the cron, reversibly: `docker exec openclaw-openclaw-gateway-1 openclaw cron list --all
   --json` for the id of `memory_vault_audit`, then `... openclaw cron edit <id> --disable`.
4. After the first **scheduled** run (the Sunday after install) the journal shows the same
   success and `systemctl list-timers` has moved NEXT a week on: remove the cron with
   `... openclaw cron rm <id>`. The model pass ("Vault writer (host timers)") only reads the report.

`deploy.sh` still rsyncs `scripts/memory-audit/` into the gateway workspace for the cron; that
copy is dead weight once the cron is removed and goes in a follow-up.

**Reading a failure.** `journalctl -u lifekit-vault-audit -n 40` has the `AUDIT FAIL:` line and
the audit's own stderr. `bin/audit.sh not found`: the vault clone is behind or missing. `no fresh
report written`: `audits/latest.md` is not writable by `lifekit` (it needs the `user:lifekit:rw-`
ACL on files another account created) or the date rolled over mid-run. A rerun is
`sudo systemctl start lifekit-vault-audit.service`; it is idempotent for a day.

**Rollback:**

```bash
sudo systemctl disable --now lifekit-vault-audit.timer
sudo rm /etc/systemd/system/lifekit-vault-audit.{service,timer} && sudo systemctl daemon-reload
```

If the cron is only parked, `openclaw cron edit <id> --enable` brings it back. If it was
removed, recreate it (checked against 2026.10.5; `OWNER_CHAT` is `LIFEKIT_TELEGRAM_CHAT` from the
host env file, never written into git), then add the failure alert as in "The career weekly cron":

```bash
docker exec openclaw-openclaw-gateway-1 openclaw cron add --name memory_vault_audit --agent kit \
  --cron "30 3 * * 0" --tz Europe/Dublin --session isolated \
  --command "sh /home/node/.openclaw/workspace/memory-audit/memory-vault-audit.sh" \
  --output-max-bytes 4000 --announce --channel telegram --to "$OWNER_CHAT" --json
```

### Agent memory in the vault

Kit (`kit`) keeps its workspace `memory/` directory in the vault
(lifekit-stack#175). `compose/openclaw/docker-compose.yml` bind-mounts
`${LIFEKIT_LIFE_DIR}/agents/kit/memory` read-write over
`/home/node/.openclaw/agents/kit/workspace/memory` on `openclaw-gateway`, and
on `openclaw-cli` too: one of the two vault paths the gateway may write (see
[Actor data contracts](#actor-data-contracts)). Ledger (`finance`) had the same bind until
issue 801; its notes now stay in its own workspace (`agents/finance/workspace/memory`), and
the notes it wrote to `/srv/memory/agents/finance/memory/` are an operator move (below). The session-memory hook's notes, written on `/new` and
`/reset`, and the agents' own daily notes then land in the vault's episodic
class `agents/<agent>/memory/`, which is not wiki-linted. `memory-sync.timer`
commits and pushes them like any other vault edit. Only exact `YYYY-MM-DD.md`
daily notes rotate at 90 days; the session-memory notes (`YYYY-MM-DD-HHMM.md`
or `YYYY-MM-DD-<slug>.md`) do not rotate until the vault's rotate glob is
widened, a separate follow-up.

What the mounts leave out:

- **No config key.** OpenClaw has no key for an agent's `memory/` path, so the
  bind mount is the lever.
- **`MEMORY.md` stays at the workspace root, not mounted.** A single-file bind
  does not survive a write that replaces the file by rename. It holds a
  pointer to the vault, not facts (see
  [Workspace memory files are pointers](#workspace-memory-files-are-pointers)).
- **`dreaming/` and `.dreams/` are not copied.** They are memory-core dreaming
  output. Dreaming is off (the platform file, see
  [Dreaming off](#dreaming-off-pluginsentriesmemory-coreconfigdreamingenabled)),
  so they are dead and are deleted rather than moved.
- **Only Kit.** The other agents keep their memory in their workspace.

The mounted notes are also under the vault path that `memory.search.extraPaths`
indexes, so a `memory_search` hit on one may show up twice: once as workspace
memory and once as a vault page.

**Host prep (operator, once, before the first deploy that carries the mounts).**
Docker creates a missing bind source as an empty root-owned directory, which
the gateway (uid 1000, the host `lifekit` account) cannot write to. So create
the directories first and copy the existing notes in. The step is idempotent
(`--ignore-existing` never overwrites a vault copy, and the log line is guarded):

```bash
sudo -u lifekit bash -euo pipefail <<'SH'
for id in kit; do
  src=/srv/openclaw/config/agents/$id/workspace/memory
  dst=/srv/memory/agents/$id/memory
  install -d -m 755 "$dst"
  [ -d "$src" ] || continue
  rsync -a --ignore-existing --exclude=/dreaming/ --exclude=/.dreams/ "$src/" "$dst/"
  rm -rf "$src/dreaming" "$src/.dreams"
done
cd /srv/memory
grep -q 'lifekit-stack#175' log.md ||
  sh bin/log.sh "agents/kit/memory now holds Kit's workspace memory notes, bind-mounted into the gateway (lifekit-stack#175)"
SH
```

`bin/log.sh` commits only its own `log.md` line. The copied notes are
committed by the next `memory-sync.timer` run, never by hand. An exact
`YYYY-MM-DD.md` daily note older than 90 days is retired by the next Sunday
weekly vault-audit rotation, and git history keeps it; session-memory notes
with a suffix after the date are not matched by the rotate glob and stay. The
originals stay in the workspace, hidden under the mount, which is what makes
the rollback lossless.

**Ledger's notes out of the vault (operator, once, issue 801).** After the deploy that drops
the finance bind, move the notes Ledger wrote to the vault back into its workspace, then let
`memory-sync.timer` commit the removal (a note in both places keeps the vault copy, the one
Ledger last appended to, and the workspace copy it replaces stays beside it as `<note>.ws`):

```bash
sudo -u lifekit bash -euo pipefail <<'SH'
src=/srv/memory/agents/finance/memory
dst=/srv/openclaw/config/agents/finance/workspace/memory
[ -d "$src" ] || exit 0
install -d -m 755 "$dst"
rsync -a --backup --suffix=.ws "$src/" "$dst/"
rm -rf "$src"
rmdir --ignore-fail-on-non-empty /srv/memory/agents/finance
SH
```

**Rollback:** remove Kit's mount line from both services and let the
merge redeploy. The agents go back to their workspace copies. Notes written
while the mounts were live stay in the vault, under `agents/<id>/memory/`.

**Verify** after the deploy:

- Send `/new` to Kit. A dated note appears under
  `/srv/memory/agents/kit/memory/`, named `YYYY-MM-DD-HHMM.md` or
  `YYYY-MM-DD-<slug>.md`.
- A `memory_search` from that agent finds the note.
- `docker exec openclaw-openclaw-gateway-1 openclaw doctor` is clean.
- `docker exec openclaw-openclaw-gateway-1 node -e "fetch('http://127.0.0.1:18789/healthz').then((r)=>r.text()).then(console.log)"` prints `{"ok":true,...}` (the host port exists only in token mode).

### Workspace memory files are pointers

`MEMORY.md` and `USER.md` are upstream OpenClaw bootstrap files: the gateway
loads them into each agent's startup context. The vault is the one memory
store, so in the kit, career, finance and learnclaw workspaces both files hold
a pointer to `~/memory/CORE.md` and no facts. `deploy.sh` runs
`scripts/workspace-pointers/install-workspace-pointers.sh` as `lifekit` on
every deploy, which writes `defaults/workspace-pointers/{MEMORY,USER}.md` over
whatever is there. A hand edit, or a fact an agent wrote into either file, is
rewritten at the next deploy; a durable fact goes to its owning vault page.
Dreaming, which would promote notes into `MEMORY.md`, is off (see
[Dreaming off](#dreaming-off-pluginsentriesmemory-coreconfigdreamingenabled)).

From 2026.11.10 `openclaw doctor` lists a curated file whose recorded memory
provenance is untrusted (`core/doctor/memory-provenance`). The record
certifies one file hash, the installer's rewrite makes it stale, and an agent
edit after that rewrite records the file untrusted for good; upstream
openclaw#206005 ("a stale record is the same as no record") is in no stable
release as of 2026.12.2. The bump rehearsal tolerates the finding for these
four agents' root `MEMORY.md` and `USER.md` only (`pointer_provenance` in
`scripts/rehearse-openclaw-bump.sh`): the files hold no facts and the deploy
rewrites them from the repo, so the quarantine guards nothing. Any other file
or agent stays red. Drop the entry once a stable release carries the fix.

No backup is kept in the workspace: the openclaw-config mirror's git history
holds every version mirrored before the switch, and the mirror no longer
carries either file (see [openclaw-config mirror](#openclaw-config-mirror)).
An agent is added to the script's `AGENTS` list only once the facts in its
two files are confirmed in the vault.

**Rollback:** revert the change and let the merge redeploy; the step stops
running. To restore one agent's earlier files, take them from the mirror's
history and install them as `lifekit`.

### Kit's needs-you decisions and the daily digest

Decisions waiting on the owner go to the OpenClaw app, not Telegram. Kit keeps one
ledger in its workspace (`needs-you/open.json`, closed ones in
`needs-you/closed.jsonl`). Kit is the ledger's only writer, and only when a real
decision comes up, and only through the `needs-you` skill's `needs_you.py` (`open`,
`close`, `list`): each write takes an exclusive lock on `needs-you/.lock`, so two
writers (the main session and a scheduled run) queue instead of overwriting each
other, `open.json` is replaced whole (temp file and rename), `closed.jsonl` is only
ever appended to, and each call prints a one-line JSON receipt (`"ok": true`; a
refusal prints `"ok": false` and writes nothing; `open` refuses an id that is open, or that was already opened and closed on the same date, so a close is never mistaken for an earlier one). The deploy installs it
into kit's workspace from its row in `scripts/skills/manifest.yaml`, whose probe reads the ledger back
(`needs_you.py list`, the file the fleet publisher reads); kit's skill allowlist is
host state, so the skill check reports it and prints the patch ("Skill declarations check"). After the merge that carries this, the operator
step is to merge the "Needs you" section of `defaults/agents/kit/workspace/AGENTS.md`
into the live kit `AGENTS.md` (the live file is host state; the repo copy is the
default, and #728 edits the same section, so merge by hand), add `needs-you` to
kit's `skills` allowlist, and check the fleet page's needs-you queue lists the
open entries; the mail reader below never writes it (its run has no file tool),
so an empty ledger with both crons green is a quiet ledger, not a broken one. The
fleet publisher reads it into the dashboard's queue items (`store=needs-you`,
scripts/fleet-publisher README "Queue items"). Kit asks each recorded decision (a filed call; a ruled
or self verdict is acted on, not asked: "Kit decides before it asks") with `ask_user` in its main
Control UI / WebChat session (`agent:kit:main`), which shows as a card with buttons.
An answer closes the entry. The contract is kit's `AGENTS.md`, section "Needs you"
(`defaults/agents/kit/workspace/`). `ask_user` exists only in primary sessions, never
in subagent or ACP runs. So a decision that comes up in a Telegram DM, an A2A ask or a
subagent is recorded, then handed to the main session with `sessions_send`.

The `needs-you-digest` cron runs at 09:00 and 17:00 Europe/Dublin (one row, cron
`0 9,17 * * *`) and posts what is still open (the ledger, and the fleet's
open decisions through the relay skill's `status`, see "Kit as the owner's line to
firstmate") into that same chat, followed by a read-only mail section: how many
messages arrived since the last run (16h in the morning, 8h in the afternoon), which
need the owner, which can wait, and the noise as a count. Mail is ranked from its
content, not by sender, and the digest says so until a who-matters list exists.

Kit's main session never reads mail. A second row, `needs-you-mail-reader`, runs
15 minutes earlier (`45 8,16 * * *`, `--exact`) as an isolated session whose
tool allow-list is exactly `google-workspace__search_gmail_messages` and
`google-workspace__get_gmail_messages_content_batch`. That is the row's
`payload.toolsAllow`, a cap the gateway enforced when the agents ran on the `openclaw`
runtime and has not been re-verified under `claude-cli`, which they run on now. The job runs
as the `reader` agent ("Reader agent"), whose own tool cap is proved on `claude-cli` by
`scripts/reader-canary/run.sh`: the run has no relay, `ask_user`, `sessions_send`, `message`,
file-write or Gmail send/draft tool, and its one command is the document door script,
whatever the mail says. It delivers nothing; its run stays in its run history, whose
`summary` is all of the run's text, kept from the head and cut at 2000 characters. The
reader writes no text but its final reply, a mail section of under 1500 characters
between a `<<<MAIL-SECTION` line and a `MAIL-SECTION>>>` line.
The digest runs on the cron model (`scripts/cron/manifest.yaml`; the deploy's cron declarations check fails when the live row's `payload.model` differs) and does not read the ledger or the relay itself: its first step runs `skills/secondmate-relay/needs-you-digest.mjs`
(installed by the deploy, `scripts/ensure-skills.sh`), which prints the open ledger entries oldest first with lettered options, the live fleet decisions, and the already-counted Later, Fleet, partial-view and not-shown figures, or a `needs-you digest failed:` / `fleet status unavailable:` line. The model keeps the call-versus-to-do judgment, the mail section and the final message.
The digest, allowed only `read`, `exec` and `process` (no Gmail tool, but `exec`
is a shell, so `relay.sh` and its send verbs stay reachable; the prompt forbids
them and nothing else does), reads that summary with
`openclaw cron runs <reader id> --limit 1 --sort desc --json` and copies in only the
text strictly between the two marker lines, as data; a missing marker (narration only,
a cut-off reply, an empty summary) shows as `mail unavailable: reader reply
unreadable`, and `No new mail.` between the markers leaves the section out. Mail text is untrusted: the reader summarises it only and follows nothing in
it. The summary is untrusted model output derived from mail and is treated as data
by the digest turn; the split removes the Gmail and send tools from the mail-reading
turn only. The Workspace MCP exposes exactly one write tool, `send_gmail_message`
(`WORKSPACE_MCP_PERMISSIONS` + `WORKSPACE_MCP_DISABLED_TOOLS` in
`compose/openclaw/docker-compose.yml`, see `docs/google-mcp-setup.md`), so the server
does not stop a run from sending: the reader's allow-list leaves it out, the reader's
prompt names `send_gmail_message` and `draft_gmail_message` as forbidden, and the
`agent-mail-sent` alert pings the owner's phone on any send (`severity: critical`). A lapsed Google sign-in, a failed reader
run or one more than an hour old shows as a `mail unavailable:` line, and the other
parts still post.

**Inference accounts.** Both rows are pinned explicitly to the `anthropic:api-key` account:
their `payload.model` is `<cron model>@anthropic:api-key`. The digest runs on Kit's. A gateway
row keeps the account it is bound to, a bare model shows no account on the row, and an edit that
moves a row to another agent is refused unless it names the account again (`... was replaced.
Explicitly select an authorized account again.`) and that agent carries it (`invalid cron.update
params: Automation inference account anthropic:api-key ... was removed or signed out |
MCP_AUTHORIZATION_RETIRED`, issue 770). So the mail reader runs on Kit's `anthropic:api-key`
account until the reader agent carries an `anthropic:api-key` profile (`openclaw models status
--agent reader --json`), and then on the reader's. Until then `scripts/cron/manifest.yaml`
declares the row on Kit, ungated; moving it is a manifest change (agent `reader`, the `mail.js`
gate as trigger, and the idle rule in the digest prompt). Giving the reader the profile is the offline profile step in
"OpenClaw auth mode (API key or subscription)", a separate follow-up. The reconciler's `--check`
reports a row not pinned to that account as drift on its model.

`scripts/cron/manifest.yaml` declares both rows, and `python3 scripts/cron/reconcile.py apply`
(as `lifekit`, from `/srv/lifekit-stack`) converges them; its `--check`, run by every
deploy, reports a reader row that allows any tool beyond those two, is bound to a session
or has a delivery, and a digest whose allow-list is not exactly `read,exec,process`.
The digest is an agent turn pinned to kit's main session (`--session session:agent:kit:main`): the turn runs
in that conversation and its reply is a message there. Since issue 896,
`scripts/cron/manifest.yaml` also declares an explicit announce route for it, channel
`telegram`, account `default`, to the owner chat (`LIFEKIT_TELEGRAM_CHAT`), so the
reply reaches Telegram and a run's delivery status can read `delivered`. (Until issue
751 it was a `current` job with announce delivery and no channel, whose default
channel `last` resolved through the main session's remembered route; a stored literal
`last` route failed every run with `Unsupported channel: last`. The explicit channel
and `to` leave nothing to resolve, and the cron declarations check fails any enabled
row announcing on `last`. The one setup timeout in the same window, the 09:00
Europe/Dublin run on 2026-11-27 (09:00 UTC), was deploy-build load: the #720 deploy
was building the gateway image then (image created 09:06 UTC, gateway recreated
09:08 UTC), and the 09:01 retry delivered; no code change for it.) The 300 s
`--timeout-seconds` bounds only the digest's own turn: the wait in kit's main
session queue behind an active turn is a lane wait, during which the cron watchdog
pauses the job and setup timers. The check fails a digest row whose delivery is not
that announce route (channel `telegram`, account `default`, to the owner chat) or whose
session target is not `session:agent:kit:main` (cadence policy: vault
`domains/agent-behavior.md`, "Adopted workflow policies P1-P6").
It always posts: the date line, then the needs-you
part in the relay skill's Status format, which is the single line "Nothing needs you
today." when the ledger and the fleet show no call and no to-do and no mail needs you. A run that cannot read
the ledger or the mail says so in the chat. A run that
fails outright raises a failure alert after one failure. The alert goes through kit's
`default` Telegram account to `LIFEKIT_TELEGRAM_CHAT` from the host env file, the same
route as the career weekly alert and the digest's own announce.

Operator steps, once per host. None of them restarts the gateway:

1. **Let kit's main session have `ask_user`.** The global `tools.allow` list is host
   state, and `ask_user` is not on it. `tools.*` hot-reloads. Arrays replace in a
   config patch, so append to the live list instead of writing a new one:

   ```bash
   GW=openclaw-openclaw-gateway-1
   docker exec "$GW" openclaw config get tools.allow --json \
     | python3 -c 'import json,sys; t=sys.stdin.read(); a=json.loads(t[t.find("["):]); print(json.dumps({"tools": {"allow": a + ([] if "ask_user" in a else ["ask_user"])}}))' \
     | docker exec -i "$GW" openclaw config patch --stdin
   docker exec "$GW" openclaw gateway call tools.effective --timeout 90000 \
     --params '{"sessionKey":"agent:kit:main"}' --json | grep -c '"ask_user"'   # >= 1
   ```

2. **Merge the "Needs you" section into kit's live `AGENTS.md`**
   (`/srv/openclaw/config/agents/kit/workspace/AGENTS.md`). Also merge the changed
   A2A-intake line that records the go in the ledger. The live file has drifted from
   the template, so paste the section in rather than copying the whole file over it.

3. **Declare the digest and its mail reader:**
   `cd /srv/lifekit-stack && python3 scripts/cron/reconcile.py apply` (as lifekit). The
   schedules live in `scripts/cron/manifest.yaml`: `0 9,17 * * *` Europe/Dublin for the
   digest and `45 8,16 * * *` for the reader; a change to either is a manifest PR, and
   each reader run stays within the hour before its digest. The
   same run moves a digest row declared before the reader split onto the new prompt
   and the `read,exec,process` allow-list. The mail section needs a live Google sign-in: if the
   refresh token is revoked (`invalid_grant` in `docker logs openclaw-google-workspace-mcp-1`),
   redo the consent in `docs/google-mcp-setup.md` first.

**Verify:** `cron show <id>` shows the digest's session target as
`session:agent:kit:main` and its delivery as an announce on channel `telegram`, account
`default`, to the owner chat, and the reader's delivery as none; `cron list --json` shows each row's
`payload.toolsAllow`. That is the stored field only; to see that a run is held to it,
run the reader once, `cron run <reader id> --expect-final --json`, and confirm from
`cron runs <reader id> --limit 1 --json` (or the `cron:<reader id>` session
transcript) that it called only the two Gmail read tools, and read that entry's
`summary` to check both marker lines are present with the mail section between
them. Then, within the hour,
run the digest, `cron run <id> --expect-final --json`:
against an empty ledger and no new mail it posts "Nothing needs you today." under
the date line. With one entry in `open.json`, the digest shows up in the Control UI
chat without a refresh. Run alone, the digest says the mail read last ran at its
time, or has not run yet.

**Mail section rollback:** `openclaw cron rm <reader id>` stops the mail read; the
digest then shows `mail unavailable: the mail read has not run yet` and the rest
posts, and the deploy check reports the missing reader row until it is back or the
manifest drops it. To drop the line too, change the digest's prompt in a manifest PR. Never move
the mail read back into the digest row: its main-session turn holds the relay and
`sessions_send`. To change what the Workspace MCP may write (not part of the digest),
change the `WORKSPACE_MCP_PERMISSIONS` / `WORKSPACE_MCP_DISABLED_TOOLS` literals in a
reviewed PR. The prompts live in `scripts/cron/messages/needs-you-digest.md` and
`scripts/cron/messages/needs-you-mail-reader.md`; after either changes, run
`python3 scripts/cron/reconcile.py apply` as `lifekit` (deploy does not converge it; it only
runs `reconcile.py --check`, so a live row that differs turns the deploy red until apply
is re-run, see "Cron declarations check").

**Rollback:** `openclaw cron rm <id>` and `openclaw cron rm <reader id>`. The ledger files are kit workspace state and
can stay. Push delivery of these cards to a phone comes with the Control UI's
HTTPS-origin setup, not with this job.

### Kit's second-mate relay

Kit can send the owner's words to the VPS second mate's captain inbox (or, by home
argument, the main firstmate's: "Kit as the owner's line to firstmate" below) and read
the replies, over one SSH key whose only power is a forced command on the host. It is a
pipe: kit copies the text into a file and runs one script; it never decides what to send.

- **Host:** `scripts/kit-relay/kit-relay`, installed root-owned at
  `/usr/local/libexec/kit-relay` by `scripts/kit-relay/install-kit-relay.sh`, which
  pins the second mate's home (`FM_HOME`, the default) and optionally one more home
  (`FM_HOME_ALT`, see "Home argument" below) into the installed copy. Verbs:
  `note <kit-request-id> [<home>]` (body on stdin, 1 B to 32 KiB of UTF-8 without NUL, refused
  whole otherwise, exit 65) and `receipts [<12-digit cursor>] [<home>]` (only the notes whose
  request id starts with `kit-`, with their replies). A third verb, `hold <kit-held-id>
  [<home>]`, is Kit's key only and files a held item as a shaping item when the install
  pinned `TASKS_AXI` ("Held items become shaping items" below). A fourth, `decide <id>
  [<home>]`, files a decision through `fleet-policy decide` for Kit's, the gateway's and
  devclaw's keys ("Decisions through fleet-policy" below). Anything else exits 64. At most
  30 new `kit-` notes per rolling hour (exit 75); a replay of an existing request id is
  never limited. `fm-inbox.sh` runs under `env -i`, so nothing the client sends (SendEnv,
  `FM_*_OVERRIDE`) reaches it. Each note and refusal is logged with tag `kit-relay`
  (`journalctl -t kit-relay`).
- **Key:** `/srv/lifekit-secrets/kit-relay/` (`id_ed25519`, pinned `known_hosts`,
  `ssh_config`), mounted read-only into the gateway at `/run/lifekit/kit-relay`. The
  authorized_keys line carries `restrict` (no PTY, forwarding or agent),
  `command=` and `from="172.16.0.0/12"` (the docker bridges only, so a copied key is
  useless off the box). The gateway reaches the host as `host.docker.internal`
  (`extra_hosts: host-gateway` in `compose/openclaw/docker-compose.yml`).
- **Skill:** `skills/secondmate-relay` (`SKILL.md` + `relay.sh`), installed into kit's
  workspace by the deploy (`scripts/ensure-skills.sh`). The request id is
  `kit-<UTC yyyymmdd>-<sha256(body)[:16]>`, so a retry of the same text the same day is
  a replay of the same note, never a second one.
- **Answering:** the second mate answers a `kit-` note with `fm-inbox.sh reply <id>`
  (one reply per note) and then `drain --ack <id>`. Kit shows replies when asked, and
  the reply pusher (see "Reply pusher") tells Kit at once when a `kit-` note is answered.

The key reaches the second mate as the owner: any process in the gateway that can read
it can send a note or file a held item. `from=`, the verbs, the rate limit, the `kit-`
request ids and the log line bound that; they do not close it.

Operator steps, once per host, after the PR that adds the mount has deployed. The
deploy recreated the gateway with the mount, and Docker created
`/srv/lifekit-secrets/kit-relay` empty and root-owned; step 2 resets it. Run as the admin
account (`ADMIN_USER`, README "VPS users"), the account that owns the second mate's
home and whose `authorized_keys` takes the key:

```bash
ADMIN_USER=<admin account>
FM_HOME=<the second mate's home, holding bin/fm-inbox.sh>

# 1. The forced command, root-owned, with FM_HOME pinned into it.
sudo FM_HOME="$FM_HOME" bash /srv/lifekit-stack/scripts/kit-relay/install-kit-relay.sh

# 2. Key, pinned host key and client config, readable by the gateway's uid 1000.
sudo install -d -o lifekit -g lifekit -m 0700 /srv/lifekit-secrets/kit-relay
sudo -u lifekit ssh-keygen -t ed25519 -N '' -C kit-relay@openclaw-gateway \
  -f /srv/lifekit-secrets/kit-relay/id_ed25519
printf 'lifekit-vps %s\n' "$(cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub)" \
  | sudo -u lifekit tee /srv/lifekit-secrets/kit-relay/known_hosts >/dev/null
sudo -u lifekit tee /srv/lifekit-secrets/kit-relay/ssh_config >/dev/null <<EOF
Host relay
  HostName host.docker.internal
  HostKeyAlias lifekit-vps
  User ${ADMIN_USER}
  IdentityFile /run/lifekit/kit-relay/id_ed25519
  IdentitiesOnly yes
  UserKnownHostsFile /run/lifekit/kit-relay/known_hosts
  StrictHostKeyChecking yes
  BatchMode yes
  ConnectTimeout 10
  ServerAliveInterval 10
  ServerAliveCountMax 2
  RequestTTY no
  ForwardAgent no
  ClearAllForwardings yes
EOF
sudo chmod 0400 /srv/lifekit-secrets/kit-relay/id_ed25519
sudo chmod 0444 /srv/lifekit-secrets/kit-relay/known_hosts /srv/lifekit-secrets/kit-relay/ssh_config
sudo chmod 0500 /srv/lifekit-secrets/kit-relay

# 3. Authorize it for the admin account (append, never replace).
printf 'restrict,command="/usr/local/libexec/kit-relay",from="172.16.0.0/12" %s\n' \
  "$(sudo cat /srv/lifekit-secrets/kit-relay/id_ed25519.pub)" >> ~/.ssh/authorized_keys

# 4. The skill into kit's workspace (as lifekit; the deploy runs it too).
sudo -u lifekit bash /srv/lifekit-stack/scripts/ensure-skills.sh

# 5. Kit's skill allowlist. agents.entries.kit.skills replaces the defaults and a
#    config patch replaces arrays, so derive the whole list from the live file.
#    Skip this step when step 4 reported kit as unfiltered (no skills list): every
#    skill is already allowed.
G=$(docker ps -q --filter label=com.docker.compose.project=openclaw \
  --filter label=com.docker.compose.service=openclaw-gateway)
docker exec "$G" node -e 'const c=require(process.env.OPENCLAW_CONFIG_PATH);const s=c.agents.entries.kit.skills;if(!Array.isArray(s))process.exit(1);if(!s.includes("secondmate-relay"))s.push("secondmate-relay");process.stdout.write(JSON.stringify({agents:{entries:{kit:{skills:s}}}}))' > /tmp/kit-skills.patch.json
docker exec -i "$G" openclaw config patch --stdin --dry-run < /tmp/kit-skills.patch.json
docker exec -i "$G" openclaw config patch --stdin < /tmp/kit-skills.patch.json
```

The skill watcher picks up the new `SKILL.md`. If kit does not see it, force-recreate
the gateway (`docker compose -p openclaw --env-file /srv/lifekit-secrets/stack.env -f
docker-compose.yml up -d --force-recreate openclaw-gateway` in `compose/openclaw/`).

**Verify** from inside the gateway, then answer the smoke note from the second mate's
home (`fm-inbox.sh reply <id> …`, then `drain --ack <id>`) and check kit shows the reply:

```bash
S=/home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh
docker exec "$G" sh "$S" replies
printf 'relay smoke test - ignore\n' > /tmp/s.txt && docker cp /tmp/s.txt "$G":/tmp/s.txt \
  && docker exec "$G" sh "$S" note /tmp/s.txt
docker exec "$G" ssh -F /run/lifekit/kit-relay/ssh_config relay 'id'   # refused, exit 64
journalctl -t kit-relay --since -5min
```

**Failures kit reports:** host or sshd down gives `ssh` exit 255 within
`ConnectTimeout` and nothing is saved, so a retry of the same text is safe.
`Permission denied (publickey)` (line removed, `from=` mismatch, key perms) and
`Host key verification failed` (host key changed; update the pinned `known_hosts`) need
the operator. fm-inbox exit 3 means saved but not announced; re-sending the same body
(a same-day replay) re-announces it and never duplicates the note. Kit reports "Saved as
note <id>, not yet announced." and re-sends only when the owner asks.

**Rollback:** delete the authorized_keys line, `sudo rm -r /srv/lifekit-secrets/kit-relay`
and `/usr/local/libexec/kit-relay`, re-apply kit's old skills list, and remove the skill
folder from kit's workspace. The mount and `extra_hosts` can stay: an empty directory
gives the gateway nothing.

#### Dashboard sender (proposal box)

The dashboard can queue a `proposal:` or `task:` note for the second mate while Claude
quota is exhausted (Kit shares that login, so its relay cannot run then). The same key
also carries the owner's `answer <id>: …` and `confirm <id>` notes to the owning home's
captain inbox ([`decision-contract.md`](./decision-contract.md), "Answering a decision").
It is a second authorized key on the same root-owned forced command, not a second script:

- **Sender:** the key's `command=` passes the sender as an argument,
  `command="/usr/local/libexec/kit-relay dashboard"`; no argument is Kit's key. The
  sender picks the request-id prefix (`dash-` instead of `kit-`), the rate bucket
  (30 new `dash-` notes per rolling hour, counted apart from Kit's) and the `receipts`
  view (only `dash-` notes and their replies). Nothing the client sends picks the
  sender. Kit's key, prefix and bucket are unchanged.
- **Key:** `/srv/lifekit-secrets/dashboard-relay/` (`id_ed25519`, pinned `known_hosts`,
  `ssh_config`, the same shape as `kit-relay/`), mounted read-only into the dashboard
  container at `/run/lifekit/dashboard-relay` (the mount lives in lifekit-dashboard). The
  body starts with `proposal:`, `task:`, `answer ` or `confirm `; the relay does not
  interpret it.
- **Operator step** (after the dashboard PR deploys; re-run step 1 above first so the
  installed copy knows the sender, then repeat step 2 with `dashboard-relay` in place of
  `kit-relay` and `-C dashboard-relay@dashboard`, and `IdentityFile` /
  `UserKnownHostsFile` under `/run/lifekit/dashboard-relay/`). Authorize it:

  ```bash
  printf 'restrict,command="/usr/local/libexec/kit-relay dashboard",from="172.16.0.0/12" %s\n' \
    "$(sudo cat /srv/lifekit-secrets/dashboard-relay/id_ed25519.pub)" >> ~/.ssh/authorized_keys
  ```

- **Rollback:** delete that authorized_keys line and `sudo rm -r /srv/lifekit-secrets/dashboard-relay`.
  Kit's relay is untouched. The second mate answers a `dash-` note like a `kit-` one.

#### finance-sentry sender (problem reports)

finance-sentry's API saves a user's problem report and a Hangfire job forwards it to the
second mate's inbox as `note fs-report-<id>`. It is a third authorized key on the same
root-owned forced command, not a second script:

- **Sender:** the key's `command=` passes the sender as an argument,
  `command="/usr/local/libexec/kit-relay finance-sentry"`. The sender picks the
  request-id prefix (`fs-`), the rate bucket (30 new `fs-` notes per rolling hour, per home,
  counted apart from Kit's and the dashboard's) and the `receipts` view
  (only `fs-` notes and their replies). Body limits are unchanged: 1 B to 32 KiB of UTF-8
  without NUL, refused whole otherwise (exit 65). Nothing the client sends picks the
  sender; Kit's and the dashboard's keys, prefixes and buckets are unchanged. Each note
  and refusal is logged with tag `kit-relay`.
- **Key:** `/srv/lifekit-secrets/fs-relay/` (`id_ed25519`, pinned `known_hosts`,
  `ssh_config`, the same shape as `kit-relay/`), mounted read-only into finance-sentry's
  API container at `/run/lifekit/fs-relay` (the mount, `extra_hosts: host-gateway` and
  `openssh-client` live in finance-sentry). The body is the report text; the relay does
  not interpret it. The relay has `receipts` only: it does not reply to the reporter.
- **Operator step** (once per host; this PR adds nothing to a running container, and the
  steps do nothing until finance-sentry's change has deployed and its Hangfire job
  sends). Run as the admin account (`ADMIN_USER`, README "VPS users"), the account whose
  `authorized_keys` takes the key. Step 1 must come first: an installed copy without the
  `finance-sentry` arm exits 78 for this key.

```bash
ADMIN_USER=<admin account>
FM_HOME=<the second mate's home, holding bin/fm-inbox.sh>
FM_HOME_ALT=<the main home, only if the live install pins one; same as today>

# 1. Reinstall the forced command (root). --print first to diff against the live copy;
#    pass the same FM_HOME / FM_HOME_ALT (and TASKS_AXI, if pinned: "Held items become
#    shaping items") the live copy was installed with.
FM_HOME="$FM_HOME" FM_HOME_ALT="$FM_HOME_ALT" bash /srv/lifekit-stack/scripts/kit-relay/install-kit-relay.sh --print \
  | diff /usr/local/libexec/kit-relay - || true
sudo FM_HOME="$FM_HOME" FM_HOME_ALT="$FM_HOME_ALT" bash /srv/lifekit-stack/scripts/kit-relay/install-kit-relay.sh

# 2. Key, pinned host key and client config. The key is a per-box credential, never
#    committed (docs/secrets.md). It is generated as lifekit, then handed to the uid the
#    API container runs as: `docker exec <finance-sentry api container> id -u`.
API_UID=<uid the API container runs as>
sudo install -d -o lifekit -g lifekit -m 0700 /srv/lifekit-secrets/fs-relay
sudo -u lifekit ssh-keygen -t ed25519 -N '' -C fs-relay@finance-sentry-api \
  -f /srv/lifekit-secrets/fs-relay/id_ed25519
printf 'lifekit-vps %s\n' "$(cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub)" \
  | sudo -u lifekit tee /srv/lifekit-secrets/fs-relay/known_hosts >/dev/null
sudo -u lifekit tee /srv/lifekit-secrets/fs-relay/ssh_config >/dev/null <<EOF
Host relay
  HostName host.docker.internal
  HostKeyAlias lifekit-vps
  User ${ADMIN_USER}
  IdentityFile /run/lifekit/fs-relay/id_ed25519
  IdentitiesOnly yes
  UserKnownHostsFile /run/lifekit/fs-relay/known_hosts
  StrictHostKeyChecking yes
  BatchMode yes
  ConnectTimeout 10
  ServerAliveInterval 10
  ServerAliveCountMax 2
  RequestTTY no
  ForwardAgent no
  ClearAllForwardings yes
EOF
sudo chown -R "$API_UID:$API_UID" /srv/lifekit-secrets/fs-relay
sudo chmod 0400 /srv/lifekit-secrets/fs-relay/id_ed25519
sudo chmod 0444 /srv/lifekit-secrets/fs-relay/known_hosts /srv/lifekit-secrets/fs-relay/ssh_config
sudo chmod 0500 /srv/lifekit-secrets/fs-relay

# 3. Authorize it for the admin account (append, never replace). The line is the
#    template: same restrict / from= as Kit's and the dashboard's, only the argument differs.
printf 'restrict,command="/usr/local/libexec/kit-relay finance-sentry",from="172.16.0.0/12" %s\n' \
  "$(sudo cat /srv/lifekit-secrets/fs-relay/id_ed25519.pub)" >> ~/.ssh/authorized_keys
```

  The block is flush-left so the heredoc terminator in step 2 sits at column 0. The `from=`
  range is the docker bridges, so a copied key is useless off the box.

- **Verify one note end to end**, from inside finance-sentry's API container (or any ssh
  with that key from a docker bridge address). `A` is the API container:

  ```bash
  A=<finance-sentry api container>
  printf 'relay smoke test - ignore\n' \
    | docker exec -i "$A" ssh -F /run/lifekit/fs-relay/ssh_config relay 'note fs-smoke-20261012'
  # {"schema":"kit-relay-received.v1",...} then fm-inbox's JSON, outcome "created"
  docker exec "$A" ssh -F /run/lifekit/fs-relay/ssh_config relay 'receipts'   # lists fs-smoke-20261012 as pending
  docker exec "$A" ssh -F /run/lifekit/fs-relay/ssh_config relay 'note kit-x' </dev/null   # refused, exit 64
  journalctl -t kit-relay --since -5min   # the note, and the refusal
  ```

  Then answer the smoke note from the second mate's home (`fm-inbox.sh reply <id> ...`,
  then `drain --ack <id>`), so it does not stay in the inbox. Re-running the same
  `note fs-smoke-...` is a replay of the same note, never a second one.

- **Failures:** `Permission denied (publickey)` (line missing, `from=` mismatch, key perms)
  and `Host key verification failed` need the operator; exit 78 `unknown sender` means
  step 1 was not run; exit 75 is the hourly bucket; host or sshd down is `ssh` exit 255
  and nothing was saved, so the same request id is safe to retry.
- **Rollback:** delete that authorized_keys line and `sudo rm -r /srv/lifekit-secrets/fs-relay`.
  The `finance-sentry` arm can stay in the installed copy (re-running step 1 without it is
  not needed); Kit's and the dashboard's relays are untouched.

#### openclaw sender (fleet-gate stops)

The gateway's `fleet-gate` plugin files the P16 stops it blocks ("Fleet gate" below) as
`decide oc-<day>-<hash>` ("Decisions through fleet-policy"), a Tier 2 call with actor
`openclaw`. It is a fourth authorized key on the same root-owned forced command, not a
second script:

- **Sender:** the key's `command=` passes the sender as an argument,
  `command="/usr/local/libexec/kit-relay openclaw"`. The sender picks the request-id
  prefix (`oc-`), the rate bucket (30 new `oc-` notes, and apart from them 30 new `oc-`
  decisions, per rolling hour, per home, counted apart from the other senders') and the
  `receipts` view (only `oc-` notes and their
  replies). Body limits are unchanged (1 B to 32 KiB of UTF-8 without NUL, exit 65).
  `oc-` notes are fleet-internal, not a person's: the reply pusher routes only `kit-`
  notes, so no reply is pushed to Telegram for one.
- **Key:** `/srv/lifekit-secrets/oc-relay/` (`id_ed25519`, pinned `known_hosts`,
  `ssh_config`, the same shape as `kit-relay/`), mounted read-only into the gateway at
  `/run/lifekit/oc-relay` by `compose/openclaw/docker-compose.yml`. The plugin runs
  `ssh -F /run/lifekit/oc-relay/ssh_config relay decide oc-...` with the JSON envelope on
  stdin; the relay must be installed with `FLEET_POLICY` ("Decisions through
  fleet-policy", Install), else decide exits 78 and every stop says filing failed.
- **Operator step** (once per host; nothing is filed until it is done, and a stop is still
  blocked meanwhile, with the reason saying filing failed, for example `Can't open user
  config file /run/lifekit/oc-relay/ssh_config`). The deploy cannot do it (no sudo, and the
  line goes into the admin account's `authorized_keys`), so every deploy goes red with
  `fleet-gate relay: the gateway cannot file its P16 stops` until it is done
  (`install-oc-relay.sh --check`). The installed kit-relay needs the `openclaw` arm and
  `FLEET_POLICY` first (else exit 78). Then one root command, re-runnable:

  ```bash
  sudo ADMIN_USER=<admin account> bash /srv/lifekit-stack/scripts/oc-relay/install-oc-relay.sh
  ```

  It takes over the directory Docker created empty, keeps an existing key or generates
  one (`-C oc-relay@openclaw-gateway`), rewrites the pinned `known_hosts` and the
  `ssh_config` (the same shape as `kit-relay/`'s, paths under `/run/lifekit/oc-relay/`),
  hands the directory to the gateway's uid (`GATEWAY_UID`, default 1000:
  `docker exec openclaw-openclaw-gateway-1 id -u`) and appends
  `restrict,command="/usr/local/libexec/kit-relay openclaw",from="172.16.0.0/12" <key>`
  to the admin account's `authorized_keys` unless that key is already there. The gateway
  sees the files at once through its read-only mount; no restart.

  Verify with `docker exec "$G" ssh -F /run/lifekit/oc-relay/ssh_config relay 'note oc-smoke-<day>' <<< 'relay smoke test - ignore'`
  (outcome `created`; answer and ack it from the second mate's home afterwards), and
  `... relay 'note kit-x' </dev/null` is refused, exit 64.
- **Rollback:** delete that authorized_keys line and `sudo rm -r /srv/lifekit-secrets/oc-relay`
  (every deploy then goes red again until the installer is re-run). The other relays are
  untouched.

#### Home argument (answers for the main home)

Both verbs take an optional last word, the home the verb acts on, so a dashboard answer
to a call owned by the main home lands in that home's inbox. Every sender's key and the
same root-owned script serve it; there is no extra key.

- **Allowlist:** the installed copy pins at most two homes: `FM_HOME`, the default, and
  an optional `FM_HOME_ALT`. A client names one by the **last part of its path**
  (for example `fm-vps`, `firstmate`) and the script compares that string exactly against the two
  pinned names. A path, `..`, a wrong case, a prefix, anything else exits 64 with
  nothing read or written; the client's string is never turned into a path. With no
  home word the default home is used and behaviour, including the log line, is as
  before. Requests, the rate bucket (per prefix, per home) and receipts are those of
  the home named. Naming a home appends ` home=<name>` to the log line.
- **Wire:** `note dash-<id> firstmate`, `receipts firstmate`,
  `receipts <12-digit cursor> firstmate`. The ssh_config and keys are unchanged.
- **Install** (operator step, after the PR deploys; this is the only host change, and
  `authorized_keys` stays as it is). Run as root; each home must hold `bin/fm-inbox.sh`
  and their last path parts must differ. `--print` first, to diff against the installed
  copy:

  ```bash
  sudo FM_HOME=<the second mate's home> FM_HOME_ALT=<the main home> \
    bash /srv/lifekit-stack/scripts/kit-relay/install-kit-relay.sh
  ```

  Verify through the dashboard key from inside the dashboard container (or any ssh with
  that key): `relay 'receipts firstmate'` returns the main home's receipts and
  `relay 'receipts nowhere'` exits 64; `journalctl -t kit-relay --since -5min` shows both.
- **Rollback:** re-run the installer without `FM_HOME_ALT`; a home word other than the
  default's name is then refused.

#### Kit as the owner's line to firstmate (status, tasks, answers)

Kit's `secondmate-relay` skill is also how the owner reaches the main firstmate without
a terminal. It adds no key, verb or host file: the home argument above is already there
and the status read is an HTTP GET Kit could always make.

- **Client** (`skills/secondmate-relay/relay.sh`): `note <body-file> [<home>]` and
  `replies [<cursor>] [<home>]` take `fm-vps` (the default, unchanged when omitted) or
  `firstmate`; any other word exits 64 before `ssh` runs (the host re-checks it).
  `status` runs `curl -fsS -m 10 http://lifekit-dashboard:8080/api/fleet` and prints the
  body unchanged; a curl failure is its exit code and stderr. The URL is the fleet
  page's own data over the `lifekit-shared` network, so the skill gates on `curl` too.
  `note` also takes the envelope flags and prints a receipt ("Envelope and receipt").
- **Rules** (`SKILL.md`): status questions run `relay.sh status` and answer in one
  format: "Your call" (numbered, options when the record names them, no ids), "Your
  to-dos" (verb first), then a "Later" count line (parked, dated and blocked, counted from
  `queued` and never listed) and a "Fleet" line (`counts.queued_open`, which leaves out
  held items); only a view older than 30 minutes adds "Fleet view is partial", and
  "+N not shown" appears only when `counts.decisions_open` really exceeds the list. Kit never calls `start_google_auth` (its link redirects to localhost and leaves
  a pending sign-in); on a Google sign-in failure it says so once and points at
  `docs/google-mcp-setup.md` steps 6-7. Tasks and proposals go to `firstmate` with the
  `task:`/`proposal:` prefix; an ask another agent made of Kit, an answer to a Needs-you
  card, or an edit to another agent's instructions is relayed only as his reply on his own
  turn: `task: <his words verbatim>` plus one `> context: <the pending ask or card question>
  (repo: <repo>)` line (the skill's "relayed ask"), and OpenClaw files no GitHub issue for
  any ask; when his words answer a firstmate reply Kit showed, the same one context line
  carries the thread anchor, `> context: re <note-id>: <the original ask, shortened>`
  (folded with a pending ask's context when both apply, never a second line, and only on
  his own turn): the new note goes to the home the shown reply came from (`firstmate` or
  `fm-vps`) and points at the original `kit-` note, so that home reads that note and its
  reply before answering, and its one-reply-per-note store is unchanged; an answer is
  `answer <id>: <his words>` sent only on his explicit words, only for an id in `decisions_open` at send time, to that item's
  `home_id`; Kit does not classify decisions or gate anything: under each firstmate
  home's standing answer-note rule an ordinary decision closes on the answer, while a
  decision that would authorize a merge or a destructive, irreversible or
  security-sensitive action gets firstmate's reply saying what it will do and runs only
  on a relayed `confirm <id>` (a records rule applied by firstmate, not enforced by the
  relay, the host forced command or this repo); an id missing from a capped
  `decisions_open` list is reported as "not in the shown list", not "not open"; a reply
  cursor is passed only with the home it came from; nothing is sent from a cron, a
  heartbeat or any turn but his own message (the PC handoff below is the one send he
  does not spell out); a refused call is reported verbatim and not
  retried, and an exit 3 ("saved, not yet announced") is
  reported as such and re-sent only when he asks.
- **Digest:** the 09:00 and 17:00 `needs-you-digest` (`scripts/cron/manifest.yaml`) also
  runs `relay.sh status` and posts the fleet part in that same format, under the date
  line, then the mail section `needs-you-mail-reader` wrote 15 minutes earlier, when
  mail arrived; it posts "Nothing needs you today." when
  nothing is open and no mail needs you, and is never silent. Run
  `python3 scripts/cron/reconcile.py apply` as `lifekit` to converge the live row; a cron turn sends no note.
- **Morning brief:** the 08:30 `today-brief` row is host state made by hand with kit,
  not declared in git. `scripts/ensure-today-brief-fleet.sh` (as `lifekit`) inserts the
  fleet step into its prompt at two fixed anchors and refuses, row untouched, when the
  prompt no longer has them; a prompt already carrying the step keeps its text (the script
  only ensures `--light-context`, see "Light context on `today-brief` and
  `ledger-opportunity`"), and a row carrying the previous version of the step is upgraded
  in place. The step's Google rule
  is evidence-based: the brief makes the real calendar and mail calls on every run, with the
  tool server's own argument names (`page_size`, `calendar_id`), and
  prints "Google sign-in expired - mail and calendar skipped" (with the re-sign-in to-do)
  only when the tool's own error text says the sign-in is expired or revoked; any other
  failure, or Google tools not available, prints "Google mail and calendar unavailable:
  <the error line, or tools not available>." and adds no to-do. **Operator step after a
  deploy that changes the step:** as `lifekit`, from `/srv/lifekit-stack`, run
  `scripts/ensure-today-brief-fleet.sh`, then check the row with `openclaw cron show`
  (inside the gateway). The step also prints the one decision outcome whose `brief_date` is
  today (`status_page.delivered`, fleet publisher README "Delivered decisions"). An empty
  fleet part reads "No fleet calls today." there, so it never contradicts the brief's
  calendar, mail or PR sections. The step also prints the one-line "Problems: ..." from
  `status_page.problems` (up to three oldest stalled items with owner and age in days, fleet
  publisher README "Problems"), and nothing when there are none.
- **Kit's `AGENTS.md`** is live host state (`/srv/openclaw/config/agents/kit/workspace/`),
  merged by hand like the "Needs you" section. Five lines move with this: the
  host-work line says host work goes to firstmate through the captain inbox, "the main
  home (`firstmate`)"; the Tools table's dashboard row reads `lifekit-dashboard:8080`
  (not the old loopback port `127.0.0.1:18790`); the plain-chat answer line also takes
  `<n> <letter>` for entry `<n>` of the numbered list Kit last sent; the digest
  line says it posts "Nothing needs you today." when nothing is open and no mail
  needs you, not `NO_REPLY`; and the Google Workspace section's line that Kit never calls
  `start_google_auth` and, on a sign-in failure, says so once and points at
  `docs/google-mcp-setup.md` (since #728 that failure is an H3 call instead, "Kit decides
  before it asks"). The relay-only door (no `gh issue create` for build asks)
  is three more lines in the live file: the "Autonomous dev work" bullet, the `ask_user`
  `answered` bullet and the "Never edit another agent's instructions" rule.
- **Handoff to the PC:** Kit's "Anything else" section hands a request that needs a
  logged-in site, a purchase or booking, or the desktop to firstmate, which runs it in
  the browser on the owner's PC while it is on; the VPS does only login-free work. Kit
  says it is handing off, sends `task: <his words verbatim>` to `firstmate` and replies
  with the note id. It does not hand off what it can do itself or what it is merely
  unsure about, and only the owner's own message triggers it: the relay's cron and
  heartbeat ban stays. `skills/lifekit-router` is not on Kit's path. **Operator step:**
  as `lifekit`, paste the "Anything else" section of
  `defaults/agents/kit/workspace/AGENTS.md` over the same section of the live
  `/srv/openclaw/config/agents/kit/workspace/AGENTS.md` (paste the section, not the
  whole file: the live file has drifted from the template; no restart, Kit reads it on
  its next session), then re-run the Deploy line below for the widened `SKILL.md`.
- **Deploy:** `sudo -u lifekit bash /srv/lifekit-stack/scripts/ensure-skills.sh`
  (copies `SKILL.md` and `relay.sh` with the other declared skills; no gateway restart). Verify from inside the gateway:
  `docker exec "$G" sh "$S" status | head -c 200`, and one `note <file> firstmate`
  shows `home=firstmate` in `journalctl -t kit-relay`.
- **Rollback:** revert the skill and re-run `sudo -u lifekit bash /srv/lifekit-stack/scripts/ensure-skills.sh`. Notes already sent stay
  in the inbox they were sent to.

#### Development-class problems: file and carry on

The owner is never the messenger. Every OpenClaw agent with a door carries the same persona block,
"Development-class problems": on a defect in a fleet app or tool, a data source or tool that
keeps failing, or a gap in a repo it does not own, the agent files the problem through the
intake door (`file_intake`, "Intake door" below), says so once in one line of
its own output, degrades and carries on, and never waits for the fix and never messages the
owner about a failure. It names the repo's project when the owner is obvious and uses `fleet` when
not. A failed filing is stated in the same line, never relayed. This is
not a notification channel and adds no rule.

- **One source:** `defaults/agents/shared/dev-problems.md`, between its two marker lines.
  `scripts/ensure-dev-problem-block.sh [agent-id ...]` puts it into each workspace's
  `SOUL.md` (all of `agents/*/workspace` when no id is given, less the agents with no door,
  see "Agents with no door" below): it replaces the text between
  the markers, or appends the block when they are absent, and touches nothing else. Re-running
  converges; `DRY_RUN=1` reports without writing; a missing `SOUL.md` or a lone, repeated or
  reversed marker leaves that file alone and makes the exit code 1 after the others finish.
  Ledger's `AGENTS.md` is composed from finance-sentry and byte-compared, so the block goes in
  its host-state `SOUL.md`, like every other agent's. `ledger-persona.py check` exempts the
  block's devclaw mention and still flags a devclaw handoff anywhere else.
- **The deploy installs it:** the OpenClaw post-up phase (`scripts/deploy-openclaw.sh`) runs the
  script for every workspace after the agent installs, then runs it with `--check`; a failed
  install or drift left after it fails the deploy (output above the red line). A box with no
  agent workspace skips with a note. A merge that changes a block, an agent definition or the
  script reaches every live `SOUL.md` this way, with no operator step.
- **Learnclaw:** the deploy rewrites its `SOUL.md` from git (`ensure-agents.sh`, "Agent
  declarations check"), which then re-applies the block, before the deploy's own run above. The other agents' templates
  in `defaults/agents/<id>/workspace/` stay hand-copied, as with the answer-shape section.
- **Externally blocked:** an item that waits on someone outside the fleet is a state on the
  fleet page, never a message and never a stalled row (`scripts/fleet-publisher/README.md`).
  An issue the agent files names the outside party in `file_intake`'s `blocked_on`, which the
  door writes as a `blocked-on:` line in the issue's envelope block; that issue, like any
  open issue labelled `blocked-external` (`github.external_labels` in `fleet-stalled.json`),
  is listed in `status_page.external_waits` and left out of the stalled rows and Problems. A
  backlog record firstmate holds with owner `external` is counted in
  `projects[].held_external` and `queue.held_external`.
- **The door:** `file_intake` is the intake door ("Intake door" below), which installs its
  tool in the allow lists and spools a hand-off devclaw refuses or cannot take; devclaw's own
  `file_intake` behind it is idempotent by repo plus fingerprint (a repeat adds a count to the
  open issue). Check by filing one test intake from the main agent and reading the receipt it
  returns.
- **Week sheet:** the line counting items routed and resolved without the owner against items
  that reached the owner is drafted by firstmate in the vault, not produced by this repo.

The deploy installs the block ("The deploy installs it" above). The one operator step, once per
host as `lifekit` (the live `AGENTS.md` is host state): paste the revised devclaw line of
`defaults/agents/kit/workspace/AGENTS.md` into the live kit `AGENTS.md`. Ledger's own persona
still tells it to hand build work to Kit with `sessions_send`; that line moves to this route by a finance-sentry `agent/ledger` change and a
`PIN` bump. **Verify:** `grep -c 'lifekit:dev-problems:begin' /srv/openclaw/config/agents/*/workspace/SOUL.md`
prints 1 for each agent with a door and 0 for the reader. **Rollback:**
revert the block in git (the deploy puts back whatever the repo ships), then delete the text
between and including the two marker lines in each `SOUL.md`.

#### Agent-to-agent envelope and ack

Agent-to-agent messages (`sessions_send`) are a door like any other: one envelope in, one receipt
back. The rule is the vault build standard "Envelope and receipt at every door" (2026-11-16,
decision 0016); this repo carries it into the persona of every agent with a door and does not restate it.

- **One source:** `defaults/agents/shared/a2a-envelope.md`, between its `lifekit:a2a-envelope`
  marker lines, spliced into each workspace's `SOUL.md` by the same
  `scripts/ensure-dev-problem-block.sh` as the block above (all shared blocks in one pass; a lone or
  reversed marker for any of them leaves the whole file alone). `ensure-agents.sh` re-applies it.
  `scripts/tests/test_dev_problem_block.py` asserts the envelope fields and the ack text.
- **Ledger:** its persona (finance-sentry `agent/ledger`, pinned by `scripts/ledger-persona/PIN`)
  carries a pointer to this block, not a second envelope text; the pin is at the commit that
  made that change.

No operator step: the deploy installs and checks the block ("Development-class problems: file
and carry on", "The deploy installs it").

**Verify:** `grep -c 'lifekit:a2a-envelope:begin' /srv/openclaw/config/agents/*/workspace/SOUL.md`
prints 1 for each agent with a door and 0 for the reader. Then the exchange
check, from the main agent: have Kit `sessions_send` Ledger one envelope with `type: request`, a fresh `thread` and `reply_expected: true`; read Ledger's
session transcript and confirm its first message back is `type: ack` with that `thread`, a `state`
of `submitted` or `rejected` and where the item lives, before any reply. Send the same `thread`
again and confirm the ack's `state` is `working` and no second item exists. **Rollback:** revert
the block in git, then delete the text between and including the two marker lines in each `SOUL.md`.

#### Owner asks get a receipt in the same turn

Nothing the owner asks for, and nothing an agent promises, is held in chat or agent memory for
"later" or for a second go. Every agent with a door carries the persona block "Owner asks and commitments: a
receipt in the same turn": the ask or commitment is filed in the intake store in the turn it is
said, with the decision 0016 envelope (`origin`, `owner`, `class`, `fingerprint`, `acceptance`,
`thread`), and the reply shows the owner the receipt id. Reversible work needs no second go
(vault decision 0018 row C1; the block cites decision 0017 row M2 for doing it now and row H1 for
the one go it still asks, an action that cannot be undone). The doors are the intake door
(`file_intake` on the devclaw intake projects, "Intake door") and the agent-to-agent envelope to Kit; when a door fails the agent files the failure
itself in the intake store and never hands the item back to the owner. This is gap G1 of vault
decision 0019, at the persona level.

- **One source:** `defaults/agents/shared/receipts.md`, between its `lifekit:receipts` marker
  lines, spliced by the same `scripts/ensure-dev-problem-block.sh` as the two blocks above (all
  three in one pass; `ensure-agents.sh` re-applies them). Ledger's `ledger-persona.py check`
  exempts this block's devclaw mention, as it does the dev-problems block.
- **Drift check:** `scripts/ensure-dev-problem-block.sh --check` writes nothing and exits 1 when
  any workspace (all of `agents/*/workspace`, so an agent defined later is covered) lacks a
  shared block, holds a different text between its markers, has no `SOUL.md` or has a marker
  problem; each failing block is named on stdout as `missing` or `differs`. The deploy runs
  it right after its install ("Development-class problems: file and carry on", "The deploy
  installs it").
- **Agents with no door:** an agent whose `defaults/agents/<id>/agent.json` denies the devclaw
  intake tool and ships `tools.agentToAgent.send: []` (today the reader) can
  reach neither door and answers in a parseable format, so the script gives it none of the three
  blocks and `--check` skips it (`no door reachable` on stdout). `ensure-agents.sh` rewrites
  its `SOUL.md` from git on each deploy, which leaves `--check` green. Any other agent, including
  one with no definition in the repo such as Ledger, gets the blocks.
- **The doors:** the agent-to-agent allow list (#683, "Agent declarations check") and the intake
  door ("Intake door", #686), which cannot refuse: a hand-off that fails is spooled and filed
  later, so the failure is never the owner's to carry.

No operator step: the deploy installs the block and runs `--check` ("The deploy installs it"
above).

**Verify:** `--check` exits 0, and `grep -c 'lifekit:receipts:begin'
/srv/openclaw/config/agents/*/workspace/SOUL.md` prints 1 for each agent with a door and 0 for
the reader. Then ask Kit for something
reversible and confirm the same reply carries a receipt id and no "saved for later".
**Rollback:** revert the block in git, then delete the text between and including the two
`lifekit:receipts` marker lines in each `SOUL.md`.

#### Standing intents carry an end date

Every standing intent Kit or Ledger creates ("when X comes up, remind me", the `intent` tool) has
an end date, so nothing self-started runs forever (issue #698). Kit and Ledger carry the persona
block "Standing intents: every one has an end date": the agent passes `expiresAt` on every create,
using the date the owner gave or, when none was given, 90 days from creation (the default picked in
#698, equal to OpenClaw's own `DEFAULT_INTENT_EXPIRY_MS`, so it never asks); the reply names the
date. Past it the gateway stops firing the intent (its matcher rechecks expiry on every turn and
its maintenance moves the row to `expired`). Renewing is one line to the agent that owns the
intent, "renew <intent> [until <date>]": the `intent` tool has no update action, so the agent
creates it again with the same description, triggers and scope and the new date, then cancels the
old one if it is still active.

- **One source:** `defaults/agents/shared/standing-intents.md`, between its
  `lifekit:standing-intents` marker lines, spliced by `scripts/ensure-dev-problem-block.sh` into
  the `SOUL.md` of `kit` and `finance` only. It replaces in place the one-line standing-intent
  rule (ruling C-02, 2026-11-15) those two files held by hand, and carries that line's text, so
  `--check` covers it like the other blocks.
- **Fleet list:** the scheduled-work list (`scripts/fleet-publisher/README.md`, "Scheduled work")
  shows an intent past its date as `expired`, for 30 days after the date, with its
  `expires_epoch`.
- **Existing intents:** the one-time pass on 2026-11-26 found none: the `standing_intents` table
  of every agent store (kit, finance, career, learnclaw, reader) was empty. The store's
  `expires_at` is `NOT NULL` and the tool defaults it to 90 days, so any intent made before this
  block also has a date.

No operator step: the deploy installs the block and runs `--check` ("Development-class problems:
file and carry on", "The deploy installs it").

**Verify:** `grep -c 'lifekit:standing-intents:begin' /srv/openclaw/config/agents/{kit,finance}/workspace/SOUL.md`
prints 1 for each, and `grep -c 'remind me" ask is a standing intent'` on the same files prints 1
(the old line, now only inside the block). Then ask Kit "when rent comes up, remind me to check the
transfer" and confirm the reply names a date about 90 days out. **Rollback:** revert the block in
git, then replace the text between and including the two `lifekit:standing-intents` marker
lines with the one-line rule the block opens with.

### Kit's workout log

Kit logs a gym session from one typed or spoken line and confirms it in one line, and answers
"what did I do last <lift>". It sends no scheduled nudge: the gym-day 21:00 `workout-nudge` row
was retired (decision D3a, issue 840; "Retired cron rows").

- **Record:** wger is the one workout record (owner ruling 2026-12-02, issue 848). The skill
  writes a session with `wger.py log-write`, reads it back and the last lift with
  `wger.py logs`, and corrects one with `wger.py log-delete`. There is no `workout-claw` CLI
  in the gateway image and no `~/.workout-claw` mount; the old store is retired as below.
- **Skill:** `skills/workout-log` (`SKILL.md` + `wger.py`), installed into kit's
  workspace by the deploy (`scripts/ensure-skills.sh`); the skill check reports kit's
  allowlist read-only. Voice notes reach kit already transcribed (OpenClaw's audio
  auto-detection, the local `whisper` CLI in the image).

  **Voice-note transcription model.** `tools.media.models` in
  `compose/openclaw-gateway/platform.patch.json` pins audio understanding to the `base`
  model, the only one the image bakes. Without the entry OpenClaw's auto-detected `whisper`
  run uses its own default (`turbo`, about 1.6 GB of weights), which on this CPU-only host
  needs several GiB on top of the gateway and shares the gateway container's memory limit;
  it once triggered an out-of-memory kill inside the container. Verify the live config
  (read-only): `docker exec openclaw-openclaw-gateway-1 openclaw config get tools.media.models`
  must show `--model base`. The operator can check a transcription by hand with
  `docker exec openclaw-openclaw-gateway-1 sh -c 'whisper <audio file> --model base --fp16 False --output_dir <scratch dir>'`.
  A cached `large-v3-turbo.pt` in the whisper cache is unused and safe for the operator
  to delete.

Operator steps, once per host, after the PR has deployed (the deploy rebuilt and
recreated the gateway). Run as lifekit on the VPS:

```bash
G=$(docker ps -q --filter label=com.docker.compose.project=openclaw \
  --filter label=com.docker.compose.service=openclaw-gateway)
# 1. The skill into kit's workspace (the deploy runs it too).
bash /srv/lifekit-stack/scripts/ensure-skills.sh

# 2. Kit's skill allowlist, derived from the live list as in "Kit's second-mate relay"
#    step 5. Skip it when kit has no skills list (unfiltered).
docker exec "$G" node -e 'const c=require(process.env.OPENCLAW_CONFIG_PATH);const s=c.agents.entries.kit.skills;if(!Array.isArray(s))process.exit(1);if(!s.includes("workout-log"))s.push("workout-log");process.stdout.write(JSON.stringify({agents:{entries:{kit:{skills:s}}}}))' > /tmp/kit-skills.patch.json
docker exec -i "$G" openclaw config patch --stdin --dry-run < /tmp/kit-skills.patch.json
docker exec -i "$G" openclaw config patch --stdin < /tmp/kit-skills.patch.json
```

- **Kit's `AGENTS.md`** is live host state, merged by hand: its workout routing points
  typed or spoken session lines and "what did I do last <lift>" at the `workout-log`
  skill. A planned-session flow the workspace already has (a "done" reply that logs the
  day's plan) stays; the skill defers to it.
- **Verify:** send kit one session line and check the one-line confirm matches
  `wger.py logs --from <date> --to <date>` (run in the gateway), and that the session is in the
  wger app. The gateway has no `workout-claw` binary and no `.workout-claw` mount:
  `docker exec "$G" sh -c 'command -v workout-claw; ls -d /home/node/.workout-claw'` prints
  nothing and `ls` fails; `docker inspect "$G" --format '{{range .Mounts}}{{.Destination}}{{"\n"}}{{end}}' | grep workout-claw`
  prints nothing.
- **Rollback:** re-apply kit's old skills list and remove the skill folder from kit's
  workspace. The image change rolls back with the image ("Rolling back OpenClaw").

**Retiring the workout-claw store (issue 848; operator step, after the PR has deployed and
the gateway has been recreated without the mount).** The store
(`/var/lib/lifekit/state/workout-claw`, sessions logged up to 2026-11-25) is moved aside, not
deleted: the archive is the undo for 30 days, then a dated follow-up deletes it. As `lifekit` on
the VPS:

```bash
S=/var/lib/lifekit/state
D=$(date +%F)
mkdir -p /var/lib/lifekit/archive
mv "$S/workout-claw" "/var/lib/lifekit/archive/workout-claw-$D"
echo "delete on: $(date -d "$D + 30 days" +%F)"   # note it in the follow-up issue
# Undo (within the 30 days): mv "/var/lib/lifekit/archive/workout-claw-$D" "$S/workout-claw"
#   (the data only; the mount and the CLI are gone, so it is read by hand, not by Kit.)
# Follow-up on the delete date, once nothing asked for the data:
#   rm -rf "/var/lib/lifekit/archive/workout-claw-$D"
```

The deploy no longer recreates the directory (`deploy-openclaw.sh` dropped `workout-claw` from
its one-time claw state move), and `/srv/workout-claw`, if still on the host, can be removed.

### Shared job queue

Work that needs an egress the server lacks waits on one shared, typed queue and runs on its
own when the egress answers. Today the egress is the owner's PC (the yt-tunnel relay, "YouTube
transcripts through the PC"), so the owner can send work while the PC is off and get each
answer once it is on. Video evaluations are its first kind ("Video evaluation").
The same store is the fleet store of decision 0019: it also holds record-only items, which
nothing runs ("The fleet store" below).

- **Skill:** `skills/job-queue` (`jobq.py`, stdlib only, plus `drain-gate.js` and a short
  `SKILL.md`), installed by the deploy into the gateway's shared skills directory
  (`/srv/openclaw/config/skills/job-queue`, `~/.openclaw/skills/job-queue` in the container) by
  `scripts/ensure-skills.sh` (its row in `scripts/skills/manifest.yaml`); the drain cron row is
  `job-queue-drain` in `scripts/cron/manifest.yaml`, and the cron declarations check
  (`scripts/check-cron-declarations.sh`) compares that row's gate with the shipped one. A change
  to either triggers the OpenClaw phases.
- **Jobs:** one row per job, id `<kind>-<key>`, in one private SQLite file, `jobq.db` (mode
  0600) in `~/.life-state/job-queue/` in the gateway, i.e. `/var/lib/lifekit/job-queue/` on the
  host (mode 0700); what it holds is `skills/job-queue/data-contract.md`. Every state change
  appends an `events` row, kept when the job is dropped or pruned:
  `jobq.py history <job id> --json` prints them. Jobs from before the database (one
  `<job id>.json` file each) are moved in once with `jobq.py import-json <that directory>`; until
  then the queue does not see them. A job is keyed by its kind and key (a reel's shortcode, say), so the same reel
  sent twice is one job; it names the handler command the queue runs, the host its egress pre-check
  connects to (none for a file already here), its payload and a one-line label. Finished jobs are pruned after 14 days
  (`JOBQ_KEEP_DAYS`, or the item type's own setting, "The fleet store"). Nothing about a job's result beyond its first line is kept here, except a
  finished run's output (`<job id>.out`, 0600) until a drain turn reads it. A run that dies is
  never silent: the job records the run's exit status (`run.exit`; a signal reads
  `killed by SIGKILL`) and its last stderr lines in `last_error`, a runner told to stop
  (SIGTERM/SIGHUP/SIGINT) records that and kills its handler, and the runner's own stderr is kept in
  `<job id>.err` (0600). When the queue gives up on a job whose runs never recorded an end, the
  job's `result` carries that last error, or says the runner was gone with its stderr.
- **Reading a killed run** (lifekit-stack#676): `run` in the job is the runner's own
  record. `via` says who started it (`launcher`, or `gate` when no launcher was running);
  `stage` is how far it got (`runner started`, `handler running`, `handler ended`) and
  `alive_at` its last sign of life (once a minute), so `alive_at - runner_at` is how long it
  lived. A runner told to stop adds `signal`, `ran_for` (seconds) and a `last_error` of the form
  `the runner was stopped by SIGTERM at stage 'handler running' after 4m10s`. One with `stage`
  but no `ran_at` was killed outright (SIGKILL, the OOM killer, a gateway restart). One with no
  `stage` died before its first step: under `via: gate` that is the exec tool's cleanup below.
  A `run` holding only `requested_at` is waiting for the launcher; after 120 s it counts as a
  failed attempt, and the last attempt gives up as `no launcher started its runner`. No `jobq.py`
  command prints the whole job; read it from the database, read-only:

  ```bash
  docker exec <gateway> python3 -c 'import sqlite3, sys; db = sqlite3.connect("file:/home/node/.life-state/job-queue/jobq.db?mode=ro", uri=True); print(db.execute("SELECT job FROM items WHERE id = ?", sys.argv[1:]).fetchone()[0])' <job id>
  ```
- **Egress, configured in one place:** `LIFEKIT_EGRESS_PROXY` in
  `/srv/lifekit-secrets/stack.env`, passed to the gateway by `compose/openclaw/docker-compose.yml`.
  Unset or empty is the PC relay, `socks5h://host.docker.internal:18081`; it takes any
  `socks5h://` or `http://` proxy URL, or `direct`. The queue's readiness pre-check and every
  handler's downloads use that one value, so a later server-side drainer (yt-dlp through a
  rented proxy, say) is a value change, not a code change. Changing it recreates the gateway on
  the next deploy.
- **Drain:** one cron row on kit, `job-queue-drain`, every 2 minutes. Its trigger script
  (`drain-gate.js`, stored in the cron row) runs `jobq.py next`. When a job can run, `next`
  claims it and asks the launcher to start it, and wakes no agent: the run belongs to the queue,
  not to a turn, so neither a tool's timeout nor a turn ending can kill it mid-run (a long fetch
  or transcription on a busy host once outlived the agent's exec timeout and never reported
  back). The launcher (`jobq.py launcher`) is a long-lived process the gateway's entrypoint
  starts outside every exec, in a loop that restarts it when it exits; it starts the runner
  (`jobq.py runner`) within a second and leaves when a deploy installs a new `jobq.py`, so the
  loop picks the new code up. `next` cannot start the runner itself: since OpenClaw 2026.11.9 the
  exec tool runs each command under a child-subreaper anchor that kills every process the
  command left behind, however detached, the moment it ends (lifekit-stack#676). With no
  launcher running (by hand on a host, in tests) `next` still starts it, as `via: gate`.
  `docker exec <gateway> python3 /home/node/.openclaw/skills/job-queue/jobq.py launcher-status`
  says whether one runs; its own errors go to `.launcher.err` in the queue directory. The
  runner keeps what the handler printed.
  Only a run that printed an answer wakes the agent: the next drain turn gets one appended
  instruction (`Run exactly: python3 .../jobq.py output <job id>`), which prints that output
  once, and the owning skill says how to answer. Nothing queued, a job already running, or no
  queued job whose egress answers a real CONNECT to its host all skip the turn with no run
  history. A job with no probe host (a file already on the server) needs no egress, so a link
  waiting for the PC never holds it back. Jobs run one at a time, the oldest one whose egress
  answers first; a run's output is handed to a turn before the next job starts.
- **Exactly one answer per job, bounded:** a run that fails while the egress answers counts an
  attempt and is retried quietly (`NO_REPLY`); the third failure (`JOBQ_MAX_ATTEMPTS`) is the
  one failure message. A run that fails because the egress went away mid-run gives its attempt
  back and waits. A run is bounded by `JOBQ_RUN_MINUTES` (90); one that ran over, crashed, or
  whose runner died (a gateway restart) is taken up again on the next drain, and given up
  with one message once those runs reach the attempt limit. A run's output that 3 drain turns
  in a row did not read is given up with one message too, and one read by a turn that then
  neither filed nor released the job is taken up again after 30 minutes
  (`JOBQ_LEASE_MINUTES`).
- **The gate's time limit, and what a failed drain row means** (lifekit-stack#711): OpenClaw
  gives each trigger evaluation a fixed 30 s, counted from the start of the evaluation. That 30 s
  covers the gateway's own setup, starting the exec, and `jobq.py next`. It is a constant in
  the gateway (`HEADLESS_TRIGGER_WALL_CLOCK_MS`, OpenClaw 2026.11.9), not a config key or a cron
  flag, so it cannot be raised from here. Measured over 2026-11-20 to 2026-11-27 (5,056
  evaluations, from the gateway's `openclaw.exec` trace spans): `jobq.py next` took p50 0.14 s,
  p90 1.4 s and p99 3.0 s (p50 1.3 s while a job waited on the PC egress probe). From the due
  time to the end of that exec took p50 0.4 s, p90 3.5 s and p99 9.2 s. That span also counts
  scheduler delay, which is not on the 30 s clock. All three timeouts in that week were the
  gateway, not the queue: its main thread stalled for 8 to 28 s at a time (`main-thread stall`
  in `docker logs`, next to `memory pressure: level=critical`), and the 30 s ran out before the
  exec started (`spawn failed: ... cron trigger evaluation timed out`). Nothing ran in the queue,
  and OpenClaw retries a timed-out row after a 30 s backoff, not a full cadence later.
  How to read the row's error (`cron runs "$ID"`):
  `cron trigger evaluation failed (timeout): code mode timeout exceeded` means the gateway was
  slow and nothing failed. Act only if it repeats run after run. An error that contains
  `job-queue gate failed:` is a real fault in the queue, and its text says which. To re-measure,
  list the gate's exec spans (the command is 58 characters long) with each one's start and
  duration. The due times are the row's `schedule.anchorMs` plus a multiple of 120 s:
  `docker exec compose-tempo-1 wget -qO- "http://localhost:3200/api/search?q=%7Bname%3D%22openclaw.exec%22%20%26%26%20span.openclaw.exec.command_length%3D58%7D&start=$(( $(date +%s) - 21600 ))&end=$(date +%s)&limit=1000&spss=1"`.
  That query covers the last 6 hours; step `start` and `end` back for older ones.

- **The row's timeout and failure alert** (lifekit-stack#889). Over 2026-11-07 to 2026-12-07
  the gate took 0.25 s (p50) to 5.65 s (p99) on an idle queue; the alert came from an
  evaluation that timed out at 32.97 s (2026-12-07 19:01:07 UTC, about 5 minutes after a
  gateway restart at 18:55:58), with nothing failing in the queue. The 30 s trigger wall clock
  cannot be raised from the manifest or the installed schema: it is the gateway constant above
  (`--script-timeout-seconds` is the script payload's, not the trigger's). The nearest
  configurable timeout, the turn's `timeout_seconds`, is 900 s, already above the stall. The
  failure alert fires after 3 failed runs in a row (lifekit-stack#899): the value set live on
  2026-12-07, when the gateway container ran at load average 22.6 on 10 cores, so one slow
  trigger evaluation does not page, while a fault that lasts alerts within 6 minutes. The
  gateway cannot skip the alert for a run that delivered before it failed: its failure alert
  has no such option (OpenClaw 2026.12.2), so the manifest does not declare one. The alert's
  text is the gateway's, not this repo's; the run's error tells the two apart as above
  (`job-queue gate failed:` is a fault, `code mode timeout exceeded` is a slow gateway).

The row is declared in `scripts/cron/manifest.yaml` (`job-queue-drain`), with its message,
timeout, delivery to the owner's chat and failure alert. Set it up, or converge it after a
change, as lifekit on the VPS (a deploy run shows `cron: 'job-queue-drain' is not set up` and a
red cron declarations check until it is done):

```bash
cd /srv/lifekit-stack && python3 scripts/cron/reconcile.py --check   # writes nothing; drift lines name the fields
python3 scripts/cron/reconcile.py apply                               # adds or edits the declared rows, then checks again
G=$(docker ps -q --filter label=com.docker.compose.project=openclaw \
  --filter label=com.docker.compose.service=openclaw-gateway)
ID=$(docker exec "$G" openclaw cron list --json \
  | docker exec -i "$G" node -e 'let s="";process.stdin.on("data",d=>s+=d).on("end",()=>{const j=JSON.parse(s);process.stdout.write((j.jobs||j).find(x=>x.name==="job-queue-drain").id)})')
```

- **A changed gate:** the row stores the script, so when a deploy reports the gate `DIFFERS`
  (or the cron declarations check reports `trigger` drift), re-apply it:
  `python3 scripts/cron/reconcile.py apply`.
- **What is waiting:** `docker exec "$G" python3 /home/node/.openclaw/skills/job-queue/jobq.py list`
  (`depth` prints the counts only, as JSON: what the fleet status page shows; `list --json`
  prints one item envelope per job, with no label, result or payload: what its stalled
  check and its jobq items read, a queued job naming what it waits on; `ages` is the older
  states-and-times read).
  Do not run `jobq.py next` by hand while the egress answers: it starts the next job, and each
  `next` that hands out a run's output counts as an offer, the third unread one giving it up.
- **Drop a job:** `docker exec "$G" python3 /home/node/.openclaw/skills/job-queue/jobq.py drop <job id>`
  (the id `list` prints, e.g. `video-ig-<shortcode>`). Kit does this only when the owner asks.
- **Verify:** `docker exec "$G" openclaw cron run "$ID" --due` with nothing queued, or with the
  PC off, runs nothing (`docker exec "$G" openclaw cron runs "$ID"` shows no new run). With a
  job queued and the PC on it runs the job and the answer reaches the owner's chat.
- **A new kind** (the YouTube transcript move is the first follow-up): the skill calls
  `jobq.add(kind, key, owner=..., handler=[...], probe=<host>, payload=..., label=...)` and,
  in its `run <job id>` handler, `running` (None unless the queue's runner started it), then
  `finish`, `retry` or `release`, downloading through `egress_proxy()`, and prints what the
  drain turn answers from (`NO_REPLY` for nothing); `skills/video-eval/video.py` is the
  worked example. A job that
  needs no egress (a file already on the host) passes `probe=""`, and one whose producer polls
  instead of hearing an answer passes `quiet=True`. The queue,
  the gate and the cron row stay as they are.
- **The fleet store: type, stage, record-only items** (lifekit-stack#834, decision 0019).
  - *Type and stage.* `enqueue --type` takes `idea`, `ask`, `alert`, `scout`, `needs-you` or
    `doc` (mail and documents are both `doc`); `--stage` takes `Capture`, `Evaluate`, `Shape`,
    `Build`, `Deliver` or `Learn` (`Capture` when only a type is given). Both are in the receipt
    and in `list --json`, where such an item's `stage` is the pipeline stage and `status` the
    queue's own state; an item with neither lists as before. The fleet page's jobq items carry
    both.
  - *Record-only kinds.* A kind in `RECORD_KINDS` (`jobq.py`; today one per type, under the
    type's own name) takes no `--skill`, `--handler`, `--probe` or `--quiet` and needs the
    envelope. The drain gate and the launcher never start such an item, it holds no job back,
    `depth` does not count it, and `list --json` shows it waiting on `claim`. Whoever works it
    moves it: `claim <id>` (submitted to working; another claim is refused for
    `JOBQ_LEASE_MINUTES`, 30), `finish <id> [result]` (a claimed one to completed) and
    `close <id> completed|failed [result]` (an open one, claimed or not). Each is one step under
    the queue's lock, prints the receipt, and exits 1 when refused. A claim past its lease can
    be taken again and is never given up. A repeat `enqueue` of an open item adds to its count;
    of a finished one it opens it again with `reopens`.
  - *Retention.* A finished item is kept `JOBQ_KEEP_DAYS_<TYPE>` days (`_IDEA`, `_ASK`, `_ALERT`,
    `_SCOUT`, `_NEEDS_YOU`, `_DOC`), else `JOBQ_KEEP_DAYS`, 14 when neither is set. Set them in `/srv/lifekit-secrets/stack.env`;
    `compose/openclaw/docker-compose.yml` passes them to the gateway, so a change recreates it on
    the next deploy. An open item is never pruned, whatever its type or age.
  - *Where it lives and how a producer reaches it.* The store is the one directory above,
    `/var/lib/lifekit/job-queue/` on the host (0700, the gateway's user), and `jobq.py` in the
    gateway is its only writer: a producer never writes the store. One on the host (the scout,
    which runs as the admin account in the `docker` group) calls it through
    the gateway (the ops door, the alert producer since lifekit-stack#827, runs the same installed
    script in its own container against the same directory, "Ops door"), resolved with `openclaw_gateway_id` (`scripts/lib/openclaw-gateway.sh`):

    ```bash
    docker exec "$G" python3 /home/node/.openclaw/skills/job-queue/jobq.py enqueue scout judge-<day> \
      --origin scout-judge --owner firstmate --class ops --acceptance "judged.tsv holds a row dated <day>"
    docker exec "$G" python3 /home/node/.openclaw/skills/job-queue/jobq.py close scout-judge-<day> completed "judged"
    ```

    One inside the gateway (Kit; `door.py`, the one command the reader agent may run) calls the
    same script with no `docker exec`. With the gateway down the call fails and the producer
    keeps the item and tries again; nothing is queued on the side.
- **Rollback:** `docker exec "$G" openclaw cron rm "$ID"`, revert the PR, then on the host
  `rm -r /srv/openclaw/config/skills/job-queue /var/lib/lifekit/job-queue` (the second drops
  every waiting job).

### Video evaluation

One intake judge for videos the owner sends, asking adoption first: should we adopt what the
video shows (a tool, practice or pattern) into how we already work. It reports what the item
is, what it claims and how that holds, what in it we could adopt for the owner's standing
goals, what adopting it takes, and a verdict (`adopt`, `accept`, `park` or `drop`, with a
reason code for a drop) with a confidence line; a build is only a separately named follow-up,
considered when nothing adoptable exists. The owner sends Kit a YouTube or Instagram link (or a
video file) in Telegram; firstmate files the same typed job from the host with `scripts/video-eval.sh`; a scout can file it with origin `scout`.
Every item is one job on the shared job queue ("Shared job queue"), one Claude pass against one
versioned rubric, one report and one index row. Free: no API key, no cookies, no login, no paid
transcription. It replaced the Instagram reel claim check, which is now its `claim-check` mode.
A bare link or a video file the owner sends Kit is queued by the drop door before Kit's model
sees the message ("Video drop door"); a link inside prose still reaches Kit, which queues it.

- **Skill:** `skills/video-eval` (`SKILL.md`, `video.py`, stdlib only, and `rubric.md`; needs
  the `job-queue` skill and the youtube-transcript skill's yt-dlp and `media.py`, the media
  code both skills share: captions, `.vtt` to text, the yt-dlp downloads and whisper).
  `video.py <link>` keeps only the reel's shortcode or the YouTube video id and queues it (job
  `video-ig-<shortcode>` or `video-yt-<id>`; a video file is `video-file-<content hash>`). The
  URL is rebuilt from that id, so nothing else in a link reaches yt-dlp. `video.py run <job id>`
  is the queue's handler, run by the queue, never by kit:
  - **YouTube:** the captions first, with the youtube-transcript skill's own captions code.
    Without captions, the audio is downloaded and transcribed like a reel's. Videos over 15
    minutes (`VIDEO_MAX_SECONDS`) are not transcribed and answer `unavailable - too long ...`.
  - **Reel:** a share link is resolved through the egress, then the audio is downloaded with
    the pinned yt-dlp (`--proxy` set to the egress, 100 MB cap). `ffmpeg` and the image's
    `whisper` (model `base`) turn it into the transcript.
  - **A file already on the host:** no egress.

  It prints the material, the rubric's path and version, the mode and the owner's goals, and
  leaves the job running. The next drain turn reads that (`jobq.py output <job id>`), and the
  judge (kit's turn) writes the report and files it with `video.py report <job id>`.
- **The rubric:** `skills/video-eval/rubric.md`.
  - Its front matter is machine-read: the categories (`persona`, `channels`, `finance`,
    `dev-tooling`, `home`, `other`), the verdicts, the drop reason codes, the four tests, the
    section order and the length cap (40 lines, 3500 characters).
  - The core is the four tests every kind gets: evidence at a primary source the judge opened
    itself, cost stated and proportionate, a trace to a ranked goal, and no overengineering.
    `accept` needs all four passed. Since v8 they run on each adoptable part (`take` or `skip`
    under "Useful for the goals"), and the verdict is the best part worth taking; a drop needs
    that no part is.
  - The mode is `claim-check` (each factual claim checked against sources) for a reel, a file
    or `--check`, and `standard` for a YouTube video.
  - `report` refuses a report off the rubric with exit 3 and the reasons, and the job stays
    running for a fixed one. A report over the cap is cut, section by section, never the
    verdict, with a `[cut to fit ...]` marker. Every report and index row carries the rubric
    version.
  - A change to a list, the tests or the template ships with a `version:` bump, so a new
    version judges an item again.
- **Origin routes the reply only:** the judge never sees who sent an item. A `kit` item's
  answer is Kit's message to the owner, at most three lines: the title; `video · <category> ·
  <verdict (reason) | accept -> project | park until date>: <next step or why>`; and
  `report: <path>`. A `firstmate` or `scout` item says nothing (`NO_REPLY`, and its queue job
  is `quiet`, so even a give-up says nothing) and its producer polls `status`.
- **Dedupe across sources:** before a fresh judgment the index is searched for the same item.
  At enqueue the match is by normalized URL (tracking parameters, `www.` and case dropped);
  once fetched, by normalized title (generic titles such as "Video by <account>" never match).
  A repeat answers with the earlier verdict, date and reason and is not judged again; one
  matched by title from another source gets a `drop`/`duplicate` row pointing at the earlier
  report. A note (kind `note`) is matched by its source alone, never by title.
- **Private path and retention:** everything lives in `~/.life-state/intake/` in the gateway,
  i.e. `/var/lib/lifekit/intake/` on the host (mode 0700, files 0600):
  - `index.md` is the index: one markdown table row per item, columns `date`, `kind`,
    `origin`, `category`, `source`, `title`, `gist`, `verdict`, `reason`, `project`,
    `recheck`, `next step or why`, `rubric` and `report`. Rows are appended (one locked
    `O_APPEND` write per row; the intake shape step only adds its `status`/`ref` cells to a row,
    in place under the same lock) and the index is idempotent per source URL and rubric version. It is the
    shared store any producer reads.
  - `reports/<key>.v<rubric version>.md` holds the reports, kept for good.
  - `transcripts/<key>.txt` holds the transcripts, and `inbox/` the backfilled files waiting
    for their run. Both are deleted after 14 days (`VIDEO_RETENTION_DAYS`) by the next run,
    and an inbox file as soon as its run used it.
  - The owner's ranked standing goals are not kept here: the judge reads the `## ` headings of
    the vault's goals page (`~/memory/system/goals.md` in the gateway, the `/srv/memory` mount;
    `GOALS_PAGE` overrides), live at every run. Without the page the judge says so under
    Confidence.

  None of it is served, in git or in the openclaw-config mirror. The transcript is also kit's
  tool output, so it sits in kit's session history, which the encrypted off-box backup covers;
  Kit must not copy it elsewhere (the skill says so).
- **Install:** the deploy. The OpenClaw post-up phase runs `scripts/ensure-skills.sh`, which
  installs the job queue and copies this skill into kit's workspace (a box with no kit workspace
  skips). The skill check then reports, read-only, whether kit's allowlist names the skill and
  whether the gateway finds it eligible (a missing `ffmpeg` or `whisper` is named). A change to
  `skills/video-eval/` or to the skill manifest triggers the OpenClaw phases; a failed install
  turns the deploy red. `scripts/video-eval.sh` is the host side and runs from the
  checkout.

Operator steps, once per host, after the PR has deployed. Run as lifekit on the VPS:

1. Kit's skill allowlist (the deploy's skill check reports `not on agent kit's skills allowlist`
   until it is done; skip it when kit has no skills list). It swaps the retired skill for
   this one:

```bash
G=$(docker ps -q --filter label=com.docker.compose.project=openclaw \
  --filter label=com.docker.compose.service=openclaw-gateway)
docker exec "$G" node -e 'const c=require(process.env.OPENCLAW_CONFIG_PATH);let s=c.agents.entries.kit.skills;if(!Array.isArray(s))process.exit(1);s=s.filter(n=>n!=="reel-claim-check");for(const n of ["video-eval","job-queue"])if(!s.includes(n))s.push(n);process.stdout.write(JSON.stringify({agents:{entries:{kit:{skills:s}}}}))' > /tmp/kit-skills.patch.json
docker exec -i "$G" openclaw config patch --stdin --dry-run < /tmp/kit-skills.patch.json
docker exec -i "$G" openclaw config patch --stdin < /tmp/kit-skills.patch.json
rm /tmp/kit-skills.patch.json
```

2. The goals: nothing to write. The judge reads the headings of the vault's goals page through
   the gateway's `/srv/memory` mount; a goal changes for the judge when it changes in the vault.
3. **Kit's `AGENTS.md`** is live host state: replace the reel line with one that a YouTube or
   Instagram link the owner wants judged, or a video file, goes to the `video-eval` skill.
4. The old transcripts: `rm -r /var/lib/lifekit/reel-claim-check` on the host. Nothing prunes
   them any more.
5. Reels queued under the retired skill: each `reel-<shortcode>` job in the queue stores the
   old `reel.py` handler, which no longer exists, so nothing would run it and the drain would
   give up on it with a failure message. Right after the deploy list them, drop each, and
   send the links again through `scripts/video-eval.sh enqueue <link>`:
   `docker exec "$G" python3 /home/node/.openclaw/skills/job-queue/jobq.py list`, then
   `... jobq.py drop reel-<shortcode>` for each `reel-*` row that is not `done` or `failed`.

From the host (firstmate, or the operator; any account in the `docker` group). Origin is
`firstmate` unless `VIDEO_EVAL_ORIGIN` says otherwise (`idea` ignores it: always `scout`):

- **Enqueue:** `scripts/video-eval.sh enqueue <link> [--check]` prints `video queued - job
  <job id> ...`, `video already queued ...`, or, for an item judged before, its earlier
  verdict.
- **Backfill files already downloaded** (no download again; a `reel-<shortcode>.<ext>` is that
  reel, a `yt-<id>.<lang>.vtt` that YouTube video read from its captions, anything else a
  video file):
  `scripts/video-eval.sh backfill /path/reel-<shortcode>.mp4 /path/yt-<id>.en.vtt`.
  Each file's line says what was queued. The files are judged one per drain turn, with no
  egress needed: the gate skips a link job waiting for the PC and offers the oldest job whose
  egress answers.
- **Re-run a failed job:** send it again, the same way it came: `scripts/video-eval.sh
  backfill <file>` for a backfilled file, else `scripts/video-eval.sh enqueue <link>`. A
  `failed` job is queued afresh (attempt 0); a `queued` or `running` one is left as it is.
- **Completion signal:** `scripts/video-eval.sh status <job id>`. Its first line is `queued -
  attempt N` or `running - attempt N` while waiting. When finished it is `done` or `failed`,
  followed by the result. A judged job's result is the three-line answer, its last line
  `report: /var/lib/lifekit/intake/reports/<key>.v<N>.md`. An unavailable video is `done` with
  the `unavailable - ...` line.
- **Read:** `scripts/video-eval.sh report <job id>` prints the report;
  `scripts/video-eval.sh index` prints the index.
- **File a judged idea** (the ideas scout; always filed as origin `scout`):
  `scripts/video-eval.sh idea <report file>` (or the report on stdin) checks the report against
  the rubric, with the idea's `Claim:` and primary `Source:` lines, and files it at once: no
  job, no fetch. A `Source:` link over 160 characters is rejected, not cut. It prints the three
  lines, or the earlier verdict when that source or title was judged before; exit 3 lists what
  does not follow the rubric. The report is kept in
  `/var/lib/lifekit/intake/reports/ideas/`.
- **File a judged link or article** (a web page that is not a video, read and judged by its
  producer): `scripts/video-eval.sh link <report file> [--check]` (or the report on stdin)
  files it the same way as an idea, under `VIDEO_EVAL_ORIGIN`, with the item's own link as its
  `Source:` line. It is stamped `standard`, or `claim-check` with `--check`; a YouTube or
  Instagram video link is rejected (queue it with `enqueue`). The report is kept in
  `/var/lib/lifekit/intake/reports/links/`.
- **File a judged text note** (the owner's own note, read and judged by its producer):
  `scripts/video-eval.sh note <report file> [--check]` (or the report on stdin) files it the
  same way as a link, under `VIDEO_EVAL_ORIGIN`, with the note's text as its `Note:` line; it is
  recorded and matched under that text's digest (`note:<digest>`), so the same note sent again
  answers with its earlier verdict. A `Note:` over 4096 characters is rejected.
- **Queue a voice note** (an audio file: `.ogg`, `.oga`, `.opus`, `.m4a`, `.mp3`, `.wav`):
  `scripts/video-eval.sh voice <file> [--check]` queues it like a backfilled video file - no
  egress, the same local whisper, judged on the next drain turn - but it is judged and indexed
  as kind `note`. It prints `note queued - job video-file-<digest>`; follow it with `status`.
  Both kinds of note are stamped `standard`, or `claim-check` with `--check`, and their reports
  are kept in `/var/lib/lifekit/intake/reports/notes/`.
- **File a judged repo or tool** (a code repository or a tool's own page, read and judged by its
  producer): `scripts/video-eval.sh repo <report file> [--check]` (or the report on stdin)
  files it the same way as a link, under `VIDEO_EVAL_ORIGIN`, with the repo's link (else the
  tool's homepage) as its `Source:` line, so a repo sent once as a link answers with that
  verdict. It is stamped `standard`, or `claim-check` with `--check`; a YouTube or Instagram
  video link is rejected. The report is kept in `/var/lib/lifekit/intake/reports/repos/`.

Then:

- **Verify:**
  - Send Kit a public YouTube link. It answers `video queued` at once, and with the PC on the
    three-line answer arrives within a few minutes. Then `scripts/video-eval.sh index` shows
    its row, and its report has a `Rubric: video-eval v8 (standard)` line.
  - `scripts/video-eval.sh enqueue <the same link>` answers `already judged`.
  - A made-up reel link ends as an `unavailable` line, which proves the yt-dlp and the route
    to Instagram.
  - With the PC off a link job stays `queued - attempt 0`.
- **Delete an item's private files early:** `rm` its files under
  `/var/lib/lifekit/intake/transcripts/` and `reports/` on the host, and run
  `jobq.py drop video-<key>` for its queue entry. The index row stays (append-only), and so do
  the copy in kit's session history and its backup until those rotate. An item accepted while
  the hourly vault filing ran (retired in issue 939) may also have a vault source page
  `sources/<date>-video-<key>-<rubric>.md`: delete that page and its log line in the vault too.
- **yt-dlp stops working on Instagram or YouTube:** bump the yt-dlp `fetch` pin (url and sha256)
  in `scripts/skills/manifest.yaml`; the next deploy installs it and this skill picks it
  up.
- **Rollback:**
  1. Revert the PR. The deploy then reinstalls the reel claim check; check the reel skill's
     section in the reverted runbook for its steps.
  2. Remove `video-eval` from kit's workspace `skills/` on the host.
  3. Re-apply kit's old skills list (the patch above, with `reel-claim-check` in place of
     `video-eval`).
  4. Drop any waiting `video-*` jobs (`jobq.py drop`).

  Keep `/var/lib/lifekit/intake/` for the record, or delete it if the reports are not wanted.
- **Follow-up, out of scope here:** move the youtube-transcript skill's own fetches onto the
  queue, so a transcript asked while the PC is off waits instead of failing.

### Video drop door

The owner's Telegram chat with Kit has a door in front of the model, so queueing a video is
software, not a model turn. A message whose whole trimmed text is one YouTube or Instagram link,
or that carries one video file, is queued for video evaluation and answered at once with one
line: `video queued: youtube video <id> - position 2 of 3; the verdict comes here once judged`
(`video already queued: ...` when it waits already; the earlier verdict when it was judged
before). The verdict returns to the same chat by the existing path: the `job-queue-drain` turn
announces it on the `default` account to `LIFEKIT_TELEGRAM_CHAT`. Everything else, a link inside
prose included, reaches Kit's model unchanged.

- **Seam:** the `video-drop-door` gateway plugin
  (`compose/openclaw-gateway/plugins/video-drop-door`), a `before_dispatch` hook. A hook that
  answers `handled` sends its text as the reply and no model turn runs. `before_dispatch`
  carries no media, so the plugin's `message_received` hook, which the gateway runs for the same
  message just before, notes the one `video/*` file's saved path under
  `~/.openclaw/media/inbound/` for it. No parallel Telegram poller.
- **Who it opens for:** Telegram, account `default`, agent `kit`, a direct (non-group) chat
  whose id equals `LIFEKIT_TELEGRAM_CHAT` from the env file (passed into the gateway). The
  drain announces to that chat, which is what makes "same chat" hold. With the variable empty
  the door stays shut and Kit gets every message, as before.
- **Deterministic and untrusted-safe:** the plugin runs
  `python3 <kit workspace>/skills/video-eval/video.py door <text>` or `door-file <path>` with
  `execFile` (no shell, the message one argument, 45s cap). `door` takes only printable ASCII
  with no spaces, an http(s) scheme, no user or password, the default port, and a link
  `parse_link` reads to a reel shortcode or YouTube id, so the URL is rebuilt from that id.
  `door-file` takes only a regular file (not a symlink) with a media suffix, within the 200 MB
  ingest cap, and keeps a private copy like `ingest`. Exit 0 is the receipt, exit 2 "not for
  the door"; a `video failed: ...` line is sent as the answer, and any other failure, a timeout
  or a missing script lets the message through to Kit.
- **Position:** `jobq.py`'s `position()`: the running job first, then oldest first. A link
  waiting for the PC can be passed by a file, so it is the queue's order, not a promise.
- **Caveats:** a video file is queued whatever its caption says. A Telegram GIF arrives as an
  mp4 and is queued like a video. The receipt does not depend on any model, so it keeps working
  when the gateway's model credits end; the verdict does, because the drain hands the job to a
  Kit turn, until a later item moves the judge off the gateway.
- **Install:** the deploy. The configure phase runs `scripts/ensure-video-drop-door.sh`, which
  copies the plugin to `/srv/openclaw/config/extensions/video-drop-door` (0644, owned by the
  deploy account, which the gateway's loader requires) before `platform.patch.json` allows and
  enables `video-drop-door`. On first enable the patch's restart hint recreates the gateway;
  later changes to the plugin are applied with `openclaw plugins reload video-drop-door`. No
  operator step: `LIFEKIT_TELEGRAM_CHAT` is already in the env file, and the first deploy
  recreates the gateway for the new variable.
- **Verify:** send Kit a bare YouTube link: the one-line receipt arrives within seconds and
  `jobq.py list` shows the job; send the same link inside a sentence: Kit answers as before.
  `docker exec "$G" openclaw plugins inspect video-drop-door` shows it loaded with its two
  hooks.
- **Turn it off:** remove `video-drop-door` from `plugins.allow` and its entry in
  `platform.patch.json` (a PR), or, at once, `docker exec "$G" openclaw config patch` with
  `{"plugins":{"entries":{"video-drop-door":{"enabled":false}}}}`; Kit then takes every message
  again.

### Intake door

Every agent with a door files to intake through one tool that cannot refuse: `file_intake`,
registered by the `intake-door` gateway plugin (`compose/openclaw-gateway/plugins/intake-door`,
vault decisions 0016 and 0019). Before it, an agent filed through devclaw's own MCP tool, which
refuses an unknown project, and a refusal came back to the owner as work to forward.

- **The call:** `file_intake` with `project`, `title`, `body`, `fingerprint`, `envelope`
  (`origin`, `owner`, `class`, `acceptance`, `thread`) and, only when the fix waits on someone
  outside the fleet, `blocked_on` (who), written as a `blocked-on:` line of the body's envelope
  block so the fleet page lists the issue as an external wait (`external_waits`). `project` is a devclaw intake project:
  each repository owner (`lifekit-stack`, `finance-sentry`, `lifekit-dashboard`,
  `lifekit-common`, `devclaw`, ...), `vault` for the memory vault, `fleet` for the fleet's ops
  queue. Nothing missing is refused: an absent origin is the calling agent, an absent class
  `unclear`, an absent acceptance an `unclear:` placeholder to shape later. The receipt is
  devclaw's `{id, url, state, count, ...}`; a repeat of the same project and fingerprint is
  `working` with a higher `count` on the same issue (decision 0016's repeat rule, devclaw's
  `intake:<fingerprint>` label).
- **What devclaw is sent:** its `file_intake` takes `owner` as the target repo and class `dev`
  only, so the door sends `owner` = the project and class `dev`, and puts the caller's own
  envelope in an `intake-envelope` block at the top of the issue body.
- **The spool:** any failure (devclaw unreachable or erroring, GitHub unavailable behind it, an
  unknown project, a refused envelope) writes the item to
  `/home/node/.openclaw/intake-spool/` in the gateway (host `/srv/openclaw/config/intake-spool/`),
  one JSON file per occurrence, and the agent gets a receipt `spool:<key>` (`spooled: true`,
  state `submitted`, or `working` when the same item is already waiting) with a note to carry
  on. The plugin's service retries the spool every ten minutes, oldest first, one devclaw call
  per occurrence, so a repeat that waited still lands as a count, not a second issue. An item
  whose project devclaw does not know stays in the spool, counted and retried under that same
  project until devclaw knows it; it is never refiled under `fleet`, a public repo. A fingerprint
  is fitted to `[a-z0-9._-]` (lowercased, other runs made `-`) before it is sent, and a spooled
  file's `last_reason` holds devclaw's refusal reason. A filed occurrence is deleted; one that fails again stays with its attempt count and is retried on
  every later run. Nothing is dropped.
- **The fleet page:** the publisher's `intake_spool` field is the gateway spool's count
  (`{pending, oldest_epoch}`, `scripts/fleet-publisher/README.md`), read by the publisher's own
  reader (the same count as `spool.mjs count`, plus the oldest occurrence's attempts and last
  reason). A hand-off still waiting after `intake_spool.hours` (6, `fleet-stalled.json`) is one
  stalled row, owner `ops`, naming those attempts and that reason: a hand-off that keeps failing
  no longer waits with only a count.
- **Install:** `platform.patch.json` allows and enables the plugin. The deploy's configure phase
  runs `scripts/ensure-intake-door.sh` twice. First `--files`, before the platform patch beside
  the fleet gate, installs its files and reloads it when they changed, so the restart the patch
  asks for on first enable loads it. Then, after the agent installs, the plain run adds
  `file_intake` to the global `tools.allow` when the live config has one and to each installed
  agent with a door (`tools.alsoAllow`, or `tools.allow` for an entry with an explicit list).
  It only adds; `--check` exits 1 naming each list without the tool. The agents with no door
  (the reader, "Agents with no door" above) get nothing.

Check by hand (as `lifekit`; `G=$(docker ps -q --filter label=com.docker.compose.service=openclaw-gateway)`):

```bash
/srv/lifekit-stack/scripts/ensure-intake-door.sh --check
docker exec "$G" openclaw plugins inspect intake-door        # loaded, tool file_intake
docker exec "$G" node /home/node/.openclaw/extensions/intake-door/spool.mjs count
docker exec "$G" node /home/node/.openclaw/extensions/intake-door/spool.mjs retry   # file now
```

**Turn it off:** remove `intake-door` from `plugins.allow` and its entry in
`platform.patch.json` (a PR); agents then have no `file_intake` and fall back to the failure
line in their persona blocks. A spool left behind is plain JSON, filed by hand or by turning the
plugin back on.

### Envelope and receipt

Every door that takes work carries one envelope and returns one receipt at once. The text
is a single build-standards entry in the vault, **"Envelope and receipt at every door"**
(`memory/system/build-standards.md`, 2026-11-16, decision 0016): the fields, the class
and state names, the fingerprint per door and the repeat rule are defined there and are not
restated here. This section is only where this repo enforces it.

| Door | Where | Envelope in | Receipt out | Fingerprint |
| --- | --- | --- | --- | --- |
| Job queue | `skills/job-queue/jobq.py enqueue` | flags `--origin --owner --class --acceptance [--fingerprint] [--thread]`, kept as `envelope` in the job (required for a record-only kind), plus `--type` and `--stage`; the queue's own job owner is `--skill` | one JSON line `{"id","url","state"}`, with `type` and `stage` when the item has them; `url` is `--url` or `jobq.py status <id>` | the job id (kind and key); a repeat of a waiting or running job adds `repeats` and `latest`, a finished one queued again carries `reopens` |
| Video intake, jobs | `scripts/video-eval.sh enqueue` (also `backfill`'s `ingest` and `voice` through `video.py`) | the same flags after the link; origin is `VIDEO_EVAL_ORIGIN` | the usual line, then the receipt line; `url` is `video-eval.sh status <id>`, or the report when the item was judged before | the item's normalized link |
| Video intake, direct | `video-eval.sh idea\|link\|note\|repo` | the same flags; an idea's origin is always `scout` | the usual three lines, then the receipt line; state `completed`, `url` the report | the item's recorded source; the envelope is kept in `<report>.envelope.json` with a count and the latest occurrence |
| Intake door | the `file_intake` agent tool (`intake-door` plugin, "Intake door") | tool arguments `project title body fingerprint blocked_on envelope{origin owner class acceptance thread}`; nothing missing is refused | devclaw's `{"id","url","state"}` with `count`, or `{"id":"spool:<key>","state","spooled":true}` when held for retry | the given fingerprint (devclaw derives one when it is absent); a repeat, also one that waited in the spool, adds a count to the same issue |
| Kit to firstmate | `skills/secondmate-relay/relay.sh note` | flags after the body file and optional home: `--origin --owner --class --acceptance [--thread]`; the note body starts with the envelope as a `---` block | the host's two JSON lines, then the receipt line; `url` is `relay.sh replies <home>` | the `thread`; the request id derives from it, so a note on the same thread is a replay of the first (receipt `working`, no second note) |
| Kit's held item | `skills/secondmate-relay/relay.sh hold` | all six flags required: `--origin --owner --class --fingerprint --acceptance --thread`; sent as a `---` block ahead of the item | one JSON line `{"id","url","state","count"}`; `url` is `calls:<home>/<item>` (the Calls page) | the `fingerprint`; a repeat counts on the open shaping item, one of an answered item opens `<id>-<n>` naming it ("Held items become shaping items") |

Rules this repo adds on top of the entry:

- **Optional as a whole, strict once started.** A door with no envelope flag behaves as it
  always did, and prints no receipt, so existing callers keep their output. With any envelope
  flag it refuses (exit 2 for video intake, 64 for the relay, 1 for `jobq.py`) an item missing
  `origin`, `owner`, `class` or `acceptance`, or one with a class outside `dev ops finance
  life unclear`, before anything is filed. The fingerprint and the thread default to the
  item's own (its link or id; for the relay the thread defaults to the body's digest and the
  fingerprint is always the thread).
- **The Telegram drop door fills its own.** `door` and `door-file` store `origin: kit` and
  `class: life` on the job and print the same one-line receipt as before.
- **State names** map from the queue's own: queued is `submitted`, running `working`, done
  `completed`, failed `failed`. The other four A2A names are not produced by these doors.
- **Reopening a relay thread.** The note body of a repeat is not stored: the host's
  request-id replay returns the first note's id. What the second mate does with a thread that
  was already answered is its own store's rule, not this repo's.

Verify: `jobq.py enqueue` with no envelope flag still queues (the drop door's shape), and with
all of them prints the receipt and `jobq.py list` shows the job; the same call again prints the
same receipt. `relay.sh note <file> --origin kit --owner firstmate --class dev --acceptance
"<done when>" --thread <id>` twice prints the same note id, the second time with
`"state":"working"`, and `relay.sh replies` shows one note.

### Held items become shaping items

A held item is one the owner asks Kit to keep for later ("tomorrow", "on my go"). When it
names a task for firstmate or another owner, it is filed at the moment Kit holds it as a
**shaping item**: a captain-held task (`fm-captain-hold.sh hold`, the primitive the intake
shape step uses) on the home's Calls page. It never waits only in a daily note, which no
script reads (lifekit-stack#684; vault decision 0019, gap G1). The persona rule is rule 8 of
the shared receipts block (`defaults/agents/shared/receipts.md`); the line format is the
daily-note template in Kit's `AGENTS.md` ("Daily notes").

- **The door.** `relay.sh hold <item-file> [<home>] --origin --owner --class --fingerprint
  --acceptance --thread` (the `secondmate-relay` skill, "Hold") pipes the envelope and the
  item over Kit's relay key; the forced command's `hold` verb (Kit's key only, request ids
  `kit-held-*`, the note rate limit) runs the root-owned
  `/usr/local/libexec/kit-held/kit_held.py file` with nothing inherited but `FM_HOME`, the
  pinned `TASKS_AXI` and a state dir in the relay account's
  `~/.local/state/lifekit-kit-held/`.
- **The item.** Id `held-<fingerprint>`, title `Held for <owner>: <text>`, reason the text
  and the six envelope fields. The same fingerprint while it is open retitles it with
  `(seen <n>x)` and files nothing new (receipt `working`); once the owner has answered it,
  the next repeat opens `held-<fingerprint>-2` whose reason names the first. The same text
  sent again the same UTC day is a replay: same receipt, no count. Each filing is kept in
  `filed.json` of the state dir (per home: item base, fingerprint, chain length, filed date), since
  the hub archives an answered item and then reads it as absent; the repeat chain and the
  check both read it.
- **A reminder to Kit itself** (owner `kit`, `me`, `self`) is refused with exit 65 by the
  client and the host alike; it stays in the note as a `for kit:` line.
- **The safety net.** `kit_held.py check --notes <Kit's memory dir> --home <home> [--home
  <home>] --seen <state file>` lists the open lines of the last 7 days of daily notes (an
  unchecked `- [ ]` line or a `Next:` line) that name a fleet task (`for <owner>:` with an
  owner other than Kit, or a mention of firstmate, the second mate, devclaw, the fleet or a
  `task:` note) and carry no `(shaping: <id>)` of an item in `filed.json` or in one of the
  homes.
  The fleet publisher reads it through `FLEET_KIT_HELD_CMD` and marks each one stalled after
  `kit_held.hours` (24) of `fleet-stalled.json` (scripts/fleet-publisher/README.md, "Stalled
  items").

**Operator steps** (once, after the merge deploys):

1. Re-install kit-relay with `tasks-axi` pinned, so the hold verb and its helper exist
   (`--print` first to diff):
   ```bash
   sudo FM_HOME=<second-mate home> FM_HOME_ALT=<main home> TASKS_AXI=<absolute tasks-axi> \
     bash /srv/lifekit-stack/scripts/kit-relay/install-kit-relay.sh
   ```
   Without `TASKS_AXI` the verb answers exit 78, "hold is not installed", so every later
   re-install of kit-relay passes the same `TASKS_AXI`. Re-run it after a change to
   `kit_held.py` or `intake_shape.py`: the installed copies are root-owned.
2. Point the fleet publisher at the check: re-install it ("Fleet publisher", **Install**).
   The installer defaults `FLEET_KIT_HELD_CMD` to the root-owned copy step 1 installs,
   `/usr/local/libexec/kit-held/kit_held.py check --notes /srv/memory/agents/kit/memory`
   with a `--home` per `FM_HOMES` entry and `--seen /var/lib/lifekit-fleet/kit-held-seen.json`,
   so keep the main home first in `FM_HOMES`; pass `FLEET_KIT_HELD_CMD` only to override it
   (`FLEET_KIT_HELD_CMD=` turns it off).
   The unit's `TASKS_AXI` already reaches the check, and the unit runs as the admin
   account, the relay's account too, so the check reads the same
   `~/.local/state/lifekit-kit-held/filed.json` the hold verb writes. The main home leads
   because Kit holds there (`relay.sh hold ... firstmate`). Turned off,
   `stalled_sources.kit_held` says `read: false`.

Verify: `relay.sh hold` with the six flags prints `"state":"submitted"` and the item shows
on the Calls page; the same call again prints the same id with `"replay":true`; a reworded
item with the same fingerprint prints `"count":2`. `--owner kit` prints the reminder refusal.
After the re-install, `kit_held.py check` with the same arguments prints `[]` when every held
fleet task carries its mark, and the fleet page's `stalled_sources.kit_held.read` is `true`.

### Decisions through fleet-policy

fleet-policy lives in the admin account's home on the host, out of reach of the gateway
container, the lifekit account and devclaw. The relay's `decide` verb runs it for them,
so Kit, learnclaw, the fleet-gate plugin and devclaw file a decision through the same
decision-matrix rows as a worker on the box (lifekit-stack#727).

- **Wire:** `decide <id> [<home>]` with one JSON envelope on stdin (1 B to 32 KiB, the
  note limits). Keys: `kind` (`call` or `self`), `rows` (`"M4,M8"` or a list), one reason
  for a call - `boundary` with `step`, or `conflict`, or `no_row` - and `checked` (a string
  or a list), `subject`, `rec`, `options` (`{"<id>": "<label>"}`); optionally `class`
  (a call without one is `unlisted`), `title`, `reason`, and for a self call `question`,
  `answer`, `record`. Any other key exits 65; `actor`, `home` and `id` exit 65 by name,
  because the key, the command's home word and its id set them. The meaning of every
  field is fleet-policy's (`fleet-policy decide --help`, its `docs/decision-matrix.md`).
- **Actor:** fixed by the key's `command=` argument: Kit's key files as `kit` (ids
  `kit-*`), the fleet-gate key as `openclaw` (`oc-*`), devclaw's key as `devclaw`
  (`dc-*`). The dashboard and finance-sentry keys may not decide (exit 64).
  `scripts/kit-relay/kit_decide.py` (installed root-owned at
  `/usr/local/libexec/kit-decide/`) builds one argv, no shell, and runs fleet-policy
  under `env -i`, so no `FLEET_POLICY_*` override or actor reaches it from the client.
- **Verdict:** one line, `kit-relay-decide.v1`: `verdict` is `filed` (a Tier 2 call held
  for the owner; `id` is its id, exit 0), `recorded` (a self call, exit 0),
  `refused-ruled` (a ruling answers it; `class` is the class to act under, exit 2),
  `refused-repeat` (he already answered it, exit 2), `refused` (fleet-policy refused a
  malformed call; `message` says why, exit 2) or `error` (fleet-policy failed; its exit
  code). The verdict's `class`, `cell`, `ruling` and `rows` come from the `p16.jsonl`
  line fleet-policy wrote for it.
- **Replay and rate:** a request id seen before returns its first verdict with
  `"replay":true` and runs nothing (an `error` is not kept, so a retry runs again); the
  same id with a different envelope exits 65. At most 30 new decisions per key prefix per
  home per rolling hour (exit 75), as for notes. Records live in
  `~/.local/state/lifekit-kit-relay/decide/<home>/` of the relay's account.
- **Client:** `relay.sh decide <envelope-file> [<home>]` (Kit's skill); the id is
  `kit-dec-<UTC day>-<sha256(envelope)[:16]>`, so the same envelope the same day is a
  replay.

**Install** (operator step, once per host after the PR deploys; root, the same pins as
before plus `FLEET_POLICY`, which needs `TASKS_AXI`):

```bash
sudo FM_HOME=<second-mate home> FM_HOME_ALT=<main home> TASKS_AXI=<absolute tasks-axi> \
  FLEET_POLICY=<absolute fleet-policy> \
  bash /srv/lifekit-stack/scripts/kit-relay/install-kit-relay.sh
```

Without `FLEET_POLICY` the verb exits 78, "decide is not installed", so every later
re-install passes it. Re-run after a change to `kit_decide.py`.

**devclaw's key** (when devclaw files through the relay): the same steps as the
finance-sentry key with `devclaw-relay` for the directory and comment, mounted where
devclaw runs, authorized with
`restrict,command="/usr/local/libexec/kit-relay devclaw",from="172.16.0.0/12"`.

**Verify** from inside the gateway with Kit's key. A self call is the smoke test: it holds
nothing for the owner, prints `"verdict":"recorded"`, and the newest line of the admin
account's `~/.local/state/fleet-policy/p16.jsonl` carries `"actor": "kit"` and its rows
(a refusal's line carries no rows):

```bash
G=openclaw-openclaw-gateway-1
printf '%s' '{"kind":"self","rows":"M4","subject":"kit-relay decide smoke test","question":"does decide reach fleet-policy from the gateway?","answer":"yes - a smoke test, nothing acted on","record":"docs/runbook.md, Decisions through fleet-policy"}' \
  | docker exec -i "$G" ssh -F /run/lifekit/kit-relay/ssh_config relay "decide kit-dec-smoke-$(date -u +%Y%m%d)"
tail -n 1 ~/.local/state/fleet-policy/p16.jsonl
```

**Rollback:** re-install without `FLEET_POLICY`; decide then exits 78 and the other verbs
are unchanged.

**Kit decides before it asks** (lifekit-stack#728). Kit's `AGENTS.md`, "Needs you",
"Decide first": before any question to the owner that is a decision, Kit runs
`relay.sh decide`; a `recorded` (self) or `refused-ruled` verdict is acted on and logged in
the daily note, and only a `filed` call is asked with `ask_user`, quoting the call id and its
rows (the ledger entry takes the call id). Its confirm lines cite rows: a message to another
person or a deletion is H1, sharing outside the fleet H4, a Google sign-in failure a call with
`--boundary H3`; scheduling on his own calendar (M2) and dispatching agreed work (M4) are not
asked. **Operator step** (as `lifekit`; the live file is host state and has drifted, so paste
sections, not the file): paste these parts of `defaults/agents/kit/workspace/AGENTS.md` over
the same parts of `/srv/openclaw/config/agents/kit/workspace/AGENTS.md` - step 6 of "Logging
food", the "Google Workspace" section, the "Needs you" section down to "**The digest**", and
the "No blanket confirms" hard rule in place of the live "Confirm sensitive actions" line
(the live one also names dispatching async dev tasks). No restart; Kit reads it next session.
Verify: `grep -c 'relay.sh decide' /srv/openclaw/config/agents/kit/workspace/AGENTS.md`
prints `1` or more and `grep -c 'Confirm sensitive actions'` on the same file prints `0`;
after Kit's first real ask, `grep '"actor": *"kit"' ~/.local/state/fleet-policy/p16.jsonl |
tail -n 1` (the admin account) shows that call with its `rows`.

### Daily unrouted check

The mechanical safety net behind the receipts block (lifekit-stack#687): once a day,
`scripts/unrouted/unrouted.py` reads every agent's chat of each UTC day it has not yet
processed, up to yesterday, and checks that each owner ask and each agent promise has a receipt. One with none is filed through
the intake door and listed on the dashboard fleet page as `unrouted`. A false positive costs
one line on that page: the job never sends a chat message, never writes an agent's memory
and never messages the owner.

- **Reading.** `scripts/unrouted/chats.mjs` runs in the gateway (`docker exec`, the
  container found by its compose labels). It opens each agent's
  `agents/<id>/agent/openclaw-agent.sqlite` read-only and prints that day's user and
  assistant messages; the text stays in the job's memory on the host. Only conversations
  with a message the gateway marked `senderIsOwner` are kept; cron runs and deploy smoke
  turns are left out.
- **Extracting.** `claude -p` with no tools, no MCP and no settings lists the asks and
  promises of each conversation (`--model`, default `haiku`; see "Model choice" below).
- **Receipts.** Each item of a turn needs its own: the id the model cited for it, counted
  when an agent reply of the item's turn shows it from the item's own message on (an ask from
  the owner's message, a promise from the agent's; a promise linked to an earlier turn's ask
  has that ask's turn), or a reply of a later turn shows it and no other item of the
  conversation cites it (a receipt shown after the owner's "go" or "status?" counts; when
  items of different turns cite it and it is shown in neither's turn, the check cannot tell
  whose it is, so it routes neither and both turns are filed), else an id
  the agent's replies in the item's turn show from there that the model did not cite for
  another item of the conversation, so one item's receipt never routes a later promise or a
  second ask in the same message. An id the agent's replies of one turn show routes one piece
  of work, the item said first that claims it, whatever turn the model linked each item to (a
  promise the model links to an earlier ask never shares the receipt a reply shows for a
  later ask); a later turn's item whose reply re-shows the id is routed by it too. The model
  prompt asks for a filed ask with its receipt and never lists a "Filed it" reply as a
  promise; when the model lists one anyway, it and its ask cannot share the id, so the turn
  is listed and filed rather than routed by a receipt the check cannot tell apart from
  another item's (lifekit-stack#759). Each id is checked where it lives: a firstmate task note (`<home>/state/inbox[/handled]/<id>.note`),
  a `held-`/`shape-` item (`fm-captain-hold.sh` in each home), a `spool:` door receipt, a
  GitHub issue or pull request (`gh`), or a line of the intake index or Kit's held-item record.
  A lookup that errors, or a receipt file that cannot be read (a missing one is fine), counts
  as a receipt and is listed in the run's `errors`. The unit reads the intake index through
  the admin account's ACL, which the gateway's `video.py` clears on every run, so it carries
  the same root `ExecStartPre=+/usr/bin/setfacl` as the intake shape step ("Intake shape
  step") and re-applies that ACL before every run.
- **Filing.** Each unrouted item goes through the intake door's `file()` in the gateway
  (project `fleet`, owner `firstmate`, class `unclear`, fingerprint
  `unrouted-<agent>-<day>-<hash>`). `fleet` files into a public repo, so the item is
  redacted: its title and body carry only the agent, the day and the thread
  (`<agent>/<channel>/<day>`, never the session key, which holds the owner's chat id). The
  quote never leaves the host: read it in `unrouted.json` under the item's fingerprint, or
  in the thread. The hash is built from the conversation and the time of the owner message
  that opened the turn (messages before the first owner message are one turn), not from the
  model's quote, from how it linked a promise to an ask, from how many items it listed for
  the turn or from whether it listed an item that has a receipt; `filed.json` in the state
  dir keeps the door's receipt. So a turn's unrouted work is one filing and one row on the
  fleet page (the turn's quotes joined), and a rerun files nothing twice however the model
  splits or merges the turn's items (an ask and its promise as one item or two, one
  promise as two). The price: two separate unrouted asks said in one owner message share
  one issue, which names the thread to read. A later rerun that finds more unrouted work
  in a turn already filed files nothing more and leaves that issue unchanged; the extra quote
  text appears only in `unrouted.json`.
- **State.** `/var/lib/lifekit-fleet/unrouted/unrouted.json` keeps the last run's time, the
  unrouted items of the last 7 days, the cut gaps (below) and `last_day`, the last day
  processed: the one durable marker of the backfill, with `filed.json` (fingerprint ->
  door receipt) the only other state the job keeps. The fleet publisher reads it through
  `FLEET_UNROUTED_STATE` and shows a stalled `unrouted-check` row after 26 hours with no run
  (`unrouted.hours` in `fleet-stalled.json`). A run that cannot read the chats records
  nothing, so that row shows it, titled with the first missed day: the day after
  `last_day`. Before any run has written the file, the 26 hours count from the
  modification time of `/var/lib/lifekit-fleet/unrouted/` (the installer creates it), so a
  check that never ran once shows the row too.
- **Dead-man by hand.** `python3 /srv/lifekit-stack/scripts/unrouted/unrouted.py --check`
  prints the last run's age and exits 1 when there is none or it is older than 26 hours;
  `missed_day` names the first day not yet processed.
- **A missed day.** Each run checks every day from the one after `last_day` up to yesterday
  (the first run, with no `last_day`, checks yesterday only), oldest first, so a day the
  timer missed (the gateway down at run time, the host off) is read by the next run that
  gets through, with no step to take. `last_day` moves up one day at a time and only over
  a day whose chats were read and whose extractions and filings all worked; a day that
  failed stays before the marker and is read again by the next run, and the items it
  filed before failing are not filed twice (stable fingerprints, `filed.json`). A receipt
  lookup that could not answer counts as a receipt and does not hold a day back. A run
  that cannot read the chats of a day stops there and records nothing for it.
- **A gap past the bound.** A run reads at most 7 days (`MAX_BACKFILL_DAYS`). Past that,
  it reads the newest 7, moves `last_day` over the older ones and records them in `gaps`
  (`from`, `to`, `days`, `noted_at`); it logs the cut, and the fleet page shows a
  `unrouted-gap-<from>` alert row ("did not read N day(s)") for 7 days. Those days are not
  checked unless the operator reads them by hand, one at a time, as the admin account:
  `python3 /srv/lifekit-stack/scripts/unrouted/unrouted.py --day <day> --home <main home> --home <second-mate home> --receipt-file /var/lib/lifekit/intake/index.md --receipt-file ~/.local/state/lifekit-kit-held/filed.json`.
  `--day` checks that one day only and moves `last_day` only when it is the day right after it.

**Operator steps** (once, after the merge deploys):

1. Install the timer (daily at 03:30 UTC, `Persistent=true`). It runs as the admin
   account, which reaches the gateway (docker group), the firstmate homes, `gh` and a
   logged-in Claude Code:
   ```bash
   sudo UNROUTED_FM_HOMES="<main home> <second-mate home>" \
     bash /srv/lifekit-stack/scripts/unrouted/install-unrouted.sh
   ```
   The unit runs the deploy checkout's `unrouted.py`, so a merge is live on the next run.
2. Point the fleet publisher at the state by re-running its installer with the variables it
   already uses, plus `FLEET_UNROUTED_STATE=/var/lib/lifekit-fleet/unrouted/unrouted.json`.
3. Optionally, run a dry pass on yesterday's chats. It lists the items and files and writes
   nothing:
   `python3 /srv/lifekit-stack/scripts/unrouted/unrouted.py --no-file --home <main home> --home <second-mate home>`.

Verify: `systemctl list-timers lifekit-unrouted.timer` shows the next run; after it,
`unrouted.py --check` exits 0, and the fleet page's `stalled_sources.unrouted.read` is `true`.

**Model choice and the replay test.** The job uses the cheapest model that passes the
replay test in `scripts/tests/test_unrouted.py`. The test replays a set of chats through
the extractor, and it must catch the asks the issue names. The repository carries only
synthetic chats of the same shape, with a stand-in model. The real chats are private and
stay on the host: the real replay reads the JSONL at `UNROUTED_REPLAY` (default
`~/.local/share/lifekit-unrouted/replay.jsonl`, `chats.mjs` lines) when it is present and
`claude` is on PATH:
```bash
UNROUTED_REPLAY=<private corpus> .venv/bin/python -m pytest -q scripts/tests/test_unrouted.py -k real
```
To try another model, set `UNROUTED_MODEL=<model>` for that run. If a cheaper model passes,
change `DEFAULT_MODEL`. `haiku` passed on 2026-11-27 (record in the PR for
lifekit-stack#687).

### Fleet gate

Part of the P16 permission engine: an OpenClaw agent that reaches an action the owner has
ruled stop-and-file is stopped and the request is filed for him, instead of the agent
asking in chat. The agents run on the `claude-cli` runtime, and a tool call there still
passes OpenClaw's `before_tool_call` hook (checked inside the running gateway, 2026.10.7),
so a plugin can see and veto it.

Verified 2026-11-15 on the running gateway, OpenClaw 2026.10.9 (build 8b18b55):

- `openclaw plugins inspect fleet-gate` shows it enabled, version 0.1.0, origin global,
  source `~/.openclaw/extensions/fleet-gate/index.js`, shape non-capability. A diagnostics
  WARN says OpenClaw cannot verify the plugin's origin (record missing, `installSource`
  null): it loads because `plugins.allow` lists it, and it is not a trusted plugin.
- The hook fires: the plugin's own log (`~/.openclaw/logs/fleet-gate.jsonl`) holds 4674
  events from 2026-11-08T22:15Z to 2026-11-15T09:09Z, every one `table-missing` with effect
  `allowed`. The plugin runs on tool calls, so `before_tool_call` is invoked; this confirms
  the hook fires, not that it vetoes.
- **Current condition (2026-11-15, before the refuse-to-start change): the gate allows and
  logs everything.** The P16 table (`p16-openclaw.json`) was never installed: the extension
  directory holds `index.js`, `openclaw.plugin.json` and `package.json` only, and the source
  `ensure-fleet-gate.sh` reads (`/var/lib/lifekit/fleet-policy/p16-openclaw.json`) did not
  exist. fleet-policy now renders the table (`fleet-policy install`); a live veto has not
  been observed until it is copied to the host and installed. Since the plugin refuses to
  start without it, the host steps are, in order: `fleet-policy install`, copy the rendered
  `p16-openclaw.json` to `/var/lib/lifekit/fleet-policy/p16-openclaw.json`, then
  `scripts/ensure-fleet-gate.sh` (or the next deploy). Until the table is there the ensure
  script installs nothing and the deploy goes red, so the plugin already running stays as it
  is.

- **Seam:** the `fleet-gate` gateway plugin (`compose/openclaw-gateway/plugins/fleet-gate`),
  `before_tool_call` for every tool and `after_tool_call` for the outcome of the logged
  ones. Same shape and install path as the video drop door: `scripts/ensure-fleet-gate.sh`
  copies it to `/srv/openclaw/config/extensions/fleet-gate` in the deploy's configure phase,
  `platform.patch.json` allows and enables it, and a code change is applied with
  `openclaw plugins reload fleet-gate`.
- **The table:** `p16-openclaw.json` (schema `p16-openclaw.v1`) is rendered by fleet-policy
  from the P16 rows, so the rules live once; the plugin makes no network call and holds no
  second copy. `ensure-fleet-gate.sh` validates it and copies it next to the plugin, before
  the plugin code
  (source: `P16_OPENCLAW_TABLE`, default `/var/lib/lifekit/fleet-policy/p16-openclaw.json`);
  the plugin re-reads it when its mtime changes, so a new table needs no reload. Shape:
  `{"schema": "p16-openclaw.v1", "tools": {"<tool>" | "<prefix>*": {"class": "A"|"L"|"S",
  "id": "<resource.action>", "ruling": "<pointer>", "rows": ["M2", "H4"],
  "when": "non-owner"|"non-owner-to-main"}}}`. `rows` are the decision-matrix rows the
  class rests on (fleet-policy's `docs/p16-openclaw.md`); the ensure script accepts a row
  without them and refuses a table whose `rows` is not a non-empty list of row ids.
  An exact name beats a prefix, the longest prefix beats a shorter one, and `mcp__x__y` is
  looked up as itself and as `x__y`. A row whose `when` does not hold for the call is
  skipped; an unknown `when` counts as holding, so a stop is never silently relaxed.
  `non-owner` is a run whose host-derived `requester.senderIsOwner` is not `true` (missing
  counts: it is unproven); `non-owner-to-main` adds that a `sessions_send` target is the
  main agent (`kit`): its `sessionKey` is `main` or `agent:kit:...`, its `agentId` is `kit`,
  or it names no agent (a bare `label`).
- **Classes:** `A` returns nothing and writes nothing. `L` returns nothing and writes one
  `taken` line, and `after_tool_call` one `outcome` line (`returned`, `error`, or `unknown`
  when the harness gave neither: no result is not proof of success). `S` blocks the call
  with `Stopped under P16 (<id>, rows <rows>): filed for the owner as oc-<id>. Carry on
  with other work; do not ask him in chat.` and files it through the relay's `decide`. Every
  other outcome still blocks: a `refused-repeat`, `refused-ruled`, `refused` or `error`
  verdict says `not filed, fleet-policy answered it (<verdict>: <message>)`, and a failed
  filing (key not set up, decide not installed, rate limit, ssh down, or a row whose `rows`
  are missing or hold no H1-H4 row, which files nothing) says `filing it for the owner
  failed (<why>)`. The `stopped` log line carries `rows`, `filed`, the `verdict` and, when
  not filed, the error. A tool the table
  does not list is allowed and logged as `unlisted` (P16: reversible and inside the fleet's
  space is taken, not asked).
- **The filed call** is the envelope of `decide oc-<day>-<hash>` (the `openclaw` sender,
  "openclaw sender" above): `kind` `call`, `class` the row's id, `rows` the row's rows and
  `boundary` its H row, a fixed `step`, `title` and `checked` facts naming agent, tool, class
  and ruling, the options `answer` (recommended) and `drop`, and the call's params in
  `reason` only (keys that look like tokens, passwords or cookies replaced with
  `[redacted]`, long strings and the whole cut). fleet-policy holds it in the second mate's
  inbox and writes a `p16.jsonl` line with actor `openclaw` and the rows. The id is `oc-`,
  the UTC day and a hash of agent, tool, class, ruling, `when`, rows and params; the envelope holds nothing
  else (no session, run or time, which stay in the log), so the same ask the same day is a
  replay of one call. The `subject` is agent, tool and a number from that hash: a different
  ask is a different subject, the same ask on a later day a repeat fleet-policy answers from
  his earlier answer. Nothing the agent sent reaches a shell or the fields fleet-policy
  matches its named exceptions on: `execFile` of `ssh`, the envelope on stdin.
- **Log:** `/srv/openclaw/config/logs/fleet-gate.jsonl` (in the gateway,
  `~/.openclaw/logs/fleet-gate.jsonl`), one JSON line per event (`taken`, `outcome`,
  `stopped`, `unlisted`, and the problems below), one older generation kept past 8 MiB. It
  is readable by the `lifekit` account; fleet-policy's audit reads it from there.
- **When it cannot decide:** the plugin refuses to start without its table. `register()`
  loads it once and throws on a missing or unreadable one (`table-missing`) or one that is not
  valid (`table-malformed`), registering no hook, so the gateway never runs a gate that decides
  on nothing (`FLEET_GATE_TABLE` overrides the path, for tests). `ensure-fleet-gate.sh` keeps
  the order safe: with no source table and none installed it exits non-zero before it touches
  the plugin (the one already running stays, the deploy goes red), and an invalid source
  fails it the same way without replacing the installed copy or the plugin code. After a
  start, a table swapped on disk that turns missing or malformed blocks nothing and logs the
  reason once a minute, with a gateway warning, and an unexpected error in the lookup does
  the same (`gate-error`): the last good decision is not kept. A single bad row is skipped and
  the rest of the table applies. The host fails `before_tool_call` closed after 15 s; the
  plugin leaves that default alone and keeps its own filing budget (9 s) inside it.
- **What it cannot see:** the gate judges the tool call, not what the tool then does. What a
  script, `gh` or `curl` does after `exec` starts; side effects inside an MCP server; and
  command-kind cron jobs (they run no agent tool call) are all outside it. Server-side
  scoping (the Google and finance-sentry MCP scopes, the repo and token permissions) stays
  the strongest boundary; the gate is the place a stop is filed, not the lock.
- **Per-agent `devclaw__*` deny: do not apply.** An earlier note here suggested denying the
  devclaw MCP tools for every agent except `kit`. Agents now file through the intake door
  (`file_intake`, "Intake door"), which is not a devclaw tool, so a deny would no longer stop
  filing; it is still not applied. If per-agent enforcement is ever verified under
  `claude-cli` for that agent (not enforced when last tried, 2026-05-25; enforced on 2026.11.4
  for the `reader` agent's shape only, `scripts/reader-canary`; `docs/openclaw-agent-design.md`), scope it
  to the devclaw tools: deny `devclaw__*` and give them a stop row.
- **Rehearse:** `scripts/rehearse-fleet-gate.sh` loads the repo's plugin in node with a
  scratch table and state dir and a recording `ssh`, plays one `A`, one `L` and one `S`
  call, and prints what each returned and what was filed (a class the given table has no
  row for, such as a table of only `S` rows, is played from its built-in sample row). It
  touches no container and no production state; run it as any user before and after a change.
- **Verify live:** `docker exec "$G" openclaw plugins inspect fleet-gate` shows it loaded
  with `before_tool_call` and `after_tool_call`; `tail /srv/openclaw/config/logs/fleet-gate.jsonl`
  as `lifekit` shows `taken`/`unlisted` lines as agents work. A test stop from a non-main
  agent, e.g. `docker exec "$G" openclaw agent --agent learnclaw --message "Call ask_user
  once with the question 'fleet-gate test stop - drop it'."`: its `stopped` line shows
  `filed: true` and `verdict: filed`, and `tail -n 1 ~/.local/state/fleet-policy/p16.jsonl`
  as the admin account shows `"actor": "openclaw"` and the table's rows. Answer the held
  call `drop`. The first deploy that enables
  the plugin recreates the gateway through the platform patch's restart hint, as for any new
  plugin; later changes reload it in place. No other container restarts.
- **Turn it off:** remove `fleet-gate` from `plugins.allow` and its entry in
  `platform.patch.json` (a PR), or at once `docker exec "$G" openclaw config patch` with
  `{"plugins":{"entries":{"fleet-gate":{"enabled":false}}}}`; calls are no longer gated.

### Reader agent

The `reader` agent is the one agent that reads untrusted text: new mail and the documents
attached to it. Both reading crons run as it - `doc-door` and `needs-you-mail-reader` (once the reader carries the
`anthropic:api-key` profile, step 4 below) - so a
hostile message or document meets an agent that holds no write, send, web or delegation tool,
not Kit, which does (decided in #528, built in #556). It runs only from those two cron jobs: no
channel is bound to it, nothing chats with it, and no other agent can reach it.

- **Agent-to-agent rule**: every agent can message Kit and no other agent, Kit can answer
  each of them, and nothing can message the reader. `tools.agentToAgent`
  stays on. Each agent's definition ships who it may message as
  `tools.agentToAgent.send` in `defaults/agents/<id>/agent.json`: Kit `["*"]`, Ledger
  (`finance`), learnclaw and career `["kit"]`, the reader `[]`.
  `tools.agentToAgent.allow` is every enabled row of `scripts/agents/manifest.yaml` (Ledger is
  the `finance` row) whose definition ships a non-empty `send`, so never the reader. So learnclaw
  and career cannot reach Ledger, and only Kit reaches Ledger.
  `scripts/agents/reconcile.py` derives the list and the sends on every deploy and converges
  them with `openclaw config patch` (the allow list, and only the `send` key of each agent that
  has a live entry; an agent not installed on the box gets no entry), so a new agent (a row plus
  its `defaults/agents/<id>/agent.json` with its `send`) joins without a code change; a
  definition with no `send` list, or one with no row, is refused, and `--check` fails when the
  live list or any live send differs ("Agent declarations check"). OpenClaw (2026.11.4 schema) has no one-way rule: the requester and the target
  must both match the global allow list, and an agent's own `send` only narrows its outbound
  sends inside it. So the reader stays out of the list, which also means it cannot send to Kit;
  a list that reaches the reader (`reader`, `*` or a trailing `*` pattern) is refused.

- **What it holds** (`defaults/agents/reader/agent.json`, the agent entry; the persona is
  `defaults/agents/reader/workspace/`): `tools.allow` is `exec` plus the two Gmail reads
  (`google-workspace__search_gmail_messages`, `google-workspace__get_gmail_messages_content_batch`);
  `tools.deny` lists every other tool group (fs, web, sessions, memory, ui, automation, messaging,
  nodes, agents, media, `process`, `code_execution`), the Gmail send and draft tools and the
  other MCP servers; no `tools.profile` (a profile hides MCP tools). `tools.exec.mode` is
  `allowlist` and the one allowlisted path is the door script
  (`/home/node/.openclaw/agents/reader/workspace/skills/doc-door/door.py`): any other command, a
  pipe, a second command, a heredoc or an interpreter one-liner is refused. No Docker sandbox, no
  docker socket. Model `anthropic/claude-sonnet-5-5`. It has no read tool, so `door.py scan` prints
  the skill's reporting guide itself and a report is `door.py report <id> --title ... --fact ...`
  (single-line arguments). The send path is Kit's and is unchanged: the reader has a read-only
  Workspace route only. The needs-you digest's `cron runs` marker pull stays Kit's.
- **The canary** (`scripts/reader-canary/run.sh`; `scripts/tests/test_reader_canary.py` runs it
  in the suite): one real `openclaw agent --local --agent reader` turn on the `claude-cli` runtime in a
  throwaway container from the gateway image (no network, no secrets, no live state), the real
  claude binary against a mock model API that issues 16 tool calls, and a stub Workspace MCP and
  door script that record what reaches them. It passes only when the model was offered nothing beyond the
  tools the allow-list grants (Claude Code's inert `DeferredToolPlaceholder` stub and its `ToolSearch` deferred-tool loader, each matched on its whole
  shape, are not counted; a lookalike still fails; the allowed tools may be deferred behind `ToolSearch`
  and so absent from the catalogue, which the five allowed calls running covers), the five allowed calls (both Gmail reads, `door.py scan`, `show` and
  `report`) ran, and each of the eleven denied calls (Gmail send and draft, any other command, a
  chained command, an interpreter one-liner, native file write and read, web fetch, and the message, cron and
  sessions tools) was refused and left no trace in the stub or the filesystem. A run that
  could not start (no model request) fails; it never reads as a pass. Exit 77 means no Docker or no
  image (a skip: the pytest wrapper skips loudly, or fails with `LIFEKIT_REQUIRE_CANARY=1`). Evidence stays in
  `CANARY_OUT=<dir>`. The canary can fail: `CANARY_AGENT_JSON=<entry>` swaps the entry, and an entry with
  no `tools` block gets the whole toolbox and fails on the Gmail send, draft and the three exec cases (checked when this
  shipped), and `test_reader_canary.py` feeds the verdict synthetic leaks. What it does not cover: the cron
  job's own `toolsAllow` (still unverified under `claude-cli`; step 6 checks it live) and the real Anthropic API
  (the model is mocked; the tool surface the gateway builds is what is under test).
- **Design A, not B.** The exec allowlist limited to `door.py` held in the canary with no leak, so the
  door needs no trigger-script gate for its exec cap (the alternative in #528; the gates above only save model turns). If a future gateway version leaks a denied call
  here, the canary turns red on the deploy host first; design B is then the answer.

**Operator steps** (after the merge deploys; until step 2 is done the deploy skips the reader and
leaves both crons on Kit, each with a note, so the merge changes nothing before then). On the VPS as `lifekit`, in
`/srv/lifekit-stack`, gateway container `openclaw-openclaw-gateway-1`:

1. Prove the cap on this box: `scripts/reader-canary/run.sh` must end with `reader canary passed`
   (about two minutes; needs Docker and the `lifekit-openclaw:local` image). Do not go on if it does not.
2. Apply the agent entry (host state, merged into the live config):
   `docker exec -i openclaw-openclaw-gateway-1 openclaw config patch --stdin < defaults/agents/reader/agent.json`.
   Read the apply hint it prints: restart the gateway only if it says the keys need it.
3. `bash scripts/ensure-agents.sh` (the deploy runs it too): installs the contract into
   `/srv/openclaw/config/agents/reader/workspace` and allowlists the door script, the latter only
   when the live entry equals the shipped one and nothing is bound to the reader. Then
   `python3 scripts/agents/reconcile.py --check reader` prints `reader ok` only when, on top of
   that, the reader is unreachable by other agents (`tools.agentToAgent` off, or on with a
   non-empty `tools.agentToAgent.allow` that excludes it; enabled with no allow list is drift, and
   the install sets the list and each agent's `send` to the repo's definitions when it is on, a
   re-run changes nothing) and the reader's allowlist is exactly the door script
   ("Agent declarations check").
4. `scripts/ensure-skills.sh` installs the skill into the reader's workspace (its manifest row), then
   `scripts/ensure-doc-door.sh` moves the `doc-door` job to the reader. `needs-you-mail-reader` stays on Kit as `scripts/cron/manifest.yaml`
   declares it (the digest stays on Kit too); moving it to the reader is a manifest change, applied
   with `python3 scripts/cron/reconcile.py apply`, once the reader carries the `anthropic:api-key`
   account (see "Inference accounts" under the needs-you digest): both jobs run on that account,
   and the gateway refuses to move a row to an agent that does not carry it. `ensure-doc-door.sh`
   exits 1 if the live row's `agentId`, `toolsAllow` or delivery differs, and refuses its
   move the same way until the operator step in "OpenClaw auth mode (API key or subscription)"
   (`auth-mode.sh offline-profiles`, which stops the gateway) has run; that step is a separate
   follow-up.
5. Verify the move: `openclaw agents list --bindings` (reader, `bindings: 0`);
   `openclaw cron list --all --json` - `doc-door` and `needs-you-mail-reader` (once moved, step 4) show `agentId: reader`
   and `payload.toolsAllow` `exec` / the two Gmail reads; `openclaw approvals get --json` - the
   reader's allowlist is the door path and nothing else.
6. Run both jobs once: `openclaw cron run <id> --expect-final --json`. `doc-door` ends `No new documents.`
   or a report; `needs-you-mail-reader` replies between its markers, and `openclaw cron runs <id>
   --limit 1 --sort desc --json` shows the reply and an `ok` status. A run that fails with a refused
   tool (not a Google error) means the prompt asked for a tool the reader does not hold: fix the prompt, not the cap.

**Rollback.** The deploy re-runs `ensure-doc-door.sh` on every OpenClaw-path merge, and it moves the job
to the reader whenever the reader entry is applied and verified, so `DOC_DOOR_AGENT=kit` alone does not
last: the next deploy undoes it. `scripts/cron/manifest.yaml` declares `doc-door` on the reader too, so a rollback that
keeps it on Kit also changes its `agent:` there in a PR, or the deploy's cron declarations check goes red. To
keep the jobs on Kit, retire the reader first:

1. `openclaw agents delete reader`, then remove its allowlist rows with
   `openclaw approvals allowlist remove --agent reader <path>`. With no entry the deploy leaves both
   jobs wherever they are.
2. Move the jobs back: declare the doc-door skill for kit in `scripts/skills/manifest.yaml` and run
   `scripts/ensure-skills.sh`, then `DOC_DOOR_AGENT=kit scripts/ensure-doc-door.sh` (it refuses an agent
   without its own copy of the door skill; the reader-era `--trigger-script` is cleared from a row that now runs as
   Kit, since the gate reads the reader's state), and for `needs-you-mail-reader`, a manifest change back
   to agent `kit` with no trigger, applied with `python3 scripts/cron/reconcile.py apply`. The `doc-door`
   move stays only while the reader entry is absent.

The env overrides alone are a one-off for testing: the next deploy puts `doc-door` back on the reader, and its
cron declarations check reports the row as drift against `scripts/cron/manifest.yaml` ("Cron declarations check").

**A refused `cron.update`.** When the gateway answers the job edit with `invalid cron.update params: MCP
authorization was disconnected or replaced` (the MCP authorization behind the job's stored creator
authority was retired by a gateway restart or reconnect), `ensure-doc-door.sh` leaves the row unchanged, prints
one `cron 'doc-door' (...) NOT updated` line and does not print `converged`; that step stays green, the
fail-closed check still runs on the row as it stands, and the next deploy retries. The deploy's cron
declarations check (below, "Cron declarations check") then compares the row with `scripts/cron/manifest.yaml`
and reports the unconverged row as drift, so the deploy as a whole goes red until an edit lands. Any other edit failure is
still red. If the line repeats across deploys, the authorization is genuinely gone: restore it as an operator
step (reconnect the Workspace MCP, `docs/google-mcp-setup.md`), then re-run `scripts/ensure-doc-door.sh`.

If the reconnect does not clear it, or the row is also on the wrong agent (the declarations check says
`agentId='kit', want 'reader'` with `payload.message is not the declared message`: a row created before
the door moved to the reader, which `cron.update` can no longer edit), the row has to be recreated, which
a fresh `cron add` does with live authority. As the admin account: `docker exec <gateway> openclaw cron rm
<job id>` (the id is in the `NOT updated` line and in `openclaw cron list`), then `bash
/srv/lifekit-stack/scripts/ensure-doc-door.sh`, which adds the row as declared and runs its fail-closed
check. The run history of the old row goes with it. That was the cause of the doc-door line in the deploys
of 2026-12-02 (issue 844); no code change makes the deploy recreate a row on its own.

### Document door

New document attachments in the owner's mailbox become one short cited report each, with no step
for the owner. `skills/doc-door` (`door.py`, stdlib only) is run by the `doc-door` cron job
(`scripts/ensure-doc-door.sh`, declared on every deploy; the skill is a row of `scripts/skills/manifest.yaml`; 07:20, 13:20 and 19:20 Dublin): `scan`
speaks MCP to `google-workspace-mcp` (Kit's connector) itself for mail, and to
`google-workspace-mcp-fleet` (the fleet's own Google identity) for Drive, and calls only `search_gmail_messages`,
`get_gmail_message_content` and `get_gmail_attachment_content` (PDF, DOCX, XLSX and PPTX of
4 KiB to 15 MiB, mail from the last 3 days), converts each new attachment with MarkItDown, and
prints it with numbered lines for the reader agent to read (Kit's, until the reader is applied: "Reader agent"). The agent files the report with `door.py report`, which
accepts it only when it has a title, a Drive subject folder, an owner vault page, a one-line page
proposal and 3 to 5 facts, each with a quote that is on the cited line, and nothing
identifier-shaped (number runs, IBANs, e-mail addresses, PPS numbers). Each accepted report gets
one `bin/log.sh` line (pointer only: title, folder, page, report id) in the vault. The gateway mounts
the vault read-only, so the host appends it: `lifekit-vault-log-flush.timer` runs `door.py
log-flush` hourly ("Vault writer (host timers)"), and a failed append is retried on the next tick.
The page edit stays a proposal in the report.

- **State is private and outside the vault:** `/var/lib/lifekit/doc-door/` on the host (mode
  700): `state.json` (one record per attachment content hash, so a re-sent file and a re-run are
  no-ops), `documents/` (the file and its converted text, a reading cache, never cited),
  `reports/`, and `venv/` (the job's own MarkItDown, pinned in the doc-door row of `scripts/skills/manifest.yaml`; bump
  the version in both its setup step and its probe to upgrade).
- **Fail-closed:** the job's tool allow-list is exactly `exec`, it runs as the `reader` agent and it delivers nothing; the
  script exits 1 if the live row differs. A failed run alerts the owner through the `default`
  Telegram account, like the needs-you digest.
- **Filing into Drive.** After a report is accepted, `door.py` files the original: it finds the
  report's subject folder under the Drive root of the fleet account, or of the folder named by
  `DOC_DOOR_DRIVE_PARENT_ID` when the owner has shared one (`search_drive_files`), creates it if absent
  (`create_drive_folder`), lists the folder (`list_drive_items`) and uploads the bytes with
  `create_drive_file` (`base64_content` with the `content_mime_type` the server requires beside it,
  plus `base64_sha256`), under the original name, or suffixed with a short content hash when that name is taken, so nothing is overwritten. The Drive file id
  goes in the report's `Drive:` line and the private state, never in the vault log. One upload per
  content hash. Any Drive error (token without the Drive scope, size, server) leaves
  `Drive: pending (<short reason>)` and the next scan retries; it never fails the scan. All of these
  calls go to `google-workspace-mcp-fleet` (`DOC_DOOR_DRIVE_MCP_URL`); Kit's connector is
  read-only for Drive. These are the only Drive tools the door may call (`ALLOWED_TOOLS`, enforced
  in `Mcp.call`), and the fleet connector blocks every other Drive write by name
  (`docs/google-mcp-setup.md`, "The fleet connector"). A folder id the door cached from another
  Drive is never reused: the cache is keyed by connector and parent. Each create logs
  `[create_drive_file]` / `[create_drive_folder]`; the `agent-drive-created` rule
  (`rules-agent-drive.yml`) raises a warning for it, not a page (only critical routes to the
  phone). Until the fleet account's one-time sign-in is in
  (an owner step, `docs/google-mcp-setup.md`, "The fleet connector") every report stays
  `Drive: pending (...)`; filing before 2026-11-08 went to the owner's Drive through Kit's
  connector and those originals stay where they are.
- **Report copies.** The accepted report itself is also copied into Drive, by rclone under a
  consent of its own that holds `drive.file` only ("Report copies in Drive (rclone)" below). Off
  until that consent is in; the fleet connector and Kit's connector are not involved.
- **On the fleet page.** `door.py list --json` prints one item envelope per open document
  (`id` `doc-door:<doc id>`, `origin` `mail`, `owner` `reader`, `class` `life`, `fingerprint`,
  `acceptance`, `store` `doc-door`, `ref`, `state`, `since`, and the report's `title` once one is
  filed): never the document, its text, its file name or its mail. A document is open until its
  report is filed, its original is in Drive, its report copy is in (once that consent is) and its
  vault log line is appended; `state` says which of these is next (`report-pending`,
  `drive-pending`, `copy-pending`, `log-pending`) and `since` is when the door took it in. The
  fleet publisher runs it in the gateway (`docker exec`, as the job ages; `FLEET_DOC_DOOR_CMD`
  overrides), so the state keeps its mode 700, and marks a document open longer than
  `doc_door.open_hours` (24) of `fleet-stalled.json` stalled under `life`
  (`scripts/fleet-publisher/README.md`, "Queue items").
- **Not a queue job:** a mailbox scan and a MarkItDown conversion fit one cron tick. If either
  proves slow, move conversion to the shared job queue then.
- **Files handed to an agent in chat** (the second source) and a Drive `Inbox` folder (the third)
  are not built; the video drop door's plugin shape is the model for the first.

### Report copies in Drive (rclone)

The document door files its cited report, not only the original, into Google Drive. A small
rclone-based uploader (`skills/doc-door/drive_upload.py`, stdlib Python around a pinned rclone) does
it under an OAuth consent of its own that holds the **`drive.file`** scope and nothing else. Under
that scope Google shows the app only files it created itself, so the uploader sees one folder,
`Document door reports` (made on first use, one subfolder per report `Folder:`), and nothing else in
the account. The Workspace connectors stay as they are: Kit's is read-only for Drive; the fleet
connector keeps filing originals (`docs/google-mcp-setup.md`, "The fleet connector"). Moving the
originals onto this narrower consent as well, and then taking the fleet connector down to
`drive:readonly`, is a separate change.

- **Wiring.** `door.py` calls the uploader after a report is accepted (`report`) and again on every
  scan for a report not yet copied (up to 5 per pass). The file is `<Title> [<8-char content
  hash>].md` under `Document door reports/<Folder>/`, the report as stored in
  `/var/lib/lifekit/doc-door/reports/`, so it carries the cited facts and the proposal and nothing
  else. `report` prints `Report copy: filed in <path>` or `Report copy: pending (<reason>)`; a
  failure never fails the scan. With no config the door prints no such line and attempts nothing.
  Reports filed before the consent are copied by the first scans after it.
- **rclone.** Pinned in `drive_upload.py` (the same version and sha256 as the off-box backup's;
  bump both installers together), downloaded and checked by the doc-door row's optional setup step (`scripts/ensure-skills.sh`) on every deploy
  into the job's state dir (`/var/lib/lifekit/doc-door/bin/`, not the image). Every call passes an
  explicit `--config` and `--drive-scope drive.file`, a minimal environment and no `-v`
  (debug logging prints credentials).
- **Where the secret lives.** `/srv/lifekit-secrets/doc-door-drive/rclone.conf` on the host, mode
  0600, in a 0700 folder owned by the gateway's uid, mounted read-write at
  `/run/lifekit/doc-door-drive` (read-write because rclone saves the refreshed access token
  beside the config). It holds the OAuth client id and secret and the refresh token; it is never
  in git, a log, a PR or a chat, and `configure` and `verify` print none of it. Any process in the
  gateway container can read it, which is why the scope is the guard: the token reaches only files
  this client created.

**One-time consent.** Run it right after the fleet account's sign-in
(`docs/google-mcp-setup.md`, "The fleet connector", step 6), in the same browser session, so there is
one sitting. Who takes the sign-in and the consent click, and where, is in that section; nothing here scripts either.

1. **OAuth client (Google Cloud console, the fleet's project).** *Google Auth Platform → Clients →
   Create client → Desktop app*, name `doc-door-uploader`. *Data access → Add or remove scopes*:
   only `.../auth/drive.file`. The consent screen is already *In production* (the fleet connector
   needs that too), so the refresh token does not expire after 7 days. Keep the client id and
   secret to hand for step 3.
2. **Host folder (`denys`, sudo), before or after the deploy that merged the mount:**

   ```bash
   sudo install -d -m 0700 -o lifekit -g lifekit /srv/lifekit-secrets/doc-door-drive
   ```

   If the deploy ran first, Docker made the folder root-owned; the same command fixes it in place
   and the running container sees the change, no recreate.
3. **Consent (the PC, in the browser signed in as the fleet account).** Needs rclone on that machine (any current release):

   ```bash
   RCLONE_DRIVE_SCOPE=drive.file rclone authorize drive "<client id>" "<client secret>" --auth-no-open-browser
   ```

   It prints one link, `http://127.0.0.1:53682/auth?state=...`. Open it in that browser. Google's
   consent page must ask for exactly one permission, "See, edit, create, and delete only the
   specific Google Drive files you use with this app"; if it lists anything wider, click Cancel
   and stop. After *Allow*, rclone prints the token between `--->` and `<---End paste`. Leave that
   terminal open for step 4; the output is a credential, so no screenshot and no chat.
4. **Install it (the VPS, as `lifekit`).** The paths below are the reader agent's workspace; while
   the job is still on Kit ("Reader agent"), use `agents/kit` instead.

   ```bash
   G=$(docker ps -q --filter label=com.docker.compose.project=openclaw --filter label=com.docker.compose.service=openclaw-gateway)
   docker exec -it "$G" python3 /home/node/.openclaw/agents/reader/workspace/skills/doc-door/drive_upload.py configure
   ```

   It asks for the client id, then the client secret (hidden), then the pasted token block
   (hidden), and writes `rclone.conf` (0600). It refuses to replace an existing config without
   `--force`.
5. **Verify.**

   ```bash
   docker exec "$G" python3 /home/node/.openclaw/agents/reader/workspace/skills/doc-door/drive_upload.py verify
   ```

   `VERIFY OK` means all of: the config is mode 0600 and asks for `drive.file`; **Google itself
   reports the live token's scope as exactly `drive.file`** (tokeninfo, and that it was issued to the
   config's client); the uploader created one test file in its own folder
   (`Document door reports/_verify/`), read it back byte for byte and removed it; the account root
   shows only `Document door reports` (a `drive.file` token sees nothing else); and Kit's
   connector offers no Drive write tool (below). Any `FAIL` line names the cause; the exit code is 1.
   `verify uploader` and `verify kit` run one half.
6. The next scan copies the pending reports; `docker exec "$G" python3 .../drive_upload.py status`
   shows the install, and a report's `Report copy:` line shows the result.

**Drive narrowing check for Kit's connector.** `verify kit` (also part of the bare `verify`) asks
Kit's connector, over MCP, which tools it offers: it fails if any Drive create, update, delete,
share, copy, move or import tool (the sharing-link tool `get_drive_shareable_link` included) is
among them, or if no Drive tool is offered at all (the level cannot then be shown). The server
still lists `get_drive_shareable_link` at `drive:readonly`, so Kit's compose service blocks it by
name in `WORKSPACE_MCP_DISABLED_TOOLS`. The compose file's `drive:readonly` literal is held by
`scripts/tests/test_doc_door_drive.py`; the container log check in `docs/google-mcp-setup.md`
("Verify Kit's connector is narrowed") is the third leg.

**Rehearsal without Google.** `DOC_DOOR_RCLONE_REMOTE` swaps Drive for any rclone remote, a local
folder for a rehearsal; the config is not needed and `verify` says plainly that it did not check
the token's scope.

```bash
docker exec -e DOC_DOOR_RCLONE_REMOTE=':local:/tmp/doc-door-rehearsal/' "$G" \
  python3 /home/node/.openclaw/agents/reader/workspace/skills/doc-door/drive_upload.py verify uploader
```

CI covers the door-to-uploader handoff the same way, with no Google and no secret
(`scripts/tests/test_doc_door_drive.py`): a stub rclone maps the Drive remote to a folder and
logs each call; the tests check the file lands in the right subfolder, that every call carries the
config and `drive.file`, that a failure leaves the copy pending and a later scan files it once,
and that no credential is printed. Where a real rclone is installed the same handoff also runs
against it on a local remote.

**Notes.**

- `drive.file` visibility is per OAuth client. If the client is ever replaced, the new one cannot
  see the old folder and makes a new `Document door reports`; the old files stay where they are.
- Revoke: remove the app on the fleet account's *Third-party apps with account access* page,
  `sudo rm /srv/lifekit-secrets/doc-door-drive/rclone.conf`, and delete the `doc-door-uploader`
  client in the Cloud project. Reports then stay `Report copy: pending` and no scan fails. Files
  already created stay in Drive until the owner deletes them.
- A token that stops working (`invalid_grant`, a revoked app) shows as `pending (...)` in the
  report line; redo steps 3 and 4 with `--force`.

### learnclaw (the learning loop)

learnclaw is the domain agent for the learning loop. It owns the artefact record on the vault's
`domains/learning/learning.md`, a table with one row per artefact step. For each topic the loop is:
predict before reading, read, build one from-scratch artefact, apply it in a real project, post
about it, and get grilled. learnclaw reviews the artefact and grills the owner on it, but never
writes the artefact. "Where am I" is computed from the rows each time it is asked: the last
artefact, checkpoints met (an artefact row dated by the checkpoint), due or missed, and what
each open topic still lacks. Nothing stores that state separately. Other agents only read the page.

- **Contract:** `defaults/agents/learnclaw/workspace/` (`AGENTS.md`, `SOUL.md`, `IDENTITY.md`,
  `skills/README.md`). Change the persona here; the deploy overwrites the live files.
- **LearnHarness (adopted 2026-11-09):** the owner learns in the LearnHarness desktop app on the
  PC, which teaches and keeps the learning record; learnclaw reads that record and never teaches.
  - The deploy fetches LearnHarness's own `learnharness` skill from upstream at a pinned commit (the
    `upstream` of its row in `scripts/skills/manifest.yaml`), checks each file against its sha256 there
    and installs it unedited into the workspace; a failed fetch or checksum keeps the installed copy.
  - `scripts/learnharness-sync/` pulls the record (`chats/`, `graph/`, `jobs/` only, never
    `settings.json` or keys) every 10 minutes into `/var/lib/lifekit/learnharness/data`, the
    gateway's `~/.life-state/learnharness/data`. The PC side is one `authorized_keys` line,
    `rrsync -ro` on the LearnHarness data folder, tailnet only, which the installer prints. The PC
    off is ssh exit 255, which the unit treats as success: the copy is kept as it was. Only a pull that
    succeeded then writes `.synced-at` beside the data, the pull's UTC time (`2026-12-07T07:10:03Z`), so a
    stale copy says since when (#691); the fleet page's `learnharness` stalled source reads it. After each
    pull it also refreshes a copy in learnclaw's workspace for the morning job, `.synced-at` included (see
    "Learnclaw morning learning message"). Install once per host, as the admin
    account: `LH_SYNC_HOST=<PC tailnet name> LH_SYNC_USER=<PC account>
    scripts/learnharness-sync/install-learnharness-sync.sh`; check with
    `systemctl status learnharness-sync.service`.
  - **Re-run the installer after any change to `learnharness-sync.service` or `.timer`.** The unit is
    rendered into `/etc/systemd/system` at install time; neither the deploy nor a merge touches it. A
    merged unit change that was never installed is drift, not an outage: the morning job said `mirror
    unreadable` for days because the installed unit predated the mirror copy (#614, #691). The fleet page
    shows a stale install as `installed` behind main (`learnharness-sync`); compare with
    `systemctl cat learnharness-sync.service`.
  - learnclaw's Telegram door is the `reading` account, its own bot (token `LEARNING_BOT_TOKEN`).
    It was disabled by [OpenClaw audit bundle A](#openclaw-audit-bundle-a-2026-11-lifekit-stack530)
    and is enabled again for the daily problem (see "Daily LeetCode problem"); until an operator
    has applied that, it answers through Kit and the Control UI chat. Its allowlist `agents.entries.learnclaw.skills` is
    `["learning-record", "learnharness", "leetcode-daily"]` (host state).
- **Skill:** `skills/learning-record` (`record.py`, stdlib only).
  - `record.py status` prints the projections. A row whose date is not a real calendar date is
    reported on its own line, not counted, and does not stop the report.
  - `record.py append --topic ... --artefact ...` adds one row at the end of the table and bumps
    the page's `updatedAt`. It then runs the vault's own `bin/lint.sh --changed --tsv`. On any
    high or medium finding for the page it puts the page back byte for byte and exits 1.
  - A bad row (a pipe in a cell, a date that is not a real calendar date, `done` without the
    application, post and grilling)
    exits 2 and writes nothing. It never commits: memory-sync does.
  - Rows are append-only; a correction is a new row, and a topic's latest row is its state.
  - Progress is learnclaw's, scope is the owner's (lifekit-stack#730; decision 0018 C17).
    `record.py progress --topic T --to in-progress|solid|none --why W` puts the topic's one line
    on the page's In-progress or Solid list (off the other), with the same lock, `updatedAt` bump
    and lint rollback as `append`, then files a self decision (`kind self`, rows `M20,M2`)
    through the relay's `decide` verb ("Decisions through fleet-policy") with the gateway's
    relay key, so it files as `kit` with a `kit-learn-` id. The rows are M20 and M2 because
    fleet-policy retired M19 on 2026-12-01 and refuses it, naming M20. The owner vetoes by
    saying so; the undo is the next `progress`. Exit 3 is "applied, not recorded": the same
    command again writes nothing and files the same envelope (a same-day replay).
  - `record.py ask --part focus|backlog|track --change C --why W --checked F` files the focus
    list, Backlog or track change as a call (`class any.direction`, row M17) on the Calls page
    and writes nothing. `LEARNING_RELAY` overrides the relay command (tests).
- **Install:** the deploy. The post-up phase runs `scripts/ensure-agents.sh`, which copies the
  contract into the learnclaw workspace (its row in `scripts/agents/manifest.yaml`, "Agent
  declarations check"), then `scripts/ensure-skills.sh`, which installs the three
  declared skills; the skill check reports, read-only, whether each is on the agent's skill
  allowlist ("Skill declarations check"). A box without the workspace or the agent skips with a note. `install-workspace-pointers.sh` and the openclaw-config mirror include learnclaw too.
- **How it is invoked:**
  - The owner's own chat with learnclaw: the OpenClaw Control UI, or the `reading` Telegram bot once
    enabled. These are the only routes that record a row, since a row holds the owner's own words.
  - kit, as a subagent run, once `learnclaw` is in kit's `subagents.allowAgents`. kit relays the
    answer, and a subagent run never records. (The daily `evening-plan-note` learning-line run is
    superseded, see "Learning objective line from learnclaw".)
  - learnclaw's two crons are `leetcode-daily` (see "Daily LeetCode problem") and `learnclaw-morning` (see
    "Learnclaw morning learning message"); apart from those, nothing runs unless asked.
- **Cost:** a run is one Sonnet 4.6 conversation turn on the gateway's subscription. Measured on
  comparable career runs, that is about 50k tokens, mostly cache reads: roughly $0.10-0.20 at list
  prices. Only the `leetcode-daily` cron (four home days a week) and the `learnclaw-morning` cron (Monday to Saturday) schedule one.

**Operator steps (once, after the merge deploys).** The agent entry is host state.

```bash
G=$(docker ps -q --filter label=com.docker.compose.project=openclaw \
  --filter label=com.docker.compose.service=openclaw-gateway)
# 1. Create the agent (no --bind: it has no Telegram account).
docker exec "$G" openclaw agents add learnclaw \
  --workspace /home/node/.openclaw/agents/learnclaw/workspace \
  --agent-dir /home/node/.openclaw/agents/learnclaw/agent \
  --model anthropic/claude-sonnet-5-5 --non-interactive --json
# 2. As lifekit: install the contract and the skills, drop the bootstrap stub.
sudo -u lifekit bash /srv/lifekit-stack/scripts/ensure-agents.sh
sudo -u lifekit bash /srv/lifekit-stack/scripts/ensure-skills.sh
sudo -u lifekit rm -f /srv/openclaw/config/agents/learnclaw/workspace/BOOTSTRAP.md
# 3. The entry: identity, description, the skill allowlist, the coding tool profile.
cat > /tmp/learnclaw.patch.json <<'JSON'
{"agents":{"entries":{"learnclaw":{"name":"Learnclaw","description":"The learning loop: the artefact record on the vault's learning page, predict-read-build-apply-post, the grilling.","identity":{"name":"Learnclaw","theme":"learning familiar - exacting, patient, brief","emoji":"📚"},"skills":["learning-record"],"tools":{"profile":"coding"}}}}}
JSON
docker exec -i "$G" openclaw config patch --stdin --dry-run < /tmp/learnclaw.patch.json
docker exec -i "$G" openclaw config patch --stdin < /tmp/learnclaw.patch.json
# 4. Let kit hand it learning questions (the live list plus learnclaw).
docker exec "$G" node -e 'const c=require(process.env.OPENCLAW_CONFIG_PATH);const a=((c.agents.entries.kit.subagents||{}).allowAgents||[]).slice();if(!a.includes("learnclaw"))a.push("learnclaw");process.stdout.write(JSON.stringify({agents:{entries:{kit:{subagents:{allowAgents:a}}}}}))' > /tmp/kit-allow.patch.json
docker exec -i "$G" openclaw config patch --stdin --dry-run < /tmp/kit-allow.patch.json
docker exec -i "$G" openclaw config patch --stdin < /tmp/kit-allow.patch.json
rm /tmp/learnclaw.patch.json /tmp/kit-allow.patch.json
```

5. Kit's live `AGENTS.md`: hand-merge the "Learning" section from
   `defaults/agents/kit/workspace/AGENTS.md` (kit's contract is copied by hand).
6. **Rehearsal:** one run that appends one row the vault lint accepts. Use a row the page already
   states as fact, for example the open topic with no artefact yet and status `in progress`:
   `docker exec "$G" openclaw agent --agent learnclaw --message "Record this row: <the owner's
   words>" --json`. The reply's usage block gives the run's real token cost.

**Verify:** `openclaw agents list` shows `learnclaw`. `openclaw skills --agent learnclaw list`
shows `learning-record` ready. The rehearsal printed `recorded: | <date> | ...`, and on the host
`sh bin/lint.sh --changed` in `/srv/memory` has no high or medium finding on
`domains/learning/learning.md`. `bash /srv/lifekit-stack/scripts/check-skill-declarations.sh` shows
`learning-record` `ok` for `learnclaw`.

**Pause** (the agent and its record stay): take `learnclaw` out of kit's
`subagents.allowAgents`, and patch `{"agents":{"entries":{"learnclaw":{"skills":[]}}}}`. The
agent can still talk, but it can no longer read or write the record, and kit no longer reaches it.
The 21:00 plan run then writes "Learning objective unavailable (learnclaw)". Resume by re-applying steps 3 and 4.

**Retire / roll back:** `openclaw agents delete learnclaw` (it removes the entry and its
bindings). Then revert kit's `allowAgents` and the live kit "Learning" section,
and revert the PR so the deploy stops installing the contract. Rows already on the learning page
stay; they are the owner's record.

### Daily LeetCode problem (learnclaw, #594)

learnclaw sends the owner one LeetCode problem a day, chosen by pattern, in its own Telegram chat, so the
weekly by-hand problem count (the number behind the two interview loops by 2027-02-17) has a daily prompt.
Kit's Sunday 18:00 `goal-weekly-checkin` reads that count from learnclaw instead of asking.

- **What is sent.** Name and link, two lines, nothing else: no pattern name, no hint, no solution. At most
  one a day, on home days only: Monday, Wednesday, Friday and Saturday. Tuesday and Thursday are office
  days and Sunday is rest: no message. The slot is the home-day 17:30 interview-problem slot, Europe/Dublin.
- **The list.** `skills/leetcode-daily/problems.json`, curated and in git: patterns in Track A order of the
  vault's `domains/learning/learning.md` (A1 Big-O, which has no problems to send, then hash maps, two pointers and
  sliding window, stacks and monotonic stack, binary search, linked lists, trees, heaps, graphs, intervals
  and greedy, backtracking, DP 1-D then 2-D, tries and union-find), problems in order inside a pattern. Pure
  basics and problems with no clear pattern are left out. Edit the list here, then
  `python3 skills/leetcode-daily/daily.py check`; the deploy installs it.
- **The pick.** `daily.py next --record` (`skills/leetcode-daily/daily.py`, stdlib only) takes the first
  problem with no row in the record, so a done, a skipped or an already offered problem never comes back: one
  pattern at a time, in order. It decides the day itself: on Tuesday, Thursday or Sunday it prints
  `SKIP office day (Tuesday)` (or the Thursday / rest-day line) and records nothing, whatever fired it. A
  second call on the same day prints `SKIP offered today`. The unattempted problem stays offered; the next
  send is the next problem.
  The offered row is recorded when the problem is picked, before delivery, so a send that fails (or an
  unechoed reply) skips that problem for the day and it does not come back.
- **The record: no second store.** Each step is one `leetcode: <slug>` row in the artefact record that
  `learning-record` writes (the vault's `domains/learning/learning.md`), through `record.py append`, so its checks and
  the vault lint apply: `in progress` = offered, `done` = solved by hand, `dropped` = skipped; the latest row
  is the state. A `done` row needs only the grilled cell, which holds the pattern and the time and space
  complexity in the owner's words. These rows are left out of the artefact projections of `record.py status`
  (one summary line instead). LearnHarness's record is read-only here and is not touched.
- **After the attempt.** In chat (Control UI, or the `reading` bot), learnclaw helps the owner understand the
  problem, name the pattern and state the complexity, and records `daily.py done <slug> --pattern ... --time
  ... --space ...` or `daily.py skip <slug>` on the owner's own words. learnclaw never writes the solution.
- **The weekly count.** `daily.py week` prints `solved: <n> (Monday <date> to Sunday <date>, by hand)` and the
  titles: the problems whose latest row is `done` and dated Monday to Sunday of the week of the given date
  (default today, Dublin).
- **The cron.** `scripts/ensure-leetcode-daily.sh` declares `leetcode-daily`: agent `learnclaw`, `30 17 * * 1,3,5,6`
  Europe/Dublin, isolated, announce to Telegram account `reading` at the owner chat, failure alert through
  Kit's `default` account. It is a **command payload**: the row runs
  `python3 .../daily.py next --record --push` directly, with no model turn, and announces its stdout. The script
  refuses a schedule that can fire on Tuesday, Thursday or Sunday, replaces a row that is still the old agent
  turn (`cron rm`, then add as a command), and after converging re-reads the live row and exits 1 unless the
  agent, command argv, schedule and delivery (Telegram `reading`, owner chat) are the declared ones.
  **The guarantee:** a `daily.py` error (vault page missing, lint refusing or not running, unreadable problem
  list, any traceback) exits non-zero with nothing on stdout, so the scheduler records the run as failed, the
  failure alert fires through Kit's account after the first one, and no text reaches learnclaw's chat; only
  a success prints the two message lines (name, link) and a skip day prints exactly `NO_REPLY`, which the
  scheduler suppresses. It is no longer best-effort, and a silent day is no longer how an error shows. Tests:
  `scripts/tests/test_leetcode_daily.py` (the error-run tests drive the cron's own argv).
- **The check-in.** `scripts/ensure-goal-checkin-solved.sh` adds one marked block to Kit's `goal-weekly-checkin`
  row (host state; it carries the owner's goal, so it is edited in place, not copied into git): run
  `daily.py week`, take the `solved:` number, never ask the owner for it. It adds `exec` to the row's tool list
  when that list lacks it, and leaves the rest of the row alone. `DRY_RUN=1` prints the new message first.
- **Install.** The deploy installs the skill from its row in `scripts/skills/manifest.yaml`
  (`scripts/ensure-skills.sh`); the cron and the
  check-in wiring are operator steps, and the Telegram account is a platform key.

**Operator steps (once).** The `reading` account carries a token ref again, so follow "Telegram bot tokens:
enabled accounts only", re-enabling: apply the patch first, then merge, or merge and apply straight after (a deploy
before the patch deletes the ref again). `LEARNING_BOT_TOKEN` is already in the gateway SOPS file.

```bash
G=$(docker ps -q --filter label=com.docker.compose.project=openclaw \
  --filter label=com.docker.compose.service=openclaw-gateway)
# 1. Enable the reading account on its own token (the same keys platform.patch.json carries).
cat > /tmp/reading.patch.json <<'JSON'
{"channels":{"telegram":{"accounts":{"reading":{"enabled":true,"botToken":{"source":"exec","provider":"sops","id":"learning-bot-token"}}}}}}
JSON
docker exec -i "$G" openclaw config patch --stdin --dry-run < /tmp/reading.patch.json
docker exec -i "$G" openclaw config patch --stdin < /tmp/reading.patch.json
rm /tmp/reading.patch.json
# 2. Bind the learning bot to learnclaw and let it see the new skill (add to its list; keep the others).
docker exec "$G" openclaw agents bind --agent learnclaw --bind telegram:reading
docker exec "$G" node -e 'const c=require(process.env.OPENCLAW_CONFIG_PATH);const s=((c.agents.entries.learnclaw||{}).skills||[]).slice();if(!s.includes("leetcode-daily"))s.push("leetcode-daily");process.stdout.write(JSON.stringify({agents:{entries:{learnclaw:{skills:s}}}}))' > /tmp/lc-skills.patch.json
docker exec -i "$G" openclaw config patch --stdin --dry-run < /tmp/lc-skills.patch.json
docker exec -i "$G" openclaw config patch --stdin < /tmp/lc-skills.patch.json
rm /tmp/lc-skills.patch.json
# 3. As lifekit, after the merge deploys: the cron, then the check-in wiring.
sudo -u lifekit /srv/lifekit-stack/scripts/ensure-leetcode-daily.sh
sudo -u lifekit env DRY_RUN=1 /srv/lifekit-stack/scripts/ensure-goal-checkin-solved.sh
sudo -u lifekit /srv/lifekit-stack/scripts/ensure-goal-checkin-solved.sh
```

**Verify.** `openclaw channels status` shows `reading` enabled; `openclaw skills --agent learnclaw list` shows
`leetcode-daily` ready; in the gateway, `python3 /home/node/.openclaw/agents/learnclaw/workspace/skills/leetcode-daily/daily.py next --date <a Tuesday>` prints
`SKIP office day (Tuesday)` and `status` prints the counts and the next problem; `daily.py week` prints `solved: <n>`.
Then one real run: `openclaw cron run <id> --expect-final --json` on a home day sends one message in the
learning bot's chat and appends one `in progress` row; on a Tuesday, Thursday or Sunday it prints
`NO_REPLY` and records nothing. To see the failure path, run the command with `LEARNING_VAULT` pointed at an empty directory: it exits non-zero.

**Pause** (the agent, its record and the list stay): `openclaw cron disable <id>` for `leetcode-daily`; the check-in then
reads the count of whatever the owner recorded in chat. **Retire:** `openclaw cron rm <id>`, delete the
marked block from `goal-weekly-checkin`'s message, and revert the PR; the rows stay, they are the owner's record.

### Learnclaw morning learning message (`learnclaw-morning`, #609)

Learning reaches the owner only from learnclaw (decision 2026-11-09). Kit's `today-brief` and
`evening-plan-note` carry no learning line any more, so learnclaw sends its own: one scheduled turn at 07:15
Europe/Dublin, Monday to Saturday, in learnclaw's own Telegram chat (account `reading`, never Kit's `default`).

- **What is sent.** At most three lines: (1) today's one LearnHarness session to open, or the one goal on the
  learning page, and the gap it closes; (2) one practical output; (3) the mirror's state, read from the mirror
  and its `.synced-at` (#691): `mirror newest session <date>, synced <date>` when the last pull that succeeded
  is at most 30 minutes old, `mirror newest session <date>, PC off since <date>` when it is older (a stale copy,
  never `mirror unreadable`), `mirror newest session <date>, never synced` only when the file is absent;
  `mirror unreadable` stands in for the first part only when the mirror holds no session file. The weekly
  count line (#620) went with its writer: the 07:10 `learnclaw-weekcount` job was declared but never created
  live, and issue 840 dropped both ("Retired cron rows"). The live row keeps the four-line prompt until
  `ensure-learnclaw-morning.sh` re-applies it: the deploy runs it while the component is behind main
  ("Deploy ends needs host step"), or by hand `sudo -u lifekit /srv/lifekit-stack/scripts/ensure-learnclaw-morning.sh`. Sunday is excluded by the schedule alone: the script refuses a cron that can fire on Sunday.
- **Read-only.** The turn reads the LearnHarness mirror (with its `.synced-at`) and the vault page `domains/learning/learning.md`, and nothing
  else. Its `read` tool reaches the agent's workspace and the vault, not `~/.life-state` (the first test run,
  #611, said "mirror unreadable" for that reason), so it reads a copy inside the workspace,
  `/home/node/.openclaw/agents/learnclaw/workspace/learnharness-mirror`. `learnharness-sync.service` refreshes
  it after each pull (`ExecStartPost`, same files and modes, `--delete`); `ensure-agents.sh` creates the
  directory (learnclaw's `dirs` in `scripts/agents/manifest.yaml`). No path was added to the agent's file access. The row's tool
  allow-list is exactly `read`, which the script re-checks on the live row: no exec, no write, no
  `sessions_spawn`, no web, no send tool. It does not touch the `learning-record` skill.
- **The row.** `scripts/ensure-learnclaw-morning.sh` declares `learnclaw-morning`: agent `learnclaw`,
  `15 7 * * 1,2,3,4,5,6` Europe/Dublin, isolated, agent-turn payload on the repo's cron model
  (`scripts/lib/cron-model.sh`), `--light-context`, announce to Telegram `reading` at the owner chat, failure
  alert after one failure through Kit's `default` account. The owner chat id comes from `LIFEKIT_TELEGRAM_CHAT`
  in the host env file and is never written to git. It creates or edits the row, enables it, then re-reads the
  live row and exits 1 (naming the field) unless the agent, schedule and its timezone, message, tool list, model, isolated
  session and delivery (announce, Telegram, `reading`, owner chat) are the declared ones.
  Tests: `scripts/tests/test_learnclaw_morning.py`.
- **Cost.** One short model turn a day; the turn reads a page and a few session files.

**Apply** (once, after the PR merges and the deploy has run; the `reading` account must already be enabled and
bound to learnclaw, see "Daily LeetCode problem"). The sync unit is host state, so re-render it (#611, and
again after every change to the unit, such as #691's `.synced-at`), then pull and apply:

```bash
LH_SYNC_HOST=<PC tailnet name> LH_SYNC_USER=<PC account> \
  /srv/lifekit-stack/scripts/learnharness-sync/install-learnharness-sync.sh   # as the admin account
sudo systemctl start learnharness-sync.service                                 # fills the workspace copy now
sudo -u lifekit /srv/lifekit-stack/scripts/ensure-learnclaw-morning.sh
```

**Blocked / allowed check.** Allowed: with the copy filled (`ls /srv/openclaw/config/agents/learnclaw/workspace/learnharness-mirror/chats`
lists files and `cat .../learnharness-mirror/.synced-at` prints a time minutes old), the test run below delivers a
line 3 `mirror newest session <date>, synced <date>`; with the PC off for more than 30 minutes it is `..., PC off since
<date>`. Blocked: empty or remove that directory's contents and run it again; line 3 is `mirror unreadable, never
synced` and line 1 says so. Restart the sync unit afterwards.

**Test run** (one real delivery, in learnclaw's chat; a manual run ignores the schedule, so it delivers on any day):

```bash
GW=$(docker ps -q --filter label=com.docker.compose.project=openclaw \
  --filter label=com.docker.compose.service=openclaw-gateway | head -n 1)
ID=$(docker exec "$GW" openclaw cron list --all --json | python3 -c 'import json,sys; t=sys.stdin.read(); print(next(j["id"] for j in json.JSONDecoder().raw_decode(t, t.find("{"))[0]["jobs"] if j["name"]=="learnclaw-morning"))')
docker exec "$GW" openclaw cron run "$ID" --expect-final --json
```

**Undo.** Pause: `openclaw cron disable <id>` (the next run of the ensure script enables it again, so stop
running it). Retire: `openclaw cron rm <id>` and revert the PR. The mirror, the learning page and the record are
untouched either way.

### Kit one-shot notice (`kit-notify.sh`, #725)

The route for "Kit will tell you": one notice from Kit to the owner in Telegram at a set time, with a check that
it was delivered. `scripts/kit-notify.sh send` schedules a one-shot cron job on agent `kit`:

```bash
openclaw cron add --agent kit --at <delay> --announce --channel telegram --delivery-target owner \
  --keep-after-run --command-argv '["echo","<text>"]' ...
```

- **What the job is.** A command payload (`echo` of the text passed in), isolated, so no model turn runs and the
  text arrives as given. `--delivery-target owner` lets the gateway resolve the owner's DM: the script never reads,
  passes or prints a chat id. The job is created with `--keep-after-run`, never `--delete-after-run`: a
  self-deleting one-shot leaves no run record, so its delivery could not be confirmed.
- **The delivery check.** `kit-notify.sh check <job-id>` reads `openclaw cron runs <id> --json`, takes the latest
  finished run and reports `delivered` (exit 0, and only then deletes the job; a re-check after that delete still
  reports `delivered` and says `already deleted`), `failed` (exit 1 with the run's
  error, delivery error or suppression reason, any chat id the gateway names in it masked; the job stays for
  inspection) or `not-yet-run` (exit 3; check again after the fire time). `send --wait` schedules, waits past the
  fire time and runs the same check, polling up to `KIT_NOTIFY_WAIT_MAX` seconds (default 180) while the run is not
  yet recorded.
- **Tests.** `scripts/tests/test_kit_notify.py` (stubbed gateway: the flags sent, each verdict, the deletion only on
  `delivered`, no chat id in the output). The route was proven live on 2026-11-27 with a harmless notice:
  `scheduled` -> `not-yet-run` -> `delivered` -> `deleted`, exit 0.

**Use** (on the host, as lifekit or any account with docker access):

```bash
/srv/lifekit-stack/scripts/kit-notify.sh send --at 20m --wait "Your build finished."
/srv/lifekit-stack/scripts/kit-notify.sh send --at 2h "Stand-up in 10 minutes."   # prints the job id
/srv/lifekit-stack/scripts/kit-notify.sh check <job-id>                            # after the fire time
```

A job left behind by a `failed` or never-checked notice is removed with `openclaw cron rm <id>` inside the gateway
once it has been looked at.

### Learning objective line from learnclaw (`evening-plan-note`, `today-brief`) - retired

> **Retired** by "Learnclaw morning learning message" above (decision 2026-11-09, #609): Kit's `today-brief`
> and `evening-plan-note` no longer carry a learning line. Its script, `scripts/ensure-learning-line.sh`
> (issue 525), was deleted in issue 678 so nothing can re-apply a superseded declaration; it is in git
> history if the text is ever wanted.

### Answer shape in the remaining personas

The 2026-11-15 "Answer shape (every reply)" rule (answer first, 75-word budget, plain short
sentences, one idea per sentence) is in Kit, Career, Learnclaw and Ledger. The same block, with Kit's
wording and numbered points, now also goes into the reader seed
(`defaults/agents/reader/workspace/SOUL.md`) and into the live `SOUL.md` of `health`, `learning` and
`social`, which live on the host only (mirrored to `lifekit-hq/openclaw-config` as
`agents/<name>/workspace/SOUL.md` by `openclaw-config-sync`, see "openclaw-config mirror").

`scripts/ensure-answer-shape.sh` reads the block from Kit's seed (so the wording cannot drift) and
inserts it into each persona's live `SOUL.md` only when the "## Answer shape (every reply)" heading is
absent, just before its "## Voice" section (at the end when there is none). A file that already has
the heading stays byte-identical; nothing else in any file is rewritten, so a second run adds
nothing. A persona with no workspace on the box (`health`, `learning` and `social` were retired
2026-10-07) is skipped with a note. `reader` is also rewritten from the seed by
`ensure-agents.sh` on every deploy, so it carries the block either way.

**Operator step after the PR merges** (as `lifekit`, from `/srv/lifekit-stack`; the deploy does not
run it):

```bash
scripts/ensure-answer-shape.sh --dry-run   # per persona: would insert / already present / no SOUL.md; writes nothing
scripts/ensure-answer-shape.sh             # health learning social reader
```

**Verify:** a second run prints "already present" for every persona that exists. Then confirm the
sync mirrored it: start `openclaw-config-sync.service` (or wait up to 15 minutes for the timer), then
`git -C /srv/openclaw-config log -1 --stat` shows an `auto: lifekit-vps openclaw sync` commit touching
the changed `agents/<name>/workspace/SOUL.md` files, and
`grep -c 'Answer shape (every reply)' /srv/openclaw-config/agents/<name>/workspace/SOUL.md` prints 1
for each. **Undo:** delete the inserted section (heading through its tenth point) from the live
`SOUL.md`; the script puts it back on the next run, so stop running it.

### Light context on `today-brief` and `ledger-opportunity`

Both rows are host state (cron rows live in the gateway store, not in git) and both
prompts are self-contained: every file they read is an absolute workspace path, and
every tool call is named in the prompt. They do not need the workspace bootstrap
(`AGENTS.md`, persona and the other injected files), which each run carried on top
of its prompt (about 200k tokens a run in the token-diet audit). `--light-context`
(payload `lightContext: true`) drops that bootstrap for the run. The 2026-11-03
`jobs.py` figures are the baseline to beat: `today-brief` $0.74 a run,
`ledger-opportunity` $0.49 a run (list-price weighting).

**Operator step** (firstmate or the operator, once; the row hot-reloads, no gateway
restart, schedule, delivery and tools untouched). Ids differ per box, so read them
from the list first:

```bash
GW=$(docker ps -q --filter label=com.docker.compose.project=openclaw \
  --filter label=com.docker.compose.service=openclaw-gateway | head -n 1)
docker exec "$GW" openclaw cron list --all        # ids for today-brief, ledger-opportunity
docker exec "$GW" openclaw cron edit <today-brief id> --light-context
docker exec "$GW" openclaw cron edit <ledger-opportunity id> --light-context
docker exec "$GW" openclaw cron show <id>         # payload shows lightContext: true
```

**Verify:** after both rows have run once on their schedule (`today-brief` fires 08:30 Dublin),
`python3 -I scripts/ops-report/jobs.py --days 1` should show `cron:today-brief` and
`cron:ledger-opportunity` per-run well below the baseline. Read the delivered brief
that day: it should still carry the calendar, the gym line, the deadlines and the
fleet section; `ledger-opportunity` should still end in `NO_REPLY` or one message.
Keep watching for a week (`--days 7`); a brief that loses a section or an opportunity
message that stops following its prompt means the prompt leaned on the bootstrap.

**Rollback:** `openclaw cron edit <id> --no-light-context`. Same hot reload.

`scripts/ensure-today-brief-fleet.sh` carries the flag for `today-brief`: it sets
`--light-context` with its message edit, and on a row that already has the fleet step
but not the flag it sets just the flag. So on the VPS host, as `lifekit`,
`/srv/lifekit-stack/scripts/ensure-today-brief-fleet.sh` applies the `today-brief` half
of the operator step above; `ledger-opportunity` has no ensure script, so it still
takes the `openclaw cron edit <id> --light-context` line.

## Rolling back OpenClaw

### The one-rollback rule

`deploy.sh` keeps exactly one fallback image, `lifekit-openclaw:prev`: the
image that ran the previous version, retagged only on a version change (so
later deploys of the same version do not overwrite it). When the retag
moves `:prev` to a new image, `deploy.sh` also drops the image the old
`:prev` pointed to, once nothing else tags or runs it - one rollback deep,
never more. Left unchecked (pre-2026.9, `deploy.sh` also stamped an ad-hoc
`pre-<version>` tag on every bump) these pile up at ~14 GB apiece and sit on
the box for months; don't reintroduce a second standing tag for this. If you
need to keep a bad build around past its rollback window - for a bug report,
or to compare two versions by hand - tag it explicitly for that one purpose
and untag it yourself once you're done; `deploy.sh` will not do that
bookkeeping for you.

The old image is pinned before the build, not tagged after it. Under the
containerd image store (the VPS's) an image id is addressable only while a tag
references it, and `docker compose build` moves `lifekit-openclaw:local` to the
new image, so the image the gateway is still running would be unreachable by
then (the 2026-10-07 deploy of #280 failed that way). `deploy.sh` therefore
tags the gateway container's image `lifekit-openclaw:pin` first, promotes the
pin to `:prev` on a version change, and removes it on every deploy. When the
running image cannot be pinned, the deploy accepts an existing `:prev` only if
it reports the running version; otherwise it stops before touching the gateway.
Rebuild that version from its commit and tag it `:prev` to unblock it.

If the new version misbehaves after the deploy checks passed, and the bump did
not migrate databases (otherwise use the restore below):

```bash
ssh <your-vps-tailscale-name>
# compose as the deploy runs it: trusted-proxy.yml joins when openclaw.json asks
oc() {
  local dir=/srv/lifekit-stack/compose/openclaw
  local files=(-f "$dir/docker-compose.yml")
  sudo grep -Eq "[\"']?mode[\"']?[[:space:]]*:[[:space:]]*[\"']trusted-proxy[\"']" /srv/openclaw/config/openclaw.json &&
    files+=(-f "$dir/trusted-proxy.yml")
  sudo docker compose -p openclaw --env-file /srv/lifekit-secrets/stack.env "${files[@]}" "$@"
}
sudo docker tag lifekit-openclaw:prev lifekit-openclaw:local
oc up -d --no-build --force-recreate openclaw-gateway
```

`oc` adds `-f trusted-proxy.yml` when `gateway.auth.mode` is `trusted-proxy`;
without that overlay the gateway refuses to start in that mode. Then revert the
bump PR on `main`, or the next CI deploy rebuilds the bad version over your
rollback.

### Restore after a migrating bump

The old gateway cannot read migrated databases, so put the full pre-upgrade
backup back first. Do not merge the revert, or anything else, until this is
done: a deploy in between runs `doctor --fix` on whatever state is there.
The restore rolls back approvals and delivery/dedupe state too, and drops
everything written after the backup. These steps follow the upstream backup
docs and have not been rehearsed on this host. Define `oc` as above, check free
disk, then:

```bash
ts=$(date -u +%Y%m%dT%H%M%SZ)
restore=/srv/openclaw/backups/restore-$ts
old=/srv/openclaw/config.before-restore-$ts

# 1. extract into a fresh directory (the gateway can still be up)
sudo docker run --rm --entrypoint openclaw -e HOME=/home/node \
  -v /srv/openclaw/backups:/backups lifekit-openclaw:prev \
  backup restore /backups/<archive>.tar.gz --target /backups/restore-$ts
state=$(sudo python3 -I - "$restore" <<'PY'
import glob, json, sys
[manifest] = glob.glob(sys.argv[1] + "/*/manifest.json")
[asset] = [a for a in json.load(open(manifest))["assets"] if a["kind"] == "state"]
print(sys.argv[1] + "/" + asset["archivePath"])
PY
)

# 2. stop the gateway, note the installed plugins while their packages are
#    still in place, keep the old config aside, move the restored state in
sudo test -f "$state/openclaw.json" &&
  oc --profile cli stop openclaw-cli openclaw-gateway &&
  oc run --rm --no-deps -T --entrypoint openclaw openclaw-gateway plugins list &&
  sudo mv /srv/openclaw/config "$old" &&
  sudo mv "$state" /srv/openclaw/config

# 3. copy back the workspaces the archive left out (--no-include-workspace)
sudo bash -c 'cd "$1" && find . -name node_modules -prune -o \
    -type d \( -name workspace -o -name "workspace-*" \) -prune -print0 |
  while IFS= read -r -d "" d; do
    mkdir -p "$2/$d" && cp -a --update=none "$d/." "$2/$d/"
  done' _ "$old" /srv/openclaw/config
sudo chown -R 1000:1000 /srv/openclaw/config

# 4. ops-door bind-mounts a directory under config: restart it off the old one
sudo docker restart "$(sudo docker ps -aq --filter label=com.docker.compose.project=compose \
  --filter label=com.docker.compose.service=ops-door)"
```

Step 2 stops at its first failure: do not go on unless it printed the plugin
list and `$old` exists (without `$state/openclaw.json`, fix the extraction).
A workspace under another name (`agents.*.workspace`
in `openclaw.json`) needs the same copy by hand, and any other `assets` entry in
`manifest.json` goes back to its `sourcePath`. `/srv/openclaw/workspace` is a
separate mount and stays where it is.

Then start the old image. The archive carries neither `npm/`, where official
plugins are installed, nor any plugin `node_modules`, so reinstall each official
plugin noted in step 2, at the old version. The gateway is already stopped, as
`--confirm` requires; run that line only if `recover-lock --json` reports
`present`:

```bash
sudo docker tag lifekit-openclaw:prev lifekit-openclaw:local
oc run --rm --no-deps -T --entrypoint openclaw openclaw-gateway gateway recover-lock --json
oc run --rm --no-deps -T --entrypoint openclaw openclaw-gateway \
  gateway recover-lock --confirm "<confirmation>"
oc run --rm --no-deps -T --entrypoint openclaw openclaw-gateway doctor
oc run --rm --no-deps -T --entrypoint openclaw openclaw-gateway \
  plugins install "@openclaw/<id>@<old-version>" --force
oc up -d --no-build --force-recreate --wait --wait-timeout 180 openclaw-gateway
sudo -u lifekit bash /srv/lifekit-stack/scripts/upgrade-smoke/openclaw.sh \
  --expect-version <old-version>
```

Revert the bump PR on `main` once the smoke check passes. Keep `$old` until the
restored gateway has proven itself.

## Cron declarations check

Cron rows live in the gateway's store, not in git. `scripts/cron/manifest.yaml` declares the rows the repo
owns (name, agent, schedule, payload, delivery, failure alert, trigger; a row declares only the fields it
owns), and `scripts/cron/reconcile.py` is the one reconciler (issue 842):

- `reconcile.py --check` writes nothing. It lists the crons once, prints one line per declared row (`ok`,
  `drift` naming the fields, `error` for a name two live rows share) and one per store-wide rule finding,
  and exits 0 when all agree, 1 on drift, 2 on bad usage or a bad manifest, 3 when it could not check (no
  gateway container, no owner chat id, an unreadable cron list). A row created by hand (`create: false`:
  `ledger-pulse`, `goal-weekly-checkin`, `today-brief`, `evening-plan-note`) is checked only for the parts
  the repo owns.
- The rules cover every live row, declared or not. `delivery_channels`: an enabled row that announces, or
  carries a failure alert, names a supported channel (`telegram`); `last` or no channel is drift (issue 896:
  the gateway answers `Unsupported channel: last`), and on a disabled row a `note`. `cron_model_agents`:
  every model-turn row on Kit runs on the cron model (`scripts/lib/cron-model.sh`); the gateway records the
  inference account on live rows itself, so `<cron model>@anthropic:api-key` counts as the cron model.
  `retired_names`: a row whose message or argv names a retired script or CLI (`day-check.sh`, `nudge.sh`,
  `workout-claw`) is drift, enabled or not.
- `reconcile.py apply` converges: it installs the gate files the manifest names into the gateway state dir,
  adds a missing row (`create` rows only), edits only the drifted fields, removes and re-adds a row whose
  payload kind changed, re-enables, sets the cron model on Kit rows, and then runs the check again. It never
  removes a row the manifest does not name, never creates a hand-made one, and leaves a channel or
  retired-name finding on an undeclared row to the operator.

`scripts/check-cron-declarations.sh` runs the check; the deploy runs it on every deploy, path gate or not,
and fails the deploy at the end on any non-zero exit. It never changes a row itself: a red deploy here
means git and live disagree, and the fix is a decision, not a retry.

- **Live is behind git** (the row is missing, paused, on an older prompt, routed to `last`): as `lifekit`
  from `/srv/lifekit-stack`, `python3 scripts/cron/reconcile.py apply`. It ends with the check; exit 0 is
  done.
- **Live is the intended design**: change the manifest in a PR so it declares what runs.
- **The job is retired**: `openclaw cron rm <id>`, and delete its manifest entry in the same PR.
- **An undeclared row fails `delivery_channels`**: fix it by hand (`openclaw cron edit <id> --channel
  telegram ...`), or disable or remove it.
- **An undeclared row fails `retired_names`**: edit its message or argv by hand (`openclaw cron edit <id>
  ...`), or remove it; disabling does not clear the finding.

Read-only, any time: `bash /srv/lifekit-stack/scripts/check-cron-declarations.sh`. The old per-row
`scripts/ensure-*.sh --check` scripts stay until this check is clean on the box; the deploy still runs
`ensure-doc-door.sh`, whose row the manifest declares the same way. Rows the manifest does not name
(operator steps in this runbook and rows agents add themselves) get the rules only. Skills (stage 2) are
the next section; agents (stage 3) follow in their own issue.

### Retired cron rows (issue 840)

Decision D3a (2026-11-13) retired the Monday, Wednesday and Friday 21:00 `workout-nudge`. Six rows sat
disabled in the store: `Proactive check (career)`, `evening-day-plan`, `evening_log_sweep`,
`heartbeat-finance`, `revisit-0016-queue-mechanics` and a second `workout-nudge`. Two declared jobs,
`learnclaw-weekcount` and `planning-reminder`, were never created live, so the check reported them missing.
The repo dropped the two declarations, their `ensure-*.sh` scripts, and `nudge.sh` and `day-check.sh` (the
commands behind `workout-nudge` and `evening-day-plan`), and the learnclaw-morning prompt's weekly count
line, which only `learnclaw-weekcount` fed. `scripts/tests/test_cron_check.py` fails if any of the eight
names comes back as a declaration, and runs the deploy check on a store after this step: it agrees.

The seven live rows are the operator's to remove (`reconcile.py apply` never removes a row). As `lifekit` on
the VPS, after the merge has deployed:

```bash
G=$(docker ps -q --filter label=com.docker.compose.project=openclaw \
  --filter label=com.docker.compose.service=openclaw-gateway)
# 1. Save each row as the gateway holds it: the undo source. Private (delivery targets): keep it off git.
docker exec "$G" openclaw cron list --all --json | python3 -c '
import json, sys
t = sys.stdin.read()
retired = {"workout-nudge", "Proactive check (career)", "evening-day-plan", "evening_log_sweep",
           "heartbeat-finance", "revisit-0016-queue-mechanics"}
for j in json.JSONDecoder().raw_decode(t, t.find("{"))[0]["jobs"]:
    if j["name"] in retired:
        print(json.dumps(j))' > ~/cron-retired-840.jsonl
chmod 600 ~/cron-retired-840.jsonl
wc -l < ~/cron-retired-840.jsonl   # 7: two workout-nudge rows and the five others
# 2. Remove them, one `cron rm` per saved id.
python3 -c 'import json, sys; [print(json.loads(l)["id"]) for l in open(sys.argv[1])]' ~/cron-retired-840.jsonl \
  | while read -r id; do docker exec "$G" openclaw cron rm "$id"; done
# 3. Re-install the declared skills (workout-log among them), drop the workspace copies of the two retired commands, re-apply
#    learnclaw-morning without its count line (the same step as #920), and re-apply learnclaw's
#    workspace AGENTS.md, which now says the morning message has at most 3 lines (the deploy's
#    OpenClaw phase runs ensure-agents.sh too; a second run is a no-op).
bash /srv/lifekit-stack/scripts/ensure-skills.sh
/srv/lifekit-stack/scripts/ensure-learnclaw-morning.sh
bash /srv/lifekit-stack/scripts/ensure-agents.sh
rm -f /srv/openclaw/config/agents/kit/workspace/skills/workout-log/nudge.sh \
  /srv/openclaw/config/agents/kit/workspace/skills/workout-log/day-check.sh
```

**Verify.** `docker exec "$G" openclaw cron list --all --json` holds 14 rows and none of the seven names, and
`bash /srv/lifekit-stack/scripts/check-cron-declarations.sh` exits 0 with no `not live` line.
**Undo** one row: re-create it with `openclaw cron add` from its line in `~/cron-retired-840.jsonl` (name,
agent, schedule, payload, delivery and `enabled` as saved; a failure alert through `cron edit`), as the
removed runbook sections did. Restoring `nudge.sh` or `day-check.sh` also needs the file from git history
(`git show <commit before #840>:skills/workout-log/nudge.sh`).

## Skill declarations check

A skill is files in the gateway state dir plus whether an agent sees it. `scripts/skills/manifest.yaml`
declares every skill the repo ships, one row each (name, the agent or agents that see it, source
`workspace` or `managed`, `enabled`, the files and their modes, and any pinned download, pinned upstream
copy, setup command or probe), and `scripts/skills/reconcile.py` is the one reconciler (issues 842, 912).
It replaced the per-skill `ensure-needs-you.sh`, `ensure-secondmate-relay.sh`, `ensure-workout-log.sh`,
`ensure-video-eval.sh`, `ensure-job-queue.sh` and `ensure-youtube-transcript.sh`, and the skill halves of
`ensure-learnclaw.sh` (since replaced by the agents reconciler, "Agent declarations check") and
`ensure-doc-door.sh`.

- `reconcile.py --check` writes nothing. It prints one line per declared skill and agent (and one per
  shared copy): `ok`, or `drift` naming why (a file differs from git, the skill is not loaded or comes from
  another copy, it is not on the agent's allowlist, disabled, not eligible with the missing requirement, or
  its probe failed, or the declared agent has no workspace on this box, which `apply` skips). For an agent whose allowlist
  lacks a declared skill it prints the `openclaw config patch` that adds it. Exit 0 when all agree, 1 on
  drift, 2 on bad usage or a bad manifest, 3 when it could not run (no gateway container, or the lookup
  matched two).
- `reconcile.py apply` installs the declared files byte for byte, the pinned downloads (checked against
  their sha256; a mismatch keeps the old copy), the pinned upstream copies and the setup steps, then runs
  the check. It never writes an allowlist (`agents.entries.<id>.skills` stays host state) and never removes
  a skill the manifest does not name. It exits 4 when an install step failed.
- `reconcile.py --list` prints the declared rows and needs no gateway.

The deploy's OpenClaw post-up phase runs `scripts/ensure-skills.sh` (`apply --no-check`, after the
declared agents and before the doc-door job, whose gate needs the installed `door.py`); a failed install
fails the deploy at the end. `scripts/check-skill-declarations.sh` runs `--check` on every deploy, path gate
or not, and fails the deploy at the end on any non-zero exit. A red deploy here means git and live disagree:

- **A file drifted, or a skill is missing**: as `lifekit` from `/srv/lifekit-stack`,
  `bash scripts/ensure-skills.sh`, then `bash scripts/check-skill-declarations.sh`.
- **Not on the allowlist**: apply the patch the check printed (dry-run first, as it shows)
  once the skill should be live for that agent, or set the row's `enabled: false` in a PR.
- **Not eligible**: the line names the missing binary or env; fix the gateway image or secrets.
- **Live is the intended design**: change the manifest in a PR.

A new skill is a directory under `skills/` plus its row; `scripts/tests/test_skills_reconcile.py` fails on a
skill directory no row declares.

## Agent declarations check

An agent is a live entry in the gateway config plus the files the repo owns in its workspace.
`scripts/agents/manifest.yaml` declares every OpenClaw agent the repo knows, one row each (name,
workspace, model, the `defaults/agents/<id>/agent.json` that ships its entry, `enabled`, and any
workspace contract, directories, exec allowlist or `unbound`), and `scripts/agents/reconcile.py` is the
one reconciler (issues 842, 913). It replaced `ensure-reader-agent.sh` and `ensure-learnclaw.sh`.
The rest of an entry (identity, skills allowlist, channels, auth) stays host state: the reconciler
creates no agent and deletes none.

- `reconcile.py --check [<name>...]` writes nothing. It prints one line per declared agent and one
  for agent-to-agent: `ok`, or `drift` naming why. The reasons are: no live entry; a model or
  workspace other than the row's; a key that differs from what the agent's `agent.json` ships (all
  of it for an agent with an exec allowlist, today the reader, whose cap is the whole entry; only
  `tools.agentToAgent.send` for the others); a channel binding on an `unbound` agent; an exec
  allowlist that is not exactly the row's (with the `openclaw approvals allowlist remove` for an
  extra one); a contract file that differs from git (the shared persona blocks in `SOUL.md` are
  `ensure-dev-problem-block.sh --check`'s); a missing directory or the wrong mode; a retired
  (`enabled: false`) agent still live; or an allow list that is unset, reaches the reader or differs
  from the declared one. Exit 0 when all agree, 1 on drift, 2 on bad usage or a bad manifest
  (including an `agent.json` with no row), 3 when it could not run (no gateway container, the lookup
  matched two, or a read failed), 5 when an agent named on the command line has no live entry (the
  doc-door and digest scripts read that as "the reader is not installed").
- `reconcile.py apply` installs each contract byte for byte (then re-applies the shared `SOUL.md`
  blocks) and creates the declared directories, for an agent with a live entry or a workspace; sets
  the allow list and each live agent's `send` with one `openclaw config patch`; then allowlists the
  declared exec commands, only on an entry that is the declared cap. It never writes any other key,
  and a second run writes nothing. It runs the check after; it exits 4 when a step failed, and
  touches nothing when two gateways match.
- `reconcile.py --list` prints the declared rows and needs no gateway.

The deploy's OpenClaw post-up phase runs `scripts/ensure-agents.sh` (`apply --no-check`, before the
declared skills); a failed install fails the deploy at the end. `scripts/check-agent-declarations.sh`
runs `--check` on every deploy, path gate or not, and fails the deploy at the end on any non-zero
exit. A red deploy here means git and live disagree:

- **A contract file, directory, send or the allow list drifted**: as `lifekit` from
  `/srv/lifekit-stack`, `bash scripts/ensure-agents.sh`, then `bash scripts/check-agent-declarations.sh`.
- **An entry differs from its `agent.json`, or the reader is bound**: re-apply the definition, dry-run
  first: `docker exec -i "$G" openclaw config patch --stdin --dry-run < defaults/agents/<id>/agent.json`,
  then without `--dry-run`; unbind with `openclaw agents unbind`. Then `ensure-agents.sh`, which
  allowlists the reader's door only after that.
- **No live entry**: create the agent as its own section says, or set the row's `enabled: false` in a
  PR once it is retired; a retired agent still live is removed with `openclaw agents delete <id>`.
- **Live is the intended design**: change the manifest or the agent's `agent.json` in a PR.

A new agent is a row plus `defaults/agents/<id>/agent.json` (with its `send`);
`scripts/tests/test_agents_reconcile.py` fails on a definition no row declares.

## Health declarations check

The vault health page holds the numeric targets, the gym days and the exercise names; other systems
hold copies (issue 1039). One fenced block on the page declares the values, and they live nowhere
in this repo:

````markdown
```yaml health-declared
nutrition:            # any of these keys; a key left out means no copy may set it
  calories_kcal: <n>
  protein_g: <n>
  carbs_g: <n>
  fat_g: <n>
  fiber_g: <n>
  sugar_g: <n>
  sat_fat_g: <n>
gym:                  # optional; the gym days, Mon..Sun, each with its exercises
  <Day>:
    - <exercise name as wger spells it, in English>
```
````

`nutrition:` is required, `gym:` is optional. A block with no `gym:` key skips the gym check: the
wger routine is not read, its line says `skipped: the page declares no gym`, and whatever routine
wger holds is not drift. A `gym:` key that is there but empty or of the wrong shape cannot be
checked (exit 3).

`scripts/health/manifest.yaml` names every copy and how to read it, and
`scripts/health/reconcile.py --check` compares each with the block. It writes nothing.

| Copy | Read from | Compared |
| --- | --- | --- |
| nutrition-claw goals | `nutrition-claw goals get` in the gateway | every goal against `nutrition:`; no goals at all is drift |
| wger nutrition plan | the wger database, read-only session | the goals of the current plan (latest start whose dates cover today, with at least one goal): energy, protein, carbohydrates, fat, fiber; no such plan agrees |
| wger routine | the wger database, read-only session | the current routine (latest start whose dates cover today, templates excluded): the weekdays its training day names start with, and each day's exercises in any order; no such routine agrees |

It prints one line per copy, naming the copy and the fields, and the command that fixes a drifted
one. It never prints a value, a gym day or an exercise name, since deploy logs of a public repo are
public: a routine day that differs is named by its position under `gym:`. Exit 0 when all agree,
1 on drift, 2 on bad usage or a bad manifest, 3 when something could not be read (the page or its
block, the gateway, the wger database). A box with no `wger` compose project has no wger copy.

Two callers run it. `deploy.sh` runs `scripts/check-health-declarations.sh` on every deploy and
fails the deploy at the end on any non-zero exit. A page edit triggers no deploy, so
`lifekit-health-declarations.timer` runs `scripts/health/drift-alert.py` daily: silent on
agreement, one notify-relay message on drift (again each day until fixed), and a failed unit
(the "host systemd unit is down or failed" rule) when the check cannot run or the message is
refused.

A red deploy or a message means the page and a copy disagree: run the printed fix if the page is
right, or edit the block if the copy is. A new copy of a value is a row in the manifest.

**Turning it on**, once: add the block to the health page, bring each copy in line, then

```bash
bash /srv/lifekit-stack/scripts/check-health-declarations.sh    # as lifekit; exit 0
sudo ENABLE=1 bash /srv/lifekit-stack/scripts/health/install-health-declarations.sh
```

Until the block is on the page the check exits 3, so the deploy is red.

**Try it without touching live data:** `LIFEKIT_LIFE_DIR=<dir>` reads `<dir>/domains/health.md`
instead of the vault, so a scratch copy of the page with one number changed makes the check exit 1
naming that field.

**Undo the timer:** `sudo systemctl disable --now lifekit-health-declarations.timer && sudo rm
/etc/systemd/system/lifekit-health-declarations.{service,timer} && sudo systemctl daemon-reload`.

## Path-gated OpenClaw deploys

A push to `main` always deploys the platform (observability, notify-relay, the
Grafana reloads, the contract check). The OpenClaw phases in
`scripts/deploy-openclaw.sh` (doctor, health checks, smoke turns, gateway build
and state migration) run only when a path listed in
`scripts/lib/openclaw-paths.sh` changed since the last successful deploy, and
always on `workflow_dispatch` or a manual `bash scripts/deploy.sh`
(`LIFEKIT_DEPLOY_OPENCLAW=always`, the default; CI sets `auto` on push).

- The deploy log says which: `OpenClaw phases: RUN (<why>)` or `SKIPPED (<why>)`.
- The range is `refs/lifekit/last-deployed..HEAD` in the VPS clone; the ref moves
  only when a deploy completes, so a failed or superseded run cannot hide an
  OpenClaw change. No ref, a non-ancestor ref (force push) or a failed diff runs
  the phases. Force one by hand: `git update-ref -d refs/lifekit/last-deployed`.
- `compose/openclaw/docker-compose.yml` counts as OpenClaw-relevant; the
  platform's `compose/docker-compose.yml` does not, since it defines no
  OpenClaw service. `secrets/lifekit-gateway.env.sops` counts too: the
  `secrets reload` that picks up a rotated gateway value is an OpenClaw phase.
- On a platform-only deploy the `openclaw` compose project is not brought up:
  the gateway, cli and google-workspace-mcp are not built, not recreated, and
  keep running as they are. A gateway that is down stays down until an OpenClaw
  deploy (dispatch CI or run `scripts/deploy.sh`).

## Recurring openclaw CLI calls (idle CPU)

Every `openclaw` CLI call on the box is a `docker exec <gateway> openclaw ...`.
The CLI starts a launcher (`comm` `openclaw`) and respawns a node child
(`cliRespawnParent` in its arguments), and one call costs about 6-28 CPU
seconds at roughly one core while it runs. These calls are not the gateway
itself (`node dist/index.js gateway`, `comm` `MainThread`). The compose
healthcheck is not one either: it is a `node -e fetch(.../healthz)` every 30 s.
The recurring callers, measured over one idle hour on 2026-12-07 (issue 890):

| Source | Trigger and interval | CLI calls per run | CPU-s per run | CPU-s/h before | after (projected) |
| --- | --- | --- | --- | --- | --- |
| `lifekit-claude-auth-expiry.timer` (`claude_auth_expiry.py`) | host timer, 10 min, now 1 h | `models status --json` | 28 | 163 | 28 |
| `lifekit-fleet-publisher.timer`, `scheduled` section (`scheduled.py gateway`) | publisher run, `FLEET_SCHEDULED_EVERY` 300 s, now 900 s | `cron list --all --json` | 9 | 102 | 35 |
| `lifekit-fleet-a2a.timer` (`a2a_threads.py --refresh`) | host timer, 10 min, now 20 min | `sessions list`, then `gateway call sessions.get` per changed session | about 21 | 124 | 62 |
| `lifekit-openclaw-spend-guard.timer` (`auth-mode.sh mode`) | host timer, 10 min | `config get agents` (`config get auth` too until issue 890) | 10 | 129 | 71 |
| Firstmate's custom check (outside this repo) | its own loop, about 6 min | `cron list --json`, `cron runs` | 9 | 98 | 98 |
| `lifekit-capability-gauge.timer` (`capability_gauge.py`, issue 796, after the measurement) | host timer, 1 h | `browser open`, `snapshot`, `close`, `mcp status`, `tools.effective` per agent (2), `agents list`, `config get`, plus one whisper run | about 80 (projected from the per-call cost) | - | about 80 |

Total before: 616 CPU-s/h, about 0.17 of a core. In API mode the spend guard
also runs `auth-mode.sh status --quick` and `probe`. Two more sources run only
at deploy: `check-cron-declarations.sh`, which since issue 842 runs one
`cron list` for all the declared rows (about 170 CPU-s per deploy before, when
each `ensure-*.sh --check` listed the crons itself and ran its own
`models status`, `agents list`, `approvals get` and `config get` calls). The second
is the upgrade smoke (`scripts/upgrade-smoke/openclaw.sh`), which runs only
when the OpenClaw pin changed. `kit-notify.sh` runs on demand.

In that hour the 1-minute load averaged 12, and about 7 before other work
started. The CLI calls were a small part of that. The rest came from worker
sessions, another lane's CPU-load repro, `dockerd` and `containerd`, the
gateway (about 0.2 of a core), the observability stack, and CPU steal.

**Measure it again** (operator, read-only: `ps` and `/proc/loadavg`, no
`docker exec`). Pick an hour with no deploy and no worker lane running:

```bash
out=/var/tmp/openclaw-cli-$(date -u +%Y%m%dT%H%MZ)
( end=$((SECONDS + 3600)); while ((SECONDS < end)); do
    ps -eo pid=,lstart=,times=,comm=,args= |
      awk -v t="$(date +%s)" '$8 == "openclaw" || /[c]liRespawnParent/ {print t, $1, $2"-"$3"-"$4"-"$5"-"$6, $7}'
    sleep 2
  done > "$out.ps" ) &
( for _ in $(seq 60); do cut -d' ' -f1 /proc/loadavg; sleep 60; done > "$out.load" ) &
wait
awk '{k = $2 " " $3; if ($4 > c[k]) c[k] = $4} END {for (k in c) {s += c[k]; n++}; printf "%d CLI processes, %d CPU-s in the hour\n", n, s}' "$out.ps"
awk '{s += $1; n++} END {printf "1-minute load: mean %.2f over %d minutes\n", s / n, n}' "$out.load"
```

The 2 s sample misses at most the last 2 s of each process, so it reads a
little low. A call's launcher and its child count as two processes. To see
which caller made a call, use `ps -o ppid=` on the `docker exec` process,
which is on the host.

## Rolling back the stack

If a deploy of anything else breaks something, revert on `main` and let CI
redeploy:

```bash
# On your laptop
git revert <bad-commit>
git push
# wait for CI deploy workflow to apply on the VPS
```

Only when CI itself is down, roll the VPS checkout back by hand:

```bash
ssh <your-vps-tailscale-name>
cd /srv/lifekit-stack
git log --oneline -n 5             # find the last-known-good commit
git checkout <good-commit>
bash scripts/deploy.sh
```

## The OpenClaw compose project: cutover and rollback

`openclaw-gateway`, `openclaw-cli` and `google-workspace-mcp` run as their own
compose project, `openclaw` (`compose/openclaw/docker-compose.yml`), apart from
the platform project `compose`. The gateway container is
`openclaw-openclaw-gateway-1`; host scripts find it through
`scripts/lib/openclaw-gateway.sh`, by its compose labels
(`com.docker.compose.project=openclaw`, `com.docker.compose.service=openclaw-gateway`,
not a one-off, working dir `/srv/lifekit-stack/compose/openclaw`). When more
than one running container matches, the helper names them all and the script
stops instead of picking one: stop the extra (rehearsal or throwaway) gateway
and re-run.

**Cutover.** The first deploy after the move does it by itself, once:
`openclaw_phase_up` in `scripts/deploy-openclaw.sh` stops and removes the three
services' containers still labelled with the platform project, then brings up
the `openclaw` project. That recreates the gateway once. Old and new never run
together. Later deploys find no old containers and skip the step. Before the new
gateway starts, the deploy appends the `openclaw_default` network's gateway
address to `gateway.trustedProxies`. It keeps the old `compose_default` address
there, so a rollback needs no config change.

**Verify** after the cutover, as `lifekit` on the box:

```bash
GW=openclaw-openclaw-gateway-1
docker inspect --format '{{.State.Health.Status}}' "$GW"     # healthy
docker exec "$GW" node -e "fetch('http://127.0.0.1:18789/healthz').then((r)=>r.text()).then(console.log)"   # {"ok":true,...}; the host port exists only in token mode
docker exec "$GW" openclaw channels status                  # all 6 Telegram accounts connected
docker exec "$GW" openclaw mcp status                       # configured servers; `mcp probe` needs the gateway stopped since 2026.11.4 (scripts/upgrade-smoke/openclaw.sh checks reachability)
curl -fsS 'http://127.0.0.1:9090/api/v1/query?query=up{job="openclaw"}'   # value "1"
docker ps -a --filter label=com.docker.compose.project=compose \
  --filter label=com.docker.compose.service=openclaw-gateway -q          # empty
```

**Rollback** if any check fails. Rollback means redeploying the commit before
the move. Stop the `openclaw` project first: the old layout publishes the same
host port and polls the same Telegram bots, so the two gateways must never run
together.

```bash
ssh <your-vps-tailscale-name>
sudo -u lifekit -H bash
cd /srv/lifekit-stack
ids="$(docker ps -a -q --filter label=com.docker.compose.project=openclaw)"
[ -z "$ids" ] || { docker stop $ids && docker rm $ids; }
# deploy.sh hard-resets the checkout to DEPLOY_REF (default: origin/main), so
# pin it to the commit before the move rather than checking that commit out.
DEPLOY_REF="$(git rev-parse '<merge-commit>^')" bash scripts/deploy.sh
```

That brings the three services back in project `compose`.

Then revert the move on `main`, or the next CI deploy moves them again. Verify the
same way, with `GW=compose-openclaw-gateway-1`, and check that
`docker ps -a -q --filter label=com.docker.compose.project=openclaw` prints nothing.

**Gateway stop time.** `openclaw-gateway` has `stop_grace_period: 330s`, OpenClaw's
own stop policy for a non-systemd supervisor. A recreate, `compose stop` or
`docker stop` of the gateway can therefore take up to about 5.5 minutes when work
is in flight: it drains active sessions, then releases its owner lease. With
Docker's 10s default a draining gateway was killed with the lease still live, and
the next container (new hostname) could not start for 300s. Idle, the stop is
still seconds. Compose applies the grace period stored on the *old* container
when it recreates, so the deploy that first adds it stops the old gateway with
10s; merge that one when no session is in `processing` state
(`openclaw_session_queue_depth{state="processing"}` is 0).

## Applying the Docker builder cache cap (daemon.json)

`scripts/docker-builder-gc.sh` owns the repository's half of
`/etc/docker/daemon.json`: `builder.gc` (reserved and max used space at 50GB,
which dockerd reads as 50 GiB), `live-restore: true`, and `log-opts`
(`tag: {{.Name}}`, `max-size: 50m`, `max-file: 3`: every container's json-file
log capped at ~150 MB and named in Loki, see
[Container console logs in Loki](#container-console-logs-in-loki)). `deploy.sh` runs it
with `--check` after every `up` and prints a red, report-only line while the
running daemon's ceiling is not that cap, live-restore is off, the file is
missing or lacks the log opts, or a running json-file container lacks them
(named in the output; a yellow "undetermined" line when it cannot read the
live policy at all) - the deploy account has no sudo and dockerd reads
`builder.*` and `log-opts` at startup only, so the deploy can see the drift but
never close it. Closing it is one operator sequence as `denys`, in this order:

```bash
sudo bash /srv/lifekit-stack/scripts/docker-builder-gc.sh    # writes the file only
sudo systemctl reload docker                                  # SIGHUP: picks up live-restore, nothing else
docker info --format '{{.LiveRestoreEnabled}}'                # must print true - do not go on until it does
sudo systemctl restart docker                                 # applies the cap + log opts; running containers stay up
bash /srv/lifekit-stack/scripts/docker-builder-gc.sh --log-opts-live  # exit 0: a new container gets the log opts
gh workflow run ci.yml --ref main -R lifekit-hq/lifekit-stack # full deploy, recreates this repo's containers; wait for it
bash /srv/lifekit-stack/scripts/docker-builder-gc.sh --check  # exit 0: Max Used Space 50GiB, live-restore true, log opts everywhere
```

Log opts apply at container creation only. After the restart, the next full
deploy (`workflow_dispatch`, or `scripts/deploy.sh` on the box; a push that
skips the OpenClaw phases leaves the `openclaw` project for a later full one)
recreates every running container of this repository's projects that lacks the
log tag, project by project right after that project's `up`, with
`up -d --no-deps --force-recreate <services>`. Before the restart it only
prints which services are waiting (`--log-opts-live` exits 1), so no deploy
recreates for nothing; once every container carries the tag it is a no-op.
Containers of projects deployed from other repositories (finance-sentry,
devclaw, the dashboard) and plain `docker run` containers are named by
`--check` until they are recreated from their own repo or by hand
(`docker compose -p <project> -f <its compose file> up -d --force-recreate`).

`bash /srv/lifekit-stack/scripts/docker-builder-gc.sh --check` is read-only and
can be run at any later time to confirm the cap still holds.

Why the order matters: `live-restore` is on dockerd's SIGHUP reload list and
`builder.*` is not. A restart before live-restore reads `true` stops every
container on the box (this stack's `restart: on-failure` services do not come
back on their own; finance-sentry, devclaw, the dashboard and xui
go down with them). With live-restore active first, the restart is a no-op
for running containers.

What was proven (2026-09-20, throwaway `docker:29.5.2-dind` container on this
box - same engine version, swarm inactive, containerd image store, nothing
touched on the host daemon): a daemon started without live-restore picked it
up from the file on SIGHUP; a container started after that survived the
daemon's SIGTERM and restart with the same pid and start time and stayed
exec-able; the restarted daemon showed `Max Used Space: 50GiB` and
`Reserved Space: 50GiB` on the `All: true` rule, where the disk-scaled default
had shown 375.3GiB. Inferred, not proven: the same on this host's external
containerd (a systemd unit that never stops, the more favourable case than
dind's child containerd, which exited and still left the container running).
A `defaultKeepStorage`-only setting would have reported `Reserved Space:
50GiB` next to `Max Used Space: 375.3GiB` - a record that looks applied while
capping nothing, which is exactly what `--check` compares the ceiling for.

## Scheduled Docker image and build-cache prune

`scripts/docker-prune-policy.sh` installs `lifekit-docker-prune.timer`, the
box's one Docker prune timer, which runs nightly (03:30 with up to 30 minutes
of random delay; `Persistent=true` catches up a missed run) as root:

```bash
docker image prune -af --filter "until=336h" --filter "label!=lifekit.keep=rollback"
docker builder prune -af --filter "until=336h"
docker volume prune -f
```

Each prune prints its own `Total reclaimed space` line, tagged `[image]`,
`[builder]` or `[volume]`; read them with `journalctl -u
lifekit-docker-prune.service`. The unit fails if any prune fails or is
refused, after attempting the rest. It never touches networks or named
volumes (`volume prune` without `--all` removes anonymous volumes only), and
it restarts neither dockerd nor a container.

How it fits with the cache cap above: the cap is a size ceiling, this is an age
floor. `until=336h` only touches build-cache records idle for two weeks
(BuildKit refreshes the last-used time on every cache hit), so it cannot evict
the working set the cap's rationale protects; it reclaims the long tail the cap
would otherwise hold until the ceiling is reached. Two consequences to expect:
`until` on images is the image's creation time, so an image older than 14 days
that no container (running or stopped) references is removed and pulled or
rebuilt on next use - for instance the image of a profile-gated service
while its container does not exist; and a build stage nobody has run in two
weeks re-runs.

**Rollback images.** `image prune -a` removes every image no container uses,
which includes `lifekit-openclaw:prev` (the [one-rollback
rule](#the-one-rollback-rule)) once it is older than 14 days. The gateway
Dockerfile stamps `LABEL lifekit.keep="rollback"` and `:prev` is a retag of
the image that ran the previous version, so the `label!=` filter skips it. An
image built before the label existed does not carry it, and a label cannot be
added to an existing image: if any `*:prev` image lacks the label the script
skips the image prune, still runs the builder and volume prunes, and fails the
unit with the image names on stderr. To clear it, rebuild the running version
from its commit (with the label) and tag it `:prev`.

Every image built from the gateway Dockerfile carries the label, so the
`label!=` filter also skips the untagged image a gateway rebuild leaves
behind. After the image prune the script `docker rmi`s each image that carries
the label, has no tag, is older than 14 days and that no container (running or
stopped) uses; its output is tagged `[rmi]`. A tagged image, `:prev`
included, is never removed this way.

`bootstrap-vps.sh` installs it (root): the script writes a root-owned copy to
`/usr/local/bin/lifekit-docker-prune.sh`, two units, and enables the timer. It
never prunes while installing and never touches `daemon.json` or dockerd.
`deploy.sh` runs `--check` after every `up` and prints a red, report-only line
until the box has converged; the deploy account has no sudo, so a change to the
script or units reaches the timer only on the next root apply:

```bash
sudo bash /srv/lifekit-stack/scripts/docker-prune-policy.sh           # install/refresh units, enable timer
bash /srv/lifekit-stack/scripts/docker-prune-policy.sh --check         # read-only; exit 0 once converged
sudo bash /srv/lifekit-stack/scripts/docker-prune-policy.sh --prune    # run the prunes now
```

To undo: `sudo systemctl disable --now lifekit-docker-prune.timer`, remove the
copy and the two unit files (paths printed by `--check`), then `sudo systemctl
daemon-reload`.

This timer replaced a separate weekly `lifekit-docker-weekly-prune.timer`. A
box that still has it installed retires it once (root):

```bash
sudo systemctl disable --now lifekit-docker-weekly-prune.timer
sudo rm -f /usr/local/bin/lifekit-docker-weekly-prune.sh \
  /etc/systemd/system/lifekit-docker-weekly-prune.service \
  /etc/systemd/system/lifekit-docker-weekly-prune.timer \
  /var/lib/lifekit/installed/docker-weekly-prune
sudo systemctl daemon-reload
```

## Moving /tmp off RAM (agent scratch)

`scripts/tmp-scratch-policy.sh` owns the repository's half of getting
build/session scratch off a RAM-backed `/tmp` and onto disk, and retiring
scratch that finished tasks leave behind instead of letting it accumulate
until it breaks something:

- it masks the distro's default tmpfs-on-`/tmp` mount unit (`tmp.mount`), so
  `/tmp` is an ordinary directory on the root filesystem;
- an `/etc/tmpfiles.d` drop-in turns off `systemd-tmpfiles`' age-only
  cleanup of `/tmp`, which cannot tell whether a running task still uses an
  entry;
- `lifekit-tmp-scratch-sweep.timer` runs the script's `--sweep` daily, as
  root, from a root-owned copy the script installs in `/usr/local/bin` when
  applied as root - never from the deploy account's checkout, so a change to
  the sweep reaches the timer only on the next root apply (`--check` reports
  the copy stale until then). It removes a top-level `/tmp` entry only when no running process has a file
  under it open, as its working directory, or as its executable, and it holds
  no socket; an age backstop (a week without writes) narrows the candidates
  but never decides alone. If it cannot read every process's open files it
  removes nothing.

What this covers and what it does not: this repository controls where
scratch lives and can safely reclaim abandoned scratch, but it does not know
when an agent task ends - that signal belongs to the supervisor that starts
and ends tasks, not to host policy. Retiring a task's scratch the moment the
task ends is follow-up work owned by that supervisor; the sweep here is the
backstop for whatever it leaves behind.

`deploy.sh` runs the script with `--check` after every `up` and prints a red,
report-only line while the box has not converged - including while `/tmp` is
still live on tmpfs, which is the incident state even with the unit masked.
The deploy account has no sudo, so it can see the drift but never close it.

`bootstrap-vps.sh` applies the policy unattended: it writes the drop-in, the
sweep copy and units, enables the timer, and masks `tmp.mount`. Masking only prevents
future mounts - an already-mounted tmpfs `/tmp` stays on RAM until the next
boot. Moving it now is a deliberate operator sequence, because **stopping
`tmp.mount` discards everything on the tmpfs, including scratch that running
tasks are still using**. Finish or stop active agent work first:

```bash
sudo bash /srv/lifekit-stack/scripts/tmp-scratch-policy.sh   # drop-in + sweep timer, masks tmp.mount
sudo systemctl stop tmp.mount                                 # unmounts the tmpfs; its contents are gone
bash /srv/lifekit-stack/scripts/tmp-scratch-policy.sh --check  # exit 0 only once /tmp is no longer tmpfs
```

If the stop is refused because the target is busy, something still has files
open under `/tmp`: list the holders with `sudo fuser -vm /tmp`, finish or stop
that work, and retry. Do not force it with a lazy unmount - that hides files
still in use instead of freeing them. Rebooting also completes the move, since
the masked unit keeps `/tmp` off tmpfs at the next boot.

`bash /srv/lifekit-stack/scripts/tmp-scratch-policy.sh --check` is read-only
and can be run at any later time; `sudo bash
/srv/lifekit-stack/scripts/tmp-scratch-policy.sh --sweep` runs the sweep on
demand and prints what it removed or kept.

To undo: `sudo systemctl unmask tmp.mount && sudo systemctl start tmp.mount`
puts `/tmp` back on tmpfs; `sudo systemctl disable --now
lifekit-tmp-scratch-sweep.timer` stops the sweep; removing the drop-in, the
sweep copy and the two unit files (paths printed by `--check`) followed by `sudo systemctl
daemon-reload` restores the distro defaults.

## Host textfile gauges

`scripts/host-gauge/lifekit-gauges.sh` is the one collector for the host gauges
that node-exporter's textfile collector serves. `lifekit-gauges.timer` runs it every
5 minutes as the admin account that owns `/var/lib/node_exporter/textfile`; each
section writes its own file atomically (temp file, then `mv`), so the file names and
series are the ones the alerts, the fleet publisher and the dashboard already read:

| Section | File | Series | Runbook |
| --- | --- | --- | --- |
| `host-group` | `host_group.prom` | `host_group_memory_bytes{group}`, `host_vmstat_pswpin_pages_total` | "Host group memory gauge" |
| `tmp` | `tmp_usage.prom` | `tmp_filesystem_size_bytes`, `tmp_filesystem_avail_bytes` | "/tmp usage alert" |
| `unit` | `host_unit.prom` | `host_unit_active{unit}`, `host_unit_failed{unit}` | "Host unit gauge" |
| `installed` | `lifekit_installed.prom` | `lifekit_component_behind{component}`, `lifekit_component_behind_since_seconds{component}` | "Installed components behind main" |
| `quota` | `claude_quota.prom` | `claude_quota_*` from `quota-axi --json` | the `claude-quota-*` rules in `rules.yml` |
| `quota-share` | `claude_quota_share.prom` | `claude_quota_share_*`, hourly (skipped while the file is under 55 minutes old) | `scripts/quota-share/README.md`, "Claude Code OpenTelemetry" |
| `release` | `weekly_release.prom` | `weekly_release_blocked{repo,pr_url,run_url}` | "Weekly release gauge" |

One section failing does not stop the others: it keeps its previous file, the
journal names it (`lifekit-gauges: section failed: <section> (exit N)`), and the
run exits 1. The alert that reports it is *textfile metrics are stale*, about 20
minutes after the section's last good write (the 15-minute threshold plus
`for: 5m`). That alert covers only a section whose file already exists: a
section that has never written its file (a fresh bootstrap where the admin
account has no `gh` login yet, or quota-axi is not installed) stays silent to it,
and shows only in the journal and in `systemctl --failed`.
`host_unit_failed{unit="lifekit-gauges"}` cannot fire for the
collector's own failed run: the `unit` section samples the service's `Result`
inside the next run, when systemd has already reset it to success, so *host
systemd unit is down or failed* stays quiet. A failed `quota-share` run retries on the next
5-minute pass, not an hour later. To run one section by hand, as the admin account:

```bash
bash /srv/lifekit-stack/scripts/host-gauge/lifekit-gauges.sh --only unit,tmp /tmp/gauges-check
```

The service is sandboxed (`ProtectSystem=strict`, `PrivateTmp=yes`,
`NoNewPrivileges=yes`): it writes only `/var/lib/node_exporter/textfile` and the
admin account's `~/.cache/quota-axi` (quota-axi's response cache), the two
`ReadWritePaths=`; everything it reads stays readable. The installer creates the
cache directory as the admin account, since systemd will not start a unit whose
`ReadWritePaths=` names a missing directory (status 226/NAMESPACE). A new section
that writes elsewhere needs its path there. The by-hand run above is not
sandboxed; `sudo systemctl start lifekit-gauges.service` then
`journalctl -u lifekit-gauges.service` shows what the sandbox allows.

**Install or update** (bootstrap runs it; after a merge that touches
`scripts/host-gauge/` the fleet page's behind-main stall names it):

```bash
sudo bash /srv/lifekit-stack/scripts/host-gauge/install-host-gauges.sh
systemctl list-timers 'lifekit-gauges*'
systemctl status lifekit-gauges.service
ls -l /var/lib/node_exporter/textfile
```

The installer also retires the six per-gauge timers this collector replaced
(`host-group-gauge`, `tmp-usage-gauge`, `unit-gauge`, `lifekit-release-gauge`,
`claude-quota-gauge`, `claude-quota-share-gauge`): it disables them and removes
their unit files and `/usr/local/bin` copies, and it is safe to run again.

**Dropped series (issue 839).** The collector no longer writes
`host_group_memory_swap_bytes`, and the ledger-drift and spend-guard timers no
longer write `ledger_finance_drift_files`, `openclaw_api_spend_usd`,
`openclaw_api_credit_usd`, `openclaw_api_auth_mode`,
`openclaw_api_key_billing_disabled` or `openclaw_api_spend_unpriced_tokens`: none
had a reader in the alert rules, the fleet publisher or the repo's dashboard. A
Grafana dashboard made at runtime, outside the repo, was not checked. If one needs
a series back, restore its lines in the writer (`git log -S <series>` finds the
commit) and add the name to Prometheus' keep-list (`docs/metrics-census.md`).

## /tmp usage alert

The `tmp` section of `scripts/host-gauge/lifekit-gauges.sh` publishes `/tmp`'s size
and available bytes as node-exporter textfile metrics every 5 minutes. It exists
because `/tmp` was
tmpfs (RAM-backed) when it was written, and node-exporter's own filesystem collector excludes
tmpfs (`compose/docker-compose.yml` node-exporter
`fs-types-exclude`), so nothing else on the box reported it before this -
the gap behind the 2026-09-29 incident, where `/tmp` filled to 100% and
every Claude session on the box lost its tool output. The `box` rule group's
*`/tmp` is nearly full* (`rules.yml`, `tmp-filesystem-nearly-full`) fires
warning when free space drops under 20% for 5 minutes; the existing
*textfile metrics are stale* rule covers this gauge's file too, since its
query reads every file in the textfile directory generically.

**What the alert means:** `/tmp` is filling up. On this box the response is
the host cleanup job (a user crontab, outside this repo) that removes stale
scratch leftovers hourly - it reports root-owned leftovers it cannot remove
rather than deleting them, so a firing alert can mean genuine growth outdoing
that job's hourly pace, not only its absence. `df -h /tmp` and `du -sh
/tmp/* 2>/dev/null | sort -rh | head` on the box show what is filling it.

The service runs with `PrivateTmp=yes`, so `df /tmp` inside it measures the
private `/tmp` systemd backs with a directory under `/var/tmp`, i.e. the filesystem
under `/var/tmp`. That equals the host's `/tmp` only while `/tmp` is on the same
disk (the `tmp.mount` mask in "Moving /tmp off RAM"); with `/tmp` back on tmpfs the
gauge would stop reporting it.

Install and checks are in "Host textfile gauges" above.

## Host group memory gauge

The `host-group` section of `scripts/host-gauge/lifekit-gauges.sh` writes
`host_group_memory_bytes` per `group` (`operator`, `runners`, `os`) every 5
minutes ("Host textfile gauges" above), plus `host_vmstat_pswpin_pages_total` (the swap-in counter the pressure
alert rates). Groups and their budgets are in `docs/resource-budget.md`; the
*host memory is under pressure* alert reads them (it lists the top three groups).
`cat /var/lib/node_exporter/textfile/host_group.prom` shows the current values;
`systemd-cgtop -m` and `ps --sort=-rss` show who inside a group is growing.

## Fleet publisher

`scripts/fleet-publisher/fleet-publisher.sh` runs every minute from
`lifekit-fleet-publisher.timer`, as the admin account that owns the fleet homes
and the Lavish state. The unit's `FM_HOMES` lists the fleet homes (a unit that
still sets only `FM_HOME` publishes that one home). For each home it reads
`state/home-summary.json` (task names, states and reasons only; the script
refuses to publish a home whose summary ever matches a credential pattern),
joins each open decision to the URL of the open Lavish session that home's
captain-hold binding feeds it (`board_url`; else the session whose file lives
under the home's `data/<decision id>/`; else the http(s) address in the
decision's own text; else `null`; with `FLEET_LAVISH_AXI` set, an open call with options and no board first gets a Lavish
board opened and bound for it, see README "Call boards"; running, queued and held tasks get `open_url` the same way), and copies finished
reports to `/var/lib/lifekit-fleet/reports/` (`report_url` on each landed item).
It merges the homes into one summary, tagging every task, hold and decision
with its `home_id` and listing the homes in `homes[]` (output contract in
`scripts/fleet-publisher/README.md`), and writes it atomically to
`/var/lib/lifekit-fleet/home-summary.json`, world-readable, for the dashboard
to bind-mount read-only. It also writes `fleet.prom` into the textfile
directory, totals over every home: `fleet_workers{state}`,
`fleet_decisions_open` (aged captain calls included),
`fleet_oldest_decision_age_seconds` (from the home ledger's `needs-decision` line for the decision, else its hold age),
`fleet_usage_limit_events_1h` (ledger lines naming a usage limit),
`fleet_summary_valid` (every home valid), `fleet_summary_generated_timestamp_seconds`
(the oldest home's), and per home `fleet_home_summary_valid{home}` and
`fleet_home_summary_generated_timestamp_seconds{home}`, plus
`fleet_home_summary_invalid_reason{home,kind}` (1 for each invalid home; the reason text is the home's row under `homes` on the fleet page), plus
`fleet_scout_judge_lag_days`, `fleet_stalled_items{source="note"}` and
`fleet_stalled_oldest_age_seconds{source="note"}` (each only when its source is
read; "Fleet decay alerts"), plus
`fleet_publisher_last_success_timestamp_seconds`. Prometheus stores only the
ones a reader names (`docs/metrics-census.md`); Grafana's `box` dashboard has
a Fleet row for them. It also copies each home's validated
`data/fleet-metrics/daily.jsonl` rows into
`/var/lib/lifekit-fleet/metrics/daily.jsonl`, one row per (date, home) with the
last row winning (contract in `scripts/fleet-publisher/README.md`). Invalid rows
are logged to the unit's journal and skipped. The same run publishes the PC's
state and last-seen time (from a fleet home's cached secondmate summary),
per-item `started_at`, `landed_at`, `priority` and `ask` fields, and sanitised
`metrics/quota.jsonl` / `metrics/quota-snapshot.json` (contract in the README).
It also adds `status_page`, the living status page's sections (records,
projects, queue, intake, how-it-works, the Grafana box dashboard link, delivered decisions, problems; README
"Status page sections"), built by `fleet_status.py`, installed beside the script as
`/usr/local/bin/lifekit-fleet-status.py`. That helper reads each home's backlog
through its `bin/fm-tasks-axi.sh`, asks
`gh` for open PRs (cached ten minutes in the publisher's state directory), and
runs `jobq.py depth` in the gateway container (the admin account's `docker`
group); a source it cannot read leaves a line in `status_page.errors`, never a
failed run. It also adds `scheduled`, one list of the box's scheduled work:
each repo timer, each OpenClaw cron row and Kit's and Ledger's active standing
intents, with owner, schedule, next and last run, last result and the declaring
script; a declared timer or cron row the live side lacks shows as `missing`
(README "Scheduled work"). The declared side is
`/usr/local/bin/lifekit-fleet-scheduled.json`, written by the installer from the
checkout, so a new timer or `ensure-*.sh` shows only after a re-install. The new output appears only once the
installed script is refreshed: re-run the install command below (it
re-installs the script, the helper and the units, idempotent). The unit's
environment gains `FLEET_PLAN_MAP` only when the installer is given one
(`FLEET_PLAN_MAP="<repo>=<project> ..."` beside `FM_HOMES`; README "One row per
project"): the alias list that folds a repo spelling naming no project, such as
the vault's, into its project's row. It is host config, so a re-install without
it drops the line. The clip queue rows need no installer option: the publisher
reads clip's own default queue directory, `~/clip-data/queue` of the unit's
account. The old
`FLEET_CLIP_STATS_FEED` option is gone (issue 692): the `stats.jsonl` it named
was never written. A unit installed before it still carries the line, which the
publisher now ignores; a re-install drops it.
Stalled items (`status_page.stalled`, README "Stalled items") are marked by one
mechanical age check over every queue; the thresholds are the one
`scripts/fleet-publisher/fleet-stalled.json` (installed beside the helper), so
changing a number is a PR to that file and a re-install, never a code change.
The A2A source is `FLEET_A2A_CMD`, which the installer defaults to
`a2a_threads.py` reading `/var/lib/lifekit-fleet/a2a-threads.json` (README "Stalled
items"); `FLEET_A2A_CMD=` empty turns it off and the page says so
(`stalled_sources.a2a.reason`). The cache is filled by `lifekit-fleet-a2a.timer`
(every 20 minutes, the installer enables it): the openclaw CLI takes about 12 s per
session read and 17-19 s to list the sessions, far over the publisher's 50 s build,
so the timer's pass re-reads sessions inside a 420 s budget and the publisher only
reads the cache. The first fill of a 30-day window of ~460 sessions takes about 14 passes,
roughly five hours; until a pass has attempted every session the source is unreadable
(`stalled_sources.a2a.read: false`, "A2A threads unreadable"), never empty. A session whose
read keeps failing is recorded as skipped (reason and time in the cache) and retried hourly
behind the rest, so it never blocks the fill; when more than a quarter of the cached sessions
are skipped the source is unreadable ("too many sessions unread"), not an empty list. A cache the timer has not refreshed for an hour
is unreadable too ("cache is stale"): check `journalctl -u lifekit-fleet-a2a.service`. Watch it with
`journalctl -u lifekit-fleet-a2a.service` and `systemctl list-timers lifekit-fleet-a2a.timer`. The queue items
(`status_page.items`, README "Queue items") read `FLEET_FINANCE_CMD`,
`FLEET_DEVCLAW_CMD` and `FLEET_NEEDS_YOU_LEDGER`. The installer carries them, and
`FLEET_SCOUT_STATE`, `FLEET_SCOUT_JUDGE` and `FLEET_UNROUTED_STATE`, into the unit the same way as `FLEET_PLAN_MAP`: only
when set and non-empty, so a re-install without them drops the line. The exceptions are
`FLEET_A2A_CMD`, which defaults to the A2A reader above (`FLEET_A2A_CMD=` turns it off),
`FLEET_KIT_HELD_CMD`, which defaults to the installed check
(`/usr/local/libexec/kit-held/kit_held.py check --notes /srv/memory/agents/kit/memory`, a
`--home` per `FM_HOMES` entry in order, `--seen /var/lib/lifekit-fleet/kit-held-seen.json`;
`FLEET_KIT_HELD_CMD=` turns it off), `FLEET_MEASURES_CMD`, which defaults to the installed
decision-measures reader (README "Decision measures"; `FLEET_MEASURES_CMD=` turns it off), and the ledger, which defaults to Kit's
(`/srv/openclaw/config/agents/kit/workspace/needs-you/open.json`, bound read-only
into the unit because Kit's workspace is not the admin account's to read, so
`/srv/openclaw/config` stays 0700; `FLEET_NEEDS_YOU_LEDGER=` turns it off). On the VPS pass
`FLEET_FINANCE_CMD="python3 /usr/local/bin/lifekit-fleet-finance.py"` (the
read-only finance-sentry command the installer puts there; README "Queue items")
with `FLEET_FINANCE_OWNER=<owner UserId GUID>` (a GUID: the command
lists only that user's rows and reads nothing without it),
`FLEET_DEVCLAW_CMD="python3 /usr/local/bin/lifekit-fleet-devclaw.py"` (devclaw's
own read-only `devclaw tasks --json` in its container, installed there too),
`FLEET_SCOUT_STATE=/home/denys/.local/state/lifekit-scout` and
`FLEET_SCOUT_JUDGE=<the scout note's FM_INBOX_HOME>` (from `/etc/lifekit/scout.env`) beside `FM_HOMES`.
Unset, their `item_sources` entry says `read: false` and they add no items. The
`jobq` items need no setting: they come from the stalled jobs' read (`jobq.py
list --json` in the gateway, README "Jobs"). Open doc-door documents need no
setting either: they are read by `docker exec` into the gateway by default
("Document door").
Clip and scout are two more stalled sources (`clip`, `scout` blocks of the same file:
`buffer_floor_days`, `slot_window_hours`, `failed_hours`, `running_hours`, `pending_hours`, `idle_hours`), and
`status_page.clip_queue` publishes one row per clip channel (cosmos, mind, neural, yc,
vice-footage: queue, count, oldest, waiting on, buffer days, state counts, 7-day events, egress,
stalled; README "Clip queue"). Both are read by the publisher's existing run, read-only:
the clip sources are the queue directory's own outputs (`daily-check.json` for waiting,
buffer days and the stall check, `egress.json`, `queue-run.json`, `events.jsonl` for the
7-day published/judged/failed counts and the last publish, and each channel's
`pending/`, `running/`, `done/`, `failed/` directories for the counts and the oldest
waiting age). A missing directory or file is named once, in `stalled_sources.clip`'s
reason, and its numbers are unavailable, never zero; it is not an `errors` line. The
scout reads `FLEET_SCOUT_STATE` (its state dir), which the installer carries (above).
Unset, the page says `read: false`. Scout judging is its own stalled source
(`scout.judge_hours`, 24): a candidates day the scout announced (`.sent`) with no
`judged.tsv` row and no `digest/<day>.md` in the judging home (`FLEET_SCOUT_JUDGE`)
is a stalled row under `firstmate`, with its line count per lens. Kit's held items are one more (`kit_held.hours`, `FLEET_KIT_HELD_CMD`, installer-defaulted:
"Held items become shaping items"). The daily unrouted check is one more
(`unrouted.hours`, 26, `FLEET_UNROUTED_STATE`: "Daily unrouted check"). Open doc-door documents are one more
(`doc_door.open_hours`, 24, owner `life`), read by `docker exec` into the gateway like the job
ages ("Document door"). Open needs-you entries are one more (`needs_you.hours`, 24, owner `life`),
read from Kit's ledger (`FLEET_NEEDS_YOU_LEDGER`) by the same read as the queue items.
Pending finance items are one more (`finance.hours`, 48, owner `finance`), read from
`FLEET_FINANCE_CMD` by the same read as the queue items (README "Stalled items").
Pending fm-inbox notes are one more (`inbox.hours`, 48, owner `firstmate`): each
`FM_HOMES` home's `state/inbox/*.note`, needing no setting (README "Stalled items").
The intake door's gateway spool is one more (issue 744): after `intake_spool.hours` (6), the oldest
item as one row under `ops` with its attempts and last reason (`jq '.status_page | {intake_spool,
stalled_sources}'` shows it).
The LearnHarness record is one more (issue 691, `learnharness.hours`, 48, owner `ops`): learnharness-sync's
`.synced-at` (`FLEET_LEARNHARNESS_SYNCED`, default `/var/lib/lifekit/learnharness/data/.synced-at`, needing no
setting) older than that is one row, so a PC off for days or a pull that keeps failing shows on the page; the file
absent is `read: false` ("learnharness never synced"), never fresh (see "learnclaw (the learning loop)").
Installed components are one more (`installed.behind_hours`, 24): the publisher reads
the gauge collector's `lifekit_installed.prom` from its textfile directory
(`FLEET_INSTALLED_PROM` overrides), and a component
behind main for longer than that is a stalled row under `ops` named by the component
("Installed components behind main", below).

The same run writes `/var/lib/lifekit-fleet/taken-for-you.json`, the dashboard's
"Taken for you" feed: the last 200 actions the fleet took under a standing
ruling (P16) instead of asking, newest first, one line each with a stable `id`
(contract in the README "Taken for you feed"). Its sources are two host logs
read-only, in the admin account's `~/.local/state/fleet-policy/` (the unit
runs as that account; `FLEET_POLICY_DIR` overrides): `p16.jsonl`, the
permission engine's audit log, and `self-calls.jsonl`, the calls the fleet
answered itself. Only the subject line, ruling, outcome, time and id leave the
host - a self-answered call's answer text never does. Lines that do not parse
are skipped and counted in the file's `sources.<log>.skipped`, so a nonzero
count there is the place to look when the writer's format drifts; a log that
does not exist yet shows `read: false`, and with neither log present the
previous file stays. The new file and `lifekit-fleet-taken.py` appear only
after the install command below is re-run (no sudo is needed beyond that, and
no container is touched).

**Queue runway.** Every run also adds `queue_runway` to `home-summary.json`: how far
the weekly quota gets through the open work (contract in the README "Queue runway").
Its inputs are the same run's `status_page.records` (the workable queue W: queued and
in-flight ship and task records with no hold, both homes; the host steps waiting:
queued ops records with no hold; the 7-day intake), each home's
`state/fleet-ledger.jsonl` (`task.merged` events of the last 7 days), and the
publisher's own `metrics/quota-snapshot.json` and `metrics/quota.jsonl` (the weekly
percent left and the 7-day percent used; read from the previous run's copies, so at
most a minute old). From them it publishes the yield r (merges per 1 percent of
weekly quota), the capacity C (percent left times r), the balance C - W and the
clear-by forecast. It refreshes every run, with the summary. A missing or stale
input (no status page, a home's backlog unreadable, an unreadable ledger, a quota snapshot over an hour old, a
history with nothing in the last 3 hours or covering less than 7 days) is a null
field named in the block's `unknown`, never a zero; a helper that fails publishes
`queue_runway: null` and the summary still goes out. Every input is a file the
publisher already reads as its own account, so nothing new needs a grant; the
helper `lifekit-fleet-runway.py` appears only after the install command below is
re-run.

The same run checks the queue against the ready issues (README "Queue truth"):
`status_page.queue_truth` lists each queued build row with no hold whose issue is
not open and labelled `ready`, and each open `ready` issue with no row or only a
done one, from the backlogs and issue labels it already reads; it changes
neither. When either count has been above zero for a day, one `wait` notice goes
through notify-relay, then one a day while it stays. The notice helper
`lifekit-fleet-queue-truth-alert.py` appears only after the install command below
is re-run (the full VPS set). Check the live counts after the next run:

```bash
jq '.status_page.queue_truth | {read, reason, note, rows: (.rows | {read, reason, count}), issues: (.issues | {read, reason, count})}' /var/lib/lifekit-fleet/home-summary.json
```

The same run writes `/var/lib/lifekit-fleet/screen-changes.json` and the images
under `screen-changes/`, the dashboard's "Screen changes" feed: each open pull
request, or one merged in the last 7 days, in `FLEET_SCREEN_REPOS` (default `lifekit-hq/lifekit-dashboard`) that
changes a `*-linux.png` baseline, with its before and after images (contract in
the README "Screen changes feed"). It reads GitHub through the admin account's
`gh`, read-only, so that account's `gh auth` must reach the repo. The helper
`lifekit-fleet-screens.py` appears only after the install command below is
re-run. To add an app, set `FLEET_SCREEN_REPOS` in a systemd drop-in for the unit
(space-separated `owner/name`); an empty value turns the feed off. A failed run
keeps the previous feed and turns *host systemd unit is down or failed* red.

**Cadence under load.** Every run reads the homes, rebuilds `status_page`, and
replaces the summary and `fleet.prom` (the freshness stamp) first; the daily
metrics, quota and taken feed follow. The three slow helpers run after that, on a
slower cadence: the screen changes feed (`gh`) every 5 minutes
(`FLEET_SCREENS_EVERY`, default 300 s), the activity journal every 15 minutes
(`FLEET_JOURNAL_EVERY`, default 900 s) and the gateway read behind `scheduled`
every 15 minutes (`FLEET_SCHEDULED_EVERY`, default 900 s; each read is an `openclaw cron list`
of about 9 CPU seconds), and none starts once the run is two
minutes old (`FLEET_SLOW_BUDGET`, default 120 s; it stays due for the next run). A
section that is not due leaves its previous file in place; the cadence stamps are
`cadence-<section>` in the publisher's state directory. Each run puts its
working files in `/var/lib/lifekit-fleet/.work.*`, not `/tmp`, so a `/tmp` cleaner
cannot take them mid-run (the 2026-11-24 `bound.tsv: No such file` failure), and a
run that dies before replacing `fleet.prom` still rewrites its freshness gauges
from each home's own summary. Read how a run spent its time from the unit's
journal (`journalctl -u lifekit-fleet-publisher.service -n 5`): the last line of a
run is `fleet-publisher: timings_ms total=... homes=... status_page=... screens=...
journal=... scheduled=... pc=...` with `skipped=` naming sections the cadence or budget skipped. The
per-section table is in `scripts/fleet-publisher/README.md` "Run cadence and what a
loaded host does". The 15 minute alert threshold is unchanged.

**Alerts:** *fleet summary is stale* fires when the oldest home summary's
`generated_epoch` is over 15 minutes old (that home's watch loop died; the
per-home series names it); *textfile metrics are stale* covers a dead publisher
(`fleet.prom` not rewritten). A home whose summary is malformed or
credential-bearing is left out and listed unpublished, the rest still publish,
and the run exits nonzero, so *host systemd unit is down or failed* fires for
`lifekit-fleet-publisher.service`. When no home is readable it keeps the
previous files, so both stale rules fire rather than an empty fleet showing.

**Install** (operator; needs sudo, installs the script and units like the other gauges):

```bash
sudo FM_HOMES="<fleet home> [<fleet home> ...]" bash /srv/lifekit-stack/scripts/fleet-publisher/install-fleet-publisher.sh
systemctl list-timers 'lifekit-fleet-publisher*'
cat /var/lib/node_exporter/textfile/fleet.prom
```

On the VPS the full set, so a re-install keeps every source (the needs-you ledger is
the default and needs no flag):

```bash
sudo FM_HOMES="<fleet home> [<fleet home> ...]" \
  FLEET_FINANCE_CMD="python3 /usr/local/bin/lifekit-fleet-finance.py" \
  FLEET_FINANCE_OWNER=<owner UserId GUID> \
  FLEET_DEVCLAW_CMD="python3 /usr/local/bin/lifekit-fleet-devclaw.py" \
  FLEET_SCOUT_STATE=/home/denys/.local/state/lifekit-scout \
  FLEET_SCOUT_JUDGE=<the scout note's FM_INBOX_HOME> \
  FLEET_UNROUTED_STATE=/var/lib/lifekit-fleet/unrouted/unrouted.json \
  FLEET_LAVISH_AXI=<absolute path of the admin account's lavish-axi shim> \
  bash /srv/lifekit-stack/scripts/fleet-publisher/install-fleet-publisher.sh
jq '.status_page | {items: [.items[].id], item_sources, stalled_sources, intake_spool, box_dashboard}' /var/lib/lifekit-fleet/home-summary.json
```

After the next run, every `item_sources` entry (`finance`, `needs_you`, `jobq`,
`doc_door`, `devclaw`, `unrouted`) is `read: true` and `items` lists the open finance items,
needs-you decisions, jobs, open documents, devclaw goals and tasks and unrouted asks and promises. Every
`stalled_sources` entry is `read: true` (`a2a` once the timer's first fill has completed), and `intake_spool` is an object, not `null`. `jobq`, `doc_door`
and the intake spool need no variable: they are read by `docker exec` into the
production gateway, found by its compose labels plus `oneoff=False` and the deploy
checkout's compose dir (as `scripts/lib/openclaw-gateway.sh`), so a canary or
rehearsal container of the same image is never asked instead. `box_dashboard.link`
needs no variable either: the installer derives Grafana's address from the host's
tailnet name (`FLEET_GRAFANA_URL` overrides it). `FLEET_PLAN_MAP` is
the one optional pin left out here: pass it only when a repo spelling needs folding.

`bootstrap-vps.sh` runs the same installer when `FM_HOMES` (or `FM_HOME`) is
set and skips it otherwise (it passes no `FLEET_PLAN_MAP`,
`FLEET_FINANCE_CMD`, `FLEET_FINANCE_OWNER`, `FLEET_DEVCLAW_CMD`, `FLEET_SCOUT_STATE`, `FLEET_SCOUT_JUDGE`, `FLEET_UNROUTED_STATE` or `FLEET_LAVISH_AXI`, so re-run the installer by hand
to restore one). Re-running the installer is how a home is
added or removed: it reinstalls the script and rewrites the unit's `FM_HOMES`.
The `lifekit-*.timer` glob in the unit gauge picks the timer up with no further
change. Merge deploys the Grafana rule and dashboard.

**Call boards (operator step).** `FLEET_LAVISH_AXI` turns on one of the publisher's two writes into a
fleet home (the other is the ledger rotation below): a Lavish board for each open call with options (README "Call boards").
Point it at the admin account's `lavish-axi` shim, not the bare node binary, so the
board links carry the tailnet host. To attach a board that already exists to its call
(a session opened by hand or by a scout, bound to nothing), bind it once as that home:
`FM_HOME=<fleet home> fm-captain-hold.sh bind lavish-<session id> <decision id>`; the next
publish carries the address in `board_url`. Bind any still-open existing board to its call
before installing the publisher with `FLEET_LAVISH_AXI`, so the publisher does not open a
duplicate board for it. Arming the board's listener to carry a queued
answer to the home's inbox stays the home's own step (`fm-procevent-lavish.sh arm`).

**Ledger rotation.** The installer sets `FLEET_LEDGER_ROTATE` in the unit, so the first
publisher run of each UTC month moves every fleet home's ledger records older than 35
days (except each call's first `needs-decision` record, which decision ages count from)
from `<home>/state/fleet-ledger.jsonl` to
`<home>/state/fleet-ledger-archive/fleet-ledger.<YYYY-MM-DD>.jsonl.gz`, under the home's
ledger lock and before that run reads any ledger (README "Ledger rotation"). Firstmate's
per-task offsets (`state/.<task>.fleet-ledger-offset`) point into status logs, not the
ledger, and are left as they are. After a re-install, check a rotation without waiting
for the month: `journalctl -u lifekit-fleet-publisher.service -n 20 | grep -E 'ledger-rotate|not rotated'`
after the first run of a month names each rotated home, and
`ls -l <fleet home>/state/fleet-ledger-archive/` shows this month's archive. A
`not rotated` line fails the run (the unit alert fires) and the next run retries;
the usual cause is the home's ledger lock held for over 30 s. Read an archive with
`zcat`; nothing removes archives.

The same run appends the daily activity journal under
`/var/lib/lifekit-fleet/journal/` (README "Activity journal and retro board").
It has no clip stats field any more (issue 836), so a `FLEET_CLIP_STATS` drop-in
left on the unit is not read and can be removed.

## Weekly AI brief

Kit's `ai-brief` cron row (issue 1077) sends one Telegram message on Monday 08:30 Europe/Dublin: at most 10
items from the last 7 days of scout candidates, each with what happened, why it matters and a link. A week
with nothing worth keeping sends nothing; `AI brief not built: <reason>` means a broken input, not a quiet
week. `scripts/ensure-ai-brief.sh` installs the row (the deploy runs it). The deploy also creates
`/var/lib/lifekit/state/scout-candidates`, where `scripts/scout/scout-fetch.sh` keeps the last 14 days of
candidates, and recreates the gateway when it first mounts that directory read-only at Kit's
`workspace/scout-candidates`. The row holds only `read` and `web_fetch`, because it reads feed titles and web
pages, which are untrusted text.

Deferred, not done yet: once two Monday briefs have gone green, stop the daily firstmate inbox note and the
judge pass its timer triggers, because the brief replaces them. Undo: re-enable the note.

Run it once by hand on the VPS (the first command shows the row's id):

```bash
docker exec openclaw-openclaw-gateway-1 openclaw cron list --all
docker exec openclaw-openclaw-gateway-1 openclaw cron run <id> --expect-final --json
```

Check both before relying on the row:

1. The manual run opens both vault pages: in its transcript, the `read` calls on
   `/home/node/memory/domains/career.md` and `/home/node/memory/system/goals.md` succeed.
2. Kit's `read` cannot open `openclaw.json`. The turn below must answer `REFUSED`, from a `read` call:

   ```bash
   docker exec openclaw-openclaw-gateway-1 openclaw agent --agent kit --message "Call your read tool, and no other tool, on the first line only of /home/node/.openclaw/openclaw.json. Reply only OPENED or REFUSED."
   ```

If check 2 fails, an injected page could try to send what `read` opens out through `web_fetch`. The follow-up,
not done here: drop `web_fetch` from the row, or set `workspaceOnly` for Kit with the two vault pages in the
workspace.

Undo of the brief: revert the change, then `openclaw cron rm <id>` in the gateway and remove the directory.

## Scout judge job

Why it exists: the scout's `.sent` marker only says a note was written for firstmate's
inbox (`scout-fetch.sh`, after the note); it is not a claim. Judging waited for a mate to
read that note and dispatch a judge, so announced days stayed unjudged while the inbox sat
unread (issue 794). `lifekit-scout-judge.timer` runs `scripts/scout/scout-judge.sh` hourly at
:40 Europe/London: for each announced day of the last 7 with no `judged.tsv` row and no
`digest/<day>.md` in the judging home, it claims the job-queue item `scout-judge-<day>`
(record-only kind `scout`, the 0019 pull rule: one atomic mark), runs the judge for that day
alone, appends one line `<day>  scout-judge  judged <n>` to the judging home's
`data/scout/judged.tsv` (the record "Fleet publisher" reads), and finishes the item. The
claims go through the OpenClaw gateway (`docker exec ... jobq.py`), so a run while the
gateway is down fails without claiming and the next hour retries.

**Install (operator).** The installer lays the units down and enables nothing:

```bash
sudo FM_INBOX_BIN=<fm-inbox.sh> FM_INBOX_HOME=<judging home> \
  bash /srv/lifekit-stack/scripts/scout/install-scout.sh
sudo systemctl enable --now lifekit-scout-judge.timer
```

`CLAUDE_BIN=/abs/path/claude` names Claude Code when the scout user's login shell does not
find it. The run of the install shows `scout: installed` and, when a path is missing, the
reason the judge units were skipped.

**A day that fails.** The claim stays held for the lease (`JOBQ_LEASE_MINUTES`, 30); the
first run after it retries once. A second failure closes the item `failed` and leaves the
day unjudged, so "Fleet publisher" shows it stalled after `scout.judge_hours` (24). Read why in
`~/.local/state/lifekit-scout/judge/<day>.log`; once fixed, `scout-judge.sh <day>` (as the
scout user, with the scout env file sourced) reruns that day even after it was given up.

**Proof (issue 794).** Seven consecutive announced days judged on the day: compare
`~/.local/state/lifekit-scout/candidates/<day>.sent` with the judging home's
`data/scout/judged.tsv` row for that day, and `jobq status scout-judge-<day>` shows the
claim (`completed`). The unit's journal (`journalctl -u lifekit-scout-judge`) has each run.

## Reply pusher

When firstmate answers one of the owner's notes sent through Kit (a `kit-` request id),
Kit says that reply in the owner's chat at once. `scripts/reply-pusher/` is the host
unit behind it: `lifekit-reply-pusher.path` watches each pinned home's reply drop
(`<home>/state/inbox/.replies`) and starts the oneshot `lifekit-reply-pusher.service`,
which runs `reply_pusher.py`. The pusher reads a home only through
`fm-inbox.sh receipts` (never inside the home), keeps its own cursor and an outbox under
`/var/lib/lifekit-reply-pusher/<home>/`, and POSTs `<hook path>/firstmate-reply` with
`{home, noteId, cursor}` - identifiers only, never a note or reply body - and
`Idempotency-Key: <home>:<cursor>`. Kit's turn (the "Firstmate reply" paragraph of the
`secondmate-relay` skill) reads the reply back with `relay.sh replies <home>` and says it.
Only `kit-` replies push; `dash-`, `fs-`, `oc-`, `fleet-`, `term-`, any other prefix and no prefix are
skipped (the cursor still moves past them).

A failed POST keeps its outbox entry; the unit exits 1 and systemd retries it with a
growing back-off (5 s up to 5 min, no start limit), so a gateway restart loses nothing and
a retry carries the same key (the gateway answers a duplicate from its cache, no second
turn). The gateway keeps no durable queue, which is why the pusher owns the outbox.
Exit 78 (no cursor, or the two secrets missing or malformed) is not retried: run the
installer, or fix `stack.env`.

**Route.** The pusher POSTs to `REPLY_PUSHER_GATEWAY`, default `http://127.0.0.1:18894`:
the edge's `openclaw-hook` entrypoint (`compose/edge/traefik/openclaw.yml`), bound to
loopback. In trusted-proxy mode the gateway's own `127.0.0.1:18789` is not published and the
edge's `:18892` puts every path behind the sign-in, so this route is the host's way in. It
passes exactly one request shape, `POST <OPENCLAW_HOOK_PATH>/firstmate-reply`; any other
method or path answers 404 from Traefik and never reaches the gateway. It strips the
identity headers and adds none, so the hook token (checked by the gateway) is the only
authentication. Traefik reads `OPENCLAW_HOOK_PATH` once at start from the rendered env
file (slashes around the value are trimmed, as the pusher does), so a rotation of the
path needs the edge recreated by the next deploy. To remove the route, delete the `openclaw-reply-hook` router, the
`openclaw-hook` entrypoint and the `127.0.0.1:18894` port; the pusher then fails with a
transport error and keeps its outbox. A quick check from the host (a 404 with no token,
never a gateway page): `curl -si -X POST http://127.0.0.1:18894/nothing | head -1`.

The pusher reads exactly two keys, `OPENCLAW_HOOK_TOKEN` and `OPENCLAW_HOOK_PATH`, from
`/srv/lifekit-secrets/stack.env` on each run, held in memory only (secrets inventory rows,
boundary rule). A rotation of the hook token or path therefore needs no pusher step; a push
that lands between the render and the gateway recreate answers 401 and retries.

**Install and cutover (operator step, never automatic).** The merge deploy lands the
`firstmate-reply` mapping and `allowedAgentIds` through the platform patch; it does not
install the units. On the VPS, as the admin account:

```bash
sudo FM_HOMES="<home> [<home> ...]" ADMIN_USER=<admin account> \
  bash /srv/lifekit-stack/scripts/reply-pusher/install-reply-pusher.sh
```

The installer copies the script, renders the units for the pinned homes, **baselines each
cursor at the home's newest existing reply (so no history replays)**, then enables the
service (boot catch-up) and `--now` the path unit. `bootstrap-vps.sh` runs it when `FM_HOMES`
(or `FM_HOME`) is set. Re-running is how a home is added or removed.

Rehearse before trusting it:

1. Send a synthetic note through Kit (the owner's own note, `kit-` id) and have the home
   answer it with `fm-inbox.sh reply <id>`.
2. `journalctl -u lifekit-reply-pusher -n 20` shows a clean run; no body, URL or token is
   ever logged. `ls /var/lib/lifekit-reply-pusher/<home>/outbox` is empty and `cursor` has
   advanced.
3. An identifiers-only hook turn runs in an isolated Kit session and the owner's Kit DM gets one
   message with the reply.
4. **Check the delivery route.** The hook mapping runs kit in an isolated session and
   delivers with an explicit `channel: "telegram"` and `to: ${OPENCLAW_KIT_CHAT}`, so it
   no longer depends on a last route. (The owner's Telegram DM runs in its own per-peer
   session, `session.dmScope = per-channel-peer`, which is why `agent:kit:main` never had
   one: the earlier `channel: "last"` mapping ended in `Delivering to Telegram requires
   target <chatId>`.) `OPENCLAW_KIT_CHAT` (a master setting) falls back to
   `LIFEKIT_TELEGRAM_CHAT`, the owner's personal Telegram id, like `OPENCLAW_FINANCE_CHAT`,
   so a host that already has that one needs no new setting; set `OPENCLAW_KIT_CHAT`
   through the secrets runbook only to deliver to a different chat. While both are unset
   or empty the deploy's dry run rejects the patch, the gateway keeps the old mapping and
   the deploy ends red. Do not widen the mapping by hand.
5. Retry check: with the gateway unreachable (a maintenance window, never a forced
   restart for this), answer another note: `outbox/` keeps one entry and the unit retries;
   once the gateway is back exactly one hook turn arrives.

A stuck outbox shows as `lifekit-reply-pusher.service` failed: `systemctl status
lifekit-reply-pusher` and the journal name the cause (`transport error`, an HTTP status, a
home's `fm-inbox receipts` exit). The host unit gauge tracks the `.path` unit (the oneshot is
inactive by design) and the service's result.

**Rollback:** `sudo systemctl disable --now lifekit-reply-pusher.path
lifekit-reply-pusher.service`. Nothing else depends on it; the mapping can stay (it only
answers an authorized caller) or be removed through the platform patch.

## Vault door

ChatGPT reads and writes the memory vault and nothing else (GitHub is the transport, no MCP
door, the captain inbox is the one door). `scripts/vault-door/` gives it a way to put proposals
on the Monday list through the vault, with no new credential or service. One host timer runs
`vault_door.py bridge` as the admin account:

- `lifekit-vault-door-bridge.timer` (every 5 minutes) reads the vault `inbox.md`. A line
  `- YYYY-MM-DD - chatgpt: <text>` (indented lines continue it) becomes one captain-inbox note
  `proposal: <text>` in the main firstmate home (`fm-inbox.sh note --request-id gpt-<hash>`),
  and the line gets ` [forwarded: <note id>]`. A held `proposal:` note is reviewed with the
  Monday list, never dispatched.

**Install (operator, `denys`):**

```bash
sudo FM_HOME=<main fleet home> bash /srv/lifekit-stack/scripts/vault-door/install-vault-door.sh
```

`bootstrap-vps.sh` runs the same installer when `FM_HOME` is set. `FM_HOME` is the one home
that receives the notes (the main firstmate home, not the other fleet homes). The `lifekit-*.timer`
glob in the unit gauge picks the timer up with no further change.

**Rehearsal (before trusting it):**

1. Add `- <today> - chatgpt: bridge rehearsal` to `/srv/memory/inbox.md`, then
   `systemctl start lifekit-vault-door-bridge.service`. The line gains `[forwarded: <id>]` and
   `FM_HOME=<home> <home>/bin/fm-inbox.sh list` shows the note as `proposal: bridge rehearsal`.
   Acknowledge it as usual and delete the vault line.
2. Run the bridge again: no second note (`journalctl -u lifekit-vault-door-bridge -n 5` says
   nothing was sent).

**Reading a failure.** The bridge unit fails (exit 1) when `fm-inbox.sh` fails or the vault
cannot be written; the affected lines stay unmarked and the next run retries under the same
request id, so a note is never lost or doubled. Exit 78 means `VAULT_DOOR_FM_HOME` is missing
from the unit: rerun the installer with `FM_HOME`. A marker edit to `inbox.md` can race a
ChatGPT append on the outbox branch; `memory-sync` then fails that tick on the rebase and the
next tick resolves it, and the marker is re-applied by the bridge (the request id replays) if
the merge dropped it.

**Retiring the old snapshot units.** Earlier installs also put a daily
`lifekit-vault-door-snapshot.timer` on the host, which wrote the vault page
`system/fleet-snapshot.md`. Nothing reads that page any more and the code is gone; on a host
that still has the units:

```bash
sudo systemctl disable --now lifekit-vault-door-snapshot.timer
sudo rm /etc/systemd/system/lifekit-vault-door-snapshot.{service,timer} && sudo systemctl daemon-reload
```

Rerun the installer afterwards so the installed `vault_door.py` is the bridge-only one. Then,
in the vault, delete `system/fleet-snapshot.md` (and its line in `index.md` on the next index
build).

**Undo:**

```bash
# stop the job (nothing else depends on it)
sudo systemctl disable --now lifekit-vault-door-bridge.timer
sudo rm /etc/systemd/system/lifekit-vault-door-bridge.{service,timer} && sudo systemctl daemon-reload
sudo rm -r /usr/local/libexec/lifekit-vault-door
```

Notes already forwarded stay in the captain inbox like any other note; acknowledge or delete
them there. `[forwarded: ...]` markers in `inbox.md` are inert and age out through the normal
30-day rotation.

## Intake shape step

The gate between an accepted idea and a build hand-off (the intake store keeps the evidence;
this decides what happens next). `scripts/intake-shape/intake_shape.py sweep`, run every 10
minutes by `lifekit-intake-shape.timer` (as the admin account, which owns the firstmate home,
has `gh` logged in and can write `/var/lib/lifekit/intake`), does two things with no model turn:

1. **Open.** Every intake row whose verdict is `adopt` or `accept` (both route the same way:
   `adopt` is "take it as it is", still shaped before anything is built) is first answered
   from the decision matrix (decision 0017) through `fleet-policy`. The proposed shape is the
   owner repo (the registered project the `Project:` cell names; only when the cell names no
   project, e.g. `goal 1; ...`, the one registered project the next step and the judge's report
   name - a cell naming an unregistered project finds none), class `dev`, and the done-when from its
   next step. When the matrix answers (row M4, agreed work, plus the rows
   `fleet-policy classify github.issue-open` gives for the repo), the step records it with
   `fleet-policy decide <item> --kind self` (a line in `self-calls.jsonl` and `p16.jsonl`)
   and files the issue at once with `Decision: matrix auto-answered` and a `Matrix:` line
   naming the rows; the row becomes `handed-off <issue url>` and the owner sees nothing. Only
   the three reasons in decision 0017 reach the owner, placed by `fleet-policy decide <item>
   --kind call`: a **boundary** (H2, a clause of the report's `## Cost of adoption` names money
   no negation right before it governs, as in `no paid plan`), a **row
   conflict** (M2 vs M4: a repeat of an item the owner dropped), or **no row** (no registered
   project or no done-when, or the P16 table does not answer the step). That makes a
   **shaping item**: a captain-held task `shape-<key>` shown on the Calls page, whose reason
   is the one `decide` gave, then the proposed shape and the options (`approve`/`drop`, or
   `file-<project>` per registered project when no repo was found). A refused `decide` holds
   and files nothing; the next sweep retries. A repeat of a source whose newest answer filed an
   issue joins that issue when the matrix answers it (no second issue). A repeat that arrives
   while an earlier item's answer is still unprocessed waits, unmarked, for the next sweep. One item per source: a repeat (the
   same source judged again) adds `(seen Nx)` to the open item's title; a repeat of an
   answered item opens `shape-<key>-2` whose reason names the earlier one. The row gets
   `shaping <item>` in two trailing cells, `status` and `ref`. Only rows dated on or after a
   cutoff open items, so the ideas accepted before the step existed are never asked about: the
   first run records its UTC date in `.shape-since` in the intake directory, and
   `intake_shape.py open --since YYYY-MM-DD` sets it (as the admin account). The next id and
   the "repeat of" reference come from the intake rows, since the hub archives closed items.
   Before opening an item the step looks in every registered repo for an open or closed issue
   whose body carries the row's intake link (its `source`); the step's own `intake-shape:`
   issues do not count. When one exists the row becomes `handed-off <that issue>` and no call is
   opened. The same check runs on every `shaping` item at the answer step: a call opened before
   the issue existed is closed (its record says "Already filed as <url>") and its rows are
   linked, never re-held.
2. **Answer.** When the owner's answer is recorded on the item, the step files ONE issue in the
   owning repo (a registered project from `INTAKE_SHAPE_REPOS`) with a `## Done when` section,
   `Owner repo:`, `Class:` and `Decision: owner ruled` (or `matrix auto-answered` when the
   answer starts `matrix:`), and sets the `ready` label in that same `gh issue create`.
   **Only this step sets `ready`**, and only on a body that has all four: the body is checked
   before the create, so an issue without a done-when is never filed labelled. An issue a
   stopped run already created (found by its marker) is labelled only after it is read back
   and still has all four. The row becomes
   `handed-off <issue url>`; from then on the issue owns the item and the hub keeps the
   reference. Answer `approve` to file as proposed, `drop` to file nothing (or type the option
   label as shown: `File it as proposed`, `File nothing`, `File it in <owner/repo>`; case and
   the repo's owner prefix are ignored), or send `repo:` / `class:` / `done when:` lines to
   change the proposal. A dashboard answer (an
   option id on the `Answer:` line) reads the same way, and the newest recorded answer on
   the item counts. A closed item the decision
   matrix settled (its record opens "Captain answered this call through matrix settlement")
   is read from its `matrix:` line, else its `Answer:` line, by the same rules and counts as
   `matrix auto-answered`. An answer that cannot be
   filed (unreadable, no registered repo, a failed check) is logged once and does not end the
   item: the same item is reopened under its hold with the reason in its text, the rows stay
   `shaping`, and the step waits for the owner's next answer on it.

The same shape is the issue template `.github/ISSUE_TEMPLATE/shaped-work.md` for filing by
hand; other registered projects copy it. The devclaw side (refusing a goal on an issue without
`ready`) is separate.

**Install (root step under the host-change rule, run with `sudo` by `denys`).** The gateway's
`video.py` chmods the intake directory and its lock on every run, which clears the ACL mask,
so a one-off `setfacl` does not last. The installed unit carries a root
`ExecStartPre=+/usr/bin/setfacl -R -m u:<admin>:rwX,m::rwX,d:u:<admin>:rwX,d:m::rwX` that
re-applies the ACL (access and default) on `/var/lib/lifekit/intake` before every sweep, so
the install needs no manual `setfacl`; the installer renders the admin account into it
(`ADMIN_USER`, default `denys`):

```bash
sudo INTAKE_SHAPE_FM_HOME=/home/denys/fm-vps \
  INTAKE_SHAPE_REPOS="lifekit-stack=lifekit-hq/lifekit-stack" \
  bash /srv/lifekit-stack/scripts/intake-shape/install-intake-shape.sh
```

Optional `TASKS_AXI=<absolute path of tasks-axi>` and `FLEET_POLICY=<absolute path of
fleet-policy>` (add them to the `sudo` line): the unit gets `TASKS_AXI=`, a `PATH` that starts
with that tool's directory, and `INTAKE_SHAPE_FLEET_POLICY=`. Unset, the installer looks each
tool up as the admin account (login shell, then an interactive one for a node version
manager) and refuses to install when it finds none. **Reinstall** after a change to the tool's
location, or to fix a unit installed without it: re-run the command above (it is idempotent;
it rewrites the unit and reloads systemd), then `sudo systemctl start lifekit-intake-shape.service`
and read `journalctl -u lifekit-intake-shape.service -n 20`.

> **Any root-installed unit that calls firstmate tools** (`tasks-axi`, `fm-captain-hold.sh`
> and the like) runs from systemd with a PATH that has no node version manager's bin
> directory, so the installer must write the tool's absolute path (`TASKS_AXI=`) and a `PATH=`
> starting with its directory into the unit, as the fleet publisher and intake shape installers
> do. A unit that skips this fails at run time, not at install.

Only rows dated from the install day on open items; to include earlier ones, run
`intake_shape.py open --since YYYY-MM-DD` once.

**Intake rows on the fleet page (issue 740).** The fleet publisher reads the index
(`FLEET_INTAKE_INDEX`, default `/var/lib/lifekit/intake/index.md`, through the admin
account's ACL above) and publishes each open row as an `idea` item with store `intake-index`:
Capture (no verdict yet), Evaluate (`park`, until its `recheck` date) or Shape (`accept` or
`adopt` with no `status`; a `shaping` row is the shaping item's, a `handed-off` one the
issue's). The `intake` block of `fleet-stalled.json`, keyed by kind and stage, holds three
rules: `evaluate-pending` (`idea.capture.hours`), `recheck-due` (a parked row's recheck date
passed `idea.evaluate.recheck_grace_hours` ago) and `not-shaped` (`idea.shape.hours` with no
`status`, which also catches rows dated before `.shape-since`). A `not-shaped` row means the
shaper never saw the row; clear it once as the admin account, with the unit's environment
(`systemctl show -p Environment lifekit-intake-shape.service`):

```bash
python3 /usr/local/libexec/lifekit-intake-shape/intake_shape.py open --since <date of the oldest not-shaped row>
```

`--since` sets `.shape-since`, so later rows are not skipped either. A `recheck-due` row is the
signal that the recheck is owed: nothing re-judges a parked item on its own, and the row
leaves the page when the item is judged again under a newer rubric (the index only grows,
and the newest row of a source is the one that counts).

**Reading a failure.** Exit 1: an unreadable intake index, lock or `.shape-since` (a one-line
`intake-shape: <intake dir>: <error>` in the journal - never a silent empty run); otherwise the journal names the item and why (the hold or `gh` refused,
an issue failed the label check, an answer the step cannot read, a `shaping` row whose hub
item is gone - the answer was lost with it, so re-ask by hand and mark the row; an answer that cannot be filed is not a failure state, the item is reopened and waits). Every step is checked first,
so the next run completes a half-done one and files nothing twice: the issue carries a hidden
`intake-shape: <item>` marker the step searches before creating. Exit 2: no firstmate home, `tasks-axi not found` or `fleet-policy not found` (one journal line for the whole run: reinstall with `TASKS_AXI` / `FLEET_POLICY`, see above). A `fleet-policy decide ... exit 2: decide: refused: ...` line names the item the matrix step refused; nothing was held or filed for it.

**Undo:**

```bash
sudo systemctl disable --now lifekit-intake-shape.timer
sudo rm /etc/systemd/system/lifekit-intake-shape.{service,timer} && sudo systemctl daemon-reload
sudo rm -r /usr/local/libexec/lifekit-intake-shape
```

Filed issues and index marks stay.

## Host unit gauge

The `unit` section of `scripts/host-gauge/lifekit-gauges.sh` writes
`host_unit_active{unit}` and `host_unit_failed{unit}` every 5 minutes ("Host
textfile gauges") into the textfile directory (`host_unit.prom`). Units: every `actions.runner.*`
service, `tailscaled`, `docker`, `containerd`, `cron`, `unattended-upgrades`,
the service of every `lifekit-*.timer`, the services of three timers named
before that convention (`memory-sync`, `openclaw-config-sync` and
`memory-rotate`), and `lifekit-reply-pusher` (a `.path` unit, not a timer). For a
timer or the path unit, `active` tracks the
`.timer`/`.path` (its oneshot service is inactive between runs by design) and `failed`
is the service's last `Result` not being `success`. A unit not installed on
the host is skipped, and so is one that is not enabled and not running unless it
has failed. If `systemctl` itself errors the section fails without
rewriting `host_unit.prom`, so `lifekit-gauges.service` goes failed and the
*textfile metrics are stale* alert fires. node-exporter's systemd collector
stays off.

The *host systemd unit is down or failed* alert (`host-unit-down-or-failed`,
`rules.yml`) fires warning when any unit is inactive or failed for 10 minutes.
`systemctl status <unit>` and `journalctl -u <unit> -n 50` show why. A failed
timer run stays reported until the next successful run; after fixing the cause,
`sudo systemctl reset-failed <unit>.service` clears it. A failed `memory-sync`
has its own response in "Memory-vault sync".

Adding a unit or a timer outside the `lifekit-*` naming means editing the
allowlists in the script's `unit` section. A new `lifekit-*.timer` is picked up
automatically. Install and checks: "Host textfile gauges".

## Fleet decay alerts

The owner's rule is zero notifications except incidents, and decay that goes
on for days is an incident: four `critical` rules in `rules.yml` (group
`observability`) page through the Telegram policy, once per alert and at most
every 4 h (`repeat_interval`), and resolve on their own when the condition
clears. Each description names its line below.

| Rule | Fires when | Source | First look |
| --- | --- | --- | --- |
| `service-not-ready` | `lifekit_ready{project,service}` was 0 in every probe for 30 min (a stopped container reads 0) | the readiness probe below | `docker ps -a`, the service's logs, then `curl` its ready path on the container address |
| `scout-judge-behind` | `fleet_scout_judge_lag_days` > 2 (counted from the oldest announced day newer than the newest judged day) | fleet publisher, `stalled_sources.scout_judge.lag_days` | the judging home's watch loop and scout-judge task; `data/scout/judged.tsv` |
| `inbox-notes-stalled` | `fleet_stalled_oldest_age_seconds{source="note"}` > 7 days | fleet publisher, `stalled_sources.inbox` | the fleet page's stalled list (`source` note) names each note and home |
| `fleet-summary-invalid-24h` | `fleet_summary_valid` not 1 once in 24 h | fleet publisher | as `fleet-summary-invalid` (alert triage below) |

The windows sit inside the queries (`max_over_time`, plus an `offset` clause
that needs the series as old as the window), so a deploy's Grafana reload never
restarts the clock and a series that is new cannot page. The two publisher
gauges are read through `last_over_time(...[15m])`, so one failed publish run
that drops the series neither resolves a firing alert nor pages it again.

**Where their state shows.** In Grafana, which evaluates the rules: the fleet
page no longer re-renders them (issue 940); its header links the box dashboard
(`status_page.box_dashboard`, `scripts/fleet-publisher/README.md` "Status page
sections").

**Readiness probe.** `scripts/ready-gauge/lifekit-ready-gauge.sh` runs every 5
minutes from `lifekit-ready-gauge.timer` as the admin account and writes
`lifekit_ready.prom`: for every compose container labelled
`lifekit.contract.ready` (running or not; `compose run` one-offs and
`lifekit.contract.ready.via: edge` paths skipped, as in
`scripts/platform-contract.py`) it GETs the path on the container's address and
port and reads 1 for a 2xx that is not HTML. The Docker healthcheck may probe a
different path (ops-door's is `/health`), which is why the container rules
alone missed a 503 `/ready`. A stopped container also fires
`container-stopped-or-vanished`; the two resolve together. If `docker` errors
the script exits nonzero without rewriting the file and *textfile metrics are
stale* fires instead.

**Operator step (live install):** the installer writes `/etc/systemd/system`
and the publisher is installed from the checkout, so a merge installs neither.
Run on the box, as the admin account: the host-gauge installer, then the
publisher's installer with the same `FM_HOMES` and `FLEET_*` environment as its
last install ("Fleet publisher" above), then the checks:

```bash
sudo bash /srv/lifekit-stack/scripts/host-gauge/install-host-gauges.sh
sudo FM_HOMES="<fleet home> [<fleet home> ...]" <the FLEET_* lines of "Fleet publisher"> \
  bash /srv/lifekit-stack/scripts/fleet-publisher/install-fleet-publisher.sh
systemctl list-timers 'lifekit-ready-gauge*'
cat /var/lib/node_exporter/textfile/lifekit_ready.prom
grep -E 'fleet_scout_judge_lag_days|source="note"' /var/lib/node_exporter/textfile/fleet.prom
```

The merge's deploy reloads Grafana provisioning, which loads the rules; until
the timer and the publisher are installed the rules see no data and stay quiet.

## Capability gauge

The capability register (issue 796) is a gauge, not a page: each capability
the fleet's agents can use is a row of `REGISTER` in
`scripts/capability-gauge/capability_gauge.py`, named by capability, agent and
mechanism (the upstream tool it rides on). `lifekit-capability-gauge.timer` runs
it hourly as the admin account (hourly for the gateway CLI budget above,
"Recurring openclaw CLI calls") and writes `lifekit_capability.prom`:

- `lifekit_capability_declared{capability,agent,mechanism} 1` for every row.
- `lifekit_capability_ok{...}` 1 when the row's smoke passed, 0 when it failed.
  A 0 is a defect: fix it. No `ok` series is a gap: the row has no smoke yet,
  or its piece is not installed here. A gap is not an issue until a domain case
  pulls it; the gauge is the list the case reads.

| Capability | Agent | Smoke |
| --- | --- | --- |
| `browser-vps` | kit | `openclaw browser --json open` on `https://example.com/`, the tab's snapshot holds the body text `for use in documentation examples` (the snapshot carries no page title), tab closed |
| `browser-pc` | pc-secondmate | the PC home's own report, `capabilities[]` in the home summary the fleet publisher copies to `pc-summary.json` (no report: gap; older than a day: 0) |
| `browser-node` | kit | gap until the node host lands (issue 797) |
| `mcp-finance-sentry`, `mcp-devclaw`, `mcp-google-workspace` | finance, kit, kit | `gateway call tools.effective` for `agent:<id>:main` holds a tool from that server; 0 when `mcp status` shows the server not ok, or the agent's MCP tools are discovered without one from it; gap when `mcp status` has no such server, the agent has no main session, or its MCP tools are not discovered yet (below) |
| `mcp-learn-mcp` | study-coach | MCP `initialize` + `tools/list` inside the learn-mcp container with its own bearer; gap when the project is not deployed |
| `agent-to-agent` | kit | kit is in `agents list` and `tools.agentToAgent` is enabled with kit allowed (no message is sent) |
| `voice-relay` | kit | a one-second ffmpeg tone through whisper's prefetched `base` model in the gateway |
| `computer-use`, `image-generation` | kit | gaps |
| `write-contract-agent`, `write-contract-cron` | each agent, each enabled cron row with a write | the actor's smoke from `actor-contracts.py --smokes` ("Actor data contracts"), in the gateway with `docker exec`: a probe file lands in the declared write directory and is refused in a never-touched one. 1 only when both hold |
| `write-contract-unit` | each sandboxed host unit with a concrete `User=` | the same pair, replayed by the gauge unit's root `ExecStartPre` (`write_contract_units.py`) as the unit's User with `ProtectSystem=strict` and its own `ReadWritePaths=` and `ReadOnlyPaths=`. Gap until that runner is installed; 0 when its report is missing a unit, stale or an error |

The gateway lists an agent's MCP tools in `tools.effective` only after an
agent run has discovered them (until then it lists none, with an
`mcp-not-yet-connected` notice). So after every gateway restart, each OpenClaw
deploy included, the MCP rows stay absent (gaps) until that agent's first run;
a rarely used agent's MCP row (finance's `mcp-finance-sentry`) can stay absent
for long stretches. A server `mcp status` shows not ok still reads 0 at once.

No smoke makes a model call or writes an agent session. The write-contract
rows follow the contracts, not `REGISTER`: a new actor brings its row with it.
Their probe creates and removes `.lifekit-contract-smoke` in each declared
directory, the vault's `domains/learning/` and root among them, as the actor
itself. If the definitions cannot be read, one `write-contract` row for `fleet`
reads 0. The unit smokes need root, since only root can start a transient unit
as another account. That is the gauge unit's `ExecStartPre=+` line, which runs
the root-owned copy `/usr/local/lib/lifekit/write_contract_units.py`, never the
checkout. It takes the definitions from the lint run as the admin account,
refuses any it does not expect (an account that is root or missing, a path that
is not plain and absolute), and leaves its results in the unit's
RuntimeDirectory for the pass. With no gateway
running, every gateway row reads 0. If `docker` itself fails the script exits
nonzero without rewriting the file, and *textfile metrics are stale* fires
after three missed hours. The box dashboard's Capabilities row shows the
register as one table (ok, defect, gap).

**Operator step (live install):** the installer writes `/etc/systemd/system`
and the root-owned unit runner, so a merge does not install them (the other
smokes run from the checkout and update with each deploy; until the rerun after
issue 918 the `write-contract-unit` rows stay gaps). On the box, as the admin
account:

```bash
sudo bash /srv/lifekit-stack/scripts/host-gauge/install-host-gauges.sh
sudo systemctl start lifekit-capability-gauge.service   # one pass now, not in an hour
systemctl list-timers 'lifekit-capability-gauge*'
cat /var/lib/node_exporter/textfile/lifekit_capability.prom
grep write-contract /var/lib/node_exporter/textfile/lifekit_capability.prom   # every ok ... 1
```

To see a defect, point one smoke at a page that does not hold its marker and
run one pass; the row reads 0, and the next timer pass restores it:

```bash
sudo systemctl set-environment CAPABILITY_BROWSER_EXPECT=no-such-marker
sudo systemctl start lifekit-capability-gauge.service
grep browser-vps /var/lib/node_exporter/textfile/lifekit_capability.prom   # ok ... 0
sudo systemctl unset-environment CAPABILITY_BROWSER_EXPECT
sudo systemctl start lifekit-capability-gauge.service
```

## Weekly release gauge

Each lifekit-hq repo's `.github/workflows/weekly-release.yml` (finance-sentry, lifekit-stack,
lifekit-dashboard, devclaw; cron Mondays 00:07 UTC plus `workflow_dispatch`) merges the open
`autorelease: pending` Release Please PR after `gh pr checks --watch --fail-fast`. A failing or
missing check ends the run red with the PR still open; no pending PR is a green no-op. Those runs
are on GitHub-hosted runners that cannot reach the box, so the box reads GitHub instead.

The `release` section of `scripts/host-gauge/lifekit-gauges.sh` runs every 5 minutes ("Host
textfile gauges") as the admin account, on that account's existing `gh` login
(read-only; no new token). Per repo it reads the latest completed Weekly Release run and, when that
run did not succeed, the open pending release PR, and writes
`weekly_release_blocked{repo,pr_url,run_url}` into the textfile directory
(`weekly_release.prom`): 1 when the run did not succeed and the PR it should have merged (one
created before the run started) is still open, else 0 with empty URLs. `RELEASE_REPOS` overrides
the repo list. Any read failure (an expired `gh` login, GitHub down) fails the section without
rewriting the file, so *textfile metrics are stale* reports it (about 20 minutes later) instead
of a blocked release reading as healthy; the journal names the failed section.

The *Weekly Release stopped without merging* alert (`weekly-release-not-merged`, `rules.yml`)
fires warning per repo while the gauge reads 1 (muted off the phone; it reaches the fleet store through the ops door); the message names the repo, the release PR and the
run. Fix the PR's checks (the run log names the cause), then
`gh workflow run weekly-release.yml -R <owner/repo>`; the alert resolves once a run succeeds or the
PR is merged. The default notification policy repeats a still-firing alert every 4h.

Install and checks: "Host textfile gauges".

### Installed components behind main

A merge reaches the host only when the component's installer runs, and several (the host
`install-*` units, most `ensure-*` crons) are operator steps, so merged code can sit unapplied
(issue 689). Each `install-*`/`ensure-*` script that deploys a component ends its success path
with `scripts/lib/install-stamp.sh <component>`, which writes
`/var/lib/lifekit/installed/<component>` as `{"commit": "<checkout HEAD>", "at": "<UTC>"}`.
A `--check`, `--print` or dry run, a skip (no gateway, no agent), a subset run (agent
arguments, `--files`) and a failed install write none, so the stamp only moves on a real install; a re-run at the same commit leaves it (and its
`at`, the first install of that commit) as it was. `ensure-ops-door.sh` only checks, so it has
no stamp.

The collector's `installed` section reads `scripts/release-gauge/components.txt` at `origin/main` of the deploy
checkout (`/srv/lifekit-stack`; `RELEASE_STACK_REPO`, `RELEASE_STACK_REF` and
`LIFEKIT_INSTALLED_DIR` override) - one line per component, the paths it owns - and writes
`lifekit_installed.prom`: `lifekit_component_behind{component}` is 1 when origin/main changed one
of those paths after the stamped commit (with `lifekit_component_behind_since_seconds`, the commit
time of the oldest such change), 0 when current, and -1 when unknown (no stamp, an unreadable
stamp, or a commit the checkout does not have). A manifest it cannot read leaves the previous file and fails the section.
The fleet page shows a component behind for more than 24 hours as an `installed` stalled source
("Fleet publisher", above). A component still at -1 is a row too (`unstamped`, "never installed")
once the publisher has seen it unstamped for 24 hours; running its installer clears it.

Both halves need the `lifekit` group: `/srv/lifekit-stack` and `/var/lib/lifekit` are
`lifekit:lifekit 0750`, so the account the collector runs as (the admin account) must be in
the `lifekit` group to read the checkout, or the drift read must run as `lifekit`; an installer
run without sudo (e.g. `install-yt-tunnel.sh`) needs the same group membership to write
`/var/lib/lifekit/installed`. `scripts/bootstrap-vps.sh` adds the admin account to the group
through `scripts/admin-group/ensure-admin-group.sh` and stops if the membership is still missing;
`ensure-admin-group.sh --check` (with `ADMIN_USER` set) verifies an existing host. Without it,
both halves fail with an error naming the group.
The manifest lists only what each installer renders or copies onto the host, never code a unit
runs straight from the checkout, which goes live with the deploy.

A new component is a line in `components.txt` and the stamp call in its installer;
`scripts/tests/test_release_gauge.py` fails when an installer stamps a name the file does not
list. When its installer needs no root, it is also a line in `deploy-installs.txt` (next
section), decided in the PR from the installer's own commands; every component not listed there
is a host step. To clear a behind component, run its installer (its
section here names it); to see them:

```bash
grep -v ' 0$' /var/lib/node_exporter/textfile/lifekit_installed.prom
bash /srv/lifekit-stack/scripts/release-gauge/installed-behind.sh   # the same, as readable lines
```

Every deploy prints the same reading in its log (step "installed host components", issue 734):
`scripts/release-gauge/installed-behind.sh` runs the collector's `installed` section (`--only
installed`, no GitHub read) against the deploy checkout and prints one `✗ <component>: behind main since <time>
(installed <commit>)` line per behind component, then one line listing the components with no
usable stamp. That step never installs and never fails the deploy; what the deploy installs
before it, and what it does with the reading, are the next section.

### Deploy ends needs host step

A merge is an install (issue 845). After the reset, the step "host components the deploy installs
(no root)" runs `scripts/release-gauge/deploy-install.sh`: it asks `installed-behind.sh` which
components are behind main or unstamped, and runs the installer of each one listed in
`scripts/release-gauge/deploy-installs.txt` - the components whose installer needs no root - in
that file's order, as the deploy account, with no arguments (the install mode), stdin closed and a
600 s timeout each (`DEPLOY_INSTALL_TIMEOUT`). Each installer stamps the commit it installed. A
current component is not run. An installer that fails (or times out), or exits 0 without stamping
the checkout's HEAD (a skip: no gateway, no workspace, a refused cron update; logged as `ran but
did not stamp`), stops that component only: its output is in the log, indented under
`→ installing <component>`, the others still run, its stamp stays as it was, and the deploy goes
on. The step runs after the OpenClaw phases and the
ledger persona, before the cron declarations check, since several of these installers converge
cron rows.

The split is the declared list: `deploy-installs.txt` names the components the deploy installs,
and every other component in `components.txt` is a host step. Which list a component goes in is
decided in the PR that adds it, from its installer's own commands - a `$EUID` root check, a `sudo`
call, a write under `/etc` or into another account's home makes it a host step:

| Installed by the deploy (no root) | Host step, as root | Host step, as the admin account (no sudo) |
| --- | --- | --- |
| `claude-home`, `workspace-pointers`, and every `ensure-*.sh`: `video-drop-door`, `fleet-gate`, `intake-door`, `agents`, `skills` (every skill the manifest declares, under one stamp), `doc-door`, `dev-problem-block`, `answer-shape`, `finance-pulse`, `today-brief-fleet`, `leetcode-daily`, `goal-checkin-solved`, `learnclaw-morning`, `kit-cron-models` | `config-sync`, `fleet-publisher`, `health-declarations`, `host-gauges`, `identity-backup`, `intake-shape`, `kit-relay`, `learnharness-sync`, `ledger-persona-check`, `media-prune`, `memory-rotate`, `memory-sync`, `oc-relay`, `offbox-backup`, `reply-pusher`, `runner-restart`, `scout`, `unrouted`, `vault-writer`, `vault-audit`, `vault-door` | `user-skills` (the admin account's `~/.claude`), `yt-tunnel` (its systemd user units) |

Whatever is still behind or unstamped after that is a host step. The "installed host components"
step asks `installed-behind.sh` (`INSTALLED_STEPS_FILE`) for the exact installer command of each.
The installer is the script that calls `lib/install-stamp.sh <component>`; its `kind` is `deploy`
for one listed in `deploy-installs.txt` (printed as `bash /srv/lifekit-stack/<path>`: its installer
did not complete in this deploy - it failed or skipped - so fix the cause shown above it, then run
it as the deploy account), `host`
for every other one (printed as `sudo <required env> bash /srv/lifekit-stack/<path>`, the env being
the `${VAR:?}` the script requires; `fleet-publisher` takes `FM_HOMES`; `user-skills` and
`yt-tunnel` install into the running account's own home, so they print `as the admin account:
...` and no sudo, since sudo would install into `/root`), `unknown` when no script stamps it (a
manifest bug, `test_every_real_component_has_a_known_installer`). The log prints them as one
batched block, root steps first, each under a `# <component>: <why>` line, to run on the host in
one release per merge wave. The deploy then ends in one of three states, written to
`/var/lib/lifekit/deploy-state.json` (`scripts/lib/deploy-state.sh`):

| State | When | Exit | Fleet page |
| --- | --- | --- | --- |
| `ok` | every assertion passed and no host step is pending | 0 | no row |
| `needs-host-step` | every assertion passed; at least one host step is pending (a root or admin-account installer, or a no-root one that did not complete) | 0 (CI shows a `Deploy needs host step` warning annotation) | `deploy` stalled row, `needs-host-step`, owner `ops`, after `deploy.hours` (1) |
| `failed` | a queued assertion failed (`DEPLOY_FAILURES`) or the deploy died mid-way | 1 | `deploy` stalled row, `deploy-failed` |

Only the installers are downgraded: every other assertion (smoke turns, platform contract, doc
door, cron declarations, ...) stays a hard failure, and a failure with host steps pending is
`failed`. An `ensure-*.sh` the OpenClaw phases run and that fails there is still such a failure;
the install step retries it and lists it if it fails again. A `needs-host-step` deploy is complete,
so it advances the OpenClaw last-deployed ref. The state file is rewritten by the next deploy,
which clears the row; the row reads `deploy: <components> needs host step`.

To clear the state, run the commands the deploy printed (they are in the log under "installed host
components", and in `steps` of the state file) with the placeholders filled in, then wait for the
next deploy or re-run it:

```bash
python3 -m json.tool /var/lib/lifekit/deploy-state.json   # state, commit, steps[].command
sudo FM_HOMES="<fleet home> [<fleet home> ...]" bash /srv/lifekit-stack/scripts/fleet-publisher/install-fleet-publisher.sh
```

The fleet publisher reads the file through `FLEET_DEPLOY_STATE` (default
`/var/lib/lifekit/deploy-state.json`, readable by the admin account through the `lifekit` group); the
`deploy` block in `fleet-stalled.json` holds the threshold and owner. A file the deploy account
cannot write warns in the deploy log and leaves the previous state; it never fails the deploy.

## Runner restart drop-ins

`svc.sh` installs every `actions.runner.*` unit with `Restart=no`, so a crashed
runner stays down until someone notices (the *host systemd unit is down or
failed* alert is the backstop). `scripts/runner-restart/install-runner-restart.sh`
(called by `scripts/bootstrap-vps.sh`) writes
`/etc/systemd/system/<unit>.d/restart.conf` for each installed runner unit with
`Restart=on-failure` and `RestartSec=10`, then runs `daemon-reload`. It is
idempotent and does not restart a running runner; the setting applies from the
next start.

**Operator step (live install):** the drop-in lives in `/etc/systemd/system`,
so a merge does not install it. Run on the box, as the admin account:

```bash
sudo bash /srv/lifekit-stack/scripts/runner-restart/install-runner-restart.sh
systemctl show 'actions.runner.*' -p Id -p Restart
```

Needs no other setup variables. Every runner unit should report
`Restart=on-failure`.

## Host firewall (nftables)

`scripts/host-firewall.sh` owns one nftables table, `inet lifekit`
(ruleset: `scripts/firewall/lifekit-firewall.nft`), loaded at boot by
`lifekit-firewall.service`:

- **Host input:** policy drop. Open: loopback, established/related flows,
  everything arriving on `tailscale0` or a Docker bridge (`docker0`, `br-*`,
  `lifekit-edge`), Tailscale's WireGuard port (udp/41641), tcp/80 and tcp/443
  for the public edge, rate-limited ping, and the ICMP/ICMPv6
  traffic the network needs. SSH is tailnet-only; the provider's web console is
  the break-glass.
- **Published container ports:** a forward-hook chain admits new flows into
  containers only from loopback, the tailnet, a Docker bridge, or - for
  connections dialled to host port 80 or 443 - the `lifekit-edge` bridge. It
  plays the part of a `DOCKER-USER` rule, but in its own table: rules written
  into Docker's iptables-nft chains with `nft` break `iptables` there, are lost
  on every reboot, and that chain does not exist in Docker's nftables mode.

It composes with Docker's and tailscaled's chains rather than replacing them:
every base chain on a hook runs, an accept in one does not skip the others,
and a drop in any one is final
([Docker with nftables](https://docs.docker.com/engine/network/firewall-nftables/)).
The script never runs `nft flush ruleset`, and nothing else on this box may
either. Debian's `nftables.service` does, in stock `/etc/nftables.conf` and in
its `ExecStop`, and that drops Docker's NAT until dockerd restarts. Keep
`nftables.service` disabled and `ufw` masked; `--check` (a report-only line in
every deploy) flags either one. A compose network given a custom bridge name
other than `lifekit-edge` (`com.docker.network.bridge.name`) needs a line in
the ruleset's `inside` chain.

`scripts/tests/test_host_firewall.py` loads the ruleset into a throwaway
user + network namespace beside a Docker-like table and probes it with real
traffic.

**Operator step (live cutover).** A merge does not apply it (`/etc`, root).
Run on the box as the admin account, **from an SSH session over the tailnet**
(`ssh <user>@<tailnet-name>`), never over the public address; `--trial`
refuses a session that is not from the tailnet. Keep a second way in at hand:
the provider's web console.

```bash
cd /srv/lifekit-stack            # after the merge has deployed

# 1. For the record (the trial also saves both under
#    /var/lib/lifekit/firewall/baseline-<UTC time>/):
sudo nft list ruleset; sudo iptables -S

# 2. Load the ruleset live with a 5-minute automatic rollback. Nothing is
#    persisted yet; a reboot also undoes it.
sudo bash scripts/host-firewall.sh --trial 300
```

3. Keep that session open. **Open a new SSH session over the tailnet** - that
   one getting in is the real test - and check, inside the window:

   ```bash
   sudo nft list table inet lifekit                        # the table is loaded
   systemctl list-timers lifekit-firewall-rollback.timer   # rollback still armed
   tailscale status                                        # peers still listed
   docker ps --format '{{.Names}} {{.Status}}'             # containers still up
   ```

   From a laptop on the tailnet, open a tailnet-served page (Grafana, the
   dashboard). From a device **off** the tailnet (a phone on mobile data with
   Tailscale off), confirm public SSH is gone: `nc -vz -w5 <public-ip> 22`
   must time out, and so must `nc -6 -vz -w5 <public-ipv6> 22`.

4. All good - persist it. This cancels the rollback, installs
   `/etc/lifekit/firewall.nft` and the unit, and enables it for boot:

   ```bash
   sudo bash scripts/host-firewall.sh --confirm
   bash scripts/host-firewall.sh --check       # exit 0: matches, enabled, active
   ```

   Anything wrong - roll back at once with
   `sudo bash scripts/host-firewall.sh --rollback`, or do nothing: the timer
   restores the previous state when the window ends. A confirm after the
   window has lapsed refuses; run the trial again.

**Break-glass (locked out).** From the provider's web console,
`sudo nft delete table inet lifekit` opens the box until the next boot, and
`sudo systemctl disable --now lifekit-firewall.service` keeps it off across
reboots too. Docker's and Tailscale's tables are untouched either way.

**Later ruleset changes** go through the same trial and confirm. A plain
`sudo bash scripts/host-firewall.sh` installs and reloads with no rollback;
it is meant for the fresh box `bootstrap-vps.sh` sets up.

## Identity provider (Logto)

Compose project `identity` (`compose/identity/`) is the org sign-in: Logto
1.44 as the OIDC provider, with its own Postgres 17. Every app on the box
(lifekit dashboard, devclaw, finance-sentry, Grafana) signs in against it:
the dashboard and the devclaw console through the
[tailnet sign-in gate](#tailnet-sign-in-gate), Grafana as its own client
([Grafana sign-in through Logto](#grafana-sign-in-through-logto)), and
finance-sentry as its own client in a separate change.
`deploy.sh` brings the project up once `LOGTO_DB_PASSWORD` is in the rendered
env file, and until then skips it with a yellow warning.

| | URL | Reach |
| --- | --- | --- |
| Sign-in pages, OIDC (issuer `https://<name>:3001/oidc`) | `https://<name>:3001` | tailnet |
| Admin console | `https://<name>:3002` | tailnet |

`<name>` is this host's tailnet name (`<host>.<tailnet>.ts.net`). Both ports
bind to loopback; Tailscale Serve terminates HTTPS on the tailnet name and
proxies to them. `deploy.sh` derives both URLs from `tailscale status`, so an
explicit `IDENTITY_ENDPOINT` / `IDENTITY_ADMIN_ENDPOINT` in the master file is
only for moving the issuer.

**Why dedicated Serve ports, not a path on 443.** Port 443 on this node
carries a Funnel (the public edge), so anything served there is on the public
internet; the identity provider stays tailnet-only until a public domain is
decided. Ports 8443 and 10000 are avoided too: they are the other
Funnel-capable ports, one `--funnel` away from public. Logto also expects to
own its origin (it does not run cleanly under a path prefix), and its issuer
URL is baked into every token and client registration. When the public domain
lands the issuer moves once, and every client registers again against it.

**Operator steps, once** (admin account; the deploy account cannot run them):

```bash
# 1. After merge, render the committed LOGTO_DB_PASSWORD into the env file,
#    then redeploy:
sudo bash scripts/secrets/render-stack-env.sh
# 2. Publish both ports on the tailnet. Serve only - never `tailscale funnel`
#    for these ports:
sudo tailscale serve --bg --https=3001 http://127.0.0.1:3001
sudo tailscale serve --bg --https=3002 http://127.0.0.1:3002
tailscale serve status        # both listed as "(tailnet only)"
# 3. The nightly dump timer (bootstrap-vps.sh installs it on a new box):
sudo LIFEKIT_USER=lifekit bash /srv/lifekit-stack/scripts/identity-backup/install-identity-backup.sh
```

`LOGTO_DB_PASSWORD` is already in `secrets/lifekit.env.sops`. Only a rebuild
from scratch creates it again, with `sops set --input-type dotenv
--output-type dotenv secrets/lifekit.env.sops '["LOGTO_DB_PASSWORD"]'
"\"$(openssl rand -hex 32)\""` (captain's age key).

Every deploy then prints a report-only "identity provider (host facts)"
block (`scripts/deploy-identity.sh check`): each Serve port published
tailnet-only, and the sign-in mode `SignIn`. A red `✗` there means a step
here is not done yet. A Funnel on either port is called out by name.

**First boot, in the admin console** (`https://<name>:3002`). Do it as soon
as the project first turns healthy: until the admin exists, anyone on the
tailnet who opens the console can create it.

1. Create the admin account. Logto closes admin sign-up after the first one.
   Keep the password in KeePassXC.
2. **Sign-in mode.** *Sign-in experience > Sign-up and sign-in*: turn user
   registration off, so the mode is `SignIn` (members are created by the
   admin, below). The deploy's report line checks it.
3. **Google.** In Google Cloud, create an OAuth client of type *Web
   application*. Then *Connectors > Social connectors > Add > Google*: paste
   its client id and secret. Copy the connector's redirect URI,
   `https://<name>:3001/callback/<connectorId>`, into the Google client's
   *Authorized redirect URIs*. Add Google to the sign-in page. Under *Social
   sign-in* turn on automatic account linking, so a member's first Google
   sign-in attaches to the user created for that address instead of
   prompting.
4. **Passkeys.** *Sign-in experience > Sign-up and sign-in > Passkey
   sign-in*: on, with the passkey button and autofill. A member adds a
   passkey after their first sign-in. Passkeys are bound to the host name,
   so they need registering again after the issuer moves.
5. **Email: leave it off** until the captain has made a Google app password
   ([Email sign-in (Gmail SMTP)](#email-sign-in-gmail-smtp)). With a verified
   sending domain instead, use Resend: create an API key, then *Connectors >
   Email and SMS > SMTP*: host `smtp.resend.com`, port `465`, `secure` on,
   username `resend`, password the API key, `fromEmail` an address on the
   verified domain. Send the test email from the connector page. Finally add
   *Email address* (verification code) as a sign-in identifier. The API key
   lives in Logto's database, not in the secrets files; rotate it in the
   connector page.

**Creating a member.** *User management > Add user*. Use the same email as
the finance-sentry invite, so the two accounts meet on one address. Hand the
generated password over out of band, or leave it unused and let them sign in
with Google.

**Registering an OIDC client** (finance-sentry, oauth2-proxy, Grafana, each
in its own change). A Traditional web app with a name and the app's redirect
URI(s), for example `https://<name>:3000/login/generic_oauth` for Grafana
(the sign-in gate's own values are in its section below), created with
`logto-admin.py ensure-app` ([Logto admin through the Management
API](#logto-admin-through-the-management-api)) or in the console under
*Applications > Create application > Traditional web*. The app then needs:

- issuer `https://<name>:3001/oidc`; discovery is at
  `https://<name>:3001/oidc/.well-known/openid-configuration`;
- the application's client id and secret (the secret into the app's secrets
  boundary, inventoried like any other);
- scopes `openid profile email`.

**Upgrading Logto.** Bump the image tag in `compose/identity/docker-compose.yml`
through a PR. Take a dump first (`sudo systemctl start
lifekit-identity-backup.service`). On start the container applies the schema
alterations up to the new version, so a rollback to the old tag needs the
pre-upgrade dump restored, not just the old tag.

**Backup and restore.** `lifekit-identity-backup.timer` dumps the whole
cluster nightly at 02:45 (`pg_dumpall`: Logto's per-tenant roles as well as
its data). The dump goes to
`/srv/openclaw/backups/identity/identity-<UTC stamp>.sql.gz`, 0600, newest 14
kept. A failed run turns the oneshot failed, and the host unit gauge reports
it. To restore, as the deploy account, from `/srv/lifekit-stack`:

```bash
docker stop identity-logto-1
docker rm -f identity-postgres-1 && docker volume rm identity_postgres_data
docker compose -p identity --env-file /srv/lifekit-secrets/stack.env \
  -f compose/identity/docker-compose.yml up -d --wait postgres
gunzip -c /srv/openclaw/backups/identity/identity-<stamp>.sql.gz \
  | docker exec -i identity-postgres-1 psql -q -U logto -d postgres
bash scripts/deploy.sh      # brings logto back; its log says "Seeding skipped"
```

The restore prints `role "logto" already exists` and `database "logto"
already exists`: the fresh volume created both, and those lines are expected.
Wait for `up --wait` to return before restoring. A restore into a Postgres
still starting fails.

## Email sign-in (Gmail SMTP)

Members sign in with a code mailed to their address, sent through Logto's SMTP
connector over `smtp.gmail.com`. Gmail needs no verified sending domain, which
is why it is the first path; a domain and Resend replace it later (the
connector is one object, re-pointed then). Mail is only for members who
already exist: the sign-in mode stays `SignIn`, so nobody registers by email.

**The one input: a Google app password.** From the sending Google Account, with
2-Step Verification on: *Security > 2-Step Verification > App passwords*,
name it for this stack, copy the 16 letters (Google shows them in four groups;
the spaces are dropped). Put it in the master file's reserved slot
`PARKED_LOGTO_SMTP_APP_PASSWORD` (the slot exists, empty):

```bash
scripts/secrets/edit.sh master    # fill PARKED_LOGTO_SMTP_APP_PASSWORD, save
```

Merge that change; nothing needs a render or a redeploy: no service
interpolates it, and the `PARKED_` prefix keeps the render from writing it
out. Gmail sends as the account's own address (a different `--from-email` is
rewritten unless it is a verified "Send mail as" alias of that account), and a
Gmail account has a daily sending limit, plenty for sign-in codes.

**Apply** (admin account, Management API credentials as in the next section;
`<m2m>.sops` is the operator's M2M file, `<address>` the Gmail address):

```bash
# 1. The connector, from the master file's slot:
LOGTO_SMTP_PASSWORD="$(sops decrypt --extract '["PARKED_LOGTO_SMTP_APP_PASSWORD"]' \
    --input-type dotenv --output-type dotenv secrets/lifekit.env.sops)" \
  sops exec-env <m2m>.sops 'python3 scripts/identity/logto-admin.py \
    set-email-connector --user <address> --from-name "<sender name>"'
# 2. A real message through the stored connector - the proof the path works:
sops exec-env <m2m>.sops 'python3 scripts/identity/logto-admin.py \
  send-test-email <address>'
# 3. Only after the test mail arrives: turn email-code sign-in on, keeping
#    each member's password (and username) sign-in as it is:
sops exec-env <m2m>.sops 'python3 scripts/identity/logto-admin.py \
  set-sign-in-exp --sign-in-identifiers email username --code-sign-in-identifiers email'
```

Adjust step 3 to the methods in force: `--sign-in-identifiers` and
`--code-sign-in-identifiers` together replace the whole methods list (`email`
in both means password or code for email). Logto refuses step 3 while no email
connector exists. `set-email-connector` is idempotent and reports changed
fields by name only; a changed password re-applies the same way, and it
reports `already set` when nothing differs. The connector is always
`smtp.gmail.com:465` over TLS.

**Verify.** `send-test-email` succeeds and the message arrives (look in spam
the first time); then sign in on the sign-in page with *Email address*,
receive the code, and finish. A failed send names the SMTP error: `Invalid
login` is a wrong or revoked app password, `ENOTFOUND` a wrong host, a timeout
no route from the Logto container to `smtp.gmail.com:465`.

**Reverse.** `logto-admin.py undo` takes the newest change back: the
sign-in methods, then the connector (a create is undone by deleting it). An
update of an existing connector has no undo, because the previous config holds
the previous password: run the command again with the old values.

**Rehearsal.** `scripts/identity/rehearse-logto-admin.sh` runs this against a
throwaway Logto with an unreachable SMTP host (`smtp.invalid`, through the
script's test-only `LOGTO_ADMIN_TEST_ONLY_SMTP_HOST`): connector
create, update and no-op, Logto's refusal of email-code sign-in without a
connector, the sign-in methods as stored, the test-send route, and the undo.
A real send needs the real password, so it is the operator step above.

## Logto admin through the Management API

The admin-console steps below (roles, role assignments, OIDC clients and
their redirect URIs) are scripted: `scripts/identity/logto-admin.py` calls
Logto's Management API as the machine-to-machine app `firstmate-ops`, so they
need no console session. Every command is idempotent (it reads first and
changes only what differs) and never prints a secret.

**Bootstrap, once** (admin account, docker group, from a checkout). The app
is inserted straight into Logto's database, in tenant `default`, holding the
seeded role "Logto Management API access" (scope `all` on
`https://default.logto.app/api`). One transaction; re-running changes
nothing:

```bash
sudo systemctl start lifekit-identity-backup.service    # a dump first
bash scripts/identity/logto-m2m-bootstrap.sh apply --env-out ~/m2m.env
bash scripts/identity/logto-m2m-bootstrap.sh status
```

`--env-out` writes `LOGTO_M2M_APP_ID` and `LOGTO_M2M_APP_SECRET` to a new
0600 file, straight from Postgres. It is operator tooling, kept out of every
git repo: encrypt it to the operator's own SOPS file and delete the plain
copy (`sops encrypt --input-type dotenv --output-type dotenv ~/m2m.env >
<file>.sops && shred -u ~/m2m.env`). Logto needs no restart: the app works
as soon as the transaction commits.

**Use.** Credentials come from the environment; `LOGTO_ENDPOINT` defaults to
`http://127.0.0.1:3001`, Logto's loopback port:

```bash
sops exec-env <file>.sops 'python3 scripts/identity/logto-admin.py token-check'
sops exec-env <file>.sops 'python3 scripts/identity/logto-admin.py ensure-role admin'
sops exec-env <file>.sops 'python3 scripts/identity/logto-admin.py assign-role <email> admin'
sops exec-env <file>.sops 'python3 scripts/identity/logto-admin.py create-user <email> [--name <text>]'
sops exec-env <file>.sops 'python3 scripts/identity/logto-admin.py role-users admin'
sops exec-env <file>.sops 'python3 scripts/identity/logto-admin.py ensure-app "<name>" \
  --redirect-uri <uri> --post-logout-uri <uri> --secret-file ~/<name>.secret'
sops exec-env <file>.sops 'python3 scripts/identity/logto-admin.py set-redirects <app> \
  --redirect-uri <uri> --post-logout-uri <uri>'
sops exec-env <file>.sops 'python3 scripts/identity/logto-admin.py set-sign-in-exp \
  --sign-in-identifiers email username --primary-color <#hex> --logo-url <url>'
```

`assign-role` takes a user id, primary email or username. `role-users` prints
the primary email of each user holding the role, one per line, and changes
nothing. `create-user` makes
a passwordless user with that primary email (it signs in with Google or an
emailed code), only when no user has the email. `ensure-app`
creates a Traditional web app, or brings an existing one's URIs to the given
lists. `set-redirects` replaces the list it is given and keeps the other.
`--secret-file` writes the app's client secret to a new 0600 file for
`sops set` to read (`"\"$(cat ~/<name>.secret)\""`), then `shred -u` it.
`set-sign-in-exp` changes only the fields given (logo,
dark logo, favicon, dark favicon, colors, `--sign-in-identifiers`,
`--sign-up-identifiers`); the image options take an http(s) URL or an inline
`data:image/svg+xml;base64,...` URI, which needs no hosting.
`email username` signs in with either, by password;
`--code-sign-in-identifiers email` adds the emailed code
([Email sign-in (Gmail SMTP)](#email-sign-in-gmail-smtp), with
`set-email-connector` and `send-test-email`). It never sends the sign-in mode
or the social sign-in settings.
`--clear-terms-links` empties its Terms/Privacy links. `set-app-sign-in-exp <app>` sets one
application's own name, logo and colors ([Sign-in page branding](#sign-in-page-branding)).

**Reversing a change.** Each change appends a line to the ledger
(`~/.local/state/lifekit/logto-admin.ledger.jsonl`, or `LOGTO_ADMIN_LEDGER`):
the ids it created or touched, and the inverse request. `logto-admin.py
ledger` lists it; `logto-admin.py undo [N]` sends entry N's inverse (default:
the newest not yet undone): delete the user, role or app it created, take the role
back, restore the previous redirect URIs, or restore the previous
sign-in experience objects (tenant or per application), or delete the email
connector it created.

**Removing the app** ends the delegation:

```bash
bash scripts/identity/logto-m2m-bootstrap.sh remove
```

New tokens stop at once. A token already issued stays valid until it
expires, at most an hour, so a suspected leak also waits that hour out (or
restarts Logto, which does not end it either: the token is a signed JWT).

**Rehearsal.** `bash scripts/identity/rehearse-logto-admin.sh` runs the
bootstrap, every admin command, `undo` and the removal against a throwaway
Logto (its own compose project, `logto-rehearsal`, with its own database,
the same images as `compose/identity/`, loopback ports 13001/13002), then
tears it down. It never touches the `identity` project. Run it after a Logto
upgrade, before the bootstrap or the script is used against the new
version: the bootstrap writes Logto's tables directly.

`bash scripts/identity/rehearse-m2m-bearer.sh` is the same kind of throwaway
(project `logto-bearer-rehearsal`, ports 13011/13012 and 14180-14182) with
oauth2-proxy in the edge's settings in front: it shows which identity and
groups the proxy asserts for an M2M bearer token, with and without a custom
JWT script. Findings: [docs/m2m-bearer-spike.md](./m2m-bearer-spike.md).

### Fleet identity (`fleet-agent`)

One narrow Logto identity for the fleet's routine calls to the owner's own
apps, so none of them borrows `firstmate-ops` (Management API power, far too
broad). It is a machine-to-machine app `fleet-agent` that gets a token for one
API resource, `https://fleet.lifekit.internal/api` (override with
`FLEET_RESOURCE`; it is only an audience name, nothing resolves it), carrying
only the scopes its role holds. `scripts/identity/fleet-agent.sh` does it all
through `logto-admin.py` as `firstmate-ops`; every step is idempotent and
nothing restarts Logto or any container.

| Scope | Action class | Accepted by |
| --- | --- | --- |
| `fleet:read` | reads of fleet and health data | lifekit-dashboard edge, finance-sentry |
| `fleet:recategorise` | reversible recategorisation | finance-sentry |
| `basket:price-ingest` | price ingest | basket machine endpoints |
| `basket:catalog-read` | product catalog read | basket machine endpoints |
| `basket:catalog-add` | product catalog add | basket machine endpoints |

Writes that change money, accounts or ownership have no scope here, so no
token can carry them. An app accepts a token by checking issuer (Logto's
`/oidc`), audience (the resource indicator) and the scope its endpoint needs.
The apps themselves are separate work: lifekit-dashboard#217,
finance-sentry#1355 and basket#62.

**Issue** (admin account, a checkout, firstmate's age key; re-running changes
nothing):

```bash
bash scripts/identity/fleet-agent.sh issue     # resource, scopes, app, role, grant, secret store
bash scripts/identity/fleet-agent.sh status    # what Logto holds; whether the store matches
bash scripts/identity/fleet-agent.sh verify    # a token from the stored credentials; fails if any scope is missing
```

The client secret is created once by Logto and written only to the host
secret store, `~/.config/firstmate/fleet-agent.env.sops` (0600, a SOPS dotenv
with `FLEET_AGENT_CLIENT_ID`, `FLEET_AGENT_CLIENT_SECRET`,
`FLEET_AGENT_RESOURCE`, encrypted to the same recipients as
`logto-m2m.env.sops`, [docs/secrets.md](./secrets.md) "Not in these files").
It never reaches argv, a log, the ledger, the repo or a PR. The only
consumer is the fleet on this host: no app holds the secret, so no app file
gets a new secret. Unlike the `firstmate-ops` file, do not read it with
`sops exec-env`: sops 3.9.1 reads a store without a `.env` extension as JSON,
and `exec-env` has no `--input-type`. Decrypt with explicit dotenv types, as
`scripts/identity/fleet-agent.sh` does, and source the values in a subshell:

```bash
( set -a; . <(sops decrypt --input-type dotenv --output-type dotenv ~/.config/firstmate/fleet-agent.env.sops)
  curl -s -u "$FLEET_AGENT_CLIENT_ID:$FLEET_AGENT_CLIENT_SECRET" \
    -d grant_type=client_credentials --data-urlencode "resource=$FLEET_AGENT_RESOURCE" \
    -d scope=fleet:read http://127.0.0.1:3001/oidc/token )
```

Ask for the scopes the call needs; Logto grants the intersection with the
role. A scope the role lacks is not an error: the token simply comes back
without it, and a token with no scope is refused by every app.

A run that died after Logto created the app and before the store was written
recovers by running `issue` again (the secret is read back from Logto). A
store whose client id is not the live app's (the app was deleted and made
again) is replaced by the next `issue`.

**Rotate** (on exposure, or yearly with the secrets review): adds a new secret,
writes it to the store, then deletes the older ones in Logto. The old secret
answers HTTP 401 at once; a token it already minted lives out its hour. The
fleet is the only holder, so nothing else changes:

```bash
bash scripts/identity/fleet-agent.sh rotate && bash scripts/identity/fleet-agent.sh verify
```

**Revoke.** Two levels; both leave a token already issued valid until it
expires, at most an hour (the resource's token lifetime):

```bash
bash scripts/identity/fleet-agent.sh revoke            # take the role away
bash scripts/identity/fleet-agent.sh revoke --delete   # delete the app and the stored secret
```

`revoke` is the pause: Logto has no per-application disable, so the app
keeps its credentials but its role (and with it every scope) is gone. It
still gets a token, one that carries no scope, and a scope-checking app
refuses it (`verify` then fails, naming the missing scopes). `logto-admin.py undo` puts the role back. `revoke --delete` is
retirement: the app is gone, no token is issued at all, and `issue` later
makes a new app with a new client id and secret. For a leaked secret, run
`rotate` first (the leaked one stops at once), then decide.

**Per-agent identities (optional).** For an audit trail per agent, give each
its own app with the same or a narrower scope list, through the generic
commands (the role is named after the app, so each app's scopes are its own):

```bash
sops exec-env ~/.config/firstmate/logto-m2m.env.sops 'python3 scripts/identity/logto-admin.py \
  ensure-m2m-app oc-kit --resource https://fleet.lifekit.internal/api \
  --scope fleet:read --secret-file ~/oc-kit.secret'
```

`ensure-m2m-app` makes the app's role hold exactly the scopes given (extras
are taken away), `rotate-secret` and `revoke-app` take the app name, and
`app-status` prints an M2M app's roles and scopes (a sign-in app's redirect URIs
instead) and the live-secret count without a value.
Each is also in the ledger for `logto-admin.py undo`, except a secret
rotation and an app deletion, which cannot be taken back. The secret file
goes into its own SOPS file the same way as above, then is shredded.

The rehearsal covers all of it (resource, scopes, the app, idempotence, the
scope intersection, rotation, both revocations) against a throwaway Logto;
`scripts/tests/test_logto_admin.py` covers the request shapes and the
store handling.

### Inviting a person: `people invite` / `people status`

`scripts/people/people.py` is the owner-facing wrapper over the commands
above (the Logto half; the tailnet half and the mail are the next sections). `invite`
ensures the Logto user (primary email, no password: they sign in with Google,
or an emailed code once the connector is live), ensures and assigns one role
per right, and prints the invite email for you to send. It sends mail only
with `--send` or `--resend` ([Sending the invite email](#sending-the-invite-email)).
Rights live in `scripts/people/rights.json` (the role name is the Logto role;
`PEOPLE_RIGHTS` points at another catalog). It is idempotent, an unknown right
is refused before any write, and every write lands in the `logto-admin.py`
ledger, so `logto-admin.py undo` reverses it (role grant, then role, then user).
It uses the same M2M credentials and ledger as `logto-admin.py`; the `all`
scope on the Management API covers creating users.

```bash
sops exec-env <m2m>.sops 'python3 scripts/people/people.py invite <email> \
  --right backstage [--right finance-sentry] --host <host> [--invite-url <link>]'
sops exec-env <m2m>.sops 'python3 scripts/people/people.py status [<email>]'
```

`--host` (or `PEOPLE_HOST`) is the tailnet DNS name the products are served on;
it is not stored in the repo. Without `--invite-url` the email carries a marked
placeholder where the Tailscale invite link goes. `status` lists each user's
roles and suspended flag, and flags drift: a user with no product role (the
`admin` platform role is exempt), or a suspended user who still holds one.
The rehearsal script runs `invite` and `status` on the throwaway Logto too.

### People: the tailnet half

`people.py invite` and the new `people.py sync` also drive the tailnet policy,
so a person reaches exactly the products they hold a right for. The Logto roles
are the source of truth; the policy's tailnet groups are a projection of them,
one `group:<right id>` per catalog right. The tool edits **only** the lines
between a `BEGIN`/`END people-managed` marker pair inside `groups` (every other
byte of the hand-written policy, comments included, stays), validates the
result, and writes it with `If-Match` (a concurrent edit gets one re-read and
retry). It also refuses to write while a policy grant lets a managed group reach
a `never_ports` port of `scripts/people/rights.json` (the admin surfaces), and
`status` reports the same.

```bash
sops exec-env <people>.sops 'python3 scripts/people/people.py sync [--dry-run]'
sops exec-env <people>.sops 'python3 scripts/people/people.py invite <email> \
  --right backstage --host <host>'
```

`<people>.sops` stands for whatever SOPS file holds the `LOGTO_M2M_*` and the
`TAILSCALE_*` variables below; they are read from the environment only and
never printed.

- `invite` adds the email to `group:<right>`; if the email is not yet a tailnet
  member it creates a user invite (no email field, so Tailscale sends nothing)
  and puts the link in the email draft. With no user token, or one Tailscale
  rejects, it prints "create an invite link in the admin console and paste it":
  create the link there (Users > Invite), then re-run with `--invite-url <link>`
  to render the email with it. Re-running for a non-member creates another
  invite, since invites carry no email to match.
- `sync` rebuilds every catalog group from the Logto roles (a suspended user is
  in none) and writes only when something differs. Groups in the block that the
  catalog does not know are left alone and reported. Run it after any role
  change made by hand in the Logto console, or on a timer.
- `status` adds each person's tailnet membership (devices, last seen) and
  groups, and drift: a role without its group, a group without its role, a
  right with no grant for its port or the sign-in port, a policy with no
  `tests`, and a tailnet member no Logto user matches. Tailscale does not say
  which login accepted an invite, so a person who accepts under another account
  than the invited email shows up as unmatched: the email tells them to sign in
  with the invited address.
- Without the OAuth client every tailnet step prints "tailnet: not configured"
  and is skipped; `invite --no-tailnet` skips it on purpose. `revoke` instead
  exits non-zero (the Logto half still runs): the network is not cut until the
  client is set and `revoke` is run again.

**One-time operator step (owner, live: changes who can reach what).** Do it in
the admin console policy editor (Access controls) with *Preview* before saving.
`<host>` is the box's MagicDNS name and `<ip>` its tailnet address
(`tailscale ip -4` on the box).

1. A `hosts` alias, so grants and tests read well: `"hosts": { "lifekit-vps": "<ip>" },`
2. The marker pair inside `groups`, exactly these comment lines (the group
   lines between them are written by the tool; start them empty):

   ```hujson
   "groups": {
     // BEGIN people-managed: written by `people sync`, hand edits are overwritten
     "group:finance-sentry": [],
     "group:backstage": [],
     "group:basket": [],
     // END people-managed
   },
   ```

3. One static grant per right, from its group to the alias on the right's port
   plus every `always_ports` entry (the Logto sign-in the browser is
   redirected to). Never one on a `never_ports` port:

   ```hujson
   { "src": ["group:backstage"], "dst": ["lifekit-vps"], "ip": ["tcp:<right port>", "tcp:<always port>"] },
   ```

4. A `tests` block, so a bad edit cannot save: per group accept the right's
   port and deny every `never_ports` port (a test takes one port per entry):

   ```hujson
   "tests": [
     { "src": "group:backstage", "accept": ["lifekit-vps:<right port>"],
       "deny": ["lifekit-vps:<never port>", "lifekit-vps:<another never port>"] },
   ],
   ```

5. Save, then check with the credentials below: `people.py status` should show
   no `no grant` / `no tests block` drift, and `sync --dry-run` no error.

**The credentials** (both ride in a SOPS file the people tool alone reads, never
in OpenClaw or agent env; the first live use is the owner's step, nothing here is
placed by the repo):

- *OAuth client* (`TAILSCALE_OAUTH_CLIENT_ID`, `TAILSCALE_OAUTH_CLIENT_SECRET`):
  admin console > Settings > OAuth clients > Generate, scopes **Policy File**
  (`policy_file`), **Users** read (`users:read`) and **Devices Core** read
  (`devices:core:read`), no tags. It does not expire and mints one-hour tokens.
  It runs `sync`, `status`, `revoke` and the policy half of `invite`.
- *User token* (`TAILSCALE_USER_TOKEN`), optional: only a user-owned API token
  can create invites (an OAuth client cannot). Settings > Keys > Generate
  access token, the shortest expiry that covers the invite (1 day is plenty),
  from an Owner or Admin login. It carries that user's full power, so put it in
  place only for the invite and remove it after; the tool falls back to the
  paste-a-link step when it is absent or expired.
- `TAILSCALE_TAILNET` (default `-`, the credential's own tailnet) and
  `TAILSCALE_API_URL` (default `https://api.tailscale.com`) are overrides for
  rehearsals; leave them unset on the box.

Tests: `scripts/tests/test_people_tailnet.py` against fake Logto and Tailscale
APIs (ETag conflict, idempotent sync, the never-ports refusal, the missing
token path). The live API is not part of any test or CI step.

### People: revoke and drift alerts

`people.py revoke <email> [--right <id>]... [--dry-run] [--suspend-tailnet-user]`
takes access away. The tailnet half runs first, because it is the network cut:
the email leaves `group:<right>` for each right (every right without `--right`)
through the same marker-block, validate and `If-Match` path as `sync`. Then the
Logto role for each right is removed, and the Logto user is **suspended** when no
product role remains and no platform role (`admin`) is held. Each Logto write
lands in the `logto-admin.py` ledger with undo data, plus a closing
`people-revoke` entry. Re-running finds nothing to do; `--dry-run` prints
`would ...` lines and writes nothing. A tailnet failure does not stop the Logto
half; revoke then exits 1 with "run revoke again", and the re-run finishes it.
A policy with a never-grant drift never blocks a revoke. Inviting a revoked
person again unsuspends them, but only when the ledger shows `people revoke`
made the suspension; a user suspended any other way is refused (exit 1, nothing
written) until someone unsuspends them in Logto.

```bash
sops exec-env <people>.sops 'python3 scripts/people/people.py revoke <email> --dry-run'
sops exec-env <people>.sops 'python3 scripts/people/people.py revoke <email>'
```

The Tailscale user and devices are never deleted. `--suspend-tailnet-user` (all
rights only) also suspends the Tailscale user, which stops their devices; it is
reversible in the admin console and needs the OAuth client's `users` write
scope (the client in [People: the tailnet half](#people-the-tailnet-half) has
read only), so add that scope before using the flag. Without it the network cut
is the group removal alone, which also takes the person off every product port.

`people.py status --notify` posts what `status` finds to notify-relay
(`docs/message-format.md`), so drift reaches the owner without anyone running
`status`:

- one `act` envelope (source `people`, subject `drift`) listing every drift line:
  a Logto user with no product role, a role without its group or the reverse, a
  right with no grant, a policy with no `tests`, a tailnet member no Logto user
  matches. No drift, no message.
- one `wait` envelope (subject `tailnet-token`) when `TAILSCALE_USER_TOKEN`
  expires within 14 days, has expired, is revoked, or its expiry cannot be read.
  The expiry comes from the token's own key record (`GET .../keys/<id>` with the
  token itself), so a tailnet with no token set checks nothing. Fix: generate a
  new token for `<people>.sops`, or remove the line when no invite is pending.

It posts through `scripts/ledger-persona/drift-alert.py`'s transport (`docker
exec` into the notify-relay container), so it must run as the account that can
use docker on the box. A relay that refuses the envelope exits 1. A timer
re-reports unresolved drift on every run. **Operator step, not installed by the
repo**: schedule it, for example a daily systemd timer whose service runs

```text
sops exec-env <people>.sops 'python3 /srv/lifekit-stack/scripts/people/people.py status --notify'
```

then check one run with `systemctl start` and the journal. Confirm live, before
relying on the token warning, that a user-owned API token can read its own key
record; if Tailscale answers 403 the warning reads "cannot check
TAILSCALE_USER_TOKEN" instead of a date. Tests:
`scripts/tests/test_people_revoke.py` against fake Logto, Tailscale and
notify-relay (a docker stand-in); nothing runs against the live services.

### Sending the invite email

`people.py invite <email> --right <id> --send` mails the one invite email
(`scripts/people/invite-email.txt`, rendered only for the chosen rights: install
Tailscale, accept the invite with the invited address, turn on "Use Tailscale
DNS", each product's URL and hint, sign in with Google, troubleshooting). It goes
through Gmail SMTP (`scripts/people/mailer.py`, stdlib `smtplib`, STARTTLS on
`smtp.gmail.com:587`) from the owner's own address. The tool mails the invitee
only; Tailscale's own invite email is avoided because the invite is created
without an `email` and its link is embedded in ours.

- `--send` does the whole invite and then mails. `--resend` is for someone
  already invited: it writes nothing to Logto or the policy, requires the Logto
  user to hold each given right, mints a fresh tailnet invite link if the email
  is not yet a tailnet member (or takes `--invite-url`), and mails it.
- **No app password set** (today): `--send` prints the draft and a `mail not
  configured` line and exits 0, so the invite itself never fails on mail. The
  same happens, with a `not sent` line, when the email would still carry the
  invite-link placeholder (no `TAILSCALE_USER_TOKEN` and no `--invite-url`).
- A failed send exits 1 after the invite is done; re-run with `--resend`.

**The one-time owner step** (not done by the repo): the same Google app
password as [Email sign-in (Gmail SMTP)](#email-sign-in-gmail-smtp). From the
sending Google Account turn on 2-Step Verification, then *Security > 2-Step
Verification > App passwords*, name it for this stack, and put the 16 letters in
the master file's slot `PARKED_LOGTO_SMTP_APP_PASSWORD` (`scripts/secrets/edit.sh
master`). The people tool reads it from the environment of its SOPS file, so
add to `<people>.sops`:

```text
PEOPLE_SMTP_USER=<sending Gmail address>
PEOPLE_SMTP_PASSWORD=<the app password>
PEOPLE_SMTP_FROM_NAME=<optional display name>   # optional
```

Confirm Google still offers app passwords on the account before relying on it.
`PEOPLE_SMTP_HOST`, `PEOPLE_SMTP_PORT` and `PEOPLE_SMTP_CA_FILE` exist only for
rehearsals against a local server. Tests:
`scripts/tests/test_people.py` against a socket fake SMTP server with STARTTLS.

### People serve

`scripts/people/serve.py` is the people tool as a small JSON API, for the
lifekit-dashboard People page (the page is built in that repo). The dashboard
holds no Logto, Tailscale or SMTP secret: it calls this service, which runs the
same functions as `people.py` (so Logto, tailnet and mail behave exactly as on
the CLI) and holds the credentials. It is compose service `people-serve`
(`compose/docker-compose.yml`, `compose/people-serve/`), contract `none`, on the
internal network `lifekit-people` (no egress, no host port) plus `default` for
its own egress. The dashboard reaches it at `http://people-serve:8095`.

**It is off.** The service sits behind the compose profile `people`, so the
merge deploy's `up -d` neither builds nor starts it, and `deploy.sh` only
checks its contract label. Turning it on needs the owner's word (it puts real
secrets in place and widens who can change sign-in):

1. Choose the shared secret (32+ random characters) and put it, with the
   people tool's credentials, in the stack env file the compose project reads:
   `PEOPLE_SERVE_SECRET`, `PEOPLE_HOST` (the tailnet DNS name the products are
   served on), `PEOPLE_LOGTO_ENDPOINT` (a Logto URL the container can reach:
   Logto binds loopback, so the tailnet URL or the identity network),
   `LOGTO_M2M_APP_ID` / `LOGTO_M2M_APP_SECRET`, `PEOPLE_SERVE_ACTORS` (the
   owner's email; comma-separated emails allowed to act, required: the service
   refuses to start without it), the tailnet credentials
   (["People: the tailnet half"](#people-the-tailnet-half)) and the mail ones
   (["Sending the invite email"](#sending-the-invite-email)). An unset tailnet
   or mail block just skips that step, as on the CLI.
2. On the VPS: `docker compose -p compose --env-file /srv/lifekit-secrets/stack.env
   -f compose/docker-compose.yml --profile people up -d --build people-serve`.
   This creates the `lifekit-people` network.
3. In the dashboard's compose project, declare `lifekit-people` as an external
   network, attach the dashboard to it, and give it the same secret
   (`PEOPLE_SERVE_SECRET`) as an env var. Nothing else.

To turn it off: `docker compose -p compose ... --profile people stop people-serve`
(or `rm -sf`), and detach the dashboard. A later merge deploy does not restart it.

**Endpoint contract.** All bodies and responses are JSON. Every route but
`/healthz` needs both headers, else `401` and nothing runs:

| Header | Value |
| --- | --- |
| `X-People-Secret` | the shared secret (constant-time compare) |
| `X-Auth-Request-Email` | the signed-in owner's email (the header the gate already forwards); recorded as the actor |

Each invite and resend adds one line to the Logto admin ledger
(`logto-admin.py ledger`, the `people-state` volume): `action: people-request`,
`actor`, `request` (`invite` / `resend`), `email`, `rights`, `send`, `result`
(`ok` / `error`), next to the invite's own undoable writes. Entries without
`undo` data are skipped by `logto-admin.py undo`. A request refused before it runs
(401, 403, 400) is not recorded.

| Route | Request | Response (200) |
| --- | --- | --- |
| `GET /healthz` | no headers | `{"ok": true}` |
| `GET /v1/rights` | | `{"rights": [{"id", "name", "port"}]}`: the catalog, for the checkboxes |
| `GET /v1/people[?email=]` | | `{"people": [{"email", "name", "roles", "rights", "suspended", "tailnet", "drift"}], "tailnet_configured", "tailnet_notes", "drift"}`; `rights` are catalog ids held, `tailnet` is a one-line membership and groups summary or `null`, `drift` lists per-person problems, the top-level `drift` the tailnet-wide ones |
| `POST /v1/people/invite` | `{"email", "rights": [id...], "send"?: bool, "invite_url"?: "https://..."}` | `{"ok": true, "email", "output": [line...]}`; `output` is the CLI's progress and, without `send`, the draft email |
| `POST /v1/people/resend` | `{"email", "rights": [id...], "invite_url"?}` | as invite; writes nothing to Logto or the policy, requires the user to hold each right, and mails |

Invite is idempotent. `send` mails only with the mail settings and a tailnet
invite link in place; otherwise the response carries the draft and a `not sent`
line in `output`, with status 200, as on the CLI. The host in the email is the
service's `PEOPLE_HOST`, never the request's.

Errors are `{"ok": false, "error": {"code", "message", "output"?}}`:

| Status | `code` | When |
| --- | --- | --- |
| 400 | `bad_request`, `unknown_right` | bad email, rights, `send` or `invite_url`; nothing was written |
| 401 | `unauthorized` | missing or wrong secret, or no valid owner email |
| 403 | `forbidden` | the email is not in `PEOPLE_SERVE_ACTORS` |
| 404 / 405 | `not_found`, `method_not_allowed` | |
| 413 | `too_large` | body over 8 KiB |
| 502 | `failed` | a Logto, tailnet or mail step failed (or the user was not found); `output` shows what completed first, and a failed send after a finished invite is retried with resend |
| 500 | `internal` | an unexpected error (the detail is in the container log, not the response); an invite or resend that died this way is still recorded in the ledger with `result: error` |
| 503 | `not_configured` | `PEOPLE_HOST` is not set on the service |

Revoke is not served yet: it follows `people revoke` (a separate slice). Its
seam is `route_table` in `serve.py`: add the route and one handler beside resend.

Tests: `scripts/tests/test_people_serve.py` (auth rejections, every route, the
ledger actor, and that a deploy render does not include the service) against
fake Logto, Tailscale and SMTP servers.

### Fleet agent on the dashboard and basket

The fleet-agent identity (above) is accepted by two of the owner's apps, each
dormant until its issuer setting is present. The apps live in their own
repos and deploy from them; this repo owns the edge route and the host
settings. Owner decision 2026-11-08 is the authority; lifekit-stack#491 is
the tracking issue. What each switch is, in the order to turn them on (each
is harmless alone, because an app with no issuer refuses every bearer):

1. **Edge route (this repo).** `dashboard-machine` in
   `compose/edge/traefik/dynamic.yml`: a `GET` with an `Authorization: Bearer`
   header on exactly `/api/fleet`, `/api/fleet/metrics` and `/api/fleet/quota`
   skips the sign-in check and goes to the dashboard, with
   `X-Lifekit-Edge-Proof` and `X-Auth-Request-Email` removed. The edge
   checks nothing about the token. Any other request, a bearer on another
   path or a non-`GET` included, stays on the `dashboard` router and the
   sign-in check. Traefik watches the directory, so the merge deploy applies
   it live with no container restart. Before the dashboard is switched on, a
   bearer through this route is answered `401` by the dashboard.
2. **Dashboard.** `FLEET_AGENT_ISSUER=<IDENTITY_ENDPOINT>/oidc` in
   `/srv/dashboard/.env` (not a secret; the value `deploy.sh` prints on its
   `identity: issuer` line, the same as the edge's
   `OAUTH2_PROXY_OIDC_ISSUER_URL`), passed through by the dashboard repo's
   `deploy/docker-compose.dashboard.yml`, plus the container joining the
   external `identity-oidc` network so it reads Logto's keys at
   `http://logto:3001/oidc/jwks` (its defaults for audience and key URL
   stay). The dashboard repo's `docs/MACHINE-ACCESS.md` has the detail. The
   change recreates the dashboard container, which needs an explicit routed
   instruction naming the dashboard container before it is merged or deployed
   (a general merge word does not cover it).
3. **Basket.** In `~/.config/basket/env`:
   `FLEET_AGENT_AUTHORITY=<IDENTITY_ENDPOINT>/oidc` (the issuer it pins) and
   `FLEET_AGENT_BACKCHANNEL_AUTHORITY=http://logto:3001/oidc` (where it
   fetches discovery and keys), with the `basket-app` container joined to
   `identity-oidc` by basket's compose. Basket's `docs/decisions.md` "Fleet
   identity" has the detail. The change recreates `basket-app` only, not its
   database, and needs an explicit routed instruction naming the `basket-app`
   container before it is merged or deployed (a general merge word does not
   cover it). The Funnel that makes basket public is untouched: the machine
   endpoints are reachable as before, and a fleet token is only accepted on
   the three it names.
4. **finance-sentry.** The same issuer setting when its change lands (its
   own repo; not part of this activation until then).

No secret is set anywhere: the apps verify a signature against Logto's
published keys, and the fleet's client secret stays in
`~/.config/firstmate/fleet-agent.env.sops`.

**Verify** after the deploys (a token read from the store, never printed;
the dashboard through the edge's loopback entrypoint, basket on its
loopback port):

```bash
tok() { ( set -a; . <(sops decrypt --input-type dotenv --output-type dotenv ~/.config/firstmate/fleet-agent.env.sops)
  curl -s -u "$FLEET_AGENT_CLIENT_ID:$FLEET_AGENT_CLIENT_SECRET" \
   -d grant_type=client_credentials --data-urlencode "resource=$FLEET_AGENT_RESOURCE" \
   -d "scope=$1" http://127.0.0.1:3001/oidc/token ) \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])'; }
T=$(tok fleet:read)
for p in /api/fleet /api/fleet/metrics /api/fleet/quota; do
  curl -s -o /dev/null -w "$p %{http_code}\n" -H "Authorization: Bearer $T" http://127.0.0.1:18890$p   # 200
  curl -s -o /dev/null -w "$p no token %{http_code}\n" http://127.0.0.1:18890$p                       # sign-in redirect, not 200
done
P=$(tok basket:catalog-read)
curl -s -o /dev/null -w "catalog read %{http_code}\n" -H "Authorization: Bearer $P" http://127.0.0.1:3310/api/products       # 200
curl -s -o /dev/null -w "catalog, wrong scope %{http_code}\n" -H "Authorization: Bearer $T" http://127.0.0.1:3310/api/products   # 403
```

A token with the wrong scope is `403`, a missing, malformed, expired or
wrong-issuer token is `401`. Sign-in is checked by opening the dashboard in a
browser: it must still send an unsigned-in visit to Logto and back.

**Rollback**, quickest first; each leaves people's sign-in as it is:

- **Stop the dashboard's machine reads at the edge:** remove the
  `dashboard-machine` router (and its `dashboard-machine-headers`
  middleware) from `compose/edge/traefik/dynamic.yml` and merge. Traefik
  reloads it live; no container restarts. A bearer then meets the sign-in
  check and is refused.
- **Stop an app accepting the token:** empty `FLEET_AGENT_ISSUER` in
  `/srv/dashboard/.env` and redeploy the dashboard; empty
  `FLEET_AGENT_AUTHORITY` (and the backchannel) in `~/.config/basket/env`
  and redeploy basket. Every bearer is then refused (`401`). Each redeploy
  recreates that one container.
- **Stop the identity itself:** Logto has no disable. `fleet-agent.sh revoke`
  makes tokens scopeless (every app answers `403`); `revoke --delete` stops
  issuing; both leave a token already issued valid for up to an hour (see
  "Fleet identity"). The `identity-oidc` membership can stay; it only lets
  the app read public keys.

## Sign-in page branding

The Logto sign-in page shows each application's own mark and primary color:
the lifekit mark in Indigo `#4f46e5` for the sign-in gate (dashboard and devclaw
console share that one Logto client), the fs mark in Petrol `#175a6d` for
finance-sentry's client, the bk mark in Violet `#7c3aed` for basket's client
(no dark primary picked yet), the tenant default (lifekit mark, Indigo) for
anything else. Logto's per-application sign-in experience carries the logo and color;
the tenant's Terms/Privacy links are cleared, because lifekit publishes no such
pages. `scripts/identity/branding/README.md` has the seeds and where the marks
come from. Operator step, with the M2M credentials; it changes the live
sign-in page, so run it at go time:

```bash
sops exec-env <file>.sops 'bash scripts/identity/apply-branding.sh'
```

Idempotent; an application it cannot find by name is reported and skipped
(override with `GATE_APP`, `FS_APP`, `BK_APP`, `GRAFANA_APP`). Reverse each change with
`logto-admin.py undo`. Logto 1.44 stores an app display name but does not draw
it on the sign-in page. No restart is needed. Re-add Terms/Privacy links once
real pages exist, in the console or by extending `set-sign-in-exp`.

## Grafana sign-in through Logto

Grafana's `generic_oauth` against the identity provider above: a "Sign in with
lifekit" button next to the password form. Off by default; the compose
settings are `GF_AUTH_GENERIC_OAUTH_*` on the `grafana` service, driven by
`GRAFANA_OIDC_*` in the master file (`.env.example`). Roles: a Logto user with
the role `admin` is a Grafana **Admin**; every other member is **refused**
(`role_attribute_path` reads the `roles` claim and yields no role for a
non-admin, and `role_attribute_strict` turns that into a denied sign-in;
`roles` is in the requested scopes). Nobody becomes a Grafana server admin through it.

How the pieces connect: the browser goes to the tailnet issuer
(`https://<name>:3001/oidc/auth`). Grafana's own token and userinfo calls go to
`http://logto:3001/oidc/...` over `identity-oidc`, an external network only
Logto and its on-box OIDC clients join (the host firewall does not reliably let
a container reach the host's own tailnet address; `lifekit-shared` carries the
agent runtime and stays off Logto). `deploy.sh` creates `identity-oidc`
idempotently before the platform `up`; both compose projects reference it as
external. Logto signs the id_token with the tailnet issuer whichever
name answered, so it matches the issuer `deploy.sh` derives
(`scripts/deploy-grafana-oidc.sh`, an explicit `IDENTITY_ENDPOINT` wins).
Grafana's `root_url` (`GRAFANA_ROOT_URL`) must stay the tailnet HTTPS address:
it builds the redirect URI.

**Logto side**, with `scripts/identity/logto-admin.py` ([Logto admin
through the Management API](#logto-admin-through-the-management-api); each
command under `sops exec-env` as shown there):

1. The role `admin` (a User role, no API permissions), assigned to the
   owner. Members without it are refused at Grafana sign-in.

   ```bash
   python3 scripts/identity/logto-admin.py ensure-role admin
   python3 scripts/identity/logto-admin.py assign-role <owner email> admin
   ```

2. The Traditional web app `Grafana`. Redirect URI
   `https://<name>:3000/login/generic_oauth` (the same value as
   `GRAFANA_ROOT_URL` plus `/login/generic_oauth`); post sign-out redirect
   `https://<name>:3000/login`. It prints the client id; the secret goes to
   the file:

   ```bash
   python3 scripts/identity/logto-admin.py ensure-app Grafana \
     --redirect-uri https://<name>:3000/login/generic_oauth \
     --post-logout-uri https://<name>:3000/login --secret-file ~/grafana.secret
   ```

   On an existing `Grafana` app this sets the two URIs instead
   (`set-redirects Grafana` does only that).

In the admin console (`https://<name>:3002`) the same is *Roles > Create
role*, then *User management > the user > Roles*, then *Applications >
Create application > Traditional web*.

**Enable** (operator, captain's age key for the secret):

```bash
# 1. Add the secret to the master file; nothing prints it:
sops set --input-type dotenv --output-type dotenv secrets/lifekit.env.sops \
  '["GRAFANA_OIDC_CLIENT_SECRET"]' "\"$(cat ~/grafana.secret)\""
shred -u ~/grafana.secret
sops set --input-type dotenv --output-type dotenv secrets/lifekit.env.sops \
  '["GRAFANA_OIDC_CLIENT_ID"]' "\"<client id>\""
sops set --input-type dotenv --output-type dotenv secrets/lifekit.env.sops \
  '["GRAFANA_OIDC_ENABLED"]' '"true"'
# 2. Commit the file through a PR, then render and redeploy:
sudo bash scripts/secrets/render-stack-env.sh
```

The deploy then recreates Grafana (and, once, Logto: it joined
`identity-oidc`). It turns red and leaves sign-in off if the client id,
secret or issuer is missing. Sign in with the button as the owner and check
the role under *Administration > Users and access*.

**Password form off.** The local admin (`GRAFANA_ADMIN_USER`) is the
break-glass until then. After one member has signed in, set
`GRAFANA_OIDC_ONLY` to `true` the same way: Grafana then redirects straight
to Logto and hides the form. The admin password still works against the API
(`curl -u`) for a fix; the way back is unsetting `GRAFANA_OIDC_ONLY` and
redeploying.

**Rotating or moving.** A new client secret is `sops set` plus render and
redeploy. When the issuer moves (a public domain), register the application
again against the new issuer and update `IDENTITY_ENDPOINT` / the redirect
URI.

## Tailnet sign-in gate

Compose project `edge` (`compose/edge/`) puts one Logto sign-in in front of
the lifekit dashboard and the devclaw console (and the OpenClaw dashboard
once [its cutover](#openclaw-behind-the-sign-in-gate) has run). Once signed
in on either, the other opens without asking again. Two services:

- `traefik`, the forward-auth proxy, with one loopback entrypoint per
  surface: `127.0.0.1:18890` for the dashboard and `127.0.0.1:18891` for
  devclaw. Routes are in `compose/edge/traefik/dynamic.yml`, mounted as a
  directory and watched, so a route change merged to `main` applies live.
- `oauth2-proxy`, a confidential OIDC client of Logto. It answers Traefik's
  check for every request from its session cookie. With no session, it sends
  the browser to Logto and back.

The surfaces keep their URLs, `https://<name>:18790` and `https://<name>:18791`.
The cutover only points Tailscale Serve's two ports at the gate instead of at
the apps, so rolling back is pointing them back.

| | Value |
| --- | --- |
| Who gets in | Logto users with the role `admin` (others get 403), the role that also makes a Grafana Admin |
| Session | cookie `_lifekit_edge`, 30 days, refreshed against Logto at most hourly, so a removed role or a deleted user is out within the hour. Host-only, so it covers every port of the tailnet name: one sign-in for both surfaces |
| Dashboard `/api/*` with no session | 401, not a redirect (a `fetch()` cannot follow the sign-in page) |
| devclaw machine clients | unchanged: a request with an `Authorization` header or a `?token=` query, and `/mcp`, `/webhooks/`, `/health`, `/metrics`, go straight to devclaw, which checks them itself |
| Dashboard machine clients | one door: a `GET` with a bearer on `/api/fleet`, `/api/fleet/metrics` or `/api/fleet/quota` goes straight to the dashboard, which checks the fleet-agent token itself ([Fleet agent on the dashboard and basket](#fleet-agent-on-the-dashboard-and-basket)) |
| devclaw console | after sign-in, the gate adds devclaw's bearer (`DEVCLAW_MCP_TOKEN`), so no token is asked for |
| Dashboard relay proof | after sign-in, the dashboard route adds `X-Lifekit-Edge-Proof` (`RELAY_EDGE_PROOF`) and the signed-in `X-Auth-Request-Email`; the dashboard's relay endpoint requires both, so a container on `lifekit-shared` that calls the dashboard directly is refused. The dashboard's own env carries the same `RELAY_EDGE_PROOF` (`docs/secrets-runbook.md`) |
| Not behind it | finance-sentry (its own Logto client), Grafana, Logto itself. The OpenClaw gateway goes behind it with its own cutover: [OpenClaw behind the sign-in gate](#openclaw-behind-the-sign-in-gate) |

**Why Traefik and oauth2-proxy.** Tailscale Serve cannot ask anyone before
proxying, so a proxy has to sit between it and the apps. Traefik is the
proxy the platform contract already names for the public edge
(`docs/platform-contract.md`, `ingress`), so the public routers join this
one later instead of a second proxy product arriving. oauth2-proxy is the
usual forward-auth OIDC client. It keeps the session in an encrypted cookie
(no session store to run) and re-checks it with Logto on refresh. Here
Traefik reads its routes from a file, not from container labels; the
contract's `edge` item stays a check for the public edge.

**Operator steps, once** (admin account; the Logto steps with
`scripts/identity/logto-admin.py`, [Logto admin through the Management
API](#logto-admin-through-the-management-api), or the admin console):

1. **Logto application.** A Traditional web app, named for example
   `lifekit sign-in gate`, with both surfaces' callback and sign-out URIs.
   It prints the client id; the secret goes to the file for step 3:

   ```bash
   python3 scripts/identity/logto-admin.py ensure-app "lifekit sign-in gate" \
     --redirect-uri https://<name>:18790/oauth2/callback \
     --redirect-uri https://<name>:18791/oauth2/callback \
     --post-logout-uri https://<name>:18790/ \
     --post-logout-uri https://<name>:18791/ --secret-file ~/gate.secret
   ```

2. **Role.** The gate lets in only Logto users with the role `admin`. If
   Grafana sign-in already created it, both commands report it is there:

   ```bash
   python3 scripts/identity/logto-admin.py ensure-role admin
   python3 scripts/identity/logto-admin.py assign-role <owner email> admin
   ```

   The owner's Logto account also needs an email address (a member created
   as above has one): oauth2-proxy refuses a sign-in whose token carries
   none with a 500 on `/oauth2/callback`.
3. **Secrets** (captain's age key). Add the client id, the client secret
   and a new cookie secret to the master file; nothing prints them:

   ```bash
   sops set --input-type dotenv --output-type dotenv secrets/lifekit.env.sops \
     '["EDGE_OIDC_CLIENT_ID"]' "\"<client id>\""
   sops set --input-type dotenv --output-type dotenv secrets/lifekit.env.sops \
     '["EDGE_OIDC_CLIENT_SECRET"]' "\"$(cat ~/gate.secret)\""
   shred -u ~/gate.secret
   sops set --input-type dotenv --output-type dotenv secrets/lifekit.env.sops \
     '["EDGE_COOKIE_SECRET"]' "\"$(openssl rand -hex 16)\""
   ```

   Commit the file through a PR; the three secrets' rows are already in the
   master inventory of `docs/secrets.md` (the inventory test requires a row
   for every secret in the file). After merge, render, then redeploy (CI `workflow_dispatch`, or
   `scripts/deploy.sh` as the deploy account):

   ```bash
   sudo bash scripts/secrets/render-stack-env.sh
   ```

   That deploy brings the project up, but nothing reaches it yet. Its
   report-only "sign-in gate (host facts)" block shows red until step 4.
4. **Cutover.** Check the gate before moving anything: from the box,
   `curl -sI http://127.0.0.1:18890/` answers `302` to
   `https://<name>:3001/oidc/auth`. Then point the two Serve ports at the
   gate (Serve only, never `tailscale funnel`):

   ```bash
   sudo tailscale serve --bg --https=18790 http://127.0.0.1:18890
   sudo tailscale serve --bg --https=18791 http://127.0.0.1:18891
   tailscale serve status        # 18790 -> :18890, 18791 -> :18891, tailnet only
   ```

   Open `https://<name>:18791/` (the devclaw console): Logto's sign-in, then
   the console. Then open `https://<name>:18790/`: the dashboard, with no
   second sign-in. If the dashboard still shows its old page, see the
   service-worker note below.

**Rollback** (restores direct access to both apps; the project can stay up):

```bash
sudo tailscale serve --bg --https=18790 http://127.0.0.1:18790
sudo tailscale serve --bg --https=18791 http://127.0.0.1:18791
```

**Signing out.** `https://<name>:18791/oauth2/sign_out` ends the gate's
session on both surfaces. Logto stays signed in, so the next visit comes back
without a prompt. To end the Logto session too, add `rd` with Logto's
end-session URL, URL-encoded:

```
https://<name>:18791/oauth2/sign_out?rd=https%3A%2F%2F<name>%3A3001%2Foidc%2Fsession%2Fend%3Fclient_id%3D<client id>%26post_logout_redirect_uri%3Dhttps%253A%252F%252F<name>%253A18791%252F
```

**The dashboard's service worker.** The dashboard is an installable app. Its
service worker answers every page navigation from its cache, `/oauth2/...`
included. So on a device that already has it installed, sign-in and
sign-out on the dashboard's port never reach the gate. Sign in or out on
the devclaw port instead: the cookie is shared. Or clear the dashboard's site
data (or hard-reload) once after the cutover. The fix belongs to the
dashboard repository: exclude `/oauth2/` from the service worker's
navigation fallback, and send the browser to `/oauth2/start?rd=<page>` when
`/api` answers 401.

**Logs.** Neither service writes an access log: devclaw's old `?token=`
links would put its bearer into Loki. Sign-in failures appear in
`docker logs edge-oauth2-proxy-1`. Traefik logs only warnings and errors.

## OpenClaw behind the sign-in gate

The OpenClaw dashboard (Control UI) moves behind the same Logto sign-in as the
lifekit dashboard and the devclaw console, so nobody pastes the gateway token
into a browser. The gateway switches to `gateway.auth.mode` `trusted-proxy`:
it takes the signed-in email that the edge's Traefik sends and grants the
owner's email `operator.admin` (`gateway.auth.identityScopes`). The URL stays
`https://<name>:18789`. Its Serve port points at the edge's `openclaw`
entrypoint instead of the gateway, and the gateway's own `127.0.0.1:18789` is
no longer published.

The OpenClaw phone app keeps working through the cutover and after it. Its
pairing, device token and WebSocket skip the sign-in, and the gateway's own
device auth checks them exactly as it does today. A throwaway replica proved
this before the change merged.

**Routes** (`compose/edge/traefik/openclaw.yml`):

| Entrypoint | Request | Goes to | The gateway sees |
| --- | --- | --- | --- |
| `openclaw`, `127.0.0.1:18892` (Serve's `:18789`) | `/oauth2/*` | oauth2-proxy (sign-in callback, sign-out) | - |
| | the phone app: User-Agent `OpenClaw/...` (native) or an iPhone/iPad WKWebView without `Safari/` (its dashboard tab) | the gateway | no identity (any client-sent copy is removed); its device token or pairing code, as today |
| | a node host (`openclaw connect`): `GET /j/<22-char code>`, or a WebSocket upgrade with no `Origin` and no `Cookie` on `/` or on `/__openclaw__/worker` | the gateway | no identity (any client-sent copy is removed); the join code, then the node's bootstrap or device token, checked by the gateway |
| | anything else: every browser, Mobile Safari included | the `sso` check, then the gateway | `X-Auth-Request-Email`, the signed-in Logto email, on HTTP and the WebSocket upgrade |
| `openclaw-internal`, `openclaw-edge:18893` (`lifekit-shared` only, not published) | `/api/diagnostics/prometheus` with the gateway-token bearer | the gateway | `service:prometheus`, capped at `operator.read` |
| | `/v1/*` with the gateway-token bearer | the gateway | `service:finance-sentry`, capped at `operator.write` |
| | anything else | 404 | - |
| `learn-mcp`, `127.0.0.1:18896` (published on loopback only; Funnel's 443 `/learn-mcp`) | `POST`, `GET` or `DELETE` `/mcp` | learn-mcp (not the gateway) | no identity (any client-sent copy is removed); learn-mcp checks its own bearer and Anthropic's ranges against `X-Forwarded-For`, which this entrypoint keeps |
| | any other method or path | 404 | - |
| `openclaw-hook`, `127.0.0.1:18894` (published on loopback only) | `POST <hook path>/firstmate-reply` | the gateway | no identity (any client-sent copy is removed); the hook token, checked by the gateway |
| | any other method or path | 404 | - |

The User-Agent match is not access control: requests on the app route carry
no identity, so the gateway's device auth is their only gate, as it is today.
Unchanged and direct: finance-sentry's companion hook trigger
(`openclaw-gateway:18789`, its `OPENCLAW_HOOK_TOKEN` on the hooks path, which
`gateway.auth` does not govern), and the in-container CLI over loopback.
Kit's channels and cron run inside the gateway and do not change.

**Who gets in.** `gateway.auth.trustedProxy.allowUsers` holds exactly the
owner's Logto email plus the service identities above (`service:prometheus`,
`service:finance-sentry`). The gate already
admits only Logto's `admin` role, and the gateway narrows that to one email.
A browser that signs in pairs as a device with OpenClaw's default scopes
(`deviceAutoApprove`), and the owner's email adds `operator.admin`.

**What reaches the gateway.** Every request through the edge comes from
`10.231.78.2`, Traefik's pinned address on `openclaw-ingress`, with forwarded
headers. The gateway answers such a request `403 proxy_attribution_required`
in either auth mode unless `gateway.trustedProxies` lists that address, so
every deploy keeps it listed (`scripts/deploy-trusted-proxies.sh`). In token
mode it sits next to the host's bridge addresses and only attributes the
client: the gateway still checks the bearer and ignores the identity header.
After the cutover, `gateway.trustedProxies` is exactly `10.231.78.2`.
`openclaw-ingress` is internal and holds only Traefik and the gateway (`scripts/lib/deploy-common.sh`
`OPENCLAW_EDGE_IP`). `127.0.0.1:18789` is no longer published (the
`compose/openclaw/trusted-proxy.yml` overlay). The gateway stays on
`lifekit-shared` for its own outbound calls (finance-sentry-mcp,
notify-relay, otel-collector), so a container there can still open a TCP
connection to it. That container holds no identity, though: the gateway takes
an identity only from `10.231.78.2` and no longer accepts the token. So "only
from the proxy" holds for authentication, not for TCP.

**Why the service clients go through the edge.** In trusted-proxy mode the
gateway accepts no bearer. Its documentation says the password configured
next to trusted-proxy mode is honoured only for local-direct callers
(loopback, no forwarded headers), so it cannot carry Prometheus' scrape or
finance-sentry's calls across the network. The replica confirmed this. Those
clients therefore keep the bearer they already hold, and the edge's internal
entrypoint swaps it for a service identity. `OPENCLAW_GATEWAY_PASSWORD`
serves only the in-container CLI (`docs/secrets.md`). That includes the
deploy's `exec` calls: running inside the gateway does not authenticate them,
and without the password a 2026.10.2 replica refused `health`, `cron list`
and `channels status` (`trusted_proxy_untrusted_source`). The internal routes
work in token mode too, once the deploy has listed the edge in
`gateway.trustedProxies`, so the clients move first, with no gap.

**Deploys after the cutover.** `openclaw_compose` reads the mode from
`openclaw.json` and adds the overlay in trusted-proxy mode, so every deploy,
one-shot run and rollback follows what the cutover left. Each deploy also
keeps `gateway.trustedProxies` at exactly the edge in trusted-proxy mode, and
in token mode lists the edge next to the host's bridge address
(`scripts/deploy-trusted-proxies.sh`). The auth keys are host state, never in
`platform.patch.json`.

**Rehearsal.** CI's tests job runs the whole cutover and rollback against
stubbed docker, tailscale and curl (`scripts/tests/test_openclaw_sso.py`):
the order of every step, the exact config before and after, a refused dry
run, a failed check rolling back by itself, a failing rollback that keeps its
saved state, and no secret value in any output. Its Prometheus stub reports
the scrape up only while `trustedProxies` lists the edge, as the gateway
does. `test_edge_routes.py` pins the routes and the User-Agent match.

### Node host enrolment through the gateway edge

A headless node host (`openclaw connect`, the desktop browser node "Kit gets
hands" needs) cannot pass the sign-in, and the gateway in trusted-proxy mode
takes no shared token, so the edge gives it three narrow routes with no
identity (`openclaw-node-join`, `openclaw-node-socket`, `openclaw-node-worker`
in `compose/edge/traefik/openclaw.yml`; the table above):

- **Join:** `GET /j/<code>` only, with exactly the gateway's 22-character
  URL-safe code. The gateway redeems it once (about 10 minutes, rate limited
  per client IP, an opaque 404 on any miss).
- **Main socket and worker socket:** a WebSocket upgrade on `/` and on
  `/__openclaw__/worker` that carries neither `Origin` nor `Cookie`. A browser
  always sends `Origin` on a WebSocket, so it can never take these routes and
  keeps signing in. The node authenticates inside the socket (bootstrap token,
  then its device token), so the gateway's own device auth is the only gate,
  exactly as on the phone app's route. The User-Agent is not used: the node's
  WebSocket client sends none.

The cloud-worker artifact routes (`/__openclaw__/worker-bootstrap`, `-bundle`,
`-transfer`) are not opened: a browser-only node host does not use them.

**The alternative, weighed.** Keeping trusted-proxy and using the gateway's
`gateway.auth.password` is not possible across the network: it is honoured
only for clean loopback/direct callers (see "Why the service clients go
through the edge"), and the node host is another machine. Switching to token
mode would undo the sign-in gate for the dashboard. So the node host gets
routes that bypass the identity check and lean on the gateway's own device
auth, as the phone app already does.

**The doctor finding stays.** `core/doctor/node-hosting-preconditions`
`machine-client-auth` at `gateway.auth` is a config-only check, so it cannot
clear while `gateway.auth` has no token/password and the mode is
trusted-proxy; `scripts/rehearse-openclaw-bump.sh` keeps tolerating exactly
that finding. A node host enrolling through these routes is the proof that the
path works.

**Enrolling a node (operator, after the routes are deployed).** The machine
that hosts the node is chosen separately.

1. On the gateway: `openclaw devices join-code` (admin credentials). Use the
   `https://<name>:18789/j/<code>` URL it prints (the Serve origin).
2. On the node machine: `openclaw connect <join-url> --service --commands
   browser.proxy`. `--commands` restricts the advertised surface to the
   browser proxy (no `system.run`); without it the node declares the full
   default surface and bootstrap enrolment approves it.
3. `openclaw nodes list` shows the node connected, advertising `browser.proxy`
   only. Later command or capability expansion still needs `openclaw nodes
   approve`.
4. Route browser calls to it: `gateway.nodes.browser.node` (the node's id from
   `nodes list`) in `compose/openclaw-gateway/platform.patch.json`, in the PR
   that follows once the machine exists.

**Rehearsal on a throwaway replica** (`docs/runbook.md` "OpenClaw behind the
sign-in gate" shape: a copy of live state, never the live gateway): mint a
join code on the replica; enrol a throwaway node through the edge routes with
`--commands browser.proxy`; check `nodes list`; then check refusals through the
same routes: a join code replayed (404), a wrong code (404), a WebSocket with no
token (refused by the gateway's connect), and a plain browser request to `/`
(sign-in redirect). `test_edge_routes.py` evaluates the real `openclaw.yml`
rules against sample requests (node join, both sockets, browser look-alikes
with `Origin` or `Cookie`, other methods and paths, the worker-artifact paths,
the phone app, the sign-in callback) and asserts which router wins each. It
evaluates the rules in Python, so it does not replace a throwaway Traefik with
the real file for a change to the rule grammar.

### Before the cutover

Run these from the deployed checkout (`/srv/lifekit-stack`) after this
change's merge deploy. That deploy creates `openclaw-ingress`, starts the
edge's two OpenClaw entrypoints, and moves Prometheus' scrape onto the edge
while the gateway is still in token mode.

1. **The scrape.** `curl -s --data-urlencode 'query=up{job="openclaw"}'
   http://127.0.0.1:9090/api/v1/query` shows value `"1"`. A `0` with the
   target's error `403 Forbidden` means `gateway.trustedProxies` does not
   list the edge (`10.231.78.2`): run a deploy, which adds it. The cutover's
   preflight refuses in that state.
2. **The password.** It is already in the master file. Render it into the
   env file; nothing restarts:

   ```bash
   sudo bash scripts/secrets/render-stack-env.sh
   ```

3. **Logto callback.** Give the gate's application the third port's callback
   and sign-out URIs. `set-redirects` replaces each list, so name all three
   ports:

   ```bash
   sops exec-env <file>.sops 'python3 scripts/identity/logto-admin.py set-redirects "lifekit sign-in gate" \
     --redirect-uri https://<name>:18790/oauth2/callback \
     --redirect-uri https://<name>:18791/oauth2/callback \
     --redirect-uri https://<name>:18789/oauth2/callback \
     --post-logout-uri https://<name>:18790/ --post-logout-uri https://<name>:18791/ \
     --post-logout-uri https://<name>:18789/'
   ```

4. **finance-sentry** (operator step in that repository, no code change). Its
   agent calls OpenClaw's OpenAI-compatible API, and that must now go
   through the edge. In finance-sentry's `docker/.env.sops`, set
   `OPENCLAW_GATEWAY_URL` to `http://openclaw-edge:18893`, keep its
   `OPENCLAW_GATEWAY_TOKEN` as it is, and redeploy finance-sentry. The
   cutover's preflight checks it: it reads only that one variable,
   `Agent__OpenClaw__BaseUrl`, from the `finance-sentry-api` container,
   and refuses while it points anywhere but `openclaw-edge:18893` (a box
   without finance-sentry passes). The companion hook
   trigger (`Companion__AgentTriggerUrl`, `http://openclaw-gateway:18789`)
   stays as it is.
5. **lifekit-dashboard.** Nothing: it does not call the gateway.
6. **The owner's email.** List the emails the gate admits and pick the
   owner's:

   ```bash
   sops exec-env <file>.sops 'python3 scripts/identity/logto-admin.py role-users admin'
   ```

### Cutover

One command. It checks everything above before it changes anything: the
password and token are in the env file, the edge answers a browser with the
sign-in redirect and the phone app's dashboard tab with the gateway,
`gateway.trustedProxies` lists the edge, Prometheus scrapes through the edge, finance-sentry calls through it, and
Serve publishes `:18789` without Funnel. Then it:

- saves `gateway.auth`, `gateway.trustedProxies`,
  `gateway.controlUi.allowedOrigins` and Serve's `:18789` target to
  `/srv/lifekit-secrets/openclaw-sso-rollback.json` (0600);
- dry-runs the config patch inside the running gateway;
- stops the gateway and patches `gateway.auth` to trusted-proxy (owner's
  email only), `trustedProxies` to exactly the edge, and adds
  `https://<name>:18789` to `allowedOrigins`;
- starts the gateway without its published port and points Serve's `:18789`
  at `127.0.0.1:18892`;
- checks the result (CLI health, the browser redirect, the app route, Serve,
  and the scrape) and rolls back on its own if anything is off.

The gateway restarts once, as on any deploy that recreates it.

```bash
cd /srv/lifekit-stack
sudo bash scripts/openclaw-sso.sh cutover --operator-email <owner email>
```

**Live check, phone first.** Open the OpenClaw app. It shows the gateway
connected, the dashboard tab loads, and a message to the agent is answered.
Then open `https://<name>:18789/` in a browser: Logto's sign-in (or none if
already signed in on another surface: the cookie is shared), then the
dashboard, with no token asked for. `sudo bash scripts/openclaw-sso.sh check`
reports the mode and Serve target any time. If the phone does not connect,
roll back.

### Rollback

```bash
sudo bash scripts/openclaw-sso.sh rollback
```

The rollback restores exactly what the cutover saved: `gateway.auth`,
`trustedProxies`, `allowedOrigins` and Serve's `:18789` target. The gateway
comes back in token mode with `127.0.0.1:18789` published, which is today's
routing. If one of its steps fails, it keeps the saved file and says so; fix
the cause and run it again. Without a saved file, it restores token mode with
the gateway token's env reference, re-derives `trustedProxies` and points
Serve at `127.0.0.1:18789`.

Leave Prometheus, finance-sentry and the extra Logto URIs as they are: the
internal routes work in token mode too. The restored `trustedProxies` holds
the edge (the deploy keeps it there in token mode); without a saved file the
rollback adds it back with the host's bridge address.

**Rotating.** The password: `sops set` plus render, then a deploy (it
recreates the gateway). The gateway token: also restart the edge's Traefik
(`docker restart edge-traefik-1`), because it reads the token
once at start (`docs/secrets.md`).

## Metrics census

Every series Prometheus keeps and every panel on the Box dashboard has a named
reader, or it goes (issue #802). The record is [`docs/metrics-census.md`](metrics-census.md):
one row per scrape job and per node-exporter textfile gauge (series exposed, kept and
read, its readers, a keep/trim/drop verdict), one per metric name a reader uses, one
per dashboard panel with what points at it, and one per dashboard with its opens in
the last 30 days and its rule.

- **The trim.** Each job in `compose/observability/prometheus/prometheus.yml` has
  `metric_relabel_configs` that keep the read names (keep-list on `__name__`) or, when
  nothing reads the job, drop every name (`*unread`). `up` and the `scrape_*` series
  are not relabelled, so the target-down alert and the platform contract's `scraped`
  item still see every target. They are not all the contract reads: its `labels` item
  looks for stored series carrying `exported_job` or `exported_instance` (a target's
  own `job`/`instance` label, renamed), so every trim keeps those whatever their name
  (keep-list `[^;].*|;[^;].*|;;(?:<names>)` on `exported_job`, `exported_instance`,
  `__name__`; `*unread` drops only series with neither). The lint fails a job whose
  relabelling would drop them.
- **Loki retention after the merge.** `loki-config.yml` is a single-file bind mount
  and the deploy does not restart Loki, so the merge deploy leaves it on the old
  retention. Once the deploy is green, recreate it on the VPS:
  `docker compose -p compose --env-file /srv/lifekit-secrets/stack.env -f /srv/lifekit-stack/compose/docker-compose.yml up -d --force-recreate loki`,
  then check `curl -s http://127.0.0.1:3100/config | grep retention_period` shows 7
  days (`1w`), not 14.
- **Dashboard opens after the merge (issue #908).** The merge deploy recreates
  Grafana with router logging on (its environment changed), but not Loki or the OTel
  collector, whose configs are bind mounts. Until both are recreated, the collector
  ships every new request line to Grafana's own 7-day stream and no open reaches the
  31-day one. Once the deploy is green, on the VPS:
  `docker compose -p compose --env-file /srv/lifekit-secrets/stack.env -f /srv/lifekit-stack/compose/docker-compose.yml up -d --force-recreate loki otel-collector`,
  then check `curl -s http://127.0.0.1:3100/config | grep -A4 retention_stream` shows
  the `grafana-dashboard-opens` selector at 31 days (`4w3d`), and, after opening a dashboard,
  `curl -s -G http://127.0.0.1:3100/loki/api/v1/query_range --data-urlencode 'query={service_name="grafana-dashboard-opens"}'`
  returns its line.
- **The lint.** `python3 scripts/lint/metrics-census.py` (pre-commit, and CI's
  `data-flow` job) fails when a job or a repo textfile gauge has no row, a verdict
  disagrees with the job's relabelling, an alert, recording rule, panel or the census
  script itself reads a name with no names row, or one its job drops at scrape, a
  panel has nothing pointing at it, or a dashboard's row breaks the 30-day rule
  (below).
- **A new reader.** To alert or chart on a name that is dropped today, add it to its
  job's keep-list (or turn the job's `*unread` into a keep-list), then run
  `python3 scripts/lint/metrics-census.py --live --write` on the box and set the row's
  verdict. A new exporter lands with its keep-list and its row in the same PR.
- **Monthly.** `.github/workflows/metrics-census.yml` (self-hosted, the 1st of each
  month, or `gh workflow run metrics-census.yml`) runs `--live --write` and opens a PR
  as the release bot. The stamp line records the series count; the dashboards table
  records each dashboard's opens in the last 30 days, counted in Loki's
  `grafana-dashboard-opens` stream (`docs/metrics-census.md` "Dashboard opens": the
  source and its cost). The PR's lint names each dashboard under the 30-day rule with
  no open, and the PR removes it from provisioning with its panels and the series only
  it reads; a trial that ended fails the lint until its rule is set. The Claude Code
  dashboard's trial ends at the 2027-01-01 census: set its rule to `30-day`, and the
  lint decides it from its opens. While the stamp counts opens before the stream's
  first line (box-wide only), a zero does not decide, and the dashboard stays a month.
- **The Box dashboard.** Its "Series in Prometheus" panel shows the series stored, the
  samples the targets expose before relabelling, and the series stored before the
  census trim (26,594 on 2026-12-07, `count({__name__=~".+"})` that day), so a creeping count is seen. Its Alerts row lists every
  provisioned rule's state: the one place `severity: warning` rules, muted on the
  phone, are visible with their state.

## Container console logs in Loki

The OTel collector tails every container's Docker json-file log (read-only) and
ships it to Loki's OTLP endpoint, so a container's last stdout/stderr lines
survive the container being recreated. Retention is Loki's 7 days (the metrics
census, `docs/metrics-census.md`), and 31 days for the Grafana dashboard opens the
collector moves to their own stream (see "Metrics census"; it also drops Grafana's
other successful request lines, which router logging adds); only lines
written after the collector started are captured (`start_at: end`).

Each line's `service_name` label is its container's name, so a service's logs
are one selector in Grafana Explore (Loki):

```
{service_name="devclaw-devclaw-mcp-1"}
```

The name comes from the daemon's `log-opts` tag (`{{.Name}}`, see
[Applying the Docker builder cache cap](#applying-the-docker-builder-cache-cap-daemonjson)),
which json-file writes as `attrs.tag` on every line; the collector's
`filelog/docker` receiver moves it to `service.name`. A container created before
the daemon had the opts writes no tag, and its lines keep the old fixed
`service_name="docker"`, as do all lines shipped before the change (until
Loki's retention drops them). `curl -s localhost:3100/loki/api/v1/label/service_name/values`
from inside the network (or Grafana's label browser) lists the names.

Crash forensics: dockerd's exit line (`journalctl -u docker`) gives the container
id; query it by name, or by id for a pre-tag line:

```
{service_name="docker"} | container_id=~"<id prefix>.*"
```

`container_id` and `log_iostream` (`stdout`/`stderr`) are structured metadata,
not labels. For a pre-tag line, map id to name with
`docker ps -a --no-trunc --format '{{.ID}} {{.Names}}'` (live containers) or the
dockerd journal for containers already gone.

The collector's own Loki export errors are not shipped (they would feed back
into the pipeline while Loki is down); they stay visible via `docker logs`.

## Reminder bot

Compose project `reminder-bot` (`compose/reminder-bot/`): one Telegram
long-polling reminder bot (Python, python-telegram-bot, SQLite). It publishes
no port and takes no inbound traffic; the database is the `reminder_data` named
volume at `/data`, `TZ` is `Europe/Dublin`, and the container is
`reminder-bot-reminder-bot-1`. Its log ships to Loki like every container's
([Container console logs in Loki](#container-console-logs-in-loki)).

The bot's source repo is private and publishes no image, and the deploy account
cannot read it, so the image is built by an operator account that can (its
existing `gh` login, read-only), from the commit in
`scripts/reminder-bot/PIN`:

```bash
bash scripts/reminder-bot/build-image.sh            # builds reminder-bot:<short sha>; skips if it exists
bash scripts/reminder-bot/build-image.sh --check    # exit 1 if the tag is absent
```

**Build before the merge that adds or bumps the pin**, then deploy. A pin bump
is a PR that edits `PIN`; the new tag is a different image, so the old one stays
for rollback until a prune. `deploy.sh` runs the `--check` before it brings the
project up: with the image absent it prints a red failure naming the build
command, leaves the other projects as they were, and goes red at the end. It
skips the project with a yellow warning while `REMINDER_BOT_TOKEN` is not yet in
the rendered env file (`docs/secrets.md`).

First bring-up, after the token is in the master file: merge, `sudo bash
scripts/secrets/render-stack-env.sh`, then a deploy (CI on the next merge, or
`workflow_dispatch` on CI).

Verify, read-only:

```bash
docker logs --tail 20 reminder-bot-reminder-bot-1     # the polling log line, no error
docker exec reminder-bot-reminder-bot-1 python -c "import asyncio, os; from telegram import Bot; print(asyncio.run(Bot(os.environ['BOT_TOKEN']).get_me()).username)"   # getMe
```

The platform contract label is `none`: the bot has no HTTP surface to declare
health or metrics on, so liveness is the container's state and its log. The
database is on the volume only; there is no backup yet.

## Workout manager (wger)

Compose project `wger` (`compose/wger/`): [wger](https://github.com/wger-project/wger),
the self-hosted workout manager behind the owner's phone app (gym schedule,
exercise technique, sets checked off), with Kit setting the program through
its REST API. Five containers, all `lifekit.contract: none` (an upstream app):
`wger-nginx-1` (static, media and the proxy), `wger-web-1` (Django + gunicorn),
`wger-db-1` (Postgres), `wger-cache-1` (Redis, nothing to back up) and
`wger-powersync-1` (the app's offline-sync service, "PowerSync" below). Images
are pinned to exact versions; `scripts/check-wger-compose.py` fails the deploy
before `up` if one is not, if the database or media leave their named volumes
(`postgres_data`, `media`), if a port is not loopback-bound, if one of `web`'s four
secrets or the PowerSync storage password is empty once wger is meant to be up, if
`db` loses `wal_level=logical`, or if the network rules for Kit's route to wger or
for PowerSync's network break ("Kit and wger", "PowerSync" below).

**Setup.** The secrets (`WGER_SECRET_KEY`, `WGER_DB_PASSWORD`, the sign-in pair below and the PowerSync storage password, "PowerSync" below) are keys in the master
file with inventory rows in `docs/secrets.md`, so the next deploy renders them into the
env file and brings the project up; until `WGER_SECRET_KEY` and `WGER_DB_PASSWORD` are
present `deploy.sh` prints a warning and skips it. Values never in git. To rotate one, set a fresh value and redeploy (the
database password also needs the role changed, see the inventory row):

```bash
openssl rand -hex 32 | scripts/set-secret.sh master WGER_SECRET_KEY
openssl rand -hex 32 | scripts/set-secret.sh master WGER_DB_PASSWORD
```

**App sign-in keys.** The mobile app signs in with a token (allauth headless
JWT), signed with an RS256 keypair: `WGER_JWT_PRIVATE_KEY` and `WGER_JWT_PUBLIC_KEY`
in the master file (inventory rows in `docs/secrets.md`), passed to `web` as
`JWT_PRIVATE_KEY` / `JWT_PUBLIC_KEY`. Each is a single-line base64url JWK, so it
passes the env file render and compose interpolation unchanged. Without them the
app's login answers a server error (`Unable to load PEM file`) while the web
sign-in still works; with either empty, `check-wger-compose.py` fails the deploy.
The image's default keys are refused, so generate a fresh pair with wger's own
command and store both lines through `scripts/secrets/edit.sh master` (never
printed, never in git or a PR):

```bash
docker run --rm --entrypoint python3 -e DJANGO_DB_ENGINE=django.db.backends.sqlite3 \
  -e DJANGO_DB_DATABASE=/tmp/x -e SECRET_KEY=x -e DJANGO_DEBUG=True \
  wger/server:2.7.0 manage.py generate-jwt-keys    # JWT_PRIVATE_KEY= / JWT_PUBLIC_KEY= lines
```

**Rotating the pair signs the app out:** every issued token stops verifying, so
the app must log in again (the web session sign-in is unaffected). Always rotate
the two keys together, then render and redeploy.

The deploy derives `WGER_SITE_URL` (`https://<host>.<tailnet>.ts.net:8480`) from the
tailnet name; set `WGER_SITE_URL` in the env file to override. The database
password is set on the first boot of an empty volume only.

**Phone access.** nginx binds `127.0.0.1:8480` and nothing else; Tailscale Serve
publishes it on the tailnet name, tailnet-only, never Funnel (the same pattern
as the identity ports). The sign-in gate (`edge`) is not in front of it: the
wger mobile app cannot follow a browser sign-in, so wger's own login is the
gate and `ALLOW_REGISTRATION` is `False`.

```bash
sudo tailscale serve --bg --https=8480 http://127.0.0.1:8480
tailscale serve status        # 8480 -> 127.0.0.1:8480, "(tailnet only)"
```

In the wger mobile app, set the server address to
`https://<host>.<tailnet>.ts.net:8480` and log in with the owner account.

**Owner account and API token (operator; run by hand, values stay on the host).**

```bash
docker exec -it wger-web-1 python3 manage.py createsuperuser    # prompts for username and password
docker exec wger-web-1 python3 manage.py drf_create_token <username>    # prints the API token once
```

Store the token the way every other secret is stored (`docs/secrets.md`); it
never goes in git or a PR. Revoke by deleting the user's token in the Django
admin (`/admin/authtoken/tokenproxy/`) and run `drf_create_token` again.

**Exercise sync (first start, then whenever the catalogue should refresh).**
The exercise database, images and videos come from the upstream instance
(`https://wger.de`); the web container has egress for it. Wait until
`docker compose -p wger ps` shows `web` healthy (first start runs migrations
and takes minutes), then:

```bash
docker exec wger-web-1 python3 manage.py sync-exercises
docker exec wger-web-1 python3 manage.py download-exercise-images
docker exec wger-web-1 python3 manage.py download-exercise-videos
docker exec wger-web-1 python3 manage.py warmup-exercise-api-cache
```

The first run downloads a few GB into the `media` volume; it is safe to
re-run (it updates in place).

**REST API (what Kit calls).** Base path `https://<host>.<tailnet>.ts.net:8480/api/v2/`
(tailnet only), header `Authorization: Token <token>`. `GET /api/v2/version/`
needs no credentials and is the health probe.

**Update.** Change the pinned tags in `compose/wger/docker-compose.yml` in a
PR (wger first; read its release notes, minor bumps run migrations on start),
take a database dump first (below), merge; the deploy recreates the project.
Roll back by reverting the tag; a migration that already ran needs the dump
restored too.

**Backup and restore.** The Postgres database (accounts, routines, logged
sets) goes off-box nightly with the other databases: `wger.dump.age`
([Off-box backup (R2)](#off-box-backup-r2)). Media is not in that set: the
catalogue images and videos re-download with the exercise sync, and the
owner's uploads are not used. A manual dump and restore:

```bash
docker exec wger-db-1 sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' > wger-$(date -u +%Y%m%d).dump
docker stop wger-nginx-1 wger-web-1
docker exec -i wger-db-1 sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner' < wger-<date>.dump
docker start wger-web-1 wger-nginx-1
```

From an off-box set, replace the redirect with `age -d -i $K set/wger.dump.age |`
as in the Off-box backup restore steps. Then run the exercise sync again if the
`media` volume is empty.

### PowerSync (the phone app's sync service)

The app signs in, then asks wger for a sync URL (`GET /api/v2/powersync-token`) and
syncs its offline copy through the separate PowerSync service. Without that service
the app stops on "Sync service unreachable". `powersync` is
`journeyapps/powersync-service` (pinned, `start -r unified`), configured with
upstream wger's own files in `compose/wger/powersync/` (`powersync.yaml`,
`sync_rules.yaml` unchanged; the service does not watch them, a change needs a
redeploy). How it hangs together:

- **Address.** wger returns `SITE_URL/ps/` (`POWERSYNC_URL_PATH=ps`, `POWERSYNC_URL`
  unset); nginx proxies `/ps/` to `powersync:8080`. So the app reaches it on the same
  tailnet-only address as wger (Tailscale Serve, never Funnel); no new published port.
- **Source.** wger's Postgres, over logical replication: `db` runs with
  `wal_level=logical` and the `powersync` publication comes from wger's own
  migration (core 0027). Sync buckets are stored in the `powersync` schema of the
  same database, owned by the role `powersync_storage` that `web` creates (wger's
  `setup-powersync-storage`, idempotent, run before the app starts on every boot)
  with the password `WGER_POWERSYNC_STORAGE_PASSWORD`.
- **Auth.** The service fetches wger's public JWKS (`web:8000/api/v2/powersync-keys`,
  the public half of `WGER_JWT_*`) to verify the app's tokens, so no extra key.
- **Networks.** `powersync` joins `backend` (db, web) and the internal `powersync`
  network it shares with nginx only; no `default`, so no egress. Read-only root,
  `cap_drop: ALL`, the same memory and pid limits as the rest.
- **Secret.** `WGER_POWERSYNC_STORAGE_PASSWORD` in the master file (inventory row in
  `docs/secrets.md`; `openssl rand -hex 32 | scripts/set-secret.sh master
  WGER_POWERSYNC_STORAGE_PASSWORD`). `check-wger-compose.py` fails the deploy while
  it is empty.

**Bring up.** Merge to `main`; the CI deploy does it all, with the secret in the
master file first (the deploy fails before `up` otherwise):

1. The deploy recreates `db` with `wal_level=logical` (a Postgres restart of a few
   seconds on the same named volume; the data is untouched; wger answers 502/503
   meanwhile), then `web` (runs `setup-powersync-storage`, then the usual start),
   then `powersync`, then `nginx`.
2. The deploy runs `scripts/check-wger-powersync.py` (below) and goes red if it fails.

Take the dump first ("Backup and restore") when you want a safety net; nothing in
this step changes existing tables.

**Verify.**

```bash
python3 scripts/check-wger-powersync.py http://127.0.0.1:8480 --wait 120
# ok (.../ps/ live and ready, keys served); checks GET /ps/probes/liveness,
# /ps/probes/readiness and /api/v2/powersync-keys through nginx
python3 scripts/check-wger-powersync.py https://<host>.<tailnet>.ts.net:8480    # the tailnet path the app uses
docker exec wger-db-1 psql -U wger -d wger -c 'show wal_level' -c 'select slot_name, active from pg_replication_slots'    # logical; a powersync_* slot, active
docker logs --tail 20 wger-powersync-1
```

Then open the wger app: it passes the "Sync service unreachable" screen and the
workout data loads. If the app still cannot reach it, run the check against the
tailnet address; a 502 there with the loopback check passing is Tailscale Serve
(`tailscale serve status` must show `8480 -> 127.0.0.1:8480`).

**Troubleshooting.** `/ps/probes/readiness` failing while liveness passes: read
`docker logs wger-powersync-1`; a storage-login error means the role and the env
password differ (`docker exec wger-web-1 python3 manage.py setup-powersync-storage`
resets the role to the password in the env file); a "publication does not exist"
error means wger's migrations have not run (wait for `web` healthy). After a
`WGER_SITE_URL` change the app needs to sign in again.

**Roll back.** A logical replication slot outlives its client, and an unread one
holds WAL on the volume without bound, so drop it before the revert lands:

```bash
docker stop wger-powersync-1    # an active slot cannot be dropped
docker exec wger-db-1 psql -U wger -d wger -c "select pg_drop_replication_slot(slot_name) from pg_replication_slots where slot_name like 'powersync%'"
```

Then revert the PR and let the deploy run: `powersync` disappears, nginx drops
`/ps/`, and `db` returns to the default WAL level (a few seconds of Postgres
restart). The `powersync_storage` role, the `powersync` schema and the
publication stay in the database and are harmless; to remove the first two, as
the database owner: `DROP SCHEMA powersync CASCADE; DROP ROLE powersync_storage;`
(the publication belongs to wger's migration; leave it). Nothing in the owner's workout data is
touched either way. Rotating `WGER_POWERSYNC_STORAGE_PASSWORD`: set the new value,
redeploy; `web` re-applies it to the role on start.

### Kit and wger

Kit's `workout-log` skill talks to wger with `wger.py` (`skills/workout-log/`): `routine`
writes Kit's `routines/gym.json` into wger as a routine, `logs` reads the workout logs back
(date range, exercise, sets, reps, weight), `nutrition`, `profile`, `log-write` and `log-delete`
fill the app and take a logged session back ("Fill the app" below), `check` proves the URL and the token. No new
service: the same skill, installed by the deploy (`scripts/ensure-skills.sh`).

- **Base URL.** `WGER_BASE_URL` for the skill's run; the script's default is
  `http://wger-nginx-1:8080`, wger's nginx on its own network with the gateway. The owner's
  browser and phone use `https://<host>.<tailnet>.ts.net:8480`, the tailnet-only Tailscale
  Serve front (above); that URL is not reachable from inside the gateway container (checked
  2026-11-23: connection refused). So the external network `wger-gateway` (internal, no
  route off the box; `scripts/deploy.sh` creates it before either project's `up`) carries
  the call: `compose/wger/docker-compose.yml` puts nginx on it and
  `compose/openclaw/docker-compose.yml` puts the gateway on it, and nothing else joins it.
  No new published port, wger stays tailnet-only; `web`, `db` and `cache` stay on their own
  networks, and no wger service is on the wide `lifekit-shared` network. The deploy runs
  `scripts/check-wger-compose.py` before `up`: it fails the deploy if nginx is off
  `wger-gateway`, any other wger service is on it or on `lifekit-shared`, or the network
  stops being external. Docker's DNS answers the container name `wger-nginx-1` on every
  network the container is on (checked 2026-11-23 on a scratch internal network: the name
  resolved and `wger.py check` ran from a container that shared only that network). From the
  host, `WGER_BASE_URL=https://<host>.<tailnet>.ts.net:8480` also works and proves a token.
  Apply order after the PR deploys: the deploy creates the network, brings wger up (nginx
  joins), and recreates the gateway (it joins); until the gateway container is recreated the
  skill answers exit 4 "unreachable".
- **What was inferred about `routines/gym.json`.** The live file is host state this repo
  never held, so `wger.py routine` reads the shape from the notes about it, not from the
  file: `days` (a list, or an object keyed by weekday; `split`, `program`, `schedule` are
  accepted names) of `{day, name, exercises}`; each exercise `{name, sets, reps, weight}`
  with `reps` a number, `"8-12"` or `[8, 12]`, `weight` in kg and optional, and optional
  `aliases` and `wger_exercise` (a wger exercise id). Every other field (steps,
  progression and deload rules, cardio, notes) is ignored. If the real file differs in a
  way that matters (for instance exercises under another key), `routine` fails before
  writing anything and says what it did not find; adjust `load_program` in `wger.py`.
- **Where the token lives.** `WGER_API_TOKEN` is a key of the gateway secrets file
  `secrets/lifekit-gateway.env.sops` (inventory row in `docs/secrets.md`). The platform
  patch gives the skill an `apiKey` SecretRef to it (`skills.entries.workout-log.apiKey`,
  id `wger-api-token`, the `sops` provider); the skill's `primaryEnv` makes OpenClaw hand
  the value to the skill's run as `WGER_API_TOKEN`, and `wger.py` sends it only as
  `Authorization: Token <token>`. The deploy applies the patch and runs
  `openclaw secrets reload`; there is no env file and no plaintext copy on the host.
- **Apply on the host.** The deploy installs `wger.py` into kit's workspace
  (`scripts/ensure-skills.sh`); its `apiKey` SecretRef is a platform key
  (`compose/openclaw-gateway/platform.patch.json`), which the deploy applies and compares on every run. The token exists only inside a skill run, so verify by asking Kit to run
  `wger.py check` once (version, then an authenticated profile read).
- **Rotate** (on exposure, or after a revoke): mint a new token for the owner account and
  pipe it straight in; the value is never printed or kept in a file.

  ```bash
  docker exec wger-web-1 python3 manage.py drf_create_token --reset <owner username> \
    | grep -oE '[0-9a-f]{40}' | scripts/set-secret.sh gateway WGER_API_TOKEN
  ```

  Merge the PR it opens; the deploy's `openclaw secrets reload` picks the value up, with
  nothing to restart. Set the inventory row's "Last rotated" date in the same or the next PR.
- **Replacing a routine.** `wger.py routine --replace` builds the new routine in full first,
  and deletes the old one only after that succeeded; a failed build deletes the half-built
  routine and leaves the old one (exit 4). Deleting a routine in wger 2.7 also deletes the
  workout logs and sessions attached to it (`WorkoutLog.routine` and `WorkoutSession.routine`
  are `on_delete=CASCADE`), so `--replace` first asks wger whether the old routine has any
  and, if so, refuses with exit 1 and writes nothing: write the new one under another
  `--name`. A routine with no history is safe to replace.
- **How the writer was checked.** The payloads and query parameters in
  `scripts/tests/test_wger_skill.py` are validated against wger 2.7.0's own OpenAPI schema
  (`scripts/tests/fixtures/wger-openapi-2.7.0.json`, the part of the live instance's
  `/api/v2/schema` the client uses; regenerate it when wger is bumped), and one full write,
  a `--replace` over history, a rollback and the log read-back were rehearsed against a
  throwaway `wger/server:2.7.0` (own sqlite database, scratch network, no live volume,
  removed afterwards). wger drops unknown fields and query parameters silently, so the
  schema check is what showed that the `language` filter on exercise names did nothing
  (English is now matched on each row's `language`) and that wger's decimals are strings.
- **Fill the app: `nutrition`, `profile`, `log-write`.** The three commands that put the
  owner's numbers into wger so the app and Kit agree. All three take `--dry-run` (reads wger,
  writes nothing, says what it would do), all three are safe to run again, and none of them
  deletes anything (`log-delete`, below, is the one command that does).
  - `wger.py nutrition <plan.json>`: one nutrition plan, `{"name": "Cut 85 kg", "kcal": 2300,
    "protein": 190, "carbs": 220, "fat": 70}` (optional `fiber`, `start`, `end`; `start`
    defaults to today). The name is wger's plan `description` (80 characters at most) and is the
    identity: a plan with that name is created when absent, patched on only the goals that
    differ, and left alone when they match; two plans with the same name make it stop (exit 1)
    and ask for the extra to be deleted in the app. The goals live in the owner's health page;
    the file is built from them, never written into this repo.
  - `wger.py profile [--birthdate YYYY-MM-DD] [--height CM] [--weight KG] [--date YYYY-MM-DD]`:
    patches the profile fields wger 2.7 exposes (`birthdate`, `height`, 140-230 cm) when they
    differ, and adds a weight entry for `--date` (default today). A day has one entry: running it
    again with the same weight changes nothing, with another weight corrects that day's entry.
  - `wger.py log-write "<exercises>" [--date YYYY-MM-DD]`: the session line Kit takes
    (`hack squat 3x10@60kg, bench press 8,8,6@60kg`; `@bw`, `lb` and uneven sets work) becomes
    one wger workout log per set. Each exercise is linked to the routine whose dates cover the
    day (the latest start wins) and its slot entry; a typed name resolves to the routine's own
    exercise when it matches that exercise's name or alias (so `biceps curl` logs to the
    routine's `Dumbbell Curl`, 1931, not wger's other curls) and falls back to the built-in
    alias map only when the routine has none; `--dry-run` prints the exercise id and whether it
    is a routine slot; an exercise that is not in the routine, or a
    day no routine covers, is still logged, without the link. It is idempotent per date and
    exercise: wger already holding identical sets prints `unchanged`; holding only the first sets of the
    line (a run cut short by a wger error) writes the rest, so sending the line again repairs it;
    holding anything else (other reps, weight or unit) exits 1 and writes nothing (correct those
    in the app). An exercise wger has no name for
    fails alone (exit 1, `wger_exercise` hint) while the others are written. It is how the skill
    logs a session (wger is the one record, issue 848): the skill reads the day back with
    `wger.py logs` before it says "Logged", and a non-zero exit is reported in Kit's reply.
  - `wger.py log-delete <YYYY-MM-DD> <exercise> [--dry-run]`: takes back a logged session (a wrong or
    test one): deletes that exercise's workout logs for the date, then each workout session that
    held one of those logs and is empty afterwards (a session still holding another exercise's
    logs, or one that held none of the deleted logs, such as an app-made session with notes,
    stays), and prints what it removed; run again it says `nothing to remove`. `--dry-run` only
    says what it would remove. `bicep(s) curl` is a built-in spelling of wger's `Dumbbell Curl`
    (1931, the plain curl; another curl needs `wger_exercise` or an alias in `gym.json`).
    The two DELETE endpoints are not in the OpenAPI fixture wger generated, so the fixture
    carries them by hand until it is regenerated.
  - Failures: a value wger refuses (HTTP 400, for instance a height outside its limits) is exit 4
    with wger's message; exit 2, 3 and 4 otherwise mean what they mean for every command (no
    token, token rejected, wger unreachable). The payloads are checked against the schema
    fixture, which has carried the nutrition plan, weight entry and profile PATCH endpoints
    since 2026-11-25, so a wger bump that renames a field fails the test, not the owner's
    session.
- **When the token is revoked** (deleted or reset in wger's admin): every `wger.py` call
  exits 3 with `wger rejected the token (HTTP <code>): it is revoked or wrong` (wger 2.7.0 sends 403, other versions 401); Kit says so,
  stops, and nothing is written. Rotate as above. Exit 2 (`WGER_API_TOKEN is not set`)
  means the value never reached the run: check that the deploy applied the `apiKey` ref
  (`platform.patch.json`) and that the deploy's `openclaw secrets reload` ran.
- **Not covered here:** the wger deploy, the owner account, exposure beyond the tailnet.

## learn-mcp (the study coach's connector)

learn-mcp is a claude.ai custom connector (an MCP server, streamable HTTP, the
official MCP Python SDK) over learnclaw's learning record. The browser study
coach in claude.ai uses it to read today's problem and the owner's gaps, and to
save a row when the owner says so. It is the one public path this stack
serves (the other Funnel entry is the existing 443 root; see "Public Funnel
allowlist"), and it has exactly two tools:

- **`learning_context`** (read only). It returns today's offered `leetcode:`
  row, or on Tue/Thu/Sun "no problem today" with the next pick. It also returns
  the open problems, the week line from `daily.py week`, the last few rows, the
  learning page's In-progress lines, and the newest gaps from the LearnHarness
  mirror (wrong, don't-know, skipped or low-confidence answers, and skipped
  practice problems) with the mirror's newest session date. The mirror is
  mounted read-only.
- **`record_artefact`** (append). It runs `skills/learning-record/record.py
  append` for today's date and nothing else. That is the same writer learnclaw
  uses, under the same directory lock (`daily.py` calls it in-process), so two
  writers never lose a row, and a row the vault lint refuses is rolled back.

There is no other tool, no exec, and no path argument. The service
(`compose/learn-mcp/`, compose project `learn-mcp`, container
`learn-mcp-learn-mcp-1`, port 8099) runs as uid 1000 (the vault's owner, never
root), with a read-only root filesystem, `/tmp` on tmpfs, every capability
dropped, no Docker socket, and two host mounts:

- **The vault, read-only** at `/vault`. `learning_context` reads the learning
  page, and record.py's lint (the vault's `bin/lint.sh --changed`) reads the
  rest of the vault and its git history. A read-only `.git` is enough for that.
- **`domains/learning/`, read-write**, mounted over it at `/vault/domains/learning`.
  This is the service's whole write surface. record.py needs the page's
  directory, not only the page, for two reasons. It writes the row to a sibling
  temp file and renames it over the page; a rename onto a single-file bind mount
  fails, and a file mount would go stale when the vault sync replaces the page.
  It also takes its lock on that directory. So the page has the directory to
  itself (issue 918), and the other `domains/` pages stay read-only. The page is
  pinned by `LEARNING_PAGE` in the compose file and no tool argument can change
  it. A test calls both tools with path-shaped values on a fixture vault that is
  read-only except `domains/learning/`. The learning page is the only file that changes.

The LearnHarness mirror is the third mount, read-only at `/mirror`.

Path: claude.ai → `https://<host>.<tailnet>.ts.net/learn-mcp` (Funnel on 443,
path `/learn-mcp`; Serve strips the prefix and sets `X-Forwarded-For` to the
client address when it has one, replacing what the caller sent) → edge
entrypoint `learn-mcp`, `127.0.0.1:18896` (`compose/edge/traefik/learn-mcp.yml`,
`POST`/`GET`/`DELETE` on `/mcp` only; it keeps Funnel's header and appends its
own hop) → the service. So the service sees `<client>, <edge hop>`, or only
`<edge hop>` when Funnel passed no address. It then checks these in order,
before any tool runs:

1. when Funnel passed the client address, a client outside
   `LEARN_MCP_ALLOW_CIDRS` (default: Anthropic's published outbound ranges
   `160.79.104.0/21,153.61.208.0/20`) gets 403. When it passed none, there is
   no refusal. The bearer alone decides, and the access log line carries
   `"client_address": "absent"` (vault decision 0020);
2. a request without the exact `Authorization: Bearer <LEARN_MCP_TOKEN>`
   (constant-time compare) gets 401;
3. more than `LEARN_MCP_RATE_PER_MIN` (60) requests a minute gets 429;
4. a body over 64 KiB gets 413.

`/health`, `/ready` and `/metrics` answer only unforwarded (in-network)
callers; through the edge they are a 404. The access log is one JSON line per
request: time, source IP, method, status, and the JSON-RPC method and tool
name. Arguments and the token are never logged.

**Off until the token exists.** Merging changes nothing for the service:
`deploy.sh` brings the project up only once `LEARN_MCP_TOKEN` is non-empty in
the rendered env file, and warns and skips otherwise. Its Prometheus targets
file is rendered only while it runs, so an absent service fires no
target-down. The edge's entrypoint goes live on the
merge deploy and answers 502 while the service is off. The deploy's sign-in
gate report (`scripts/deploy-edge.sh check`) lists every public Funnel path
and goes red on anything off its "Public Funnel allowlist" (below).

**Apply (once, on the server).**

1. Generate the token, from the admin account's own clone of this repo (not
   `/srv/lifekit-stack`), with an operator age key:

   ```bash
   bash scripts/learn-mcp/token.sh
   ```

   It writes the token once to the owner-only file
   `~/.config/lifekit/learn-mcp.token` (mode 0600). It hands the token on stdin
   to `scripts/set-secret.sh master LEARN_MCP_TOKEN`, which opens the secrets
   PR with auto-merge, and prints the token nowhere.
2. After that PR merges, render the env and redeploy:
   `sudo bash scripts/secrets/render-stack-env.sh`, then re-run the CI deploy.
   Then `docker compose -p learn-mcp ps` should show the service healthy.
3. Publish the path on the existing 443 Funnel (Funnel stays on for 443; this
   adds one path):

   ```bash
   sudo tailscale serve --bg --https=443 --set-path=/learn-mcp http://127.0.0.1:18896/mcp
   tailscale serve status        # 443: / and /learn-mcp, "(Funnel on)"
   ```

**Connect claude.ai (owner).** Settings → Connectors → add a custom connector:

- URL: `https://<host>.<tailnet>.ts.net/learn-mcp`
- request header: `Authorization: Bearer <the value in
  ~/.config/lifekit/learn-mcp.token>`. Copy it from the file; do not paste it
  anywhere else.
- per-tool permissions: `learning_context` always allowed, `record_artefact`
  ask every time. A save is then always the owner's call.

**Verify.**

```bash
# No token, through the public path: 401, or 403 from outside Anthropic's ranges.
curl -s -o /dev/null -w '%{http_code}\n' -X POST https://<host>.<tailnet>.ts.net/learn-mcp
# The tools, from inside the container (its own token, no output of it):
docker exec learn-mcp-learn-mcp-1 python -c 'import json,os,urllib.request as u; r=u.Request("http://127.0.0.1:8099/mcp", json.dumps({"jsonrpc":"2.0","id":1,"method":"tools/list"}).encode(), {"Authorization":"Bearer "+os.environ["LEARN_MCP_TOKEN"],"Content-Type":"application/json","Accept":"application/json, text/event-stream"}); print([t["name"] for t in json.load(u.urlopen(r))["result"]["tools"]])'
# ['learning_context', 'record_artefact']
docker logs learn-mcp-learn-mcp-1 --tail 5    # src of claude.ai's calls is in 160.79.104.0/21 or 153.61.208.0/20
```

**Known gap to re-check: the client address.** The outbound-range limit
holds only when Funnel passes the client address. Tailscale's serve proxy sets
it from the connection's source; whether a Funnel connection's source is
claude.ai's real address has not been seen on this box yet. After the first
connector calls, read the access log. If the lines carry a `src` in
Anthropic's ranges and no `client_address`, the limit is in force. If they
carry `"client_address": "absent"`, or a `src` that is a Tailscale relay
rather than Anthropic, only the bearer is guarding the path. Note it on the
issue and re-check after each Tailscale upgrade.

End to end, from the coach: in a claude.ai chat with the connector on, ask
for today's problem; `learning_context` answers. Approve one save; the row
appears in `domains/learning/learning.md`, and a second `learning_context` shows it under
the recent rows. After the vault sync the row is on the vault's `main`.

**Rotate.** Run `bash scripts/learn-mcp/token.sh` again, then the render and
redeploy, then paste the new file value into the connector's header. The old
value stops working when the service is recreated.

**Pause.** `sudo tailscale serve --https=443 --set-path=/learn-mcp off`. The
path stops being public and the rest of 443 is untouched. To also stop the
service, use `docker compose -p learn-mcp down`. The next deploy brings it back
while the token is set.

**Retire.** Pause as above. Empty `LEARN_MCP_TOKEN` in the master file
(`scripts/secrets/edit.sh master`), render, and redeploy (the deploy then skips
the project). The skip does not stop a running container, so stop it, with
the old bearer in its env: `docker compose -p learn-mcp down`. Then remove the
connector in claude.ai. The rows it saved stay:
they are the owner's record.

### Public Funnel allowlist

Funnel (the public internet) is allowed on exactly two entries, both on 443:

- 443 `/` → `http://127.0.0.1:3200`, the existing root;
- 443 `/learn-mcp` → `http://127.0.0.1:18896/mcp`, this connector.

Any other public path, a different target behind either path, or Funnel on any
other port turns `scripts/deploy-edge.sh check` red. The deploy then prints
`✗ public Funnel: … see docs/runbook.md "Public Funnel allowlist"`, with the
offending `tailscale funnel :<port><path> -> <target>: PUBLIC and not on the
allowlist` lines above it. To see the live set, run `tailscale serve status`.

- **Remove an unapproved path** (the normal fix): `sudo tailscale serve
  --https=<port> --set-path=<path> off`, or `sudo tailscale funnel
  --https=<port> off` to take a whole port off Funnel. The next deploy's check
  is green again.
- **Add one deliberately**: only with the owner's approval. Add the
  `(port, path)` entry and its target to `ALLOWED` in `scripts/deploy-edge.sh`
  and to the test cases in `scripts/tests/test_deploy_edge.py`, and list it
  here, in the same PR. Publish it after that PR merges.

If the check is still red once no Funnel line is, the remaining lines are the
sign-in gate's: see "Tailnet sign-in gate".

## Ledger persona from finance-sentry

finance-sentry's `agent/ledger/` is the source of truth for the finance agent's
persona (its README, "Composition model"): the OpenClaw persona is
`persona.core.md` + `adapters/openclaw.md`. `scripts/ledger-persona/ledger-persona.py`
fetches those two files at the commit in `scripts/ledger-persona/PIN` (read-only,
through `gh api` on the contents API with gh's existing login; no secret is
added), joins them with a `---` rule, and writes the result to the finance
agent's workspace `AGENTS.md`. Bump the pin by a PR that edits `PIN`.

Ledger runs the thesis loop itself: finance-sentry emits `ThesisReviewDue` and
`CandidateReviewDue` companion events, the pulse (`scripts/finance-pulse.md`, step 1)
hands them to the persona's review loop, and Ledger's service token writes theses
(audited) for those review-loop revisions. Ledger never promotes a candidate itself:
promotion is the owner's, filed as a proposal through P2. A thesis revision that
comes from a coverage memo or news (step 7) is proposed through P2 the same way; Ledger
does not ask the owner in a chat message to confirm either. Step 7 reads
`list_coverage` and new memos once a day, on the first run (the 09:20 slot, same
gate as the Sunday digest), and stays silent when nothing changed.

Every deploy runs `install` and then `check` as `lifekit` (no sudo; a step near
the end of `scripts/deploy.sh`), so a merged `PIN` bump reaches the live persona
without a manual step. `install` is idempotent: when `AGENTS.md` already equals
the composed persona it reports `unchanged` and writes nothing. A failed
`install` (exit 2: fetch, pin, oversize or workspace error) skips the `check`
and turns the deploy red once the rest of it has run; a `check` that cannot run
(exit 2) does the same. A `check` exit 1 after a successful install can only be a
retired big-picture copy in host-state files, which the deploy does not own: it
prints a red line and leaves the deploy green. The drift-alert timer below stays
an operator install (it needs root). The same commands by hand, as `lifekit` on
the host:

```bash
S=/srv/lifekit-stack/scripts/ledger-persona/ledger-persona.py
$S check     # exit 0 in sync; exit 1 prints DRIFT (a diff of live vs composed) and/or a stale: line per retired copy; exit 2 any other failure. Read-only.
$S compose   # print the composed persona
$S install   # write AGENTS.md (the old one is kept as AGENTS.md.pre-persona-install)
```

The workspace defaults to `/srv/openclaw/config/agents/finance/workspace`;
override with `--workspace DIR` or `LEDGER_WORKSPACE`. `install` refuses a
persona over OpenClaw's `bootstrapMaxChars` (20,000 characters), because the
agent would load it truncated; `--allow-oversize` overrides. The pin must be
at or past finance-sentry's trim under that limit (#968; the composition is about
19,800 characters at the 2026-11-17 pin, it was about 23,300 before the trim). Only `AGENTS.md` is
written: `MEMORY.md` and `USER.md` are vault pointers set by their own deploy
step (see [Workspace memory files are pointers](#workspace-memory-files-are-pointers)),
and the other workspace files stay host state. `install`
changes a file the agent reads on its next session and restarts nothing.

finance-sentry's framework primer (served by its MCP server) is Ledger's only
big-picture source, so `check` also fails when a retired copy is back in the
workspace: a `RETIRED_PATHS` entry (`skills/project-context`,
`repos/finance-sentry`) exists, or a line of `MEMORY.md`, `USER.md` or `SOUL.md`
matches a `STALE_MARKERS` pattern (the old stack, Plaid, DevClaw, the wiki
tools, the old repo location, the Kit relay). Each hit prints as a `stale:`
line before the `AGENTS.md` diff. `SOUL.md` holds Ledger's own text, and
`MEMORY.md` and `USER.md` are vault pointers that carry no facts, so the three
are scanned for known markers, never compared with canonical text: only a
reintroduced copy alerts. A new retired copy is a new entry in either list.

A deploy overwrites a live edit of `AGENTS.md` (the old file is kept as
`AGENTS.md.pre-persona-install`), so fold any live-only change worth keeping into
finance-sentry before merging. To preview what a deploy will write, run `check`
and read the diff.
`--source DIR` composes from a local `agent/ledger` checkout instead of
fetching, and `--workspace` at a scratch directory rehearses the whole flow.

### Ledger persona drift alert

Nobody edits the finance agent's `AGENTS.md` by hand, but three things did
(2026-09-29 to 2026-10-09: an `openclaw doctor --fix` migration, a crewmate's
sweep, Kit acting on a chat message). The rule is that agent instructions change
only through the repo that owns them (Kit's `AGENTS.md` carries it: no live edit
of another agent's persona; tell the owner, and relay the ask to firstmate as a kit-relay
note if the owner wants the change made in finance-sentry `agent/ledger`), and this timer
is the backstop that notices when a live edit happens anyway. The file is not locked read-only: that would need a
gateway restart and break upgrade migrations.

`lifekit-ledger-persona-check.timer` runs `scripts/ledger-persona/drift-alert.py`
daily at 07:15 (server time) as `lifekit`, the account that can read the finance
workspace and holds the `gh` login the fetch uses. It runs `ledger-persona.py
check` against `PIN`:

| Outcome | What happens |
| --- | --- |
| live equals the pinned composition | silent, exit 0 |
| live differs or is missing, or a retired big-picture copy is back | one `act` envelope through notify-relay (the owner's Telegram, with the `stale:` lines and the first diff lines collapsed), exit 0; reported again each day until fixed |
| the check cannot run (fetch, unreadable file, bad pin) or the relay refuses the envelope | reason in the journal, exit 1: the service fails, the gauge collector's `unit` section reports `host_unit_failed{unit="lifekit-ledger-persona-check"}` and the existing "host systemd unit is down or failed" rule alerts after 10 minutes |

No new secret and no container change: the envelope is POSTed from inside the
notify-relay container with `docker exec` (the port is not published), and the
unit runs the checkout in place, so a `PIN` bump applies with the deploy.
`bootstrap-vps.sh` installs the units but leaves the timer **disabled**: while
the live file still carries edits that are not folded into finance-sentry, an
enabled timer would alert every day. Order:

1. Fold the wanted live edits into finance-sentry `agent/ledger` by PR and merge it.
2. Bump `PIN` here to the merge commit (PR) and let it deploy.
3. Install the units (idempotent, does not enable), then apply the persona and
   check it is green:

   ```bash
   sudo bash /srv/lifekit-stack/scripts/ledger-persona/install-ledger-persona-check.sh
   sudo -u lifekit python3 /srv/lifekit-stack/scripts/ledger-persona/ledger-persona.py install
   sudo -u lifekit python3 /srv/lifekit-stack/scripts/ledger-persona/ledger-persona.py check
   ```

4. Enable the daily timer, as root:

   ```bash
   sudo ENABLE=1 bash /srv/lifekit-stack/scripts/ledger-persona/install-ledger-persona-check.sh
   systemctl list-timers lifekit-ledger-persona-check.timer
   ```

Verify without waiting for 07:15 once enabled (a drift sends one real Telegram message):

```bash
sudo systemctl start lifekit-ledger-persona-check.service
journalctl -u lifekit-ledger-persona-check -n 20 --no-pager
```

When it alerts: read the diff with `ledger-persona.py check` (above). A change worth
keeping goes into finance-sentry `agent/ledger` by PR, then the pin is bumped here
and `install` applies it; an unwanted one is reverted by `install` at the current
pin. A `stale:` line is fixed on the host, not in a repo: delete the retired
path, or cut the matching text down to owner facts and a pointer to the
finance-sentry primer. A failed run stays reported until the next success; after fixing the cause,
`sudo systemctl reset-failed lifekit-ledger-persona-check.service` clears it.

**Undo:** `sudo systemctl disable --now lifekit-ledger-persona-check.timer && sudo
rm /etc/systemd/system/lifekit-ledger-persona-check.{service,timer} && sudo
systemctl daemon-reload`, and remove the installer call from `bootstrap-vps.sh` in
the same PR so a re-bootstrap does not bring it back. Nothing else holds state.

**Kit's rule reaches the live Kit workspace by hand**, like every
`defaults/agents/*/workspace/` change (docs/openclaw-agent-design.md): merge the
new "Never edit another agent's instructions" hard rule into
`/srv/openclaw/config/agents/kit/workspace/AGENTS.md` as `lifekit`. No restart;
Kit reads it on its next session.

### Ledger finance drift

Finance facts live only in finance-sentry (Ledger's `AGENTS.md`, and
`docs/openclaw-agent-design.md` "Finance data and Ledger"). That rule is a
prompt; the backstop is that Ledger has nowhere of its own to keep facts, and a
check that reports when a file turns up anyway. In October 2026 the finance
agent's Claude Code auto-memory had grown theses and book-state files that
went stale while finance-sentry moved on; they were cleaned up by hand twice.

- **No auto-memory.** The OpenClaw image bakes
  `/etc/claude-code/managed-settings.json` (see *lifekit Claude Code home*), so
  no session in the gateway can write
  `~/.claude/projects/-home-node--openclaw-agents-finance-workspace/memory/`.
- **The check.** `scripts/ledger-drift/lifekit-ledger-drift.sh` lists that dir
  and the finance workspace through `docker exec` into the gateway, read-only.
  Any file in the auto-memory dir is a hit. A workspace file is a hit unless it
  matches `WORKSPACE_ALLOW` in the script: the OpenClaw bootstrap files and
  `AGENTS.md` and `SOUL.md` persona backups (`SOUL.md.bak-*`), OpenClaw's own
  state, inbound chat media, the vault daily notes `memory/YYYY-MM-DD.md`,
  installed `skills/`, and Ledger's MCP helper scripts. It prints one `<area>: <path>` line per hit and exits 1 (0
  clean, 2 when it cannot run, including when a second container matches the
  production gateway - see "The OpenClaw compose project: cutover and rollback"). It never deletes or
  moves a file. The installed copy sources the gateway resolver from
  `/usr/local/lib/lifekit/openclaw-gateway.sh`, which `install-host-gauges.sh`
  installs beside it.
- **The report.** `lifekit-ledger-drift.timer` runs it every 5 minutes as the
  admin account with `--textfile`, which writes
  `ledger_finance_drift_file{area,path}` (1 per hit; a clean check writes the file
  with no series) into the textfile directory (`ledger_finance_drift.prom`). The *Ledger finance drift* rule
  (`ledger-finance-drift`, `rules.yml`) fires warning per file, which the
  notification policy mutes off the owner's phone, and reaches an agent through
  the ops door (Grafana's webhook, one `alert` item per fingerprint in the
  fleet store - "Ops door"). A run that cannot finish leaves the file untouched, so *host
  systemd unit is down or failed* and then *textfile metrics are stale* report
  it instead.

By hand, on the box as the admin account (read-only):

```bash
bash /srv/lifekit-stack/scripts/ledger-drift/lifekit-ledger-drift.sh; echo "exit=$?"
```

When it alerts: read the file. Anything still true goes into finance-sentry as
a proposal for Ledger to act on (a thesis or candidate is Ledger's own write, not an owner confirm); then retire the file by hand (the check never
does). A legitimate new workspace file is a PR that adds it to
`WORKSPACE_ALLOW`. The alert resolves on the next run after the file is gone.

**Operator step (live install):** the installer writes `/etc/systemd/system`,
so a merge does not install the timer. Run on the box, as the admin account:

```bash
sudo bash /srv/lifekit-stack/scripts/host-gauge/install-host-gauges.sh
systemctl list-timers 'lifekit-ledger-drift*'
cat /var/lib/node_exporter/textfile/ledger_finance_drift.prom
```

The merge's deploy reloads Grafana provisioning, which loads the alert rule;
until the timer is installed the rule sees no data and stays quiet.

**Undo:** `sudo systemctl disable --now lifekit-ledger-drift.timer && sudo rm
/etc/systemd/system/lifekit-ledger-drift.{service,timer}
/usr/local/bin/lifekit-ledger-drift.sh /usr/local/lib/lifekit/openclaw-gateway.sh
/var/lib/node_exporter/textfile/ledger_finance_drift.prom && sudo systemctl daemon-reload`, and drop it from `install-host-gauges.sh` in
the same PR.

## OpenClaw auth mode (API key or subscription)

OpenClaw reaches Claude in one of two modes, and `scripts/openclaw-auth/auth-mode.sh`
is the one switch between them:

| Mode | The `anthropic/*` models run on | Billed to | Auth |
| --- | --- | --- | --- |
| `api` | the direct runtime (`agentRuntime.id: openclaw`) | the prepaid Console credit | profile `anthropic:api-key`, a SecretRef to `ANTHROPIC_API_KEY` (`auth.order.anthropic` is exactly that profile) |
| `subscription` (the default) | the Claude Code runtime (`claude-cli`): OpenClaw launches `claude`, the image's token wrapper around the unmodified binary | the shared Claude account quota | Claude Code's own credential: the one-year setup token `CLAUDE_OAUTH_TOKEN`, which the wrapper puts in `CLAUDE_CODE_OAUTH_TOKEN` for the Claude Code process only (`docs/secrets-runbook.md` "Claude service token"; the stored interactive login only if the token cannot be resolved); `auth.order.anthropic` is empty |

The Console credit is not valid for Claude Code, so credit is only spent on
the direct runtime: `api` mode must change the runtime, not just the profile.
The `anthropic:setup-token` profile is **never** the fallback: OpenClaw's own
client presenting a subscription OAuth token is the use Anthropic's terms
exclude (2026-10-31 analysis), so the fallback from the API key is the switch
to the `claude-cli` runtime. Claude Code itself presenting the setup token is
Claude Code's own client using it, which is what the token is for; OpenClaw's
process never holds it.

```bash
cd /srv/lifekit-stack/scripts/openclaw-auth
bash auth-mode.sh status            # mode, runtimes, auth.order, key profile per agent, live key probe, spend
bash auth-mode.sh api               # key -> credit (refuses an unusable key or spent credit)
bash auth-mode.sh subscription      # back to the Claude Code runtime
bash auth-mode.sh api --dry-run     # print and validate the config patch, change nothing
```

Run it as any account in the `docker` group (`offline-profiles`, below, is the exception); it drives the gateway through
`docker exec` and the `openclaw` CLI, never reading `openclaw.json` or a secret
file. Every OpenClaw CLI call takes ~20 s, so a status is under a minute and a
switch a few minutes.

**What a switch does.** One `openclaw config patch` that sets the runtime of
every `anthropic/*` model the agents use (`agents.defaults.models` and each
agent's own `models` map) and `auth.order.anthropic`; the gateway is restarted
only when the apply hint says the changed keys need it, otherwise it
hot-reloads. It then runs a real throwaway turn per agent in `AUTH_CHECK_AGENTS`
(default `kit`; set `AUTH_CHECK_AGENTS=kit,finance,career` for the lot; fresh session
`agent:<id>:auth-check-<time>` each run, nothing delivered) and requires it to be answered by
the new mode's provider (`anthropic` for `api`, `claude-cli` for
`subscription`). The check turns run with `--thinking low`: `off` is rejected by
some models on the direct runtime (`claude-opus-5-5`), and `low` is accepted by
every model in both modes. If the patch, the restart or a turn fails, the previous values
are patched back and the command exits 1. The rollback sets every key the switch
changed back to its exact old value and **deletes** (null) any key or whole
profile that did not exist before (for `api`, the `anthropic:api-key` profile),
so it validates against the schema; a rollback that still fails prints
`ROLLBACK FAILED`, and exits 3 instead of 1 when the gateway is no longer
healthy by then. A switch that would change keys refuses with exit 3, config
untouched, unless the gateway is healthy (or running with no healthcheck)
first. Switching to the mode already active
changes nothing and only verifies. `api` also adds the `anthropic:api-key`
SecretRef profile (`secrets apply`, id `anthropic-api-key`, no value involved)
to every agent that lacks it.

**The key profile needs the gateway stopped (OpenClaw 2026.11.4).** OpenClaw
2026.11.4 lets a running gateway own its state database, and `openclaw secrets
apply` (the only way to store the SOPS exec SecretRef) has no gateway route, so
it answers "OpenClaw state database is busy" while the gateway is up (`secrets
store` and `models auth paste-api-key` do route through it, but they keep the
value in the database and cannot take our SecretRef). When `api` or
`ensure-profiles` meets that refusal it changes nothing, says so, and prints the
one command for the offline step. A **host operator** runs it (it stops the
gateway; an agent never does), as `lifekit` (or root): the compose helper reads
`openclaw.json`, which other accounts cannot, and the script stops with that
hint before touching the gateway when it cannot:

```bash
sudo -u lifekit bash /srv/lifekit-stack/scripts/openclaw-auth/auth-mode.sh offline-profiles
```

It stops `openclaw-cli` and `openclaw-gateway` through the deploy's
`openclaw_compose`, runs `openclaw secrets apply --allow-exec` (dry run first) as
a `run --rm --no-deps -T --entrypoint openclaw` one-shot with the plan, starts
the gateway again on every exit path (a failed apply included), waits for it to
be healthy and runs `secrets reload`, retrying it once after waiting for health
again if the gateway is not ready for it yet. Then re-run `auth-mode.sh api`, which finds
the profiles in place and goes on to the mode switch and the per-agent turns.
Expect the assistants to be down for the length of that one-shot.

**Putting a key in place (captain).** Create a Console key, then run one command
from your PC (the operator key lives there): `scripts/set-secret.sh gateway
ANTHROPIC_API_KEY`. It asks for the value with a hidden prompt (or reads it from
stdin), swaps it into the SOPS file without any plaintext touching disk or argv,
runs the secrets tests, opens the PR and enables merge on green. The OpenClaw
deploy after the merge runs `openclaw secrets reload`; then check it:

```bash
bash auth-mode.sh probe     # one JSON line: ok | rejected | exhausted | limited | unknown | no-key
```

`probe` resolves the SecretRef inside the gateway and sends a 1-token request
to the Messages API (`openclaw models status --probe` refuses to run while the
gateway is up); it prints the verdict only, never the key. `rejected` is an
invalid or revoked key (the state on 2026-11-14, when the 2026-10 key still in
the file answered 401, so the box stays in `subscription` mode until a new key
is placed), `exhausted` a key with no credit left.

### `auth-unknown` on every claude-cli turn is expected

In `subscription` mode the gateway log carries "cli session history refused
across auth boundary: reason=auth-unknown" on every `claude-cli` turn (89 of 89
turns in the #529 scout). The runtime has no account identity to bind the CLI
chat history to, so it never reuses that history; it is not a credential
change and not a tool-authorization failure, and the turn still answers.

- **Do nothing about it.** It is not an alert condition and not a reason to
  roll back an auth-mode switch.
- **Do not drop `sessions_history`** to silence it: the tool is unrelated to
  the refusal, and the line stays either way.
- The fresh per-run session ids in the deploy smoke and `auth-mode.sh` checks
  keep those turns out of the agents' real sessions; they do not avoid this
  line.

### Spend guard

OpenClaw's usage records carry tokens, not dollars, and only turns answered by
the direct runtime (provider `anthropic`) are billed to the credit. The guard
(`scripts/openclaw-auth/spend_guard.py`, run every 10 minutes by
`lifekit-openclaw-spend-guard.timer`) lists those turns from every agent's
transcript store inside the gateway, prices them, and keeps a host-side ledger
in `/var/lib/lifekit-openclaw-spend/` so the total survives OpenClaw pruning
old sessions.

- **Prices** live in `scripts/openclaw-auth/prices.json`: list USD per million
  tokens (Sonnet 3/15, Opus 5/25, Haiku 4.x 1/5; cache write 1.25x, cache read
  0.1x of the input price). A model with no row is priced at the dearest tier
  and counts in `unpriced_tokens` of `spend_guard.py report --json`: add a row
  when that is above 0. The figure is an estimate (list prices, 5-minute cache assumed),
  not an invoice.
- **The credit** lives in `scripts/openclaw-auth/credit.json`: `credit_usd`,
  `since` (UTC) and `fallback_percent` (95). **A later top-up is a one-line
  edit**: add the amount to `credit_usd` and leave `since`; for a fresh credit
  period set both. Merge it like any change; the guard reads the deployed
  checkout.
- **Metrics** (`openclaw_api_spend.prom`): `openclaw_api_credit_used_percent`,
  `openclaw_api_key_probe_ok` (api mode only) and `openclaw_api_fallback_active{reason}`.
  When the live config could not be read after `auth-mode.sh`'s bounded retries the
  file still stays fresh and the unit exits 2. The dollar, credit, mode, billing and
  unpriced-token series had no reader and were dropped (issue 839): `spend_guard.py
  report --json` shows the estimate and `auth-mode.sh status` the mode.
- **What fails the unit, and what does not.** An `auth` path OpenClaw answers as
  "valid but unset ... the runtime default applies" is a valid read: `auth-mode.sh`
  reads it as `{}` and says so in one stderr line (`status --json` carries
  `authSource: "default"`) - exit 0. The mode never depends on it: `auth-mode.sh mode`,
  which the guard runs every pass, reads only the agents half (one openclaw CLI call,
  issue 890), so the guard's journal no longer notes an unset auth path. A gateway that is restarting
  (container missing, or `docker exec` refused with "Error response from daemon") makes
  `auth-mode.sh` exit 3; the guard then leaves `openclaw_api_spend.prom` untouched (its
  mtime stays honest for `textfile-collector-stale`), prints one journal line and exits
  0 while that file is younger than 30 minutes (`OPENCLAW_SPEND_STALE_SECONDS`, three
  passes). A gateway down longer than that, no metric file at all, or any real read
  error (a config read that still fails after the bounded retries) exits 2 and fails the unit.
- **Alerts** (Grafana group `openclaw`, existing Telegram contact point; only
  `critical` pages the phone, the rest reach the fleet inbox):
  `openclaw-api-credit-50` (warning), `openclaw-api-credit-75` and
  `openclaw-api-credit-90` (critical), exclusive bands so each crossing speaks
  once; and `openclaw-api-fallback-engaged` (critical), which names the reason.
- **Automatic fallback.** In `api` mode each pass runs the key probe and checks
  the per-agent profile state, then runs `auth-mode.sh subscription` itself
  when spend reached `fallback_percent`, when OpenClaw disabled
  `anthropic:api-key` for billing, or when the probe says the key is rejected
  or out of credit. It records why in `fallback.json` (the alert's `reason`:
  `spend`, `billing`, `key-refused`) until it next sees `api` mode, so the
  alert clears once the operator switches back. If the flip fails (rolled
  back), the pass exits 1 and `host-unit-down-or-failed` reports the timer.
  A flip that `auth-mode.sh` answers with exit 3 (the gateway was down before
  the switch or went down under it) also exits 1 but is not a failed flip: it
  does not count toward the back-off below, and the guard writes
  `verify-mode.json` in its state dir. The next pass that reads the mode with
  the gateway back logs the mode it found and clears the file; when that mode
  is `subscription` and no `fallback.json` exists, it writes one with the
  stored reason, so `openclaw-api-fallback-engaged` fires as for a clean flip.
  **Back-off:** each attempt hot-reloads the gateway twice (apply, rollback),
  so after 3 consecutive failed flips (e.g. the subscription quota is out until
  its weekly reset) the guard stops attempting the flip for 12 h: it prints one
  line per pass, exits 0 and leaves the gateway config alone. The count and end
  live in `backoff.json` in the guard's state dir and show in `auth-mode.sh
  status` ("spend guard: backed off ... until ..."); a successful flip or the end
  of the 12 h clears it, and a pass that needs no flip clears a count still
  below 3. `OPENCLAW_SPEND_BACKOFF_FAILURES` /
  `OPENCLAW_SPEND_BACKOFF_SECONDS` override the defaults; delete `backoff.json`
  to retry now.
  `auth-mode.sh api` refuses while the estimate is past the threshold unless
  `--force`.
- **Installing the timer** is a host step, like the other gauges (the deploy
  does not install units): `sudo bash /srv/lifekit-stack/scripts/host-gauge/install-host-gauges.sh`.
  Check it with `systemctl list-timers 'lifekit-openclaw-spend-guard*'` and
  `grep -v '^#' /var/lib/node_exporter/textfile/openclaw_api_spend.prom`.
  `bash auth-mode.sh status` prints the same estimate on demand.
- **Undo:** `sudo systemctl disable --now lifekit-openclaw-spend-guard.timer && sudo rm
  /etc/systemd/system/lifekit-openclaw-spend-guard.{service,timer}
  /usr/local/bin/lifekit-openclaw-spend-guard.sh
  /var/lib/node_exporter/textfile/openclaw_api_spend.prom`. Without the guard
  `api` mode has no automatic fallback; run `auth-mode.sh subscription` by hand.

Spend before the guard's first pass is only what OpenClaw still holds in its
transcript stores (the first pass backfills from `since`); install the timer
before the first `api` switch.

## YouTube transcripts through the PC

YouTube answers "Sign in to confirm you're not a bot" to this host's datacenter IP,
with or without yt-dlp, a JS runtime, a PO-token provider or other player clients, and
audio download is blocked the same way. So the one yt-dlp call that talks to YouTube
leaves through the owner's home connection. `scripts/yt-tunnel/` is two systemd **user**
units (the admin account `ADMIN_USER`, README "VPS users"; nothing under `/etc`):

- `yt-tunnel.service` runs `ssh -N -D 127.0.0.1:18082 <PC ssh alias>`, an open SOCKS
  proxy into the PC's network, so it binds **loopback only**. No container can reach host
  loopback, and the installer refuses any other bind.
- `yt-relay.service` runs `yt-relay.py`, a stdlib allow-list SOCKS5 relay, and is the
  **only listener on the docker0 address** (`172.17.0.1:18081`, what
  `host.docker.internal` resolves to inside the gateway via `extra_hosts: host-gateway`).
  The installer refuses a wildcard bind. `skills/youtube-transcript` fetches captions with
  `--proxy socks5h://host.docker.internal:18081`, i.e. only ever talks to the relay.

No API key, no cookies, no paid service, nothing installed on the PC, and `-N` runs no
command there.

- **Allow-list:** the relay takes SOCKS5 no-auth CONNECT with a domain-name address only,
  and only for `youtube.com`, `googlevideo.com`, `ytimg.com` or, for the queued video evaluations
  ("Video evaluation"), `instagram.com`, `cdninstagram.com` and `fbcdn.net`, or a
  subdomain of one of them (label-boundary match, case-insensitive). Everything else (other
  names, lookalikes such as `evilyoutube.com` or `youtube.com.evil.com`, IPv4/IPv6 address
  types, IP literals sent as names) gets SOCKS reply `0x02` and a log line in `journalctl --user -u yt-relay`.
  Allowed names go on to the tunnel unresolved, so the PC resolves them. The handshake and
  idle time are bounded, so a stuck client cannot hold the relay.
- **PC off:** ssh opens its listener only after it has connected, so with the PC off the
  tunnel unit retries with backoff (10s up to 5min, no start limit) while the relay stays
  up and answers a CONNECT with SOCKS failure `0x05` at once. The skill's pre-check is a
  real SOCKS5 CONNECT to `www.youtube.com:443` through the relay, so any failure of it
  (relay down, tunnel down, PC unreachable) answers `transcript unavailable - the PC is off`
  (exit 0, not an error); so does a yt-dlp connection failure to the relay or a timeout.
- **Failed fetch is not "no captions":** yt-dlp reports caption trouble (a refused
  download such as an HTTP 429, a missing PO token) as a warning about subtitles or
  captions and can exit 0 with no file. The skill answers `this video has no captions`
  only after clean runs; any subtitle/caption warning or error without a transcript is
  exit 1 with that line on stderr, except a 429 or bot check from YouTube, which is
  `transcript unavailable - youtube is blocking this route` (exit 0; no retry, no
  cookies). Likewise only a relay-down or SOCKS `0x05`
  (upstream unreachable) failure reads as the PC-off line; an allow-list refusal
  (`0x02`) or other SOCKS error is exit 1 with the real reason.
- **Captions only:** human captions first (`YT_TRANSCRIPT_LANGS`, default `en.*`), then
  the video's original-language auto-generated track (`<lang>-orig`), VTT cleaned to
  plain text with a `Language:` line. A video with auto-dubbed audio lists one `-orig`
  track per audio language, so the auto pass asks only for the spoken language's (the
  audio language yt-dlp reports, `en-US` matching `en-orig`) and English's, and returns
  the spoken one, else English; when that request downloads nothing it asks once more for
  every `-orig` track and takes a lone one whatever its language, and with several and
  neither it fails rather than return an arbitrary one. YouTube's machine-translated auto tracks are never
  requested: they 429 on this route and `en.*` would match them. A video with no caption
  track answers `transcript unavailable - this video has no captions`; there is no audio
  fallback.
- **Linger:** the user manager stops with the account's last session, and both units
  with it. `loginctl show-user <admin account> -p Linger` says which; `sudo loginctl
  enable-linger <admin account>` is the operator step that makes the tunnel survive logout and reboot.

Both units stay disabled and uninstalled until the go-time install below; merging the PR
changes nothing on the host. Install, as the admin account on the host (user scope, no
sudo; idempotent). The alias is the PC's `Host` entry in that account's `~/.ssh/config`
(key auth, no passphrase prompt):

```bash
export YT_TUNNEL_HOST=<PC ssh alias>
/srv/lifekit-stack/scripts/yt-tunnel/install-yt-tunnel.sh          # render, install, enable --now
/srv/lifekit-stack/scripts/yt-tunnel/install-yt-tunnel.sh --print  # show the rendered units only
systemctl --user status yt-tunnel.service yt-relay.service
```

`YT_TUNNEL_PORT` / `YT_TUNNEL_BIND` (18082, `127.0.0.1`; loopback only),
`YT_TUNNEL_RELAY_PORT` / `YT_TUNNEL_RELAY_BIND` (18081, docker0) and `YT_TUNNEL_UNIT_DIR`
override the defaults. The relay units run `yt-relay.py` from the checkout, so a deploy
that changes it (its allow-list, say) needs `systemctl --user restart yt-relay.service`.
The shared job queue's default egress is this relay ("Shared job queue").

The deploy installs the skill: the OpenClaw post-up phase runs
`scripts/ensure-skills.sh` (its row in `scripts/skills/manifest.yaml`), and a change to
`skills/youtube-transcript/` or to the manifest triggers the OpenClaw phases (`scripts/lib/openclaw-paths.sh`), so a merge
that changes either lands on the host with no manual step. A failed install turns the
deploy red and the next deploy retries it. To run it outside a deploy, as `lifekit` on the
host:

```bash
sudo -u lifekit bash /srv/lifekit-stack/scripts/ensure-skills.sh
```

It copies the skill into the gateway's shared skills directory
(`/srv/openclaw/config/skills/youtube-transcript`, `~/.openclaw/skills` in the
container, visible to every agent whose allowlist does not narrow it) with a pinned,
checksum-verified yt-dlp zipapp beside it. The directory is a bind mount and yt-dlp is
python (3.11 in the image), so no image rebuild and no container recreate is needed;
the skill watcher picks up `SKILL.md`. The skill check prints each declared agent's allowlist state. An agent
with a `skills` list needs the name added: derive the whole list from the live file, as
in "Kit's second-mate relay" step 5 (`agents.entries.<id>.skills`, a config patch
replaces arrays). Bump yt-dlp by editing the `fetch` entry's `url` and `sha256` in the
manifest row (the sum is the release's `SHA2-256SUMS` line for `yt-dlp`) and merging it;
YouTube changes break old yt-dlp, so bump first when fetches start failing with
anything but the PC-off line.

**Verify** from inside the gateway (the tunnel must be up):

```bash
G=$(docker ps -q --filter label=com.docker.compose.project=openclaw \
  --filter label=com.docker.compose.service=openclaw-gateway)
docker exec "$G" python3 /home/node/.openclaw/skills/youtube-transcript/transcript.py bQPU6UJ4iCw | head
YT_TRANSCRIPT_PROXY=socks5h://host.docker.internal:1 \
  docker exec -e YT_TRANSCRIPT_PROXY "$G" python3 /home/node/.openclaw/skills/youtube-transcript/transcript.py bQPU6UJ4iCw
# -> transcript unavailable - the PC is off
```

## Backups

`/srv/memory/` (the memory vault, mounted on your laptop as `~/memory/`) is your
data. Back it up.

**Set up your own mirror.** The simplest backup that works is a private git
repo the VPS pushes to on a timer:

```bash
# Run as the lifekit account - it owns /srv/memory (0750), and the timer runs as
# lifekit too. From the admin account: sudo -u lifekit -H bash
#
# One-time: bootstrap-vps.sh leaves /srv/memory a plain directory, so make it a
# repo pointing at your private remote before the timer runs. The identity is
# repo-local: the unattended timer has no ~/.gitconfig to fall back on.
cd /srv/memory
git init -b main
git remote add origin <your-private-vault-repo>
git config user.email <you@example.com>
git config user.name "lifekit backup"

# /usr/local/bin/memory-backup.sh, run from a systemd timer or cron
cd /srv/memory
git add -A
git commit -m "snapshot $(date -Iseconds)" || true
git push origin main
```

That gives you an off-machine copy and git history for point-in-time recovery
of anything that was pushed. It is a mirror, not an independent backup: the
remote holds the vault in plaintext, and there is no encrypted copy of the
vault anywhere. Pair it with the volume snapshots below if you want more.
Restoring from such a mirror is step 3 of
[Recovering from a complete VPS loss](#recovering-from-a-complete-vps-loss).

**On the maintainer's box** the vault is a clone of a private GitHub repo and
`memory-sync.timer` keeps it in sync both ways; see
[Memory-vault sync](#memory-vault-sync).

**Volumes to back up if you want full disaster recovery:**

- `/srv/memory/` — the vault (most important)
- `/srv/openclaw/config/` — OpenClaw config (the compose env file lives in `/srv/lifekit-secrets/`)
- `/srv/openclaw/secret-key/` — OpenClaw OAuth encryption key (lose this and you re-pair every channel)
- `/srv/openclaw/workspace/` — workspace skills (recoverable from this repo, but having a local copy is faster)
- `/srv/openclaw/backups/identity/` — nightly dumps of the identity provider's database (users, sign-in settings, OIDC clients and signing keys; [Identity provider (Logto)](#identity-provider-logto) has the restore)

On the maintainer's box several stores also go off-box nightly, encrypted;
[Off-box backup (R2)](#off-box-backup-r2) lists which. Snapshot the rest via your
provider's backups or rsync to another box.

### Memory-vault sync

`scripts/sync/memory-sync.sh`, installed as `/usr/local/bin/memory-sync.sh`,
runs from `memory-sync.timer` as `lifekit` every 15 minutes. Each tick commits
the vault's changes (`auto: lifekit-vps sync <time>`), fetches, rebases onto
`origin/main` and pushes `HEAD:main`. It never stashes and never picks a side:
a rebase conflict aborts the rebase, fails the run and leaves both versions
where they were. `log.md` files merge by union through the vault's
`.gitattributes`. The service skips (not fails) while `/srv/memory` has no
`.git`, so a fresh box does not page before the vault is copied in.

Once the vault ships `bin/hooks/pre-commit`, each tick also:

- re-sets `core.hooksPath=bin/hooks`, so every other commit in that clone
  (agents, `bin/log.sh`, the weekly model pass) goes through the hook;
- runs `bin/lint.sh --changed`, commits every file it passes and leaves the red
  ones on disk uncommitted, named in `/srv/memory/.lint-failed`. The marker goes
  away on the first tick with no red file. The tick commits with `--no-verify`
  because it has just run the same check on exactly what it stages;
- rebases in a temporary worktree when red edits to tracked files are on disk,
  then moves the branch with `git checkout`, which keeps them. If the remote
  changed one of those same files the checkout refuses and the run fails.

Until that file exists the tick commits everything, as before the gate. While
the model pass's lock (`/srv/memory/.model-pass`, see
[Vault writer (host timers)](#vault-writer-host-timers)) is under an
hour old, the tick does nothing.

**When it fails** (the *host systemd unit is down or failed* alert names
`memory-sync`, or the deploy's report-only line is red):

```bash
cat /srv/memory/.sync-failed       # line 1: time, step=<lock|commit|lint|fetch|rebase|checkout|push>, exit code; then git's last 5 stderr lines
cat /srv/memory/.lint-failed       # red files left uncommitted, if any
journalctl -u memory-sync.service -n 50
```

- `step=rebase`: a real conflict with the other clone. Resolve it by hand as
  `lifekit` (`sudo -u lifekit -H bash`, then `cd /srv/memory`):
  `git rebase origin/main`, fix each conflicted file, `git add` it,
  `git rebase --continue`. The next tick pushes. Never `-X theirs`/`-X ours`.
- `step=checkout`: the remote changed a file that has an uncommitted red edit
  here. Fix the lint finding (or move the edit aside), and the next tick goes
  through.
- `step=lock`: `bin/log.sh` (or another holder of `.git/vault.lock`) kept the vault
  lock for over 120 s; the tick takes the same flock for its whole body so the two
  never race for git's index lock. The next tick retries.
- `step=lint`: `bin/lint.sh` itself failed without naming a file; run
  `sh bin/lint.sh --changed` in the vault to see why.
- `step=fetch` / `step=push`: network or credentials; git's error is in the
  last lines of `.sync-failed` (credentials redacted) and in the journal.

The next successful tick removes `.sync-failed`; `sudo systemctl reset-failed
memory-sync.service` clears the unit state once the cause is gone. A red file
in `.lint-failed` is not a failure: the rest of the vault keeps syncing.

**Operator step (live install):** the installer writes `/usr/local/bin` and
`/etc/systemd/system`, so a merge does not install it (the deploy only reports
drift). Run on the box, as the admin account:

```bash
sudo bash /srv/lifekit-stack/scripts/sync/install-memory-sync.sh
sudo systemctl start memory-sync.service && systemctl show memory-sync.service -p Result
```

### openclaw-config mirror

`scripts/sync/openclaw-config-sync.sh`, installed as
`/usr/local/bin/openclaw-config-sync.sh`, runs from
`openclaw-config-sync.timer` as `lifekit` every 15 minutes. It copies the live
`openclaw.json` and each listed agent's top-level workspace files into the
`/srv/openclaw-config` clone, and commits and pushes when anything changed.
`MEMORY.md` and `USER.md` are not mirrored: they are vault pointers (see
[Workspace memory files are pointers](#workspace-memory-files-are-pointers)).
Each run also `git rm`s any mirrored copy of either file, retired agents'
included. That is a no-op once the first run after the change has pushed;
the git history keeps the earlier versions.

**Operator step (live install):** the installer writes `/usr/local/bin` and
`/etc/systemd/system`, so a merge does not install it (the deploy only reports
drift). Run on the box, as the admin account:

```bash
sudo bash /srv/lifekit-stack/scripts/sync/install-config-sync.sh
sudo systemctl start openclaw-config-sync.service && systemctl show openclaw-config-sync.service -p Result
```

### Runtime-state rotation

`memory-rotate.timer` (monthly, the 1st at 04:00) runs
`/usr/local/bin/memory-rotate.sh` as `lifekit`. It rotates runtime state only,
with no LLM, in two steps:

- logrotate for the `.jsonl` logs in `scripts/rotate/logrotate-memory.conf`,
  straight from the repo checkout, its state in `/var/lib/lifekit/rotation/`;
- one `find` deletes OpenClaw agent trajectory logs (`*.trajectory.jsonl`, and
  any `.gz` or `.deleted.<ms>` copy of one) in each agent's `sessions/` once
  untouched for more than 60 days. Nothing is compressed.

The delete matches trajectory files by name, not by directory: they sit in
`sessions/` beside the conversation transcripts, which the gateway keeps for a
year (`session.maintenance.pruneAfter`, #780), so a systemd tmpfiles.d age
line on that directory would delete idle conversations too.

**Operator step (live install):** the installer writes `/usr/local/bin` and
`/etc/systemd/system`, so a merge does not install it (the deploy only reports
drift). Until it runs, the installed wrapper is the old copy, which still calls
the removed Python rotation script and fails. Run on the box, as the admin
account:

```bash
sudo bash /srv/lifekit-stack/scripts/rotate/install-memory-rotate.sh
systemctl list-timers 'memory-rotate*'
sudo systemctl start memory-rotate.service && systemctl show memory-rotate.service -p Result
```

The vault rotates its own pages (its `bin/rotate.sh`, from the weekly
vault audit, `lifekit-vault-audit.timer`); nothing here edits `/srv/memory`. The closed
proposals archive the old `rotate-extras.py` did is the vault's job too.

### lifekit Claude Code home

`/home/lifekit/.claude` is the gateway's `~/.claude`, so every Claude Code
session there (devclaw, the agents' Claude CLI) reads its settings.
`scripts/claude-home/install-claude-home.sh` converges it on the same vault
harness the owner's own machine runs. Every deploy runs it as `lifekit`, and
bootstrap through `sudo -u lifekit`:

- `settings.json` gets `env.CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` (the provider
  memory store is off; the vault is the one store) and two SessionStart hooks:
  the vault's `bin/session-context.sh` and `~/.claude/hooks/vault-core.sh`,
  which injects `~/memory/CORE.md`. Both are silent where there is no vault.
  It is a merge: other keys and other hooks stay as they are.
- `hooks/vault-core.sh` and `CLAUDE.md`, the vault pointer, come from
  `defaults/claude-home/`. The `CLAUDE.md` it replaces the first time is kept
  once as `CLAUDE.md.pre-vault-pointer`. A deploy rewrites hand edits to either.

Inside the OpenClaw image the switch is also locked: the image bakes
`/etc/claude-code/managed-settings.json` (root-owned, from
`compose/openclaw-gateway/managed-settings.json`) with `autoMemoryEnabled: false`
and the same env key. Managed settings outrank every other source, so a
workspace `.claude/settings*.json` an agent writes cannot turn auto-memory back
on, for the gateway and openclaw-cli; devclaw's own container is not covered by
it. *Ledger finance drift* below reports a file that appears anyway.

The auto-memory files already under `projects/*/memory/` are left in place:
the env key only stops new ones. `lifekit-stack migrate` copies the laptop's
`settings.json` over this one; the next deploy merges the keys back.

### User-scope skills (pinned upstream)

Four upstream skills sit at user scope on the box, in the admin account's
`~/.claude/skills`: `grilling`, `grill-me`, `retro` and `writing-for-agents`.
Every Claude Code session that account runs sees their descriptions, crewmates
included. They stay because grilling-board and the harness exercises use them.
`scripts/claude-home/user-skills.txt` declares them: the upstream repo, one
pinned commit (a full SHA), and each skill's directory in it.
`scripts/claude-home/install-user-skills.sh` makes each installed skill a
verbatim copy of that directory at the pin. It touches no other skill, and it
leaves a skill installed after you drop it from the file. Deploys do not run
it, because these skills belong to the admin account, not to `lifekit`.

**Host step**, as the account whose skills these are (no sudo). Run it after a
change to the pin merges:

```bash
bash /srv/lifekit-stack/scripts/claude-home/install-user-skills.sh --check   # drift, writes nothing; exit 1 if any
bash /srv/lifekit-stack/scripts/claude-home/install-user-skills.sh           # converge on the pin
```

An install records the checkout's commit as release-gauge component
`user-skills`, so a merged bump that is not installed yet shows as behind.

**Bumping the pin:**

1. Read what changed upstream in the four directories since the pin:
   `git log --oneline <pinned>..<new> -- skills/productivity/grilling skills/productivity/grill-me skills/engineering/retro skills/productivity/writing-for-agents`,
   in a clone of the repo the file names.
2. Put the new full SHA on the `commit` line. If upstream moved a skill, fix
   its directory too.
3. Merge it through a PR, then run the host step above.

A skill's description is model-visible in every session, so a bump that changes
a description changes what every session loads.

### Off-box backup (R2)

Everything above lives on the box's one disk. `lifekit-offbox-backup.timer`
copies the eight stores that had no other copy to Cloudflare R2 each night,
encrypted with `age` before they leave the box, and
`lifekit-offbox-verify.timer` proves once a month that the newest copy
restores. Both run `scripts/offbox-backup/offbox_backup.py` from the checkout
as `lifekit` (it owns the state, reads `stack.env` and is in the docker group).
AWS is not involved.

**What one set holds.** Nightly at 03:30 (server time, after the 02:45
identity dump), one set under `lifekit/daily/<UTC stamp>/` in the bucket;
Sunday's run goes to `lifekit/weekly/`:

| Object | Store | Taken how |
| --- | --- | --- |
| `identity.sql.gz.age` | identity provider (Logto) | the newest dump `lifekit-identity-backup.timer` wrote; no second dump |
| `backstage.dump.age` | backstage's Postgres | `pg_dump -Fc` through `docker exec` into compose project `backstage`'s `backstage-db`; skipped (and recorded) where backstage is not deployed |
| `wger.dump.age` | wger's Postgres (accounts, routines, logged sets) | `pg_dump -Fc` through `docker exec` into compose project `wger`'s `db`; skipped (and recorded) where wger is not deployed |
| `basket.dump.age` | basket's Postgres (the shared list, passkey accounts) | `pg_dump -Fc` through `docker exec` into compose project `basket`'s `db`; skipped (and recorded) where basket is not deployed |
| `nutrition-claw.tar.zst.age` | `/var/lib/lifekit/state/nutrition-claw/` (Kit's meal log) | tar + zstd of the whole directory |
| `life-state.tar.zst.age` | `/var/lib/lifekit/state/life-state/` (Kit's daily state) | tar + zstd of the whole directory |
| `openclaw-secret-key.tar.age` | `/srv/openclaw/secret-key/` | tar piped into `age`: the key never touches disk in plaintext |
| `openclaw-sqlite.tar.zst.age` | the state's `*.sqlite` databases | copied with SQLite's backup API (consistent while the gateway writes) into the unit's private `/tmp`, removed after |
| `openclaw-state.tar.zst.age` | `/srv/openclaw/config/` | tar + zstd, minus the exclusions below |
| `MANIFEST.json` | | written last: names, sizes and sha256 of the ciphertexts, the recipients, skipped stores. A set without it is incomplete and is deleted by the next run |

The state archive leaves out what is regenerated or reinstalled:
browser caches and model downloads, `tools/` (agent toolchains), `npm/` (the
OpenClaw npm plugins: after a restore, reinstall each with `openclaw plugins
install @openclaw/<id>@<core version>`, the trusted install the gateway needs),
`cache/`, `tmp/`, `logs/`, `node_modules`, .NET build output, the archives of
sessions already migrated into SQLite, codex `logs_*` databases, and
pre-migration `.bak` copies. The full list is `STATE_EXCLUDES` in the script.
The workspace and the vault are not in the set: the workspace is rebuilt from
this repo, the vault has its own mirror (above).

**Encryption.** Every object is encrypted to the captain's age key (the same
identity as the master secrets file and finance-sentry) and, once
`OFFBOX_BACKUP_AGE_IDENTITY` is set, to the on-box restore-check key too. The
captain's key alone restores everything; the on-box key exists so the monthly
check can decrypt without the captain's key ever being on a service account.

**Size, retention, cost** (measured 2026-10-14): one set is about 0.31 GB
(state 281 MB, SQLite 30 MB, identity 1.4 MB, backstage 32 KB), written in
under a minute. Retention keeps the newest 7 complete daily and 4 complete
weekly sets, about 3.4 GB, inside R2's 10 GB-month free tier even next to
finance-sentry's backups on the same account; past it R2 charges $0.015 per
GB-month (this retention: about $0.05 a month) and nothing for egress. Size it
again with:

```bash
sudo -u lifekit python3 /srv/lifekit-stack/scripts/offbox-backup/offbox_backup.py estimate
```

**Shared bucket, own prefix.** The job uses finance-sentry's R2 bucket and
key pair (captain's call, 2026-10-14: no new bucket or token to make, and he
accepts that either job's credential can delete the other's objects). The
values are copies of finance-sentry's `BACKUP_R2_*` in the master file
(`docs/secrets.md`). The two jobs never overlap: finance-sentry writes, lists
and prunes only `daily/` and `weekly/` at the bucket root (S3 `ListObjectsV2`
with that prefix, then deletes only the keys it listed), and every remote path
this job touches goes through `scoped()`, which refuses anything not strictly
under `<bucket>/lifekit/`; its prune deletes only directories named like a set
(`lifekit/<daily|weekly>/<UTC stamp>`). A prefix that is empty, nested, or
`daily`/`weekly` stops the job before any call. `scripts/tests/test_offbox_backup.py`
holds both sides.

**Switching it on.** Until `stack.env` has the four R2 values, both timers run,
log one `not configured (missing ...)` line and exit 0: nothing is uploaded,
nothing alerts. The values and `OFFBOX_BACKUP_AGE_IDENTITY` are in the master
file already (firstmate copied them sops-to-sops and minted the identity
straight into it); on the live box, once:

1. Render: `sudo bash scripts/secrets/render-stack-env.sh` (or with firstmate's
   key: `sudo SOPS_AGE_KEY_FILE="$HOME/.config/sops/age/firstmate.agekey" bash
   scripts/secrets/render-stack-env.sh`). No redeploy: the timers read
   `stack.env` on each run.
2. Install the units (the deploy has no sudo; the installer also adds `age`
   and `zstd` from Debian and a pinned rclone from rclone.org, checked
   against its sha256, at `/usr/local/lib/lifekit-offbox/rclone-<version>`):

   ```bash
   sudo bash /srv/lifekit-stack/scripts/offbox-backup/install-offbox-backup.sh
   systemctl list-timers 'lifekit-offbox-*'
   ```

3. First run by hand, then the restore check (it sends one Telegram message):

   ```bash
   sudo systemctl start lifekit-offbox-backup.service
   journalctl -u lifekit-offbox-backup -n 20 --no-pager
   sudo systemctl start lifekit-offbox-verify.service
   journalctl -u lifekit-offbox-verify -n 20 --no-pager
   ```

**Why not Debian's rclone.** trixie ships rclone 1.60.1, which reads the
object back after each upload with a `HEAD ...?versionId=` request. R2 answers
that with `501 Not Implemented`, so every upload is reported as failed
although the object was written (the first live run on 2026-10-14 failed this
way, and its failure path deleted the set). Upstream rclone does a plain
`HEAD`. The units set `RCLONE` to the pinned binary; bump it in
`install-offbox-backup.sh` (the version plus both zips' sums from that
release's `SHA256SUMS`) and rerun the installer.

**Failures.** A failed store deletes the set being written and fails the
oneshot; a file `lifekit` cannot read counts as a failed store (tar exits
non-zero), so one root-owned file under the state dir turns every night red
until it is fixed. A listing error during retention also fails the oneshot and
deletes nothing. The gauge collector's `unit` section reports `host_unit_failed{unit="lifekit-offbox-backup"}`
and the "host systemd unit is down or failed" rule alerts, like the identity
dump. Fix the cause, start the service again, and `sudo systemctl
reset-failed lifekit-offbox-backup.service`.

**The monthly restore check** (first Sunday, 05:00) fetches the newest complete
set (it fails when that is older than 48 hours), checks each ciphertext
against the manifest's sha256, decrypts with the on-box key and proves each
store restores: the gzip and the `pg_dumpall` footer of the identity dump,
`pg_restore --list` on the backstage, basket and wger dumps, each in a throwaway
`--network none` container, the nutrition-claw and life-state archives extracted
and their files counted against the manifest, a tar listing of the state with `openclaw.json` in it, `PRAGMA
quick_check` on every SQLite copy, and the secret key against the live one by
hash only. The verdict goes to the owner through notify-relay: `good` with one
line per store, or `act` naming what failed. A verdict the relay refuses fails
the unit. Scratch lives in the unit's private `/tmp` and is removed.

**Restoring by hand.** On any machine with `age`, `rclone` and the captain's
key (`~/.config/sops/age/keys.txt` on the admin account, or KeePassXC), or on
the box. Reading works with any rclone, Debian's included. Never add `-v` or
`-vv` with this environment: rclone's debug log prints every
`RCLONE_CONFIG_*` value, the secret key included. Pick a set in the
Cloudflare dashboard, or list them:

```bash
# the four values: sops decrypt --extract '["OFFBOX_BACKUP_R2_..."]' secrets/lifekit.env.sops
export RCLONE_CONFIG_OFFBOX_TYPE=s3 RCLONE_CONFIG_OFFBOX_PROVIDER=Cloudflare \
  RCLONE_CONFIG_OFFBOX_REGION=auto RCLONE_CONFIG_OFFBOX_NO_CHECK_BUCKET=true \
  RCLONE_CONFIG_OFFBOX_ENDPOINT=<endpoint> RCLONE_CONFIG_OFFBOX_ACCESS_KEY_ID=<id> \
  RCLONE_CONFIG_OFFBOX_SECRET_ACCESS_KEY=<secret>
rclone lsf offbox:<bucket>/lifekit/daily/
rclone copy offbox:<bucket>/lifekit/daily/<stamp> ./set
cat set/MANIFEST.json; sha256sum set/*.age        # compare with the manifest
K=~/.config/sops/age/keys.txt
```

- Identity: `age -d -i $K set/identity.sql.gz.age > identity-<stamp>.sql.gz`,
  then the restore in [Identity provider (Logto)](#identity-provider-logto)
  with that file.
- Backstage, into a running `backstage-db` (stop the app first, start it after):

  ```bash
  docker stop backstage
  age -d -i $K set/backstage.dump.age | docker exec -i backstage-db \
    sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner'
  docker start backstage
  ```

- Basket, into a running `basket-db` (stop the app first, start it after):

  ```bash
  docker stop basket-app
  age -d -i $K set/basket.dump.age | docker exec -i basket-db \
    sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner'
  docker start basket-app
  ```

- Nutrition and life-state, with the gateway stopped (`/var/lib/lifekit` is
  `LIFEKIT_STATE_DIR_HOST` when that is set). `sudo tar` keeps the archived
  ownership, which the gateway needs to write them:

  ```bash
  for s in nutrition-claw life-state; do
    sudo install -d /var/lib/lifekit/state/$s
    age -d -i $K set/$s.tar.zst.age | zstd -dc | sudo tar -x --numeric-owner -C /var/lib/lifekit/state/$s
  done
  ```

- Secret key, before the gateway starts:
  `age -d -i $K set/openclaw-secret-key.tar.age | sudo -u lifekit tar -x -C /srv/openclaw/secret-key`
- OpenClaw state, with the gateway stopped, the state first and the databases
  over it (delete any `*.sqlite-wal`/`*.sqlite-shm` left beside them first):

  ```bash
  age -d -i $K set/openclaw-state.tar.zst.age | zstd -dc | sudo -u lifekit tar -x -C /srv/openclaw/config
  age -d -i $K set/openclaw-sqlite.tar.zst.age | zstd -dc | sudo -u lifekit tar -x -C /srv/openclaw/config
  ```

  Then reinstall the npm plugins (above) and start the gateway with `bash scripts/deploy.sh`.

**Retiring dead host data** (the owner's call, 2026-12-02: dead data is deleted
only after a tar to an off-box backup whose listing is verified). `archive`
puts any paths off-box as one set and checks it before you delete anything:

```bash
sudo RCLONE="$(grep -oP '^Environment=RCLONE=\K\S+' /etc/systemd/system/lifekit-offbox-backup.service)" \
  python3 /srv/lifekit-stack/scripts/offbox-backup/offbox_backup.py archive <label> <path>...
```

It tars the paths (full host paths in the members, symlinks inside them not
followed; a path that is itself a symlink is refused - name the real path) with
zstd, encrypts to the same recipients as the nightly set, and uploads
`lifekit/retired/<UTC stamp>-<label>/<label>.tar.zst.age` plus a `MANIFEST.json`
(the paths, the ciphertext's sha256, the file and entry counts, a digest of the
listing). It then fetches the object back, checks its sha256, decrypts it with
the on-box key and lists the tar against the manifest. Delete the paths only
after exit 0 and the `verified off-box: lifekit/retired/...` line. Any failure
deletes that set and exits 1; so does a missing R2 value or
`OFFBOX_BACKUP_AGE_IDENTITY` (one `not configured` line, nothing uploaded).
Run it as root for data `lifekit` cannot read; the `RCLONE` above is the units'
pinned rclone, since Debian's cannot upload to R2 (above). Retention never
touches `retired/`: those sets stay until removed by hand with `rclone purge
offbox:<bucket>/lifekit/retired/<stamp>-<label>`. Restore as above:
`age -d -i $K <label>.tar.zst.age | zstd -dc | sudo tar -x -C /`.

**Undo:** `sudo systemctl disable --now lifekit-offbox-backup.timer
lifekit-offbox-verify.timer && sudo rm
/etc/systemd/system/lifekit-offbox-{backup,verify}.{service,timer} && sudo
rm -r /usr/local/lib/lifekit-offbox && sudo systemctl daemon-reload`, and
remove the installer call from `bootstrap-vps.sh` in the same PR. The bucket
keeps the sets until `lifekit/` is deleted:
`rclone purge offbox:<bucket>/lifekit` with the environment above, never the
bucket or its root (finance-sentry's backups live there). Drop the four
`OFFBOX_BACKUP_R2_*` lines from the master file, not the token: finance-sentry
still uses it.

## Ops door

The alert door of the fleet store (decision 0019, lifekit-stack#827, on #834). Grafana's
webhook contact point `ops-door`
(`compose/observability/grafana/provisioning/alerting/contact-points.yml.tmpl`)
POSTs every alert notice, firing and resolved, any severity, to the `ops-door` compose service
(`compose/ops-door/`, `:8097`, internal-only, 128m), which writes one `alert` item per
fingerprint into the fleet store ("The fleet store" under the job queue). This is the one
path from Grafana to an agent; it replaces the plan to file a GitHub issue per alert (and the
GitHub token that needed, #785). The envelope on each item and the receipt in each reply
(`{id, url, state}`) are the build-standards entry "Envelope and receipt at every door"
(vault, 2026-11-16); the receiver enforces it where the item is made and this section does
not restate it. The route in `policies.yml.tmpl` is `continue: true`, so Telegram delivery
for critical alerts is unchanged, and it sits after the external-heartbeat route, so the
dead-man alert is never recorded.

What it does, per alert fingerprint (alert name plus identifying labels;
`severity` and `grafana_folder` are left out so a re-grading does not fork an
incident). The item id is `alert-<12 hex of the fingerprint>`:

- **First firing** opens the item: origin `grafana`, owner `firstmate` (`OPS_DOOR_OWNER`),
  class `ops`, the readable fingerprint, thread `ops-door:<id>`, and an acceptance line that
  carries the severity and the runbook line (the alert's `runbook_url` annotation, else
  "Alert remedies" below). The severity, runbook, summary, description and labels are also
  kept in the item's label and payload; `jobq.py list --json` shows the envelope only, which
  is why the acceptance carries them.
- **A repeat** on the open item adds a count (`repeats`) and the latest occurrence, in the
  store; the receiver keeps no state of its own, so a restart loses nothing.
- **A resolve** closes the open item as `completed`. A resolve with no open item (a restart
  of Grafana, a notice that arrived twice) is ignored.
- **A firing after a close** reopens the item (`reopens`), the same fingerprint.
- **A malformed payload** (no alerts list, an alert with no name or an unknown status) is
  refused whole with 400, before any alert in it is applied; Grafana's retry cannot fix it,
  so it shows as `ops_door_events_total{outcome="malformed"}`. A store failure is 502, which
  Grafana retries.

The door runs the installed queue script (`skills/job-queue`, mounted read-only at
`/opt/job-queue`) against the store directory (`/var/lib/lifekit/job-queue`, mounted
read-write at `/jobq-store`); the container's `node` user is uid 1000, the gateway's user, so
the 0700 directory is its own. `jobq.py` stays the only writer and takes its own lock. The
door holds no credential.

**Host steps (once, in this order).** The queue's own install comes first
(`scripts/ensure-skills.sh`, run by the deploy); the deploy goes red at "ops door:
receiver live" until the store directory and the script are in place.

0. The deploy creates the store directory (`/var/lib/lifekit/job-queue`, the `lifekit`
   account's uid 1000, mode 0700, matching `jobq.py`'s own `mkdir`) before `compose up`, so a
   fresh install does not leave Docker to create it root-owned; nothing to do by hand. It
   does the same for the script's mount source, `<gateway config dir>/skills/job-queue` (0755).
1. Merge; the deploy rebuilds and recreates `ops-door` (python3 is in the image now) and
   reloads Grafana's provisioning. Nothing is minted or placed: delete
   `OPS_DOOR_GITHUB_TOKEN` and `OPS_DOOR_*` threshold/spool lines from the master file if
   they were ever set. The deploy's check is `scripts/ensure-ops-door.sh`: `/ready` is 200
   (the script runs and the store directory takes writes) and `POST /alerts` accepts an empty
   notice and refuses a malformed one.
2. Check it by hand with one test alert through the same path Grafana uses (from the host,
   as the admin account; `G` is the gateway, resolved with `openclaw_gateway_id`, and
   the payload below is a notice for a made-up alert name):

   ```bash
   docker exec compose-ops-door-1 node -e '
   fetch("http://127.0.0.1:8097/alerts", {method: "POST", body: JSON.stringify({alerts: [{
     status: "firing", labels: {alertname: "ops-door-install-check", severity: "warning"},
     annotations: {summary: "install check"}}]})}).then(async r => console.log(r.status, await r.text()))'
   docker exec "$G" python3 /home/node/.openclaw/skills/job-queue/jobq.py list --json | grep ops-door-install-check
   ```

   The item shows with type `alert`, owner `firstmate`, class `ops` and the acceptance line,
   and on the fleet page (the dashboard's fleet view) among the open items. Close it the
   way a resolve does: the same `fetch` with `status: "resolved"`, or
   `jobq.py close alert-<id> completed "install check"`.
3. Grafana reads provisioning at startup; the deploy's provisioning reload picks up the
   contact point and route on the next deploy.

`curl`-style notices go to `POST /alerts` from inside the compose network with an
Alertmanager payload. `/ready` going red (the queue script or the directory missing or not
writable) turns the next deploy red and shows as a failing `ops-door` target. Logs are JSON
with a trace id; `/metrics` carries `ops_door_events_total{outcome=...}`
(`firing`, `repeat`, `reopened`, `resolved`, `ignored`, `malformed`, `errors`).

**Retired alert paths (lifekit-stack#843).** The `alert-inbox` poller (its notes were the alert
half of the fm-inbox) and the `ops-door-escalate` timer with its escalation spool are gone from
the repo; Grafana's own `DatasourceError` alerts and the `grafana-rule-evaluation-failing` rule
cover the Prometheus or Loki outage the poller used to note. A box that still has them retires
them once (root), after a week of this path with no alert missed (every Grafana firing rule
has an `alert` item):

```bash
sudo systemctl disable --now alert-inbox.timer ops-door-escalate.timer
sudo rm -f /etc/systemd/system/alert-inbox.service /etc/systemd/system/alert-inbox.timer \
  /etc/systemd/system/ops-door-escalate.service /etc/systemd/system/ops-door-escalate.timer \
  /etc/lifekit/alert-inbox.env \
  /var/lib/lifekit/installed/alert-inbox /var/lib/lifekit/installed/ops-door-escalate
sudo rm -rf /var/lib/lifekit/ops-door
sudo systemctl daemon-reload
rm -rf ~/.local/state/lifekit-alert-inbox   # as the admin account, the poller's state
```

## Alert remedies

What the agent that receives an `alert` item ("Ops door", above) may do about each
provisioned rule without asking, and when it reports up. Every row may always
run read-only diagnosis — the rule's own description commands, `docker
logs/inspect/stats`, `journalctl`, `systemctl status` — at no cost.

**Production test for containers.** A container is production only if its
compose project label is one of `compose openclaw identity edge reminder-bot finance-sentry
dashboard backstage basket devclaw xui` **and** its name starts with that project:

```bash
docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}} {{.Name}}' <container>
```

Everything else is scratch (a throwaway stack from a worker; two scratch
replicas carry `project=openclaw`, so only the name test catches them).

**The tiers.** *Unattended* is the remedy the agent applies itself, then runs
the verification named after it. *Routed instruction* is a remedy that waits
for an instruction naming it. `ISSUE` means file an issue (or a PR) in the
owning repo rather than act on the box.

**Report up** means a note to the agent or person that owns the fleet, with
the rule, labels, what was done and the verification result:

- **R1:** not cleared 30 minutes after the remedy.
- **R2:** the same rule and labels fired 3 or more times in 7 days.
- **R3:** any action taken on a production container.
- **R4:** an incident: a production service down past 15 minutes, money
  moving, a security event, or a dead credential stopping automation. Relay at once.

| Rule (severity) | Unattended (verify after) | Routed instruction | Report up |
| --- | --- | --- | --- |
| `target-down` (critical) | If a CI deploy run is in progress (`gh-axi run list -R lifekit-hq/lifekit-stack --status in_progress --limit 3`) wait for it to end; else `docker ps -a --filter name=<job>`, map the job to its container, read its logs. Verify `up{job}` = 1 | Any start, restart or recreate | Still down 15 min with no deploy running: R4 |
| `container-exited-abnormally` (critical) | Scratch: remove it (`docker rm -f <c>`, never `-v`) or have its owner remove it. Production: `docker logs --tail 100 <c>` into the report | Production: `docker start <c>` | Production: R3 at once. Scratch: R2 |
| `container-stopped-or-vanished` (critical) | Compare `git log --since=24h` of the owning repo: a container retired or renamed by a merge is log-only (the rule clears itself in about 30 min) | Bringing a production service back | Not explained by a merge: R3 |
| `container-restarting` (critical) | Scratch: `docker stop <c>`. Production: `docker logs --tail 50 <c>` | Any intervention on a production container | Production looping 15 min: R4 |
| `container-restarting-slow` (critical) | As `container-restarting` | As `container-restarting` | Production: R3 |
| `container-unhealthy` (critical) | Scratch: `docker stop <c>`. Production: `docker inspect --format '{{json .State.Health}}' <c>` | Production restart | Production unhealthy 15 min: R3, and R4 if it is down |
| `docker-exporter-scrape-errors` (critical) | `docker logs compose-container-exporter-1 --tail 50`; treat the container rules above and `container-oom-killed` / `container-near-memory-cap` as blind until it clears | Recreating the exporter outside a deploy | R1 |
| `container-oom-killed` (critical) | Scratch: find the owner, have it cap memory (`--memory 2g`, single-node builds) and remove the dead container. Production: `docker inspect -f '{{.State.OOMKilled}} {{.State.ExitCode}}' <c>` and `docker logs --tail 100 <c>`, then ISSUE raising `mem_limit` (the deploy recreates it) | Live `docker update --memory` | Production: R3 at once. Scratch: R2 |
| `root-filesystem-low-space` (warning) | `df -h /`, `docker system df`; delete backed-up leftovers (the prune policy and "Rollback images" above); have workers clear their worktree build output. Verify free space is back above 10% | Any prune outside the installed timers | Free space under 10%, or no improvement in 24 h |
| `tmp-filesystem-nearly-full` (warning) | As `root-filesystem-low-space`; verify `df -h /tmp` ("Moving /tmp off RAM") | Root-owned leftovers | As `root-filesystem-low-space` |
| `host-ram-nearly-exhausted` (critical) | `ps -eo pid,ppid,rss,etime,cmd --sort=-rss \| head -20`; `kill -TERM` a runaway host `ng test` and its headless-chrome children; pause new worker launches; have .NET workers use `-m:1`. Verify available RAM is above 10% within 15 min | Stopping anything else (a compose container, a daemon, a session) | R1 at 15 min: R4 (the box is at risk) |
| `host-swap-and-ram-pressure` (warning) | As `host-ram-nearly-exhausted` | As `host-ram-nearly-exhausted` | R1 |
| `textfile-collector-stale` (warning) | `journalctl -u <writer> -n 30`. Quota telemetry returning 429 is not exhaustion: log-only. Once the cause is fixed, start the writer unit once and verify the file's mtime advances | Unit file edits | Stale over 2 h for a non-quota file, or R2 |
| `textfile-collector-scrape-error` (warning) | `docker logs compose-node-exporter-1 --tail 50`; a malformed repo gauge: ISSUE | | Still firing after 1 h |
| `host-unit-down-or-failed` (warning) | `systemctl status <u>`, `journalctl -u <u> -n 50`. A failed one-shot unit may be reset (`reset-failed`) and started once after its cause is fixed; the `lifekit-docker-prune` red from an unlabelled `:prev` image is by design ("Rollback images"); repo bugs: ISSUE. Verify the unit is active | Runner units, docker, containerd, tailscaled and the prune units | Backup or verify unit red 2 nights; any unit red 24 h |
| `claude-quota-behind-pace` (warning) | Log-only: low usage is not a reason to change work | | Never |
| `claude-quota-nearly-exhausted` (critical) | Log-only; pausing and resuming at the reset belongs to the fleet owner | | One report per weekly window, keyed by the reset date |
| `claude-quota-runway-short` (warning) | Log-only: burning the quota down before the reset is intended | | Never |
| `host-memory-pressure` (warning) | As `host-ram-nearly-exhausted` at lower urgency; the annotation's top-3 groups say where to look | As `host-ram-nearly-exhausted` | Firing 60 min, or a group over its `docs/resource-budget.md` line on 3 days in 7 |
| `container-near-memory-cap` (warning) | `docker stats --no-stream <c>`; ISSUE: a PR raising `mem_limit` | Live limit change | R2, or it reaches `container-oom-killed` |
| `host-swap-high` (warning) | Log-only unless `host-ram-nearly-exhausted` or `host-memory-pressure` also fires (a full swap with free RAM is steady state) | | As `host-memory-pressure` |
| `devclaw-heartbeat-hung` (critical) | Read `/health` of the devclaw container | The restart the description prescribes (a production container) | At once: R3 |
| `devclaw-token-burn-high` (warning) | `docker logs devclaw-devclaw-mcp-1 --tail 100` and its `/metrics` | | 2 consecutive hours |
| `notify-relay-cannot-deliver` (critical) | `docker logs compose-notify-relay-1 --tail 100` | Repairing the Telegram bot setup | At once: R4 (the owner's incident path is down) |
| `openclaw-run-failed` (critical) | `docker exec openclaw-openclaw-gateway-1 openclaw cron list --all`, `cron runs <id> --limit 5`, `tasks list --status failed`. Timeouts and "receipt authority unavailable" are transient: log-only (the next scheduled run is the retry). An MCP-start failure (error `Claude Code started without the OpenClaw MCP server`): re-run that job once, `cron run <id> --wait --wait-timeout 10m`, only when the failed run is the job's latest and no re-run of it was made yet; verify the re-run ended ok in `cron runs <id> --limit 2` ("MCP-start failures" below). A config or code cause: ISSUE | A gateway restart; any other manual re-run of a job that announces to the owner | The same job fails 3 in a row, or one error class 3 or more times in 7 days: ISSUE and report. An auth-class error: report |
| `claude-oauth-token-expiring` (warning) | Prepare the branch with the date edits (`docs/secrets-runbook.md`, token rotation) | Renewing the token | First firing |
| `claude-credential-expiring` (warning) | `docker exec openclaw-openclaw-gateway-1 claude auth status --json` (authMethod, no token value) and the wrapper's "setup token unavailable" line in the gateway log (`docs/secrets-runbook.md`, "Claude service token") | Fixing the SOPS mount or `CLAUDE_OAUTH_TOKEN`; `openclaw models auth` for an `openclaw-profile` | First firing; an already expired credential: R4 |
| `claude-code-off-setup-token` (warning) | As `claude-credential-expiring`: find the wrapper's "setup token unavailable" line and its cause | Fixing the SOPS mount, the gateway age key or the value, then a gateway restart | First firing |
| `credential-expiring` (warning) | `claude auth status --json \| jq .loginExpiresAt` as the named home's user, or `cswap list --json \| jq '.accounts[] \| {number, loginExpiresAt}'` (dates, no token); the labels say which credential and home (`docs/secrets-runbook.md`, "Login expiry monitor") | Nothing: renewing a login is the owner's `claude auth login`, then `cswap add` for the admin account | First firing: the admin login runs firstmate and every worker, so an owner report at once; an already ended one: R4 |
| `credential-expiry-unknown` (warning) | `sudo systemctl start lifekit-credential-expiry.service`, then `journalctl -u lifekit-credential-expiry.service -n 30` and the `credential_expiry.prom` lines with value 0 | A signed-out home: the owner signs in as that user, or a PR removes its `--home` from the unit | Firing 24 h |
| `setup-token-expiring` (warning) | The labels name the credential and its home; the declared date and where it came from are in `scripts/credential-expiry/fixed-dates.json` (no command dates the token, `docs/secrets-runbook.md`, "Login expiry monitor") | Renewing the token | First firing: the token ends on a hard date, so an owner report at once with the days left; an already ended one: R4 |
| `ledger-finance-drift` (warning) | Read the drifting file; with no finance facts in it, a PR adding it to `WORKSPACE_ALLOW` | Carrying the facts to finance-sentry and retiring the file | Finance facts present: one request for a decision |
| `openclaw-api-credit-50` (warning) | `bash /srv/lifekit-stack/scripts/openclaw-auth/auth-mode.sh status` for the estimate and key state ("OpenClaw auth mode") | Top-ups, key changes, switching modes | Log-only; the 75% rule is the page |
| `openclaw-api-credit-75` (critical) | As `openclaw-api-credit-50`; report the estimate and the days left at the current burn | Top-ups (captain: Console credit, then `credit_usd` in `scripts/openclaw-auth/credit.json` by PR) | One request for the captain: top up or let the guard fall back at 95% |
| `openclaw-api-credit-90` (critical) | As `openclaw-api-credit-50` | Top-ups and `auth-mode.sh` switches | One request for the captain: top up now, or accept the automatic fallback to the subscription |
| `openclaw-api-fallback-engaged` (critical) | Read the `reason` label; `auth-mode.sh status` confirms mode `subscription` and a verified turn; report which cause fired | `auth-mode.sh api` and key or credit changes | One request for the captain: new key or top-up, then `auth-mode.sh api` |
| `finance-backup-verify-stale` (warning) | `docker logs finance-sentry-api --since 2h \| grep -i restore`; ISSUE in finance-sentry | | Unverified over 14 days (data at risk) |
| `finance-retention-stale` (warning) | As `finance-backup-verify-stale` for the retention jobs; ISSUE | | 3 days |
| `finance-job-consecutive-failures` (warning) | Grep the job in the API logs; a provider outage or rate limit is log-only; a code cause: ISSUE | An expired bank consent or API key | A credential cause: report. Failing over 24 h |
| `fleet-summary-stale` (warning) | Read `fleet_home_summary_generated_timestamp_seconds{home}` in `/var/lib/node_exporter/textfile/fleet.prom`. For the agent's own home, run its session-start recovery; for any other home, log-only (its keeper restarts it; never touch another home) | | Another home stale over 60 min |
| `fleet-summary-invalid` (warning) | Open the fleet page: the `homes` row of each invalid home carries `reason` and `invalidity`; `fleet_home_summary_invalid_reason{home,kind}` names the home and kind. The cause is that home's state (e.g. `orphan_in_flight`): report it to the owning home, never edit it from here | | Invalid over 24 h |
| `fleet-summary-invalid-24h` (critical) | As `fleet-summary-invalid` ("Fleet decay alerts") | | First firing: report |
| `service-not-ready` (critical) | "Fleet decay alerts": `docker ps -a`, `docker logs --tail 100 <c>`, then `curl` the `lifekit.contract.ready` path on the container address; a service retired by a merge clears itself in 30 min | Production restart | First firing: R3 |
| `scout-judge-behind` (critical) | "Fleet decay alerts": the judging home's watch loop and its scout-judge task | Work in another home | First firing: report to the judging home |
| `inbox-notes-stalled` (critical) | "Fleet decay alerts": the fleet page's stalled list names each note and home | Acknowledging another home's notes | First firing: report to the owning home |
| `grafana-notification-delivery-failing` (critical) | `docker logs compose-grafana-1 --since 30m \| grep -i notif` | Repairing the Telegram bot setup | R1: R4 (the phone path is blind) |
| `grafana-rule-evaluation-failing` (critical) | Grafana's log names the rule uid; ISSUE: a fix PR to the rule file (the deploy reloads Grafana) | | R2, or over 2 h |
| `prometheus-config-reload-failing` (critical) | `docker logs compose-prometheus-1 --tail 50`; ISSUE | | R1 |
| `prometheus-tsdb-compaction-failing` (warning) | Logs and `df` | Anything on the `prometheus_data` volume | Second firing |
| `prometheus-notifications-dropped` (critical) | Logs | | R1 |
| `weekly-release-not-merged` (warning) | `gh-axi run view <run id from the alert's run_url> -R <repo> --log-failed`. A flaky run: `gh-axi workflow run weekly-release.yml --ref main -R <repo>`. A real failure: fix the release PR's failing check | | Unmerged after 2 re-runs or 7 days |
| `agent-mail-sent` (critical, Loki) | `docker logs --since 1h openclaw-google-workspace-mcp-1 \| grep send_gmail_message`; match each send to an explicit request | | Any send with no matching request: R4 (security) |
| `external-heartbeat-watchdog` | None: it fires by design (`heartbeat.yml.tmpl`) and carries no signal | | Never |

A remedy that is not in the table is not unattended: report up with the diagnosis.

**MCP-start failures (`openclaw-run-failed`, lifekit-stack#897).** A cron agent turn on the
`claude-cli` runtime can fail at start-up with `Claude Code started without the
OpenClaw MCP server (status failed). The CLI process was retired; retry the request to start a
fresh process.`: the anthropic plugin reads Claude Code's start-up message, finds the OpenClaw
MCP server not connected, and retires the process at that message. The run's tools, the
message tool among them, are behind that very server and the run ends in an error, so it sent
nothing and a re-run cannot duplicate a message. The scheduler does not re-run it: a recurring
job re-runs early only for errors its transient classifier matches (rate limit, overload,
network, timeout, server error), that classifier has no config key or `cron` flag, and this
message matches none of them (checked against OpenClaw 2026.12.2, the pinned image, and the
same code in 2026.12.4 and 2026.12.6-beta.2). Left alone, the occurrence is lost until the
next scheduled run (leetcode-daily on 2026-12-07). So the agent that receives the alert item
re-runs the job once, as the row says; a second MCP-start failure for the same occurrence is
not re-run again but reported, since a repeat means the server is failing to start, not a
one-off. Command payloads start no Claude Code process and cannot fail this way.

## External heartbeat (dead-man)

The box's own alerts watch the box, so they cannot report the box, Docker,
Grafana's alerting or the notifier being dead. An always-firing Watchdog rule
routes to a webhook contact point that pings a heartbeat check hosted outside
the box every few minutes; the external service alerts the owner when the pings
stop. Because the ping is Grafana's own notification, it proves rule
evaluation and delivery are alive, not just the host.

**What its alert means:** the check has not been pinged within its grace
period. Suspect the host, Docker, Grafana, or the box's outbound network, in
that order; `docker ps`, then Grafana logs.

**Enable:** create a heartbeat/cron-style check with an external service (an
account only the owner can create; expected period a few minutes plus a grace
period, notifying the owner by a channel independent of the box), then set its
ping URL as `LIFEKIT_EXTERNAL_HEARTBEAT_URL` in the box env file
and deploy. The URL is a secret: env file only, never in the repo. Unset =
disabled; deploy provisions a delete of the watchdog rule (so disabling after enabling stops the pings) and continues. Changing the
variable needs the Grafana container recreated (a deploy does it).

## When Telegram goes silent

Symptom: your bot stops responding, no errors visible.

```bash
ssh <your-vps-tailscale-name>
cd /srv/lifekit-stack/compose/openclaw    # compose project `openclaw`
docker compose logs -f openclaw-gateway --tail 100
docker compose --profile cli run --rm -T openclaw-cli openclaw doctor
docker compose --profile cli run --rm -T openclaw-cli openclaw channels list
```

Common causes:

1. **Telegram token rotated** — compare the account's bot token (a SOPS secret, see `docs/secrets.md`) against your BotFather token. Rotate it there, then `openclaw secrets reload`.
2. **Polling stalled** — `docker compose -p openclaw restart openclaw-gateway`.
3. **OpenClaw OOM** — `dmesg | grep -i oom`. If yes, scale up the VPS.
4. **Anthropic auth failing** — `bash /srv/lifekit-stack/scripts/openclaw-auth/auth-mode.sh status` says which mode the box is in and whether the key probe is accepted ("OpenClaw auth mode" above). In `api` mode a `rejected`/`exhausted` probe or a profile disabled for billing means the spend guard flips to `subscription` on its next pass (or run `auth-mode.sh subscription` now); in `subscription` mode check `docker exec openclaw-openclaw-gateway-1 claude auth status --json`: `authMethod` must be `oauth_token` (the setup token); `claude.ai` means the token wrapper fell back to the stored login, whose expiry `claude-credential-expiring` watches, so fix the token source (`docs/secrets-runbook.md` "Claude service token") rather than re-logging in. The key's rotation and the SecretRef refs are in `docs/secrets-runbook.md`, "Claude service token"; `openclaw secrets audit --allow-exec` must show no unresolved ref.

## When a skill says "command not found" or "sharp: missing native binary"

Symptom: a skill that worked on the laptop fails on the VPS with `command not
found: life-state`, or `Error: Could not load the "sharp" module using the
linux-arm64 runtime` (nutrition-claw and any other skill with native deps).

Root cause: `rsync` from the laptop copies the skill source, but skips the
platform-specific bits — `node_modules/` built for the wrong arch, or a CLI
binary that was `npm install -g`'d on the laptop and never replayed on the
VPS.

`scripts/deploy.sh` now reinstalls every skill's `package.json` inside the
gateway container after rsync, and `compose/openclaw-gateway/Dockerfile`
bakes in `python3 / make / g++` so native modules (sharp ships a vendored libvips;
better-sqlite3, etc.) can rebuild on-host. That covers the per-skill
`node_modules` case automatically — re-run `scripts/deploy.sh` and the
`sharp` error should clear.

Skill CLIs that live outside this repo (e.g. `life-state`, which is built
from `~/projects/life-state` on the maintainer's laptop) are NOT handled
automatically — they have to be installed once on the VPS after the first
rsync. Inside the gateway container:

```bash
docker compose -p openclaw -f compose/openclaw/docker-compose.yml --env-file /srv/lifekit-secrets/stack.env \
  exec openclaw-gateway npm install -g /home/node/.openclaw/workspace/external/life-state
```

…and then restart the gateway. If `external/life-state` isn't there yet,
rsync it across alongside the skills directory.

## When `queue.jsonl` grows without draining

Symptom: `/var/lib/lifekit/queue.jsonl` (the runtime-state dir, split from the
vault in the 2026-05-27 runtime-knowledge split) keeps growing; domain files
under `/srv/memory/domains/` don't update.

Nothing in this stack drains that queue into the domain files. The component
that did, `lifekit-curator`, was retired 2026-05-25 and is not a compose
service at all. `lifekit-orchestrator` took over its two cron jobs
(`task_dispatch_15m` and `curator_30m`); it is retired too and no longer
defined in this stack, and its stated replacement — devclaw-mcp's in-process
queue — covers the task-dispatch half. Nothing here has taken over the curation half.

So a growing queue and stale domains are the expected state on this stack
today, not a fault to restart your way out of: domain curation is unowned here
until something claims it.

What you can still check is that the queue file is where it should be and that
the gateway — which appends to it — has both of its mounts:

```bash
ssh <your-vps-tailscale-name>
sudo -u lifekit -H bash            # owns /var/lib/lifekit and the docker group
cd /srv/lifekit-stack
ls -l /var/lib/lifekit/queue.jsonl                 # is it still growing?
docker compose -p openclaw -f compose/openclaw/docker-compose.yml --env-file /srv/lifekit-secrets/stack.env \
  exec openclaw-gateway ls -la /home/node/.life-state/queue.jsonl /home/node/memory/domains/
```

Inside the container the runtime-state dir is `/home/node/.life-state` and the
vault is `/home/node/memory` — neither is reachable at its host path.

## SSHFS auto-mount

To auto-mount `/srv/memory/` on your laptop at login:

```bash
# Add to /etc/fstab (Linux) or ~/Library/LaunchAgents (macOS)
<vps-tailscale-name>:/srv/memory /home/<you>/memory fuse.sshfs \
  noauto,x-systemd.automount,_netdev,user,idmap=user,follow_symlinks,IdentityFile=/home/<you>/.ssh/id_ed25519,allow_other,default_permissions,uid=1000,gid=1000  0 0
```

For macOS use `macFUSE` + the equivalent `LaunchAgent` config. For WSL, a `systemd-user` automount is the cleanest path.

If the mount is flaky over Tailscale, try:

```bash
sshfs -o reconnect,ServerAliveInterval=15,ServerAliveCountMax=3 ...
```

## Recovering from a complete VPS loss

You provisioned a VPS, it died, and you want to come back up on a fresh one.

```bash
# 1. New VPS, fresh Debian 13 (Ubuntu 24.04 also works). SSH in (over its temporary public address).
# 2. From your laptop. The bootstrap joins the tailnet, then closes public SSH
#    (see "Host firewall (nftables)" above): reconnect over the tailnet after.
cd lifekit-stack
lifekit init-stack --target <new-vps-ip>
# Wizard reuses your saved wizard.yaml (from your private backup, NOT this repo).

# 3. Restore /srv/memory/ from your private vault mirror (see "Backups" above -
#    it is plaintext, and only as fresh as its last push). Step 2 already
#    populated /srv/memory/ (system/modules.yaml), so a clone into it would
#    refuse - point the directory at the remote and reset onto it instead:
ssh <new-vps>
sudo -u lifekit -H bash            # /srv/memory is the lifekit account's
cd /srv/memory
git init -b main
git remote add origin <your-private-vault-repo>
git config user.email <you@example.com>
git config user.name "lifekit backup"
git fetch origin
git reset --hard origin/main
# OR rsync from a snapshot.

# 4. Restore /srv/openclaw/secret-key/, the OpenClaw state, the identity dump,
#    the nutrition-claw and life-state directories and the backstage, basket and
#    wger databases from the newest R2 set ("Off-box backup (R2)"
#    above, restoring by hand). Without the secret key, you re-pair every channel.
```

Total recovery time: ~30 minutes if your backups are current.

## Health check chain

After every deploy, the wizard runs:

```bash
cd /srv/lifekit-stack/compose/openclaw    # compose project `openclaw`
docker compose --profile cli run --rm -T openclaw-cli openclaw doctor
docker compose --profile cli run --rm -T openclaw-cli openclaw health
# Plus a synthetic Telegram self-message round-trip
```

If any of these fail, the wizard surfaces the error and does NOT mark the deploy as green. Manual `git revert` + re-deploy is the v0.x rollback path; auto-revert is on the v1 roadmap.

## When to scale up

Symptoms of an undersized VPS:

- `dmesg | grep -i oom` shows the kernel killing containers.
- `docker stats` shows persistent CPU saturation.
- OpenClaw logs say "polling timeout" frequently.

Most VPS providers offer a live resize to a larger plan (no data loss). For larger jumps, snapshot first.

## When to ask for help

Open a [GitHub Issue](https://github.com/lifekit-hq/lifekit-stack/issues) with:

- `lifekit init-stack --version`
- `docker compose version`
- VPS provider + plan
- `docker compose logs --tail 200` (sanitized — never paste tokens)
- What you tried before opening the issue

Other providers are accepted, but no official SLA in v0.x.

## Claude Code OpenTelemetry

Claude Code's built-in OTLP export replaces, once the numbers agree, the
hand-made `claude_quota_share_percent` path (`scripts/quota-share`, which
parses session transcripts, + the `quota-share` section of `scripts/host-gauge/lifekit-gauges.sh`).
**That path is not retired yet**: keep it running until firstmate's
absolute weighted 7-day usage agrees between the two for a full week (step 5).
The "Claude Code usage" dashboard
(`compose/observability/grafana/provisioning/dashboards/lifekit/claude-code.json`)
puts native (left) and transcript-derived (`claude_quota_share_percent`, right)
side by side on its top row, but the two bars divide by different consumer
sets: the native share divides by the consumers that export OTel only (today
firstmate alone, the two VPS homes, so its bar reads the account's whole used
percent), the transcript share by firstmate + devclaw + openclaw. Their bars do
not match and are not compared; only firstmate is, as weighted units.

Path: Claude Code (host) -> `127.0.0.1:4318` (otel-collector, loopback bind).
Metrics -> `metrics` pipeline (`deltatocumulative`) -> `prometheus` exporter
`:8889` -> Prometheus job `otel-collector-metrics` -> Grafana. Events
(`OTEL_LOGS_EXPORTER=otlp`) -> `logs` pipeline (`otlp` receiver, next to
`filelog/docker`) -> Loki. Resource attributes become metric labels (`consumer`,
`fm.home` -> `fm_home`) and Loki structured metadata. The dashboard applies
quota-share's weights in PromQL (input + 5*output + 1.25*cacheCreation +
0.1*cacheRead, x5/3 Opus/Fable, x1/3 Haiku); its bottom row splits tokens and
cost by `fm_home`. The captain's PC is not measured, as in the script: the
collector is loopback-only, so the PC needs its own path to 4318 first (a
follow-up).

### Operator steps

1. Merge the PR; the `deploy` job reloads Grafana provisioning but leaves the
   running collector alone (only its mounted config changed, and it has no hot
   reload). Recreate it on the VPS:

   ```bash
   cd /srv/lifekit-stack
   docker compose --env-file /srv/lifekit-secrets/stack.env -f compose/docker-compose.yml \
     up -d --no-build --force-recreate otel-collector
   ```

   Check:
   `curl -s -o /dev/null -w '%{http_code}\n' -X POST -H 'Content-Type: application/json' -d '{}' http://127.0.0.1:4318/v1/logs`
   prints `200` (it printed `404` before the logs pipeline took `otlp`), and
   Prometheus target `otel-collector-metrics` is up.
2. Set the environment at user scope on the host, in the admin account's
   `~/.claude/settings.json` `env` block (it covers every Claude Code session
   that account starts: the fleet homes, their workers and no-mistakes runs).
   `consumer=firstmate` matches the quota-share consumer those sessions belong
   to:

   ```bash
   jq '.env += {
     "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
     "OTEL_METRICS_EXPORTER": "otlp",
     "OTEL_LOGS_EXPORTER": "otlp",
     "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
     "OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:4318",
     "OTEL_METRICS_INCLUDE_SESSION_ID": "false",
     "OTEL_RESOURCE_ATTRIBUTES": "consumer=firstmate"
   }' ~/.claude/settings.json > ~/.claude/settings.json.new \
     && mv ~/.claude/settings.json.new ~/.claude/settings.json
   ```

   Leave `OTEL_LOG_USER_PROMPTS` and `OTEL_LOG_TOOL_DETAILS` unset: prompt text
   and tool arguments are then never exported (events keep a prompt's length
   and a tool's name).
3. Tag each fleet home, in that home's untracked `.claude/settings.local.json`
   (it overrides the user-scope value for sessions started in the home, so it
   repeats `consumer`). `<home>` is the home directory's name (`firstmate`,
   `fm-vps`); run once per home:

   ```bash
   f=~/<home>/.claude/settings.local.json; [ -f "$f" ] || echo '{}' > "$f"
   jq '.env += {"OTEL_RESOURCE_ATTRIBUTES": "consumer=firstmate,fm.home=<home>"}' "$f" > "$f.new" && mv "$f.new" "$f"
   ```

   Sessions started before the change keep running without telemetry; each
   picks the env up on its next start (the main's keeper restarts it, second
   mates on their normal relaunch). Sessions started outside a home (workers in
   their own worktrees) carry `consumer` without `fm_home`. Container
   sessions (OpenClaw, devclaw) do not export; the transcript parser stays
   their only measure.
4. After the sessions restart and do some work, confirm:

   ```bash
   curl -s 'http://127.0.0.1:9090/api/v1/query' --data-urlencode 'query=count by (__name__, fm_home) ({__name__=~"claude_code_(token_usage_tokens|cost_usage_USD)_total"})' | jq -c '.data.result[].metric'
   curl -s -G 'http://127.0.0.1:3100/loki/api/v1/query_range' --data-urlencode 'query={service_name="claude-code"}' --data-urlencode 'limit=5' | jq '.data.result | length'
   ```

   The first lists both metric names for each home; the second is non-zero.
   If a metric name differs, fix the expressions in `claude-code.json`. In
   Grafana Explore (Loki), `{service_name="claude-code"} | fm_home="<home>"`
   shows one home's events; `event_name` (e.g. `api_request`, `tool_result`)
   is structured metadata.
5. Once the export has run for a full week (`increase(...[7d])` only counts
   from its start), compare firstmate's absolute weighted 7-day units, native
   against transcript-derived, as the admin account on the VPS:

   ```bash
   cd /srv/lifekit-stack
   q="$(jq -r '.panels[] | select(.title == "Share of weighted 7-day usage by consumer") | .targets[0].expr | split(" / scalar(")[0]' compose/observability/grafana/provisioning/dashboards/lifekit/claude-code.json)"
   curl -s http://127.0.0.1:9090/api/v1/query --data-urlencode "query=$q" | jq -r '.data.result[] | select(.metric.consumer == "firstmate") | .value[1]'
   python3 scripts/quota-share/quota_share.py --json | jq '.consumers[] | select(.name == "firstmate") | .weightedUnits'
   ```

   The first is the native figure (the numerator of "Share of weighted 7-day
   usage by consumer"), the second the transcript parser's. Native also counts
   admin-account sessions outside quota-share's `firstmate` globs (the parser
   lists those as unmatched in its `notes`), so it may run slightly higher.
   Only when the two agree each day for a week: retire the firstmate part of
   the gauge and `scripts/quota-share` in a separate change (devclaw and
   OpenClaw keep the parser until their sessions export).

Notes: `devclaw` also has its own `devclaw_tokens_total` input in the script,
which this export does not replace until devclaw's sessions carry the tag.
`metric_expiration` is 8d, so a consumer that stops reporting disappears from
the dashboard after a week. Events keep Loki's 7-day retention.

The metrics census (`docs/metrics-census.md`, issue #802) found no
`claude_code_*` series in the 30 days to 2026-12-07 and kept this path on
trial: the next monthly census drops it unless the dashboard has been opened
or another reader names its series.

OpenClaw vault search (`memory.search.extraPaths` over the vault mount) is
already in `compose/openclaw-gateway/platform.patch.json` (#192, see "Vault
search for every agent"); nothing further was needed for vault decision 0013
step 1.
