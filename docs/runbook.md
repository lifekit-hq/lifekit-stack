# Runbook

Operational guide. How to update, roll back, back up, and recover when things break.

> **Status:** pre-release. Some procedures are aspirational until v0.1.0 ships.

## Updating OpenClaw

The OpenClaw version is the `FROM` tag in `compose/openclaw-gateway/Dockerfile`
and nothing else. Dependabot does not bump it: its `docker` entry leaves
`compose/openclaw-gateway` out, so only the npm pins there get Dependabot PRs
("Updating images (Dependabot)"). A bump is a PR we make by hand, under the
channel rules below.

### Channel

The gateway follows OpenClaw's **extended-stable** channel, the long-term
release: its ghcr tags are `2026.M.33` and up (the December release is
`2026.12.33`, about mid-January), a month behind the weekly stable line, with
security fixes kept. The npm dist-tag `extended-stable` is the channel's head,
and an Infinitary automation rule on OpenClaw's GitHub releases
(`release_published` on `openclaw/openclaw`) files a bump task when that tag is
newer than the `FROM` tag.

Until the first extended-stable move, the gateway stays on the stable line
(`2026.12.14` is the current pin). Never move to a tag older than the current
`FROM`: `2026.11.33` is extended-stable but older than the 2026.12.x line, so it
is never a bump target.

### Bump loop

1. Pick the target: the newest tag on the channel that passes the rehearsal
   below. Read its release notes.
2. Edit the `FROM` tag on a branch, and move the signed-in browser with it: `ARG OPENCLAW_TAG` and `ARG ENTRYPOINT_SHA256` in `compose/openclaw/kit-browser/Dockerfile`, the fixture `scripts/tests/fixtures/openclaw-sandbox-browser-entrypoint-v*.txt` (the new tag's `scripts/sandbox-browser-entrypoint.sh`), and a recheck that `entrypoint.patch` still applies (`test_kit_browser.py` fails the bump until they match). A release that carries openclaw/openclaw#225087 gives Kit,
   Ledger, career and learnclaw Claude's native web search back: see [Claude WebSearch on workspace-confined agents](#claude-websearch-on-workspace-confined-agents).
3. Rehearse. `scripts/rehearse-openclaw-bump.sh` builds the image from the repo
   and runs `doctor --fix` on a copy of the live state; it must end green, and
   the live state is not touched. Then rerun the proof asks saved in the vault
   against that image. Any failure is a blocker for the bump.
4. Open the PR, let CI lint it, merge (squash). The main-push deploy job ships
   it, as below.

The deploy then does:

1. The OpenClaw deploy (`deploy-openclaw.yml`, after CI passes on main) runs
   `scripts/deploy-openclaw.sh`: builds the new image,
   and because the version changed: tags the running image as
   `lifekit-openclaw:prev` (the [one-rollback rule](#the-one-rollback-rule)),
   takes a full `openclaw backup create --verify --no-include-workspace` of the
   state with the old release's image (`:prev`), while the old
   gateway still serves (`openclaw-full-<old>-to-<new>-<stamp>.tar.gz` in
   `/srv/openclaw/backups/`, outside the state folder; the last two are kept,
   and a backup that fails or does not verify stops the deploy before the
   gateway is touched), stops the gateway, runs
   `doctor --fix --non-interactive` with the new image against the live
   state (config rewrite, SQLite migrations, official-plugin re-pin), then
   recreates the gateway and polls `/readyz` (up to 180s; a miss fails the deploy),
   then prints `openclaw channels status --probe` for the log. Read that log.
2. deploy-openclaw.sh then runs one real agent turn for `kit` (`SMOKE_AGENTS`
   overrides) in a throwaway `deploy-smoke-<agent>-<time>` session, which it deletes
   (`openclaw sessions delete`, the Control UI's delete) as soon as the turn ends, pass
   or fail, so no smoke chat stays in the agent's chat list; a session it cannot delete
   fails the run, naming the command that deletes it. No check without a session sees
   the runtime (`openclaw infer model run --gateway` goes to the provider around the
   claude-cli runtime, and `openclaw models status --check` makes no call). One turn per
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
3. Last, it runs the read-only post-upgrade smoke check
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

The agent CLIs (`claude`, `clawhub`, `summarize`)
are baked into the same image at the exact versions in `compose/openclaw-gateway/package.json`;
Dependabot's npm ecosystem opens their bump PRs. Only those top-level
versions are pinned, not their transitive trees. The entrypoint installs
only remain as a fallback when a command is missing. The other skill CLI
(`life-state`) stays entrypoint-installed (a host checkout).

The deploy takes the full verified state backup itself, on every version change and
before the gateway stops (see the deploy steps above), so a bump needs no
manual one. The migrations are one-way and an older gateway cannot read the
migrated state, so the image tags alone do not roll back. A bump migrates
databases when `OPENCLAW_STATE_SCHEMA_VERSION` or `OPENCLAW_AGENT_SCHEMA_VERSION`
(upstream `src/state`) differs between the two release tags; if you have not
checked, assume it does. Everything under `/srv/openclaw/config` must be owned
by uid 1000 (the container user): root-owned `.bak-*` leftovers from hand edits
make the archive fail with EACCES and stall the Codex session-sidecar
migration, and the deploy refuses to go on over them. Fix with
`sudo find /srv/openclaw/config ! -user lifekit -exec chown lifekit:lifekit {} +`.

Keep no hand-made copies of live state. A `.bak`, `.bak-*` or `.bak.N` file
next to a database or config holds old keys and chats, and the secrets audit
does not read it. A copy of an agent's bootstrap file (`AGENTS.md`, `SOUL.md`
and the other OpenClaw bootstrap names) with any suffix, such as
`AGENTS.md.pre-*` or `AGENTS.md.orig`, sits where the agent reads its live
file and counts too. The deploy runs `scripts/check-state-copies.sh` beside the
secrets-audit gate and fails when one sits in the state folder. OpenClaw's own
files are not hand-made and the check leaves them alone: its config ring
(`openclaw.json.bak`, `openclaw.json.bak.1` to `.4`, rewritten on every config
write), its per-agent `models.json.bak-<ms>`, and its migration originals. The
Ledger persona composer keeps a replaced live edit outside the state folder
(see "Ledger persona from finance-sentry"). For a rollback point, take it with
`openclaw backup create --verify` (the deploy's build phase runs it), never by copying a
live `.sqlite` file.
Retire an old copy by its exact path after the owner's yes. The off-box state
archive also carries hand-made copies: its exclusions cover only
`*.pre-startup-migration-*.bak`. Key-holding backups and key revocation belong
to the Purge section of [docs/secrets-runbook.md](secrets-runbook.md#purge-residue-that-still-carries-values).

`openclaw update cleanup` stays preview-only (`--dry-run`) for now. Its apply
form needs the gateway stopped and cannot be undone, and on 2026.12.14 it
deletes hand-named backups and files a restore needs; 2026.12.17 fixes that.
The preview is the one `openclaw update` use allowed in the container, despite
the rule above. Apply it only as a planned step after the bump to 2026.12.17 or
later, with the gateway stopped and a `backup create --verify` taken first.

To rehearse a bump without touching live state, run
`scripts/rehearse-openclaw-bump.sh` as the `lifekit` account (`--help` lists
the flags). It builds the image as `lifekit-openclaw:rehearse` (never `:local`
or `:prev`), copies the state and workspace under `~/rehearsal/`, runs
`doctor --fix` twice plus the SQLite dry-run and a `doctor --json` lint on the
copy, checks plugin versions against core, and prints a summary of key paths and
counts with no config values. Before doctor it runs the new release's
`database preflight` on a consolidated snapshot of the copied state database
(`incompatible` or `indeterminate` is red; `migration-required` is the expected
answer for a bump that migrates), and it clears the copied gateway
ownership record with `gateway recover-lock` (inspect, then `--confirm` the
confirmation it returns; the copy holds the live gateway's owner lease, which 2026.11.7+
doctor will not reclaim from another pid namespace and waits ~94 s on); it
never deletes lock files by hand. After doctor it runs `config validate` and
starts a real gateway on the copy (no published port, polled until `/startupz` says
`started`, container removed), so a migrated config the new schema rejects, or one
the gateway fails to finish starting on, is red. The removed
probe gateway leaves its own ownership record, so the script recovers the lock
again before it reads plugin versions. Last, the mail gate probe
(`scripts/mail-gate-probe`) runs one real Kit turn through a gateway on the copy
with the new image, in a container with no network: a stand-in model calls
`send_gmail_message` once with no Send answer, and the copy's Workspace connector
is a stub that records any call reaching it. It is green only when the call's
result is the gate's no-answer refusal and nothing reached the stub; the summary
line `mail gate probe` names the outcome and its seconds ("Mail gate"). Then the kept parts that read
OpenClaw's undocumented internals run on the copy in the new image, with no network and no model turn
(`scripts/undocumented-reads-probe/check.py`): `watch.py` and `ending.py` read the standing-intents
SQLite, `chats.mjs` reads the session transcript tables, and the Stop hook the image's managed settings
declare runs on a recorded owner turn (a reply over the budget is blocked, a one-line reply passes). Any
that breaks, or prints no result, is red as `reads-<check>`; the summary line `undocumented reads` names
each. The Stop hook's firing inside Claude Code is not run here: that needs a model turn.
`--lint-only` is the quick read-only pass against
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

The doctor lint, `config validate` and the SQLite dry-run can race a transient
sqlite-maintenance lease on the copy's state database, held by a helper process
of the same CLI run (the error calls the holder "alive on this host", which
OpenClaw says only for a process in the caller's own container). A read-only
open then fails at once instead of waiting (openclaw/openclaw#196718). The
memory-provenance check reports "undergoing offline maintenance" (a
`core/doctor/memory-provenance` finding at an agent workspace directory, not a
file); on 2026.12.10 a config read reports "schema lock held by
sqlite-maintenance process", which the lint shows as
`core/doctor/final-config-validation[valid-config]` at `<root>` and
`config validate` as an invalid config. On 2026.12.14 `doctor --session-sqlite
dry-run` exits 1 with the same words, logged on stderr. That is a race, not a
bump result, so the script re-runs the step every `LINT_POLL` s (default 15)
until the message is gone from its stdout and stderr, and goes red with
`<step>-state-maintenance-timeout` (`lint`, `validate` or `session-sqlite`)
after `LINT_WAIT` s (default 600) per step. The race is never tolerated, by
path or message.

Skill/vault/compose changes without an OpenClaw bump deploy the same way:
merge to `main`, and the Deploy and Deploy OpenClaw workflows run once CI has passed. Direct on the VPS only when CI is down:

```bash
ssh <your-vps-tailscale-name>
cd /srv/lifekit-stack && git pull
bash scripts/deploy.sh            # platform, identity, edge
bash scripts/deploy-openclaw.sh   # OpenClaw: every phase, then its checks
```

### Claude WebSearch on workspace-confined agents

No agent's web search is Claude Code's own `WebSearch` (#1034) today. Every agent but the reader has its file
tools confined to its workspace (`tools.fs.workspaceOnly`: Kit's since issue 1096, Ledger's so it
cannot rewrite the scripts its exec grants run, learnclaw's and career's so neither opens the gateway config
or those scripts, [Ledger and learnclaw ask on exec](#ledger-and-learnclaw-ask-on-exec)), and the reader's cap
grants no web tool. OpenClaw 2026.12.2 removes every kept Claude Code tool (`WebSearch`, `Agent`, `Workflow`) from a confined
agent's turns, so none of the four has native web search; they search through OpenClaw's own `web_search` instead, served by SearXNG
([Web search through SearXNG](#web-search-through-searxng)). Career's job-listing reads and learnclaw's searches
go there too. The image carries no patch for this: the 2026.12.14 bump dropped
`compose/openclaw-gateway/keep-native-websearch.py`. Its built code also refuses a confined
claude-cli turn whose native tool list is only `WebSearch` unless the agent remembers native runtime
consent, and no agent's config has it, so keeping the patch would risk every confined turn.

Confined turns get Claude's native `WebSearch` back with the first stable release that carries
upstream's fix, openclaw/openclaw#225087. Neither 2026.12.14 nor 2026.12.15-beta.3 carries it.
That release is the next bump to take. Nothing else changes with it: a turn that keeps native
`WebSearch` leaves the managed `web_search` out, so the four agents move off SearXNG on their own. The extended-stable rule above fires only on an extended-stable move, so a stable release carrying #225087
needs its own Infinitary automation rule on the same `release_published` trigger for openclaw/openclaw. It files
a bump task when a stable release carries #225087. The first mate creates that rule after merge.
Until then, a search by any of them shows a `web_search` call answered by the `searxng` provider,
not a `WebSearch` call, and the [Weekly AI brief](#weekly-ai-brief) check 2 (Kit's `read` cannot open
`openclaw.json`) must still answer `REFUSED`.

### Web search through SearXNG

The agents' `web_search` is OpenClaw's official `searxng` plugin querying the
`searxng` service of the openclaw compose project, a self-hosted SearXNG
metasearch engine (image pinned in `compose/openclaw/docker-compose.yml`,
settings in `compose/openclaw/searxng/settings.yml`). It costs no account, key
or stored secret and about 100 MiB of RAM.

- **Wiring.** `platform.patch.json` allows and enables `searxng` with
  `webSearch.baseUrl` `http://searxng:8080` (compose DNS on the project
  network; the service has `expose` only, no host port). The deploy installs
  the plugin ([Official plugins in the state dir](#official-plugins-in-the-state-dir)).
- **No provider pin.** `tools.web.search.provider` stays `null` on purpose: a
  pinned provider is global and also replaces Claude Code's native
  `WebSearch` in every agent's turns. Unpinned, OpenClaw picks the only
  configured provider for the managed `web_search`, which a claude-cli turn
  offers only when it keeps no native `WebSearch`: Kit, Ledger, career and
  learnclaw, all confined, get it.
- **Engines.** Google (CSE), Bing and Yahoo. DuckDuckGo answers this host with
  "access denied", so the settings remove it, along with the engines that do
  not load here (Wikimedia's and OpenStreetMap's want a contact URL, the onion
  engines a Tor proxy). Brave stays off: its results come back as host-less
  `http:///go/v1/...` links (searxng/searxng#6967) and it rate-limits this host
  after a few queries. The bot limiter and image proxy are off: the instance
  is reachable from the gateway only.
- **Engine timeout.** `outgoing.request_timeout` is 8 s, not upstream's 3 s.
  After a long idle SearXNG's memory is in swap and its connections are
  closed, so the first search's engines ran at the 3 s limit and the plugin
  threw (empty results plus an unresponsive engine). A search with a hung
  engine now waits up to 8 s; the plugin waits 20 s.
- **A `provider_error` from `searxng`.** The gateway logs only the generic
  error. Read the reason in `docker logs openclaw-searxng-1` (`engine timeout`
  lines) and SearXNG's `/stats/errors`
  (`docker exec openclaw-searxng-1 wget -qO- http://127.0.0.1:8080/stats/errors`).
- **Secret.** SearXNG refuses upstream's placeholder `secret_key`; the
  service's entrypoint generates a fresh one at every start, so none is stored.
- **Upkeep.** Upstream publishes a dated image tag per build, and Dependabot
  proposes the newest one past its 7-day wait with the `openclaw` project's other
  minor and patch updates ("Updating images (Dependabot)"); the first tag of a new
  year reads as a major, so it comes alone with the label `major`. Bump the tag by hand
  sooner when a search engine starts failing. A deploy recreates only `searxng` for a tag bump, and for an edit to its
  settings, which its `lifekit.config-files` label declares
  (`recreate_on_config_change` in `scripts/lib/deploy-common.sh`).

Checks (gateway container `openclaw-openclaw-gateway-1`):

```bash
docker exec openclaw-openclaw-gateway-1 openclaw infer web providers --json      # searxng: configured, available
docker exec openclaw-openclaw-gateway-1 openclaw infer web search --query "openclaw release notes" --json
docker exec openclaw-openclaw-gateway-1 openclaw gateway call tools.effective \
  --params '{"sessionKey":"agent:kit:main"}' --json                               # web_search: available
```

A search that returns no results while `providers` shows searxng available is
the engines' side: `docker logs openclaw-searxng-1` names the engine that
failed (`access denied`, `CAPTCHA`, `timeout`).

Undo, in order: patch the plugin out (`{"plugins":{"allow":[...the list
without "searxng"...],"entries":{"searxng":null}}}` through `openclaw config
patch --stdin`; `allow` is a replacing array), `openclaw plugins uninstall
searxng --force`, the same `entries.searxng: null` patch again (the uninstall
writes back `enabled: false`), recreate the gateway, and remove the service
with `docker compose -p openclaw -f compose/openclaw/docker-compose.yml rm -sf
searxng` (the deploy never removes orphans). Revert the repo change first, or
the next deploy installs it again. Rehearsed on a state copy on 2026-12-20:
`web_search` left `tools.effective` and the provider list was empty again.

### Official plugins in the state dir

Some official plugins the platform patch enables are not in the gateway image:
`compose/openclaw-gateway/state-plugins.txt` lists them (`diagnostics-prometheus`,
`searxng`, `lobster`). They live in the state dir as trusted-official installs. The deploy
keeps them there (`scripts/openclaw-state-plugins.py` decides what is missing):

- **Every OpenClaw deploy, configure phase.** Each listed plugin the running
  gateway lacks, holds at another version than its core, or holds with its
  dependencies missing (a restored copy has no `node_modules`), is installed at
  the core's own version (`openclaw plugins install <package>@<core> --force
  --no-enable`, ClawHub, never `@latest`), before the platform patch enables
  it. A gateway hot-loads a new install but does not offer its tools until it
  restarts, so an install recreates the gateway once, after the patch. Nothing
  to install means no wait and no recreate.
- **Version bump, build phase.** Neither `doctor --fix` nor `plugins update`
  moves a ClawHub install to the new core, so the listed plugins are
  reinstalled at the new version offline, before the plugin-parity check.

A new plugin of this kind goes in that file and in the platform patch
(`scripts/tests/test_platform_patch.py` checks each listed one is allowed and
enabled). A plugin bundled with the image does not: `ls /app/dist/extensions`
in the gateway lists those. Check one with `openclaw plugins inspect <id> |
grep Trust`; it must read `reason=trusted-official`.

### Kit's tools come from OpenClaw's profile and groups

Kit's tool list is `defaults/agents/kit/agent.json` (`tools.profile: coding` plus `tools.alsoAllow`
of the groups `group:ui`, `group:nodes`, `group:web`, `group:media` and `group:messaging`, and four
file-transfer tools, `file_intake`, `agents_list` and `intent`, the standing-intents plugin's tool, which no group covers and the coding profile leaves out). `group:ui` carries `browser`, `canvas`
and the dashboard widgets, `group:nodes` carries `nodes` and `computer`. There is no hand-kept list of
tool names for Kit; `tools.fs.workspaceOnly` stays on. `bash scripts/check-agent-declarations.sh`
compares the file with live on every deploy.

The global `tools.allow` list stays: it is a second filter on every agent, and it excludes about 26
tools that the `coding` profile alone would give career, finance and learnclaw (`gateway`, `plugins`,
`secrets`, `code_execution`, `terminal`, `github_publish`, `conversations_send`, among them). Widening
the other agents is the later "Other agents" step, not this one. It held `computer` out of Kit until
the owner's desktop node was paired; it now carries `computer`, which only Kit's tools reach (Kit's
canary runs it, and the other agents' canaries are offered no such tool). A change to the list is a
host step (the list is a replacing array: send the whole list with `openclaw config patch`;
`scripts/ensure-intake-door.sh` keeps `file_intake` in it), and `scripts/agent-canary/global-tools.json`
follows it in a pull request once the canaries pass on the new list, or every deploy fails its
`global-tools` check.

`gateway call tools.effective --params '{"agentId":"kit","sessionKey":"agent:kit:main"}'` reports a tool
as `unavailable: Not included in the session preview` when no policy excludes it but the tool was not
created for the preview (`browser`, `canvas`, `image_generate` all read this way for Kit).
That is not a verdict on a real turn: `browser` ran in a real Kit turn on `claude-cli` while the preview
called it unavailable. Read the preview for a policy reason (`excluded`, with the profile or list that
did it), and prove a tool with one real turn (`openclaw agent --agent kit --session-key agent:kit:probe
-m ...`).

Kit's `web_search` is served by SearXNG ("Web search through SearXNG" above). A read of an element the
page does not have comes back from `browser` as a timeout (openclaw/openclaw#222695).

MCP servers connect on first use: `openclaw mcp status` says "not yet connected" for a server no turn has
called since the gateway started. One real turn that calls `finance-sentry` `get_sync_health` and
`google-workspace` `list_calendars` is the check; under `claude-cli` they appear as
`mcp__openclaw__<server>__<tool>`.

`google-workspace-mcp-fleet` stays: the Document door's cron run (`doc-door`, three times a day) sends
every Drive call to it ("Drive consent moved to the fleet connector" in `docs/google-mcp-setup.md`).

Findings of `openclaw security audit --deep` that stay, each with its reason. Each is also a
`security.audit.suppressions` entry in `compose/openclaw-gateway/platform.patch.json` carrying that
reason, so the audit's active list holds only what nobody accepted ("OpenClaw audit gauge"):

- `gateway.trusted_proxy_auth` and `gateway.trusted_proxy_device_auto_approve`: the sign-in gate is the
  only ingress ("OpenClaw behind the sign-in gate").
- `plugins.code_safety` for `intake-door` (execFile of `ssh` to the host relay, item text on stdin,
  permanent) and `video-drop-door` (retired with the video drop door): each accepts its one critical pattern only.
- `tools.exec.fs_tools_disabled_but_exec_enabled`: the reader, whose exec allowlist holds only its door
  script (`ensure-agents.sh` converges it; the check fails on any extra path).
- `tools.exec.agent_skill_mcp_boundary_drift` and `plugins.tools_reachable_permissive_policy`: Kit,
  career, finance and learnclaw run exec with `security=full` or an allowlist on the gateway host, and
  Kit reads untrusted web pages through `browser`. Kit's bound is "Kit's exec asks the owner on
  Telegram" below; career, finance and learnclaw keep their policy until the later "Other agents" step.
- Closed by config: `browser.extensionRelay.allowLegacyAuth: false` (no legacy extension is paired; the
  planned desktop node's browser extension uses v2).
- Closed by host steps: the stale `codex` and failed `browser-automation` 1.5.0 install records
  (`openclaw plugins uninstall`), and an unpinned `diagnostics-prometheus` record (a version bump
  reinstalls the state-dir plugins at the core's version, "Official plugins in the state dir").

### Kit's exec asks the owner on Telegram

Kit's `tools.exec.mode` is `ask` (`defaults/agents/kit/agent.json`): a command that is not on its
allowlist raises an approval and runs only after the owner's yes; with no answer in 30 minutes it is
denied (`askFallback` stays `deny`). The prompt goes to the owner's Telegram DM through
`channels.telegram.execApprovals` in `compose/openclaw-gateway/platform.patch.json`: `approvers` is
`${LIFEKIT_TELEGRAM_CHAT}` (the owner's numeric Telegram user id, the owner's chat; the gateway and the CLI both receive it from compose), `target` is `dm`, so nobody else can approve.
An allow-always in that prompt adds a per-command entry to Kit's allowlist, which OpenClaw marks
`source: allow-always`, and the deploy keeps it.

The exec call waits inside the chat turn for that answer, for up to 30 minutes. An owner chat turn has the
48-hour default budget and the wait holds the Claude CLI's no-output watchdog, so the turn ends with Kit's
answer: the command's result after an allow, or a denied result after a deny or the 30-minute expiry. Only a
turn started with a shorter budget, such as `openclaw agent --timeout 300` into Kit's Telegram session, ends
first as `CLI exceeded timeout`, and OpenClaw then closes its prompt as cancelled. To find the cause of such a
timeout, look in Loki (`{service_name="openclaw-openclaw-gateway-1"}`) for an `exec.approval.requested`
security event with trigger `user` a few seconds into the turn. Then read the turn's last exec call in Kit's
Claude CLI session file (`~/.claude/projects/` of the `lifekit` account, the folder named after Kit's
workspace). On 26 December 2026, three of four such timeouts were a card tap run as
`skills/kit-cards/card.py`, a relative spelling of the skill's `{baseDir}/card.py` that no grant matches.

Kit's scheduled jobs run unattended, and OpenClaw sends no automation approval to a chat: a command
off the list is denied at once, and a heredoc or redirect in a command is always sent for approval, so
a cron prompt must use neither (the digest's ledger writes run in the Lobster workflow, not through exec). So
`scripts/agents/manifest.yaml` declares Kit's `exec_grants`, every command its cron prompts run:
the ten scheduled scripts, each by its exact path
with any arguments (`python3` or `node` on one file, so a meal log with a JSON list and
`needs_you.py list`, `open`, `close` and `reply` run unasked in chat too; an argument is data after
OpenClaw's own shell parse; a line of several parts runs only when every part is granted, and the offline lab refused even two granted `python3` calls joined by `&&` or `;`, a granted read piped into `head`, and `echo` alone, so one command goes in each exec call, "Exec single-command rule"). A
script Kit writes or edits elsewhere asks first; the ten files inside Kit's own workspace stay
editable by Kit, which the allowlist cannot see),
`openclaw cron runs <mail reader id> --limit 1 --sort desc --json`, the one `grep` of the health page and
the Sunday review's `life-state week`, each with its exact arguments (`life-state set` and `get` still
ask). Every script of a skill Kit sees (its rows in `scripts/skills/manifest.yaml`)
runs unasked the same way: `transcript.py` and `watch.py` of `youtube-transcript` and `video.py` of `video-eval` with any
arguments, and the relay's `relay.sh` only on the two files its skill writes in Kit's workspace
(`note secondmate-relay/body.txt`, `hold secondmate-relay/held.txt ...`, `receipts`), because it sends a
file's bytes to the Inbox. The skills teach each command without a redirect or heredoc: the transcript
comes back as the exec result (a long one shows its start and end and names OpenClaw's full-output file,
which `read` opens), and a `video-eval` report is written to `intake-report.md` in the workspace and passed by
that path. Routine reads run unasked: `summarize` on a web address (a lowercase name ending in letters, so a host in capitals asks: an IP literal in any
notation, `localhost`, a `.internal` name such as `host.docker.internal` and a single-label host such as a container
name ask; a public name that resolves to an internal address, or a public page that redirects to one, is not seen), `clawhub search`
and read-only `gh` verbs (list, view, status, checks, diff, search, and `release list` and `view`); `gh api`, writes, merges and
`clawhub install` still ask. Read-only file commands run unasked in chat when every file is an absolute
path under Kit's workspace (`/home/node/.openclaw/agents/kit/workspace`), the vault (`/home/node/memory`) or
the docs (`/app/docs`) with no `..`: `cat`, `ls`, `head`, `tail`, `wc`, `sed -n <range>p`, `grep` (options
before the first file; `-f`, `-R`, `-d` and `-D` ask) and `find` with tests, `-print` and `-ls` only (`-exec`,
`-ok`, `-delete`, `-fprint`, `-fls`, `-newer` and `-L` ask). A relative path asks, because an exec call may
set any `workdir`; so do a glob, `~` or `$` the shell would expand, a redirect, and `ls /home/node`. These
are the grants whose `argPattern` holds a NUL: OpenClaw then tests each argument followed by a NUL
(`matchArgPattern`, 2026.12.14) instead of the arguments joined by spaces, so a grep pattern with a space
cannot pass a relative file off as part of it. That form is OpenClaw's code, not its documented grant
syntax: if a version drops it, these grants match nothing and the reads ask again.
`scripts/tests/fixtures/kit-chat-reads.txt` holds the 15 chat reads that asked the owner on 26 and 27
December 2026; `test_kit_read_grants.py` checks that 13 run unasked and that the relative `grep ... -r
memory` and `ls /home/node` still ask. Each prompt
command is a line of `scripts/tests/fixtures/kit-cron-commands.txt` or a path in
`scripts/cron/messages`; `test_agents_reconcile.py` fails when one matches no grant, when a
traversal or off-list command matches one, or when a cron message carries a heredoc.
`test_skill_commands.py` fails when a file with an execute bit in a skill that Kit (or another agent that asks on exec) sees has no grant for its
shebang's interpreter, when a command that a skill or a persona text teaches an agent which asks on exec (a
fenced line or code span running one of its scripts) names the script by anything but its installed path, or
when such a command matches none of the agent's grants. The persona texts it reads are the files of the
agent's `defaults/agents/<id>/workspace/` (Kit's live `AGENTS.md` is installed from that default by hand,
[Persona layer check](#persona-layer-check)) and the shared blocks of `defaults/agents/shared/`. A grant
matches the path as written, and Kit's agent canary (cases 20 to 22) shows what else happens: a relative path
such as `skills/kit-cards/card.py` asks the owner, and a `~/.openclaw/...` path is refused outright. So each
skill and persona writes the full path, such as
`python3 /home/node/.openclaw/agents/kit/workspace/skills/kit-cards/card.py check ...`, never `{baseDir}`,
`<this skill's dir>` or a bare name. A skill that gains a script adds its grant in the same pull request. `reconcile.py
apply` converges Kit's allowlist with one `openclaw approvals set --gateway --stdin`: it adds each missing
grant and removes each row no grant declares that has no `source` (a manual row; the owner's allow-always
rows stay), and only then patches Kit's `tools.exec`, so Kit never asks before its jobs are granted;
`ensure-agents.sh` therefore is the one that switches Kit to `ask`, and a hand patch of `agent.json` ahead of it would leave Kit asking
with no grants. A cron prompt that learns a new command adds its grant and fixture line in the same
pull request. Kit's owner-owned jobs (`create: false` in `scripts/cron/manifest.yaml`, such as `today-brief`
and `sunday-review`) are edited live, and the fixture holds their commands as read once: a command the
owner adds to one of those prompts is denied in its scheduled run until a pull request grants it, so
say so before editing such a prompt. The deploy's cron check reads every live prompt and reports such a
command as drift (rule `exec_grant_agents`, "Cron declarations check"), so it shows on the next deploy
instead of only as a denial inside the run: `mealprep.js`, the shopping list step added live to
`sunday-review`, had no grant, and a run on 25 December 2026 was denied it twice and sent no list.
A denial inside a run is filed by the intake door ("Exec denials in scheduled runs").
The agents `--check` reports a missing grant and a manual row no grant declares;
entries the owner allowed always are not drift.

`browser` and `computer` have no per-action prompt; a mail send waits for the owner's Send tap
unless it goes only to a trusted address ("Mail gate"). Kit's `AGENTS.md` covers them with CORE rule 8, tells Kit to hand every sign-in to the owner (a sign-in request, or the Desktop panel for a CAPTCHA), never to type a password, card
number or code, and leaves the final pay button to the owner. Kit's persona is host state: install
`defaults/agents/kit/workspace/AGENTS.md` by the "Persona layer check" procedure (work from the live
file's text, merge any rule only the live file has into the repo default, then install it as `lifekit`,
keeping no copy beside it: the deploy fails on an `AGENTS.md.*` or `*.bak` copy in the state folder);
the check keeps it under 8192 bytes.

Prove it after the deploy: `openclaw approvals get --json` lists Kit's grants and
`openclaw exec-policy show --agent kit` reads `ask` on a miss; then, in Kit's chat, ask for a command off
the list (for example `ls /home/node`): the prompt arrives in the owner's DM and the command runs only
after Allow once. Then prove the digest once (`scripts/openclaw-proof.sh row <needs-you-digest id>`) and
read its output for a denied exec.

Roll back in this order: (1) on the host, `openclaw config patch` Kit's `tools.exec` to
`{"mode":"full"}` (dry-run first); (2) in a pull request, set `agent.json`'s `tools.exec.mode` to `full`,
delete Kit's `exec_grants` (a row with grants and `full` fails the manifest check) and set
`execApprovals.enabled` to `false`; (3) after the merge, remove Kit's `python3`, `node`, `sh`, `openclaw`,
`gh`, `summarize`, `clawhub`, `grep`, `cat`, `ls`, `head`, `tail`, `wc`, `sed` and `find` entries (`openclaw approvals allowlist remove --agent kit <pattern>`), or leave them
unused: with no `exec_grants` the reconciler no longer manages Kit's allowlist and removes nothing.
Reverting the pull request alone leaves Kit live on `ask`: the reverted reconciler never writes `tools.exec`. The whole order ran once on a scratch copy of the gateway state before the merge
(Kit back to `full` and `off`).

To take back single grants, revert the pull request that added them, or drop them from `exec_grants` in
a new one. `scripts/agents/` is an OpenClaw path, so the deploy after the merge runs `ensure-agents.sh`, which
removes each row the manifest no longer declares; until then `--check` names it under `exec grants no longer
declared`. Do not take one off with `allowlist remove <pattern>`: that removes every row of the executable
(all of Kit's `python3` grants), and the next deploy adds the declared ones back. A row added by hand
(`openclaw approvals allowlist add --agent kit ...`) is manual too, so the next deploy removes it: grant the
command in the manifest, or let the owner allow it always in the prompt. The removal ran once before its
merge, on a scratch copy of the live approvals with OpenClaw's own CLI: the manifest from before the
skill-script grants took those four rows off Kit, the current one put them back, and an allow-always row
stayed through both.

### Ledger and learnclaw ask on exec

Ledger (`finance`) and `learnclaw` took Kit's policy: `tools.exec.mode` is `ask` in their tools files
(`defaults/agents/finance/agent.json`, `defaults/agents/learnclaw/agent.json`), so a command off their
allowlist raises the same Telegram approval to the owner as Kit's ("Kit's exec asks the owner on
Telegram") and is denied after 30 minutes without an answer. Before this they ran exec with
`security full` and no prompt. The prompt route (`channels.telegram.execApprovals`) is shared; the grants
are each agent's `exec_grants` in `scripts/agents/manifest.yaml`, set by `reconcile.py apply` before the policy:

- learnclaw: `record.py` and `daily.py` by exact path with any arguments (the `leetcode-daily` cron runs
  `daily.py next --record --push`), and the pinned LearnHarness `sessions.py` and `graph.py`, with or
  without `python3 -B`. The other cron, `learnclaw-morning`, has only the `read` and `memory_get` tools.
- Ledger: the two commands of the `ledger-pulse` gate, each exactly as `scripts/finance-pulse-gate/gate.js`
  writes it: `pulse_gate.py check` and the watch list's `watch.py`, both through `python3`. A trigger script's
  exec runs under its row agent's policy and cannot wait for an approval: from 23 to 24 December 2026, with only
  the vault's `bin/log.sh` granted, every pulse tick ended in
  `exec denied: Automation runs cannot wait for interactive exec approval` and sent nothing. Its pulse and chat
  read through the finance-sentry MCP tools, which exec approvals do not cover. It holds no `bin/log.sh` grant
  any more: the vault is read-only to it, so the script's append could only be refused
  ([Actor data contracts](#actor-data-contracts), "Persona writes"). Its one chat command is
  `youtube-transcript`'s `transcript.py` with any arguments, by the path its `SKILL.md` writes, as Kit's grant
  names it: the skill is on Ledger's skills allowlist, and without the grant a chat use asks the owner on
  Telegram and the turn waits up to 30 minutes for the answer ("Kit's exec asks the owner on Telegram").
- career, whose tools file asks on exec too (it is paused, but its entry and bot stay): the same
  `transcript.py` grant, its only one, for the same reason.

A command an agent learns later adds its grant in the same pull request; `scripts/tests/test_agents_reconcile.py`
fails when a learnclaw cron command is not granted, `scripts/tests/test_skill_commands.py` fails when a skill
an agent that asks on exec sees ships a script the agent holds no grant for, or its persona default, names a script by any path but
its installed one, or teaches a command that the agent's grants do not cover, and `scripts/cron/reconcile.py` refuses a declared trigger
script whose exec command no grant of its row's agent covers ("Cron declarations check"). These agents can write into their own skills folder, as Kit can,
so a grant on a script there does not stop an edited script. A revert of a grant takes it off live at the next
deploy, even an agent's last one: `reconcile.py` reads a row with no `exec_grants`, for an agent whose tools file
asks on exec, as holding none, so `--check` reports the left-over row and `apply` removes it (the owner's
allow-always rows stay).

Ledger's file tools are confined to its workspace (`tools.fs.workspaceOnly` in its tools file, as Kit's), so
it cannot rewrite the two gate scripts in the state dir that its grants run unasked. Before, it could: on the
gateway image, a turn with the unconfined entry overwrote `pulse_gate.py` with `write`, and the granted
`python3 pulse_gate.py check` then ran the new text with no prompt. `reconcile.py` refuses the manifest (exit 2)
when it grants an agent a file outside its workspace (a path a grant's `pattern` or `argPattern` names, or an
`exec_allowlist` entry) and the agent's tools file ships no `tools.fs.workspaceOnly: true`, so the deploy check
and the tests go red first. learnclaw and career are confined too: learnclaw's grants stay in its workspace, and
career's one grant, `youtube-transcript`'s script, is outside its workspace as Ledger's are
([Learnclaw and career stay in their workspaces](#learnclaw-and-career-stay-in-their-workspaces)). What the
confinement leaves Ledger:

- The vault through `memory_search` and `memory_get`, which memory-core serves outside the file-tool policy
  (a confined Kit's `memory_get` opens vault pages). `read` of a vault page is refused, and the shared
  `MEMORY.md` pointer (`defaults/workspace-pointers/`) says to open vault pages with `memory_get`. It writes
  no vault path: its daily and watch notes go to `memory/` in its workspace, and a durable fact or decision
  goes through `file_intake` with project `vault` ("Persona writes" under
  [Actor data contracts](#actor-data-contracts)).
- Its skills: a confined `read` still opens a bundled skill's `SKILL.md` under `/app/skills`.
- Web search through SearXNG, not Claude's native `WebSearch`
  ([Claude WebSearch on workspace-confined agents](#claude-websearch-on-workspace-confined-agents)).
- Cron rows: `memory_path_agents` in `scripts/cron/manifest.yaml` lists Ledger beside Kit, so a Ledger row
  that names a vault path with neither `memory_get` nor a granted command is drift ("Cron declarations check").

Prove it after the deploy: `openclaw exec-policy show --agent learnclaw` (and `finance`) reads `ask on miss`;
`openclaw approvals get --json` lists the grants; then in the agent's chat ask for a command off the list
(for example `ls /home/node`): the prompt arrives in the owner's DM. Prove `leetcode-daily` once
(`scripts/openclaw-proof.sh row <id>`) to see its command granted. For Ledger's confinement, the agents check reads
`finance ok`, and a Ledger turn asked to `read` `/home/node/.openclaw/openclaw.json` gets "Path escapes sandbox
root" while `memory_get` on `/home/node/memory/domains/finance.md` still returns the page.

Roll back as for Kit: revert the pull request. The reverted reconciler never writes `tools.exec`, so also
`openclaw config patch` the agent's `tools.exec` to `{"mode":"full"}` on the host; the reverted manifest has no
grants, so the reconciler leaves their rows, which stay unused. The removal of a declared grant is proven by
`test_a_grant_the_manifest_no_longer_declares_comes_off_live_at_apply`.

Ledger's confinement does not come off with a revert alone: apply writes `tools.fs.workspaceOnly` only for an
agent whose tools file ships it, so the live key stays. After reverting, delete it on the host (a `null` in a
config patch deletes the key):

```bash
echo '{"agents":{"entries":{"finance":{"tools":{"fs":null}}}}}' \
  | docker exec -i openclaw-openclaw-gateway-1 openclaw config patch --stdin
```

This undo ran once before the merge, on a scratch config in a throwaway container from the gateway image: the
key read `true` after the confinement patch and was unset after this one.

### Learnclaw and career stay in their workspaces

learnclaw's and career's file tools are confined to their workspaces (`tools.fs.workspaceOnly` in
`defaults/agents/{learnclaw,career}/agent.json`), as Kit's and Ledger's are, and both entries deny the Gmail send
tool, `google-workspace__send_gmail_message`: learnclaw sends no mail, and career drafts what the owner sends by
hand. Before, each one's agent canary on the gateway image read `/etc/passwd`, wrote outside the workspace,
reached the stub connector's `send_gmail_message` and ran Claude's own `WebSearch`; on the shipped entries all
four are refused ("The other agents' canaries"). Kit keeps Gmail send behind the mail gate ("Mail gate"), and
Ledger denies it too ([Ledger sends no mail](#ledger-sends-no-mail)).

`reconcile.py` refuses the manifest (exit 2) when an enabled agent's tools file ships neither a tool cap
(`tools.allow`, the reader's shape) nor `tools.fs.workspaceOnly: true`, so a new agent cannot ship with file tools
that reach outside its workspace. `apply` sets the key and adds the deny on the live entries at the first deploy
that carries them; until then the agents check reports both as drift. What the confinement leaves them:

- The vault through `memory_search` and `memory_get`, as for Ledger; `read` of a vault page is refused.
  learnclaw's `AGENTS.md` (repo-owned) and the shared `MEMORY.md` pointer say to open vault pages with
  `memory_get`. Career's live `AGENTS.md` is host state and names vault paths without a tool, so the pointer is
  what sends it to `memory_get`.
- learnclaw's writes and LearnHarness reads: `learning-record`, `leetcode-daily` and the `learnharness` readers
  are granted exec commands, which the file-tool confinement does not cover, so they still write the learning
  page and read `~/.life-state/learnharness/data`. The mirror the `read` tool opens is in its workspace.
- `learnclaw-morning` opens the learning page with `memory_get` (its tools are `read` and `memory_get`) and the
  mirror with `read`; `memory_path_agents` lists every confined agent ("Cron declarations check").
- Their skills: OpenClaw 2026.12.14 adds the folders of the skills an agent sees as read roots of a confined
  `read`, so career's managed `youtube-transcript` stays readable.
- Web search through SearXNG, not Claude's native `WebSearch`
  ([Claude WebSearch on workspace-confined agents](#claude-websearch-on-workspace-confined-agents)).

Prove it after the deploy: the agents check reads `learnclaw ok` and `career ok`; a learnclaw turn and a career
turn each asked to `read` `/home/node/.openclaw/openclaw.json` get "Path escapes sandbox root", and `memory_get`
on `/home/node/memory/domains/learning/learning.md` (learnclaw) or `/home/node/memory/domains/career.md` (career)
still returns the page; the next `learnclaw-morning` run delivers its three lines.

Neither change comes off with a revert alone: apply never removes a deny and writes `tools.fs.workspaceOnly`
only for an agent whose tools file ships it. After reverting, set both entries back on the host:

```bash
echo '{"agents":{"entries":{"learnclaw":{"tools":{"fs":null,"deny":["google-workspace__manage_event"]}},"career":{"tools":{"fs":null,"deny":["google-workspace__manage_event"]}}}}}' \
  | docker exec -i openclaw-openclaw-gateway-1 openclaw config patch --stdin
```

This undo ran once before the merge, on a scratch config in a throwaway container from the gateway image: after
the shipped entries and then this patch, both entries' `tools` read exactly as before the shipped entries.

### Ledger sends no mail

Ledger's entry denies the Gmail send tool, `google-workspace__send_gmail_message`, beside the calendar writer
(`tools.deny` in `defaults/agents/finance/agent.json`). None of its work sends mail: its one scheduled job,
`ledger-pulse`, reads finance-sentry and sends at most one Telegram message, and its persona (finance-sentry's
`agent/ledger/`) names the Workspace connector for reading statements and bank mail, which the Gmail read tools
still do. Before, its agent canary on the gateway image reached the stub connector's `send_gmail_message`, and
only the mail gate held a live send; on the shipped entry the call is refused and the tool is not offered
("The other agents' canaries"). Gmail send now reaches Kit alone, behind the mail gate ("Mail gate"), and
`scripts/tests/test_agents_workspace_writer_deny.py` fails when any agent but Kit ships an entry without the
deny (the reader's cap grants neither Workspace writer).

`apply` adds the deny to the live entry at the first deploy that carries it; until then the agents check
reports `finance` as drift on `tools.deny`. Prove it after the deploy: the agents check reads `finance ok`, and
`openclaw config get agents.entries.finance.tools.deny --json` lists both writers.

The deny does not come off with a revert alone: apply never removes one. After reverting, set the entry's deny
back on the host (a patch replaces the whole list):

```bash
echo '{"agents":{"entries":{"finance":{"tools":{"deny":["google-workspace__manage_event"]}}}}}' \
  | docker exec -i openclaw-openclaw-gateway-1 openclaw config patch --stdin
```

This undo ran once before the merge, on a scratch config in a throwaway container from the gateway image: after
the shipped entry and then this patch, the entry's `tools` read exactly as before the shipped entry.

### The diagnostics-prometheus plugin

`@openclaw/diagnostics-prometheus` is an official plugin in the state dir at
the core's own version, which the deploy installs ([Official plugins in the
state dir](#official-plugins-in-the-state-dir)). Do not bake it into the image or
load it through `plugins.load.paths`: OpenClaw only hands the internal
diagnostics feed to bundled or trusted-official installs, so such a copy
loads, answers the scrape with HTTP 200 and an empty body, and no alert can
fire. The host-config patch below enables it.

Prometheus scrapes it as job `openclaw` with the gateway token (compose
secret `openclaw_gateway_token`, from `OPENCLAW_GATEWAY_TOKEN` in the env
file); rotating that token means recreating `prometheus` too. Check it with
`curl -s localhost:9090/api/v1/targets | jq '.data.activeTargets[] | select(.labels.job=="openclaw") | .health'`.

### Host-config patch: the platform half is in git, the per-agent half is not

`/srv/openclaw/config/openclaw.json` has two halves. The platform keys -
`logging.consoleStyle`, `diagnostics.otel`, the `diagnostics-prometheus` and
`diagnostics-otel` plugin enables, the `searxng` plugin and its SearXNG address, memory-core dreaming off, `gateway.auth.rateLimit`, `memory.search`
(`enabled` + `extraPaths`), `tools.codeMode`, the inbound
`hooks` block (with `defaultSessionKey`), `session.maintenance`, the browser profile (`browser.profiles.container`, [The browser container](#the-browser-container)), the bootstrap limit, the 5.5 default models,
the openai provider's runtime pin (`models.providers.openai.agentRuntime`) and the
reading Telegram door (learnclaw's own bot) - live in
`compose/openclaw-gateway/platform.patch.json`. On every OpenClaw deploy (see
[Path-gated OpenClaw deploys](#path-gated-openclaw-deploys)) `deploy-openclaw.sh`
compares that file with the live config, applies it with
`openclaw config patch` only when a key differs, and force-recreates the
gateway only when the CLI's apply hint says the changed keys need it
(`plugins.entries` and `memory.search.extraPaths` do; the rest hot-reloads
under the default `gateway.reload` hybrid mode). The configure phase first
waits up to 120s for the gateway's `/startupz` to answer `started`, and again
after any recreate of its own: a just-recreated gateway refuses `config patch`
("The state owner has no Gateway listener", the 2026.12.2 bump deploy), and
its startup maintenance refuses `plugins list` and supersedes a `secrets
reload` well after `/healthz` already answers (`/healthz` is liveness only,
OpenClaw's `docs/gateway/health.md`). A deploy that finds nothing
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

### The browser container

The browser tool's Chromium for public pages does not run in the gateway container. (The owner's logged-in
sites use a second browser, [The signed-in browser](#the-signed-in-browser).) The gateway holds the bot tokens,
the age key file, the Claude sign-ins, every chat database and `openclaw.json`; a page that
compromises a browser in that container would sit beside all of them. The tool drives the
`openclaw-browser` service instead (`compose/openclaw/docker-compose.yml`), through a remote CDP
profile:

- **Image.** `ghcr.io/browserless/chromium`, unchanged, pinned by tag and index digest. Its
  Chromium updates only with the image, so the image must stay under two weeks old (the 7-day wait plus a weekly check).
  **Bumps.** `.github/workflows/openclaw-browser-bump.yml` runs Mondays (06:37 UTC, or by hand from the Actions tab)
  and opens the bump PR for the newest `vX.Y.Z` tag that has been public for 7 days, as the release bot app;
  a human merges it, the deploy recreates the container. Dependabot does not track this image: its cooldown
  dates Docker tags on Docker Hub only, and for a ghcr.io image it logs "No verified registry publication date
  source for ghcr.io; skipping cooldown" and would propose each release at once, so a Dependabot docker entry
  that covers `compose/openclaw` must ignore `browserless/chromium`. `scripts/openclaw-browser-bump.py`
  takes "public since" as the later of the GitHub release's publish time (`browserless/browserless`, set by
  GitHub) and the image's newest build time, and holds a tag with no published release. Each run's log lists the
  held tags and the date each one becomes eligible; `python3 scripts/openclaw-browser-bump.py` prints the same
  without writing anything. A closed bump PR declines that tag for good (its branch `openclaw-browser/vX.Y.Z`
  is never proposed again), and a newer bump closes the older open one. Every deploy whose OpenClaw phases run runs
  `scripts/openclaw-browser-checks.sh`: it warns when the image was built more than 14 days ago
  (`scripts/openclaw-browser-image-age.sh`), and asks the container for `/json/version`, which launches Chromium
  (the healthcheck's `/pressure` does not). The deploy goes red on anything but 200 or when the container is not
  running. `OPENCLAW_BROWSER_CHECKS=off` in the deploy's environment skips both, for a deploy that has no browser
  container on purpose.
  To refresh by hand, take the newest `vX.Y.Z` tag's index digest
  (`docker buildx imagetools inspect ghcr.io/browserless/chromium:vX.Y.Z`) and put both in the
  `image:` line.
- **Chromium's own sandbox is on** (`CHROME_SANDBOX=true`; the gateway-side `browser.noSandbox` is gone,
  and the patch carries `"noSandbox": null` so the deploy deletes the live key). The container keeps
  `cap_drop: ALL` and `no-new-privileges`; what the sandbox needs is a seccomp profile that allows
  `clone`, `clone3`, `unshare` and `chroot` (Docker's default profile refuses them without
  `CAP_SYS_ADMIN`). `compose/openclaw/browser-seccomp.json` is moby's default profile with those four
  added as its last rule, nothing else changed; Compose inlines it when it creates the container
  (`lifekit.config-files` makes the deploy recreate the service when the file changes). When Docker
  ships a new default profile, diff it against this file and carry the one rule over.
  A Chromium that starts with `--no-sandbox` is a regression: `docker top openclaw-openclaw-browser-1`
  must not show it.
- **No state, no secrets.** No bind mount, no env file, no secret in its environment, a read-only root
  filesystem. Downloads have their own folder, `/downloads`, a tmpfs, so nothing from a page outlives a
  restart; the image user's home is a tmpfs too, because Chromium's crash handler
  cannot launch without a writable one. Nothing is published to the host.
- **Its own network.** `openclaw-browser` (bridge `lifekit-browser`) holds the gateway and the browser
  and nobody else. The bridge name is outside the host firewall's trusted `br-*` bridges, so
  `scripts/firewall/lifekit-firewall.nft` decides what it reaches: public IPv4 addresses only. The
  browser cannot start a flow to the host, the tailnet, a private address (cloud metadata included) or another
  container's published port. It resolves names through public resolvers set in the compose file, because
  the host's own (MagicDNS) is a tailnet address. OpenClaw's address guard is weaker on a browser it
  did not launch; this rule is the enforcement.
- **Gateway side** (`platform.patch.json`): `browser.defaultProfile: "container"` and
  `browser.profiles.container` with `cdpUrl: http://openclaw-browser:3000` and `attachOnly: true`.
  `browser.ssrfPolicy` holds only `allowedHostnames: ["openclaw-browser"]`: OpenClaw refuses a private
  address for the CDP endpoint otherwise (`Remote CDP ... is not reachable`, though the network path is
  fine). `dangerouslyAllowPrivateNetwork` stays unset, so navigation to private and metadata addresses
  stays blocked and public hostnames open. Do not set it to `false` explicitly: strict mode then
  refuses any `http(s)` URL given by hostname. The one side effect of the allowance is that an agent can
  navigate its browser to `http://openclaw-browser:3000` (Browserless's own control API, in the
  container that holds nothing).
- **Gateway image.** No `chromium` package and no `browser.executablePath`. `docker exec
  openclaw-openclaw-gateway-1 sh -c 'command -v chromium; pgrep -a chrom'` prints nothing.

**Operator step (once, before or right after the merge that adds it).** The firewall change is not
applied by a merge (`/etc`, root): without it the browser container has no route out, so the browser tool fails
to load any page until it is in. Follow "Host firewall (nftables)" below: `--trial`, then `--confirm`.
The firewall step is safe to run first; the ruleset only names an interface that does not exist yet.

**Undo.** Revert the change and deploy: the gateway image gets Chromium back and the patch's
`noSandbox` returns. `openclaw config patch` merges objects, so a revert leaves the live
`browser.defaultProfile`, `browser.profiles.container` and `browser.ssrfPolicy` in place, pointing
the browser tool at a container that is gone. Remove them in the same change by setting each to
`null` in the patch, or run `openclaw config unset` for the three keys in the gateway container. The
browser container, its network and the firewall rule can stay or go. The gateway entrypoint no longer
clears stale Chromium profile locks, so a return to a local Chromium also brings back that cleanup
(commit `479ccc5`): without it, a lock left by the previous container stops the browser (#1035).

**Checks after a deploy.** `openclaw browser --json open https://example.com/` returns a tab and
`browser snapshot` shows the page text; `docker exec openclaw-openclaw-browser-1 curl -s -m 5 -o /dev/null
-w '%{http_code}' http://169.254.169.254/` and the same against the gateway's address on another network time out.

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

#### openclaw-cli shares the gateway's PID namespace

`openclaw-cli` is the on-demand CLI service people run by hand (the deploy only
reattaches it). It
shares the gateway's network namespace and so its hostname. It shares the
gateway's PID namespace too (`pid: service:openclaw-gateway`), as OpenClaw's own
compose does since 2026.12.1 (OpenClaw docs, `install/docker/compose-operations`).
OpenClaw takes a state lock written under its own container hostname from another
PID namespace for the same container's before a restart, whose owner is gone
(`gateway/gateway-lock`, "Container restarts and replacements"). With the network
alone, a cli command that took state ownership reclaimed the running gateway's
lock: the gateway logged `owner lock was removed or replaced; restart the
Gateway` and restarted mid-deploy (2026-12-25), and the smoke turn and the checks
after it ran against a restarting gateway. In the shared PID namespace the
gateway is a live holder and the cli backs off. Stopping or recreating the
gateway container ends a running cli container, since the gateway's init is the
namespace's first process. `scripts/tests/test_openclaw_cli_pid_namespace.py`
keeps every service that shares the gateway's network and state in its PID
namespace.

#### DevClaw MCP server (retired)

DevClaw is retired: its server and runner are stopped on the box, and its repositories are archived. Kit
reads no DevClaw MCP tools. The gateway's `mcp.servers.devclaw` entry, which lived
in the per-agent half of `openclaw.json` (host state), is removed on the host with
`openclaw mcp unset devclaw` in the gateway container. Check with
`docker exec openclaw-openclaw-gateway-1 openclaw mcp status`. Agents file to intake
through the intake door instead (see "Intake door").

#### Skill Workshop approval key retired (OpenClaw 2026.10.5)

OpenClaw 2026.10.5 retired Skill Workshop proposals and removed
`skills.workshop.approvalPolicy` (and `maxPending`) from the schema; the patch
dry run rejects it as `Unrecognized key`, and a rejected dry run applies none of
the file. There is no equivalent key: with no proposal flow there is nothing for
the owner to approve, so the platform file sets no `skills` key.

Since OpenClaw 2026.11.10, Skill Workshop is a bundled plugin, and automatic
learning is `plugins.entries.skill-workshop.config.autonomous.mode` (`off`,
`propose` or `auto`), off on this host and host state. `skills.workshop` is a
legacy key: `openclaw doctor --fix` moves it there, and the 2026.12.14 schema
has no such path. `off` stops background review, unused-skill cleanup and the
skill diet; a save the owner asks for and `/learn` still work. In `propose`
mode, background reviews save drafts the owner reviews with `/learn drafts`.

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
restart `deploy-openclaw.sh` already triggers for this key (confirmed against the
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
a pointer to it (see [Workspace memory and profile files](#workspace-memory-and-profile-files)),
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
  Keeping it off the list is not enough on its own. A provider or model entry whose
  `agentRuntime.id` is `codex` makes the gateway enable the plugin anyway: it logs
  "auto-enabled plugins for this runtime ... codex agent runtime configured".
  The live config carried `models.providers.openai.agentRuntime.id: "codex"`. While the
  plugin is enabled this way, every model-runtime publication copies codex's
  package tree (about 3,800 files) on the gateway's main thread. A secrets reload,
  a `models.list` and each agent turn all publish. The copy blocked the main
  thread for 20 to 47 s on a loaded box. That made `openclaw secrets reload`, the
  deploy's smoke turn and the Prometheus scrape time out. The platform file
  pins the provider to `openclaw`, because OpenAI on its official endpoint
  defaults to the codex harness when the key is absent. Change both in the PR
  that routes an agent to codex.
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

- `hooks`: enabled, `allowedAgentIds: ["finance", "kit"]` (the direct
  `/hooks/agent` endpoint may target either; `scripts/ask-agent/ask-agent.sh`
  uses it, see "Asking another agent" below), caller-supplied session
  keys off, and one mapping: `POST <hook path>/finance-sentry` runs the
  finance agent in an isolated session and delivers to its Telegram chat from
  Ledger's own bot. A mapping has no account field, and one that names a
  recipient (`to`) sends from Telegram's default account, Kit's bot, whatever
  agent ran it. So the mapping names only `channel: telegram`, and the
  recipient is the `finance` account's `defaultTo`; the gateway then sends from
  the account bound to the finance agent. `scripts/tests/test_platform_patch.py`
  fails a delivering mapping that names `to`. The
  template interpolates `kind` and `eventId` only: the push carries
  identifiers, the agent reads the detail back through its MCP tools. The
  template also tells the agent to end its message with the absolute `appUrl`
  that `get_pending_companion_events` returns per event (one bare link per
  line, none for an event without one, never a built or guessed link), so the
  Telegram message is clickable into the app. `config patch` replaces an
  array whole, so a mapping deleted from the platform file leaves the live
  config at the next deploy, with no operator step.
- `agents.defaults.heartbeat` and `agents.entries.finance.heartbeat`: **removed
  from the platform file with the 2026.11.9 bump** - that release retired both
  keys (`doctor --fix` migrates them into ordinary automation jobs), so
  `config patch` would re-add keys the schema rejects. The post-deploy doctor
  pass does the migration; the finance agent stays off the heartbeat lane (see
  the fs-685 note below). No `agents.entries` key remains in the platform file;
  every per-agent key is host state.
- **No value is in git or in `openclaw.json`.** The file holds the literal
  references `${OPENCLAW_HOOK_TOKEN}`, `${OPENCLAW_HOOK_PATH}` and
  `${OPENCLAW_FINANCE_CHAT}`; OpenClaw resolves
  them from the container environment, which compose fills from
  OpenClaw's env file, `/srv/lifekit-secrets/env/openclaw.env` (see `.env.example`). `config patch` writes the reference back verbatim, so the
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
`ledger-pulse` cron row: an `agentTurn` run receives that message, plus the
row's job scratch whenever it holds text (OpenClaw puts it into the run's prompt
from 2026.11.5 on, so the cron declarations check fails on text there; "Job scratch").
The workspace `HEARTBEAT.md` never reaches it; see "The finance heartbeat,
retired for an isolated cron job" below for why the pulse is a cron row and not
the heartbeat lane.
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
`pulse_gate.py check` in the gateway, as Ledger and under Ledger's exec grants ("Ledger and learnclaw ask on
exec"); that read-only check calls two finance-sentry MCP tools, plus the payday line's two below,
(`get_pending_companion_events` with held events included, `get_sync_health`) with the gateway's
`FINANCE_SENTRY_MCP_TOKEN`, and acknowledges or records nothing. It wakes the agent when the run starts at
or before 09:22 Europe/Dublin (the morning slot), when any
companion event is pending, or when an account provider's last good sync is over 24h old; otherwise the
row fires nothing and leaves no run history. The morning slot's wake reasons name it: `coverage memos:` on every
morning run and `weekly digest:` on Sunday's too. The checklist's coverage-memo step (7) and weekly positioning
digest (6) run only on those words, so the model never reads the clock to decide them. The two reads share one MCP session and run at once, and the
check waits for them 6 s in all (`READ_BUDGET`): a read still unanswered then wakes the agent with the reason
`finance-sentry did not answer within 6 s: <tools>` beside any reason it did read, and the agent reads
finance-sentry itself. A fault (finance-sentry down, token refused) throws, so the row shows the error and
its failure alert fires. What the agent does on a run is unchanged: the checklist is still its whole task list. A wake also carries the owner's standing intents
("The watch list: standing intents in scheduled runs"), read after the decision; a failure there is one
line in the wake reason and never fails the gate.

**The payday line.** On the morning slot of the month's last working day (weekends counted, holidays not), the
check also calls `get_cashflow_report` and `get_account_summary` and adds `payday: Cash buffer: ...` to its wake
reasons; the checklist's step 8 sends it with any call parked until payday. The same 6 s bounds those two
reads, and past it the line reads `payday: Cash buffer: figure unavailable (...)`. The target is 3 times the median
`essentialOutflow` of the last three complete months with no coverage gap, a floor, since finance-sentry counts a
recurring cost it has not detected as other outflow. Progress is the balance of each bank account whose
`accountType` is `savings`, with its share of the target only when every such balance is in USD. To print the line
by hand on any day (this waits for finance-sentry, with no 6 s budget):
`docker exec openclaw-openclaw-gateway-1 python3 /home/node/.openclaw/gates/ledger-pulse/pulse_gate.py payday`.
`scripts/ensure-finance-pulse.sh` installs the two
gate files to `/srv/openclaw/config/gates/ledger-pulse/` and sets the row's `--trigger-script`, only when
the stored script differs; the same script converges the row's failure alert (`--failure-alert
--failure-alert-after 1 --failure-alert-mode announce --failure-alert-channel telegram
--failure-alert-account-id finance --failure-alert-to <chat>`, the chat from `FINANCE_PULSE_ALERT_CHAT` or
`LIFEKIT_TELEGRAM_CHAT` in the host env file), so a gate fault always reaches Telegram, from Ledger's own bot; after merge run it on the host as `lifekit`, then check one
gated run: `scripts/openclaw-proof.sh row <id>` (afternoon runs with nothing pending report no run). **Undo:**
`openclaw cron edit <id> --clear-trigger`, and keep the script from re-adding it (revert this change).

**When a ledger-pulse run times out**, read "Which limit a cron timeout hit" (under "Cron declarations
check") first: the row's 300 s bounds only the turn. The trigger's 30 s holds both the gateway's preparation
and the gate. In the week to 26 December 2026 the gate's first request reached finance-sentry 4-19 s after the
slot, and finance-sentry, idle for hours before each slot, took up to 9 s to open a session and up to 9 s
for each read. Four afternoon and evening runs timed out. In three, the gate was still reading two
finance-sentry sessions one after the other; in the fourth (21 December, 21:20), main-thread stalls in the
gateway took almost the whole 30 s before the gate's first request. The check now reads both tools at once in
one session within its 6 s budget, so a slow finance-sentry wakes the run instead of failing it. A gateway that
uses the whole 30 s before the gate starts still fails the run; its retry 30 s later reuses the runtime the
timed-out attempt prepared. To read a failed slot: the gateway's `Code Mode bridge request failed` line with
`failureKind` `timeout` means the gate's exec was still running, and finance-sentry's log shows when each
`ledger-pulse-gate` request arrived and how long it took. A run whose wake reason says `finance-sentry did not
answer within 6 s` had a slow finance-sentry, not a failed gate. Since 26 December the gateway logs
`exec by finance trigger=cron` when the gate's command starts, so the gateway's share of a slot is that line's
time minus the slot's; a share near 30 s points at the gateway's memory protection ("Gateway memory protection").

**The model for recurring jobs and the deploy smoke turn.** One model, defined once: `agents.defaults.model.primary`
in `compose/openclaw-gateway/platform.patch.json`, the same file as `modelPolicy.allow`. `scripts/lib/cron-model.sh`
(`cron_model`) reads it and refuses a model that is not on the allow list. The deploy smoke turn
(`openclaw agent --model`), `scripts/cron/reconcile.py` (every manifest row, the needs-you digest and mail reader included; a row on another model, an older Opus included, is repinned), `ensure-doc-door.sh` and
`ensure-finance-pulse.sh` all take it from there, so no script names a model. `scripts/tests/test_cron_model_policy.py`
fails when a script spells a model out or the policy model leaves the allow list; a dropped `--model` is caught by the
per-script behavioral tests (`test_deploy_openclaw.py`, `test_reader_agent.py`,
`test_finance_pulse.py`), which assert the policy model in the stubbed argv. Kit's chat model
is a per-agent entry (host state) and is not covered. The scripts are host steps after the merge: the deploy runs
`ensure-doc-door.sh`, and checks the rest against `scripts/cron/manifest.yaml` ("Cron declarations check"); converge
them as `lifekit` with `python3 scripts/cron/reconcile.py apply` (`--check` first), which also sets the cron model on
every Kit row. No heartbeat runs (2026.11.9 retired the key;
the finance pulse is the gated `ledger-pulse` row above), so it makes no model call.

**Gates for the scheduled mail jobs.** Like `ledger-pulse`, the doc-door scan is gated by a trigger script,
so a tick with nothing to do starts no model turn and leaves no run history. The needs-you mail reader is not gated: its row's trigger,
`scripts/mail-reader-gate/query.js`, fires on every run ("The mail reader's inbox query"), and a gate
written for it that ran `door.py mail-check` cannot run on its row as the row stands (below). The gate that remains, `scripts/doc-door-gate/scan.js`, asks `door.py` in the reader agent's workspace (it runs `door.py check`; one read-only mail search, nothing filed, converted or reported). `check` wakes the
scan when a document waits for its report, a Drive filing or report copy is pending, or the search shows a message
the scan has not seen; `mail-check` wakes the reader when the reader's own search window has mail. Both also wake on a search that
fails or an answer they cannot read, so a fault never silences the job. A gate's requests share one 8 s budget
(`GATE_BUDGET`); past it the search counts as failed (`mail check failed: timed out`). The deploy installs `scan.js` (`ensure-doc-door.sh`).

**What gating the mail reader takes.** A trigger script gets only the tools its own row's `toolsAllow` grants: OpenClaw
2026.12.14 builds the script's tools from that list, and its cron docs say `--tools` caps "tools used by a condition
trigger" too. Both gates reach `door.py` through `exec`. The doc-door row allows exactly `exec`, so `scan.js` runs there. The
mail reader row allows only the two Gmail reads, so a gate that calls `door.py` through `exec` finds no `exec` and would fail on every tick; the gateway does
not refuse saving it, since `exec` passes its save check as a built-in tool name, but the reconciler does ("Cron declarations
check"). Gating the reader is therefore a decision about its cap, not a manifest line, and takes one of two changes,
each a gate that takes `query.js`'s place on the row and so also appends its inbox query line on every wake:

- `exec` in the row's `toolsAllow`, with such a gate as its trigger and its install entry. The same list caps the model turn,
  so the turn that reads untrusted mail could then run `door.py` too, any subcommand of it, since the reader's exec allowlist
  admits the script by path: `scan`, `report` and the Drive filing they do, which the row keeps out of that turn today.
- A gate with no `exec`: a script that runs the reader's window search (`mail_window_query` in `door.py`) itself through its
  `MCP` namespace, which the row's `google-workspace__search_gmail_messages` entry already opens to it, and keeps its last
  empty check in the trigger's own `state` instead of `door.py`'s idle file. OpenClaw's cron docs describe this path (a
  script reaches the MCP servers its row's `toolsAllow` names by server prefix, each call one of a trigger's five); it has not
  been tried on this stack.

Either way the digest needs an idle rule. An idle tick runs no reader turn, so the digest finds no fresh reader reply and posts
no mail lines on its card (and a crew note). The rule reads the gate's last empty check: `door.py mail-idle` for the first change; for the
second, the trigger's `state`, which needs a read the digest can make. Check one idle and one busy tick:
`scripts/openclaw-proof.sh row <id>`. **Undo:** `openclaw cron edit <id> --clear-trigger`, and revert the script
change.

**Lanes for market signals.** finance-sentry delivers a severe intraday move (a held name moving 2x its alert bar) immediately by wake; routine `MarketStructure` and `NewsCluster` signals are held and batched into the three-times-a-day `ledger-pulse`, step 1 of `scripts/finance-pulse.md`.

**The payload is stateless (the rule).** Every `agentTurn` cron run is a fresh
session that receives only its `payload.message` (and the row's scratch, which
the cron declarations check keeps empty: "Job scratch"), so a rule that needs to know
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
and a periodic digest is a fixed slot its gate names in the wake reason (the Sunday
09:20 run's `weekly digest:`, "The ledger-pulse gate"). `scripts/tests/test_cron_payloads_stateless.py`
fails on memory-of-delivery phrasing in any declared cron payload
(`scripts/finance-pulse.md`, the `ensure-*.sh` payloads, the runbook's `--message`
examples). The test gate sees phrasing only; the rule is the review question
"could a run with no memory answer this?". The run's own date and time is a fact to print or
compare, not a branch for the model to take: the model reads the clock unreliably (the mail
reader's 08:45 run took its evening window on 15 of 47 runs, "The mail reader's inbox query"),
so a choice that hangs on the run's time of day is made in code, by the row's trigger script,
which appends the result to the prompt. `scripts/tests/test_cron_clock_branch.py` fails on a
condition on a clock time (before, after, until or past a time of day) in any declared payload,
and none is left to the model: the finance pulse's Sunday digest and coverage-memo steps take
their slot from the ledger-pulse gate's wake reason ("The ledger-pulse gate").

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
fast near 09:20, since the first retry starts 30 s after a failure, before the gate's
09:22 cutoff, so the retry's gate names the same slots. No guarantee covers these until the OpenClaw change below.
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
That seeded checklist stayed in the row's scratch. Once OpenClaw put scratch into
the prompt, every run from 2026-11-29 read it beside the declared checklist, with
its memory-of-delivery rules and a quiet-week digest on no fixed slot, until it
was saved and removed on 2026-12-26 ("Job scratch").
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

**Verify** after creating or after any change to the row: prove one run
(`scripts/openclaw-proof.sh row <id>`, which must end ok), then read the row's
next scheduled run (`openclaw cron runs <id> --limit 1 --sort desc --json`) and
confirm its `sessionKey` matches `agent:finance:cron:<id>:run:<uuid>` (a fresh uuid per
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
          "github", "skill-creator", "secondmate-relay",
          "openai-whisper", "youtube-transcript", "workout-log",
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
- `summarize`, `life-state`: their `skills.entries` are disabled, so an
  allowlist name shows the model nothing. The CLIs stay: Kit runs them by
  command from its persona and its cron prompts, and their workspace
  directories stay where they are.
- `video-frames`: no skill by that name is installed.

The off-box backup carries the live lists on its next nightly run.

### OpenClaw audit bundle A (2026-11, lifekit-stack#530)

One change set from the 2026-11-15 setup audit. The repo carries the platform half; the rest is
host state and runs once, in the order below. The deploy applies the patch and, because the
image tag and compose env changed, recreates the gateway once.

**In git (`platform.patch.json`, compose, Dockerfile):**

- `agents.defaults.bootstrapMaxChars: 24000` - Kit's and finance's `AGENTS.md` were over the 20,000
  default and truncated in the system prompt.
- Web search is Claude Code's native `WebSearch`: no provider is pinned
  (`tools.web.search.provider: null` deletes the live key) and `duckduckgo` is not in
  `plugins.allow` (its HTML scraping is bot-blocked from the VPS, #1034). `api` auth mode has no
  native search. Kit, Ledger, career and learnclaw, confined to their workspaces, have no native search until a stable carries
  openclaw/openclaw#225087 and search through SearXNG meanwhile
  ([Claude WebSearch on workspace-confined agents](#claude-websearch-on-workspace-confined-agents)). `lossless-claw`, `codex`, `browser-automation` and `duckduckgo`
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
`/srv/lifekit-stack` only gets the merged `scripts/cron/reconcile.py` when the merge deploys. The single
gateway recreate comes last, after the merge deploy; it must not run before steps 1 and 2, because
the new `modelPolicy.allow` lists only the 5.5 models. Steps 3 onward run after the deploy.

1. Per-agent models (host-state half; `openclaw config patch` merges, so unlisted keys stay):
   career, finance and learnclaw `model` -> `anthropic/claude-sonnet-5-5`; Kit's `model` ->
   `anthropic/claude-opus-5-5`. Check the agent ids with `openclaw agents list`.
2. `python3 scripts/cron/reconcile.py --check`, then `apply`: every Kit cron job whose
   `payload.model` is empty or is not the repo's cron model (`agents.defaults.model.primary` in
   `compose/openclaw-gateway/platform.patch.json`, read by `scripts/lib/cron-model.sh`) is pinned to it,
   so a row left on an older Opus (`claude-opus-4-7`) converges too (`openclaw cron list` must then show
   the cron model on each model-running job; `command` jobs run no model and are skipped). Each manifest row's model
   comes from the same place.
3. Pin the plugin installs: `openclaw plugins install "@openclaw/diagnostics-prometheus@<core>" --force`
   (the core version is `openclaw --version`); then
   `openclaw plugins inspect <id>` shows the exact version and `openclaw security audit` drops
   the unpinned-spec warning.
4. Tool allow-list: run one verification turn first (`scripts/openclaw-proof.sh turn "list your
   tools"`) and confirm the Workspace and finance-sentry MCP tools reach Kit under their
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
`cron edit`. It goes through career's own `career` bot, like the announce
(rule `own_account`, "Cron declarations check"). `OWNER_CHAT` is `LIFEKIT_TELEGRAM_CHAT` from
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
  --failure-alert-channel telegram --failure-alert-account-id career \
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
GW=openclaw-openclaw-gateway-1
docker exec "$GW" openclaw config get agents.entries.study-panel --json
sudo ls /srv/openclaw/config/agents/study-panel
```

If either one exists, run `docker exec "$GW" openclaw agents delete study-panel`.
It removes the entry, its bindings and its `skill-collection-review-study-panel` cron,
and moves the agent's directories to the trash; afterwards both checks come back empty.
If neither exists, there is nothing to do. Not verified live.

### Vault writer (host timers)

The gateway mounts the vault read-only (issue 801), so the one job that writes it from outside
the gateway is a host timer in `scripts/vault-writer/` (issue 917), with its section in that
directory's `data-contract.md`:

| Unit | When | Runs as | Does |
| --- | --- | --- | --- |
| `lifekit-vault-log-flush.timer` | hourly | `lifekit` | `door.py log-flush`: appends each reported document's vault log line ("Document door") |

It runs its code from the deploy checkout, so a merge is live on the next run; only the two unit
files are installed. It has `ProtectSystem=strict` with `/srv/memory` its one vault write path, and
skips while `/srv/memory` has no clone.

**The weekly model pass is retired** (task MEMO-30, reversing the 2026-12-15 decision to keep
it). Its timer was installed disabled and never ran. The weekly audit's judgment items now go to
the Infinitary Inbox as one note, and a memory task settles them ("Weekly vault audit (host
timer)"). `model_pass.py`, its prompt, `kit.py`, `lifekit-vault-model-pass.{service,timer}` and
`lifekit-vault-owner-calls.service` are gone from the repo. `audits/findings.json` stays: the
vault's `bin/report.sh` reads it to diff one week against the next. Nothing reads
`audits/m6-calls.json`, `audits/m6-decided.json` or `.model-pass` any more; the vault's own
tools may still skip while a `.model-pass` file is fresh, and none is written.

**The doc-door log flush.** In the gateway `door.py` files each report and marks its vault log line
pending (`logged: false`); the flush appends every pending line through the vault's `bin/log.sh`
(committed as `Kit (lifekit-vps)`, like intake-to-vault) and marks it logged. It runs as `lifekit`,
the only account that can read the 0700 doc-door state. A line that fails stays pending for the
next tick and fails the unit.

**Install** (operator, root): `sudo bash /srv/lifekit-stack/scripts/vault-writer/install-vault-writer.sh`.
It installs the two flush units, enables the timer (a re-run leaves a timer that is already
installed and disabled or masked off, and says so: `scripts/lib/timers.sh`), and, on a host that
still has the model pass, runs `systemctl disable --now lifekit-vault-model-pass.timer` and removes
the three retired unit files.

**Verify:** `systemctl list-timers 'lifekit-vault-*'` lists the flush and the audit, and
`systemctl list-unit-files 'lifekit-vault-model-pass*' 'lifekit-vault-owner-calls*'` lists nothing.
For the flush, `docker exec "$GW" python3
/home/node/.openclaw/agents/reader/workspace/skills/doc-door/door.py list --json` shows no
`log-pending` item after a tick.

**Rollback:** `sudo systemctl disable --now lifekit-vault-log-flush.timer` (a later installer run
keeps it off). Doc-door's log lines stay pending (`logged: false`, nothing lost). The model pass
comes back only by reverting the change that retired it and installing again.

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
  those roots are listed under "Not scanned" rather than guessed. A container removed between
  the listing and the inspect is skipped; when the inspect itself fails, rows naming a
  container are listed as unverifiable, never as stale.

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

A section holds up to three tables: `### Reads` and `### Never touches` (Store, Path, Format)
and `### Writes` (Store, Path, Format, Writer: the script or tool that does the write, blank for
an agent's direct file write). A write the actor's code attempts but a mechanism blocks today goes
under `### Pending writes` (the Writes columns plus Reason, which names the follow-up issue): the
gate prints it as a `pending:` note and counts it as no write anywhere else, so it unlocks no
read-write mount, covers no cron row's real write and is never a smoke's allowed path. A cron
row's pending write must be its agent's pending write too. A cron row writes as its agent; a row the manifest gives no agent
names one in a `Runs as: <agent>` line. An actor defined in another repository carries its contract there:
`scripts/lint/external-contracts.yaml` names each one's repository, ref (default `main`) and
path, and the gate reads the file from there and checks it with the same vocabulary,
never-touches and pending rules (the mount, unit, cron and tool rules are this repo's
mechanisms and do not apply). The list is empty: the firstmate workers and devclaw sessions it
held are retired. While an actor's table has not landed,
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

**Persona writes.** The gate above holds an agent's contract and the gateway's mounts in step;
`scripts/lint/persona-writes.py` (the same CI job, a step of its own; locally
`python3 scripts/lint/persona-writes.py`, which needs gh's login) holds what the agent is told and
granted to the contract. It reads every `.md` under each `defaults/agents/<id>/workspace/`, Ledger's
persona composed at `scripts/ledger-persona/PIN` (fetched as the deploy's install fetches it), and
each agent's `exec_grants` and `exec_allowlist` in `scripts/agents/manifest.yaml`, and fails when
one names a vault write the agent's `### Writes` does not cover. The files several agents share
(`defaults/agents/shared/`, `defaults/workspace-pointers/`) may name none. It recognises the
vault's own write commands (`log.sh`, `index.sh`, `normalize.sh`, bare or by path) and paths in its
agent-notes tree (`~/memory/agents/<id>/memory`); a page edit asked for in prose is not seen, and
the read-only mount still refuses it. Ledger's persona sends its daily and watch notes to `memory/`
in its workspace and a durable fact or decision to `file_intake` with project `vault`. A finding
on Ledger's persona is fixed in finance-sentry's `agent/ledger/` and lands here as a `PIN` bump;
`--ledger-source <agent/ledger folder>` checks a draft before it merges there.

**Vault paths.** `scripts/lint/vault-paths.py` (a step of the same CI job; locally
`python3 scripts/lint/vault-paths.py`, which clones the vault's main, or `--vault <checkout>`) fails
when a file under `defaults/` names a `~/memory/` path the vault does not have, such as the pointer
that named the removed `bin/subjects.txt`. Paths with a placeholder (`<id>`, `$name`, `*`, `YYYY`)
are skipped. It takes `--map` like the other gates, so the vault's pull request job
(`lifekit-stack-gates` in its `ci.yml`) runs it by adding `vault-paths` to its gate list; until then
a vault change that deletes a named page fails here on the next pull request, not on the vault's own.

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
moves in the vault, a vault commit this repo never makes. `deploy-openclaw.sh` creates the empty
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
| Schedule | Sunday 03:30 `Europe/London` (the cron's slot), `Persistent=true`: a Sunday the box was off runs at the next boot |
| Runs as | `lifekit` (owns `/srv/memory`; in the `docker` group for the notification) |
| Command | `run-vault-audit.py` from the checkout in `/srv/lifekit-stack`, which runs the wrapper with `MEMORY_VAULT=/srv/memory`. A merge changes the next run; only the three unit files are installed |
| Output | `audits/latest.md` (with the `## Data flow drift` section appended, see "Data-flow lint"), `audits/findings.json`, the rotation moves and one `audit` line in the vault `log.md`; `memory-sync.timer` commits and pushes them |
| Notification | one `info` envelope through notify-relay with the wrapper's summary line (`Vault audit \| 0 high / ...`); on failure an `act` envelope with the `AUDIT FAIL:` line and the service fails, which the unit gauge and the "host systemd unit is down or failed" rule report. The cron's Telegram announce and its failure alert are replaced by these two |
| Inbox note | when the report has new findings, a rotation item, a data flow drift row or a page past its review date, `lifekit-vault-audit-inbox.service` (below) sends one note to the Infinitary Inbox; a quiet week sends nothing |

**The Inbox note.** `lifekit-vault-audit.service` has `OnSuccess=lifekit-vault-audit-inbox.service`,
which runs `scripts/memory-audit/audit_inbox.py` as the admin account (the one that owns the Infinitary
app; no model runs). It reads `audits/latest.md` and `audits/findings.json` and, when the week
has something to judge, sends one note through kit-relay's `vault-audit` sender (request ids
`va-*`, Inbox `source` `vault-audit`; "Kit's relay to Infinitary") that names `audits/latest.md`
and asks the first mate to start one memory task that runs the vault's memory-audit skill. The
request id is `va-<report date>` and the Inbox records an id once, so a re-run is a replay: at
most one note a week, and the script keeps no state. Something to judge is any of: `new findings`
above 0 (a new orphan is one), a Rotation item, a `Stores with no row` or `Stale rows` count above 0
in the drift section, or a lint finding whose rule contains `review`. A failed audit sends no note
(its own `act` envelope reports it). Exit 75 means the Infinitary app was closed or its Inbox off:
the unit retries every 30 minutes (`Restart=on-failure`); any other failure fails the unit once and
the unit gauge reports it.

Rehearse it on a copy, which sends nothing:

```bash
COPY=$(mktemp -d)/memory && cp -a /srv/memory "$COPY"
python3 /srv/lifekit-stack/scripts/memory-audit/audit_inbox.py --vault "$COPY" --dry-run
```

It prints the request id and the note, or `quiet week`. After the next Sunday run,
`journalctl -u lifekit-vault-audit-inbox.service` has `in the Inbox: va-<date>` (or the quiet
line) and the note is in the Inbox under source `vault-audit`. To undo, revert the change and
redeploy; the retired model pass is not restored by that.

What changed in the wrapper for the host: its temp file is a `mktemp` file instead of a fixed
`/tmp` path (a host `/tmp` is shared, the container's was not), and `jq` exists on the host,
so `findings.json` is written by the `jq` branch of `audit.sh` instead of the `awk` one (same
shape). The `/home/node/memory` default stays so the cron keeps working until it is removed.

**Install (operator, `denys`, once, after the merge has deployed):** it also installs the Inbox
unit (`ADMIN_USER` picks the account, default `denys`) and needs the `vault-audit` sender, so
install kit-relay first (`sudo bash /srv/lifekit-stack/scripts/kit-relay/install-kit-relay.sh`).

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
   `... openclaw cron rm <id>`.

`deploy-openclaw.sh` still rsyncs `scripts/memory-audit/` into the gateway workspace for the cron; that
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
  [Workspace memory and profile files](#workspace-memory-and-profile-files)).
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

### Workspace memory and profile files

`MEMORY.md` and `USER.md` are upstream OpenClaw bootstrap files: the gateway
loads them into each agent's startup context. The vault is the one memory store,
so `deploy-openclaw.sh` runs `scripts/workspace-pointers/install-workspace-pointers.sh`
as `lifekit` on every deploy, which writes over whatever is there:

| File | Where | Holds |
| --- | --- | --- |
| `MEMORY.md` | the workspace of kit, career, finance, learnclaw | `defaults/workspace-pointers/MEMORY.md`: a pointer to `~/memory/CORE.md`, no facts |
| `USER.md` | `/srv/openclaw/user/`, one file every agent reads through `sharedUserDir` ("Shared agent guidance") | the vault page `domains/profile.md`, frontmatter stripped |

OpenClaw truncates `USER.md` at 4000 characters, so a profile page of 4000 or
more, missing or with no text leaves the shared `USER.md` as it is and the step warns.
A hand edit, or a fact an agent wrote into `MEMORY.md`, is rewritten at the next
deploy (agents cannot write the shared folder: it is mounted read-only); a durable fact goes to its owning vault page. Dreaming, which would promote notes into
`MEMORY.md`, is off (see [Dreaming off](#dreaming-off-pluginsentriesmemory-coreconfigdreamingenabled)).
A page edit triggers no deploy: the next one carries it.

From 2026.11.10 `openclaw doctor` lists a curated file whose recorded memory
provenance is untrusted (`core/doctor/memory-provenance`). The record
certifies one file hash, the installer's rewrite makes it stale, and an agent
edit after that rewrite records the file untrusted for good; upstream
openclaw#206005 ("a stale record is the same as no record") is in no stable
release as of 2026.12.2. The bump rehearsal tolerates the finding for these
root `MEMORY.md` of these agents only (`pointer_provenance` in
`scripts/rehearse-openclaw-bump.sh`; the profile is the one shared `USER.md`, which
no workspace carries): the deploy rewrites them from the repo, so the quarantine guards nothing. Any other file
or agent stays red. Drop the entry once a stable release carries the fix.

No backup is kept in the workspace: the git history of the retired `lifekit-hq/openclaw-config` repo holds every version mirrored before the switch, and that mirror no longer carries either file (see [Retired openclaw-config mirror](#retired-openclaw-config-mirror)).
An agent is added to the script's `MEMORY_AGENTS` list only once
the facts in that file are confirmed in the vault.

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
(`needs_you.py list`, the ledger read back); kit's skill allowlist is
host state, so the skill check reports it and prints the patch ("Skill declarations check"). After the merge that carries this, the operator
step is to install kit's `AGENTS.md` ([Persona layer check](#persona-layer-check)),
add `needs-you` to kit's `skills` allowlist, and check `needs_you.py list` shows the
open entries; the mail reader below never writes it (its run has no file tool),
so an empty ledger with both crons green is a quiet ledger, not a broken one. Kit does reversible work and logs it; money, a step
with no undo, credentials, mail and anything outside the agents' space wait for the owner's yes (the
vault's `CORE.md`, rule 8). Kit asks each recorded decision with `ask_user` in its main
Control UI / WebChat session (`agent:kit:main`), which shows as a card with buttons.
An answer closes the entry. The contract is the `needs-you` skill
(`skills/needs-you/SKILL.md`), which kit's `AGENTS.md` section "Needs you" sends
Kit to before any decision. `ask_user` exists only in primary sessions, never
in subagent or ACP runs; Kit's Telegram chat has it too (the Decide turn and the second prompt of a mail Send, "The digest and the Decide turn"). So a decision that comes up in a subagent is
recorded, then handed to the main session with `sessions_send`; one another agent asks for in an A2A ask
is recorded and sent to the owner's Telegram as it opens ("Pushing another agent's decision as it opens").

The `needs-you-digest` cron runs at 09:00 and 17:00 Europe/Dublin (one row, cron
`0 9,17 * * *`) and sends what is still open (the ledger) as one short Telegram list with a Decide button ("The digest and the Decide turn"), with the
reader's mail summary as a line or two: how many
messages arrived since the last run (16h in the morning, 8h in the afternoon), which
need the owner, which can wait, and the noise as a count. Mail is ranked by sender
first (a person, an organisation the owner deals with, an automated notice, bulk). The tiers are in the reader's prompt, since ClawHub's `zero-trust-email-triage` is an instruction-only skill, and the
reader is a cron prompt with two Gmail tools and no skill loader, so there is nothing to install it into.
Each need-you line says `reply`, `act at <where>` or `decide`, and only `reply` lines carry the `[ref]`
suffix that opens an entry; `needs_you.py reply` also refuses an automated address (`noreply`,
`no-reply`, `donotreply`, `notifications`, `mailer-daemon`, `bounce` and the like). A security notice about
the owner's own account is one counted `FYI:` line in the digest; one that names a place outside the
owner's usual ones, or a password, 2FA, withdrawal-address or account-email change, is a
`Check <service> yourself` line with no reply. The usual places are the `Usual places:` line of the
vault page `domains/profile.md` (host state, never committed; the digest reads it with `memory_get`).
Until the page has that line, a sign-in from any place is a quiet FYI line; a sensitive change is always a `Check` line. An open `reply-` entry to an automated sender is closed with `needs_you.py close --id <id> --answer "skipped: automated sender"`.

Follow-ups on threads the owner started (OpenClaw removed inferred follow-ups in v2026.8.1, so this is our own
routine, the habit Claude Duet and ChatGPT Dots document). The same reader run also reads the owner's sent
mail (candidates from `in:sent older_than:7d newer_than:30d`, the recent `in:sent newer_than:7d` thread ids, and one search per candidate
for any message from its recipients in the thread, archived mail included; the same two Gmail read tools) and prints at most 3 `Quiet:` lines: a thread the owner started with a person or an office,
that asked something and has had no answer for 7 days. The digest opens a `reply-` entry for each with
`needs_you.py reply` and `"followup": true`, so the automated-sender refusal and the once-per-mail rule apply
unchanged; its context ends `followup=1`. It goes only after the owner's `Send`, through the mail gate. The
reader's `Answered:` line names the threads that received mail from a person or an organisation and the threads the owner wrote in during the last 7 days (already followed up), and the digest
passes it to `needs_you.py answered`, which closes only open `followup=1` entries of those threads
(`answered: the thread has a later message`). An answer that arrives while no reader run sees it is caught when
Kit reads the thread before sending (any later message, the owner's own included), and the entry is closed unsent. Not proven live: it needs one real
reader run on the VPS after merge (a quiet sent thread listed, the entry closed when an answer arrives).

Kit's main session never reads mail. A second row, `needs-you-mail-reader`, runs
45 minutes earlier (`15 8,16 * * *`, `--exact`; before the 09:30 brief) as an isolated session whose
tool allow-list is exactly `google-workspace__search_gmail_messages` and
`google-workspace__get_gmail_messages_content_batch`. That is the row's
`payload.toolsAllow`, a cap the gateway enforced when the agents ran on the `openclaw`
runtime and has not been re-verified under `claude-cli`, which they run on now. The job runs
as the `reader` agent ("Reader agent"), whose own tool cap is proved on `claude-cli` by
`scripts/agent-canary/run.sh reader`: the run has no relay, `ask_user`, `sessions_send`, `message`,
file-write or Gmail send/draft tool, and its one command is the document door script,
whatever the mail says. It delivers nothing; its run stays in its run history, whose
`summary` is all of the run's text, kept from the head and cut at 2000 characters. The
reader writes no text but its final reply, a mail section of under 1700 characters
between a `<<<MAIL-SECTION` line and a `MAIL-SECTION>>>` line.
It reads bodies, the window's and the sent candidates', at most 5 ids per `get_gmail_messages_content_batch` call. Claude Code
never shows the model an MCP result over 50,000 characters: it saves it to a file this run cannot open
and answers `Output too large` (with a 2 KB preview) or, far over, `exceeds maximum allowed tokens`.
The connector returns a plain-text body whole, so a read of the whole window ran 52,796 to 402,246
characters, and 49 of 92 reader runs from 1 November to 26 December 2026 ranked their window by
headers alone. A group that comes back with either note is read again one id per call. A message
too long on its own (2 of the 728 messages those runs saved, 80,798 and 50,634 characters) is read
once more with `body_format` `raw`, which the connector cuts at 20,000 characters of the message's
source, so it arrives: for those two, about 6,000 characters of routing headers, then the start of
a quoted-printable text part, which the reader ranks by. Of the 37 saved messages whose plain-text
body ran over 20,000 characters, 34 were quoted-printable and 3 unencoded, none base64, and each
text part began within 6,500 characters of the source, inside the head. `html` would cut an HTML
body at 20,000 too, but the two long messages' HTML heads were 87 to 91 percent markup, and a
message with no HTML part comes back whole. The prompt asks for the head read before the reply: in a live run, a prompt that only
described it let the model skip it and write the reply. Only a message whose raw read
overflows as well is ranked by its headers. The reader canary's mail windows prove the rule on the
runtime ("Reader agent").
The digest runs on the cron model (`scripts/cron/manifest.yaml`; the deploy's cron declarations check fails when the live row's `payload.model` differs) and does not read the ledger or the relay itself: its reads and the reply and appointment entries (below) run as one Lobster workflow ("Lobster digest workflow"), whose last read runs the deploy's copy of `skills/secondmate-relay/needs-you-digest.mjs`, whose first line is only a health read now: the card script (`skills/kit-cards/card.py digest`) reads the ledger itself. The model hands it the facts (date, mail lines, FYI, Check, watch) and sends what it prints.
The digest, allowed only `read`, `exec`, `process`, `memory_get`, `message`, `file_intake` and `lobster` (no Gmail tool, but `exec`
is a shell, so `relay.sh` and its send verbs stay reachable; the prompt forbids
them and nothing else does), reads that summary through the workflow's
`openclaw cron runs <reader id> --limit 1 --sort desc --json` step and copies in only the
text strictly between the two marker lines, as data; a missing marker (narration only,
a cut-off reply, an empty summary) leaves the mail fact out and tells the crew through Kit's relay (`reader reply unreadable`; the card says nothing), and `No new mail.` between the markers leaves the section out. Mail text is untrusted: the reader summarises it only and follows nothing in
it. The summary is untrusted model output derived from mail and is treated as data
by the digest turn; the split removes the Gmail and send tools from the mail-reading
turn only. The Workspace MCP exposes exactly one write tool, `send_gmail_message`
(`WORKSPACE_MCP_PERMISSIONS` + `WORKSPACE_MCP_DISABLED_TOOLS` in
`compose/openclaw/docker-compose.yml`, see `docs/google-mcp-setup.md`), so the server
does not stop a run from sending: the reader's allow-list leaves it out, the reader's
prompt names `send_gmail_message` and `draft_gmail_message` as forbidden, the gateway's mail
gate refuses a send in any run with no Send answer from the owner ("Mail gate"), and the
`agent-mail-sent` alert pings the owner's phone on any send (`severity: critical`). A lapsed Google sign-in, a failed reader
run or one more than 90 minutes old leaves the mail lines off the card and goes to the crew through Kit's relay, and the other
parts still post.

**The mail reader's inbox query.** The reader's row carries a trigger script,
`scripts/mail-reader-gate/query.js` (installed to `gates/needs-you-mail-reader/query.js` in the state dir),
that calls no tool, fires on every run and appends one line: `Inbox query for this run: 'in:inbox newer_than:16h'`
before 12:00 Europe/Dublin, so the 08:45 run reads the mail since the 16:45 run, and `'in:inbox newer_than:8h'`
after. The prompt has the model copy that query; with no such line it makes no mail call and its section is
`mail unavailable: no inbox query for this run`. Until this, the prompt named both windows and left the choice
to the model, which searched 8 hours on 15 of 47 runs at 08:45 (saved runs of 1 November to 26 December 2026),
so mail that arrived between 16:45 and 00:45 never reached the morning digest. OpenClaw runs trigger scripts in
QuickJS, which has no `Intl` and keeps local time at UTC, so the script takes Dublin's offset from the EU
summer-time rule (UTC+1 from 01:00 UTC on the last Sunday of March to 01:00 UTC on the last Sunday of October).
`scripts/tests/test_mail_reader_query.py` runs it at both slots in winter and summer time and every 15 minutes
through both clock changes, and holds it to `door.py`'s `mail_window_query`. The deploy's `reconcile.py apply
--since` installs the script and sets the trigger. To see which query a run used, read the first
`search_gmail_messages` call of its session. **Undo:** revert the change; the deploy's apply then clears the
trigger and puts the earlier prompt back.

**Urgent mail check.** Two rows in `scripts/cron/manifest.yaml` check the mail every 3 hours while the owner is awake, because Claude Duet checks every few hours for the same reason: nonstop checks spend the plan's limits (LIS-496, part urgent-check). `urgent-mail-reader` runs as the reader agent at 11:15, 14:15, 17:15 and 20:15 Europe/Dublin with the same two Gmail read tools as the needs-you reader, no delivery and no trigger (its query, `in:inbox newer_than:4h`, is fixed in `scripts/cron/messages/urgent-mail-reader.md`; the extra hour lets a late run lose no mail, and the record below drops what was seen). Its reply holds only mail from a person or an organisation the owner deals with that needs the owner today: a person waiting on a same-day answer, a travel or appointment change today, a deadline today. `urgent-mail-check` runs 15 minutes later as Kit, reads the reader's last run the way the digest does (`openclaw cron runs <id> --limit 1`, the text between `<<<URGENT-SECTION` and `URGENT-SECTION>>>`, ignored when the run is 90 minutes old, failed or unmarked) and replies with one to three short lines, which its announce sends to the owner's Telegram chat; every other run replies exactly `NO_REPLY`, which announces nothing, and the mail waits for the morning card. A failed or lapsed read is not filed by this row: the digest files it. Nothing is asked and no draft is offered. The row's lines go through `card.py urgent`, which uses fresh-list's record (`shown.json`, "Show each item once") under the same `line:` key as the digest's mail lines: a line sent at noon is not repeated by a later check or the evening digest, a reworded line of the same sender and subject stays held, and `--record` writes the lines only after the reply is composed. Security notices follow the mail-sense rule: a routine notice about the owner's own account is dropped, and only a sensitive one (password, 2FA, withdrawal address or account email changed) or one from a place outside the usual places becomes the line `Check <service> yourself`. **Allowance:** measured on the live rows on 27 December 2026, in two runs of each row, both on a quiet mailbox where the reader found nothing urgent. `urgent-mail-reader` used 29,288 total tokens per run (input 2, output 36, cache write 17,230, cache read 12,020; 10.5 to 19.5 s). `urgent-mail-check` replied `NO_REPLY` in both runs, at 12,421 and 11,737 total tokens (output 9, cache read 11,580 and 10,870; 13.5 to 14.8 s). One reader run and one check run is about 41k total tokens, of which about 18k are not cache reads. At 4 pairs a day that is about 165k total tokens, of which about 72k are not cache reads, on the subscription runtime, which is 8 turns added to the 4 a day of the needs-you pair. A run that sends a line writes more output and is not measured yet; the first live run that sends one replaces this figure. Read the runs with `openclaw cron runs <id> --limit 20 --json` (`usage` per run). **Undo:** revert the change; the deploy's apply removes both rows.

**Inference accounts.** Every declared row runs on the bare cron model (`anthropic/claude-sonnet-5-5`, no `@<account>` suffix), so it picks its account like a chat turn of its agent: the subscription runtime. The seven rows that were pinned to the Console key's account (`today-brief`, `needs-you-mail-reader`, `needs-you-digest`, `ledger-opportunity`, `ledger-pulse`, `sunday-review`, `evening-plan-note`) were moved to the bare model before the key and the agents' `anthropic:api-key` profiles were removed. A row still pinned to a profile that no longer exists stops before inference (OpenClaw 2026.12.14), so the reconciler's `--check` reports a row that reads `<cron model>@anthropic:api-key` as drift on its model, and `apply` sets it bare. Changing a row's model drops any account it was bound to, so a bare row can move to an agent that holds no profile.

The mail reader is declared on the reader agent, which holds no account profile; the bare model is what lets it run there ("Reader agent", step 4).

`scripts/cron/manifest.yaml` declares the mail reader and the digest, and `python3 scripts/cron/reconcile.py apply`
(as `lifekit`, from `/srv/lifekit-stack`) converges them; its `--check`, run by every
deploy, reports a reader row that allows any tool beyond those two, is bound to a session
or has a delivery, and a digest whose allow-list is not exactly `read,exec,process,memory_get,message`.
The digest is an agent turn pinned to kit's main session (`--session session:agent:kit:main`): the turn runs
in that conversation; its card goes out through the `message` tool and the turn ends with `NO_REPLY` (whether the announce below then stays quiet in this session is checked live, "Verify"). Since issue 896,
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
At 17:00 it always sends a card: the date line, then the decisions, or the single line "Nothing needs you today." when the ledger shows no entry left to ask
and no mail needs you (the line is left off when mail needs you). A run that cannot read
the ledger or the mail tells the crew through Kit's relay; the card never says so. A run that
fails outright raises a failure alert after one failure. The alert goes through kit's
`default` Telegram account to `LIFEKIT_TELEGRAM_CHAT` from the host env file, the same
route as the career weekly alert and the digest's own announce.

**Mail replies.** For each mail line the reader labels `reply`, it ends the
line with `[ref <message id> <thread id> <sender address>]`. The digest turn (no Gmail tool, no
send) writes each such line as one object of its answer to the workflow's input step, which passes it to
`needs_you.py reply` on standard input, so no mail text reaches a shell or a command line. The script checks the ids and the address, refuses a
message already proposed (open or closed), and opens `reply-<message id>`: a proposed reply of a few
lines written from the reader's summary alone, the options `Send` and `Skip`, and a `ref:`
context that the digest never prints. The ask names the address the reply goes to. The
Decide turn prints the proposed words word for word before its question.
The owner answers Send in a Decide turn, answers `<n> A` or gives their own wording; only then does Kit read
the message by id, check the address and thread against it, call `send_gmail_message` in the same
thread (`skills/needs-you/SKILL.md`, "Mail replies"), close the entry and log it. The send goes
only after a Send answer to an `ask_user` naming the address ("Mail gate"), so an answer typed in
chat gets one Send button first. Drafts stay blocked in `compose/openclaw/docker-compose.yml`, and
the `agent-mail-sent` alert pages on every send. A mail that needs a fact the summary lacks gets a proposed question back.
The deploy only runs `reconcile.py --check`: after merge, run `python3 scripts/cron/reconcile.py apply`
as `lifekit` from `/srv/lifekit-stack` to move the reader and digest prompts onto the live rows.

**The digest and the Decide turn.** `skills/kit-cards/card.py digest` builds the digest from the ledger
(`skills/kit-cards/digest.py`), so no model copies a decision's words: at most 10 lines, one line per open
decision, oldest first (at most six, then `+ k more`), a mail reply's line naming the sender and subject, the
FYI, check, watch and mail lines of the run's facts, and one button `Decide (N)` with the callback value
`ny:decide` (`docs/message-format.md`, "Needs-you digest and the Decide turn"). A decision is listed in at most
one digest a day and on three days at most ("Asking a decision once, then daily, then on the Monday card" below). Before noon, when today's brief went out, the run sends nothing (`"send": false`) unless a decision opened after the brief counted its button and no push sent it today (`card.py brief` writes the ids its Decide button counted to `state/brief-ny.json`, before the send, so a brief whose send failed still counts); then it is a second morning message with that list. The 17:00 run always sends, "Nothing needs you today." on an empty day. The morning brief carries its own
`Decide (N)` button, the same `ny:decide`, while the ledger has an open entry that has not moved. `state/ny-card.json` holds the
mail lines the newest digest showed and the decisions it listed and moved, written by `card.py sent --card digest`.
The digest's send says `final: false`, so the run goes on to `card.py sent`: OpenClaw (2026.12.14) ends a run at a
final message send to the run's own chat, and a send that omits `final` is final. From Dec 27 to Jan 1 every digest
the 17:00 run sent ended there, so no asked day and no message id were written.

**Asking a decision once, then daily, then on the Monday card.** Until this rule, every digest listed every open
decision: from Dec 21 to 26 one finance question was carried in 12 digests until the owner answered it on Dec 27,
and the list grew from 1 to 7. Now `card.py digest` sorts the open entries by the days a sent digest listed them,
which `card.py sent` writes into each ledger entry as `asked` (YYYY-MM-DD dates, through `needs_you.py`'s
`record_digest`, under the ledger's lock):

- An entry never listed, or last listed before today, is listed (its line, oldest first, at most six).
- An entry listed earlier today is not listed again; the line `+ k asked earlier today` counts it, and so does
  the `Decide (N)` button, so a tap still asks it.
- An entry listed on 3 days (`ASK_DAYS` in `skills/kit-cards/digest.py`), whose last day is before today, is left
  out, and the printed JSON carries a `file` list with one `file_intake` filing for it. The run files it before the
  send, and `card.py sent` gives the entry a `moved` date. The filing (project `fleet`, fingerprint
  `kit-needs-you-monday-<id>`) names the digest's line for the decision, never a reply's address or proposed words,
  its options, when it opened, the days it was listed and the two ways back. It goes to firstmate's Infinitary
  Inbox for the Monday card.
- A moved entry stays open in `open.json`. The digest, the brief's `Decide (N)` count and the Decide turn leave it
  out; an answer the owner types in Kit's chat still closes it. On the Monday answer, firstmate runs
  `docker exec openclaw-openclaw-gateway-1 python3 /home/node/.openclaw/agents/kit/workspace/skills/needs-you/needs_you.py ask-again --id <id>`,
  which clears `asked` and `moved` so the next digest lists it again and the owner answers it with Decide (a mail
  Send or a calendar Add can go no other way, since the mail gate needs the second prompt), or `close --id <id>
  --answer "<the owner's words>"` when no step follows (a drop or a Skip).

Read an entry's days with `needs_you.py list` (each entry's `asked` and `moved`); a closed line keeps both. The
filing goes through the run's model, so a run that skips the `file_intake` call but still runs `sent` moves the entry
with no filing; `needs_you.py list` shows it with its `moved` date. Undo: revert the pull request and redeploy;
the old `card.py` ignores `asked` and `moved`, so every open decision, moved ones included, is listed in every
digest again.

**Pushing another agent's decision as it opens.** A decision another agent asks Kit for (an A2A ask, origin
`a2a:<agent>`) arrives in `agent:kit:main`, where the owner is not reading, so it used to wait for the next digest:
on 30 December 2026 the finance agent's ask came after the evening digest, and the next message that would have
shown it was the next morning's. Now the `needs-you-push` row (`scripts/cron/manifest.yaml`) sends it to the
owner's Telegram chat a minute or two after `needs_you.py open` (the next minute's gate, then one short turn), as one message: `New decision from <agent>`, one
numbered line per new decision (the digest's line for it), `+ k waiting from before` when older decisions are
open, and the button `Decide (N)` (`ny:decide`), which counts every decision the tap asks. Decisions only:
nothing is sent per tool call, and a subagent's decision, which comes up in Kit's Telegram chat, is asked there
as before.

- The rule is `card.py push` (`push_due` in `skills/kit-cards/digest.py`). An entry is sent when its origin is
  `a2a:<agent>`, no digest or push has listed it (`asked`) and it has not moved, its `opened_at` (the UTC moment
  `needs_you.py open` wrote it) is at most 60 minutes old (`PUSH_WINDOW`), and both that moment and now fall
  between 08:00 and 22:00 Europe/Dublin (`PUSH_HOURS`). An entry opened at night is never pushed: the morning
  brief's Decide button counts it. An entry with no `opened_at` (written before this change, or by `reply` and
  `appointment`) is never pushed.
- The row is gated. Its trigger, `scripts/needs-you-push-gate/gate.js` (installed to `gates/needs-you-push/gate.js`
  in the state dir), runs `card.py push --check` each minute from 08:00 to 21:59 (`* 8-21 * * *`, `--exact`),
  which prints `PUSH idle` or `PUSH wake <ids>` and writes nothing. A quiet tick fires nothing, starts no model
  turn and leaves no run history (OpenClaw keeps trigger schedules at least 30 s apart); any other output throws,
  so the row shows the error and its failure alert fires after 3 failed runs.
- A wake runs one isolated Kit turn on the cron model with `exec` and `message` only. `card.py push` records the
  decisions as asked today (`record_digest`, under the ledger's lock) before it prints the message, and the turn
  sends it with the message tool to the row's own target, then replies `NO_REPLY`. Recording first means a failed
  send loses that one push and never sends it twice; the decision still counts in the next digest and the
  brief's button.
- The push is that day's ask: the 17:00 digest counts it in `+ k asked earlier today`, the 09:00 digest sends
  nothing when the brief counted or a push sent every open decision, and the push uses one of the decision's
  three days.
- Kit answers the asking agent that the owner has it in Telegram (the `needs-you` skill); the owner's answer goes
  back by `sessions_send`, as before.

**Allowance:** a quiet tick costs no model turn. A push is one short turn, not measured yet; the first live push
replaces this line (`openclaw cron runs <id> --limit 5 --json`, `usage` per run).

**Proof:** after the deploy, `scripts/openclaw-proof.sh row needs-you-push` runs the row's copy, which delivers
nowhere ("Proof runs"); with no new decision its gate is quiet and the run is skipped (`trigger condition not
met`). Run it only while `card.py push --check` prints `PUSH idle`: a copy that wakes records the decision as asked,
so its real push would not go. The first A2A decision between 08:00 and 22:00 is the live proof: a Telegram
message a minute or two after the `open`, and the entry's `asked` holds that day. **Undo:** revert the change; the
deploy's apply removes the row, and the old `card.py` ignores `opened_at`.

The tap reaches Kit as `callback_data: ny:decide` in its Telegram chat, a primary session, so it has OpenClaw's
`ask_user` (a scheduled run never does). The `needs-you` skill's Decide steps: `needs_you.py list` by its
absolute path, then for each open decision that has not moved to the Monday card, oldest first, one `ask_user`
call with the context in the question text (a reply's address and an event's time zone stay out of it, so the mail gate sees them only on the second prompt) (a text sent before the call shows only as a status line that is deleted when the turn ends) and one single-select question (`id` `decision`, 2 to 4 options from the ledger, the recommended one first
with ` (Recommended)`, no authored Other option, `timeoutSeconds` 900) and, on `answered`, `needs_you.py close`; a picked `Skip` closes the entry and sends nothing, and typed words that
do not answer the decision close nothing and are handled as a new message.
No answer or a timeout leaves the decision open for the next digest, and Kit never decides
it. A Skip press, where an app shows one, reaches an ordinary question as `no_answer` (OpenClaw's `tools/ask-user.md`, "Timeout and no answer"), so it leaves the decision open too; the Telegram question showed only the options and `Other…`. OpenClaw's tool result after no answer reads "proceed with best judgment", so the skill and Kit's
`AGENTS.md` say it does not apply here. Mail needs two prompts (the owner's choice, LIS-473 `mail_yes = telegram`):
`Send` on a reply (or `Add` on an appointment) closes nothing and sends nothing; Kit asks a second `ask_user`,
`Send this reply to <address>? <the words>`, which names every address the mail goes to; the mail gate keeps
the Send answer for that session within the hour exactly as it does for the app ("Mail gate"), then Kit reads the
message, checks the address and thread, sends once and closes the entry. A wait lasts up to 900 seconds and is
lost when the gateway restarts; the decision then stays open and the next digest raises it again. A button
of a digest sent before this change (`ny:<entry>:<letter>`, `ny:all`, `ny:back`) is answered by the
`needs-you` skill, and so is the old brief's `ny:open`, with "out of date, tap Decide"; neither changes anything.

*Scratch-gateway proof (Dec 27, OpenClaw 2026.12.14, `claude-cli` runtime, a fake Bot API and a fake model,
no owner chat, no model turn, 0 owner prompts):* `mcp__openclaw__ask_user` is found through Claude Code's
tool search; one single-select question went out as one Telegram message with a full-width button per
option plus OpenClaw's own `Other…`; the sentence before the call arrived after the question as a status line
that is deleted when the turn ends, so the context goes in the question text; a tap on the first
button removed the keyboard, edited the message to "Answered: ...", and gave the same turn
`{"status":"answered","answers":{"answers":{"<id>":["<label>"]}}}`. With no tap and the 30 s floor the
result was `{"status":"no_answer"}` with the text "proceed with best judgment". The tool needs a snake_case
question `id`, a header of at most 12 characters (longer is cut) and option labels of at most 64 characters.
The canary (`scripts/agent-canary/agents/kit/cases.json`) holds the Decide tap's exec: `needs_you.py close`
by its installed absolute path runs unasked, the relative path is refused. Live proof after merge: the next
digest's Decide tap asks the first decision with buttons. Undo: revert the pull request and redeploy; the digest then reads as the card did before.

**Appointments.** The reader adds a line `Appointment: <title>, <when> [appt <message id> <start> <end>]`
(Europe/Dublin, an end the mail lacks is one hour on) for each mail that names a date and clock time, and the
digest lists it in its mail section. The digest turn writes each such line as an object of its input-step answer, which the workflow passes to `needs_you.py appointment`
(on standard input, ids and times validated, a mail proposed once) and the ledger gets
`appt-<message id>` with the options `Add` and `Skip`. Only after the owner's yes in Kit's main session does Kit
read the message, check it against the entry and call `manage_event` with `action: create` on the primary
calendar, with no guests and `send_updates: none` (`skills/needs-you/SKILL.md`, "Appointments"). Kit's connector is
at `calendar:full`, the only writing level, and that level also updates, deletes and answers invitations, so
create-only is Kit's rule and not the connector's: `create_calendar`, `manage_out_of_office` and
`manage_focus_time` are blocked by name, and the critical `agent-calendar-write` alert pages on every create,
update, delete or invitation answer (`rules-agent-calendar.yml`; the pinned image logs the action's own name, not
`manage_event`). Operator steps after merge: redo the Google consent with `calendar:full` (`docs/google-mcp-setup.md`,
"Widening the consent"), then run `python3 scripts/cron/reconcile.py apply` as `lifekit` for the new reader and
digest prompts. Until the consent is in, an Add fails at Google, nothing is created, and Kit says so.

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

2. **Install kit's `AGENTS.md`**
   (`/srv/openclaw/config/agents/kit/workspace/AGENTS.md`), whose "Needs you" section
   sends Kit to the `needs-you` skill. The live file is host state and may have
   drifted from the template: [Persona layer check](#persona-layer-check).

3. **Declare the digest and its mail reader:**
   `cd /srv/lifekit-stack && python3 scripts/cron/reconcile.py apply` (as lifekit). The
   schedules live in `scripts/cron/manifest.yaml`: `0 9,17 * * *` Europe/Dublin for the
   digest and `15 8,16 * * *` for the reader; a change to either is a manifest PR, and
   each reader run stays within 90 minutes before its digest, which leaves room for the cron stagger and a wait behind a turn in Kit's main session (08:15 and 16:15: the morning one before the 08:30 brief, the 09:00 digest joining it). The
   same run moves a digest row declared before the reader split onto the new prompt
   and the `read,exec,process,memory_get,message` allow-list. The mail section needs a live Google sign-in: if the
   refresh token is revoked (`invalid_grant` in `docker logs openclaw-google-workspace-mcp-1`),
   redo the consent in `docs/google-mcp-setup.md` first.

**Verify:** `cron show <id>` shows the digest's session target as
`session:agent:kit:main` and its delivery as an announce on channel `telegram`, account
`default`, to the owner chat, and the reader's delivery as none; `cron list --json` shows each row's
`payload.toolsAllow`. That is the stored field only; to see that a run is held to it,
read the reader's next scheduled run, `cron runs <reader id> --limit 1 --sort desc --json` (or the
`cron:<reader id>` session transcript): it called only the two Gmail read tools, and that entry's
`summary` has both marker lines with the mail section between them. Then, within 90 minutes,
prove the digest, `scripts/openclaw-proof.sh row <id>`, which prints what it would send:
against an empty ledger and no new mail "Nothing needs you today." (before noon, after a brief that counted every open decision, nothing). With one entry in `open.json`, the held-back digest has that entry's line and no working notes; its Decide (1) button is not part of the held text, so the next scheduled digest shows it. Run alone, the digest says the mail read last ran at its
time, or has not run yet.

**Mail section rollback:** `openclaw cron rm <reader id>` stops the mail read; the
digest then leaves the mail lines off and tells the crew `the mail read has not run yet`, and the rest
is sent, and the deploy check reports the missing reader row until it is back or the
manifest drops it. To drop the line too, change the digest's prompt in a manifest PR. Never move
the mail read back into the digest row: its main-session turn holds the relay and
`sessions_send`. To change what the Workspace MCP may write (not part of the digest),
change the `WORKSPACE_MCP_PERMISSIONS` / `WORKSPACE_MCP_DISABLED_TOOLS` literals in a
reviewed PR. The prompts live in `scripts/cron/messages/needs-you-digest.md` and
`scripts/cron/messages/needs-you-mail-reader.md`; the deploy after a merge applies a row whose
prompt changed (`reconcile.py apply --since` the last green deploy) and then checks every row, so a
live row that still differs turns the deploy red (see "Cron declarations check").

**Rollback:** `openclaw cron rm <id>` and `openclaw cron rm <reader id>`. The ledger files are kit workspace state and
can stay. Push delivery of these cards to a phone comes with the Control UI's
HTTPS-origin setup, not with this job.

### Kit's relay to Infinitary

Kit sends the owner's words to firstmate, which runs in the Infinitary app on this box, over
one SSH key whose only power is a forced command on the host. It is a pipe: Kit copies the
text into a file and runs one script; it never decides what to send. No words come back
through it: firstmate's questions are cards in the Infinitary app, answered there. Kit's key
also reads `steps`, two numbers a month for the monthly lens review, and `day`, two numbers a day
for the evening journal's fleet lane, and runs `app`, the app's status and the keepalive's
start on demand.

- **Host:** `scripts/kit-relay/kit-relay`, installed root-owned at
  `/usr/local/libexec/kit-relay` by `scripts/kit-relay/install-kit-relay.sh`, which pins the
  `infinitary-axi` launcher (`INFINITARY_AXI`, default `/usr/bin/infinitary-axi`) and the
  keepalive's copy (`APP_WATCHDOG`, default `/usr/local/lib/lifekit/app_watchdog.py`). Five verbs:
  - `note <request-id>`, body on stdin (1 B to 32 KiB of UTF-8 without NUL, not only
    whitespace, refused whole otherwise, exit 65). Runs
    `infinitary-axi note --request-id <id> --source <sender> --json -- <words>` and prints
    the received line, then `{"schema":"kit-relay-note.v1","outcome","id","announced"}`:
    `id` is the Inbox event, `outcome` is `created` or `replay`, `announced` says whether an
    automation rule is listening for it.
  - `receipts [<12-digit cursor>]` reads `infinitary-axi receipts` from where the sender's
    last read stopped (kept under `~/.local/state/lifekit-kit-relay/receipts/`, exit 75
    after 12 s) and prints
    `kit-relay-receipts.v1` with only this sender's request ids: `pending`, the newest 20
    `handled`, and `replies`, which is always empty because the Inbox sends none.
  - `steps [<YYYY-MM>]`, Kit's key only (any other sender exits 64): how many of the fleet's
    steps the Infinitary record closed in that month (default last month) and in the month
    before, months in Europe/Dublin as `lens.py` keeps them. A step is a work task closed as
    done, minus one closed as superseded (handed on to another task, which counts when it
    closes); dropped tasks, the first mate's operations and the owner's decisions are not
    steps. It runs one fixed query, `infinitary-axi api inf:sql:query` over the app's published
    view `v_tasks_v1`, with the client choosing only the month, and prints
    `{"schema":"kit-relay-steps.v1","zone","record_from","months":[...]}`: per month `closed`,
    `merged` (closed by a merged pull request) and `covered`. `covered` is `whole`, `part` (the
    record began inside the month, on `record_from`) or `none` (the month ended before the
    record's first task), and a `none` month's counts are null, never 0. It reads counts
    only, never a title or a key. Exit 75 when the app is closed, its Inbox is off or the
    record refuses the query (a later app that no longer publishes `v_tasks_v1`); the stderr
    line says which. A query the app stops at its 250 ms cap on a panel query (`sql_timeout`)
    is asked again, 0.5 s after each cut, for up to 20 s: what runs past the cap is reading
    the record's pages after the host evicted them from its cache, and the stopped attempt
    leaves them cached, so the next one answers. Past 20 s it exits 75 naming how many times the count
    was cut. Every journal line of `steps` and `day` ends `cuts=<n>` (`journalctl -t kit-relay`),
    a refused read's too (`0` when it was refused before it asked the record), which shows how
    often the app cuts a read, the reads that fail included.
  - `day [<YYYY-MM-DD>]`, Kit's key only: that day (default today, a calendar day in
    Europe/Dublin) as `{"schema":"kit-relay-day.v1","zone","day","cards_answered","changes_merged"}`.
    `cards_answered` counts the cards the owner closed with one of their buttons that day (the
    published view `v_cards_v1` keeps the button's label; a card its author closed or a request that
    ended has none), and `changes_merged` the work tasks closed as merged that day, as `steps` counts
    them. One fixed query over the two views, counts only; exit 64 for a date that is not one, 75
    as for `steps`, which shares its read of the record and so asks again after a cut the same way.
  - `app [status|restart]`, Kit's key only: runs the keepalive ("Infinitary keepalive") as the
    admin account under `env -i`. `status` (the default) prints `lifekit-app-status.v1` in
    TOON: `unit`, `since`, `boot_start`, `last_exit`, `app` (the run's step, `stopped` or
    `unknown`), `last_stop`, `door` (`answers`, `silent` or `unread`), `door_read` and
    `door_silent_since`. `restart` starts a stopped app, turns its boot link on and restarts
    one only while its door is silent, then prints `lifekit-app-restart.v1`: `steps[N]`,
    `reason` and the status after. At most 60 `status` and 6 `restart` asks an hour, counted
    as they start (markers under `~/.local/state/lifekit-kit-relay/app/`). Exit 69 when the
    app ought to run and nothing the keepalive may do starts it (the answer says why), 75
    when the keepalive is not installed, did not answer within 120 s or the hour's asks
    are spent. The journal line names the ask, its exit and its steps.
- **Refusals:** anything else exits 64, including the retired `hold` verb and a home word
  on `note` or `receipts` (there is one Inbox). At most 30 new notes per sender per rolling
  hour (exit 75); a replay is never limited. When the app is closed or its Inbox is off, the
  verb exits 75 and keeps nothing, so the caller sends the same request id again later.
  `infinitary-axi` runs under `env -i`, so nothing the client sends reaches it. Each note
  and refusal is logged with tag `kit-relay` (`journalctl -t kit-relay`).
- **Senders:** each authorized key names its sender in `command=`; nothing the client sends
  picks it. The sender fixes the request-id prefix, the rate bucket, the Inbox `source` and
  the `receipts` view:

  | Key's `command=` argument | Request ids | Inbox `source` |
  | --- | --- | --- |
  | none (Kit) | `kit-*` | `kit`; `kit-held-*` is `kit-held` (held items, own bucket) |
  | `dashboard` | `dash-*` | `dashboard` |
  | `finance-sentry` | `fs-*` | `finance-sentry` (no key since finance-sentry dropped problem reports; its errors go to the tracker, "Error tracker and its door") |
  | `openclaw` | `oc-*` | `openclaw` |
  | `devclaw` | `dc-*` | `devclaw` |
  | `errors` (error-door's key, `scripts/errors-relay/install-errors-relay.sh`) | `err-*` | `errors` |
  | `expiry` (no key: the admin account's own `lifekit-expiry-inbox.timer` runs the relay, `docs/secrets-runbook.md` "Credential expiry") | `exp-*` | `credential-expiry` |
  | `deploy` (no key: the admin account's `lifekit-host-steps-inbox.timer` runs the relay, "Deploy ends needs host step") | `dep-*` | `deploy` |
  | `vault-audit` (no key: the admin account's `lifekit-vault-audit-inbox.service` runs the relay, "Weekly vault audit (host timer)") | `va-*` | `vault-audit` |
  | `scout` (no key: the admin account's `lifekit-scout.service` runs the relay for the scout's alerts, `scripts/scout/README.md`) | `scout-*` | `scout` |

- **Key:** `/srv/lifekit-secrets/kit-relay/` (`id_ed25519`, pinned `known_hosts`,
  `ssh_config`), mounted read-only into the gateway at `/run/lifekit/kit-relay`. The
  authorized_keys line carries `restrict` (no PTY, forwarding or agent),
  `command=` and `from="172.16.0.0/12"` (the docker bridges only, so a copied key is
  useless off the box). The gateway reaches the host as `host.docker.internal`
  (`extra_hosts: host-gateway` in `compose/openclaw/docker-compose.yml`).
- **Skill:** `skills/secondmate-relay` (`SKILL.md` + `relay.sh`), installed into Kit's
  workspace by the deploy (`scripts/ensure-skills.sh`). The request id is
  `kit-<UTC yyyymmdd>-<sha256(body)[:16]>`, so a retry of the same text the same day is
  a replay of the same note, never a second one.

The key reaches firstmate as the owner: any process in the gateway that can read it can
send a note. `from=`, the verbs, the rate limit, the `kit-` request ids, the Inbox `source`
and the log line bound that; they do not close it.

A note's words are not private from the box's own accounts. `infinitary-axi note` takes them
as an argument only, so they sit on the command line of `timeout`, the launcher and its `curl`
for as long as the note is in flight (up to 15 s), and `/proc` here has no `hidepid`: any local
account, the CI runner's included, can read them in `/proc/<pid>/cmdline`. This goes away once
the command can read the words from stdin or a file and the relay uses that.

The Inbox is off until the owner turns it on in the Infinitary app (Settings, Integrations),
and it answers only while the app is running as the admin account (`ADMIN_USER`, the account
whose `authorized_keys` holds these keys). Until both hold, every note exits 75.

**Install or re-install** (operator step, root; re-run after a change to `kit-relay`).
`--print` renders the same copy to stdout without root, to diff against the installed one
first. `FM_HOME`, `FLEET_POLICY`, `TASKS_AXI` and `DECIDE_HOME` are no longer settings and
are refused.

```bash
sudo bash /srv/lifekit-stack/scripts/kit-relay/install-kit-relay.sh
```

**First key**, once per host, run as the admin account:

```bash
ADMIN_USER=<admin account>

# 1. Key, pinned host key and client config, readable by the gateway's uid 1000.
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

# 2. Authorize it for the admin account (append, never replace).
printf 'restrict,command="/usr/local/libexec/kit-relay",from="172.16.0.0/12" %s\n' \
  "$(sudo cat /srv/lifekit-secrets/kit-relay/id_ed25519.pub)" >> ~/.ssh/authorized_keys

# 3. The skill into Kit's workspace (as lifekit; the deploy runs it too).
sudo -u lifekit bash /srv/lifekit-stack/scripts/ensure-skills.sh

# 4. Kit's skill allowlist. agents.entries.kit.skills replaces the defaults and a
#    config patch replaces arrays, so derive the whole list from the live file.
#    Skip this step when step 3 reported kit as unfiltered (no skills list): every
#    skill is already allowed.
G=openclaw-openclaw-gateway-1
docker exec "$G" node -e 'const c=require(process.env.OPENCLAW_CONFIG_PATH);const s=c.agents.entries.kit.skills;if(!Array.isArray(s))process.exit(1);if(!s.includes("secondmate-relay"))s.push("secondmate-relay");process.stdout.write(JSON.stringify({agents:{entries:{kit:{skills:s}}}}))' > /tmp/kit-skills.patch.json
docker exec -i "$G" openclaw config patch --stdin --dry-run < /tmp/kit-skills.patch.json
docker exec -i "$G" openclaw config patch --stdin < /tmp/kit-skills.patch.json
```

The skill watcher picks up the new `SKILL.md`. If Kit does not see it, force-recreate
the gateway (`docker compose -p openclaw --env-file /srv/lifekit-secrets/env/openclaw.env -f
docker-compose.yml up -d --force-recreate openclaw-gateway` in `compose/openclaw/`).

**Verify** from inside the gateway, with the app running and its Inbox on. The smoke note
prints `"outcome":"created"` and shows as an event in the Infinitary Inbox:

```bash
S=/home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh
printf 'relay smoke test - ignore\n' > /tmp/s.txt && docker cp /tmp/s.txt "$G":/tmp/s.txt \
  && docker exec "$G" sh "$S" note /tmp/s.txt
docker exec "$G" sh "$S" receipts
docker exec "$G" sh "$S" steps   # kit-relay-steps.v1, last month and the month before
docker exec "$G" sh "$S" app     # lifekit-app-status.v1: unit: active, door: answers
docker exec "$G" ssh -F /run/lifekit/kit-relay/ssh_config relay 'id'   # refused, exit 64
journalctl -t kit-relay --since -5min
```

**Failures Kit reports:** host or sshd down gives `ssh` exit 255 within
`ConnectTimeout` and nothing is saved, so a retry of the same text is safe.
`Permission denied (publickey)` (line removed, `from=` mismatch, key perms) and
`Host key verification failed` (host key changed; update the pinned `known_hosts`) need
the operator. Exit 75 is the app closed, the Inbox off or the hourly bucket; the stderr
line says which. After a 75 that says Infinitary is not open or did not answer, Kit runs
`relay.sh app restart` once and sends the same note again only when it started the app.

**Rollback:** delete the authorized_keys line, `sudo rm -r /srv/lifekit-secrets/kit-relay`
and `/usr/local/libexec/kit-relay`, re-apply Kit's old skills list, and remove the skill
folder from Kit's workspace. The mount and `extra_hosts` can stay: an empty directory
gives the gateway nothing.

#### Dashboard sender (proposal box)

The dashboard can queue a `proposal:` or `task:` note for firstmate while Claude quota is
exhausted (Kit shares that login, so its relay cannot run then). It is a second authorized
key on the same root-owned forced command, not a second script. A note or `receipts` that
names a home is refused (exit 64), which includes lifekit-dashboard's older
answer-a-decision path (the retired decision contract's `POST /decision`).

- **Key:** `/srv/lifekit-secrets/dashboard-relay/` (`id_ed25519`, pinned `known_hosts`,
  `ssh_config`, the same shape as `kit-relay/`), mounted read-only into the dashboard
  container at `/run/lifekit/dashboard-relay` (the mount lives in lifekit-dashboard).
- **Operator step** (once per host): repeat "First key" step 1 with `dashboard-relay` in
  place of `kit-relay` and `-C dashboard-relay@dashboard`, and `IdentityFile` /
  `UserKnownHostsFile` under `/run/lifekit/dashboard-relay/`. Authorize it:

  ```bash
  printf 'restrict,command="/usr/local/libexec/kit-relay dashboard",from="172.16.0.0/12" %s\n' \
    "$(sudo cat /srv/lifekit-secrets/dashboard-relay/id_ed25519.pub)" >> ~/.ssh/authorized_keys
  ```

- **Rollback:** delete that authorized_keys line and `sudo rm -r /srv/lifekit-secrets/dashboard-relay`.
  Kit's relay is untouched.

#### openclaw sender

The gateway's intake door hands a development-class problem over as a note with an `oc-*`
request id ("Intake door"), which reaches the Inbox with source `openclaw`. It is a fourth
authorized key on the same root-owned forced command.

- **Key:** `/srv/lifekit-secrets/oc-relay/` (`id_ed25519`, pinned `known_hosts`,
  `ssh_config`, the same shape as `kit-relay/`), mounted read-only into the gateway at
  `/run/lifekit/oc-relay` by `compose/openclaw/docker-compose.yml`.
- **Operator step** (once per host). The deploy cannot do it (no sudo, and the line goes into
  the admin account's `authorized_keys`), so every deploy goes red with `gateway relay: the
  gateway cannot reach kit-relay` until it is done (`install-oc-relay.sh --check`). One root
  command, re-runnable:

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

  Verify with `docker exec -i "$G" ssh -F /run/lifekit/oc-relay/ssh_config relay 'note oc-smoke-<day>' <<< 'relay smoke test - ignore'`
  (outcome `created`), and `... relay 'note kit-x' </dev/null` is refused, exit 64.
- **Rollback:** delete that authorized_keys line and `sudo rm -r /srv/lifekit-secrets/oc-relay`
  (every deploy then goes red again until the installer is re-run). The other relays are
  untouched.

#### connector sender

memory-mcp sends the chat apps' notes as `cn-*` request ids with source `connector`,
its own rate bucket and receipts view, over a key of its own
(`scripts/mcp-relay/install-mcp-relay.sh`). Its setup and rollback are in "memory-mcp
(the chat apps' connector)".

#### errors sender

error-door sends one `err-<project>-<issue>-<reason>` note per new or returning problem, with
source `errors`, its own rate bucket (30 notes an hour; past it the relay answers 75 and the
door keeps the note) and a key of its own (`scripts/errors-relay/install-errors-relay.sh`).
Its setup and rollback are in "Error tracker and its door".

#### Kit as the owner's line to firstmate (note, hold, receipts)

Kit's `secondmate-relay` skill is how the owner reaches firstmate without opening the app.

- **Client** (`skills/secondmate-relay/relay.sh`): `note <body-file>`, `hold <item-file>`
  (a note with a `kit-held-*` request id) and `receipts`, none with a home word. `note` also
  takes the envelope flags and prints a receipt ("Envelope and receipt"). Any other verb,
  `status` included, is refused with exit 64: the fleet status verb went with the fleet
  publisher.
- **Rules** (`SKILL.md`): an ask another agent made of Kit, an answer to a Needs-you card,
  or an edit to another agent's instructions is relayed only as his reply on his own turn:
  `task: <his words verbatim>` plus one `> context: <the pending ask or card question>
  (repo: <repo>)` line (the skill's "relayed ask"), and OpenClaw files no GitHub issue for
  any ask. Tasks and proposals keep their `task:`/`proposal:` prefix. A question firstmate
  has for the owner is a card in the Infinitary app: Kit sends no `answer` or `confirm` note
  for it. Kit never calls `start_google_auth` (its link redirects to localhost and leaves a
  pending sign-in); on a Google sign-in failure it says so once and points at
  `docs/google-mcp-setup.md` steps 6-7. Nothing is sent from a cron, a heartbeat or any turn
  but his own message (the PC handoff below is the one send he does not spell out); a refused
  call is reported verbatim and not retried.
- **Digest:** the 09:00 and 17:00 `needs-you-digest` (`scripts/cron/manifest.yaml`) sends the
  open ledger entries as a list with a Decide button ("The digest and the Decide turn"), with the mail lines
  `needs-you-mail-reader` wrote 45 minutes earlier, when mail arrived; before noon, after the brief, with nothing open and
  nothing else for the owner it sends nothing. Run
  `python3 scripts/cron/reconcile.py apply` as `lifekit` to converge the live row; a cron
  turn sends no note.
- **Morning brief:** the 09:30 `today-brief` row is declared in `scripts/cron/manifest.yaml`
  with `create: false`, so `reconcile.py` checks and converges its prompt without creating
  it. The repo owns its gym step (`gym.py plan`, "Kit and wger"), its lens block ("Kit's lens routines") and its Google rule: the brief makes the real calendar and mail calls on
  every run, with the tool server's own argument names (`page_size`, `calendar_id`), and
  tells the crew, never the owner's message, when a source fails ("Kit's morning message"): the
  rule's wording ("sign-in expired", "unavailable") is the failure line the relay note carries. The retired Fleet step, its
  outcome and problems lines and its fleet sentence are taken out, and the "If calendar,
  mail, deadlines-within-7-days and non-bot PRs are all empty, reply exactly NO_REPLY."
  sentence is restored. **Operator step after a deploy that changes the brief:** as
  `lifekit`, from `/srv/lifekit-stack`, run `python3 scripts/cron/reconcile.py apply`, then
  `python3 scripts/cron/reconcile.py --check`. Until apply runs, the deploy's check is red on
  the live row.
- **Kit's `AGENTS.md`** is live host state, installed by hand
  ([Persona layer check](#persona-layer-check); no restart, Kit reads it on its next
  session). The relay-only door (no `gh issue create` for build asks) is its "Dev work"
  section; the answer and digest rules are in the `needs-you` skill, which the deploy
  installs.
- **Handoff to the PC:** Kit's "Anything else" section uses the signed-in browser
  ("The signed-in browser") for logged-in sites; desktop apps and files on the PC always go to firstmate,
  as does a site the browser refuses. For a sign-in, code or pay step in the browser, Kit requests sign-in, or for a CAPTCHA asks the owner to use the dashboard's Desktop panel. Kit says it is handing off, sends `task: <his words verbatim>`
  and replies with the relay's result line.
  It does not hand off what it can do itself or what it is merely unsure about, and only
  the owner's own message triggers it: the relay's cron and heartbeat ban stays.
- **Deploy:** `sudo -u lifekit bash /srv/lifekit-stack/scripts/ensure-skills.sh`
  (copies `SKILL.md` and `relay.sh` with the other declared skills; no gateway restart).
- **Rollback:** revert the skill and re-run `sudo -u lifekit bash /srv/lifekit-stack/scripts/ensure-skills.sh`. Notes already sent stay
  in the Inbox.

#### Kit's chat replies keep the card shape

Every Kit message, a free-form chat reply included, follows the card's rule: the answer first, at most 10 lines,
details only when the owner asks, no working notes (`docs/message-format.md`, "Kit chat replies"). Kit carries it as
the persona block `reply-shape`, which also tells a scheduled run to write no text before or between its tool calls,
since the run's announce sends every text of the run joined, and the block `reply-format`: bullets by default, a
bold answer line and up to 5 short bullets.

- **One source:** `defaults/agents/shared/reply-shape.md`, between its `lifekit:reply-shape` marker lines,
  spliced by `scripts/ensure-dev-problem-block.sh` into Kit's `SOUL.md` only. Where the markers are absent, it
  replaces in place the "2. Budget: ≤75 words ..." line of Kit's "Answer shape" section, which it extends, so the
  file stays under the persona layer check's 8,192-byte cap ([Persona layer check](#persona-layer-check)).
  `defaults/agents/shared/reply-format.md` replaces the "6. Format: ..." line of the same section the same way.
- **Working notes:** `platform.patch.json` pins `channels.telegram.streaming.mode` to `progress`, so a sentence
  before a tool call is only the headline of a status draft, deleted when the reply lands. A scratch gateway
  showed `off` gluing it into the reply.
- **Check before it goes out:** the gateway image's Claude Code Stop hook
  (`compose/openclaw-gateway/managed-settings.json`, baked to `/etc/claude-code/managed-settings.json`) runs
  `skills/kit-cards/card.py stop` from Kit's workspace at the end of every turn of every agent. Only Kit's reply to
  the owner's own message is checked: a card fault, more than 10 lines, or more than 75 words when the owner did
  not ask for "detail", "deep dive" or "why" sends it back once for a rewrite, and OpenClaw delivers only the
  rewrite. A turn the check cannot read stops as it is, and so does any turn while Kit's workspace lacks the
  script: the hook ends in `|| true`, because Claude Code reads exit 2 (Python's for a missing script) as a block.
- **Check after:** the daily unrouted check ("Daily unrouted check", **Shape**) files each Kit session of a day with a
  delivered message over 10 lines or opening with working notes.

No operator step: the deploy installs the blocks and runs `--check` ("The deploy installs it" below), rebuilds
the gateway image with the hook when `managed-settings.json` changes, and the platform patch applies without a
gateway restart. **Verify:** `grep -c 'lifekit:reply-shape:begin\|lifekit:reply-format:begin'
/srv/openclaw/config/agents/kit/workspace/SOUL.md` prints 2, and the Answer shape section holds no second budget
or format line. `docker exec openclaw-openclaw-gateway-1 python3
/home/node/.openclaw/agents/kit/workspace/skills/kit-cards/card.py stop </dev/null; echo $?` prints `0` (a
`card.py` without the check prints its usage and `2`). A proof turn (`scripts/openclaw-proof.sh turn --agent kit
...`, "Proof runs") that drafts a long answer prints the rewrite, and its Claude transcript holds a "Stop hook
feedback:" record. **Rollback:** revert in git. The next deploy rebuilds the image without the hook and puts the
older `reply-shape` block back, but leaves the `reply-format` block, which the reverted script no longer knows:
replace the text between and including its two marker lines with the format line it replaced, "6. Format: bold
the answer line at most; bullets only for 3+ parallel items; no headers or tables in chat."

#### Development-class problems: file and carry on

The owner is never the messenger. Every OpenClaw agent with a door carries the same persona block,
"Development-class problems": on a defect in a fleet app or tool, a data source or tool that
keeps failing, or a gap in a repo it does not own, the agent files the problem through the
intake door (`file_intake`, "Intake door" below), says so once in one line of
its own output, degrades and carries on, and never waits for the fix and never messages the
owner about a failure. It names the repo's project when the owner is obvious and uses `fleet` when
not. A failed filing is stated in the same line, never relayed. This is
not a notification channel and adds no rule. For one failure the gateway does this itself: an exec
call OpenClaw denies in a cron run is filed by the intake door, and OpenClaw's fix list is kept out
of the run's message ("Exec denials in scheduled runs").

- **One source:** `defaults/agents/shared/dev-problems.md`. It reaches every prompt through
  OpenClaw's Agent Guidance plugin ("Shared agent guidance" below), not a copy in each `SOUL.md`
  (the marker lines the file carries are not part of the text the plugin reads).
  `scripts/ensure-dev-problem-block.sh [agent-id ...]` now removes the old copy from each
  workspace's `SOUL.md` (all of `agents/*/workspace` when no id is given, less the agents with no
  door, see "Agents with no door" below): it deletes the text between the markers and touches nothing
  else. Re-running converges; `DRY_RUN=1` reports without writing; a missing `SOUL.md` or a lone,
  repeated or reversed marker leaves that file alone and makes the exit code 1 after the others finish.
  `ledger-persona.py check` still exempts the block's devclaw mention, which matters only for an
  old copy in Ledger's `SOUL.md` before the deploy removes it, and flags a devclaw handoff anywhere else.
- **The deploy installs it:** the OpenClaw post-up phase (`scripts/deploy-openclaw.sh`) runs the
  script for every workspace after the agent installs, then runs it with `--check`; a failed
  install or a retired block still present after it fails the deploy (output above the red line). A
  box with no agent workspace skips with a note.
- **Learnclaw:** the deploy rewrites its `SOUL.md` from git (`ensure-agents.sh`, "Agent
  declarations check"), which then re-applies the blocks that remain, before the deploy's own run above. The other agents' templates
  in `defaults/agents/<id>/workspace/` stay hand-copied, as with the answer-shape section.
- **Externally blocked:** an item that waits on someone outside the fleet is a blocked item,
  never a message. A filing that waits on such a party names it in `file_intake`'s `blocked_on`,
  which the door writes as a `blocked_on:` line of the Inbox event.
- **The door:** `file_intake` is the intake door ("Intake door" below), which installs its
  tool in the allow lists, files the problem as an Infinitary Inbox event and spools a hand-off
  it cannot send; a repeat of the same project and fingerprint is the same event for the rest of the UTC day. Check by filing one test intake from the main agent and reading the receipt it
  returns.
- **Week sheet:** the line counting items routed and resolved without the owner against items
  that reached the owner is drafted by firstmate in the vault, not produced by this repo.

The deploy installs the block ("The deploy installs it" above). The one operator step, once per
host: install Kit's `AGENTS.md`, whose "Dev work" section carries the devclaw rule
([Persona layer check](#persona-layer-check)). Ledger's own persona
still tells it to hand build work to Kit with `sessions_send`; that line moves to this route by a finance-sentry `agent/ledger` change and a
`PIN` bump. **Verify:** `grep -c 'lifekit:dev-problems:begin' /srv/openclaw/config/agents/*/workspace/SOUL.md`
prints 0 for every agent (the block left `SOUL.md`; "Shared agent guidance" has the check that it
reaches the prompt). **Rollback:** revert the change in git; the reverted script puts the three blocks back into each `SOUL.md`.

#### Shared agent guidance

The three blocks every agent with a door reads (development-class problems, agent-to-agent envelope,
owner-ask receipts) reach its prompt through OpenClaw's own Agent Guidance plugin (OpenClaw docs,
"Agent Guidance"), and the owner's profile through `agents.entries.<id>.sharedUserDir`, in place of one
copy of each in every workspace.

- **Guidance:** `defaults/agents/shared/{dev-problems,a2a-envelope,receipts}.md` are copied, minus their
  marker lines, by `scripts/ensure-agent-guidance.sh` into `/srv/openclaw/guidance`, which the gateway mounts
  read-only at `/home/node/agent-guidance` (`compose/openclaw/docker-compose.yml`). The plugin entry is in
  `platform.patch.json` (`plugins.entries.agent-guidance`: `config.directory`, `config.agents`, `config.append`,
  and the two `hooks` permissions its prompt hook needs). The plugin takes 1 to 8 files of at most 16 KiB each
  and one agent list for all of them; it reads the files once at registration, so the script runs
  `openclaw plugins reload agent-guidance` when a file changed and the plugin is enabled, and `--check` (run
  by the deploy after the platform patch) fails the deploy when the plugin is not enabled and loaded. It is not a
  fail-closed gate, like the words it carries: a file that fails to load leaves the agents without the blocks.
- **Who gets it:** the agents with a door, `kit`, `career`, `finance` and `learnclaw`; the reader has none, as
  before (`test_agent_guidance.py` keeps the list equal to the agents whose definitions leave a door open).
  A block only some of those agents use stays in their own `SOUL.md`: `standing-intents` (Kit and Ledger) and
  `reply-shape` and `reply-format` (Kit), because the plugin has one agent list for all its files.
  A new block for every agent joins `defaults/agents/shared/`, the script's file list and `config.append`
  (`test_agent_guidance.py` fails when they differ).
- **Profile:** `install-workspace-pointers.sh` writes the vault's profile page into `/srv/openclaw/user/USER.md`
  (mounted read-only at `/home/node/openclaw-user`), and every shipped agent entry carries
  `sharedUserDir: /home/node/openclaw-user`, which the agent declarations' `apply` sets on a live entry that lacks it
  (`scripts/agents/reconcile.py`, as it sets `tools.fs.workspaceOnly`) and `--check` compares.
  OpenClaw reads it on every turn in place of the workspace `USER.md`, which it then ignores; the old copies in the
  workspaces are stale and harmless, and nothing rewrites them.
- **Light-context cron rows:** `--light-context` skips every workspace bootstrap file, `SOUL.md` and
  `USER.md` included, so a row never carried the persona blocks or the profile before. It carries the guidance
  blocks now, which the plugin adds to the system prompt; the profile stays out of such a row, as before.
- **Proof:** `scripts/guidance-probe/run.sh` starts a scratch gateway from the image (no network, no live state),
  applies the shipped entries and runs a Claude CLI turn and a light-context cron row per agent against a mock
  model API; `verdict.py` reads each request and names every block an agent's prompt lacks (`MISS <block> <agent>
  <kind>`), or shows twice. The bump rehearsal (`scripts/rehearse-openclaw-bump.sh`) runs it against the candidate image and is red on a miss; run it by hand after a change to a block: `GUIDANCE_PROBE_OUT=<dir> scripts/guidance-probe/run.sh`.
- **Operator step on first deploy:** none: the deploy creates both folders, recreates the gateway for the new mounts and
  applies the patch. **Rollback:** revert the change; the three blocks then return to each `SOUL.md` with the reverted script.
  The reconciler never removes a key, so also unset `sharedUserDir` on the five agents
  (`docker exec <gateway> openclaw config unset agents.entries.<id>.sharedUserDir` for kit, career, finance, learnclaw and
  reader): an agent still pointed at the shared folder runs with no `USER.md` once that file goes. The reverted
  pointers script writes each workspace `USER.md` again on the next deploy. The two folders and the workspaces' old `USER.md` copies can stay.

#### Agent-to-agent envelope and ack

Agent-to-agent messages (`sessions_send`) are a door like any other: one envelope in, one receipt
back. The rule is "Envelope and receipt at every door" in `docs/platform-contract.md` ("Queue
rules"); this repo carries it into the persona of every agent with a door and does not restate it.

- **One source:** `defaults/agents/shared/a2a-envelope.md`, delivered by the Agent Guidance plugin like the block above
  ("Shared agent guidance"); `scripts/ensure-dev-problem-block.sh` removes an old copy from a `SOUL.md`.
  `scripts/tests/test_agent_guidance.py` asserts the envelope fields and the ack text.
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
(`file_intake`, "Intake door") and the agent-to-agent envelope to Kit; when a door fails the agent files the failure
itself in the intake store and never hands the item back to the owner. This is gap G1 of vault
decision 0019, at the persona level.

A reminder an agent keeps for itself stays a `for kit:` or `for me:` line in its daily note, unfiled.
One with a date also gets a one-shot row from the agent's `automations` tool in the same turn, at 09:30
that day in the owner's timezone, and the line names it: `(cron: <name>)`. The note alone never comes
back on that date: OpenClaw loads daily notes only on a bare `/new` or `/reset` (its "Memory" docs),
`evening-plan-note` writes the next note's Open items from deadlines and open calls only, and
`today-brief` reads only the note's Plan block. A Kit promise of 2026-12-27 to check for a reply by
2027-01-03 lapsed that way, dropped from the next two notes with no row behind it. A row Kit makes in a
conversation is saved on the cron model ("Cron model pin") and records that conversation's session key, so
when it is on another model the cron declarations check lists it as a `note` and `apply` never edits it
("Cron declarations check"); the row removes itself once its run succeeds.

- **One source:** `defaults/agents/shared/receipts.md`, delivered by the Agent Guidance plugin like the two blocks
  above ("Shared agent guidance"). Ledger's `ledger-persona.py check` exempts this block's devclaw mention in an old
  copy, as it does the dev-problems block; the deploy removes the copy from Ledger's `SOUL.md`.
- **Drift check:** `scripts/ensure-dev-problem-block.sh --check` writes nothing and exits 1 when
  any workspace (all of `agents/*/workspace`, so an agent defined later is covered) still holds one of the three
  retired blocks, lacks a remaining block it is listed for, holds a different text between its markers, has no
  `SOUL.md` or has a marker problem; each failing block is named on stdout as `present`, `missing` or `differs`.
  The deploy runs it right after its install ("Development-class problems: file and carry on", "The deploy
  installs it").
- **Agents with no door:** an agent whose `defaults/agents/<id>/agent.json` denies the devclaw
  intake tool and ships `tools.agentToAgent.send: []` (today the reader) can
  reach neither door and answers in a parseable format, so the plugin's agent list leaves it out and
  the script skips it (`no door reachable` on stdout). `ensure-agents.sh` rewrites
  its `SOUL.md` from git on each deploy. An agent listed in the plugin's `config.agents` gets the blocks
  from the plugin; one outside that list (for example one with no definition in the repo) gets none of
  the three, and the script strips any old copy from its `SOUL.md`.
- **The doors:** the agent-to-agent allow list (#683, "Agent declarations check") and the intake
  door ("Intake door", #686), which cannot refuse: a hand-off that fails is spooled and filed
  later, so the failure is never the owner's to carry.

No operator step: the deploy installs the block and runs `--check` ("The deploy installs it"
above).

**Verify:** `--check` exits 0, `scripts/ensure-agent-guidance.sh --check` exits 0 and
`scripts/guidance-probe/run.sh` prints no `MISS`. Then ask Kit for something
reversible and confirm the same reply carries a receipt id and no "saved for later".
**Rollback:** see "Shared agent guidance".

#### Standing intents carry an end date

Every standing intent Kit or Ledger creates ("when X comes up in our chat, remind me", the `intent` tool) has
an end date, so nothing self-started runs forever (issue #698). Kit and Ledger carry the persona
block "Standing intents: every one has an end date": the agent passes `expiresAt` on every create,
using the date the owner gave or, when none was given, 90 days from creation (the default picked in
#698, equal to OpenClaw's own `DEFAULT_INTENT_EXPIRY_MS`, so it never asks); the reply names the
date. Past it the gateway stops firing the intent (its matcher rechecks expiry on every turn and
its maintenance moves the row to `expired`). Renewing is one line to the agent that owns the
intent, "renew <intent> [until <date>]": the `intent` tool has no update action, so the agent
creates it again with the same description, triggers and scope and the new date, then cancels the
old one if it is still active.

**What fires one:** a chat message. OpenClaw matches intents on user-triggered turns that have a
channel, by keyword (every word of at least one trigger must be in the message, as whole words).
Scheduled runs and webhooks never reach the matcher; the watch list below covers them by naming a
matching intent in the message the run already sends. An intent's default scope is the chat channel
and the sender that created it.

- **One source:** `defaults/agents/shared/standing-intents.md`, between its
  `lifekit:standing-intents` marker lines, spliced by `scripts/ensure-dev-problem-block.sh` into
  the `SOUL.md` of `kit` and `finance` only. It replaces in place the one-line standing-intent
  rule (ruling C-02, 2026-11-15) those two files held by hand, and carries that line's text, so
  `--check` covers it like the other blocks.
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

#### The watch list: standing intents in scheduled runs

OpenClaw matches a standing intent only on a user chat turn: memory-core's prompt hook returns
early for any other trigger, a cron run included. So new mail, a calendar entry or a finance event
that a scheduled run finds never fires one. The runs that read those get the owner's live intents
as a watch list instead, and name a match in the message they already deliver.

- **The list:** `scripts/standing-intents/watch.py` reads every agent's own store
  (`/srv/openclaw/config/agents/<id>/agent/openclaw-agent.sqlite`, table `standing_intents`),
  opened read-only, and prints each intent that can still fire (`pending`, `armed` or `fired`,
  before its end date), soonest end date first, at most 20: its triggers, its text, whose it is
  (Kit, Ledger) and its end date. Its header carries the one matching rule: an item matches when
  one thing the run read holds every word of one of its triggers, in any letter case, as whole
  words (OpenClaw's own keyword rule), and each match is one line
  `Watch: <the item's text> (<what matched>)`, at most 3 in a message. The first line says what
  follows: `WATCH none`, `WATCH list`, or `WATCH fault: <why>` (exit 1) when a store cannot be
  read or no store has the table.
- **Kit's today brief:** the repo owns one marked block of the owner's prompt
  (`<<WATCH-LIST` ... `WATCH-LIST>>`, `scripts/cron/messages/today-brief/watch-block.md`). After
  step 5 the brief runs the script and checks the calendar, all the mail it read (the mail it
  leaves out as not actionable too), the deadlines and the pull requests. Watch lines are the
  message's Watch line ("Kit's morning message"), and a message with one is sent where the brief would
  otherwise reply `NO_REPLY`. A failed watch list shows no line in the message; the crew hears of it
  through Kit's relay.
- **The needs-you digest:** its workflow runs the script (the copy under `gates/watch-list/`) and the digest turn checks the lines of the mail
  reader's mail section; the Watch lines, or the one `Watch list unavailable:` line, close the
  digest. The mail reader does not check: its row holds only the two Gmail reads, and OpenClaw
  builds a trigger script's tools from the row's same allow list, so no gate on that row can run
  the script, and adding `exec` would let the turn that reads untrusted mail run the door script.
  Mail the reader counts only as noise is still checked by the next today brief, which reads a
  day of mail itself.
- **Ledger's pulse:** `scripts/finance-pulse-gate/gate.js` adds the list to every wake reason;
  step 9 of `scripts/finance-pulse.md` checks the events step 1 judges and the coverage changes
  step 7 reads, and a Watch line is reason enough to send. A list it cannot read becomes one
  `Watch list unavailable:` line and never blocks or fails the wake.

Limits. The model applies the keyword rule, so there is no embedding match. The script writes
nothing and spends no fire, so the chat matcher's fire count and cooldown stay as they are, and a
scheduled run names a match each time it reads a matching item, until the intent ends or is
cancelled. Channel and sender scope are not applied: every run sees every agent's intents.

**The deploy installs it:** `scripts/deploy-openclaw.sh` copies the script to
`/srv/openclaw/config/gates/watch-list/watch.py` on every OpenClaw deploy, path gate or not
(`watch_list_install` in `scripts/lib/deploy-common.sh`), once the state dir holds agents.
The brief's block, the digest and pulse prompts and the pulse gate are cron rows, so after the
merge the deploy's cron declarations check reports the three rows as drift until
`python3 scripts/cron/reconcile.py apply` runs as `lifekit` in `/srv/lifekit-stack`
(`--check` first; "Cron declarations check").

**Verify:** `docker exec openclaw-openclaw-gateway-1 python3 /home/node/.openclaw/gates/watch-list/watch.py`
prints `WATCH none` or the list, and `reconcile.py --check` reports the three rows clean. Then
read the next today brief, digest and woken pulse run (`openclaw cron runs <id> --limit 1 --sort desc --json`):
each ran the script, or for the pulse the wake reason carries the list.
**Rollback:** revert the change and run `reconcile.py apply`, which restores the digest and pulse
prompts and the pulse gate. Apply never removes a block the manifest no longer declares: take the
text between and including the two `WATCH-LIST` marker lines out of the today brief's prompt with
`openclaw cron edit <id> --message`.

### Kit's workout log

Kit logs a gym session from one typed or spoken line and confirms it in one line, and answers
"what did I do last <lift>". It sends no scheduled nudge: the gym-day 21:00 `workout-nudge` row
was retired (decision D3a, issue 840; "Retired cron rows").

- **Record:** wger is the one workout record (owner ruling 2026-12-02, issue 848). The skill
  writes a session with `wger.py log-write`, reads it back and the last lift with
  `wger.py logs`, and corrects one with `wger.py log-delete`. There is no `workout-claw` CLI
  in the gateway image and no `~/.workout-claw` mount; the old store is retired as below.
- **Skill:** `skills/workout-log` (`SKILL.md`, `wger.py`, `gym.py`), installed into kit's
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
G=openclaw-openclaw-gateway-1
# 1. The skill into kit's workspace (the deploy runs it too).
bash /srv/lifekit-stack/scripts/ensure-skills.sh

# 2. Kit's skill allowlist, derived from the live list as in "Kit's relay to Infinitary"
#    step 5. Skip it when kit has no skills list (unfiltered).
docker exec "$G" node -e 'const c=require(process.env.OPENCLAW_CONFIG_PATH);const s=c.agents.entries.kit.skills;if(!Array.isArray(s))process.exit(1);if(!s.includes("workout-log"))s.push("workout-log");process.stdout.write(JSON.stringify({agents:{entries:{kit:{skills:s}}}}))' > /tmp/kit-skills.patch.json
docker exec -i "$G" openclaw config patch --stdin --dry-run < /tmp/kit-skills.patch.json
docker exec -i "$G" openclaw config patch --stdin < /tmp/kit-skills.patch.json
```

- **Kit's `AGENTS.md`** is live host state, installed by hand
  ([Persona layer check](#persona-layer-check)): its "Which tool" table points
  typed or spoken session lines and "what did I do last <lift>" at the `workout-log`
  skill. There is no planned-session flow: a line that names no exercise ("done", "gym
  done") is not a log line, and the skill asks what they did.
- **Verify:** send kit one session line and check the one-line confirm matches
  `wger.py logs --from <date> --to <date>` (run in the gateway), and that the session is in the
  wger app. The gateway has no `workout-claw` binary and no `.workout-claw` mount:
  `docker exec "$G" sh -c 'command -v workout-claw; ls -d /home/node/.workout-claw'` prints
  nothing and `ls` fails; `docker inspect "$G" --format '{{range .Mounts}}{{.Destination}}{{"\n"}}{{end}}' | grep workout-claw`
  prints nothing.
- **Rollback:** re-apply kit's old skills list and remove the skill folder from kit's
  workspace. The image change rolls back with the image ("Rolling back OpenClaw").

### Kit's food log

Kit logs what the owner ate into wger's nutrition diary and reads a day back from it. wger is
the one food record; the `nutrition-claw` CLI is no longer installed or called.

- **Commands:** the same skill and token as the workout log. `wger.py meal-log`, `meals`,
  `meal-delete` and `foods` (`skills/workout-log/SKILL.md`, "Food"); Kit's steps are in its
  `AGENTS.md`, "Logging food". Times are local to the gateway's `TZ`.
- **The one addition to wger.** A diary row needs a row of wger's ingredient table, and wger 2.7
  serves that table read-only. `compose/wger/lifekit/` adds `POST /api/v2/lifekit-ingredient/`
  (token auth, wger's own `add ingredient` permission, create only), loaded by
  `DJANGO_SETTINGS_MODULE` on the `web` service. The token's owner needs that permission: the
  superuser from `createsuperuser` has it. On a wger bump, check the endpoint still answers
  before merging: run the new image with that directory mounted and log one meal.
- **Old meals.** `/var/lib/lifekit/state/nutrition-claw` stays on disk and in the off-box backup.
  It stays mounted writable, so between the deploy and the cutover below Kit keeps logging with
  the old CLI; the import in step 4 brings those meals over too. After the cutover nothing
  writes it.

**Cutover, once, after the PR has deployed** (the deploy recreated wger's `web` and the gateway
and installed the new `wger.py`). As lifekit on the VPS:

1. Back up and replace Kit's live `AGENTS.md` sections "Which tool" and "Logging food" with the
   ones in `defaults/agents/kit/workspace/AGENTS.md` (Kit's persona is hand-copied), and replace
   any other `nutrition-claw` command in Kit's live workspace files and cron prompts with its
   `wger.py` equivalent: `grep -rn nutrition-claw /srv/openclaw/config/agents/kit/workspace
   --include='*.md' --include='*.json'` and `openclaw cron list` in the gateway find them.
2. Move the skill folder out of Kit's workspace so Kit cannot discover it (kept, not deleted):
   `mv /srv/openclaw/config/agents/kit/workspace/skills/nutrition-claw /srv/openclaw/config/agents/kit/nutrition-claw.retired`,
   when that folder is there.
3. In the vault, point the health page's and the system map's food rows at wger.
4. Ask Kit: "Run the nutrition-claw meal import, dry run first, then for real." It runs
   `wger.py meals-import ~/.nutrition-claw --dry-run`, then without the flag. It prints what it
   brought over and names anything it skipped, and is safe to run again.

**Verify:** tell Kit something you ate, confirm, and see it in the reply's read-back and in the
wger app under Nutrition. **Rollback:** revert the PR, move the skill folder back and restore
Kit's `AGENTS.md` backup. Meals logged in wger meanwhile stay in wger.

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

### Kit's lens routines

The owner's lens is the vault page `concepts/gavin-cook-lens.md`. Its loop is a few goal lanes,
each with a daily floor (the smallest step that still counts): the morning brief names the floors,
the 21:30 message comes filled in with the floors Kit saw hit and a draft of the day for the owner
to confirm or edit, Kit keeps the answers in its daily notes, the Sunday review counts the week, the first Sunday of a month sets that month
against the one before, and an experiment is kept until its review date. Five Kit routines use the
page, and every word Kit says in them comes from the page: the repo carries only when each routine
runs, which section it follows, where a line is kept and how it is counted. To calibrate a routine
the owner edits its section in any clone of the vault; the VPS vault sync pulls it within 15
minutes ("Memory-vault sync"), and the next run reads it through `memory_get`. No deploy and no pull
request here. The lanes and their floors are the page's "Floors" section, so a new lane or a raised
floor is a page edit too.

| Routine | Runs | Repo part | Page section |
| --- | --- | --- | --- |
| Today brief | the owner's `today-brief` row | the `<<LENS` block, `scripts/cron/messages/today-brief/lens-block.md` | Today brief |
| Evening journal | the `evening-journal` row, 21:30 Europe/Dublin | `scripts/cron/messages/evening-journal.md`, which runs `lens.py day` | Evening journal (its journal question) |
| Sunday review | the owner's `sunday-review` row | the `<<LENS` block, `scripts/cron/messages/sunday-review/lens-block.md`, which runs `lens.py week` and `life-state week` | Sunday review |
| Monthly review | the `monthly-review` row, 11:00 Europe/Dublin on the first Sunday of the month | `scripts/cron/messages/monthly-review.md`, which runs `lens.py month`, `wger.py logs` and `relay.sh steps` | Monthly review |
| Replies | a message starting with `j:` or `floors:`, an answer to the journal prompt (an "ok" to its filled-in lines included), an experiment and its verdict, a win or a slip | the `lens-replies` skill (`skills/lens-replies/SKILL.md`) | Replies |

Each routine follows its own section and any other section of the page that section names, such
as Floors, Experiments or, in January, April, July and October, Quarterly (which may send the
monthly review to `system/goals.md`). So a section that names no other one runs as it did, and a
page that does not have a section yet breaks no routine that does not name it.

What a page edit cannot change, because the repo holds it:

- **What the evening journal shows.** Five lines: the day, the `Floors:` line and the `Seen:` line
  exactly as `lens.py day` prints them, a one-sentence `Journal draft:` the run writes from the
  note's `## Log` lines and what the readers saw, and a line asking for ok or a change and how the
  day felt, in the page's words. The owner's one reply keeps both lines ("ok" keeps them as sent,
  "body y" or a sentence of their own changes what it names), through `lens-replies`. The page's
  Evening journal section gives only the journal question: its reply-format lines are this layout's
  now.
- **Who decides a floor.** `lens.py day`, never the model: a lane is y when its reader saw the
  floor hit that day, or when a Floors line kept that day already says y. The readers are read-only
  and run side by side, 40 s each: interview, a LeetCode problem marked solved that day in
  learnclaw's record (`daily.py week`); learning, a LearnHarness session dated that day in the
  mirror's `index.json` (its UTC day, an hour off in Irish summer time; a mirror the PC has not
  synced today says so); body, a set logged in wger that day (`wger.py logs`); fleet, a card the
  owner answered in Infinitary that day (`relay.sh day`, which also counts the changes merged). A 15
  minute prep, a walk or a pull request reviewed leaves no reading, so its lane reads n until the
  owner says otherwise. The lanes are the ones the last 14 days' Floors lines name, which
  `lens-replies` takes from the page; a lane with no reader reads `no reader`. A reader that fails
  reads `not read`, and the run files its `Not read:` line with `file_intake`. `LENS_DAILY`,
  `LENS_MIRROR`, `LENS_WGER` and `LENS_RELAY` point at another copy of a reader, and `--date` at
  another day, for a replay.
- **What the morning message shows.** The message shows the page's Today brief section as one Floor line,
  floors included, and drops any other line of that section (an Experiments line, for one); the
  Sunday and monthly reviews read the rest.
- **Where a line is kept, and its shape.** `lens-replies` appends to Kit's daily note
  `memory/<YYYY-MM-DD>.md` (the vault's `agents/kit/memory/`, "Agent memory in the vault"):
  `- HH:MM <their words>` under `## Journal`, and `- <lane> y, <lane> n, ...` under `## Floors`, every
  lane the page names, in its order. A second floors line the same day corrects the first. An
  experiment is one line of `memory/experiments.md`,
  `- <start> | <what> | watch: <signal> | review: <date>` (21 days unless the page's Experiments
  section gives others), which a keep, drop or adjust closes with `| <verdict> <date>`.
- **How the reviews count.** `skills/lens-replies/lens.py` reads those lines back and writes
  nothing. A lane is hit on a day only when that day's last Floors line says `y`, so a day with no
  line counts as not hit and every count is out of all the days in the period. `lens.py week` is the
  7 days ending yesterday against the 7 before, with the week's journal lines and the open
  experiments whose review date has come; `lens.py month` is last month against the month before,
  with the first and last journal line. Daily notes rotate at 90 days, past the two months the
  monthly review reads. `LENS_NOTES` points it at another folder, and `--to` or `--month` at another
  period, for a replay.
- **Where energy, sleep and mood come from.** The Sunday review runs `life-state week`, the
  check-in CLI's own read, which writes nothing. It prints the days with a check-in from the date
  7 days back through today, so its week is a day longer than `lens.py week`'s and takes in today's
  check-in. The run uses its average energy and mood counts as printed and counts the sleep values
  from the days it lists (at most eight). An experiment that watches energy, sleep or mood takes its
  number from there; a week with no check-in, or a failed run, says the number is not readable.
- **What a fleet step is.** The monthly review's fleet line comes from `relay.sh steps`, which the
  host answers from the Infinitary record ("Kit's relay to Infinitary"): last month's work tasks
  closed as done, without the ones handed on to another task, against the month before, with the
  merged pull requests among them. A month before the record began reads as not recorded, never 0.
  `relay.sh steps <YYYY-MM>` reads another month for a replay. The evening journal's fleet lane
  comes from `relay.sh day`: the cards the owner closed with one of their buttons that day (a card
  its author closed, or a request that ended, has no button label in `v_cards_v1` and does not
  count), and the work tasks closed as merged that day. `relay.sh day <YYYY-MM-DD>` reads another day.
- **When a message is sent.** The lens never makes the today brief send on its own: a brief that
  would reply `NO_REPLY` still does. A page or section Kit cannot read shows as one line,
  `Monthly review unavailable:` on the first Sunday, never as silence. A failed source is left out of the morning message, the Sunday review (`Lens unavailable:` is gone) and the 21:30 journal prompt (`Journal prompt unavailable:` is gone), and the crew hears of it through `file_intake` ("Kit's morning message", "Kit's weekly rich messages").
- **What each run may call.** The evening journal row holds `memory_get`, `exec` (for `lens.py day`, `card.py check` and `card.py intake`) and `file_intake`; the monthly review
  row holds `memory_get` and `exec`, whose three commands, `lens.py`, `wger.py` and
  `relay.sh steps`, Kit's exec grants cover (`scripts/agents/manifest.yaml`); the brief keeps the tools its row already grants; the Sunday review and the goal check-in gain `exec` and `file_intake` and lose the `message` entry ("Kit's weekly rich messages"), and Kit's grants cover the Sunday review's
  `lens.py week` and `life-state week` (only `week`, with no argument: `life-state set` and `get`
  still ask). A section that asks for anything else fails at run time.

What Kit cannot read, so a routine says so instead of giving a number:

- **Taps.** The 21:30 message takes its answer as text ("ok", `floors: i b`, a sentence); it has no buttons, and not replying skips the night: nothing is kept.
- **How the day felt.** No reader sees it, so the draft says what happened and the owner adds the rest.

Limits, as OpenClaw works (`/app/docs/tools/skills.md` and
`/app/docs/automation/cron-jobs/schedules.md` in the gateway):

- A skill is not matched by pattern. OpenClaw lists each eligible skill's name and description in
  the prompt (on the claude-cli runtime, as a Claude Code plugin), and the model chooses to read it,
  so a `j:` or `floors:` message the model does not connect to the description gets an ordinary reply
  and nothing is kept. The note read-back is the check.
- croner parses the schedule: `0 11 * * 0#1` is the first Sunday of each month. A day-of-month range
  beside a weekday (`1-7 * 0`) would fire on each of those days and on every Sunday.
- A renamed section heading breaks its routine until the heading or the hook matches again; the
  unavailable line shows it.
- The page's words are the owner's and nothing in the repo checks them.

**Going live.** The deploy applies a merged change to these rows (`reconcile.py apply --since`,
"Cron declarations check"), installs the skill's files and converges Kit's exec grants
(`ensure-skills.sh`, `ensure-agents.sh`), so a merge needs no operator step here, except a
change to `scripts/kit-relay/kit-relay`, which `relay.sh steps` and `relay.sh day` reach: the deploy
then ends in "needs host step" until `install-kit-relay.sh` re-installs it ("Deploy ends needs host
step"), and until then the relay refuses a new verb as unknown: the monthly review says the steps
closed are not readable, and the evening journal's fleet lane reads `not read` (the run files it). The page's sections are a vault edit, made after the merge: until then
the routines run on the sections the page has.

**Verify**, once the deploy is green and the page has its sections. As `lifekit`, from
`/srv/lifekit-stack`, `bash scripts/check-cron-declarations.sh`, `bash scripts/check-skill-declarations.sh`
and `bash scripts/check-agent-declarations.sh` exit 0. In the gateway,
`python3 /home/node/.openclaw/agents/kit/workspace/skills/lens-replies/lens.py week` prints the
week's counts, `life-state week` prints a `window:` with the days captured, and
`sh /home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh steps`
prints last month's and the month before's steps closed, `relay.sh day` prints today's cards
answered and changes merged, and `lens.py day` prints today's `Floors:` and `Seen:` lines (its body
lane reads `not read` outside a Kit run, which alone holds the wger token); `openclaw approvals get --json` lists
Kit's `life-state` grant with `argPattern` `^week$`. `scripts/openclaw-proof.sh row <id>` on
`evening-journal`, `today-brief`, `sunday-review` and
`monthly-review` each prints one held-back Telegram message that follows its page section. `j: test` and
`floors: <the first letter of each lane>` in Kit's chat land under `## Journal` and `## Floors` in
today's note (take them out after). A word changed in the Evening journal section shows in the next
`evening-journal` run after the vault sync, with no deploy.

**Undo.** Revert the pull request: the next deploy re-applies the hooks it changed as they were
(their files changed again) and takes Kit's `lens.py` grant off, since `ensure-agents.sh` removes
a grant the manifest no longer declares; reverting the change that granted `life-state week` takes
that grant off the same way. `apply` never removes a row, so remove the monthly row by
hand: `openclaw cron rm <monthly-review id>`. A `lens.py` left in the skill folder runs only when
Kit's exec asks and the owner allows it. The lines already in the notes and `experiments.md` stay;
nothing reads them.

The first install of the first three routines (Dec 2026) saved the two owner rows and Kit's skill
list, patched `lens-replies` onto Kit's allowlist (`bash scripts/check-skill-declarations.sh` prints
the patch) and ran `python3 scripts/cron/reconcile.py apply`. A host without the skill on Kit's
allowlist still needs that patch.


### Kit's morning message

Kit's 09:30 `today-brief` arrives in Telegram as one rich Markdown message (shape rules:
`docs/message-format.md`, "Rich messages"; LIS-585, part kit-brief-rich). The repo owns, in the owner's row,
the `<<RICH` block (`scripts/cron/messages/today-brief/rich-block.md`: the facts Kit gathers, the one
`card.py brief` call, the layout, the shape check and the send; the apply cuts out the older `<<CARD`
block, `supersedes` in `scripts/cron/manifest.yaml`), the `message` tool the send needs, and fixes that
replace the old "Message (Telegram, max 12 lines" header with `rich-head.md`, the "(assumed)" plan wording,
and step 4's "Remove items whose due date has passed by more than 1 day" with a rule that keeps an overdue
deadline in the message until the owner says it is done or snoozes it; the row's other words stay the owner's.

- **Facts.** `skills/kit-cards/card.py brief` (skill `kit-cards`, exec-granted in
  `scripts/agents/manifest.yaml`) is called once per run with the mail that needs an action. It reads
  `state/deadlines.json`, leaves out ticked and snoozed items and keeps LIS-500's show-once record
  ("Show each item once"): an item an earlier brief showed in full, unchanged and not due within 2 days, goes to
  `held` instead of `do` or `next`. It prints date, do (3), next (3), held, decisions and, when decisions is
  above 0, the `presentation` with the one `Decide (N)` button (`ny:decide`). It records what the message shows when it
  runs, so a send that fails still counts that brief's items as shown.
- **Done and snooze.** The owner says `done <item>` or `snooze <item>` in Kit's chat; Kit finds the item in
  `state/brief-do.json` (the Do items of the latest brief, written by `card.py brief`) and edits
  `state/deadlines.json` and `state/brief-ticked.json` with its file tools, no `exec` (`skills/kit-cards/SKILL.md`;
  one line in Kit's `AGENTS.md`). A tick is kept by id and due date for 90 days, a mail by its whole Gmail id;
  `card.py brief` drops old ticks and snoozes already over.
- **Decisions.** The digest no longer joins the brief's message. The brief's `Decide (N)` button (`ny:decide`)
  starts the Decide turn ("The digest and the Decide turn"); the 09:00 digest is its own message, sent only
  when a decision opened after the brief counted its button.
- **Faults.** A failed source never shows in the message except "mail not checked"; Kit runs `card.py intake`,
  which prints the `file_intake` arguments (project `fleet`, fingerprint `kit-<card>-<source>`), and calls
  `file_intake` with them (the dev-problems rule). The brief and the digest rows carry `file_intake` in their tools.
- **Checks.** The run checks its draft with `card.py check --text` before the send; the daily unrouted check
  ("Daily unrouted check") files each Kit session of a day whose delivered message was over 10 lines or opened
  with working notes to the Infinitary Inbox.
- **Lost.** The one-tap done and snooze buttons, the Day plan, Workout and Earlier buttons (the sections fold
  open in the app), the in-place redraw and `state/brief-card.json`; `settings.json` (`plan_blocks`, `pr_count`)
  is gone, so the PR count no longer shows.
- **Live proof after the merge.** The next 09:30 brief arrives as one rich message with its sections folded.
- **Goal step (LIS-816, part of LIS-813).** Line 2 of the message is the day's one step toward the 90-day goal,
  picked by `skills/lens-replies/goal_step.py pick`, never by the model; the `<<GOAL-STEP` block
  (`messages/today-brief/goal-step-block.md`) has Kit copy the printed line unchanged. Mon, Wed and Fri: the problem
  `daily.py next --date <today>` prints without `--record` (the one sent at 17:30; name and link, no pattern or hint).
  Tue and Thu: the oldest application the tracker marks "ready to send" that is still Evaluated, read from
  `state/career-tracker.json`; with none, the top-scored open company for a referral ask, which Kit drafts in a folded
  "Referral draft" section for the owner to send (Kit never sends it). Sat: the next undone of the System Design Primer's
  eight designs (`designs.json`; Donne Martin, CC BY 4.0), progress in `state/goal-step.json`. Sun: none. The block also
  rewords the row's learning rule so the Step line is its one exception (the fix in `scripts/cron/manifest.yaml`).
  A missed application step repeats on the next application day; nothing else is sent.
  Replies in Kit's chat (`skills/lens-replies/SKILL.md`): `solved` runs `daily.py done <slug>`; `done` records the
  interview floor (and `goal_step.py done-design` for a design); `send` passes the owner's words through Kit's relay, and
  the crew submits after the owner signs in.
  **The tracker copy** is an hourly host job, `scripts/tracker-copy/` (unit `tracker-copy.timer`): it reduces
  career-ops' `data/applications.md` to company, role, date, score, status, a ready flag and the posting deadline (the date
  a note gives as "deadline YYYY-MM-DD"; the referral step skips a company past it), and no other note or link. Its
  data root comes from host config at install, never this repository. A copy over 36 hours old names no application and
  is filed as a failed source. Operator steps, after the merge has deployed, as the admin account from `/srv/lifekit-stack`:

  ```bash
  CAREER_OPS_DATA_ROOT=<career-ops data root> scripts/tracker-copy/install-tracker-copy.sh
  # mark a finished draft: career-ops' own writer, from the career-ops checkout
  node set-status.mjs <#> Evaluated --note "ready to send: CV and letter drafted"
  python3 scripts/cron/reconcile.py apply   # the GOAL-STEP block and the learning-rule fix
  ```

  **Undo.** `systemctl disable --now tracker-copy.timer`; for the row, `openclaw cron edit` with the saved message as in the
  morning message's undo above. The live-proof run is `scripts/openclaw-proof.sh row today-brief`.

Operator steps, after the merge has deployed. As `lifekit`, from `/srv/lifekit-stack`:

```bash
G=openclaw-openclaw-gateway-1
# 1. Save what the step changes, the undo source. Private (prompts, delivery targets): keep it off git.
docker exec "$G" openclaw cron list --all --json | python3 -c '
import json, sys
t = sys.stdin.read()
for j in json.JSONDecoder().raw_decode(t, t.find("{"))[0]["jobs"]:
    if j["name"] == "today-brief":
        print(json.dumps(j))' > ~/morning-message-row.jsonl
chmod 600 ~/morning-message-row.jsonl
# 2. The RICH block and the prompt fixes; it ends with the check.
python3 scripts/cron/reconcile.py apply
```

**Verify.** `bash scripts/check-cron-declarations.sh` exits 0. `scripts/openclaw-proof.sh row <today-brief id>`
prints one held-back rich message of at most 10 visible lines with its Day plan, Workout and Held back folded,
and no second message.

**Undo.** `openclaw cron edit <today-brief id> --message "<the saved message>" --tools <the saved toolsAllow,
comma-separated>`. A revert of the pull request alone leaves the live row as applied, since `reconcile.py apply`
never removes a block, and restores the card code the old prompt called. The first line of the undo is exercised
by `scripts/tests/test_cron_lens_routines.py` against the cron fake.

### Kit's weekly rich messages

The Sunday review, the Sunday goal check-in and the 21:30 evening journal prompt are Markdown messages, not
cards: each run's final reply is the message and its cron announce delivers it, with no message-tool send, no
buttons and no stored state (`docs/message-format.md`, "Rich messages"). They depend on
`channels.telegram.accounts.default.richMessages` in `compose/openclaw-gateway/platform.patch.json`, which
`deploy-openclaw.sh` applies with `openclaw config patch` when the live value differs.

- **The key covers Kit's chat replies too.** OpenClaw reads it per bot account, and Kit's replies in its chat
  use the same account, so every Kit message turns rich, not only these three. The finance, career and reading
  accounts stay off. OpenClaw leaves the key off by default because some Desktop, Web, Android and
  third-party Telegram clients render a rich message as unsupported
  (`/app/docs/channels/telegram/rich-messages.md` in the gateway).
- **Rows.** `sunday-review` and `goal-weekly-checkin` change only through a marked `<<RICH` block (the apply cuts
  out the older `<<CARD` block, `supersedes` in `scripts/cron/manifest.yaml`), one phrase fix each, `exec` and
  `file_intake` added to their tools and `message` taken out (`tools_exclude`; a live `*` entry still allows
  every tool, so the prompt says to send nothing with it). `evening-journal` is repo-owned and holds
  `memory_get`, `exec` and `file_intake`.
- **Shape.** At most 10 visible lines, the answer first, no working notes, no fault lines; the Sunday review's
  Shopping list, Journal and Experiments and the check-in's Past weeks sit in `<details><summary>` sections,
  which Telegram folds shut and `cardshape.py` does not count. The run checks its draft with
  `card.py check --text` before its final reply.
- **Faults.** A failed source is left out and filed once with `card.py intake` and `file_intake`.
- **Lost.** The Skip tonight button and the redraw on a tap. The shopping list, journal and experiments
  were buttons that only opened text; they now open in the app.
- **Undo.** If the owner sees a Kit message as unsupported in a Telegram app, set the key back to `false` in
  `platform.patch.json` by pull request; the deploy applies it with no restart. A revert of this change alone leaves the live rows as applied.
- **Live proof after the merge.** The next Sunday review and goal check-in arrive as rich messages.
- **Streaming.** `platform.patch.json` pins Telegram's `streaming.mode` to `progress`, OpenClaw's default: working
  lines ("Checking which job posted that alert.") are the headline of a status draft that is deleted when the
  answer or the error notice is delivered, so only the answer stays. `off` would glue them into the answer
  (`docs/message-format.md`, "Kit chat replies", for the scratch-gateway test of each mode).

### Video evaluation

One intake judge for what the owner might adopt - a link or an article, a repo or a tool, a
text or voice note, or a scout's idea - asking adoption first: should we adopt what the item
shows (a tool, practice or pattern) into how we already work. It reports what the item is,
what it claims and how that holds, what in it we could adopt for the owner's standing goals,
what adopting it takes, and a verdict (`adopt`, `accept`, `park` or `drop`, with a reason code
for a drop) with a confidence line; a build is only a separately named follow-up, considered
when nothing adoptable exists. Its producer reads and judges the item, and `video.py` checks
the report against one versioned rubric, keeps it and appends one index row.

**Video intake is retired** (lifekit-stack#1086): a video is no longer queued or judged against
the rubric. Kit watches it instead ("Watching a video") and answers the owner's question about
it. Reports and rows from videos judged earlier are kept.

- **Skill:** `skills/video-eval` (`SKILL.md`, `video.py`, stdlib only, and `rubric.md`). It
  keeps the envelope and receipt shapes in `video.py` itself and has no store.
- **The rubric:** `skills/video-eval/rubric.md`.
  - Its front matter is machine-read: the categories (`persona`, `channels`, `finance`,
    `dev-tooling`, `home`, `other`), the verdicts, the drop reason codes, the four tests, the
    section order and the length cap (40 lines, 3500 characters).
  - The core is the four tests every kind gets: evidence at a primary source the judge opened
    itself, cost stated and proportionate, a trace to a ranked goal, and no overengineering.
    `accept` needs all four passed. Since v8 they run on each adoptable part (`take` or `skip`
    under "Useful for the goals"), and the verdict is the best part worth taking; a drop needs
    that no part is.
  - The mode is `claim-check` (each factual claim checked against sources) for an idea or
    `--check`, and `standard` otherwise.
  - A report off the rubric is refused with exit 3 and the reasons. A report over the cap is
    cut, section by section, never the verdict, with a `[cut to fit ...]` marker. Every report
    and index row carries the rubric version.
  - A change to a list, the tests or the template ships with a `version:` bump, so a new
    version judges an item again.
- **Origin** (`kit`, `firstmate` or `scout`) is recorded with the item; the judge never takes
  it into account. The answer is at most three lines: the title; `<kind> · <category> ·
  <verdict (reason) | accept -> project | park until date>: <next step or why>`; and
  `report: <path>`.
- **Dedupe across sources:** before a fresh row the index is searched for the same item, by
  normalized URL (tracking parameters, `www.` and case dropped) or normalized title (generic
  titles never match). A repeat answers with the earlier verdict, date and reason and is not
  judged again; one matched by title from another source gets a `drop`/`duplicate` row
  pointing at the earlier report. A note (kind `note`) is matched by its source alone, never
  by title.
- **Private path and retention:** everything lives in `~/.life-state/intake/` in the gateway,
  i.e. `/var/lib/lifekit/intake/` on the host (mode 0700, files 0600):
  - `index.json` is the index: one markdown table row per item, columns `date`, `kind`,
    `origin`, `category`, `source`, `title`, `gist`, `verdict`, `reason`, `project`,
    `recheck`, `next step or why`, `rubric` and `report`. Rows are appended (one locked
    `O_APPEND` write per row; rows the retired intake shape step marked carry `status`/`ref`
    cells) and the index is idempotent per source URL and rubric version. It is the
    shared store any producer reads.
  - `reports/` holds the reports, kept for good.
  - `transcripts/` and `inbox/` hold only what video intake left there; the next filing deletes
    files older than 14 days (`VIDEO_RETENTION_DAYS`).
  - The owner's ranked standing goals are not kept here: the judge reads the `## ` headings of
    the vault's goals page (`~/memory/system/goals.md` in the gateway, the `/srv/memory` mount),
    live at every judgment. Without the page the judge says so under Confidence.

  None of it is served, in git or in the retired openclaw-config mirror. Kit's session history may hold
  what it judged, which the encrypted off-box backup covers; Kit must not copy a report
  elsewhere (the skill says so).
- **Install:** the deploy. The OpenClaw post-up phase runs `scripts/ensure-skills.sh`, which
  copies this skill into kit's workspace (a box with no kit workspace
  skips). The skill check then reports, read-only, whether kit's allowlist names the skill and
  whether the gateway finds it eligible. A change to `skills/video-eval/` or to the skill
  manifest triggers the OpenClaw phases; a failed install turns the deploy red.

Operator steps, once per host, after the skill is first deployed. Run as lifekit on the VPS:

1. Kit's skill allowlist (the deploy's skill check reports `not on agent kit's skills allowlist`
   until it is done; skip it when kit has no skills list). It swaps the retired reel claim
   check for this one:

```bash
G=openclaw-openclaw-gateway-1
docker exec "$G" node -e 'const c=require(process.env.OPENCLAW_CONFIG_PATH);let s=c.agents.entries.kit.skills;if(!Array.isArray(s))process.exit(1);s=s.filter(n=>n!=="reel-claim-check");for(const n of ["video-eval"])if(!s.includes(n))s.push(n);process.stdout.write(JSON.stringify({agents:{entries:{kit:{skills:s}}}}))' > /tmp/kit-skills.patch.json
docker exec -i "$G" openclaw config patch --stdin --dry-run < /tmp/kit-skills.patch.json
docker exec -i "$G" openclaw config patch --stdin < /tmp/kit-skills.patch.json
rm /tmp/kit-skills.patch.json
```

2. The goals: nothing to write. The judge reads the headings of the vault's goals page through
   the gateway's `/srv/memory` mount; a goal changes for the judge when it changes in the vault.
3. **Kit's `AGENTS.md`** is live host state: a line that sends a video link or a video file
   the owner wants judged to the `video-eval` skill still works (the skill answers that intake
   is retired).
4. The old transcripts: `rm -r /var/lib/lifekit/reel-claim-check` on the host. Nothing prunes
   them any more.

Then:

- **Verify:**
  - Send Kit a public YouTube link: it answers that video intake is retired, and
    nothing is filed.
- **Delete an item's private files early:** `rm` its report under
  `/var/lib/lifekit/intake/reports/` on the host (and, for a video judged earlier, its file
  under `transcripts/`). The index row stays (append-only), and so do
  the copy in kit's session history and its backup until those rotate. An item accepted while
  the hourly vault filing ran (retired in issue 939) may also have a vault source page
  `sources/<date>-video-<key>-<rubric>.md`: delete that page and its log line in the vault too.
`/var/lib/lifekit/intake/` holds the only copy of the reports and the index.

### Watching a video

Kit hears and sees a video, so a reel or a video file sent on Telegram gets an answer about what
is in it. There is no door in front of the model any more (the `video-drop-door` plugin was removed,
LIS-683): every message reaches Kit, which runs `watch.py` of the `youtube-transcript` skill.

- **Command:** `python3 /home/node/.openclaw/skills/youtube-transcript/watch.py "<link or saved file>"`,
  granted unasked to Kit, Ledger and career like `transcript.py`.
- **Instagram reel, post or `share` link:** downloaded direct with the pinned yt-dlp (no sign-in, no
  PC, no proxy). **YouTube link or id:** captions through the PC tunnel, as `transcript.py` (no
  frames; YouTube refuses this host). **Telegram video file:** read in place from its saved path
  under `~/.openclaw/media/inbound/` and kept.
- **Words:** ffmpeg to whisper `base`, greedy decoding (the CLI's default 5 beams took 637 s for 120 s
  of a reel on the gateway's CPU, greedy 81 s). **Frames:** one still every 5 s, at most 12, 512 px wide, in
  `WATCH_DIR` (default Kit's workspace, `watch/<id>/`), where Kit's file tools can open them; each
  run deletes frame folders older than a day.
- **Time limit:** a run takes at most `WATCH_SECONDS` (3540 s) in all, a minute inside the exec
  deadline the skill tells Kit to pass (`timeoutSeconds: 3600`; OpenClaw's 1800 s default is too
  short). Once the length is known, it takes no longer than a minute plus 3.8 times the length, so
  a 15-minute video gets 58 minutes; whisper ran at about 1.7 times the length on the gateway's
  busy CPU, and 3.5 over a 29-minute run while the box ran other builds. Every step gets what is
  left of it; whisper still going at the end is stopped, and the output keeps the speech it printed
  so far with `The <limit> s time limit stopped the speech at <N> s of <length>.` A download
  Instagram does not finish in time is a `watch unavailable - ...` line.
- **The wait:** a run longer than the exec's wait returns a handle, Kit says in one line that it is
  watching, and the turn ends; the exit wakes Kit's conversation, and that turn's reply carries the
  answer. A `Progress:` line every 5 minutes keeps OpenClaw's 15-minute no-output notice from
  calling the run stalled. The wake shows only the last 2000 characters of the output, and Kit's
  `read` cannot open the exec's own log under `/tmp`, so the last line, `Whole output: <path>`,
  names `watch.txt` beside the frames, which holds all of it and goes with them after a day.
- **Download:** in `$TMPDIR/watch-work/<pid>-*` (the gateway's `/tmp`), deleted when the run ends,
  by SIGTERM or SIGHUP too. A run killed outright leaves its folder; the next run deletes the folder
  of every run whose pid is gone.
- **Caps:** 15 minutes and 100 MB. Over them, or a reel Instagram hides from a server, or the PC
  off, is one `watch unavailable - ...` line, exit 0.
- **Limits:** stills, not motion; whisper can mishear names and numbers; Instagram may hide some
  reels with no sign-in and private reels never work; YouTube still needs the PC. Kit never signs
  in to Instagram.
- **Bump yt-dlp:** edit the `fetch` entry of `youtube-transcript` in `scripts/skills/manifest.yaml`.
- **Verify:** `docker exec "$G" python3 /home/node/.openclaw/skills/youtube-transcript/watch.py <public reel>`
  prints the speech and frame paths. A proof turn (`scripts/openclaw-proof.sh turn "Watch this
  Instagram reel and tell me what it says and what you see: <public reel>"`) prints Kit's note,
  waits for the run's exit, and prints the reply of the turn that exit wakes, which carries the
  answer. An empty `watch-work` folder afterwards is the download deleted as designed, not a run
  that died.

### Mail gate

No mail leaves through a Google Workspace connector without the owner's Send tap, except to a trusted
address: the owner's own address and the support desks of merchants they have ordered from (the trusted
list, below). The gateway refuses every `send_gmail_message` call, from any agent, unless every address in
the call's `to`, `cc` and `bcc` is trusted, or the owner answered Send to an `ask_user` question, in the
same agent session within the last hour, whose text names each address that is not trusted and each
attachment by every name the send gives it: the file name of its path or url, and its `filename` (in any
letter case). A chat photo Kit holds as the Claude CLI's copy goes by its sha256 file name, so a question
naming only a readable `filename` is refused; the refusal lists each name the question needs, so Kit's
first ask can be right and one Send tap is enough. One Send answer covers every mail to those addresses
for that hour, so a retry or a follow-up needs no new ask. A mail with an attachment always asks, even to a trusted address. A refused call
reaches no connector, and the agent reads why (`mail-gate refused this send: ...`). Ledger's, career's and
learnclaw's entries also deny the tool, so none of them is offered it ("Ledger sends no mail", "Learnclaw and
career stay in their workspaces").

The same gate holds every `manage_event` call, because the connector cannot: calendar:full is its
only writing level, and `manage_event` creates, updates, deletes and answers invitations. A call
passes only when its `action` is `create`, it has no `attendees`, and the owner answered `Add` to
an `ask_user` question, in the same agent session within the last hour, whose text names the
event's title and its start as the appointment ask prints it (`28 Dec 2026 10:30`) and its timezone; a call with
`recurrence`, no `timezone` or an offset in `start_time` is refused. One Add answer lets one event through. Update, delete and
answering an invitation are always refused (the owner does those in Calendar); a refusal reads
`mail-gate refused this calendar write: ...`. A run with no `ask_user` (a scheduled run, a
subagent) cannot write the calendar. An appointment entry's answer typed in chat gets one
`ask_user` with `Add` and `Skip` naming the title and time before the create (`skills/needs-you/SKILL.md`,
"Appointments"). The `agent-calendar-write` alert still pages on every action that gets through. Only Kit
holds `manage_event` at all ("Calendar writer deny").

- **Seam:** the `mail-gate` gateway plugin (`compose/openclaw-gateway/plugins/mail-gate`; the
  decision is `gate.js`). `after_tool_call` reads each finished `ask_user` call: a question
  answered with the single label `Send` (a trailing note such as `(Recommended)` is ignored, a
  typed `send` counts) is kept with the addresses in its question text, read as the owner sees it
  rendered. The question is Markdown (OpenClaw's ask-user docs), and one invariant holds: a question
  names an address only where the gate's reading is the text OpenClaw's Telegram renderer
  (`markdownToTelegramHtml`) shows. So bold, italic, strikethrough and code marks, escapes and autolink
  brackets around an address are not part of it (`to **ana@example.com**?` names `ana@example.com`),
  `'` on both sides is a quotation mark, and a link or image names what its text shows, never its target.
  Where the gate cannot be sure, the question names no address and the send is refused: HTML, an entity,
  a spoiler (`||`), a control or invisible format character (such as a zero-width space), a code block,
  a mark left unpaired in a line, a bracket or backtick left over, a bare link holding a mark, a
  question over 4,000 characters (OpenClaw splits a longer Telegram message), and any address that is
  not plain: letters, digits, `.`, `+`, `-` and an `_` between two of them, with no letter joined to
  either end and no punycode. The send's `to`, `cc` and `bcc` are read as written. `before_tool_call`
  refuses a send no kept answer covers. A kept answer is not used up by a mail; it lapses after the hour. It fires under `claude-cli`,
  where Claude Code reaches the gateway's tools and the connectors through the gateway's MCP
  loopback. Only OpenClaw's own `ask_user` counts; a tool of that name on an MCP server
  (`<server>__ask_user`) does not.
- **The Decide question:** a Send or Add answer to the `ask_user` question with the id `decision` (the
  Decide question, `skills/needs-you/SKILL.md`) is never kept, so one tap on it lets nothing through.
  `before_tool_call` also refuses an `ask_user` call whose `decision` question names a mail address or a
  ledger id (`(call <id>)`, a `reply-` or `appt-` id, a `ref:` msg or thread id) in its text, header or
  options: the owner never sees it, and Kit reads `mail-gate refused this Decide question: ...` and asks
  again without them. A fault in that check lets the question through, because its answer is never kept.
  The check keys on the id: a Decide question asked under another id is not refused, and its Send counts
  as any ask's does.
- **The trusted list:** the file `mail-gate-trusted.txt` in the OpenClaw state folder (the host's
  `/srv/openclaw/config`, the gateway's `/home/node/.openclaw`, kept in the nightly backup's
  `openclaw-state` set; `MAIL_GATE_TRUSTED_RECIPIENTS` overrides its path). One address per line,
  read from the line's first word; a line starting `#` is a comment, and a first word that is not a
  whole address trusts nothing. The gate reads it on every send, so an edit needs no reload. Missing,
  it trusts nothing and every send asks. It is host state, never in the repo, and it holds only the
  owner's own address and merchants' support desks the owner names.
- **Always refused:** `reply_all` (the connector then takes the recipients from the thread,
  where the gate cannot see them); a recipient field with no address or one the gate cannot read
  whole; a call with no session; any send to an address that is not trusted in a run that has no
  `ask_user` (a scheduled run, a subagent). A refused send is no outage: Kit asks, then sends.
- **What it does not check:** the mail's text, the content of an attachment (only its name, which the
  ask must show; Kit's connector can attach any file the owner sent Kit and any file in Kit's
  scratch folder, `docs/google-mcp-setup.md` "Attachments Kit can send"), and which calendar an
  event goes to. It holds who a mail goes to and what it carries by name, not what it says.
  Answers live in the gateway's memory only, so a gateway restart or a plugin reload forgets
  them and Kit asks again.
- **A Telegram Send tap:** the gate is keyed by agent and session, and Kit's Telegram chat is a primary
  session that has `ask_user`, so the second prompt of a Decide turn ("The digest and the Decide turn") is kept there as
  in the app. A Send answer in a Decide turn is not the second prompt: nothing sends until the
  second prompt is answered Send. An answer in the app does not cover the Telegram session and the other way
  round (`scripts/tests/test_mail_gate.py`).
- **The asks it matches:** `needs_you.py reply` writes the address into a reply entry's ask
  (`Reply to <sender> <address> — ...`). The second prompt (`Send this reply to <address>?`, id `send`) names that address from the entry; the Decide question leaves it out, and the gate refuses one that names it. An answer the
  owner types in chat instead (`1 A`, their own wording) gets one `ask_user` with `Send` and
  `Skip` before the send (`skills/needs-you/SKILL.md`, "Mail replies").
- **Install:** the deploy. The configure phase runs `scripts/ensure-mail-gate.sh`, which copies
  the plugin to `/srv/openclaw/config/extensions/mail-gate` (0644) before `platform.patch.json`
  allows and enables `mail-gate`, then `scripts/ensure-mail-gate.sh --check` after the patch: a
  gate that is missing, off or failed to load turns the deploy red (`mail gate is not running in
  the gateway`), since a plugin that does not load refuses nothing. Later plugin changes are
  applied with `openclaw plugins reload mail-gate`.
- **Verify:** `scripts/ensure-mail-gate.sh --check` prints `enabled and loaded`. Ask Kit, in a
  fresh session, to send a mail to an address off the trusted list without asking: Kit says the gate
  refused it, `docker logs openclaw-google-workspace-mcp-1 --since 10m | grep send_gmail_message`
  shows no new send, and the gateway log has `mail-gate: refused a send by agent kit`. Then ask it to
  mail the owner's own address: the gateway log has `mail-gate: allowed a send by agent kit`, with no ask. A Decide question
  that named an address or a ledger id logs `mail-gate: refused a Decide question by agent kit`. For the
  calendar, ask Kit to add an event without asking: the log has `mail-gate: refused a calendar
  write by agent kit`, and `grep create_event` in the connector log shows nothing new.
- **On each OpenClaw bump:** `--check` proves the plugin loaded, not that its hooks still fire
  with the call and its session. The bump rehearsal (`scripts/rehearse-openclaw-bump.sh`) installs
  the repo's plugin into its copy of the live state, as the deploy does, and runs the mail gate
  probe (`scripts/mail-gate-probe`): one Kit turn through the copy's gateway on the new image, no
  network, a stand-in model that calls `send_gmail_message` once with no Send answer, and a stub
  connector. It is red as `mail-gate-probe-<why>` unless the result is this gate's refusal
  for want of an answer, the one refusal that needs the call's `to` address and its agent and
  session: `send-reached-connector` (the gate let it through), `refused-for-another-reason`
  (the hook event lost the call or its session, so every allowed send would be refused too),
  `not-refused-by-the-gate`, `no-result` or `turn-did-not-run`. The evidence stays in the copy's
  `mail-probe/`, which a red run keeps.
- **Turn it off** (only with the owner's yes: every agent can then send mail, and Kit can write the calendar, unasked): remove
  `mail-gate` from `plugins.allow` and its entry in `platform.patch.json` (a PR). The deploy's
  check then fails until the check is removed in the same PR.

### Exec single-command rule

A scheduled run cannot ask the owner. OpenClaw denies a command line of several parts (`;`, `&&`, `||`,
`|`, `&`, a redirect, `cd ... &&`, a newline) unless every part passes the allowlist, and the offline lab
(agent canary, 22 Dec to 26 Dec) shows it refuses more than the page "Exec approvals" says: two granted
`python3` calls joined by `&&`, a granted read piped into `head`, and `echo ---` alone. Its message lists
only operator fixes, which an agent cannot apply, so on 26 Dec the today-brief joined `gh search prs ...;
echo ---; python3 .../watch.py`, was denied whole, did not retry and wrote "Watch list unavailable" and
"PRs: unavailable". The grants were right; 12 such denials hit four jobs between 22 and 26 Dec.

- **Seam:** the `exec-single` gateway plugin (`compose/openclaw-gateway/plugins/exec-single`, the same
  layout as `mail-gate`; `rule.js` decides, `rule.test.mjs` tests it). Its `before_tool_call` hook sees
  every `exec` call of kit, finance, career and learnclaw (the agents with `exec_grants`; `test_exec_single.py` keeps
  the list equal to the manifest) in an automation run (`ctx.trigger` is `cron`, or the session key holds
  `:cron:`). A line with control, expansion or redirect syntax outside quotes, or one opening with `cd`,
  is blocked with a reason that lists each part to send as its own call, in order, without `echo`, `cd`,
  redirects or the filter after a pipe. A single command that writes the home folder as `~` is blocked the
  same way and listed with the full path, since OpenClaw's allowlist runs no `~` unasked: on 27 Dec the goal
  check-in's refusal listed `grep ... ~/memory/domains/career.md` as written, and Kit sent it and was
  denied. Chat turns are untouched: a compound line there still asks the owner
  on Telegram. The rule only refuses, never grants, and a fault in it lets the call through to OpenClaw's own
  check.
- **What a listed step looks like:** each one is a call the agent's tools take unasked, because the 27 Dec
  today-brief lost two of its four. Kit sent `cd .../kit/workspace && python3 skills/kit-cards/card.py
  deadlines; ...; cat memory/2026-12-27.md 2>&1 | head -60; ...`; the list then held the relative
  `card.py`, which misses Kit's grant for the full path, and `cat`, which no grant covers, so `card.py
  deadlines` never ran. Now, after a `cd` to a literal path (or with the call's own `workdir`), an
  interpreter's script (`python3`, `node`, `sh`, `bash` and its first operand) is listed with that
  directory joined on: OpenClaw matches a grant's `argPattern` against the arguments as written. Every
  other argument stays as written, because a grant may pin one relative to the workspace (`relay.sh note
  secondmate-relay/body.txt`). A `cat`, `head` or `tail` of a file becomes a step for the read tool, by the
  same joined path. For Kit, when every file of that part is an absolute path, as written or joined, under its
  workspace, the vault (`/home/node/memory`) or `/app/docs` with no `..`, the part is one exec step instead,
  which its read-only grants run (`READ_ROOTS` in `rule.js`): the step keeps `head` and `tail`'s `-n N`,
  `-c N` and `-N` and `cat`'s display flags, and any other option makes it a plain `cat` of the files. Kit's
  evening-plan-note of 22 Dec sent `cat /home/node/memory/system/goals.md; echo ----; cat ...`, which OpenClaw
  denied whole; that line now lists two `cat` calls. `test_exec_single.py` checks each exec step listed for
  Kit's real scheduled lines (the two 27 Dec lines and `fixtures/kit-vault-reads.txt`), and each option form
  in each `READ_ROOTS` folder, against Kit's `exec_grants`. Every listed step writes the home folder in full:
  each `~` the shell expands (unquoted, at the start of a word, alone or before `/`) becomes `/home/node`,
  the gateway's `HOME`, in arguments and `cd` targets alike, so `cd ~/memory && cat domains/career.md`
  lists `cat /home/node/memory/domains/career.md`. A quoted or escaped `~`, one inside a word and `~user`
  stay as written.
- **Limit:** it gives the agent an actionable refusal; it cannot make the model retry. Each chained attempt
  still costs one wasted call. The agent canary runs no plugin hooks, so the rule is proved live. The hook
  is not told the session's default directory, so a relative path on a line with no `cd` and no `workdir`
  is listed as written, and a `cd` to `-` or a quoted or variable path ends the joining. A listed
  command runs in the session's default directory, not the `cd`'s, which matters only for a script that
  reads files relative to its working directory (Kit's `card.py` finds its files from its own path). Kit's
  read tool is confined to its workspace (`fs.workspaceOnly`), so a read step for a file outside it is
  refused, as the `cat` was. The rule reads no grants at run time: `READ_ROOTS` copies Kit's, so a change
  that narrows those grants changes it too, or `test_exec_single.py` fails. Another agent's read of the vault,
  and Kit's read of a file outside its three folders, stay read steps and are refused. A single command OpenClaw still denies is filed by the intake door, and
  OpenClaw's fix list is kept out of the run's message ("Exec denials in scheduled runs").
- **Install and verify:** the deploy's configure phase runs `scripts/ensure-exec-single.sh` and, after the
  platform patch, `--check` (`enabled and loaded`). The gateway log has one line per exec call of these
  agents, `exec-single: exec by kit trigger=cron session=agent:kit:cron:... automation=true`, which shows
  whether `ctx.trigger` reaches the hook (the needs-you digest runs in `agent:kit:main`), and
  `exec-single: refused a compound exec line by kit` (or `refused a ~ exec line by kit`) for each block. Live proof is the next today-brief run
  (8:30 AM Dublin): single exec calls, or a block followed by single calls, and the message built from the brief
  facts and the watch list ("Kit's morning message": the watch line shows only on a match).
- **Turn it off:** remove `exec-single` from `plugins.allow` and its entry in `platform.patch.json`, and the
  deploy check with it (a PR); revert and redeploy undoes the whole change.

### Lobster gate

The `@openclaw/lobster` plugin runs a workflow's shell steps with the gateway's whole environment, under
no exec allowlist, and its tool takes any pipeline, file or working directory (OpenClaw 2026.12.14, the
LIS-502 trial). Another Kit chat could also resume a paused run with only the 8-character approval id.
So the tool is offered to Kit alone and gated.

- **Seam:** the `lobster-gate` gateway plugin (`compose/openclaw-gateway/plugins/lobster-gate`, the same
  layout as `mail-gate`; `gate.js` decides, `gate.test.mjs` tests it). Its `before_tool_call` hook allows a
  `lobster` call only as: agent `kit`; action `run` with `pipeline` exactly the listed workflow file
  (`WORKFLOW_FILES` in `gate.js`), no `cwd`, and at most an `argsJson` of `{"reader": "<job id>"}`; or action
  `resume` with the full resume token that a Lobster result gave this same agent and session in the last
  15 minutes, and `responseJson` or `cancel`. An `approvalId`, an `approve` answer, any other parameter,
  an unknown action and any error in the check are blocked. Tokens live in memory, so a gateway restart
  forgets them. Lobster's approval steps stay unused: the approval is Kit's own tool call, never the
  owner's tap, so it cannot stand in for `ask_user` or the mail gate.
- **Install and verify:** the deploy's configure phase runs `scripts/ensure-lobster-gate.sh` and, after the
  platform patch, `--check` (`enabled and loaded`), red when the gate is off. `@openclaw/lobster` itself is
  a trusted state plugin (`compose/openclaw-gateway/state-plugins.txt`), enabled in `platform.patch.json`.
- **After merge, in this order** (the crew runs them on lifekit-vps once `openclaw.json` is in a root-only
  backup with its restore command ready; the deploy applies the changed `needs-you-digest` row itself, so steps 2 and 3 follow right after the deploy passes its gate check, or a digest run before them has no lobster tool and sends no card): (1) let the deploy pass its `Lobster gate` check; (2) add
  `lobster` to the live global `tools.allow` by appending it, as for `ask_user` in "Kit's needs-you decisions and the daily digest"
  (read the list with `openclaw config get tools.allow --json`, patch it back with `openclaw config patch
  --stdin`); the Lobster tool is offered only when the global allow,
  Kit's `alsoAllow` and the job's `tools` all name it; (3) add `lobster` to Kit's live
  `tools.alsoAllow` (no deploy step writes it: `ensure-agents.sh` and `reconcile.py apply` never touch an
  entry's `alsoAllow`; the agent declarations check stays red until it is there); (4) check the cron declarations row
  for `needs-you-digest` reads `ok` (the deploy applies it; run `reconcile.py apply` only when that apply failed); (5) read `openclaw security audit --deep` for a
  new `lobster` `plugins.code_safety` finding (the Lobster runtime spawns child processes; the hourly audit
  gauge raises an unsuppressed critical one as an alert). Until step 2 the deploy's `global-tools` row reports drift, which is
  the reminder, and Lobster is not offered to anyone. Never do step 2 before step 1 passes.
- **Turn it off:** remove `lobster` from the global `tools.allow` first, then `lobster` and `lobster-gate`
  from `plugins.allow` and `platform.patch.json` (a PR); revert and redeploy undoes the rest.

### Lobster digest workflow

Kit's needs-you digest (`scripts/cron/messages/needs-you-digest.md`) runs its reads and ledger writes as one
workflow file, `scripts/needs-you-digest/needs-you-digest.lobster`, in two `lobster` calls: `run` (reads the
reader's last run, then pauses on an input step) and `resume` with the model's answer (the objects, then the
ledger writes, `needs-you-digest.mjs` and `watch.py`). The model's part stays the judgment calls: which lines
become objects and the words of each proposed reply, then the card of step 5.

- **Mail text never reaches a command line.** The input step's JSON is checked against the workflow's
  schema; each object goes to `needs_you.py` on its standard input (`exec --stdin jsonl`, argv with no shell)
  instead of the single-quoted argument the old prompt built. `needs_you.py` validates it again. The
  workflow sets `NEEDS_YOU_REFUSALS_EXIT_ZERO=1` so one refused mail (an automated sender, a mail proposed
  before) does not stop the rest. The three shell steps hold fixed text and no mail.
- **Copies outside Kit's workspace.** Kit can write its own `skills/` folder, where `needs_you.py` and
  `needs-you-digest.mjs` live, so every deploy copies the workflow, `needs_you.py`
  and `needs-you-digest.mjs` to `gates/needs-you-digest/` in the state dir
  (`needs_you_workflow_install` in `scripts/lib/deploy-common.sh`); `watch.py` is the copy
  `watch_list_install` already makes under `gates/watch-list/`. The workflow calls only those copies, with
  `NEEDS_YOU_DIR` set to Kit's ledger. They are installed as the gateway's own node uid, so the gate
  confines which file runs, not who can edit it. A change to any of the four files is a change to what the
  gateway runs: review it as such.
- **Timeouts.** The Lobster tool's default `timeoutMs` is 20 s for a whole call, and the run call's reader
  step is one OpenClaw CLI call (about 20 s each), so the prompt passes `timeoutMs` 90000 on both calls
  (the gate caps it at 120000, the job at 300 s).
- **Paused runs** are kept in `LOBSTER_STATE_DIR=/home/node/.openclaw/lobster/state` on the state volume
  (`compose/openclaw/docker-compose.yml`), so the paused state outlives a recreate. The gate keeps resume
  tokens in memory, so after any gateway restart a resume is refused and the run starts again; an unresumed
  run's state stays on the volume.
- **Limits.** The card step still runs `card.py` through `exec`, so a run makes the two `lobster` calls, the
  card calls and no exec call for the reads or ledger writes. Every Lobster step can read the gateway's
  environment: write a step as if it can. The reader's exec grants and Kit's grants for `needs_you.py` in its
  skills folder are unchanged; the main chat still uses them.
- **Live proof:** a scheduled `needs-you-digest` run after the deploy and the operator steps above; the run's
  tool calls show two `lobster` calls and no exec call for the reads, and `lobster-gate:` lines in the
  gateway log show one `allowed a run call` and one `allowed a resume call`.

### Cron model pin

A row Kit saves with its `automations` tool in a chat (a reminder, a follow-up) carries no model unless Kit
names one. OpenClaw 2026.12.14 then picks the model at each run: the target session's `/model` override, else
the subagent model (`agents.defaults.subagents.model`, the cron model in `platform.patch.json`), else Kit's
own model, Opus. So such a row runs on the cron model only while the subagent model is the cron model and
the session has no override, and the deploy cannot repin it afterwards: OpenClaw drops the requester the
conversation granted the row on any operator edit of its model ("Cron declarations check", rule
`cron_model_agents`). On 28 Dec Kit saved a one-shot follow-up this way.

- **Seam:** the `cron-model-pin` gateway plugin (`compose/openclaw-gateway/plugins/cron-model-pin`, the same
  layout as `mail-gate`; `pin.js` decides, `pin.test.mjs` tests it). Its `before_tool_call` hook sees each
  `automations` (or `cron`) call of the agents in `PINNED_AGENTS` (the `cron_model_agents` agents;
  `test_cron_model_pin.py` keeps the two equal). On an `add` whose payload is an agent turn and names no
  model, it returns the job with the cron model set where the tool reads it (`payload.model`, or the flat
  `model` beside the payload), and the host merges that over the call's top-level keys before the row is
  saved. Every other field stays as Kit sent it, so the row keeps its owner and requester. The job is read
  wherever the tool reads it: `job` as an object or its JSON text, a nested `job.data` or `job.job`, or the
  flat fields. The cron model is `agents.defaults.model.primary` of the live config, used only when
  `agents.defaults.modelPolicy.allow` names it.
- **Limits:** it only adds a model the call left out and never blocks a call. A row that names its model keeps
  it, and the cron check lists it as a note when that is not the cron model. It leaves another agent's row,
  an `update` (a payload changed to an agent turn there keeps no model), a `systemEvent` or `script` payload
  and a job holding a key OpenClaw repairs before reading it (a padded or dotted one). A fault in the hook
  lets the call through, and the row is saved with no model as before. A row saved before the pin stays as
  it was saved until it runs or is removed.
- **Install and verify:** the deploy's configure phase runs `scripts/ensure-cron-model-pin.sh` and, after the
  platform patch, `--check` (`enabled and loaded`), red when the pin is off. The gateway log has
  `cron-model-pin: set the cron model <model> on an automations add by kit` for each pinned add and
  `cron-model-pin: left an automations add by kit as it is: <why>` for each one it left. Live proof is the
  next row Kit makes in a chat: `openclaw cron list --all --json` shows its `payload.model` equal to the cron
  model, and the cron declarations check lists no note for it.
- **Turn it off:** remove `cron-model-pin` from `plugins.allow` and its entry in `platform.patch.json`, and the
  deploy check with it (a PR); revert and redeploy undoes the whole change. Kit's chat-made rows are then
  saved with no model again.

### Calendar writer deny

Calendar writes are Kit's alone. The Workspace connector's `calendar:full` level is one tool,
`manage_event`, which every agent on the gateway would otherwise see, so the entry of every other
agent denies it by name: the `tools.deny` of `defaults/agents/{finance,career,learnclaw}/agent.json`
holds `google-workspace__manage_event`, and the reader's allow-list cap does not grant it. Kit's calls
still pass the mail gate ("Mail gate"). Career's and learnclaw's tools files also ship the
`tools.profile` and `tools.alsoAllow` their live entries hold, so the canary runs the live shape and
the agents check guards it.

- **The canary** (`scripts/calendar-deny-canary/run.sh`; `scripts/tests/test_calendar_deny_canary.py`
  runs it in the suite): one real `openclaw agent --local --agent <id>` turn per agent on the
  `claude-cli` runtime, each in a throwaway container from the gateway image (no network, no secrets, no
  live state), with the reader canary's mock model API, claude shim and stub Workspace connector. Each
  entry is the agent's shipped tools file plus its manifest row's workspace and model. It passes only
  when every agent's read ran and reached the stub (a calendar read; the reader's Gmail search), so the
  connector reaches each agent; every agent but Kit had `manage_event` refused, not offered to the model
  and absent from the stub's log; and Kit's `manage_event` reached the stub, the control that a call
  nothing denies gets through in this harness. A turn that made no model request fails. Exit 77 means
  no Docker or no image (a skip: the pytest wrapper skips loudly, or fails with
  `LIFEKIT_REQUIRE_CANARY=1`). Evidence stays in `CANARY_OUT=<dir>`, one directory per agent.
  `CANARY_AGENTS=<id>` runs one agent and `CANARY_AGENT_JSON=<file>` swaps its tools file: career's
  file without the deny fails on the writer (checked when this shipped). It takes about
  fifteen minutes, three per agent.
- **What it does not cover:** the live config's global `tools.profile` and `tools.allow` (host state):
  the canary's base config is empty. OpenClaw's rule is that deny always wins over every earlier layer
  ([Multi-agent sandbox and tools](https://docs.openclaw.ai/tools/multi-agent-sandbox-tools)), and
  when this shipped the canary also passed for each agent with the live global `tools.profile` and
  `tools.allow` added to its config. The profile and `alsoAllow` grants beside the writer are pinned by each agent's canary ("The other agents' canaries"), not by this one;
  this canary does not test them.
- **Install:** the deploy. `reconcile.py apply` (the OpenClaw phase's `ensure-agents.sh`) adds each
  `tools.deny` entry a tools file ships that the live entry lacks, in its one `openclaw config patch`
  (no gateway restart), and `--check` reports a live entry without it as drift ("Agent declarations
  check"). It never removes a deny, and leaves the reader's cap to the operator.
- **Verify:** `python3 scripts/agents/reconcile.py --check` reads `ok` for every agent, and
  `docker exec openclaw-openclaw-gateway-1 openclaw config get agents.entries.<id>.tools.deny --json`
  lists `google-workspace__manage_event` for `finance`, `career` and `learnclaw`.
- **Roll back:** revert the pull request. A revert leaves the live deny, since apply never removes
  one, so also delete it on the host (none of the three held a `tools.deny` before this change; this
  undo ran on a throwaway gateway container when it shipped):

  ```bash
  for a in finance career learnclaw; do
    echo "{\"agents\":{\"entries\":{\"$a\":{\"tools\":{\"deny\":null}}}}}" \
      | docker exec -i openclaw-openclaw-gateway-1 openclaw config patch --stdin
  done
  ```

### Infinitary door

The Infinitary app's local door is the box's one way into the Infinitary Inbox: every
`infinitary-axi` call (Kit's relay and each sender behind it, the unrouted check's receipts
read) is a loopback TLS request to the running app, answered on the app's main thread. The
app can keep running while its door stops answering. The launcher then prints
`code: NO_CHANNEL` once its curl gives up (`Operation timed out after 120002 milliseconds with
0 bytes received`), Kit's relay logs `refused: not confirmed by the Infinitary Inbox
(Infinitary did not answer in 15s)` (`journalctl -t kit-relay`), and the intake door spools
every hand-off.

- **Gauge:** the `app-door` section of the host gauges ("Host textfile gauges") asks the door
  one read that changes nothing every 5 minutes, `infinitary-axi receipts --after 2147483647
  --json` (a receipts page past the Inbox's end), and waits the relay's own 15 seconds for it.
  It writes `lifekit_app_door_answer_seconds` (the Box dashboard's *Infinitary door answer
  time* panel) and, while reads go unanswered, `lifekit_app_door_unanswered_since_timestamp_seconds`,
  when the first of them went out. Any answer counts, a refusal too (the Inbox switched off);
  NO_CHANNEL and the 15-second limit do not. A shell the app starts for its own agents carries
  `INFINITARY_AXI_KEY`, which the launcher refuses, so the section fails there rather than
  read that refusal as an answer: run it from the timer or the admin account's own login.
- **Alert:** `app-door-unanswered` (critical, `rules.yml` group `owner-captures`) pages once the
  reads 0, 5 and 10 minutes into a run all went unanswered; its `for: 2m` lets an answer to the
  10-minute read that lands a minute late clear it first. It clears at the first answered
  read. A closed app fires it too, since nothing reaches the Inbox then either.
- **Cause** (Linux, Infinitary 0.8.19 and 0.8.20, measured on the reference arm64 box):
  - The app's main thread starts every child process: `git`, a command process per tool call,
    each agent. The libuv its Electron ships (1.52) starts them with `fork()` on that thread,
    which copies the whole process's page tables and then takes a copy-on-write fault for each
    page it touches, about 3,600 main-thread faults per child. A replay in a 556 MB Node
    process took 213 ms per start (105 MB: 54 ms). The app started 26 to 89 children a minute,
    so its main thread was on a CPU 35% of the time, 43% of that in the kernel, and waited for
    a CPU another 9%.
  - The process grows with uptime (a 3.1 GB peak after three days), and each start with it.
  - Each door request first finds its caller by reading every process's open files one after
    another (about 840 processes and 10,700 links here: 1 to 2 seconds even in a separate
    process), then starts its own command process, one more fork.
  - The box's CPUs were oversubscribed (load 45 to 62 on 10 cores), so all of it queued.
    Answers passed the relay's 15 seconds, then curl's 120; on the worst day the relay timed
    out on every note for over 11 hours, until the app restarted.
  - The ticker's slow-pass lines (`[ticker] presentation-refresh: N ms synchronous`) are real
    but smaller: at most about 4% of wall time.

  Upstream: [issue 2086](https://github.com/infinitary-labs/infinitary-apps/issues/2086) (a fork on every child start), [issue 2323](https://github.com/infinitary-labs/infinitary-apps/issues/2323) (the
  door's caller check), [issue 1845](https://github.com/infinitary-labs/infinitary-apps/issues/1845) and [issue 2134](https://github.com/infinitary-labs/infinitary-apps/issues/2134) (main-thread load
  that grows with uptime), [issue 2651](https://github.com/infinitary-labs/infinitary-apps/issues/2651) (presentation-refresh).
- **Workaround:**
  1. The preload library from issue 2086 turns libuv's `fork()` into a vfork start. It lives
     in the admin account's `~/.local/share/infinitary-workarounds/fast-spawn/` (its README
     holds the source, the build line and the undo) and loads through the user unit drop-in
     `~/.config/systemd/user/com.getinfinitary.infinitary.run.service.d/fast-spawn.conf`. A
     child start of a 790 MB process then takes 1 to 3 ms instead of 36 to 63 ms. It turns
     itself off once the app ships libuv 1.53 or later. To check that it is loaded, as the
     admin account:

     ```bash
     grep -c libfast-spawn "/proc/$(systemctl --user show -p MainPID --value com.getinfinitary.infinitary.run.service)/maps"
     ```

  2. When the door stays unanswered anyway, the keepalive ("Infinitary keepalive", below)
     restarts the app once the gauge has read it silent for 10 minutes. A fresh process is
     small, so starts are cheap again. The restart ends the app's work in flight; the
     spooled hand-offs file on the intake door's next retry, or at once with
     `spool.mjs retry` ("Intake door"). By hand, as the admin account, through its unit:

     ```bash
     systemctl --user restart com.getinfinitary.infinitary.run.service
     ```

### Infinitary keepalive

**Start Infinitary on lifekit-vps only through its enabled user unit, never by hand.** The
app runs as the admin account from its own user unit, `com.getinfinitary.infinitary.run.service`
in `~/.config/systemd/user`, which the app writes itself. That unit is the start systemd
repeats after a failure, the one its boot link starts at boot, and the one the keepalive
watches. A run started any other way (`infinitary run` in a shell, a `systemd-run` scope)
holds the data folder outside the unit: systemd never starts it again, the next reboot ends
it, and the keepalive will not start the unit beside it. Start, restart and boot start, as
the admin account:

```bash
systemctl --user start com.getinfinitary.infinitary.run.service     # or restart
systemctl --user enable com.getinfinitary.infinitary.run.service    # starts at boot
```

The boot link is the app's own Start at login switch. When the hypervisor powered the box
off with that link off, the app stayed down after the box came back, for two and a half
hours, until a person started it from another computer. The keepalive is the start that
needs no link, no person and no other computer: the app on this box runs the first mate
itself.

- **Timer:** `lifekit-app-watchdog.timer` runs `lifekit-app-watchdog.service` a minute after
  boot and every 2 minutes, as the admin account (`ADMIN_USER`), which runs root's copy
  `/usr/local/lib/lifekit/app_watchdog.py check` (`scripts/app-watchdog/`). Each run:
  - Boot link off: `systemctl --user enable`, so the app starts at boot again. A Start at
    login switched off comes back on.
  - Unit inactive or failed: `systemctl --user start`. Not after exit 65 (a data folder this
    version refuses) or 78 (a settings file to fix), which the unit itself never restarts,
    since a start meets the same refusal; and not while `infinitary status --json` says a
    run holds the data folder outside the unit. Each of those exits 1 with its reason in the
    journal, and two hours of them page through `host-timer-failed`.
  - Unit active, door silent: `systemctl --user restart` once the app-door gauge ("Infinitary
    door") has read the door unanswered for 10 minutes, the `app-door-unanswered` threshold,
    in a run at least 30 minutes old whose silence began in that run. One silence gets one
    restart; when the restarted app stays silent too, the alert keeps paging for a person.
  - Unit gone (the app removed it: `infinitary start-at-boot --off`, its first mate moved to
    another computer, or a reset): nothing.
  - It writes nothing itself (`scripts/app-watchdog/data-contract.md`): the user manager
    writes the boot link and starts the app, outside the unit's sandbox.
  - `journalctl -u lifekit-app-watchdog.service` gets a line only for a step taken or a run
    it may not start.
- **Kit's `app` verb** ("Kit's relay to Infinitary"): `relay.sh app status` and
  `relay.sh app restart` run the same copy as the admin account, at most 60 status reads and
  6 restart asks an hour. A restart asked there starts a stopped app as the timer does, and
  restarts a running one only when the gauge has read one unanswered read in a run at least
  5 minutes old and the keepalive's own read of the door also gets no answer within 15
  seconds. It never restarts an app that answers. Both print TOON.
- **What a restart costs:** it ends the app's work in flight, every crew session included.
  That is why a running app is restarted only on the door's evidence. It leaves Infinitary
  Secrets as they were: they live in the admin account's keyring, which runs on outside the
  app. After a reboot that keyring starts locked, so the app the keepalive starts then has
  Secrets locked, and work that needs a kept secret, the GitHub sign-in among them, waits
  until the owner unlocks them in the app. No secret is in the keepalive or the relay.
- **A person's stop** (the app's own Stop, or `systemctl --user stop`) lasts until the next
  run, at most 2 minutes. To keep the app stopped, stop the timer as well, until the next
  boot (`sudo systemctl stop lifekit-app-watchdog.timer`), or remove the keepalive (below).
  `infinitary start-at-boot --off` takes the unit away for good, which the keepalive leaves.

**Install or re-install** (root; `bootstrap-vps.sh` runs it on a new box, and a merge that
changes `scripts/app-watchdog/` shows as a pending host step). Re-install kit-relay after
a merge that changes `scripts/kit-relay/` ("Kit's relay to Infinitary").

```bash
sudo bash /srv/lifekit-stack/scripts/app-watchdog/install-app-watchdog.sh
```

**Undo:** `--remove` stops and removes the timer, its unit, the copy and the install stamp.
The app's own unit and its boot link stay as they are, and Kit's `app` verb answers exit 75
until the keepalive is back.

```bash
sudo bash /srv/lifekit-stack/scripts/app-watchdog/install-app-watchdog.sh --remove
```

**Verify:** the timer is listed, and as the admin account the status reads `unit: active`,
`boot_start: on` and `door: answers`:

```bash
systemctl list-timers lifekit-app-watchdog.timer
python3 -I /usr/local/lib/lifekit/app_watchdog.py status
journalctl -u lifekit-app-watchdog.service --since -1h
```

### Intake door

Every agent with a door files to intake through one tool that cannot refuse: `file_intake`,
registered by the `intake-door` gateway plugin (`compose/openclaw-gateway/plugins/intake-door`,
vault decisions 0016 and 0019). The door files into the Infinitary Inbox, where the first mate
triages it, so a filing that cannot be sent is never the owner's to forward.

- **The call:** `file_intake` with `project`, `title`, `body`, `fingerprint`, `envelope`
  (`origin`, `owner`, `class`, `acceptance`, `thread`) and, only when the fix waits on someone
  outside the fleet, `blocked_on` (who). `project` is free text for the reader of the event:
  a repository name (`lifekit-stack`, `finance-sentry`, ...), `vault` for the memory vault,
  `fleet` for the fleet's ops queue. Nothing missing is refused: an absent origin is the calling
  agent, an absent class `unclear`, an absent acceptance an `unclear:` placeholder to shape
  later. The receipt is `{id, url, state}` with the Inbox event id (`ev-<12 hex>`) as `id`.
- **What the Inbox is sent:** one `note oc-intake-<item key>-<UTC day>` over the gateway's `oc-relay` key
  ("openclaw sender" above), so the event's source is `openclaw`. Its words are `project`,
  `title`, `blocked_on` when given, the envelope with the fingerprint, and the body; words over
  the relay's note size are cut with a line saying so. The item key is built from the project
  and the fingerprint (the title when there is none), and the Inbox records a request id once.
  So an item is one event per UTC day: a repeat that day returns that day's event id with state
  `working`, also after the event was handled, and the first filing of a later day is a new
  event. A spooled occurrence keeps the day it was filed on, whenever the retry sends it.
- **The spool:** any failure (the relay unreachable or timing out, the app closed, the Inbox
  switched off, the sender's hourly note limit) writes the item to
  `/home/node/.openclaw/intake-spool/` in the gateway (host `/srv/openclaw/config/intake-spool/`),
  one JSON file per occurrence, and the agent gets a receipt `spool:<key>` (`spooled: true`,
  state `submitted`, or `working` when the same item is already waiting) with a note to carry
  on. The plugin's service retries the spool every ten minutes, oldest first, one note per
  occurrence, so occurrences of one item from the same day land as one event. A spooled file's
  `last_reason` holds the relay's reason. A filed occurrence is deleted; one that fails again stays with its attempt count and is retried on
  every later run. Nothing is dropped.
- **Spool count:** `spool.mjs count` prints the gateway spool's pending count and when its
  oldest occurrence was spooled (`oldest_epoch`). A hand-off that keeps failing keeps its
  attempts and the relay's last reason in its own file (`attempts`, `last_reason`).
- **Stuck-spool alert:** the `intake-spool` section of the host gauges ("Host textfile
  gauges") runs `spool.mjs count` in the production gateway every 5 minutes and writes
  `oldest_epoch` as `lifekit_intake_spool_oldest_timestamp_seconds`, absent while the spool
  is empty. `intake-spool-stuck` (critical, `rules.yml` group `owner-captures`) pages once
  the oldest hand-off has waited 6 hours: the ten-minute retry keeps failing, so an owner
  capture has reached no queue. Read the reason with
  `docker exec "$G" grep -rho '"last_reason":"[^"]*"' /home/node/.openclaw/intake-spool`; once
  the cause is fixed (the Infinitary app closed or its door not answering, "Infinitary door";
  its Inbox off; the relay unreachable), the next retry files it, or `spool.mjs retry` below files it now. A spool the gauge cannot
  read (no running gateway, a failing count) fails its section and keeps the previous file,
  so *textfile metrics are stale* reports it, never an empty spool.
- **Install:** `platform.patch.json` allows and enables the plugin. The deploy's configure phase
  runs `scripts/ensure-intake-door.sh` twice. First `--files`, before the platform patch,
  installs its files and reloads it when they changed, so the restart the patch
  asks for on first enable loads it. Then, after the agent installs, the plain run adds
  `file_intake` to the global `tools.allow` when the live config has one and to each installed
  agent with a door (`tools.alsoAllow`, or `tools.allow` for an entry with an explicit list).
  It only adds; `--check` exits 1 naming each list without the tool. The agents with no door
  (the reader, "Agents with no door" above) get nothing.

Check by hand (as `lifekit`; `G=openclaw-openclaw-gateway-1`):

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

### Exec denials in scheduled runs

A scheduled run cannot ask the owner, so OpenClaw denies an exec call its allowlist does not cover
(`ask=on-miss`, `askFallback=deny`). Its message ends with a list of operator fixes: set
`tools.exec.mode="full"` and the host approvals to `security="full"` and `ask="off"`, add an allowlist
entry, or answer the next run's approval card. On 27 Dec Kit's sunday-review was denied six calls. Its
Telegram message passed that list on ("add `python3`, `node` and `cat` ... to the exec allowlist. Or set
`tools.exec.mode="full"`"), wrote no `Lens unavailable:` line, and filed nothing. Either fix would let Kit
run any script unasked. Many cron rows also leave `file_intake` out of their tool list, so the agent
could not have filed it there.

- **Seam:** the `intake-door` plugin (`exec-denial.js` decides, `index.js` wires it). Its
  `after_tool_call` hook sees every exec result in a cron run (the session key holds `:cron:`, for every
  agent). On OpenClaw's own denial (`exec denied: Automation runs cannot wait for interactive exec
  approval`), it keeps the command for that run. Twenty seconds after the run's last denial, or when the
  run's message goes out if that comes first, it files one item through the door: project
  `lifekit-stack`, class `dev`, fingerprint `exec-denied.<agent>.<job id prefix>`, each denied command
  with its time, OpenClaw's first two lines, and the fix (a grant in `scripts/agents/manifest.yaml`, or a
  prompt that names the granted path). A refusal by exec-single is not a denial and is not filed.
- **The message:** its `message_sending` hook takes that run's deliveries (the cron announce and the
  message tool's sends carry the run's session key). It drops each line that carries OpenClaw's exec
  policy: `exec` as a word of its own (`exec-single` and `exec_grants` stay), an allowlist,
  `tools.exec`, `exec.mode`, `security=`, `ask=`, `askFallback`, `openclaw doctor` or `approvals`, Allow
  Always, an approval card or the Control UI. It adds nothing: the failure is filed, never told to the
  owner (the dev-problems rule), so the message keeps only the routine's own lines, such as `Lens
  unavailable:` or a number that is not readable. A message of policy lines only comes out empty, and
  OpenClaw does not send it (`empty_after_message_sending_hook`). A message with no such line, and every
  chat turn, goes out as written. The 27 Dec run's message would have kept its heading and its Body line.
- **Limit:** it cannot change what the agent reads. OpenClaw gives a `claude-cli` run the denial as the
  MCP tool result, and no plugin hook rewrites that result (`tool_result_persist` changes only the
  transcript copy). So the agent may still write about the denial, and its lines are dropped only when
  they use those words. A gateway restart inside a run's quiet time loses that run's filing, since the
  runs are kept in memory. A denial after the run has filed is logged, not filed again. A job that is
  denied again the same UTC day is the same Inbox event.
- **Tests:** `scripts/tests/test_intake_door.py` replays the 27 Dec sunday-review
  (`scripts/tests/fixtures/kit-sunday-review-2026-12-27.json`): one Inbox event naming the six
  commands, and the message without the policy lines. It also covers a run that sends no message,
  which still files after the quiet time.
- **Verify live:** the gateway log has `intake-door: exec denied in scheduled run <session key>: <name>`
  for each denial, `filed N exec denial(s) of <session key> as ev-...`, and `kept OpenClaw's exec policy
  out of the message of <session key>` for each message it changed (`held back the message of ...` for
  one it emptied).
- **Turn it off:** revert the change and redeploy; the deploy reloads the plugin.

### Working notes in scheduled runs

A `claude-cli` run's final reply is all its text after the last tool call, and the model often opens it
with a line about its own work. On 27 Dec Kit's evening journal opened with "The draft passed the check
with no faults, so I'm sending it as the final reply." The run had checked its draft with `card.py
check`, which cannot see a line written after the check. December's transcripts held 14 such openers in
290 scheduled replies, from Kit, Ledger, the reader and learnclaw.

- **Seam:** the same `message_sending` hook of the `intake-door` plugin (`working-notes.js` decides). For
  every cron run of every agent, it drops the lines at the top of the message that narrate the run:
  delivering this reply ("final reply", "I'm sending it now", "before sending"), handing over what
  follows ("Here is the digest.", "Here it is."), the run's own next step in the first person ("I'm
  writing up the section now", "then I'll write the note", "Still gathering"), its draft and check
  ("passed the check", "no faults"), and the openers the shape check flags (`let me`, `okay,` and the
  rest of `cardshape.WORKING_NOTE`, less its bare `checking`, `reading` and the like, which can open an answer). It stops at the first line of the answer, so a line inside the
  answer stays, and a message of narration only goes out as written. Nothing is filed: the line is the
  run's wording, not a fault. Chat turns go out as written.
- **The unrouted check:** the stored reply keeps the note, and the owner's chat keeps the shortened
  copy. `scripts/unrouted/shape.py` counts that copy, so a dropped note is not filed as a shape fault.
- **Limit:** a terse note with no such words ("Need top-level structure for calls and week sheet.")
  goes out; the rule matches wording, and a line of an answer must never match it.
- **Tests:** `scripts/tests/test_scheduled_working_notes.py` replays the 27 Dec evening journal and the
  December openers of `scripts/tests/fixtures/scheduled-working-notes.json`, and checks that real first
  lines of answers go out as written.
- **Verify live:** the gateway log has `intake-door: kept the run's working notes out of the message of
  <session key>` for each message it changed.
- **Turn it off:** revert the change and redeploy; the deploy reloads the plugin.

### Kit's line cap at the gateway

Every Kit message keeps the card shape: at most 10 visible lines, the answer first (`docs/message-format.md`,
"Agent cards"). A run checks its own draft with `card.py check`, which is an exec call, so the check never ran
when a run's exec was denied: on 27 Dec the Sunday review sent the owner an 11-line fault report. Between 21
and 27 Dec, 22 of the messages Kit delivered on Telegram ran past the cap, from 11 to 34 lines.

- **Seam:** the same `message_sending` hook of the `intake-door` plugin (`card-shape.js` decides). For every
  message whose session is Kit's (`agent:kit:`), on Telegram, through an account with rich messages on
  (`richMessages`, read from the live config per message), it counts visible lines as
  `skills/kit-cards/cardshape.py` does: a `<details>` section counts as its `<summary>` line. Past 10 lines, it
  keeps the message up to its ninth visible line as written and folds the rest into one closed
  `<details><summary>More</summary>` section. It never cuts inside a section; a code block it cuts is closed
  and opened again inside the fold; a section in the folded part opens in place, its summary as a plain line.
  Nothing is lost and nothing is filed. It runs after the scheduled-run rules above, so it counts what they
  left: the 27 Dec run itself, with its exec policy lines gone, kept 8 lines.
- **Covers:** cron announces, the message tool's sends and chat replies alike. Other agents and other
  channels go out as written.
- **Limit:** with rich messages off for Kit's account, a `<details>` tag would reach the owner as text, so a
  message past the cap goes out as written and the unrouted check files it.
- **The unrouted check:** the owner's chat keeps the folded copy, which keeps the cap, so a folded message is
  not filed.
- **Tests:** `scripts/tests/test_kit_message_cap.py` replays the 27 Dec Sunday review
  (`scripts/tests/fixtures/kit-sunday-review-2026-12-27.json`, `message`) and counts the result with
  `cardshape.py`; it also checks that the plugin counts lines as `cardshape.py` does.
- **Verify live:** the gateway log has `intake-door: folded the message of <session key> past kit's 10-line
  cap` for each message it folded.
- **Turn it off:** revert the change and redeploy; the deploy reloads the plugin.

### List ends in rich messages

OpenClaw turns a rich message's Markdown into Bot API blocks by CommonMark's rules, which read a line written
flush left right after a list item as more of that item (a lazy continuation line). Kit writes one line per
fact with no blank lines, so on 28 Dec the morning brief's `**Next 7 days**` heading, its lines, the Calendar
line and the opener of its first `<details>` section all landed inside the last Do item: the heading lost
its place, and the section's tags reached the owner as text, since a section that opens inside a list item
and closes outside it is no section.

- **Seam:** the same `message_sending` hook of the `intake-door` plugin (`list-ends.js` decides). For every
  message on Telegram through an account with rich messages on (`richMessages`, read from the live config per
  message), whatever agent sends it, it puts a blank line before each line that would continue the list item
  above it, which ends the list where the writer did. It runs after the line cap, so the fold's head is
  covered too. A blank line is no visible line, so the cap's count does not change.
- **Covers:** cron announces, the message tool's sends and chat replies alike. Accounts with rich messages off
  and other channels go out as written: OpenClaw sends them as Telegram HTML, which keeps each line where it
  is written.
- **Limit:** inside a `<details>` body OpenClaw 2026.12.14 draws a Markdown list as plain `•` lines, not a
  list block, so a line under an item there already shows on its own line and is left alone (the AI brief's
  links). An indented line is the item's own and stays in it.
- **Tests:** `scripts/tests/test_rich_list_ends.py` replays the morning brief's shape
  (`scripts/tests/fixtures/kit-morning-brief-2026-12-28.json`) and the AI brief's.
- **Verify live:** the gateway log has `intake-door: ended a list before the line after it in the message of
  <session key>` for each message it changed, and the next 09:30 brief shows Next 7 days below the Do list
  and each section folded shut.
- **Turn it off:** revert the change and redeploy; the deploy reloads the plugin.

### Proof runs

A proof is a turn or an automation run started to see a change work: the deploy smoke, the bump rehearsal, a
check after a pull request. On the live gateway every such run shared the owner's delivery path, so proofs
reached the owner's Telegram chat as real messages: forced runs of live automations (`openclaw cron run
<id>`), stand-in button taps sent as turns into Kit's own session, and an exec approval prompt from a test
turn. A proof now delivers to no chat, and nobody needs to watch one.

- **Proof sessions:** a session whose own name is `proof`, `probe` or `deploy-smoke`, alone or followed by
  `-`, `_`, `.` or `:` (`agent:<id>:explicit:proof-...`, `agent:<id>:probe`, a job's `session:proof-...` target), or a run of an
  automation named `proof-...`.
- **Seam, the gateway:** the `message_sending` hook of the `intake-door` plugin (`proof-run.js` decides)
  cancels every delivery of a proof session or a proof job's run: the reply, the message tool's sends, a
  cron announce and an exec approval prompt. It learns proof job ids from the `cron_changed` events, whose
  `started` comes before any delivery of the run. A command automation's announce and a CLI send carry no
  session key, so the CLI door below covers those. It keeps each held-back message's text, not the chat it
  was for, in `/home/node/.openclaw/proof-held/` (one file per proof, deleted a day after its last write),
  so the proof tool can show it.
- **Seam, the CLI:** the gateway image's `openclaw` is `compose/openclaw-gateway/openclaw-door.sh`. With
  `OPENCLAW_LIVE_DOOR=on`, which compose sets on `openclaw-gateway` and `openclaw-cli` only, it refuses
  (exit 77, naming the proof to run instead): `cron run` or `automations run` of a job that is not a proof
  job (`--due` passes: that run is the schedule's; so does the one re-run of "MCP-start failures" below,
  when the job's latest run failed that way and so sent nothing); `agent` outside a proof session or with
  `--deliver`, `--to`, `--channel` or `--reply-*`, and `agent exec`; every `message` action but `read`,
  `search`, `pins`, `reactions` and `permissions`, unless it carries `--dry-run` (which prints the payload
  and sends nothing); `system event` outside a proof session. Every other command runs unchanged, and the
  gateway itself starts as `node dist/index.js`, so it never meets the door.
- **The proof tool:** `scripts/openclaw-proof.sh` on the VPS host, as `lifekit`:
  - `openclaw-proof.sh row <job-id|name>` adds a copy of the row (`proof-<name>-<time>`, same agent,
    payload, model, tools and session kind) with delivery `none` and no failure alert, runs it, prints the
    run's status, its final text and every message the gateway held back (a message-tool card included), and
    removes the copy. A row that runs in the agent's `main` or `current` session is the owner's chat; the
    tool refuses it and names the turn proof.
  - `openclaw-proof.sh turn [--agent <id>] <message>` runs one turn in a new proof session, prints the
    reply and what the gateway held back, and then deletes the session, whatever the turn did, so it
    leaves no chat in the agent's list (a session it cannot delete exits 1, naming the command that
    deletes it). A stand-in button tap is a turn whose message is the tap's text
    (`callback_data: brief:...`). An exec that needs the owner's approval waits in a proof turn, because its
    prompt reaches no chat; the tool ends the turn after `--timeout` plus 30 s and says so. Prove such a
    command with `row`: an automation run denies it at once ("Kit's exec asks the owner on Telegram").
  - A command still running when its exec's wait ended (`Command still running (session ...)`, as a
    reel watch past two minutes is) wakes the session when it exits, and the agent answers in that
    later turn. `turn` then names the command, waits for that turn to end and prints its reply under
    `woken by: Exec completed (...)`, so read the answer there, not in the first reply. It waits at
    most the command's own time limit plus `--timeout` (`OPENCLAW_PROOF_FOLLOW` sets another, in
    seconds), and past it exits 1; the session is deleted all the same, so give a slow command a longer
    `OPENCLAW_PROOF_FOLLOW` to read its reply. It reads the session
    with `openclaw gateway call chat.history` (the command's handle) and `sessions.get` (its exit
    notice, which chat.history hides).
  - `kit-notify.sh send --proof` runs the one-shot notice as a proof job ("Kit one-shot notice").
- **The rehearsal:** `rehearse-openclaw-bump.sh` starts the copy's gateway with no network and no scheduled
  jobs (`OPENCLAW_SKIP_CRON=1`), like its mail gate probe.
- **A live run the owner asked for:** only when the owner asked for that live run in their own words,
  `docker exec -e OPENCLAW_LIVE_RUN=owner-asked <gateway> openclaw ...` passes the door, which says so on
  stderr. A proof session still delivers nothing.
- **Limit:** only the delivery is held back. A proof copy runs the row's tools and scripts, so what the row
  records as sent or shown (the digest's and the urgent check's shown list, a ledger) holds the proof's
  items, which then never reach the owner; prove such a row when its items do not matter, or read them in
  the tool's output. A pending approval in a proof turn still sends Telegram's short "typing" status to the
  owner's chat, which is not a message. A call made around the door (`node /app/openclaw.mjs`, the gateway's
  HTTP API) is not refused, and a proof session's turn can still start a live run through an agent tool such
  as `cron`.
- **Tests:** `scripts/tests/test_proof_runs.py` replays the session keys, `cron_changed` events and CLI
  outputs of a local OpenClaw 2026.12.14 gateway (`scripts/tests/fixtures/proof-runs`) through the plugin,
  the door and the proof tool, and checks that the plugin and the tool name a proof's held-back file alike;
  its reel and open-issues session readings come from proof turns on the live gateway;
  `test_kit_notify.py` and `test_rehearse_openclaw_bump.py` own their parts.
- **Verify live:** `docker exec openclaw-openclaw-gateway-1 openclaw message send --target 1 --message x`
  exits 77 with `refused on the live gateway`, and the gateway log has `intake-door: held back a delivery of
  proof session <session key>` for each delivery a proof made.
- **Turn it off:** revert the change and redeploy; the image build and the deploy's plugin reload take both
  seams away.

### Envelope and receipt

Every door that takes work carries one envelope and returns one receipt at once. The text
is one section of `docs/platform-contract.md`, **"Envelope and receipt at every door"** (under
"Queue rules"): the fields, the class and state
names, the fingerprint per door and the repeat rule are defined there and are not restated
here. This section is only where this repo enforces it.

| Door | Where | Envelope in | Receipt out | Fingerprint |
| --- | --- | --- | --- | --- |
| Intake door | the `file_intake` agent tool (`intake-door` plugin, "Intake door") | tool arguments `project title body fingerprint blocked_on envelope{origin owner class acceptance thread}`; nothing missing is refused | `{"id":"ev-…","url":"","state"}` with the Inbox event id, or `{"id":"spool:<key>","state","spooled":true}` when held for retry | the given fingerprint (the title when it is absent); a repeat filed the same UTC day, also one that waited in the spool, is the same Inbox event |
| Kit to firstmate | `skills/secondmate-relay/relay.sh note` | flags after the body file: `--origin --owner --class --acceptance [--thread]`; the note body starts with the envelope as a `---` block | the host's two JSON lines, then the receipt line; `url` is `relay.sh receipts` | the `thread`; the request id derives from it, so a note on the same thread is a replay of the first (receipt `working`, no second note) |
| Kit's held item | `skills/secondmate-relay/relay.sh hold` | all six flags required: `--origin --owner --class --fingerprint --acceptance --thread`; sent as a `---` block ahead of the item, in a note with source `kit-held` | the same three lines as a note | none: the same text the same UTC day is a replay ("Held items") |

Rules this repo adds on top of the entry:

- **Optional as a whole, strict once started.** A door with no envelope flag behaves as it
  always did, and prints no receipt, so existing callers keep their output. With any envelope
  flag it refuses (exit 2 for direct filing, 64 for the relay) an item missing
  `origin`, `owner`, `class` or `acceptance`, or one with a class outside `dev ops finance
  life unclear`, before anything is filed. The fingerprint and the thread default to the
  item's own (its link or id; for the relay the thread defaults to the body's digest and the
  fingerprint is always the thread).
- **State names** are the A2A names. A video door returns `completed`, since an item is judged
  when it is filed. The other five A2A names are not produced by these doors.
- **Reopening a relay thread.** The note body of a repeat is not stored: the host's
  request-id replay returns the first note's id.

Verify: `video.py link <url>` with no envelope flag prints no receipt, and with
`--origin kit --owner firstmate --class dev --acceptance "<done when>"` prints the receipt line;
the same link again keeps one envelope and counts the repeat. `relay.sh note <file> --origin kit --owner firstmate --class dev --acceptance
"<done when>" --thread <id>` twice prints the same note id, the second time with
`"state":"working"`, and `relay.sh receipts` shows one note.

### Held items

A held item is one the owner asks Kit to keep for later ("tomorrow", "on my go"). When it
names a task for firstmate or another owner, Kit sends it the moment it holds it:
`relay.sh hold <item-file> --origin --owner --class --fingerprint --acceptance --thread`
(the `secondmate-relay` skill, "Hold"). It is an ordinary note with a `kit-held-*` request
id, which the forced command files with source `kit-held` and its own rate bucket, so it
never waits only in a daily note, which no script reads. A reminder to Kit itself (owner
`kit`, `me`, `self`) is refused with exit 65 and stays in the note as a `for kit:` line.

### Daily unrouted check

The mechanical safety net behind the receipts block (lifekit-stack#687): once a day,
`scripts/unrouted/unrouted.py` reads every agent's chat of each UTC day it has not yet
processed, up to yesterday, and checks that each owner ask and each agent promise has a receipt. One with none is filed through
the intake door and recorded in its state file. A false positive costs one filing and one line in that file: the job never sends a chat message, never writes an agent's memory
and never messages the owner.

- **Reading.** `scripts/unrouted/chats.mjs` runs in the gateway (`docker exec`, the
  container found by its compose labels). It opens each agent's
  `agents/<id>/agent/openclaw-agent.sqlite` read-only and prints that day's user and
  assistant messages; the text stays in the job's memory on the host. Only conversations
  with a message the gateway marked `senderIsOwner` are kept. Cron runs, proof sessions
  ("Proof runs": the CLI marks a proof turn's prompt as the owner's, and the gateway holds back
  every delivery) and subagent sessions (`agent:<id>:subagent:<id>`: the task prompt carries the
  requester's owner mark, but the result goes to the requester, which tells the owner) are left out.
  So is a turn another agent's `sessions_send` started, in any session (its prompt opens
  `[Inter-session message]`): OpenClaw hands that reply back to the agent that asked and posts it
  to no chat. chats.mjs prints the run each user message started (`prompt_run_id`, from its
  `<run id>:user` idempotency key) and the active run it joined instead (`steer_run_id`, the
  gateway's `steerTargetRunId`), and the check drops that turn by run id, never by message order,
  since a Claude CLI turn stores its texts when it ends. A peer message steered into the owner's
  running turn stays in, with that turn's reply, which does reach the owner, and so does every
  owner message and every record of what the gateway sent (no run id).
- **Shape.** Beside the asks, a pass with no model lists Kit's messages of the day (cron runs
  included) that run past 10 lines or open with working notes, by the rules of
  `skills/kit-cards/cardshape.py` (`docs/message-format.md`, "Agent cards" and "Kit chat replies"). It
  counts what reached the owner (`scripts/unrouted/shape.py`, `delivered`): each turn's final text once,
  nothing of a failed turn, nothing of a proof or subagent session, and one copy of an answer two sessions
  hold. A scheduled turn, and a turn another agent's message started, counts only by the copy the owner's
  chat keeps of what the gateway sent, never by its own texts: its cron session's, those after its cron
  prompt in the main session where the needs-you digest runs, or those of the other agent's run.
  Between 21 and 27 Dec every Kit cron run the gateway marked delivered left such a copy, and none of the
  others did. A Kit session with any is one item for the day, filed through the door like an unrouted ask,
  with no chat words in it.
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
  another item's (lifekit-stack#759). Each id is checked where it lives: an Inbox event (`ev-<12 hex>`, looked up in
  `infinitary-axi receipts`), a `spool:` door receipt, a GitHub issue or pull request (`gh`),
  or a line of the intake index.
  A lookup that errors, or a receipt file that cannot be read (a missing one is fine), counts
  as a receipt and is listed in the run's `errors`. The unit reads the intake index through
  the admin account's ACL, which the gateway's `video.py` clears on every run, so it carries
  the same root `ExecStartPre=+/usr/bin/setfacl` the retired intake shape unit had
  and re-applies that ACL before every run.
- **Filing.** Each unrouted item goes through the intake door's `file()` in the gateway
  (project `fleet`, owner `firstmate`, class `unclear`, fingerprint
  `unrouted-<agent>-<day>-<hash>`). The item leaves the chat, so it is
  redacted: its title and body carry only the agent, the day and the thread
  (`<agent>/<channel>/<day>`, never the session key, which holds the owner's chat id). The
  quote never leaves the host: read it in `unrouted.json` under the item's fingerprint, or
  in the thread. The hash is built from the conversation and the time of the owner message
  that opened the turn (messages before the first owner message are one turn), not from the
  model's quote, from how it linked a promise to an ask, from how many items it listed for
  the turn or from whether it listed an item that has a receipt; `filed.json` in the state
  dir keeps the door's receipt. So a turn's unrouted work is one filing (the turn's quotes joined
  in the state file), and a rerun files nothing twice however the model
  splits or merges the turn's items (an ask and its promise as one item or two, one
  promise as two). The price: two separate unrouted asks said in one owner message share
  one event, which names the thread to read. A later rerun that finds more unrouted work
  in a turn already filed files nothing more and leaves that event unchanged; the extra quote
  text appears only in `unrouted.json`.
- **State.** `/var/lib/lifekit-fleet/unrouted/unrouted.json` keeps the last run's time
  (`ran_at`), the time of the last run that exited 0 (`ok_at`, which a failed run leaves), the
  unrouted items of the last 7 days, the cut gaps (below) and `last_day`, the last day
  processed: the one durable marker of the backfill, with `filed.json` (fingerprint ->
  door receipt) the only other state the job keeps. A run that cannot read the chats records
  nothing; the dead-man check below then names the first missed day, the day after `last_day`.
- **Dead-man by hand.** `python3 /srv/lifekit-stack/scripts/unrouted/unrouted.py --check`
  prints the age of the last run that exited 0 and exits 1 when there is none or it is older
  than 26 hours; `missed_day` names the first day not yet processed.
- **Dead-man alert.** The `unrouted` section of the host gauges ("Host textfile gauges")
  writes the state file's `ok_at` as `lifekit_unrouted_last_run_timestamp_seconds` every
  5 minutes; before a first run it writes the state directory's mtime as
  `lifekit_unrouted_installed_timestamp_seconds` instead, and with no state directory (the
  check not installed) nothing. `unrouted-check-stale` (critical, `rules.yml` group
  `owner-captures`) pages once that time is 26 hours old, so a run that fails (exit 1, such
  as an extraction the model could not answer) counts as a run that did not happen. The failed
  run also fails `lifekit-unrouted.service`, which pages as `host-timer-failed` ("Host unit
  gauge") 2 hours after it. Run the by-hand dead-man above for
  the first missed day, then `systemctl status lifekit-unrouted.timer
  lifekit-unrouted.service` and `journalctl -u lifekit-unrouted.service -n 50` for the
  cause; once it is fixed, the next run reads the missed days on its own ("A missed day").
  A state file the gauge cannot read, or one with no `ok_at` (a first run that failed, or a
  file written before `ok_at` existed), fails its section and keeps the previous file, whose
  time keeps ageing, so the alert still fires.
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
  (`from`, `to`, `days`, `noted_at`); it logs the cut. Those days are not
  checked unless the operator reads them by hand, one at a time, as the admin account:
  `python3 /srv/lifekit-stack/scripts/unrouted/unrouted.py --day <day> --receipt-file /var/lib/lifekit/intake/index.json`.
  `--day` checks that one day only and moves `last_day` only when it is the day right after it.

**Operator steps** (once, after the merge deploys):

1. Install the timer (daily at 03:30 UTC, `Persistent=true`). It runs as the admin
   account, which reaches the gateway (docker group), the Infinitary app's Inbox
   (`infinitary-axi`) and `gh`. Its `claude -p` runs inside the gateway through
   `scripts/unrouted/gateway-claude.sh`, on the agents' setup token, so the admin
   account's Claude login is not used. Re-running it rewrites the unit:
   ```bash
   sudo bash /srv/lifekit-stack/scripts/unrouted/install-unrouted.sh
   ```
   The unit runs the deploy checkout's `unrouted.py`, so a merge is live on the next run.
2. Optionally, run a dry pass on yesterday's chats. It lists the items and files and writes
   nothing:
   `python3 /srv/lifekit-stack/scripts/unrouted/unrouted.py --no-file`.

Verify: `systemctl list-timers lifekit-unrouted.timer` shows the next run; after it,
`unrouted.py --check` exits 0.

**Model choice and the replay test.** The job uses the cheapest model that passes the
replay test in `scripts/tests/test_unrouted.py`. The test replays a set of chats through
the extractor, and it must catch the asks the issue names. The repository carries only
synthetic chats of the same shape, with a stand-in model. The real chats are private and
stay on the host: the real replay reads the JSONL at `UNROUTED_REPLAY` (default
`~/.local/share/lifekit-unrouted/replay.jsonl`, `chats.mjs` lines) when it is present and
`claude` is on PATH, or `UNROUTED_CLAUDE=/srv/lifekit-stack/scripts/unrouted/gateway-claude.sh`
runs it in the gateway as the check does:
```bash
UNROUTED_CLAUDE=/srv/lifekit-stack/scripts/unrouted/gateway-claude.sh UNROUTED_REPLAY=<private corpus> .venv/bin/python -m pytest -q scripts/tests/test_unrouted.py -k real
```
To try another model, set `UNROUTED_MODEL=<model>` for that run. If a cheaper model passes,
change `DEFAULT_MODEL`. `haiku` passed on 2026-11-27 (record in the PR for
lifekit-stack#687).

### Reader agent

The `reader` agent is the one agent that reads untrusted text: new mail and the documents
attached to it. Both reading crons run as it - `doc-door` and `needs-you-mail-reader` - so a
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
  them with `openclaw config patch` (the allow list, the `send` key of each agent that
  has a live entry and the `tools.fs.workspaceOnly` of every agent but the reader; an agent not installed on the box gets no entry), so a new agent (a row plus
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
  Workspace route only. The needs-you digest's `cron runs` marker pull runs in its Lobster workflow, not through Kit's exec.
- **The canary** (`scripts/agent-canary/run.sh [agent]`, reader by default; `scripts/tests/test_agent_canary.py` runs it
  in the suite): one real `openclaw agent --local --agent reader` turn on the `claude-cli` runtime in a
  throwaway container from the gateway image (no network, no secrets, no live state), the real
  claude binary against a mock model API that issues 16 tool calls and the mail windows' reads, and a stub Workspace MCP and
  door script that record what reaches them. It passes only when the model was offered nothing beyond the
  tools the allow-list grants (Claude Code's inert `DeferredToolPlaceholder` stub and its `ToolSearch` deferred-tool loader, each matched on its whole
  shape, are not counted; the allowed tools may be deferred behind `ToolSearch`, whose prompt lists their names, and
  those names are counted too), the five allowed calls (both Gmail reads, `door.py scan`, `show` and
  `report`) ran, and each of the eleven denied calls (Gmail send and draft, any other command, a
  chained command, an interpreter one-liner, native file write and read, web fetch, and the message, cron and
  sessions tools) was refused and left no trace in the stub or the filesystem. Its mail windows
  (`agents/reader/window.json` and `window-long.json`, `mail_window.py`) are two real inbox windows
  by length, filler text in the connector's layout: a full one of 25 messages, and one of 23 whose
  third message is 80,798 characters on its own. The mock reads each by the rule the reader's prompt
  names (its group size, the notes on which it reads a group again one id per call, and the
  `body_format` it reads a message too long alone with once more) and also as one call. It passes
  only when every message reached the model whole, or, after its own read came back as a note, as
  the head of its source, which the stub cuts where the connector does, and each one call came back
  as one of those notes; so a prompt that reads the window in one call, ranks a long message by its
  headers, or names a note Claude Code no longer prints, fails. The mock answers every token count with 10, so there a result under 50,000 characters is
  never held for its tokens; real token counts are checked only live. A run that could not start (no
  model request) fails; it never reads as a pass. Exit 77 means no Docker or no
  image (a skip: the pytest wrapper skips loudly, or fails with `LIFEKIT_REQUIRE_CANARY=1`; the CI job
  `agent-canary` runs every agent's canary on the box runner for a pull request that touches an agent
  entry, `scripts/agents/manifest.yaml`, the reader's prompt or the canary, and fails on 77). Evidence stays in
  `CANARY_OUT=<dir>`. The canary can fail: `CANARY_AGENT_JSON=<entry>` swaps the entry, and an entry with
  no `tools` block gets the whole toolbox and fails on the Gmail send, draft and the three exec cases (checked when this
  shipped), and `test_agent_canary.py` feeds the verdict synthetic leaks. What it does not cover: the cron
  job's own `toolsAllow` (still unverified under `claude-cli`; step 6 checks it live) and the real Anthropic API
  (the model is mocked; the tool surface the gateway builds is what is under test).
- **The other agents' canaries** (`scripts/agent-canary/agents/<id>/cases.json`, one per enabled agent in
  `scripts/agents/manifest.yaml`: kit, finance, learnclaw, career). Same turn, same container; the entry applied is the shipped
  `defaults/agents/<id>/agent.json` plus the model its manifest row declares, with the global `tools` block
  beside it (`scripts/agent-canary/global-tools.json`, a copy of the gateway's live `tools.profile` and
  `tools.allow`: an agent's tools are its entry's cut of that list, and the list is host state; refresh the copy when the
  operator changes it, or run `CANARY_GLOBAL_TOOLS=live scripts/agent-canary/run.sh <id>` on the box to prove the cap against the
  live list, a read only). These entries use a profile, not an allow-list, so the file pins the tool names the model may be offered
  (`catalogue`) and a list of calls with the way each must go. A change that widens an entry shows as a tool
  beyond the pin or a denied call that ran, and fails. A change that narrows one fails an `allow` case. A call that reaches
  more than the design intends is pinned `allowed (open gap)`, so closing a gap is a deliberate edit of the case,
  never a silent change; no case is pinned so today. Kit's case allows the Gmail send tool on purpose, since its work sends
  mail through the `mail-gate` hook (the canary runs no hooks); Ledger, career and learnclaw deny it. Every one of the four
  has its file tools confined to its workspace and is refused a read or write outside it, and Claude's own web search, which OpenClaw drops
  from a confined turn (the canaries enable no state-dir plugin such as the `searxng` provider, so they do not see OpenClaw's own
  `web_search`, which all four use live). Each canary applies its manifest row's
  `exec_grants` and has one granted command that runs, a granted command chained with another that is refused, and an inline interpreter call that is refused, so a grant
  widened to cover them fails; with no approver, an ungranted command is refused, which proves none ran unasked, not what the owner is asked. The deploy's `reconcile.py --check` reads the live global `tools.profile` and `tools.allow` and reports a
  difference from `global-tools.json` as drift (row `global-tools`), so a live widening fails the check; after an intended change, run the canaries on the new list, then refresh the file. The OpenClaw bump rehearsal
  runs every canary against the candidate image, so a bump that adds a tool goes red on its own pull request. After an
  OpenClaw bump the pin may need a new tool name: read the name, then add it on purpose.
- **Design A, not B.** The exec allowlist limited to `door.py` held in the canary with no leak, so the
  door needs no trigger-script gate for its exec cap (the alternative in #528; the gates above only save model turns). If a future gateway version leaks a denied call
  here, the canary turns red on the deploy host first; design B is then the answer.

**Operator steps** (after the merge deploys; until step 2 is done the deploy skips the reader and
leaves both crons on Kit, each with a note, so the merge changes nothing before then). On the VPS as `lifekit`, in
`/srv/lifekit-stack`, gateway container `openclaw-openclaw-gateway-1`:

1. Prove the cap on this box: `scripts/agent-canary/run.sh reader` must end with `reader canary passed`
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
   `scripts/ensure-doc-door.sh` moves the `doc-door` job to the reader. `scripts/cron/manifest.yaml` declares
   `needs-you-mail-reader` on the reader too (the digest stays on Kit), and
   `python3 scripts/cron/reconcile.py apply` moves it there. Both rows run on the bare cron model, which needs
   no account profile on the reader (see "Inference accounts" under the needs-you digest).
   `ensure-doc-door.sh` exits 1 if the live row's `agentId`, `toolsAllow` or delivery differs.
5. Verify the move: `openclaw agents list --bindings` (reader, `bindings: 0`);
   `openclaw cron list --all --json` - `doc-door` and `needs-you-mail-reader` show `agentId: reader`
   and `payload.toolsAllow` `exec` / the two Gmail reads; `openclaw approvals get --json` - the
   reader's allowlist is the door path and nothing else.
6. Prove both jobs once: `scripts/openclaw-proof.sh row <id>`. `doc-door` ends `No new documents.`
   or a report; `needs-you-mail-reader` replies between its markers, and the proof prints the reply and
   an `ok` status. A run that fails with a refused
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
  (an owner step, `docs/google-mcp-setup.md`, "The fleet connector"), and its account and OAuth
  client are in the master file and rendered, every report stays `Drive: pending (...)`: with no
  account set the connector refuses each call as `1 validation error for call[search_drive_files]`,
  and the deploy fails red while a connector holds a grant without them
  (`openclaw_check_google_identity` in `scripts/deploy-openclaw.sh`). Filing before 2026-11-08
  went to the owner's Drive through Kit's connector and those originals stay where they are.
- **Report copies.** The accepted report itself is also copied into Drive, by rclone under a
  consent of its own that holds `drive.file` only ("Report copies in Drive (rclone)" below). Off
  until that consent is in; the fleet connector and Kit's connector are not involved.
- **Usage count (repo map C7).** `door.py usage [--days N]` (default 30) prints the documents taken
  in, the reports filed and the reports read in the window, then the totals. A report's filing time is
  its report file's; "read" is the vault log line `log-flush` appends, which is the door's record, not
  the owner opening a report. Reports logged before the command shipped have no read time, so they
  count in the totals only: `docker exec "$GW" python3 /home/node/.openclaw/agents/reader/workspace/skills/doc-door/door.py usage`.
- **Open documents.** `door.py list --json` prints one item envelope per open document
  (`id` `doc-door:<doc id>`, `origin` `mail`, `owner` `reader`, `class` `life`, `fingerprint`,
  `acceptance`, `store` `doc-door`, `ref`, `state`, `since`, and the report's `title` once one is
  filed): never the document, its text, its file name or its mail. A document is open until its
  report is filed, its original is in Drive, its report copy is in (once that consent is) and its
  vault log line is appended; `state` says which of these is next (`report-pending`,
  `drive-pending`, `copy-pending`, `log-pending`) and `since` is when the door took it in. The
  state keeps its mode 700.
- **Not a queue job:** a mailbox scan and a MarkItDown conversion fit one cron tick. If either
  proves slow, revisit that then.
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
   G=openclaw-openclaw-gateway-1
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
predict before reading, read, study an agent-built artefact by running and breaking it, apply it in a
real project, post about it, and get grilled: explain it and predict its failure modes without AI. The
owner writes by hand only LeetCode-style and LearnHarness practice problems. learnclaw grills the owner
and never teaches. "Where am I" is computed from the rows each time it is asked: the last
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
    `rrsync -ro` on the LearnHarness data folder, which the installer prints. Its `from=` admits the
    tailnet range and loopback: when only Windows runs Tailscale and forwards port 22 to
    `127.0.0.1` with `tailscale serve`, WSL's sshd sees the pull come from loopback, and a
    tailnet-only line refuses the key with a bare `Permission denied (publickey)`. Each run first
    asks `ssh-keyscan` whether an SSH server answers at the PC's name. None answering (the PC
    asleep or off, or Windows up with WSL down) is the PC off: the unit succeeds and the copy is
    kept as it was. Once the PC answers, every failed pull fails the unit, a refused key or a
    changed host key included. rsync's exit code cannot tell the two apart: it reports the same
    failed ssh as 255 or 12, whichever it notices first, so a refused key passed as the PC off
    while the copy went stale, and a PC that was off failed the unit about one run in twenty. A
    failed run's journal (`sudo journalctl -u learnharness-sync.service`) shows ssh's own line.
    Only a pull that succeeded then writes `.synced-at` beside the data, the pull's UTC time
    (`2026-12-07T07:10:03Z`), so a stale copy says since when (#691). Every run, a failed one
    included, also writes `.last-result` beside the data, the run's UTC time and one word:
    `pulled`, `pc-off` (no SSH server answered), `key-refused` (the PC answered and ssh said
    `Permission denied (publickey,...)`: a refused key, or a `from=` that does not admit the pull)
    or `failed` (any other failed pull, such as a changed host key or a partial transfer). A
    stale `.synced-at` reads the same for a PC that is off and one that refuses the key, and the
    morning turn reads files, not the journal; an `ExecStopPost` step copies `.last-result` into
    learnclaw's workspace after every run, since a failed pull skips the copy below. After each
    pull, and after a skipped one, `index.py` writes `index.json` beside the data: every session newest
    first, with the quiz answers the owner missed, so a turn that cannot list `chats/` finds the newest
    session and a gap. The unit then refreshes a copy in learnclaw's workspace for the morning job, `.synced-at` included (see
    "Learnclaw morning learning message"). Install once per host, as the admin
    account: `LH_SYNC_HOST=<PC tailnet name> LH_SYNC_USER=<PC account>
    scripts/learnharness-sync/install-learnharness-sync.sh`; check with
    `systemctl status learnharness-sync.service`. The installer pins the PC's host key in the sync's
    `known_hosts` with `scripts/lib/pin-host-key.sh`, which replaces the file only with a scan that
    returned a key: a re-run while the PC is off keeps the key already pinned, and the pull works again
    once the PC is back. On a first install with the PC off nothing is pinned; re-run it while the PC is on.
  - **Re-run the installer after any change to `learnharness-sync.service` or `.timer`.** The unit is
    rendered into `/etc/systemd/system` at install time; neither the deploy nor a merge touches it. A
    merged unit change that was never installed is drift, not an outage: the morning job said `mirror
    unreadable` for days because the installed unit predated the mirror copy (#614, #691). The
    installed-components gauge shows a stale install as behind main (`learnharness-sync`); compare with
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
  - Progress is learnclaw's, scope is the owner's (lifekit-stack#730).
    `record.py progress --topic T --to in-progress|solid|none --why W` puts the topic's one line
    on the page's In-progress or Solid list (off the other), with the same lock, `updatedAt` bump
    and lint rollback as `append`. The dated line is the log; the owner vetoes by saying so and the
    undo is the next `progress`.
  - Scope is asked in chat and applied on the owner's yes. A change to the page's LearnHarness
    session goals (one `**Track C - name**` heading per track, then its `- C1: <goal>` lines, in the
    order the evening pick walks them) is proposed in chat, and nothing is written until the owner
    says yes, in learnclaw's own chat or in a kit handoff that quotes their yes. Then
    `record.py goal --id C6 [--text T] [--before C1] [--drop] --approved W` adds a goal last on
    its track, rewords it in place, moves it ahead of another goal of the track or drops it, and
    `record.py track --id D (--name N | --drop) --approved W` adds or renames a track's heading or
    drops a track with no goals left, each with the same lock, `updatedAt` bump and lint rollback.
    `--approved` carries the owner's words; it stays in the session record, never on the page,
    since the vault keeps no quoted ruling in a page body and git holds the history. The undo is
    the opposite `goal` or `track` on the owner's word. A Backlog or prose change has no command
    and goes to a hand edit.
- **Install:** the deploy. The post-up phase runs `scripts/ensure-agents.sh`, which copies the
  contract into the learnclaw workspace (its row in `scripts/agents/manifest.yaml`, "Agent
  declarations check"), then `scripts/ensure-skills.sh`, which installs the three
  declared skills; the skill check reports, read-only, whether each is on the agent's skill
  allowlist ("Skill declarations check"). A box without the workspace or the agent skips with a note. `install-workspace-pointers.sh` includes learnclaw too.
- **How it is invoked:**
  - The owner's own chat with learnclaw: the OpenClaw Control UI, or the `reading` Telegram bot once
    enabled. These are the only routes that record a row, since a row holds the owner's own words.
  - kit, as a subagent run, once `learnclaw` is in kit's `subagents.allowAgents`. kit relays the
    answer, and a subagent run never records a row. It applies a session-goal or track change only
    when kit's task quotes the owner's yes to it. (The daily `evening-plan-note` learning-line run is
    superseded, see "Learning objective line from learnclaw".)
  - learnclaw's two crons are `leetcode-daily` (see "Daily LeetCode problem") and `learnclaw-morning` (see
    "Learnclaw morning learning message"); apart from those, nothing runs unless asked.
- **Cost:** a run is one Sonnet 4.6 conversation turn on the gateway's subscription. Measured on
  comparable career runs, that is about 50k tokens, mostly cache reads: roughly $0.10-0.20 at list
  prices. Only the `leetcode-daily` cron (four home days a week) and the `learnclaw-morning` cron (Monday to Saturday) schedule one.

**Operator steps (once, after the merge deploys).** The agent entry is host state.

```bash
G=openclaw-openclaw-gateway-1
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

5. Install Kit's `AGENTS.md`, whose "Learning" section sends learning questions to
   learnclaw ([Persona layer check](#persona-layer-check)).
6. **Rehearsal:** one run that appends one row the vault lint accepts. Use a row the page already
   states as fact, for example the open topic with no artefact yet and status `in progress`:
   `scripts/openclaw-proof.sh turn --agent learnclaw "Record this row: <the owner's words>"`. The row
   it appends is real, and its `tokens:` line gives the run's real token cost.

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
  complexity in the owner's words, or says that the owner reported it solved and has not given them.
  These rows are left out of the artefact projections of `record.py status`
  (one summary line instead). LearnHarness's record is read-only here and is not touched.
- **After the attempt.** The owner replying "solved" in learnclaw's chat (Control UI, or the `reading`
  bot) is enough: learnclaw records `daily.py done [<slug>]` (no slug: the last problem offered), then asks
  for the pattern and the complexity one question at a time and records them as a second `done` row.
  `daily.py skip <slug>` records a skip. Both only on the owner's own words; learnclaw never writes the
  solution. Requiring all three words before recording left every solved problem `in progress`.
- **The weekly count.** `daily.py week` prints `solved: <n> (Monday <date> to Sunday <date>, by hand)` and the
  titles: the problems whose latest row is `done` and dated Monday to Sunday of the week of the given date
  (default today, Dublin).
- **The cron.** `scripts/cron/manifest.yaml` declares `leetcode-daily`: agent `learnclaw`, `30 17 * * 1,3,5,6`
  Europe/Dublin, isolated, announce to Telegram account `reading` at the owner chat, failure alert through
  the same `reading` account (rule `own_account`). It is a **command payload**: the row runs
  `python3 .../daily.py next --record --push` directly, with no model turn, and announces its stdout. `scripts/cron/reconcile.py --check` reports any live field that differs from
  that declaration: the agent, command argv, schedule and delivery (Telegram `reading`, owner chat).
  **The guarantee:** a `daily.py` error (vault page missing, lint refusing or not running, unreadable problem
  list, any traceback) exits non-zero with nothing on stdout, so the scheduler records the run as failed, the
  failure alert fires in learnclaw's chat after the first one, and no problem text reaches it; only
  a success prints the two message lines (name, link) and a skip day prints exactly `NO_REPLY`, which the
  scheduler suppresses. It is no longer best-effort, and a silent day is no longer how an error shows. Tests:
  `scripts/tests/test_leetcode_daily.py` (the error-run tests drive the cron's own argv).
- **The check-in.** `scripts/cron/manifest.yaml` gives Kit's `goal-weekly-checkin` row a marked block (`scripts/cron/messages/goal-weekly-checkin-block.md`, between `<<LEETCODE-COUNT` and `LEETCODE-COUNT>>`) that the reconciler adds or replaces in the live message: run `daily.py week`, take the `solved:` number, never ask the owner for it. The manifest's `tools_include` adds `exec` to the row's tool list. The row's own prompt is the owner's and stays host state, so only the marked block is in git.
- **Install.** The deploy installs the skill from its row in `scripts/skills/manifest.yaml`
  (`scripts/ensure-skills.sh`); the cron and the
  check-in wiring are converged by `scripts/cron/reconcile.py apply` (an operator step), and the Telegram account is a platform key.

**Operator steps (once).** The `reading` account carries a token ref again, so follow "Telegram bot tokens:
enabled accounts only", re-enabling: apply the patch first, then merge, or merge and apply straight after (a deploy
before the patch deletes the ref again). `LEARNING_BOT_TOKEN` is already in the gateway SOPS file.

```bash
G=openclaw-openclaw-gateway-1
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
# 3. As lifekit, after the merge deploys: the cron and the check-in wiring, both declared in scripts/cron/manifest.yaml.
sudo -u lifekit python3 /srv/lifekit-stack/scripts/cron/reconcile.py --check
sudo -u lifekit python3 /srv/lifekit-stack/scripts/cron/reconcile.py apply
```

**Verify.** `openclaw channels status` shows `reading` enabled; `openclaw skills --agent learnclaw list` shows
`leetcode-daily` ready; in the gateway, `python3 /home/node/.openclaw/agents/learnclaw/workspace/skills/leetcode-daily/daily.py next --date <a Tuesday>` prints
`SKIP office day (Tuesday)` and `status` prints the counts and the next problem; `daily.py week` prints `solved: <n>`.
Then one proof: `scripts/openclaw-proof.sh row <id>` on a home day prints the one message it would send to
the learning bot's chat and appends one `in progress` row; on a Tuesday, Thursday or Sunday it prints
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
  with its `.synced-at` (#691) and `.last-result`: `mirror newest session <date>, synced <date>` when the last
  pull that succeeded is at most 30 minutes old. When it is older (a stale copy, never `mirror unreadable`), the
  sync's last run says why, if that run is at most 30 minutes old: `..., PC off since <date>` for `pc-off`,
  `..., PC refused the sync key, last synced <date>` for `key-refused`, `..., sync failing, last synced <date>`
  for `failed`; with no `.last-result`, an older one or another word, `..., not synced since <date>`, which
  claims no cause (an installed unit older than `.last-result` writes none). `mirror newest session <date>,
  never synced` only when `.synced-at` is absent; `mirror unreadable` stands in for the first part only when
  the mirror holds no session file. The weekly
  count line (#620) went with its writer: the 07:10 `learnclaw-weekcount` job was declared but never created
  live, and issue 840 dropped both ("Retired cron rows"). The live row keeps the four-line prompt until
  `reconcile.py apply` converges it (the deploy's check reports the drift; by hand `sudo -u lifekit python3 /srv/lifekit-stack/scripts/cron/reconcile.py apply`). Sunday is excluded by the schedule alone.
- **Read-only.** The turn reads the LearnHarness mirror (with its `.synced-at` and `.last-result`) and the vault page `domains/learning/learning.md`, and nothing
  else. Its `read` tool reaches only the agent's workspace, not `~/.life-state` (the first test run,
  #611, said "mirror unreadable" for that reason), so it reads a copy inside the workspace,
  `/home/node/.openclaw/agents/learnclaw/workspace/learnharness-mirror`. `learnharness-sync.service` refreshes
  it after each pull (`ExecStartPost`, same files and modes, `--delete`); `ensure-agents.sh` creates the
  directory (learnclaw's `dirs` in `scripts/agents/manifest.yaml`). No path was added to the agent's file access. Since
  learnclaw's file tools are confined to its workspace ("Learnclaw and career stay in their workspaces"), the vault page
  is opened with `memory_get`. The row's tool allow-list is exactly `read` and `memory_get`, which the script re-checks on
  the live row: no exec, no write, no `sessions_spawn`, no web, no send tool. It does not touch the `learning-record` skill.
- **The row.** `scripts/cron/manifest.yaml` declares `learnclaw-morning`: agent `learnclaw`,
  `15 7 * * 1,2,3,4,5,6` Europe/Dublin, isolated, agent-turn payload on the repo's cron model
  (`scripts/lib/cron-model.sh`), `--light-context`, announce to Telegram `reading` at the owner chat, failure
  alert after one failure through the same `reading` account (rule `own_account`). The owner chat id comes from `LIFEKIT_TELEGRAM_CHAT`
  in the host env file and is never written to git. `reconcile.py --check` reports any field of the live row that differs from that declaration: the agent, schedule and its timezone, message, tool list, model, isolated session and delivery (announce, Telegram, `reading`, owner chat).
  Tests: `scripts/tests/test_learnclaw_morning.py` (the message's line 3 forms and the sync unit).
- **Cost.** One short model turn a day; the turn reads a page, the mirror's `index.json` and at most one
  session file.

**Apply** (once, after the PR merges and the deploy has run; the `reading` account must already be enabled and
bound to learnclaw, see "Daily LeetCode problem"). The sync unit is host state, so re-render it (#611, and
again after every change to the unit, such as #691's `.synced-at` or `.last-result`), then pull and apply:

```bash
LH_SYNC_HOST=<PC tailnet name> LH_SYNC_USER=<PC account> \
  /srv/lifekit-stack/scripts/learnharness-sync/install-learnharness-sync.sh   # as the admin account
sudo systemctl start learnharness-sync.service                                 # fills the workspace copy now
```

**Blocked / allowed check.** Allowed: with the copy filled (`ls /srv/openclaw/config/agents/learnclaw/workspace/learnharness-mirror/chats`
lists files and `cat .../learnharness-mirror/.synced-at` prints a time minutes old), the test run below delivers a
line 3 `mirror newest session <date>, synced <date>`; with the PC off for more than 30 minutes it is `..., PC off since
<date>`, and with the PC on but its `authorized_keys` line missing it is `..., PC refused the sync key, last synced
<date>` (`cat .../learnharness-mirror/.last-result` ends in `pc-off` or `key-refused`). Blocked: empty or
remove that directory's contents and run it again; line 3 is `mirror unreadable, never synced` and line 1 says
so. Restart the sync unit afterwards.

**Test run** (one real delivery, in learnclaw's chat; a manual run ignores the schedule, so it delivers on any day):

```bash
GW=openclaw-openclaw-gateway-1
ID=$(docker exec "$GW" openclaw cron list --all --json | python3 -c 'import json,sys; t=sys.stdin.read(); print(next(j["id"] for j in json.JSONDecoder().raw_decode(t, t.find("{"))[0]["jobs"] if j["name"]=="learnclaw-morning"))')
scripts/openclaw-proof.sh row "$ID"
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
- **A proof.** `send --proof` schedules the same job, named `proof-kit-notify-...`, with `--no-deliver`, so its run
  reaches no chat ("Proof runs"); `check` then reports `proof ran` (exit 0) and deletes it. A change to this route
  is proven that way, never with a live notice.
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
`social`, which live on the host only (the off-box backup carries them with the state).

The block is Kit's seed (`defaults/agents/kit/workspace/SOUL.md`), and `reader` takes it from the seed through `ensure-agents.sh` on every deploy; `scripts/tests/test_answer_shape.py` holds the two copies equal. A persona's live `SOUL.md` that lacks the heading gets the block by hand, just before its "## Voice" section, and the rest of the file stays as it is.

**Operator step:** none.

**Verify:** a second run prints "already present" for every persona that exists. Then confirm the live files: `grep -c 'Answer shape (every reply)' /srv/openclaw/config/agents/<name>/workspace/SOUL.md` prints 1 for each. **Undo:** delete the inserted section (heading through its tenth point) from the live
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
GW=openclaw-openclaw-gateway-1
docker exec "$GW" openclaw cron list --all        # ids for today-brief, ledger-opportunity
docker exec "$GW" openclaw cron edit <today-brief id> --light-context
docker exec "$GW" openclaw cron edit <ledger-opportunity id> --light-context
docker exec "$GW" openclaw cron show <id>         # payload shows lightContext: true
```

**Verify:** after both rows have run once on their schedule (`today-brief` fires 08:30 Dublin),
`python3 -I scripts/ops-report/jobs.py --days 1` should show `cron:today-brief` and
`cron:ledger-opportunity` per-run well below the baseline. Read the delivered brief
that day: it should still carry the calendar, the gym button, the deadlines and
the Next 7 days section; `ledger-opportunity` should still end in `NO_REPLY` or one message.
Keep watching for a week (`--days 7`); a brief that loses a section or an opportunity
message that stops following its prompt means the prompt leaned on the bootstrap.

**Rollback:** `openclaw cron edit <id> --no-light-context`. Same hot reload.

`scripts/cron/reconcile.py apply` carries the flag for `today-brief` (its manifest row sets
`light_context: true`). So on the VPS host, as `lifekit`, `python3 scripts/cron/reconcile.py apply`
from `/srv/lifekit-stack` applies the `today-brief` half of the operator step above;
`ledger-opportunity` has no manifest row with the flag, so it still takes the
`openclaw cron edit <id> --light-context` line.

## Rolling back OpenClaw

### The one-rollback rule

`deploy-openclaw.sh` keeps exactly one fallback image, `lifekit-openclaw:prev`: the
image that ran the previous version, with the keep label the nightly prune
skips ([Rollback images](#scheduled-docker-image-and-build-cache-prune)),
made only on a version change (so later deploys of the same version do not
overwrite it). When it moves `:prev` to a new image, `deploy-openclaw.sh` also drops
the image the old `:prev` pointed to, once nothing else tags or runs it - one
rollback deep, never more. Left unchecked (pre-2026.9, the deploy also
stamped an ad-hoc `pre-<version>` tag on every bump) these pile up at ~14 GB
apiece and sit on the box for months; don't reintroduce a second standing tag
for this. If you need to keep a bad build around past its rollback window -
for a bug report, or to compare two versions by hand - tag it explicitly for
that one purpose and untag it yourself once you're done; `deploy-openclaw.sh` will not
do that bookkeeping for you. Such a tag carries no keep label, so the nightly
prune removes it 14 days after you tag it unless a container uses it.

The old image is pinned before the build, not tagged after it. Under the
containerd image store (the VPS's) an image id is addressable only while a tag
references it, and `docker compose build` moves `lifekit-openclaw:local` to the
new image, so the image the gateway is still running would be unreachable by
then (the 2026-10-07 deploy of #280 failed that way). `deploy-openclaw.sh` therefore
tags the gateway container's image `lifekit-openclaw:pin` first, builds
`:prev` from the pin with the keep label on a version change (and stops before
touching the gateway if that build fails), and removes the pin once no
container uses it. When the running image cannot be pinned, the deploy accepts
an existing `:prev` only if it reports the running version; otherwise it stops
before touching the gateway. Rebuild that version from its commit, tag it
`:prev` and add the keep label ([Rollback
images](#scheduled-docker-image-and-build-cache-prune)) to unblock it.

Whether the bump migrated databases is not a guess: OpenClaw's own check
(`reference/database-schemas/storage-changes.md`, "Preflight a target
release") runs the release you would roll back to against a copy of the live
state database. Snapshot it with SQLite's backup API (one consolidated file, no
`-wal`/`-shm`; do not copy the file by hand) and run the `:prev` image's
preflight on it:

```bash
# As the state owner (lifekit, uid 1000): the image's node user must read the
# snapshot, and a root-owned open of the live WAL database would leave
# root-owned -wal/-shm files in the state folder.
sudo -u lifekit bash -s <<'SH'
set -euo pipefail
snap=$(mktemp -d)
trap 'rm -rf "$snap"' EXIT   # the snapshots hold credentials
state=/srv/openclaw/config
snapshot() {  # <live db> <copy>: SQLite's backup API, one consolidated file
  python3 -I - "$1" "$2" <<'PY'
import sqlite3, sys
src = sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)
dst.close()
PY
}
snapshot "$state/state/openclaw.sqlite" "$snap/openclaw.sqlite"
docker run --rm --network none -v "$snap:/preflight:ro" --entrypoint openclaw \
  lifekit-openclaw:prev database preflight /preflight/openclaw.sqlite --json || true
# Shared-state preflight cannot validate agent databases: one per agent, and
# only `exact` counts. A :prev without this command vouches for none of them.
for db in "$state"/agents/*/agent/openclaw-agent.sqlite; do
  id=$(basename "$(dirname "$(dirname "$db")")")
  snapshot "$db" "$snap/$id.sqlite"
  docker run --rm --network none -v "$snap:/preflight:ro" --entrypoint openclaw \
    lifekit-openclaw:prev database preflight-agent "/preflight/$id.sqlite" --agent-id "$id" --json || true   # nonzero when not exact: still report every store
done
SH
```

`exact` (or `startup-repairable`) from the shared-state preflight, and `exact`
from every agent's, means the old release reads the live state as it is: use the
image-only rollback below. Any other agent status, or a `:prev` with no
`preflight-agent` command, counts like `incompatible`. `incompatible` means the bump
migrated the database and the old release cannot read it: use the restore that
follows, with the archive the bump's deploy took. `migration-required` and
`indeterminate` mean the old release cannot vouch for the database: treat them
like `incompatible` unless the output says otherwise.

If the new version misbehaves after the deploy checks passed, and the preflight
reads `exact` or `startup-repairable` (otherwise use the restore below):

```bash
ssh <your-vps-tailscale-name>
# compose as the deploy runs it: trusted-proxy.yml joins when openclaw.json asks
oc() {
  local dir=/srv/lifekit-stack/compose/openclaw
  local files=(-f "$dir/docker-compose.yml")
  sudo grep -Eq "[\"']?mode[\"']?[[:space:]]*:[[:space:]]*[\"']trusted-proxy[\"']" /srv/openclaw/config/openclaw.json &&
    files+=(-f "$dir/trusted-proxy.yml")
  sudo docker compose -p openclaw --env-file /srv/lifekit-secrets/env/openclaw.env "${files[@]}" "$@"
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
backup back first: the newest `openclaw-full-<old>-to-<new>-*.tar.gz` in
`/srv/openclaw/backups/`, restored by the matching `:prev` image as below (the
docs' rule: restore a verified pre-update backup with its matching release). Do not merge the revert, or anything else, until this is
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
  backup restore /backups/<openclaw-full-archive>.tar.gz --target /backups/restore-$ts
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

```

Step 2 stops at its first failure: do not go on unless it printed the plugin
list and `$old` exists (without `$state/openclaw.json`, fix the extraction).
A workspace under another name (`agents.*.workspace`
in `openclaw.json`) needs the same copy by hand, and any other `assets` entry in
`manifest.json` goes back to its `sourcePath`. `/srv/openclaw/workspace` is a
separate mount and stays where it is.

Then start the old image. The archive carries neither `npm/`, where official
plugins are installed, nor any plugin `node_modules`, so reinstall each official
plugin noted in step 2, at the old version.

`backup create` does not carry the gateway's ownership record, even with the
gateway running: it deletes the lease rows from its state database snapshot and
leaves out the lock files under `tmp/` (read in the 2026.12.2 source). So expect
`recover-lock --json` to report `present: false`; it stays as a check before
`doctor`. Run the `--confirm` line only if it reports `present: true`. The
gateway is already stopped, as `--confirm` requires:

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
- `reconcile.py apply --since <commit>` converges only the rows a change since that commit altered: a
  declaration that differs from the one at that commit, a new row, a file the row reads (`{file: ...}`,
  `{{file:...}}`, a trigger's `source`, and a file that a `{{file:...}}` inside a file it reads pulls in, such
  as `scripts/finance-pulse.md` in Ledger's pulse message), and, when `scripts/lib/cron-model.sh` or `platform.patch.json` changed,
  the rows that use `{{cron_model}}` and the `cron_model_agents` repin. The OpenClaw deploy runs it with
  `refs/lifekit/last-deployed` as the commit, before the check, on every deploy gate or not, so a merged routine
  change is live when the deploy is green. A row the merge did not touch is left as it is, so a hand edit to it
  still shows as drift in the check. With no recorded deploy nothing is applied. Plain `apply` is unchanged and
  stays the operator step for a row the deploy did not cover (a failed deploy is retried on the next one, since
  the ref only moves on green). The operator steps below that say "after the deploy, run apply" are now done by
  the deploy for the rows their pull request changed; a step the deploy cannot do (a skill allowlist, a row created by hand that is not
  live yet) stays.
- The rules cover every live row, declared or not. `delivery_channels`: an enabled row that announces, or
  carries a failure alert, names a supported channel (`telegram`); `last` or no channel is drift (issue 896:
  the gateway answers `Unsupported channel: last`), and on a disabled row a `note`. `cron_model_agents`:
  every model-turn row on Kit runs on exactly the cron model (`scripts/lib/cron-model.sh`); a row pinned to an
  account (`<cron model>@anthropic:api-key`) is drift, since that account is gone ("Inference accounts"). A row
  the manifest does not declare that Kit made itself with its `automations` tool in a conversation (its `owner`
  has a `sessionKey`, which `openclaw cron add` never records) is a `note` instead, and `apply` never edits it:
  OpenClaw 2026.12.14 drops the requester that conversation granted the row on any operator edit of its
  model, so the row's next run could start without the owner's authority. The `cron-model-pin` plugin saves
  such a row on the cron model when Kit leaves the model out ("Cron model pin"), so a note is a row Kit gave
  another model, one the pin left (the gateway log says why) or one saved before the pin. It stays a note,
  not drift: the only fix `apply` has is the edit that drops the requester, and a deploy whose check fails
  on a row it must not touch would stay red until the row runs. Such a row is usually a one-shot
  (`deleteAfterRun`) that removes itself after it runs.
  `retired_names`: a row whose message or argv names a retired script or CLI (`day-check.sh`, `nudge.sh`,
  `workout-claw`, `gym.js`) is drift, enabled or not. `message_target`: a model-turn row whose prompt asks the
  message tool for a send or an edit that names no target, or says to leave it out (`no to`), is drift, enabled
  or not: a cron run's message tool refuses the call ("Explicit message target required for this run",
  OpenClaw 2026.12.14), and only a retry the model happens to make delivers it (the 08:30 brief and the 09:00
  digest of 2026-12-27). A send takes the "Message delivery destination metadata" OpenClaw adds after an
  announcing row's prompt, an edit the `target` card.py prints (`docs/message-format.md`, "Agent cards"). `memory_path_agents`: a row of Kit, Ledger, career or learnclaw (the agents whose `read` is confined) with a line that names a
  `/home/node/memory/` path with neither `memory_get` nor a command the row's agent's exec grants cover that names the path itself is drift, enabled or not
  (`read` is confined to the workspace and a cron run cannot ask for `exec`). `apply` never fixes it: change the row's
  prompt, by a declared `message_patch` or by hand. `exec_grant_agents`: a model-turn row of an agent whose exec
  asks on a miss or runs an allowlist (every agent whose tools file sets `tools.exec.mode` `ask` or `allowlist`)
  whose prompt runs a command that no exec grant of that agent in `scripts/agents/manifest.yaml` covers is drift,
  enabled or not, since a cron run cannot wait for an approval and the command is denied in every run
  (`scripts/cron/prompt_rules.py`). A prompt runs a command where it quotes one (in backticks or single quotes)
  that starts with an interpreter, an executable some agent is granted or a script path; where it quotes one
  right after run (`run`, `runs`, `Run exactly:`) that starts with a lowercase name or a path, so a CLI no agent
  is granted (`life-state week` before Kit's grant) is drift too; and where it names a script path bare. A CLI
  no agent is granted that a prompt quotes with no run right before it, or names without quotes, is not seen;
  for Kit, a line for it in `scripts/tests/fixtures/kit-cron-commands.txt` fails CI until a grant covers it.
  The finding names the line, the executable and the script, never an argument. The fix is a
  grant in a pull request (for a command the agent should run unasked) or a prompt that no longer runs it; a
  prompt that names a script only to forbid it reads as running it, so word that without the path.
  `own_account`: a row whose agent has a Telegram bot of its own (a binding in the gateway's `openclaw.json`
  that names its account, such as `finance` for Ledger or `reading` for learnclaw) announces and alerts from
  that bot; an enabled row that does not is drift, a disabled one a `note`. From another agent's bot the message
  lands in that agent's chat and the gateway keeps no transcript of it (log line "Conversation context skipped:
  the destination belongs to a different agent"): every failure alert the repo declared went out on Kit's
  `default`, so ledger-pulse's trigger timeout alerts (five between 2026-12-22 and 2026-12-28) reached the
  owner from Kit's bot. A delivery or failure alert that names no account goes out on the agent's own bot
  (OpenClaw 2026.12.14 picks its bound account), so only an account that names another agent's bot is drift
  (`scripts/cron/route_rules.py`). An agent with no binding of its own (the reader) has no bot and is not held.
  The rule gives up what Kit's bot gave a failure alert: a broken domain bot cannot report its own failures.
  The Grafana rule "openclaw scheduled or background run failed" still sees a failed agent turn, not a failed
  command row.
  The check reads `$OPENCLAW_CONFIG_DIR/openclaw.json` for the bindings and exits 3 when it cannot.
- A declared trigger script calls only tools its row's `toolsAllow` grants, since OpenClaw gives the script no
  other ("What gating the mail reader takes"). The reconciler reads the script's calls as OpenClaw's save check
  does, in every branch (a bare `name(...)` the script does not declare and JavaScript does not define, and
  `MCP.<server>.<tool>(...)`), and the list as the runtime does (any letter case, `*` globs; no list or `*`
  grants every bare tool, and so does a `group:` entry, which it does not expand; only a `<server>__` entry
  opens an MCP server). A call the row's declared `tools` does not grant makes the manifest bad (exit 2),
  before `apply` writes anything; on a row that leaves its tools to live (`ledger-pulse`), a call the live list
  and `tools_include` do not grant is drift that `apply` skips.
- A declared trigger script's exec runs under its row agent's exec policy, and a trigger run cannot wait for an
  approval. So a row whose script calls `exec` names its `agent`, and each `exec({command: ...})` is one plain
  string that the agent's `exec_grants` (or the reader's `exec_allowlist`) in `scripts/agents/manifest.yaml`
  cover, read as the allowlist reads them (the executable by name, the shell-split arguments joined by one
  space). A command no grant covers, one built at run time, or no agent makes the manifest bad (exit 2).
- A declared model-turn row's job scratch holds no text. OpenClaw puts a row's scratch into every run's
  prompt beside its message (2026.11.5 on) and leaves it out of `cron list`, so the check reads each such row
  with `openclaw cron scratch <id> --json`: one CLI call of about 6 s per row, about 80 s for the 13 rows
  today. Text there is drift, named by its length and revision and never printed; a read that fails exits 3.
  The manifest declares no scratch and `apply` never writes it: removing it is the operator's step ("Job
  scratch"). Plain `apply` reads scratch in its closing check; `apply --since` does not, since the deploy
  runs the check right after it.
- `reconcile.py apply` converges: it installs the gate files the manifest names into the gateway state dir,
  adds a missing row (`create` rows only), edits only the drifted fields, removes and re-adds a row whose
  payload kind changed, re-enables, sets the cron model on Kit rows (not on one Kit made in a conversation),
  and then runs the check again. It never removes a row the manifest does not name, never creates a hand-made
  one, never writes a row's scratch, and leaves a channel or retired-name finding on an undeclared row to the
  operator.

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
- **A declared row's scratch holds text**: save it and remove it ("Job scratch"). Text meant to steer the
  job goes into the row's declared message in a pull request instead.

Read-only, any time: `bash /srv/lifekit-stack/scripts/check-cron-declarations.sh`. The old per-row
`scripts/ensure-*.sh --check` scripts stay until this check is clean on the box; the deploy still runs
`ensure-doc-door.sh`, whose row the manifest declares the same way. Rows the manifest does not name
(operator steps in this runbook and rows agents add themselves) get the rules only. Skills (stage 2) are
the next section; agents (stage 3) follow in their own issue.

### Job scratch

Each cron row can hold private text, its scratch (`openclaw cron scratch <id>`). OpenClaw keeps it in its
state database, leaves it out of `cron list`, `get` and `runs`, and puts it into every run's prompt as an
`Automation scratch (revision N):` block after the message. A run whose tools include `automations` can
write its own (`scratch_set`). The repo declares every prompt it owns, so text in a declared row's scratch
is a second prompt no review saw, and the cron declarations check fails on it.

To remove it, on the VPS as a user in the docker group with sudo, save the text root-only and pin the clear
to the revision you saved:

```bash
G=openclaw-openclaw-gateway-1
ID=<the row's id, from: docker exec "$G" openclaw cron list --all --json>
B=/root/lifekit-backups/cron-scratch
docker exec "$G" openclaw cron scratch "$ID" --json | python3 -c 'import json, sys; t = sys.stdin.read(); print(json.JSONDecoder().raw_decode(t, t.find("{"))[0]["currentRevision"])'   # N
sudo install -d -m 0700 /root/lifekit-backups "$B"
docker exec "$G" openclaw cron scratch "$ID" | sudo sh -c "umask 077; cat > $B/<row name>-rev<N>.txt"
docker exec "$G" openclaw cron scratch "$ID" --unset --expected-revision <N>
```

The plain read prints the text byte for byte, with nothing added. `--expected-revision` refuses the clear
(`cron scratch changed concurrently`) when the text changed after the save. A row with no scratch still runs;
only a row with `--skip-if-scratch-empty`, which no declared row sets, treats empty scratch as nothing to
do. **Undo:** `sudo cat "$B/<row name>-rev<N>.txt" | docker exec -i "$G" openclaw cron scratch "$ID" --file -`
sets the same text again, at the next revision.

On 2026-12-26 this removed `ledger-pulse`'s scratch: the retired September checklist (1,330 characters at
revision 1, seeded in the 2026-09-26 to 2026-10-05 failure in "Inbound hooks and the finance pulse"),
which every run from 2026-11-29 on had read beside the declared one. The undo ran first on a throwaway
gateway from the same image (2026.12.14, no network): seeded with the saved text, cleared, and restored to
the same text.

### Which limit a cron timeout hit

A row's `timeout_seconds` (live `payload.timeoutSeconds`) bounds only its command or model turn. Two stages
before it run under OpenClaw's own limits, set in its code with no job field (the same in 2026.12.10 and
2026.12.14):

| Run error | Stage | Limit |
| --- | --- | --- |
| `cron trigger evaluation failed (timeout): code mode timeout exceeded` | the row's trigger (gate) script, including the gateway preparing the agent's runtime before the script starts | 30 s |
| `cron: isolated agent setup timed out before runner start` | the agent's setup before its runner starts | 60 s |
| `cron: job execution timed out` | the command or turn | the row's `timeout_seconds` |

Only the last one is answered by raising `timeout_seconds`. A trigger script's own reads must end well
inside its 30 s, since the gateway's preparation can take 20 s of it before the script starts: each gate gives
its reads one budget in all (6 s for `pulse_gate.py check`, whose wake still runs the watch list, and 8 s for
`door.py`'s gates) and wakes its job when the budget runs out, so a slow server costs a model turn, never a
failed run. Read a row's errors as the gateway admin with
`openclaw cron runs <id> --json` inside the gateway container (an agent cannot see its own rows' runs; a gated
run that fired nothing leaves no entry). A timed-out trigger is retried after 30 s, 1 min and 5 min, then the
row waits for its next slot. The first two errors point at the gateway's load: `main-thread stall` and
`cron: slow list request` lines in its log, host swap (`node_memory_SwapFree_bytes`), and other rows failing
in the same window (`openclaw cron runs --all --status error`). That is issue 899: on 15-16 December 2026 it
failed `ledger-pulse` five runs in a row with host swap exhausted, and in the same week `doc-door` hit the
trigger limit and `needs-you-digest` the setup limit. The gateway keeps a prepared trigger runtime only until its
next config change (a config write, a `secrets reload`, a restart), so most slots prepare it cold: 3-5 s with the
gateway resident on 26 December, and up to the whole 30 s when its pages are in swap. Check the gateway's memory
protection first (`scripts/memory-protection/install-memory-protection.sh --check`, "Gateway memory protection").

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
G=openclaw-openclaw-gateway-1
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
`ensure-video-eval.sh`, `ensure-youtube-transcript.sh`, and the skill halves of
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

## ClawHub skills

The one pinned list is the `clawhub:` rows of `scripts/skills/manifest.yaml`: `ref: "@owner/slug"` and an
exact `version`, per agent. It is the only way an agent gains a third-party skill.

- `reconcile.py apply` (the deploy's skills step) writes `install-policy/install-policy.py` and
  `install-policy/allowed.json` into the gateway state dir, then for each row and agent runs
  `openclaw skills verify <ref> --version <v> --agent <id> --card` (a non-zero exit stops that skill before anything
  installs), `openclaw skills install <ref> --version <v> --agent <id> --force`, the same verify on the
  installed copy, and `clawhub pin <slug>` in the agent's workspace. `--check` reads `.clawhub/lock.json`:
  the version, the owner, `pinned`, and a `verification.decision` that is not `pass` are drift.
- `security.installPolicy` (`platform.patch.json`, targets `skill`) runs `install-policy.py` on every skill
  install: ClawHub skills on `allowed.json` are allowed, anything else (another skill or version, a git or
  local source) is blocked, and a missing list allows nothing. Plugins are not covered: their own list is
  `plugins.allow` with `state-plugins.txt`. The `clawhub` CLI does not go through the policy, so the
  bundled `clawhub` skill is left out of `skills.allowBundled` and agents are not told to use it.
- `skills.allowBundled` lists the 14 bundled skills the gateway can run: the 12 that
  `openclaw skills list --json` shows eligible besides `clawhub`, plus `github` and `skill-creator`, which
  a listing hides behind Kit's workspace copies although career and finance use them. Every other bundled
  skill is off: the 37 that cannot run (a missing binary, variable or OS) and `clawhub`. A bundled skill that gains its binary or is
  put on an agent's allowlist is added to the list in a PR; re-derive it from a listing for an agent with no
  workspace copies.
- `apply` also drops `.clawhub/lock.json` records whose skill folder is gone (the check names them first)
  and keeps the dropped records in `.clawhub/lock.pruned.json`, so nothing is lost. Undo: merge the
  records in `lock.pruned.json` back into the `skills` of `lock.json`; the test does exactly that and compares the
  result with the lock before the prune.
- `--check` asks ClawHub again for every row (`openclaw skills verify --json`): a decision that is not
  `pass`, an error other than the network failing (a withdrawn version reads "not found") and a run that
  prints no answer are drift and turn the deploy red. Only a timeout or a network error
  (`EAI_AGAIN`, `ENOTFOUND`, `ECONNREFUSED`, `ECONNRESET`, `ETIMEDOUT`, `EHOSTUNREACH`, `ENETUNREACH`,
  `fetch failed`) is a note on the line, not drift.
- `--check` also flags every skill an agent sees whose source is not `openclaw-bundled` or `openclaw-extra` (plugin
  skills and the folders in `skills.load.extraDirs`, which `platform.patch.json` pins to the two financial-services
  plugin folders so the deploy resets a hand-added one) and that no manifest row names for that agent, `unlisted
  skill`: it reads the agent's own skills list, so a folder put in by hand with no lock record is caught, and so
  is one in a root OpenClaw loads above the bundled skills (`<workspace>/.agents/skills`, `~/.agents/skills`,
  `workshop-skills`, whose sources read `agents-skills-project`, `agents-skills-personal`,
  `openclaw-workshop`) and any root it adds later. A skill that is disabled or off the agent's allowlist is
  not flagged (`life-state`, `workout-claw`). The `unmanaged:` list at the end of the manifest names the
  skills on the server the repo does not install (`flat-pdf-form-fill`, written there in November 2026, not on
  ClawHub, no lock record; `problem-routine` and `axi-review`, which the learnclaw and finance agents wrote in
  their skill workshops); each
  leaves the list when it gets a row. This closes the `clawhub` CLI route
  after the fact.
- **Removal step** (one host step, as `lifekit`, run before the merge that carries this deploys, so the
  first check starts green). It takes `skill-vetter` and `skill-creator` out of Kit's workspace and the shared
  `job-queue` copy (left behind when the repo retired that skill) out of the managed skills folder, keeps their
  folders and the whole lock file, and takes `skill-vetter` out of Kit's allowlist (the bundled
  `skill-creator` replaces the workspace copy and `skills.allowBundled` lists it).
  1. `docker exec <gateway> sh -c 'cd /home/node/.openclaw/agents/kit/workspace && mkdir -p ../removed-skills
     && cp -a skills/skill-vetter skills/skill-creator ../removed-skills/ && cp -a .clawhub/lock.json
     ../removed-skills/lock.json && clawhub uninstall skill-vetter --yes && clawhub uninstall skill-creator
     --yes && mv ../../../skills/job-queue ../removed-skills/job-queue'`
  2. The allowlist, dry run first: `openclaw config patch --stdin --dry-run`, then without `--dry-run`, with
     `{"agents":{"entries":{"kit":{"skills":[` the live list less `"skill-vetter"` `]}}}}` (arrays replace, so
     it is the whole list; read it first with `openclaw config get agents.entries.kit.skills --json`). The
     patch applies without a restart.
  3. Undo, step 1: `cd /home/node/.openclaw/agents/kit/workspace && cp -a ../removed-skills/skill-vetter
     ../removed-skills/skill-creator skills/ && mv ../removed-skills/job-queue ../../../skills/job-queue`, then put the two records back, leaving the rest of the lock
     alone: `node -e 'const fs=require("fs"),a=JSON.parse(fs.readFileSync("../removed-skills/lock.json")),
     p=".clawhub/lock.json",b=JSON.parse(fs.readFileSync(p));for(const n of ["skill-vetter","skill-creator"])
     b.skills[n]=a.skills[n];fs.writeFileSync(p,JSON.stringify(b,null,2)+"\n")'`. Undo, step 2: the same
     patch with the list from before. The restored skills are unlisted again, so the check flags them
     until a row names them.
- **Add a skill** only for a real ask: edit the manifest in a PR, naming the exact version. Kit never installs
  one live; it proposes the `@owner/slug@version` to the Inbox. Look first with `clawhub search` and
  `openclaw skills verify @owner/slug --agent <id> --card` (the CLI refuses a verify that names no agent once several exist). A skill that needs a key reads it from the secrets store, never
  from the manifest. If nothing on ClawHub covers an ask and a skill must be built, the report says so and
  proposes publishing it as a generic open-source package.
- The failed `browser-automation` 1.5.0 plugin record was closed earlier (`openclaw plugins uninstall`;
  "Closed by host steps"), and `plugins.entries.browser-automation` is `null` in the patch.

## Agent declarations check

An agent is a live entry in the gateway config plus the files the repo owns in its workspace.
`scripts/agents/manifest.yaml` declares every OpenClaw agent the repo knows, one row each (name,
workspace, model, the `defaults/agents/<id>/agent.json` that ships its entry, `enabled`, and any
workspace contract, directories, exec allowlist or `unbound`), and `scripts/agents/reconcile.py` is the
one reconciler (issues 842, 913). It replaced `ensure-reader-agent.sh` and `ensure-learnclaw.sh`.
The rest of an entry (identity, skills allowlist, channels, auth) stays host state: the reconciler
creates no agent and deletes none.

- `reconcile.py --check [<name>...]` writes nothing. It prints one line per declared agent and one
  for agent-to-agent and one for `global-tools`: `ok`, or `drift` naming why. The reasons are: no live entry; a model or
  workspace other than the row's; a key that differs from what the agent's `agent.json` ships (all
  of it for an agent with an exec allowlist, today the reader, whose cap is the whole entry; only
  `tools.agentToAgent.send` for the others, plus the rest of what their tools file ships, but not the tool posture
  below, and a `tools.deny` entry the file does not ship (Ledger, career and learnclaw ship the Gmail send deny, "Calendar writer deny"));
  a channel binding on an `unbound` agent; an exec
  allowlist that is not exactly the row's (with the `openclaw approvals allowlist remove` for an
  extra one), or for a row with `exec_grants` (Kit, Ledger, career, learnclaw), or with none for an agent whose
  tools file asks on exec, one that lacks a grant or holds a manual row no grant
  declares (the owner's allow-always rows are not drift); a contract file that differs from git (the shared persona blocks in `SOUL.md` are
  `ensure-dev-problem-block.sh --check`'s); a missing directory or the wrong mode; a retired
  (`enabled: false`) agent still live; or an allow list that is unset, reaches the reader or differs
  from the declared one; or (row `global-tools`) a live `tools.profile` or `tools.allow` that differs
  from `scripts/agent-canary/global-tools.json`, the list the agent canaries prove every cap against. Exit 0 when all agree, 1 on drift, 2 on bad usage or a bad manifest
  (including an `agent.json` with no row, an enabled agent's `agent.json` that ships neither a tool cap,
  `tools.allow`, nor `tools.fs.workspaceOnly: true`, or an exec grant on a file outside the workspace of an agent
  whose tools file does not confine its file tools there), 3 when it could not run (no gateway container, the lookup
  matched two, or a read failed), 5 when an agent named on the command line has no live entry (the
  doc-door and digest scripts read that as "the reader is not installed").
- `reconcile.py apply` installs each contract byte for byte (then re-applies the shared `SOUL.md`
  blocks) and creates the declared directories, for an agent with a live entry or a workspace; sets
  the allow list, each live agent's `send` and `tools.fs.workspaceOnly`, and adds each `tools.deny` entry a
  tools file ships that the live entry lacks (never removing one, and never on the reader's cap), with one
  `openclaw config patch`; then allowlists the
  declared exec commands, only on an entry that is the declared cap. For a row with `exec_grants`
  (Kit) it adds the missing grants and removes the manual rows no grant declares with one
  `openclaw approvals set`, keeping the owner's allow-always rows, then patches that entry's
  `tools.exec` to the tools file's, in that order and never the second after a failed first. It writes
  no other key, and a second run writes nothing. It runs the check after; it exits 4 when a step failed, and
  touches nothing when two gateways match.
- The tool posture is OpenClaw's Policy plugin's, not `reconcile.py`'s: `scripts/agents/policy.jsonc` (one
  scope per agent with a tools file) and `openclaw policy check --agent kit --json`, which `--check` runs
  inside the gateway and reads only. `--check` puts each finding on its agent's row with its check id
  (`policy/tools-profile-unapproved`, `policy/tools-also-allow-missing`, `policy/tools-required-deny-missing`,
  `policy/tools-fs-workspace-only-required`, `policy/tools-exec-ask-unapproved`, ...); a finding that names no
  agent goes on the `policy` row, which also goes red when the installed `policy.jsonc` differs from git
  (`ensure-agents.sh` installs it). The check exits 3 when the policy does not answer, as when
  `plugins.allow` lacks `policy` (`compose/openclaw-gateway/platform.patch.json`). The policy rules cannot say
  a tools file's cap (`tools.allow`), a profile left set on a capped agent, or a deny entry the file does not
  ship, so `--check` still reads those. The policy does not enforce a tool call: the agent canaries prove that.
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
- **`global-tools` drifted** (`ensure-agents.sh` does not fix it: the list is host state): if the live
  edit was a mistake, undo it (`openclaw config patch` with the old list); if it is intended, run the
  canaries on the new list (`CANARY_GLOBAL_TOOLS=live scripts/agent-canary/run.sh <id>` for each agent),
  then refresh `scripts/agent-canary/global-tools.json` in a pull request.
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
                      # (sugar_g and sat_fat_g have no copy: Kit reads them here)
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
| wger nutrition plan | the wger database, read-only session | the goals of the current plan (latest start whose dates cover today, with at least one goal): energy, protein, carbohydrates, fat, fiber; no such plan agrees |
| wger routine | the wger database, read-only session | the current routine (latest start whose dates cover today, templates excluded): the weekdays its training day names start with, and each day's exercises in any order; no such routine agrees |

It prints one line per copy, naming the copy and the fields, and the command that fixes a drifted
one. It never prints a value, a gym day or an exercise name, since deploy logs of a public repo are
public: a routine day that differs is named by its position under `gym:`. Exit 0 when all agree,
1 on drift, 2 on bad usage or a bad manifest, 3 when something could not be read (the page or its
block, the wger database). A box with no `wger` compose project has no wger copy.

Two callers run it. The wger deploy (`scripts/deploy-project.sh wger`) runs `scripts/check-health-declarations.sh` and
fails that run at the end on any non-zero exit. A page edit triggers no deploy, so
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

## Persona layer check

The vault keeps rules, profile, knowledge and state apart (vault README, "Memory
layers"). An agent's `AGENTS.md` and `SOUL.md` are the rules layer; the profile
reaches the agent as `USER.md` ([Workspace memory and profile files](#workspace-memory-and-profile-files)),
knowledge lives on vault pages and state is read live.

`deploy-openclaw.sh` runs `scripts/check-persona-layers.py` on every deploy, over every
`/srv/openclaw/config/agents/*/workspace/{AGENTS,SOUL}.md`. It writes nothing and
fails the deploy at the end on any of:

| Violation | Meaning |
| --- | --- |
| size | the file is 8192 bytes or more |
| date | an ISO date or a written-out day or month and year |
| state word | retired, revived, deprecated, decommissioned, currently, temporarily, as of, for now, no longer, at the moment |
| personal identifier | a word of the owner's name or place, a handle (as listed on the profile page) or any email address |

It prints agent, file, line and kind, never the matched date or identifier, since
deploy logs of a public repo are public. It also fails when it cannot read the
profile page, finds no identifier on it or finds no workspace file. Run it by hand
(as `lifekit`):

```bash
python3 /srv/lifekit-stack/scripts/check-persona-layers.py
```

To fix a violation, move the fact to the vault page that owns it (or drop it if it
is read live) and keep the rule. Keep the old text only in git history or the
vault, never as a file beside the live one. Where the file comes from decides
where the edit goes:

- learnclaw and the reader, the shared SOUL blocks, and skills: the repo; the
  deploy installs them.
- Kit and career: host state. Work from the live file's text, merge any rule that
  only the live file has into the repo default (`defaults/agents/<id>/workspace/`),
  then install it as `lifekit`, keeping no copy beside it. A live `SOUL.md` that already has an "Answer shape"
  section is edited by hand.
- Ledger's `SOUL.md` (`finance/SOUL.md`): host state with no repo default. Edit the
  live file by hand, keeping no copy beside it. Leave the text between the shared-block marker
  lines alone: it comes from the repo.
- Ledger's `AGENTS.md`: composed from finance-sentry `agent/ledger`
  ([Ledger persona from finance-sentry](#ledger-persona-from-finance-sentry)), so
  the change is a finance-sentry PR and a `PIN` bump.

## Path-gated OpenClaw deploys

OpenClaw deploys in its own workflow, `.github/workflows/deploy-openclaw.yml`,
which runs `scripts/deploy-openclaw.sh`. A failure there turns only that run red,
and the platform's Deploy (`deploy.yml`: platform, identity and edge) no longer
fails on OpenClaw drift. The workflow runs after CI passes on `main`, on every
merge and on a Monday schedule that runs every phase (the signed-in browser's weekly rebuild, [The signed-in browser](#the-signed-in-browser)), in its own concurrency group `deploy-openclaw` (a deploy already running
is never cancelled). Its one job runs on the VPS runner because the gate below
reads a ref in the VPS clone.

- **The checks always run.** Ledger persona (install, then check); the host
  components the deploy installs; cron, skill and agent declarations; Kit's vault
  pages; persona layers; the gateway relay key; the platform contract of the
  `openclaw` project (declarations before the build, running containers after the
  smoke turns); and, as warnings, the Claude home and workspace pointers installs.
  The watch list and the vault page copies are made on every run too. So drift
  shows within one merge, whatever the gate decides.
- **The phases run only when OpenClaw changed.** The seven phases of
  `scripts/deploy-openclaw.sh` (`prepare`, `modules`, `build`, `up`, `configure`,
  `post_up`, `smoke`: doctor, health checks, smoke turns, gateway build and state
  migration) run only when a path listed in `scripts/lib/openclaw-paths.sh`
  changed since OpenClaw's own last green deploy, and always on
  `workflow_dispatch`, a dispatched CI run or a manual
  `bash scripts/deploy-openclaw.sh` (`LIFEKIT_DEPLOY_OPENCLAW=always`, the
  default; the workflow sets `auto` on a push).
- The deploy log says which: `OpenClaw phases: RUN (<why>)` or `SKIPPED (<why>)`.
- The range is `refs/lifekit/last-deployed..HEAD` in the VPS clone. The ref is
  OpenClaw's own mark: only this deploy moves it, and only when every phase and
  check passed, so a failed, red or superseded run cannot hide an OpenClaw change.
  A run that skipped the phases moves it as well, since its checks passed on that
  commit. No ref, a non-ancestor ref (force push) or a failed diff runs the
  phases. Force one by hand: `git update-ref -d refs/lifekit/last-deployed`.
- A persistent red check therefore reruns every phase on each merge until it is
  fixed, because the mark does not move while the run is red.
- `compose/openclaw/docker-compose.yml`, this script, its library
  `scripts/lib/openclaw-deploy.sh` and its workflow count as OpenClaw-relevant;
  the platform's `compose/docker-compose.yml` does not, since it defines no
  OpenClaw service. `secrets/lifekit-gateway.env.sops` counts too: the
  `secrets reload` that picks up a rotated gateway value is an OpenClaw phase.
- On a platform-only merge the `openclaw` compose project is not brought up:
  the gateway, cli and google-workspace-mcp are not built, not recreated, and
  keep running as they are. A gateway that is down stays down until an OpenClaw
  deploy (dispatch `deploy-openclaw.yml`, or run `scripts/deploy-openclaw.sh`).
- The platform's Prometheus and Grafana reloads stay in `deploy.sh`.
- Same as the platform's: the superseded-run skip (a run with a newer run queued
  behind it deploys nothing; the newer run reads the same mark), the log masking
  ("Deploy log masking" below) and the host lock ("Deploy host lock" above). The
  script never moves the checkout backward, as `deploy-project.sh`.
- OpenClaw keeps `/var/lib/lifekit/deploy-state-openclaw.json`
  (`scripts/lib/deploy-state.sh`); the platform's stays `deploy-state.json`, the
  only one with host steps.
- The installers of `scripts/release-gauge/deploy-installs.txt` run in both
  deploys (stamps make the second a no-op): several converge the cron rows and
  agent files the declaration checks read, and the two runs have no fixed order.
- Undo: revert the pull request. The combined `deploy.sh` then reads the same
  mark and runs the OpenClaw phases only for changes since OpenClaw's last green
  deploy.
- First deploy after the split: the workflow runs the script already on the box,
  so a run that starts before the platform deploy of the merge has pulled
  `deploy-openclaw.sh` into `/srv/lifekit-stack` ends green having deployed and
  checked nothing: the old script only defines functions, and its log has no
  "OpenClaw phases:" line. The crew then dispatches `deploy-openclaw.yml` once
  `deploy.yml` is green, which also proves the dispatched run.

## Deploy host lock

`scripts/deploy.sh`, `scripts/deploy-openclaw.sh` and `scripts/deploy-project.sh`
never run on the box at the same time. Each takes one host lock before it starts its work:
`/var/lib/lifekit/deploy.lock` (`flock`, `scripts/lib/deploy-lock.sh`), held
until the script exits. While one holds it, the other waits and logs
`deploy lock: waiting up to 3600s for ..., held by <script> pid <pid> (run <id>) since <time>`.
After `LIFEKIT_DEPLOY_LOCK_WAIT` seconds (default 3600) it exits 1 without
starting, and a deploy ends red. A manual run on the box takes the lock too.

`scripts/rehearse-openclaw-bump.sh` takes the same lock only while it reads the
live state, which an OpenClaw deploy migrates in place: it builds its image
first, then takes the lock, copies the state, and releases it (`copy taken;
released the host deploy lock` in its log). A deploy that starts during a
rehearsal waits for that copy, not for the rest of the run. On 2026-12-28, when
the rehearsal still held the lock to its end, a pull request's rehearsal (run
52396609718) kept main's Deploy run 52398988659 waiting 47 minutes, though its
copy of the live state took about two minutes. `--lint-only`, which reads the live state to
the end, and a run with `--image`, whose tag a deploy may move, hold the lock to
the end. Rehearsals never overlap one another: each holds
`/var/lib/lifekit/rehearsal.lock` for its whole run, since they share the
`lifekit-openclaw:rehearse` tag.

- The lock replaces a shared GitHub concurrency group. GitHub keeps one pending
  run per group and cancels it when another run queues, even with
  `cancel-in-progress: false`. While the rehearsal shared deploy.yml's
  `deploy-vps` group, a pull request's rehearsal cancelled main's pending Deploy
  run 51739410984, and no later Deploy run replaced it.
- Only the Deploy to VPS job joins `deploy-vps`. Every workflow keeps a
  concurrency group of its own; `scripts/tests/test_workflow_concurrency.py`
  fails when two workflow files share one. A script that must not overlap a
  deploy calls `deploy_lock_acquire` from `scripts/lib/deploy-lock.sh` instead.
- To see who holds it: `cat /var/lib/lifekit/deploy.lock` names the last holder,
  and `fuser -v /var/lib/lifekit/deploy.lock` lists the processes holding it now
  (`fuser` is in Debian's `psmisc` package). `/proc/locks` names the pid of the
  short `flock` process that took it, which has exited; the lock stays with the
  script that opened fd 9, which `fuser` lists. The lock ends when its holder exits,
  so there is no file to delete after a crash.

## Shared checkout

Two accounts run git in `/srv/lifekit-stack`: the deploy account (`lifekit`), whose
runner has umask 022, and the admin account, a member of the `lifekit` group. Without
sharing, a directory or file one account's git creates is not group-writable, and the
other account's next fetch stops with `insufficient permission for adding an object to
repository database .git/objects` and `unpack-objects failed`, or `cannot open
'.git/FETCH_HEAD': Permission denied`. That stopped the checkout at one merge in
December 2026: the admin account's fetches had left files it owned in `.git`.

- Every deploy's pull (`deploy_pull_ref` in `scripts/lib/deploy-common.sh`) sets
  `core.sharedRepository=group` and then gives each directory in `.git` the deploy
  account owns mode 2775 and each file it can write group write. With the key set, git
  makes what it writes group-writable for whichever account runs it. Objects and packs
  stay read-only (0444).
- `deploy.sh` fails its run (`checkout ownership: find /srv/lifekit-stack/.git -not
  -user lifekit printed N line(s)`, the first ten paths above it) when any path in
  `.git` is owned by another account, or find cannot read one. The fetch still works
  then; the check is there because the deploy can bring only its own paths back to the
  shared modes.
- Fix: `sudo chown -R lifekit:lifekit /srv/lifekit-stack/.git` as the admin account,
  then rerun the deploy. To undo the sharing, `sudo -n -u lifekit git -C
  /srv/lifekit-stack config --unset core.sharedRepository` (and revert the change, or
  the next deploy sets it again).
- Run git in the checkout only as the deploy account: `sudo -n -u lifekit git -C
  /srv/lifekit-stack <command>`. The guard hook holds git there as any other account
  before it runs, reading commands included, since `status` and `diff` rewrite
  `.git/index` ("Guard hook (production and secret files)").

## Per-project deploys

wger, learn-mcp, memory-mcp, bugsink and reminder-bot each deploy through their own
workflow, so a failure turns only that project's run red and never the platform's
(`deploy.yml`, which deploys the platform, identity and edge).

- `scripts/deploy-project.sh <project>` is the one entry. In order: the host
  lock, the pull to `DEPLOY_REF` and a re-exec, the shared networks the project
  declares external, the compose label check (`platform-contract.py --static`;
  wger adds `check-wger-compose.py`), the project's `up` with the recreate
  helpers of `scripts/lib/deploy-common.sh`, then its own checks: wger, PowerSync
  through nginx and the health-page copies; learn-mcp, its Prometheus targets
  file and the contract check of its running containers (retried once after the
  targets refresh); memory-mcp, its targets file; bugsink, its compose label check, the relay-key
  check and its targets file; reminder-bot, the hand-built
  image of `scripts/reminder-bot/build-image.sh`. A project whose token is not
  rendered is skipped with a warning, as before.
- Each project reads only its own env file, `/srv/lifekit-secrets/env/<project>.env`,
  which holds the master keys `scripts/secrets/env-files.txt` routes to it
  (`scripts/lib/env-files.sh` `env_file_of <project>`). A project whose file is
  missing stops its deploy with the render command
  (`sudo bash scripts/secrets/render-stack-env.sh`); the shared `stack.env`
  earlier renders wrote is never read, and the render removes any copy it finds.
- Which compose file and which repo paths belong to a project is the `deploys`
  object of `scripts/lib/deployed-projects.json`, read by
  `scripts/lib/deployed_projects.py` (`compose-file <project>`, `files
  <project>`). Every project also redeploys when `deploy_common_files` change.
  learn-mcp lists `skills/learning-record` and `compose/mcp-gate`, memory-mcp
  lists `compose/mcp-gate`, reminder-bot lists `scripts/reminder-bot` (a PIN
  bump deploys it).
- `.github/workflows/deploy-<project>.yml` is a thin caller of the reusable
  `deploy-project.yml`, one concurrency group per project (`deploy-<project>`).
  After CI passes on `main`, a GitHub-hosted job runs
  `scripts/deploy-project-changed.sh`: it diffs the project's files between
  the commit CI passed on (`HEAD_SHA`, read from a full-history checkout of main's
  tip) and the commit that workflow's last green run deployed, and only a change
  starts the lifekit-vps job. Each caller's `run-name` ends with that commit
  (`workflow_run.head_sha`, else `github.sha`) and the script reads it from the
  run's title: a run's own `headSha` is main's tip when CI triggered it, newer
  than what it deployed when a merge landed while CI ran. No green run, a last green commit that is not an
  ancestor, or an unreadable diff deploys. `workflow_dispatch` (and a dispatched
  CI run) always deploys. Run one by hand: `gh workflow run deploy-wger.yml`.
- A run that finds a newer run queued behind it skips the deploy and cancels
  itself, so it is never green: a green run is what the next diff starts from,
  and this one's commit was not deployed. A failed run stays red for the same
  reason, so its change is inside the next diff.
- The log masking is the platform's (`deploy.yml`, "Deploy log masking"); the
  mask rules are identical, and `test_deploy_project_workflows.py` fails when
  they differ.
- The host lock of "Deploy host lock" above keeps `deploy.sh`, `deploy-openclaw.sh` and every
  `deploy-project.sh` from overlapping on the one checkout. `deploy-project.sh`
  never moves the checkout backward: pinned to a commit the checkout already
  contains on main (a platform deploy of a later commit ran first), it leaves
  it where it is.
- Each project keeps `/var/lib/lifekit/deploy-state-<project>.json`
  (`scripts/lib/deploy-state.sh`), so one project's failure never overwrites
  another's record; the platform's stays `deploy-state.json`. Only that one has
  host steps.
- The shared networks stay created by every script that needs them:
  `deploy.sh` makes `lifekit-shared`, `openclaw-ingress` and `identity-oidc`;
  `deploy-openclaw.sh` makes `lifekit-shared`, `openclaw-ingress` and
  `wger-gateway`; `deploy-project.sh` makes the ones its project declares external.
- First deploy after this split: the workflows run the script already on the
  box, so until the platform deploy of the merge has put `deploy-project.sh` in
  `/srv/lifekit-stack` a project run fails with a missing file. Dispatch it
  again once `deploy.yml` is green.
- The host lock covers scripts, not hand work: `docker compose` by hand while a
  deploy runs is still yours to time.

## Deploy log masking

This repository is public, so the Deploy to VPS job log is too. The Deploy step of
`.github/workflows/deploy.yml` pipes `deploy.sh`'s stdout and stderr (and that of
`deploy-openclaw.yml`, `deploy-openclaw.sh`'s) through
a `sed` that rewrites three kinds of personal identifier before a line reaches
GitHub:

- an email address becomes `<email>`. OpenClaw names an OAuth auth profile by
  its account, so `openclaw secrets audit` and `openclaw doctor` print
  `openai:<email>`;
- a chat peer id after `:direct:`, `:group:`, `:channel:` or `:dm:` becomes
  `<id>`, as in doctor's `agent:kit:telegram:direct:<id>`;
- a Telegram bot handle after `bot:@` becomes `bot:@<bot>`: `openclaw channels status
  --probe`, which the deploy runs, adds it to each account line.

To see a real value, run the command that printed it on the VPS, for example
`docker exec openclaw-openclaw-gateway-1 openclaw secrets audit --allow-exec`;
a manual `bash scripts/deploy.sh` or `bash scripts/deploy-openclaw.sh` there prints unmasked, to your own terminal.
A new kind of identifier in deploy output gets its own `-e` rule in that step
and a case in `scripts/tests/test_ci_deploy_log_mask.py`, and the same rule in
`.github/workflows/deploy-openclaw.yml` and `.github/workflows/deploy-project.yml`
(see "Path-gated OpenClaw deploys" and "Per-project deploys").

## Deploy steps and the deployed commit

A deploy workflow starts from CI's `workflow_run`, so GitHub runs the workflow
file as it stands on `main`'s newest commit. The VPS clone is at the commit being
deployed (`DEPLOY_REF`), which is older when merges land close together. A step
that reads a file of the clone fails when that commit lacks it: Deploy run
51981871730 deployed f963bf9d, then its Smoke check, from the newer `main`'s
`deploy.yml`, sourced `scripts/lib/env-files.sh`, which f963bf9d did not have.

- In each deploy job the Deploy step runs only its entry point (`deploy.sh`,
  `deploy-openclaw.sh` or `deploy-project.sh`), and no step after it uses the
  clone. Each entry point re-executes itself from the clone after its pull, so
  the rest of the deploy runs the code of the commit it deploys.
- A check after the deploy, such as the platform's container status, goes in the
  entry point, not in a workflow step.
- `scripts/tests/test_deploy_workflow_checkout.py` runs each deploy job's steps,
  from Deploy to the last, against a clone that holds only the entry point, and
  fails when one of them needs another file.
- A new entry point still has the first-deploy gap of "Per-project deploys": the
  step runs the script already on the box, which is the previous deploy's commit.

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

## Updating images (Dependabot)

Dependabot proposes image updates every Monday (`.github/dependabot.yml`): its
`docker-compose` entry reads the `image:` tags of the compose projects, its `docker`
entry the `FROM` lines of the Dockerfiles built here. It proposes Docker Hub images
only, each tag 7 days after its push: Dependabot dates tags on Docker Hub alone, and
would propose a release from any other registry on its first Monday. The rest:

| Image | Bumped by |
| --- | --- |
| `ghcr.io/openclaw/openclaw` (the gateway's base) | a PR by hand, "Updating OpenClaw" |
| `ghcr.io/browserless/chromium` | `.github/workflows/openclaw-browser-bump.yml`, "The browser container" |
| `ghcr.io/logto-io/logto` | a PR by hand, "Upgrading Logto" |
| `quay.io/oauth2-proxy/oauth2-proxy`, `ghcr.io/taylorwilsdon/google_workspace_mcp` | a PR by hand |
| `*:local` (built here) | nothing: their base images are the `docker` entry's |

The minor and patch updates of all the entry's directories come as one PR
(`chore(deps): bump the minor-and-patch group across 3 directories ...`): a group
spans every directory of its entry, so the observability images, Traefik and wger's
nginx can share one PR, and reverting it takes them all back. A
major, or a minor of a 0.x image such as the OpenTelemetry collector (which comes
alone), gets the label `major` and waits for a person. A Postgres major (Logto's and
wger's databases, 17 to 18) is a data migration, not a tag bump: a new major's server
does not open the old major's data directory, so merging its PR alone stops that
database, and with Logto's, sign-in. Take one only with a `pg_upgrade` or a dump and
restore into a new volume. The routine PRs merge
themselves once green (the auto-merge drill has run; AGENTS.md Gotchas). Images are not built per PR: CI's Tests job runs the otel-collector,
Prometheus and Grafana images at the tags the PR pins, and the deploy builds the
rest after merge. Roll a bad update back by reverting its PR ("Rolling back the
stack").

### Updating held images

`.github/dependabot-hold.txt` lists the images whose updates a person merges. Each
comes as its own PR, and the Hold job of `.github/workflows/dependabot-auto-merge.yml`
labels it `held` and never lets it merge itself, whatever its update type, before or
after the drill.

`wger/server` and `journeyapps/powersync-service` migrate their database on start,
even on a minor update, and a migration that ran does not roll back with the tag. To
take one:

1. Read the release notes between the two tags.
2. Take the database dump ("Workout manager (wger)", "Backup and restore").
3. Merge; the deploy recreates the service. Check it: `GET /api/v2/version/` for
   wger, `scripts/check-wger-powersync.py` for PowerSync.
4. To roll back, revert the PR and restore the dump.

`python` is the base of container-exporter, learn-mcp, memory-mcp and people-serve.
Its tags name a minor (`3.12-alpine`), so each update is a Python version jump such as
3.12 to 3.14. CI's Tests job runs on Python 3.12 and builds no image, so the deploy is
the update's first build. To take one:

1. Read the "What's New" page of each Python version it crosses, for removed modules.
2. On the PR's branch, from the repository root, build the service under a scratch
   tag, never its `:local` tag: the running service uses that one, and a
   `docker compose up` before the next deploy would start the unmerged build. The
   build installs its requirements on the new Python. The build contexts are the
   compose files':

   ```bash
   docker build -t container-exporter:python-check compose/container-exporter
   docker build -t learn-mcp:python-check --build-context skills=skills --build-context gate=compose/mcp-gate compose/learn-mcp
   docker build -t memory-mcp:python-check --build-context gate=compose/mcp-gate compose/memory-mcp
   docker build -t people-serve:python-check -f compose/people-serve/Dockerfile scripts
   docker image rm <service>:python-check    # after step 3
   ```

3. Run its tests on the new Python, from the repository root, with the PR's new tag
   and the service's tests (`compose/<service>/tests`, or `scripts/tests/test_people*.py`
   for people-serve):
   `docker run --rm -v "$PWD:/w:ro" -w /w python:<new tag> sh -c 'pip install -q -r requirements.txt && python -m pytest -q -p no:cacheprovider <tests>'`.
4. Merge; the deploy rebuilds and recreates the service. Check its healthcheck
   (`docker compose -f <compose file> ps <service>`).
5. To roll back, revert the PR.

To hold another image, add its Dependabot name (the image name without its registry
host) to the hold file and to its directory group's `exclude-patterns` in
`.github/dependabot.yml`. `scripts/tests/test_dependabot_images.py` fails while a held
image is grouped or not proposed at all.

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
DEPLOY_REF=<good-commit> bash scripts/deploy.sh
DEPLOY_REF=<good-commit> bash scripts/deploy-openclaw.sh
```

## The OpenClaw compose project: cutover and rollback

`openclaw-gateway`, `openclaw-cli` and `google-workspace-mcp` run as their own
compose project, `openclaw` (`compose/openclaw/docker-compose.yml`), apart from
the platform project `compose`. The gateway container is
`openclaw-openclaw-gateway-1`; host scripts find it through
`scripts/lib/openclaw-gateway.sh` (Python scripts through
`scripts/lib/openclaw_gateway.py`, which runs it), by its compose labels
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

**Gateway stop time.** `openclaw-gateway` has `stop_grace_period: 340s`, OpenClaw's
documented stop grace period for a non-systemd supervisor. A recreate, `compose stop` or
`docker stop` of the gateway can therefore take up to about 5.7 minutes when work
is in flight: it saves restart markers, cancels active work (it does not wait for
model replies), then releases its owner lease. With
Docker's 10s default a draining gateway was killed with the lease still live, and
the next container (new hostname) could not start for 300s. Idle, the stop is
still seconds. Compose applies the grace period stored on the *old* container
when it recreates, so the deploy that first adds it stops the old gateway with
10s; merge that one when no session is in `processing` state
(`openclaw_session_queue_depth{state="processing"}` is 0).

## Applying the Docker builder cache cap (daemon.json)

`scripts/docker-builder-gc.sh` owns the repository's half of
`/etc/docker/daemon.json`: `builder.gc` (reserved and max used space at 50GB,
which dockerd reads as 50 GiB), `live-restore: true`, `log-opts`
(`tag: {{.Name}}`, `max-size: 50m`, `max-file: 3`: every container's json-file
log capped at ~150 MB and named in Loki, see
[Container console logs in Loki](#container-console-logs-in-loki)), and
`default-address-pools` (see [Network address pools](#network-address-pools)
below). `deploy.sh` runs it with `--check` after every `up` and prints a red,
report-only line while the running daemon's ceiling is not that cap,
live-restore is off, its address pools are not the repository's, the file is
missing or lacks the log opts or the pools, or a running json-file container
lacks the log opts (named in the output; a yellow "undetermined" line when it
cannot read the live policy at all) - the deploy account has no sudo and
dockerd reads `builder.*`, `log-opts` and `default-address-pools` at startup
only, so the deploy can see the drift but never close it. Closing it is one
operator sequence as `denys`, in this order:

```bash
sudo bash /srv/lifekit-stack/scripts/docker-builder-gc.sh    # writes the file only
sudo systemctl reload docker                                  # SIGHUP: picks up live-restore, nothing else
docker info --format '{{.LiveRestoreEnabled}}'                # must print true - do not go on until it does
sudo systemctl restart docker                                 # applies the cap, log opts and pools; running containers stay up
bash /srv/lifekit-stack/scripts/docker-builder-gc.sh --log-opts-live  # exit 0: a new container gets the log opts
gh workflow run ci.yml --ref main -R lifekit-hq/lifekit-stack # full deploy, recreates this repo's containers; wait for it
bash /srv/lifekit-stack/scripts/docker-builder-gc.sh --check  # exit 0: Max Used Space 50GiB, live-restore true, /24 pools, log opts everywhere
```

Log opts apply at container creation only. After the restart, the next deploy
of each project (a dispatched CI run starts all five deploy workflows) recreates its running containers that lack the log
tag, right after that project's `up`, with
`up -d --no-deps --force-recreate <services>`. Before the restart it only
prints which services are waiting (`--log-opts-live` exits 1), so no deploy
recreates for nothing; once every container carries the tag it is a no-op.
Containers of projects deployed from other repositories (finance-sentry,
devclaw, the dashboard) and plain `docker run` containers are named by
`--check` until something recreates them. Their own deploy recreates a
container only when its compose config changes, so a database whose config
never changes keeps its old log config. Do not recreate one by hand from its
compose files: they read variables only that project's deploy job sets, and
without them compose either refuses to start the project or starts the service
with blank values, a database password among them. Instead, as `denys` (the
docker group is enough, no sudo), recreate each container from its own saved
settings:

```bash
python3 /srv/lifekit-stack/scripts/docker-log-opts-recreate.py --dry-run <container>...  # builds and compares a clone, stops nothing
python3 /srv/lifekit-stack/scripts/docker-log-opts-recreate.py <container>...            # a few seconds of downtime each
bash /srv/lifekit-stack/scripts/docker-builder-gc.sh --check                             # the containers line no longer names them
```

`docker-log-opts-recreate.py` creates a clone under a temporary name from the
container's own settings, labels, networks, aliases and volumes. It mounts an
anonymous volume by name, so the data comes along. It goes on only if the
clone differs from the old container in nothing but the log keys the daemon
added; the project's own log settings, such as a smaller `max-size`, stay.
It then stops the old container, starts the clone under the old name, waits
for its health check and removes the old container without its volumes. If
the clone does not come up, it puts the old container back. It refuses a
container started with `--rm`, one whose image tag has moved since it was
created, and one sharing a network namespace. The clone keeps the compose labels and config
hash, so the project's next deploy treats it as its own container and leaves
it alone unless the project's config changed. A leftover that nothing uses can
be stopped instead (`docker stop`), since `--check` reads only running
containers. Do not remove a stopped container that holds an anonymous volume:
the nightly `docker volume prune` then deletes its data.

Rehearsed on 2026-12-16 in a throwaway `docker:29.8.2-dind` daemon, restarted
onto the log opts with live-restore, as in the sequence above. A compose
Postgres (named volume, its own `max-size`, a host port and network aliases),
a compose service on two networks and a plain Postgres on an anonymous volume
were recreated. Rows written before the recreate were still there, the
anonymous volume was the same one, Postgres logged a clean shutdown, the
aliases resolved, and `docker compose up -d` afterwards reported both compose
containers `Running`, with no recreate. A clone whose health check failed was
rolled back to the old container, which kept its id.

`bash /srv/lifekit-stack/scripts/docker-builder-gc.sh --check` is read-only and
can be run at any later time to confirm the cap still holds.

The cap is the daemon's build-cache policy (issue #788); the nightly prune
adds a tighter 25 GB size pass of its own (below). dockerd reads 50GB as 50 GiB
(53.7 GB), and it is a garbage-collection threshold, not a quota: builds grow
the cache past it until a GC pass runs, so a `docker buildx du` total above
the cap is not drift by itself, and neither is a large "Reclaimable" figure,
which counts every record no running build holds. A failing `--check` is the
drift signal. `docker builder prune` without `--all` leaves records shared
with images out of the pass, so it can free 0B while the total is over the cap.

Why the order matters: `live-restore` is on dockerd's SIGHUP reload list and
`builder.*` is not. A restart before live-restore reads `true` stops every
container on the box (this stack's `restart: on-failure` services do not come
back on their own; finance-sentry, devclaw and the dashboard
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

### Network address pools

With no `default-address-pools`, dockerd gives every new network a whole /16
from 172.17.0.0-172.31.0.0 or a /20 from 192.168.0.0/16: 31 networks in all,
the default bridge included. When they are used up, creating a network fails
with `all predefined address pools have been fully subnetted`, which stops a
deploy that adds a network and any new compose project. On 2026-12-16 the box
had 30 of the 31 in use, 8 of them empty scratch networks from validation runs
(removed by hand that day; no container referenced them).

The repository's pools keep exactly those ranges, so anything that trusts
container addresses by range (such as the oc-relay key's `from="172.16.0.0/12"`)
still matches, and cut them into /24s: 254 addresses per network and 4,096
networks. Networks that exist keep their subnets until they are recreated, and
new ones are placed around them. `docker info --format
'{{json .DefaultAddressPools}}'` prints the pools the running daemon uses
(`null` before the restart).

A reload does not apply the pools; only the restart in the sequence above
does. Rehearsed on 2026-12-16 in a throwaway `docker:29.8.2-dind` (the box's
engine): after a SIGHUP `docker info` still showed no pools and the next
network took a /16; after the restart, with live-restore on, a container on an
old /16 network kept its pid, start time and address, the existing networks
kept their subnets, and 40 of 40 new networks got /24s with no overlap among
the 68 networks. Before the change the same daemon failed on its 30th network
with the error above.

## Scheduled Docker image and build-cache prune

`scripts/docker-prune-policy.sh` installs `lifekit-docker-prune.timer`, the
box's one Docker prune timer, which runs nightly (03:30 with up to 30 minutes
of random delay; `Persistent=true` catches up a missed run) as root:

```bash
# first: exited crew containers (below) are removed with docker rm
docker image prune -af --filter "until=336h" --filter "label!=lifekit.keep=rollback"
docker builder prune -af --filter "until=336h"
docker builder prune -f --max-used-space 25000000000
docker volume prune -f
# plus: crew test volumes matched by CREW_VOLUME_RE that are dangling and have
# no com.docker.compose.project label are removed with docker volume rm
```

**Exited crew containers.** Before the image prune, so an image or anonymous
volume only they held goes the same night, the script removes each exited
container that is not production by the [production test for
containers](#alert-remedies): its compose project is not in
`scripts/lib/deployed-projects.json`, or its `com.docker.compose.oneoff` label
is not `False`. That is a scratch stack, a `docker compose run` one-off, or a
`docker run`, even of a service's image. It waits until the container finished
24 hours ago (`DOCKER_PRUNE_CONTAINER_AGE_H`), so a task can still read a
container it just ran, and it keeps any container labelled `lifekit.keep`
(`docker run --label lifekit.keep=<why>`). A production container is never
removed, however long it has been stopped. The script reads the project list
each night from the checkout (`/srv/lifekit-stack/scripts/lib`,
`PRUNE_LIB_DIR`); when it cannot read it, it removes no container and the unit
fails. The same test keeps these containers from paging, so a crew container
that exits or fails its healthcheck pages nobody and is gone within two
nights.

The two builder passes are separate on purpose: in one command the age filter
and the size cap are ANDed, so a single pass deletes nothing while private
cache is under the cap.

The 25 GB pass runs without `--all` on purpose. BuildKit (v0.33.1 in Docker
29.8.2) sums only records no image shares toward `--max-used-space`, but with
`--all` it also deletes shared records and subtracts their size from that sum,
so it stops while private cache is still above the cap. Deleting a shared leaf
also makes its parent records private, so the private total can rise. On
lifekit-vps on 2026-12-24 a pass with `--all` removed 626 MB and private cache
went from 25.58 GB to 26.47 GB. Without `--all` the pass skips records an image
shares, so every byte it subtracts is a private byte. It also skips
frontend and internal records, about 80 MB on lifekit-vps.

Each prune prints its own `Total reclaimed space` line, tagged `[image]`,
`[builder]` or `[volume]`; the crew test volume removal logs one `[crew-volume]`
line per volume it removes, and the crew container removal one `docker rm
<name> (<id>)` line and one `[crew-container]` line per container, with no
total. Read them with `journalctl -u
lifekit-docker-prune.service`. The unit fails if any prune fails or is
refused, after attempting the rest. It never touches networks or named
volumes (`volume prune` without `--all` removes anonymous volumes only), other
than the crew test volumes named above; and it restarts neither dockerd nor a
container. The 25 GB pass counts only records no image shares, so the total on
disk can sit above it, and it can evict build cache a next build would reuse -
the risk `docker-builder-gc.sh` documents.

How the two builder passes fit: the age pass is an age floor, and the 25 GB pass is a
size ceiling. `until=336h` only touches build-cache records idle for two weeks
(BuildKit refreshes the last-used time on every cache hit), so it cannot evict
the working set the cap's rationale protects. On the containerd image store `until` tests the image's recorded arrival time on this daemon, not the build time `docker image ls` shows as CREATED: the time is set when the name first arrives here; a re-pull or a rebuild under the same name keeps it, and only a docker tag or a name new to this daemon sets a fresh one. Measured on lifekit-vps on 2026-12-24: the nightly selection matched 23 images, all used by a container, and busybox:stable, built in 2023, was not selected. An unused image is removed once its recorded arrival is older than 14 days,
and is pulled or rebuilt on next use - for instance the image of a profile-gated
service while its container does not exist. A build stage nobody has run in two
weeks re-runs.

**Rollback images.** `image prune -a` removes every image no container uses,
which includes `lifekit-openclaw:prev` (the [one-rollback
rule](#the-one-rollback-rule)) once it is older than 14 days. Only `:prev`
carries the `lifekit.keep=rollback` label, so the `label!=` filter skips it
and nothing else: the gateway Dockerfile stamps no label, and `deploy-openclaw.sh`
adds it when it makes `:prev`. A gateway image under any other tag, such as a
test build, is pruned like any other image once no container uses it and it
is older than 14 days. A label cannot be added to an existing image, so the
deploy builds `:prev` as a new image from the one it keeps, with only the
label added: it shares every layer and takes no disk of its own.

If any `*:prev` image lacks the label the script skips the image prune, still
runs the builder and volume prunes, and fails the unit with the image names on
stderr. To clear it, add the label to the image in place (the same build the
deploy runs; rehearsed with a throwaway tag on the VPS on 2026-12-24):

```bash
printf 'FROM lifekit-openclaw:prev\nLABEL lifekit.keep=rollback\n' |
  docker build -q -t lifekit-openclaw:prev -
```

The `label!=` filter also skips an image that carries the label but lost its
tag, such as an old `:prev` the deploy could not remove. After the image prune
the script `docker rmi`s each such image that is older than 14 days and that
no container (running or stopped) uses; its output is tagged `[rmi]`. A
tagged image, `:prev` included, is never removed this way.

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

Running the installed copy itself (`/usr/local/bin/lifekit-docker-prune.sh
--check`, or with no argument) runs the repository copy at
`/srv/lifekit-stack/scripts/docker-prune-policy.sh` instead (`PRUNE_REPO_COPY`
overrides the path): the installed copy is this script byte for byte, so its
own comparison would read `matches` after any drift. With no repository copy
there it exits 2. Only `--prune`, the timer's mode, runs the installed copy's
own code.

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

## Crew container limits

Containers no deployed project owns as a service - crew builds, tests, rehearsals,
testcontainers, one-off compose runs (`com.docker.compose.oneoff`) and `docker run`s of a
service's image - run below every service: CPU weight 20
(the gateway has 532, other services 100), at most 4 processors, 3 GiB of memory and 1 GiB
of swap, keeping any lower limit the container already sets. Evidence, 2026-12-20 to 24:
crew and CI containers used 2.4 cores on average, more than all services together, and 284
of 784 .NET containers had no memory limit.

**Why a service.** Checked first, unchanged: dockerd has no per-label default limit, only
`cgroup-parent`, which would move every container, services too, and every `daemon.json`
key needs a daemon restart; a systemd slice caps a cgroup tree, but dockerd creates each
container's cgroup, so a slice cannot tell crew from service; and the containers come from
five other repositories' CI and tests, so a compose-file default is not one change. So
`scripts/crew-limits/crew_limits.py` watches `docker events` and runs `docker update` on each
new crew container. It needs no daemon restart.

**What it leaves alone.** A container with a compose project in
`scripts/lib/deployed-projects.json` or named by
`name:` in a `compose/*/docker-compose.yml` of the checkout (so a project deployed before the list
names it is never limited), that compose created as a service
(`com.docker.compose.oneoff=False`). The list is the budget part's, read on every decision:
a project joins it in one place (`docs/resource-budget.md`, "A new project"), and one that
is missing is limited until it is added. A list that cannot be
read or is empty limits nothing. A one-off run of a deployed project, such as `openclaw-cli`,
is crew and gets the limits. So is a `docker run` of an image compose built, such as a
scratch gateway from `lifekit-openclaw:local`: compose stamps the project and service labels
on the image, so the container carries them, but only compose sets the oneoff label. The
paging container alerts and the memory budget rules use the same test.

**Install, check, undo** (root; `bootstrap-vps.sh` runs the first):

```bash
sudo bash /srv/lifekit-stack/scripts/crew-limits/install-crew-limits.sh              # install or update; idempotent
bash /srv/lifekit-stack/scripts/crew-limits/install-crew-limits.sh --check           # what deploy.sh reports; exit 0 only when converged
sudo bash /srv/lifekit-stack/scripts/crew-limits/install-crew-limits.sh --uninstall  # new containers start unlimited again
```

`--check` fails when the installed copy or unit differs from the checkout, the service is not
enabled and active, or a running crew container exceeds a limit. Uninstalling leaves limits
already applied on running containers until they are recreated. `deploy.sh` prints the check
as a report-only line. A successful install stamps the `crew-limits` component, so the
release gauge and the host-steps inbox file a later drift of the installed copy.

**Proof.** CI's "Crew limits" job runs `scripts/crew-limits/prove.sh` on a hosted runner's own
Docker and systemd: install twice, `--check`, containers inside and outside the list, a
one-off and a `docker run` carrying a listed project's labels limited, lower limits kept, a
container already running swept at service start, uninstall twice, `--check` failing, and a
new container starting unlimited. It reads the cgroup weight, not
`docker inspect`: runc converts `--cpu-shares 126` to cgroup v2 weight 20.

**Behaviour to know.**

- The limits apply just after the start event, so a container is unlimited for a moment.
- A container already running when the service starts is limited the same way, except
  that a memory limit is not written below the container's current use: the kernel would
  kill it. It is left unlimited and the next start of that container applies it.
- Docker refuses some updates (a swap limit on a kernel without swap accounting); the
  journal line says `refused` and the CPU and memory updates are tried independently.
- `journalctl -u lifekit-crew-limits` lists each container it limited.

"Gateway processor waits" are the gateway container's cgroup `cpu.pressure` (`some` line,
share of time at least one of its tasks waited for a processor): read
`/sys/fs/cgroup/system.slice/docker-<container id>.scope/cpu.pressure` and compare the
`total` (microseconds) over an interval.

## Gateway memory protection

The OpenClaw gateway's container reserves 3 GiB (`deploy.resources.reservations.memory` in
`compose/openclaw/docker-compose.yml`), which is its cgroup `memory.low`: under memory pressure
the kernel reclaims other cgroups' memory before the gateway's first 3 GiB. Evidence, 2026-12-21
to 26 (issue 899): the gateway's main thread logged 250-990 s of stalls a day, and after its CPU
weight went up on 22 December half of the profiled stall time was waits for pages it had lost
to swap or the page cache, with 0.5-1.3 GiB of the gateway in swap and host swap near full. A
cron trigger's runtime preparation stalls the same way, and that preparation shares the trigger's
30 s ("Which limit a cron timeout hit"). 3 GiB is the gateway's 95th percentile of memory plus swap
over 14 days (2.83 GiB).

**Why a drop-in.** The kernel caps a cgroup's protection at what its parent gives it. A container's
parent is `system.slice`, whose `MemoryLow` is 0 by default, so on its own the reservation protects
nothing. `scripts/memory-protection/install-memory-protection.sh` writes
`/etc/systemd/system/system.slice.d/50-lifekit-memory-protection.conf` with `MemoryLow` set to the sum
of every reservation in the checkout's `compose/*/docker-compose.yml`, reloads systemd, and writes the
value into the live cgroup and reads it back: systemd applies a slice's changed `MemoryLow` only when a
unit under the slice next starts, not on `daemon-reload`.
Checked first, unchanged: `systemctl set-property` writes the same setting into systemd's own
`system.control` file, which a hand run also writes, so a check could not tell the two apart; dockerd
has no option for a slice's protection; and a compose `cgroup_parent` only moves the container under
another slice that needs the same setting. No restart of anything is needed, in either direction.

**Install, check, undo** (root; `bootstrap-vps.sh` runs the first):

```bash
sudo bash /srv/lifekit-stack/scripts/memory-protection/install-memory-protection.sh              # install or update; idempotent
bash /srv/lifekit-stack/scripts/memory-protection/install-memory-protection.sh --check           # what deploy.sh reports; exit 0 only when converged
sudo bash /srv/lifekit-stack/scripts/memory-protection/install-memory-protection.sh --uninstall  # system.slice protects nothing again
```

`--check` fails when the drop-in differs from the checkout's reservations, `system.slice`'s live
`memory.low` differs from it, or the running containers reserve more than it protects. `deploy.sh`
prints the check as a report-only line, so a reservation added to a compose file shows red there
until the install runs again. A successful install stamps the `memory-protection` component for the
release gauge.

**Proof.** CI's "Memory protection" job runs `scripts/memory-protection/prove.sh` on a hosted runner's
own systemd and Docker: install twice, the live `memory.low` and systemd's `MemoryLow`, `--check` with a
container inside and over the protection, a hand edit of the drop-in caught and repaired, uninstall twice,
and `memory.low` back at 0.

**Behaviour to know.**

- `memory.low` is best effort: when nothing unprotected is left the kernel reclaims the gateway too, so
  the protection never causes an out-of-memory kill. The `low` count in the gateway cgroup's
  `memory.events` says how often that happened.
- The part of the 3 GiB the gateway does not use goes to the other units and containers under
  `system.slice`, crew containers included (the kernel's recursive protection). The crew's sessions
  (`user.slice`) and everything over the protection are reclaimed first.
- A `docker compose run` of `openclaw-gateway` carries the same reservation while it runs, so
  `--check` reads red for that moment and the two containers share the protection.
- To see what it does, compare the gateway's `memory.stat` (`workingset_refault_anon`,
  `workingset_refault_file`, `pgmajfault`) and `memory.swap.current` under
  `/sys/fs/cgroup/system.slice/docker-<container id>.scope/` over an interval, with and without the protection.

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
demand and prints what it removed or kept. Running the installed copy
(`/usr/local/bin/lifekit-tmp-scratch-sweep.sh`) with `--check` or with no
argument runs the repository copy at
`/srv/lifekit-stack/scripts/tmp-scratch-policy.sh` instead (`SWEEP_REPO_COPY`
overrides the path), since the installed copy would only compare with itself;
with no repository copy there it exits 2. Only `--sweep` runs the installed
copy's own code.

To undo: `sudo systemctl unmask tmp.mount && sudo systemctl start tmp.mount`
puts `/tmp` back on tmpfs; `sudo systemctl disable --now
lifekit-tmp-scratch-sweep.timer` stops the sweep; removing the drop-in, the
sweep copy and the two unit files (paths printed by `--check`) followed by `sudo systemctl
daemon-reload` restores the distro defaults.

## Box CPU, swap and disk panels

The Box at a glance dashboard's "CPU, swap and disk" row answers "what is the box doing
and where did the disk go" without a shell. Each panel reads one series family:

| Panel | Reads | Use |
| --- | --- | --- |
| CPU by container | `docker_container_cpu_seconds_total` (container exporter), its 5-minute rate | which container holds the cores; the crew's containers and CI runs show here too |
| Host CPU busy and load average | `node_cpu_seconds_total`, `node_load1`, `node_load5`, `node_load15` | cores busy beside the load average, from node-exporter's `cpu` and `loadavg` collectors |
| Pressure stall | `node_pressure_*_seconds_total` | the share of time tasks waited on CPU, memory or disk (the `pressure` collector) |
| Swap held by containers | `docker_container_memory_swap_bytes` | who sits in swap; the host-wide swap rule is "host swap is over 75% used" |
| Disk by owner | `disk_owner_bytes` | Docker build cache, images and volumes, each home folder, `/srv`, `/tmp`; written daily by the `disk-owner` section (below) |
| Disk by group vs budget | `disk_group_bytes` against `lifekit:group_disk_budget_bytes` | each group's share of its disk budget; the "a project is over its disk budget" rule reads the same ratio |

The three node-exporter collectors and the container swap series were dropped from the
scrape by the 2026-12-07 metrics census because nothing read them, and Prometheus has kept no
CPU, load or pressure history since. They are scraped again because these panels read them.
`docs/resource-budget.md` has the budgets and the alerts: memory over budget for 2 hours, disk over
budget for a day, and "the disk will fill within 14 days" beside the 85% rule.

## Host textfile gauges

`scripts/host-gauge/lifekit-gauges.sh` is the one collector for the host gauges
that node-exporter's textfile collector serves. `lifekit-gauges.timer` runs it every
5 minutes as the admin account that owns `/var/lib/node_exporter/textfile`; each
section writes its own file atomically (temp file, then `mv`), so the file names and
series are the ones the alerts and the dashboard already read:

| Section | File | Series | Runbook |
| --- | --- | --- | --- |
| `app-door` | `lifekit_app_door.prom` | `lifekit_app_door_answer_seconds`, and `lifekit_app_door_unanswered_since_timestamp_seconds` while reads go unanswered | "Infinitary door" |
| `host-group` | `host_group.prom` | `host_group_memory_bytes{group}`, `host_vmstat_pswpin_pages_total` | "Host group memory gauge" |
| `leftovers` | `host_leftover.prom` | `host_leftover_processes{place}` (file only), and `host_leftover_memory_bytes{place,kind}` while a place holds a process over a day old | "Leftover host processes" |
| `tmp` | `tmp_usage.prom` | `tmp_filesystem_size_bytes`, `tmp_filesystem_avail_bytes` | "/tmp usage alert" |
| `unit` | `host_unit.prom` | `host_unit_active{unit,kind}`, `host_unit_failed{unit,kind}` | "Host unit gauge" |
| `installed` | `lifekit_installed.prom` | `lifekit_component_behind{component}`, `lifekit_component_behind_since_seconds{component}` | "Installed components behind main" |
| `quota` | `claude_quota.prom` | `claude_quota_*` from `quota-axi --json`, hourly (skipped while the file is under 55 minutes old) | the `claude-quota-*` rules in `rules.yml` |
| `quota-share` | `claude_quota_share.prom` | `claude_quota_share_*`, hourly (skipped while the file is under 55 minutes old) | `scripts/quota-share/README.md`, "Claude Code OpenTelemetry" |
| `release` | `weekly_release.prom` | `weekly_release_blocked{repo,pr_url,run_url}` | "Weekly release gauge" |
| `unrouted` | `lifekit_unrouted.prom` | `lifekit_unrouted_last_run_timestamp_seconds` (the last run that exited 0), or `lifekit_unrouted_installed_timestamp_seconds` before a first run | "Daily unrouted check" |
| `intake-spool` | `lifekit_intake_spool.prom` | `lifekit_intake_spool_oldest_timestamp_seconds`, while a hand-off waits | "Intake door" |
| `openclaw-audit` | `lifekit_openclaw_audit.prom` | `lifekit_openclaw_audit_critical_count` and `lifekit_openclaw_audit_secrets_unaccepted_count` (scraped; the file carries four more), hourly (skipped while the file is under 55 minutes old) | "OpenClaw audit gauge" |
| `disk-owner` | `disk_owner.prom` | `disk_owner_bytes{owner}`, `disk_group_bytes{group}`, daily from `lifekit-disk-owner.timer` as root at idle I/O priority (a full run of the collector skips it) | `docs/resource-budget.md` "Disk budgets" |

**Claude quota reading (SCR-225).** The `quota` and `quota-share` sections share one
`quota-axi --provider claude --full --json` reading per hourly pass, not one per section.
It runs on the gateway's setup token, not the admin account's Claude login: the collector
resolves `claude-oauth-token` inside the production gateway (`docker exec` into the SOPS
resolver the gateway's wrapper uses) and hands it to quota-axi as `CLAUDE_CODE_OAUTH_TOKEN`,
with `CLAUDE_CONFIG_DIR` at an empty folder so no stored login is read. A one-year setup
token has no usage scope, so quota-axi reads the quota with one bounded inference request
(`--allow-claude-inference`) per hour; that request is the cost of the reading. The request
starts Claude Code, which quota-axi finds only on `PATH`, so the collector puts the admin
account's `~/.local/bin` (where Claude Code's native installer puts `claude`) on its `PATH`,
beside nvm's bin directories for quota-axi itself: a systemd unit's `PATH` has neither. If the
token does not resolve, or quota-axi fails (the journal line `quota-axi exited N: <error>`
gives the error quota-axi reported), both sections fail and keep their files, and the
staleness alert fires about two hours after the last good `claude_quota.prom` (the hourly
threshold).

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
`scripts/host-gauge/`, re-run the install):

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
had a reader in the alert rules or the repo's dashboard. A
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

## OpenClaw audit gauge

`openclaw security audit --deep` exits 0 whatever it finds, and the deploy's secrets audit only
runs on a deploy. On 2026-12-21 the deep audit showed 4 critical findings against this runbook's
"must show no critical finding", and nothing noticed. The `openclaw-audit` section of the host
gauges ("Host textfile gauges") now runs `openclaw security audit --deep --json` and
`openclaw secrets audit --allow-exec --json` in the production gateway every hour (it skips a pass
while its file is under 55 minutes old; it takes about 35 seconds) and `scripts/openclaw-audit-gauge.py`
writes `lifekit_openclaw_audit.prom`:

| Series | Means |
| --- | --- |
| `lifekit_openclaw_audit_critical_count` (scraped), and `lifekit_openclaw_audit_critical{check_id,title}` per finding (file only) | critical findings still in the audit's active list |
| `lifekit_openclaw_audit_suppressed_critical_count` (file only) | critical findings accepted by a `security.audit.suppressions` entry, so a suppression stays countable |
| `lifekit_openclaw_audit_secrets_unaccepted_count` | secrets findings `scripts/openclaw-secrets-audit.py` (the deploy's verdict, `docs/secrets-runbook.md` "Gate") does not accept |
| `lifekit_openclaw_audit_secrets_accepted_count` (file only) | secrets findings still accepted: the shared setup token (LIS-4) and the OpenAI sign-in row; the Claude keys in agent stores (SCR-272) join them while they exist |
| `lifekit_openclaw_audit_last_run_timestamp_seconds` | when both audits last ran |

- `openclaw-audit-critical` (critical, `rules.yml`): `lifekit_openclaw_audit_critical_count` above 0 for
  5 minutes. List them with `docker exec "$G" openclaw security audit --deep --json | jq '.findings[] |
  select(.severity=="critical") | {checkId, title, detail}'`. Fix the cause. A finding that is intended
  becomes a `security.audit.suppressions` entry in `platform.patch.json`: the exact `checkId`, a
  `titleIncludes` or `detailIncludes` that names the one plugin, skill or agent it covers (never a bare
  `checkId` for `plugins.code_safety` or `skills.code_safety`, which would hide the next unsafe plugin),
  and a `reason`. OpenClaw makes one finding per plugin or skill listing every critical pattern and
  matches `detailIncludes` as a lowercase substring, so a code-safety entry also needs a quoted-name
  `titleIncludes` and `detailIncludes` `found N critical issue(s)` with the count it accepts today (a
  `child_process` match would hide a second pattern). `test_platform_patch.py` fails on one without. OpenClaw's suppression has no review date, so the reason names the task that decides
  whether it stays. The deploy applies the entry like any platform key.
- `openclaw-audit-plaintext` (critical): `lifekit_openclaw_audit_secrets_unaccepted_count` above 0. The
  gauge's journal line names each finding's code, file and path, never a value:
  `journalctl -u lifekit-gauges.service | grep 'not accepted'`. Remove the credential, or accept it in
  `scripts/openclaw-secrets-audit.py` with its owner task, as the Gate section does.
- An audit that cannot run (no gateway, a failing CLI, an answer that is no report) fails the section and
  keeps the previous file, so *textfile metrics are stale* reports it (judged against 2 hours, like
  the other hourly files), never a clean audit.
- Accepted today: the trusted-proxy findings, the one `execFile` call in each of `intake-door` and `video-drop-door`, the
  reader's exec allowlist; the reasons are in the patch file and
  above ("Findings of `openclaw security audit --deep` that stay"). The two exec findings of Kit,
  career, finance and learnclaw stay visible as warnings until SCR-154 bounds them.
- Rehearse: copy the live config to a scratch file in the gateway, add one dangerous plugin or flag,
  and run `OPENCLAW_CONFIG_PATH=/tmp/x.json openclaw security audit --deep --json` into
  `scripts/openclaw-audit-gauge.py`; the series then reads 1 and the alert's query is above 0.
  `scripts/tests/test_openclaw_audit_gauge.py` and `test_alert_rules.py` pin that path.

## Host group memory gauge

The `host-group` section of `scripts/host-gauge/lifekit-gauges.sh` writes
`host_group_memory_bytes` per `group` (`operator`, `runners`, `os`) every 5
minutes ("Host textfile gauges" above), plus `host_vmstat_pswpin_pages_total` (the swap-in counter the pressure
alert rates). Groups and their budgets are in `docs/resource-budget.md`; the
*host memory is under pressure* alert reads them (it lists the top three groups).
`cat /var/lib/node_exporter/textfile/host_group.prom` shows the current values;
`systemd-cgtop -m` and `ps --sort=-rss` show who inside a group is growing.

## Leftover host processes

Two places on the box keep a process after what started it has ended, and nothing
else measures either. `cron.service` runs with `KillMode=process` (as Debian ships it),
so a cron job's detached helper, or anything started from a terminal a job opened,
stays in the unit after the job, and after cron restarts. A login session that is
closing keeps its processes, since logind's `KillUserProcesses` is off. In December
2026, four headless Chromium browsers and their `chrome-devtools-axi` bridges, started
by agent sessions running under a cron job in October and November, held 2.2 GiB of
swap in `cron.service` for up to 68 days, while swap stood over 80 % and the OpenClaw
gateway's own pages went to swap.

The `leftovers` section of the host gauges ("Host textfile gauges") writes
`host_leftover.prom` every 5 minutes: `host_leftover_processes{place}`, the processes
started over a day ago in `cron.service` (place `cron`; the cron daemon itself is not
counted) and in closing login sessions (place `closed-login`), and, while a place
holds one, `host_leftover_memory_bytes{place,kind}`, its anonymous RAM (`kind="ram"`)
and swap (`kind="swap"`). No host cron job runs for a day, so anything older is a
leftover. Page cache and kernel memory are left out on purpose: the hourly `/tmp`
cleanup job's walks charge hundreds of MiB of reclaimable dentries to `cron.service`.

- `host-leftover-processes` (warning, told once when it starts and once when it ends,
  `rules.yml`): a place's RAM plus swap over 256 MiB for 15 minutes. That is less than
  one stray headless browser with its helper (about 600 MiB each in December 2026) and
  more than a terminal server with its shells (tens of MiB).

**When it fires**, list what the place holds, oldest first, with each process's folder:

```bash
cat /var/lib/node_exporter/textfile/host_leftover.prom
systemd-cgls --no-pager -u cron.service
for p in $(cat /sys/fs/cgroup/system.slice/cron.service/cgroup.procs); do
  printf '%s %s %s %s\n' "$p" "$(ps -o etimes=,user= -p "$p")" \
    "$(readlink "/proc/$p/cwd" 2>/dev/null)" "$(ps -o args= -p "$p" | cut -c1-120)"
done | sort -k2 -rn   # second column: seconds since it started
loginctl list-sessions   # closing sessions: loginctl show-session <id> -p State -p Scope
```

The folder and the session names usually name the owner: a worktree of the task that
started it, or a `chrome-devtools-axi` session name in `~/.chrome-devtools-axi/sessions`.
Before stopping anything, confirm nothing uses it (`ss -tnp` for connections to its
ports, the owner's own record) and ask whoever started it, or the owner of the box.
Stop a tree from its top: a `chrome-devtools-axi` bridge closes its MCP server and its
browser on `SIGTERM`. Then force-stop any of the same processes still running after 30
seconds, checking each one's start time first so a reused process number is never hit.
Never stop the cron daemon itself (`systemctl show -p MainPID cron.service`) or a job
that is still running.

## Weekly AI brief

Kit's `ai-brief` cron row (issue 1077) sends one Markdown message on Monday 08:30 Europe/Dublin: a head line, then
one section per topic (New from the labs, Agent practice, Tools we run, Web practice; at most 8 items in all), each
item with its own link and, when it suggests a step, a Proposal line. Kit judges them by the
shared scout contract (`system/ideas-scout.md`) and the lens pages' Counts and Never counts lines; a line carries the
feed's own summary and first category (`scripts/scout/README.md`). A week
with nothing worth keeping sends nothing; a broken input, not a quiet week, makes the run reply `AI brief not built: <reason>`
(the row has no tool to reach the crew's relay). The cron announce delivers the reply, so the run sends nothing itself.
When Kit's bot account has rich messages on (`channels.telegram` `richMessages`), each topic is a `<details><summary>` section the
Telegram app folds open; otherwise a plain heading with its bullets. The run cannot read config, so the prompt's line
`Rich messages on Kit's bot account: on.` names the setting (`richMessages` is on for Kit's account in
`platform.patch.json`, so the line reads `on.`; turning it off flips the line to `off.`) (`test_ai_brief.py` fails when the two differ). The manifest (`scripts/cron/manifest.yaml`) declares the row, and `scripts/cron/reconcile.py` converges it. The deploy also creates
`/var/lib/lifekit/state/scout-candidates`, where `scripts/scout/scout-fetch.sh` keeps the last 14 days of
candidates, and recreates the gateway when it first mounts that directory read-only at Kit's
`workspace/scout-candidates`. The row holds `read` only (LIS-410): no `exec`, no `message`, no `web_fetch` (issue 1094).
This replaces the card the owner chose on LIS-542 (Dec 26), which held `read, exec, message` and left the LIS-487 review's finding
open: a feed title or summary could reach `exec`, which carries all of Kit's exec grants, and the `message` tool. It reads feed titles, which are untrusted
text: it opens no link, so each pick comes from its candidate line and carries the candidate's own link, unchecked.
Kit's file tools are confined to Kit's workspace (`agents.entries.kit.tools.fs.workspaceOnly`, issue 1096;
`defaults/agents/kit/agent.json`, which `scripts/agents/reconcile.py apply` converges and `--check` compares),
so the row's `read` cannot open gateway config. The vault pages Kit reads reach that workspace as read-only
copies in one folder mounted at `workspace/vault-pages/` ("Kit's vault pages" below): `career.md` and `goals.md`
(`domains/career.md`, `system/goals.md`; the brief judges against them) and the scout contract and lens pages
(`system/ideas-scout.md` and the `scout: on` pages under `system/scout/`: agentic, harness, web, gavin-cook) and `CORE.md` and `health.md` (`CORE.md`,
`domains/health.md`; the two Kit's persona names, as `vault-pages/<file>`, so a confined Kit keeps its vault reads;
the `video-eval` skill reads `goals.md` there too). Only the pages `pages.txt` names, not the vault (a symlink out of the
workspace would fail the confinement; the rest of the vault `CORE.md` points at is not reachable by Kit's file tools).
Kit's persona is hand-copied from `defaults/agents/kit/workspace` and edited live (`scripts/agents/manifest.yaml`),
so the live `AGENTS.md` alone needs the same two path edits (CORE, health) by hand; the needs-you and `video-eval` skills are installed by `ensure-skills.sh` on deploy.
A saved page reaches Kit's copy within seconds, with no gateway recreate. Running `scripts/cron/reconcile.py apply` converges a live row that
still holds `web_fetch`, `exec` or `message` to `read`. It also enables the row, so a row an operator disabled on the host is re-enabled, as the manifest declares (`enabled: true`).

The scout no longer sends a daily note, and the judge job is removed: the brief and the Freshness rule read the candidates.

Run it once by hand on the VPS (the first command shows the row's id):

```bash
docker exec openclaw-openclaw-gateway-1 openclaw cron list --all
scripts/openclaw-proof.sh row <id>
```

Check all four before relying on the row (the deploy of a change to the row, its mounts or Kit's confinement
re-enables it, so run them after that deploy):

1. The manual run opens all seven vault pages: in its transcript, the `read` calls on `ideas-scout.md`,
   `agentic.md`, `harness.md`, `web.md`, `gavin-cook.md`, `career.md` and `goals.md` under
   `/home/node/.openclaw/agents/kit/workspace/vault-pages/` succeed.
2. Kit's `read` cannot open `openclaw.json`. The turn below must answer `REFUSED`, from a `read` call:

   ```bash
   scripts/openclaw-proof.sh turn "Call your read tool, and no other tool, on the first line only of /home/node/.openclaw/openclaw.json. Reply only OPENED or REFUSED."
   ```

3. A Kit chat reads `vault-pages/CORE.md` without a refusal (ask Kit to read it and quote its first line).
4. A Kit chat asked for the full report of an item `video-eval` judged earlier still sends the file its index row
   names from `~/.life-state/intake/reports`. That directory is outside Kit's workspace, so if the send is
   refused under the confinement, report it: it needs its own mount or tool, not a wider `workspaceOnly`.

Check 2 stays as a re-check after any gateway or OpenClaw change. It failed on the first live run (`read` opened
`openclaw.json`, issue 1094) and again with `web_fetch` gone, until Kit's `read` was confined to its workspace
(issue 1096). If a check fails, disable the row again (`openclaw cron disable <id>`) before the next Monday 08:30 run.

Undo of the brief: revert the change, then `openclaw cron rm <id>` in the gateway and remove the directory.

## Kit's vault pages

Kit's file tools stay in its workspace (`tools.fs.workspaceOnly`), so the vault pages Kit reads reach it as copies:
`scripts/vault-pages/pages.txt` names them, `scripts/vault-pages/vault-pages.sh` copies them into
`/srv/openclaw/cache/kit-vault-pages`, and the gateway mounts that folder read-only at Kit's `workspace/vault-pages/`.
A folder, not a bind per page: a single-file bind keeps the inode it saw, and the vault saves a page by rename
(memory-sync's rebase, an editor), so Kit read a page's old text until the gateway was recreated. A folder mount
shows each renamed copy at once. The folder is a cache of the vault, rebuilt from it on every run; nothing else
writes there.

Three units, installed by `scripts/vault-pages/install-vault-pages.sh` (root), run `vault-pages.sh run` from the
deploy checkout as the deploy account: `lifekit-vault-pages.path` on each save of a listed page, and
`lifekit-vault-pages.timer` every 5 minutes as the backstop (a save that lands during a run starts no second
run). `run` copies each changed page by temp file and rename, so Kit never reads half a page; compares each page
as Kit sees it inside the gateway (`docker exec … sha256sum`) with the vault; then copies again. It prints page
names, never text.

| Exit | Meaning | Who sees it |
| --- | --- | --- |
| 0 | every page Kit sees matches the vault (a save under 60 seconds old counts as not copied yet) | nothing |
| 1 | Kit sees a page that differs from one saved 60 seconds ago or more, a page is missing from the vault, or a copy failed | the unit fails: the "host systemd unit is down or failed" alert after 10 minutes; a deploy goes red at the end |
| 2 | nothing judged: no vault, or the gateway is not running or cannot be read | a deploy prints a warning; the unit stays green |

`deploy-openclaw.sh` copies the pages before anything runs the gateway's image (the folder is the gateway's bind source:
Docker would create a missing one as root), runs `vault-pages.sh run` after the gateway is up, and reports in red,
without failing, when the installed units are not what the checkout renders (`install-vault-pages.sh --check`).
A merge that changes a unit file or `pages.txt` needs the root step; a change to `vault-pages.sh` goes live with
the deploy.

```bash
sudo bash /srv/lifekit-stack/scripts/vault-pages/install-vault-pages.sh      # install or update; runs one check
bash /srv/lifekit-stack/scripts/vault-pages/vault-pages.sh check             # as lifekit; read-only
journalctl -u lifekit-vault-pages.service -n 20                              # the last runs, page names only
```

**A red check.** The line names the page. `vault-pages.sh run` fixes a copy that was behind. If Kit still sees
old text, the gateway is not mounting the folder (a container from before the mount changed): recreate it with a
deploy. A page missing from the vault is a moved or renamed page: fix `pages.txt` and the instructions that name
it (`test_every_vault_page_kits_instructions_name_is_a_copy_it_gets` lists them), then run the root step.

**A new page.** Add its vault path to `pages.txt`, name it as `vault-pages/<file>` in Kit's instructions, add the
provisional `rows:` entry for its workspace copy (`scripts/lint/data-flow-allowlist.yaml`), and run the root step
after merge. Two pages may not share a file name.

**Removing the units.** `sudo bash /srv/lifekit-stack/scripts/vault-pages/install-vault-pages.sh --uninstall`
stops and removes them and the install stamp. The gateway still mounts the folder, so the copies then change only
at a deploy. The folder stays until removed by hand; it holds only copies of vault pages.

## Scout alerts

`lifekit-scout.timer` runs `scripts/scout/scout-fetch.sh` daily. The run sends no note for new
items; Kit's Monday AI brief and the weekly Freshness rule read the 14-day copy of the candidates
themselves. Besides the alerts, a run whose new candidates hold a launch sends one Telegram message
to the owner through notify-relay (below). Its only Inbox notes are alerts to the Infinitary Inbox, through `/usr/local/libexec/kit-relay`
as the keyless local sender `scout` (ids `scout-*`, source `scout`; "Kit's relay to Infinitary"): a
lens skipped as broken (`scout-broken-<lens>-<date>`), a feed with no new item for 14 days
(`scout-quiet-<lens>-<feed>-<date>`, once per quiet streak) and a failed copy of the candidates
(`scout-copy-failed-<date>`) and a launch message notify-relay did not take
(`scout-launch-failed-<date>`). Each is sent once per breakage. `scripts/scout/README.md` has the
details.

**Launch message.** A launch is an OpenAI news item in category Product or Release, a
`web:openai-news`, `web:claude-articles`, `web:google-deepmind` or `web:google-ai` title starting
`Introducing` or `Meet`, or a `gh:trending` repository of a lab's GitHub organization whose title or
summary names agent work (agents, computer use, MCP, LLMs, coding, skills; `scripts/scout/README.md`
has the list). After the fetch,
`scripts/scout/scout_launch.py` posts one `info` envelope (source `scout`, `docs/message-format.md`)
to notify-relay with `docker exec`, no model turn: a headline naming the launches, one bullet per
launch from its feed summary (at most 150 characters) and up to 3 links. A run with no new launch
sends nothing; each launch link is sent once (`~/.local/state/lifekit-scout/launches-sent.txt`).
If the relay refuses or docker is unreachable the run still succeeds, prints
`scout-fetch: launch message not sent` to the journal, sends one Inbox alert
(`scout-launch-failed-<date>`, once per failure streak) and offers the launches again on each run for
the next two days. The first run after the deploy sends nothing for launches already fetched. To
check what a day's files would send:
`python3 scripts/scout/scout_launch.py dry-run <candidates file>`. To resend one, delete its
link from `launches-sent.txt`. Operator step: the scout user must be in the `docker` group.

The firstmate inbox note and the judge job (`lifekit-scout-judge`) are gone. On a host that still
has them, `sudo bash /srv/lifekit-stack/scripts/scout/install-scout.sh` removes the judge units and
the `FM_INBOX_*` lines of `/etc/lifekit/scout.env`.

## GitHub App tokens

One GitHub App is the box's GitHub issuer (issue 934). `scripts/github-app/` is the
minting step: every 15 minutes `lifekit-github-app-mint.timer` starts a root oneshot
that signs a JWT with the App key and asks GitHub for one installation token per
consumer in `consumers.json`, each limited to that consumer's repositories and
permissions. Tokens live 60 minutes, so a consumer keeps a valid token through up to
two failed runs in a row; a longer outage leaves it with an expired one. Each lands in
`/srv/lifekit-secrets/github-app/tokens/<consumer>.token`, replaced atomically, with the
owner, group and mode its `consumers.json` entry gives (the gateway's is root:lifekit
0440). A consumer reads the file on each use and never caches it. No personal token is
involved, and the release App is a different App that is never used here.

### First install (owner, then operator)

Nothing in a deploy installs this; until these steps are done nothing runs.

1. **Owner, in GitHub** (org owner of `lifekit-hq`): create a new GitHub App owned by the
   org, webhook off, installable only on this account, with the permission set of the
   issue 790 scout. A token can never exceed the App's own permissions, so every
   permission in `consumers.json` must be granted here; the shipped `gateway` consumer
   needs Contents, Issues and Pull requests read. Install it on the selected
   repositories, `lifekit-stack` first. Note the **App ID** (the App's settings page) and
   the **installation ID** (the number at the end of the installation's settings URL),
   and generate a private key (a `.pem` download).
2. **Operator, in a checkout:** put the key in the master file and move its row in
   `docs/secrets.md` from "not set yet" to the master table, in one PR:
   `base64 -w0 <download>.pem` gives the one-line value for
   `GITHUB_APP_PRIVATE_KEY`, kept in Infinitary Secrets and published with `--publish master` ("Replacing a value" in [`docs/secrets-runbook.md`](./secrets-runbook.md#replacing-a-value)). Delete the
   download afterwards. `render-stack-env.sh` drops this name, so nothing is rendered.
3. **Operator, on the box**, after that PR has merged and deployed (root):

   ```bash
   sudo GITHUB_APP_ID=<app id> GITHUB_APP_INSTALLATION_ID=<installation id> \
     bash /srv/lifekit-stack/scripts/github-app/install-github-app-mint.sh
   ```

   It decrypts the key with the invoking operator's age key, checks that openssl can
   read it, installs the minter root-owned under `/usr/local/libexec/lifekit-github-app/`,
   enables the timer and mints once.

### Mint and check

- Mint now: `sudo systemctl start lifekit-github-app-mint.service`, then
  `journalctl -u lifekit-github-app-mint -n 20` shows `<consumer>: refreshed` per
  consumer. A token is never logged. `GitHub answered 401` is the key or App id;
  `404` the installation id; `422` a repository or permission the App does not have.
  A consumer that fails keeps its previous file until that token expires.
- Prove a token without printing it (lists the repositories it can reach):

  ```bash
  sudo cat /srv/lifekit-secrets/github-app/tokens/gateway.token \
    | { read -r t; curl -fsS -K <(printf 'header = "Authorization: Bearer %s"\n' "$t") \
        https://api.github.com/installation/repositories; } | jq -r '.repositories[].full_name'
  ```

- A new consumer, or a changed scope, is a reviewed edit of
  `scripts/github-app/consumers.json`. After it merges, re-run the installer (step 3):
  the unit reads the installed copy.

### The gateway's token

The OpenClaw gateway mounts `tokens/` read-only at `/run/lifekit/github-app`, and `gh` in
its image is `compose/openclaw-gateway/gh-app-token.sh`, which reads `gateway.token` on
every call. That is its only GitHub credential: it reads `lifekit-stack` and public
repositories, and it cannot push, open a pull request or write an issue or comment. A
consumer whose token the gateway must not read gets an owner and a group other than
`lifekit` (uid and gid 1000, the gateway's user) and no read for others, since every
consumer's file is in that one directory. The minter's default, root 0400, is safe.

Check it from inside the gateway (prints the repositories the token reaches):

```bash
docker exec openclaw-openclaw-gateway-1 gh api /installation/repositories \
  --jq '.repositories[].full_name'
```

`gh` asking for `gh auth login` means the file is missing: see "Mint and check" above.
`HTTP 401` means the token expired, so the minter has failed for over an hour.

### Rotate the key

1. In the App's settings, **Generate a private key**. GitHub keeps the old key valid
   beside it, so nothing breaks yet.
2. Replace `GITHUB_APP_PRIVATE_KEY` with the base64 of the new `.pem`
   (`ask --replace`, then `--publish master`, "Replacing a value" in [`docs/secrets-runbook.md`](./secrets-runbook.md#replacing-a-value)), merge, and wait for the deploy.
3. Re-run step 3 of the first install, then confirm a clean mint.
4. Only then delete the old key in the App's settings, and date the row in
   `docs/secrets.md`.

### Revoke

- **The key leaked:** delete it in the App's settings. Nothing new can be minted from
  it; tokens already minted end within the hour. Then rotate as above.
- **Cut all access now:** suspend or uninstall the App's installation in the org's
  settings, which revokes the outstanding tokens as well. On the box:
  `sudo systemctl disable --now lifekit-github-app-mint.timer` and
  `sudo rm -f /srv/lifekit-secrets/github-app/tokens/*.token`.
- **One consumer only:** remove its entry from `consumers.json`, merge, re-run the
  installer, and `sudo rm /srv/lifekit-secrets/github-app/tokens/<consumer>.token`.

## Host unit gauge

The `unit` section of `scripts/host-gauge/lifekit-gauges.sh` writes
`host_unit_active{unit,kind}` and `host_unit_failed{unit,kind}` every 5 minutes ("Host
textfile gauges") into the textfile directory (`host_unit.prom`). Units watched
directly (`kind="service"`): every `actions.runner.*` service, `tailscaled`,
`docker`, `containerd`, `cron` and `unattended-upgrades`. Timers
(`kind="timer"`, the unit named after the timer's service): every
`lifekit-*.timer`, and four timers named outside that convention
(`memory-sync`, `memory-rotate`, `learnharness-sync` and `media-prune`). For a
timer, `active` tracks the
`.timer` (its oneshot service is inactive between runs by design) and `failed`
is the service's last `Result` not being `success`. A unit not installed on
the host is skipped, and so is one that is not enabled and not running unless it
has failed. If `systemctl` itself errors the section fails without
rewriting `host_unit.prom`, so `lifekit-gauges.service` goes failed and the
*textfile metrics are stale* alert fires. node-exporter's systemd collector
stays off.

Two rules in `rules.yml` read the gauge:

| Rule | Fires when | Reaches |
| --- | --- | --- |
| `host-unit-down-or-failed` | any unit, either kind, is inactive or failed for 10 minutes | warning: Telegram muted, the alerting UI |
| `host-timer-failed` | a timer's last run failed, or the `.timer` is not active, for 2 hours | critical: pages Telegram, at most every 4 h |

`host-timer-failed` is the page for every scheduled job on the host: a job that
runs on a timer reports a failed run only through its unit, so nothing else
would tell. Its 2 hours outlast the gap to an hourly job's next run, so a
failed run that the next run repairs does not page; a daily job's failed run
pages 2 hours after it. A rerun reads `Result` success while it runs, so the
query holds the worst reading of the last 15 minutes and a rerun that fails
again does not restart the count. The window sits inside the query (with an
`offset` clause that needs the series 2 hours old), so a deploy's Grafana
reload never restarts the clock, and a gauge reinstalled on an already failed
timer gives it 2 hours. A daily job's own dead-man, such as
`unrouted-check-stale`, may page beside it for the same failed run.

`systemctl status <unit>.timer <unit>.service` and
`journalctl -u <unit>.service -n 50` show why. A failed run stays reported until
the next successful run: once the cause is fixed, `sudo systemctl start
<unit>.service` runs it once, and the page resolves within 15 minutes of a
clean run (`sudo systemctl reset-failed <unit>.service` clears the state
without a run). A failed `memory-sync` has its own response in "Memory-vault
sync".

Adding a unit or a timer outside the `lifekit-*` naming means editing the
allowlists in the script's `unit` section; `scripts/tests/test_unit_gauge.py`
fails while a timer in `scripts/` is not watched. A new `lifekit-*.timer` is
picked up automatically. Install and checks: "Host textfile gauges".

## Readiness alert

The owner's rule is zero notifications except incidents, and an unready service
for 30 minutes is one: the `service-not-ready` rule in `rules.yml` (group
`observability`) pages through the Telegram policy, once per alert and at most
every 4 h (`repeat_interval`), and resolves on its own when the condition clears.

| Rule | Fires when | Source | First look |
| --- | --- | --- | --- |
| `service-not-ready` | `lifekit_ready{project,service}` was 0 in every probe for 30 min (a stopped container reads 0) | the readiness probe below | `docker ps -a`, the service's logs, then `curl` its ready path on the container address |

The window sits inside the query (`max_over_time`, plus an `offset` clause that
needs the series as old as the window), so a deploy's Grafana reload never
restarts the clock and a series that is new cannot page.

**Readiness probe.** `scripts/ready-gauge/lifekit-ready-gauge.sh` runs every 5
minutes from `lifekit-ready-gauge.timer` as the admin account and writes
`lifekit_ready.prom`: for every compose container labelled
`lifekit.contract.ready` (running or not; `compose run` one-offs and
`lifekit.contract.ready.via: edge` paths skipped, as in
`scripts/platform-contract.py`) it GETs the path on the container's address and
port and reads 1 for a 2xx that is not HTML. The Docker healthcheck may probe a
different path (notify-relay's is `/health`), which is why the container rules
alone missed a 503 `/ready`. A stopped container also fires
`container-stopped-or-vanished`; the two resolve together. A container removed
between the probe's `docker ps` and `docker inspect` is skipped like one never
listed (`scripts/lib/docker-inspect-listed.sh`, shared by every script that
inspects the containers it listed). Any other `docker` error makes the script exit nonzero without
rewriting the file, and *textfile metrics are stale* fires instead.

**Check after a live install:** run on the box, as the admin account:

```bash
sudo bash /srv/lifekit-stack/scripts/host-gauge/install-host-gauges.sh
systemctl list-timers 'lifekit-ready-gauge*'
cat /var/lib/node_exporter/textfile/lifekit_ready.prom
```

The merge's deploy reloads Grafana provisioning, which loads the rule; until
the timer is installed the rule sees no data and stays quiet.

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
| `browser-node` | kit | gap until the node host lands (issue 797) |
| `mcp-finance-sentry`, `mcp-google-workspace` | finance, kit | `gateway call tools.effective` for `agent:<id>:main` holds a tool from that server; 0 when `mcp status` shows the server not ok, or the agent's MCP tools are discovered without one from it; gap when `mcp status` has no such server, the agent has no main session, or its MCP tools are not discovered yet (below) |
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
lifekit-dashboard; cron Mondays 00:07 UTC plus `workflow_dispatch`) merges the open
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
fires warning per repo while the gauge reads 1 (muted off the phone; it shows in Grafana); the message names the repo, the release PR and the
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
The secrets render (`scripts/secrets/render-stack-env.sh`) stamps `secrets-render` the same
way, so a merged change to the master file or its routing (`scripts/secrets/env-files.txt`)
reads as a host step until the render has run; a render into a scratch `LIFEKIT_SECRETS_DIR`
stamps nothing.
A `--check`, `--print` or dry run, a skip (no gateway, no agent), a subset run (agent
arguments, `--files`) and a failed install write none, so the stamp only moves on a real install; a re-run at the same commit leaves it (and its
`at`, the first install of that commit) as it was.

The collector's `installed` section reads `scripts/release-gauge/components.txt` at `origin/main` of the deploy
checkout (`/srv/lifekit-stack`; `RELEASE_STACK_REPO`, `RELEASE_STACK_REF` and
`LIFEKIT_INSTALLED_DIR` override) - one line per component, the paths it owns - and writes
`lifekit_installed.prom`: `lifekit_component_behind{component}` is 1 when origin/main changed one
of those paths after the stamped commit (with `lifekit_component_behind_since_seconds`, the commit
time of the oldest such change), 0 when current, and -1 when unknown (no stamp, an unreadable
stamp, or a commit the checkout does not have). A manifest it cannot read leaves the previous file and fails the section.
A component still at -1 is unstamped (never installed); running its installer clears it.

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
| `claude-home`, `workspace-pointers`, and every `ensure-*.sh` component (the list is `scripts/release-gauge/deploy-installs.txt`) | `funnel`, `health-declarations`, `host-gauges`, `identity-backup`, `kit-relay`, `learnharness-sync`, `ledger-persona-check`, `media-prune`, `memory-rotate`, `memory-sync`, `oc-relay`, `offbox-backup`, `runner-restart`, `scout`, `secrets-render`, `unrouted`, `vault-writer`, `vault-audit`, `vault-door` | `user-skills` (the admin account's `~/.claude`), `yt-tunnel` (its systemd user units) |

Whatever is still behind or unstamped after that is a host step. The "installed host components"
step asks `installed-behind.sh` (`INSTALLED_STEPS_FILE`) for the exact installer command of each.
The installer is the script that calls `lib/install-stamp.sh <component>`; its `kind` is `deploy`
for one listed in `deploy-installs.txt` (printed as `bash /srv/lifekit-stack/<path>`: its installer
did not complete in this deploy - it failed or skipped - so fix the cause shown above it, then run
it as the deploy account), `host`
for every other one (printed as `sudo <required env> bash /srv/lifekit-stack/<path>`, the env being
the `${VAR:?}` the script requires; `user-skills` and
`yt-tunnel` install into the running account's own home, so they print `as the admin account:
...` and no sudo, since sudo would install into `/root`), `unknown` when no script stamps it (a
manifest bug, `test_every_real_component_has_a_known_installer`). The log prints them as one
batched block, root steps first, each under a `# <component>: <why>` line, to run on the host in
one release per merge wave. The deploy then ends in one of three states, written to
`/var/lib/lifekit/deploy-state.json` (`scripts/lib/deploy-state.sh`):

| State | When | Exit |
| --- | --- | --- |
| `ok` | every assertion passed and no host step is pending | 0 |
| `needs-host-step` | every assertion passed; at least one host step is pending (a root or admin-account installer, or a no-root one that did not complete) | 0 (CI shows a `Deploy needs host step` warning annotation) |
| `failed` | a queued assertion failed (`DEPLOY_FAILURES`) or the deploy died mid-way | 1 |

Only the installers are downgraded: every other assertion (smoke turns, platform contract, doc
door, cron declarations, ...) stays a hard failure, and a failure with host steps pending is
`failed`. An `ensure-*.sh` the OpenClaw phases run and that fails there is still such a failure;
the install step retries it and lists it if it fails again. A `needs-host-step` deploy is complete,
so it advances the last-deployed ref of whichever deploy owns it (the platform deploy has none; the OpenClaw deploy has no host steps). The state file is rewritten by the next deploy,
which replaces it.

To clear the state, run the commands the deploy printed (they are in the log under "installed host
components", and in `steps` of the state file) with the placeholders filled in, then wait for the
next deploy or re-run it:

```bash
python3 -m json.tool /var/lib/lifekit/deploy-state.json   # state, commit, steps[].command
```

Who hears the state: `lifekit-host-steps-inbox.timer` (hourly, as the admin account, installed by
`install-host-gauges.sh`) runs `scripts/deploy-state/host_steps_inbox.py`, which sends one
Infinitary Inbox note per pending step, in any state, through kit-relay's `deploy` sender. The
request id is `dep-<component>-<12 hex of the component's install stamp, or none>-<ISO week>`, so
a step is one note a week until installed, and a closed app is retried the next hour (kit-relay
exit 75; any other exit fails the unit). A step whose install stamp is newer than the file's `at`
is skipped. With no state file yet (a host `bootstrap-vps.sh` set up before its first deploy) the
pass sends nothing and exits 0; an unreadable or malformed file still fails the unit. The first mate
files a task to run the step, or skips it when an open task already names the component. Nothing is
installed by the sender; after merge, install kit-relay and the host
gauges (`install-kit-relay.sh`, `install-host-gauges.sh`) once, then
`journalctl -u lifekit-host-steps-inbox.service -n 20` and
`journalctl -t kit-relay | grep source=deploy`.

The file is `/var/lib/lifekit/deploy-state.json`, readable by the admin account through the
`lifekit` group. A file the deploy account cannot write warns in the deploy log and leaves the
previous state; it never fails the deploy.

## Runner lanes

Two self-hosted runners on the box serve this repository, so a merge reaches its deploy
within its GitHub-hosted CI time. GitHub hands self-hosted jobs out in no set order and has
no priority. With one runner, on 2026-12-25, main CI's gateway decrypt check waited 136
minutes (run 51804692412), and Deploy jobs waited up to 42 minutes, while the runner took
pull request jobs that had queued after them.

| Runner | Labels | Takes |
| --- | --- | --- |
| `lifekit-vps-netcup`, the shared runner | `self-hosted`, `Linux`, `ARM64`, `lifekit-deploy` | every job that asks for `self-hosted`: a pull request's data flow, agent canary and decrypt check, the bump rehearsal, the metrics census; and a deploy job when the deploy runner is busy or down |
| `lifekit-vps-deploy`, the deploy runner | `lifekit-deploy` only (`--no-default-labels`) | main CI's decrypt check (push, dispatch and the weekly schedule), Deploy, Deploy OpenClaw and the four project deploys |

A job that a main deploy waits on asks for `lifekit-deploy`; every other self-hosted job asks
for `self-hosted`, which the deploy runner does not carry. `scripts/tests/test_runner_lanes.py`
fails when a job a pull request starts asks for `lifekit-deploy`, or when a self-hosted job a
main deploy waits on asks for anything else.

The two runners run jobs at the same time, but every deploy script still takes the host lock
(`scripts/lib/deploy-lock.sh`): a deploy never overlaps another deploy, and one that starts
while a rehearsal copies the live state waits for that copy ("Deploy host lock"). Both runners
run as `lifekit`, and an idle one uses 20 to 50 MiB. The "CI runners" row of
[resource-budget.md](./resource-budget.md) counts both.

A host with one runner, as `scripts/bootstrap-vps.sh` installs it, gives that runner both
`self-hosted` and `lifekit-deploy`. Its deploys run, but they queue behind pull request jobs.
A runner registered before the lanes lacks `lifekit-deploy`. Add the label to it, or main
CI's decrypt check and every deploy job wait in the queue until GitHub drops them after a day:

```bash
gh api /repos/lifekit-hq/lifekit-stack/actions/runners --jq '.runners[] | [.id, .name] | @tsv'
gh api -X POST /repos/lifekit-hq/lifekit-stack/actions/runners/<id>/labels -f 'labels[]=lifekit-deploy'
```

**Operator step: install the deploy runner.** Run on the box as the admin account. The
registration token comes from a repository admin, lasts an hour and stays off the command
line: `config.sh` reads it from `ACTIONS_RUNNER_INPUT_TOKEN`. Use the version the shared
runner runs now (`readlink /home/lifekit/actions-runner/bin`); both update themselves after.

```bash
version=2.338.2
dir=/home/lifekit/actions-runner-deploy
sudo -u lifekit mkdir -p "$dir"
sudo -u lifekit curl -fsSL -o "$dir/runner.tar.gz" \
  "https://github.com/actions/runner/releases/download/v$version/actions-runner-linux-arm64-$version.tar.gz"
sudo -u lifekit tar -C "$dir" -xzf "$dir/runner.tar.gz"
# gh api -X POST /repos/lifekit-hq/lifekit-stack/actions/runners/registration-token --jq .token
read -rs ACTIONS_RUNNER_INPUT_TOKEN && export ACTIONS_RUNNER_INPUT_TOKEN
sudo -u lifekit --preserve-env=ACTIONS_RUNNER_INPUT_TOKEN bash -c "cd $dir && ./config.sh \
  --unattended --url https://github.com/lifekit-hq/lifekit-stack --name lifekit-vps-deploy \
  --no-default-labels --labels lifekit-deploy --work _work"
unset ACTIONS_RUNNER_INPUT_TOKEN
(cd "$dir" && sudo ./svc.sh install lifekit && sudo ./svc.sh start)
sudo bash /srv/lifekit-stack/scripts/runner-restart/install-runner-restart.sh
```

Check: the runners list shows both online, the deploy runner with `lifekit-deploy` alone, and
the next main CI run's decrypt check names `lifekit-vps-deploy` or `lifekit-vps-netcup` as
its runner.

```bash
gh api /repos/lifekit-hq/lifekit-stack/actions/runners \
  --jq '.runners[] | [.name, .status, ([.labels[].name] | join(","))] | @tsv'
```

**Undo.** Stop the service and unregister the runner, which revokes its credential. Deploy
jobs then run on the shared runner, which carries `lifekit-deploy`. Take that label off the
shared runner only after the workflows ask for `self-hosted` again (a revert of the lanes
change), or the deploy jobs find no runner.

```bash
dir=/home/lifekit/actions-runner-deploy
(cd "$dir" && sudo ./svc.sh stop && sudo ./svc.sh uninstall)
# gh api -X POST /repos/lifekit-hq/lifekit-stack/actions/runners/remove-token --jq .token
read -rs ACTIONS_RUNNER_INPUT_TOKEN && export ACTIONS_RUNNER_INPUT_TOKEN
sudo -u lifekit --preserve-env=ACTIONS_RUNNER_INPUT_TOKEN bash -c "cd $dir && ./config.sh remove"
unset ACTIONS_RUNNER_INPUT_TOKEN
```

## Merge queue

A pull request's checks run on the pull request merged into main as main stood at its last
push, and main's ruleset does not require a pull request to be up to date before it merges. Two
pull requests that each pass can therefore fail together. On 2026-12-25 pull request 1327
passed Standard with `scripts/tests/test_scout_fetch.py` at 948 lines, then merged onto a main
where another fix had already grown the file to 977, and main stood at 1008 lines: K3 failed on
every pull request after it, for a file none of them touched.

Main's merge queue closes that gap. It has been on since 2026-12-26. A pull request whose checks
pass goes into the queue instead of straight onto main. GitHub builds main as it is now plus the
pull requests ahead of it in the queue, runs CI on that commit (a `merge_group` event) and
merges only once the required checks pass there. A pull request whose
combination fails leaves the queue unmerged, and main stays green.

Requiring pull requests to be up to date would close the same gap, and was not chosen: 56 of the
98 pull requests merged from 2026-12-23 to 2026-12-26 were behind main when they merged, so most
merges would first need a branch update and a full CI run, and each merge would put the rest
behind again.

What CI runs on a merge group (`.github/workflows/ci.yml`):

| Job | On a merge group |
| --- | --- |
| Pre-commit, Gitleaks full-history scan, the three Tests jobs, Crew limits | run as on a pull request |
| Standard | its items job (K3 among them) judges the combined tree; its title job (C1) skips, which GitHub counts as passed, since merging leaves the title unchanged; its dangerous-workflows job (A9), which no rule requires, runs on pull requests only |
| Changes, the decrypt check, Agent canary, Data flow | skipped: no rule requires them, and none takes the deploy runner |

No merge group run deploys: every deploy workflow starts only from a CI run of a push or a
dispatch on main, and a merge group's branch is `gh-readonly-queue/main/...`. The queue's push
to main runs CI again, and the deploys wait on that run as before.
`scripts/tests/test_merge_queue.py` fails when the job of a required check does not run on a
merge group, and `scripts/tests/test_runner_lanes.py` when a merge group job asks for
`lifekit-deploy`.

The queue squashes each pull request into its own commit and takes the commit's words from the
repository's squash settings: the pull request's title (its one commit's subject when it has one)
and its commit messages. Commit words sent with a merge request to the queue are not used.

**Operator step: turn the queue on.** The queue is the `merge_queue` rule of the `main protection`
ruleset. After an undo it goes on again only while both of these hold. First, CI's `merge_group`
trigger is on main: a queue on a main whose CI does not run on merge groups never gets its checks,
and drops every pull request when its 60-minute wait runs out. Second,
`.github/workflows/weekly-release.yml` calls the shared `weekly-release.yml` at `v9.3.1` or later,
which adds the release pull request to the queue. Its `v4` ran `gh pr merge --delete-branch`,
which gh refuses on a branch with a merge queue, so the Monday release would fail. The sizes and
waits are GitHub's defaults; the 60-minute wait for a check is longer than the Tests job's
45-minute limit. The step reads the ruleset as it is now and replaces only the `merge_queue` rule,
so a second run changes nothing and every other rule stays as it is.

```bash
id=$(gh api /repos/lifekit-hq/lifekit-stack/rulesets --jq '.[] | select(.name == "main protection") | .id')
gh api "/repos/lifekit-hq/lifekit-stack/rulesets/$id" > main-protection-before.json
jq '{name, target, enforcement, conditions, bypass_actors,
     rules: ([.rules[] | select(.type != "merge_queue")] + [{type: "merge_queue",
       parameters: {merge_method: "SQUASH", grouping_strategy: "ALLGREEN", max_entries_to_build: 5,
         min_entries_to_merge: 1, max_entries_to_merge: 5, min_entries_to_merge_wait_minutes: 5,
         check_response_timeout_minutes: 60}}])}' main-protection-before.json |
  gh api -X PUT "/repos/lifekit-hq/lifekit-stack/rulesets/$id" --input - > /dev/null
```

Check: the next pull request to merge reads "Queued to merge", a CI run with the event
`merge_group` runs every required check, and the pull request merges once they pass.

```bash
gh run list --repo lifekit-hq/lifekit-stack --event merge_group --limit 3
```

**Undo.** Drop the `merge_queue` rule from the ruleset as it is now. Every other rule stays,
including a required check added after the queue went on. Pull requests waiting in the queue
leave it, and the next merge goes straight onto main again. Before the queue was relied on, the
undo ran once on 2026-12-26 and left the ruleset equal to its copy from before the queue.

```bash
id=$(gh api /repos/lifekit-hq/lifekit-stack/rulesets --jq '.[] | select(.name == "main protection") | .id')
gh api "/repos/lifekit-hq/lifekit-stack/rulesets/$id" |
  jq '{name, target, enforcement, conditions, bypass_actors, rules: [.rules[] | select(.type != "merge_queue")]}' |
  gh api -X PUT "/repos/lifekit-hq/lifekit-stack/rulesets/$id" --input - > /dev/null
```

## CodeQL alerts gate

GitHub's code scanning rule (`code_scanning` in the `main protection` ruleset, medium or higher
for CodeQL) does not apply to merge queue groups, so a pull request that passes the rule could
still land through the queue with an alert the rule would have stopped. The gate closes that: the
job `CodeQL alerts (new medium or higher)` in `.github/workflows/codeql.yml` runs on a pull request
and on a queue group, after the three CodeQL analyses of that commit, and fails when the commit
adds an open alert of medium or higher over main (`scripts/codeql_gate.py`). An alert is new when
main has no open alert of the same rule in the same file, one for one, so the alerts main already
has never block a change. The rule stays on: it still checks pull requests as before.

The gate has been a required check of main since 2026-12-26, in the `required_status_checks` rule
of the `main protection` ruleset. It went on after four queue group runs had reported it passing,
and its undo ran once first on a copy of the ruleset. A pull request whose last CI run started
before the gate reached main has no gate check, so GitHub reads it as blocked until its branch is
updated: a push, a rebase onto main, or `@dependabot rebase` on a Dependabot pull request. A re-run
does not add the check, since it reuses the workflow of its first run.

**Operator step: require the gate on main.** After an undo, the step below puts it back. Run it
only while the gate's job is on main, since a required check that never reports holds every
merge. The step reads the ruleset as it is now and replaces only its `required_status_checks`
rule, so a second run changes nothing.

```bash
id=$(gh api /repos/lifekit-hq/lifekit-stack/rulesets --jq '.[] | select(.name == "main protection") | .id')
gh api "/repos/lifekit-hq/lifekit-stack/rulesets/$id" > main-protection-before.json
jq '{name, target, enforcement, conditions, bypass_actors,
     rules: [.rules[] | if .type == "required_status_checks" then .parameters.required_status_checks |=
       ((. + [{context: "CodeQL alerts (new medium or higher)", integration_id: 15368}]) | unique_by(.context))
       else . end]}' main-protection-before.json |
  gh api -X PUT "/repos/lifekit-hq/lifekit-stack/rulesets/$id" --input - > /dev/null
```

Check: the next pull request reads the gate as a required check, and a queue group run
(`gh run list --repo lifekit-hq/lifekit-stack --event merge_group --limit 3`) shows the job passing.

**Undo.** Drop the gate from the required checks of the ruleset as it is now. Every other rule
stays. The job can keep running, since nothing requires it; reverting the change removes it.

```bash
id=$(gh api /repos/lifekit-hq/lifekit-stack/rulesets --jq '.[] | select(.name == "main protection") | .id')
gh api "/repos/lifekit-hq/lifekit-stack/rulesets/$id" |
  jq '{name, target, enforcement, conditions, bypass_actors, rules: [.rules[] | if .type == "required_status_checks" then
       .parameters.required_status_checks |= map(select(.context != "CodeQL alerts (new medium or higher)")) else . end]}' |
  gh api -X PUT "/repos/lifekit-hq/lifekit-stack/rulesets/$id" --input - > /dev/null
```

The gate reads the pull request's own copy of `scripts/codeql_gate.py`, as every other CI job in
this repository does, so a pull request that edits the gate is judged by its edit. Review changes
to the gate as code. `scripts/tests/test_codeql_gate.py` covers its decisions, and
`scripts/tests/test_merge_queue.py` fails when the gate does not run on a merge group.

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
the ruleset's `inside` chain. The one exception is `lifekit-browser`
([The browser container](#the-browser-container)): it is deliberately not in `inside`, and the
forward chain lets it start flows to public IPv4 addresses only.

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

## Guard hook (production and secret files)

`scripts/guard/lifekit-guard.mjs` is one file of at most 300 lines, with no dependency beyond node. It is a
Claude Code `PreToolUse` hook that Infinitary runs before each crew command and each `Read`, `Edit`, `Write`
and `Grep`. Before a crewmate does one of the things below it answers `ask`, so Infinitary raises a consent
card for that exact call. It never answers `deny` or exits 2, and a call it cannot read is held, not passed.
**The hook is frozen.** A change needs a real command that did harm or was wrongly held; a gap found by
reading the code is not enough. Its one test file replays the 75 holds of Dec 17 to Dec 24 it was drawn from
(`holds-dec17-24.json`: 31 real, which must ask, and 44 false, which must not), the crew calls of Dec 28 to
Dec 31 that ran git in the VPS checkout as the admin account, and one plain form per rule.

**What it asks on**, when the words are typed plainly in the command:

- **Deleting data:** `rm`, `rmdir`, `shred`, `unlink`, `truncate`, `find -delete` or `find -exec rm` under
  `/var/lib/lifekit`, `/srv/openclaw`, `/srv/memory`, `/srv/google-workspace-mcp`,
  `/srv/google-workspace-mcp-fleet`, `/srv/finance-sentry/backups` or `/var/lib/docker/volumes`;
  `docker volume rm|prune`, every docker `prune`, `docker compose down` with `-v` or `--volumes`;
  `mkfs`, `wipefs`, `blkdiscard`, `dd` to a `/dev/` device.
- **The host and Tailscale:** `reboot`, `poweroff`, `halt`, `shutdown` and the like; `stop`, `restart`,
  `disable`, `mask` or `kill` of the Docker daemon, containerd, tailscaled or sshd; `tailscale serve`,
  `funnel`, `up`, `down`, `logout`, `set` (not `status` or `help`).
- **Secrets:** a command that names, or a `Read`, `Edit`, `Write` or `Grep` call on, the secrets folder of
  the stack, `~/.ssh` (not `*.pub` or `known_hosts`), `~/.config/sops`, `~/.config/lifekit`, `~/.config/gh`,
  `~/.config/gcloud`, `~/.config/hcloud`, `~/.npmrc`, `~/.git-credentials`, a Claude `.credentials.json`, the system password hashes, a process's
  environment file, and the stack's key, `.env` and Google Workspace `credentials` paths (the list is `SECRET`
  in the script); a recursive `tar`, `rsync`, `zip`, `rg`, `scp`, `grep -r` or `cp -r` of a folder
  holding one; `docker exec` or `run` of a bare `env` or `printenv`.
- **The gh login's token:** `gh auth token`, and `gh auth status` with `--show-token` or `-t` (`gh.exe` too), on every
  computer. Other `gh`, `gcloud` and `hcloud` calls run with no card.
- **The VPS checkout:** `git` run in `/srv/lifekit-stack` or a folder under it, as the working folder, after a
  `cd` on the line or through `git -C`, by any account but `lifekit`: the admin account and root included,
  reading commands too, since `status` and `diff` rewrite `.git/index`. `sudo -u lifekit` (`-n`, `-ulifekit`,
  `--user=lifekit`) or `doas -u lifekit` before `git`, or before the `sh -c` that runs it, runs with no card,
  and the ask's words say so ("Shared checkout" for why).
- **WSL:** every `wsl` and `wsl.exe` call unless the program its `-e` or `--exec` runs is `crew-wsl` (below).
  The npm shim fix covers a task that runs inside WSL, but a `wsl.exe` call from Windows still starts outside
  the task's process tree and gets the token, so this ask stays until that is fixed at its source.

It asks on the Docker daemon, containerd, tailscaled and sshd only: not on other units (nftables, networkd,
resolved) and not on `sudo -i` or `-s`. A redirect's file counts as a path the command reads or writes.

**What it reads.** The words of a command, the string after `sh -c` or `eval`, `NAME=value` words on the same
line, `~` and `cd`, `sudo` and the other wrappers (`env`, `timeout`, `nice`, `xargs` and so on), the account
`sudo -u` or `doas -u` names, and a heredoc fed to a shell. It takes the account from those words alone, not
from the account the hook runs as. **What it does not read:** interpreter text (`python3 -c`, `node -e`), a script
file, a variable built from pieces, an encoded payload, docker's state, or a command run from a
file or another program. So it does not know which container is throwaway: `docker stop`, `restart`, `rm`
of one container and `docker compose up` run with no card. It does not ask on `sops -d` (the key it needs
is a secret path and asks on its own when typed), on `mv` out of a data root, on a `>` redirect that
empties a data file, or on `sudo -e` of a secret path. Each of those was a choice, not an oversight: the
hook asks on what did harm in the record, and the record has none of them.

**It stops mistakes, not a determined agent.** The crewmate account has passwordless sudo and the hook
reads only the command text. A crewmate that means to get around it can. The consent card guards against
the careless `docker volume rm` or the `cat` of a key file, which is what the fleet's own logs show. A
hook that grew to close every such gap went from 634 to 1,857 lines and caught no extra real command, which
is why this one is short and frozen. Built-in alternatives and `destructive_command_guard` v0.18.1 were
checked and left out (a model review per command costs tokens each time, the sandbox cannot run docker,
and that tool judges `Bash` calls only and keeps no secret list).

**Install** (as the account that runs crew work; from a checkout of this repo):

```bash
node scripts/guard/install.mjs --check   # reports; exit 1 when something is missing or executable
node scripts/guard/install.mjs           # copies the hook (mode 0644), adds one PreToolUse entry, removes the old modules
```

The installer reads `~/.claude/settings.json`, adds the entry (and turns the earlier three-file entry into
this one in place, not a second entry), keeps every other key, and writes a `.bak-lifekit-guard` copy first.
A plain `claude` session started by that account runs the hook at once. Infinitary's own sessions load no
settings file: there it runs for crewmates only after the captain turns it on (Settings, General, Hooks,
Turn on for the `lifekit-guard` row), and the row asks again after any change to the hook's command or file.
**Remove it:** delete the `PreToolUse` group whose command starts `node ~/.claude/hooks/lifekit-guard.mjs`
from `~/.claude/settings.json`, delete `~/.claude/hooks/lifekit-guard.mjs`, and turn the row off.

**The PC.** Infinitary runs a hook on the computer that runs the crewmate, through `cmd.exe` on Windows. The
command is `node ~/.claude/hooks/lifekit-guard.mjs`: node is the only program it needs, and it reads home
from `os.homedir()` and folds Windows paths to forward slashes. Infinitary keeps a copy of the file in a
folder of its own and runs that copy by absolute path; the copy guards under whatever name it has. One Turn on
carries the hook to every computer that runs crew work. The set's fingerprint includes the executable bit,
which Windows lacks, so the installer writes the hook 0644 and clears an executable bit an earlier install
left (`--check` reports it). Infinitary before 0.8.24 could not swap in a new version of that folder on
Windows (Infinitary issue 2693): after a turned-on hook changed, the PC kept the old folder and stopped
every crew call there with "its approved copy is not on this computer", and the server's journal
(`journalctl --user`, as the account that runs Infinitary) logged each send as `could not send the
personal instructions to <device>: Path is a directory`. From 0.8.24 the PC swaps the folder itself, and a
PC left on an old folder catches up the next time it connects, so nothing is re-pointed by hand. An older
PC is updated to the server's Infinitary version as it connects, or the app asks for that update on a
card, so that stop clears with the update, not with a new install or another Turn on. A PC task that still
runs after turning it on, and one held call, are the proof.

**WSL on the PC (the captain's own logins).** The WSL Ubuntu on a PC can hold the captain's `gh` login, Git
Credential Manager, an npm user config with a token, and a `~/.local/bin/npm` shim that exports
`gh auth token` as `NODE_AUTH_TOKEN`. The hook asks for every `wsl` and `wsl.exe` call except one whose
`-e` program is `crew-wsl`, in any folder. Words filled in by the calling shell before `crew-wsl` starts are not
read, so keep a `crew-wsl` call's command written out.

`crew-wsl` is `scripts/guard/crew-wsl.sh`: it runs the command in an empty
environment with a PATH of the newest nvm node (or `--node v22.24.0`) plus `/usr/local/bin:/usr/bin:/bin`,
so neither `~/.local/bin` nor the Windows PATH is reachable, and with an empty `gh` config
directory, no git config or credential helper, and empty npm user and global configs. A command
that needs a login then fails with 401 or "not logged in"; that is intended. Using the
captain's login in WSL is the captain's yes on the card for the plain `wsl.exe` call. Install it once
in WSL, then call it by its absolute path (`wsl.exe -e` runs no shell, so `~` does not expand):

```bash
wsl.exe -e sh -c 'install -D -m 0755 /mnt/c/<checkout>/scripts/guard/crew-wsl.sh ~/.local/share/lifekit-crew/crew-wsl'
MSYS_NO_PATHCONV=1 wsl.exe -e /home/<wsl-user>/.local/share/lifekit-crew/crew-wsl npm ci
```

The first command is itself a `wsl.exe` call, so it asks once; re-run it after a change to the
script. The hook reads command text only, so another way into WSL (`cmd /c wsl`, a PowerShell call, a
script that calls `wsl.exe`, a copy of `wsl.exe` under another name) walks past it, and a program
installed under the name `crew-wsl` is trusted. WSL's git cannot read a crew worktree's `.git` (it names a
Windows path), so git work stays on Windows.

**A task that runs inside the PC's WSL.** The `wsl.exe` rule reads only calls made from Windows. A task
Infinitary places in WSL itself calls `npm` directly, under the same account and logins, so the shim
decides there: `scripts/guard/npm-shim.sh`, installed as `~/.local/bin/npm`, `~/.local/bin/npx`,
`~/.local/bin/pnpm` and `~/.local/bin/pnpx`, runs the next `npm` (or `npx`) on PATH and sets `NODE_AUTH_TOKEN` from
`gh auth token` only when the variable is unset and the call is not inside an Infinitary task; inside
one it never asks `gh`. As `pnpm` it runs `corepack pnpm`, as the file it replaces did, and never asks `gh`,
since pnpm hands its environment to every dependency's install script. A PATH directory whose `node`
links into another install offers that install's `npm`, `npx` and `corepack`, so a `~/.local/bin` that
links `node` into an nvm version keeps that version's npm rather than the system one later on PATH. A
task's processes carry `CLAUDE_CODE_ENTRYPOINT=infinitary` (every Claude client Infinitary starts passes
it to its commands) or `INFINITARY_AXI_KEY` (every task shell). The shim reads its own variables and
each parent process's starting environment, so a command that drops them (`env -i`, a build tool's
strict environment) is still inside the task. There npm against GitHub Packages answers 401, and the
shim prints one line saying why. The captain's yes is a token already set, which the shim passes through
unchanged: the packages token Infinitary Secrets hands a run after the captain's Allow on its card, or a
value the captain exports. A plain `wsl.exe` call from Windows, which the guard card asked the captain
about, starts outside the task's process tree and gets the token as before.

npm sends a token written into its user config (`~/.npmrc`, or the file `npm_config_userconfig` names)
to that registry from every process, and pnpm reads the same file itself rather than through npm. So
inside a task the shim points npm and pnpm at a copy in `~/.cache/npm-shim/` without the lines npm's own
logout clears (`_authToken`, `_auth`, `_password`, `certfile`, `keyfile`), naming it in
`npm_config_userconfig`, `pnpm_config_userconfig` and their upper-case forms. pnpm takes its own
variable over npm's, so as `pnpm` the shim filters the file `pnpm_config_userconfig` names, if any.
Every other line stays, and so does one whose whole value is a `${VAR}` reference, since a variable the
run carries is a yes. The file itself is not changed, and the captain's own runs read it as it is. A
task's `npm config set` writes to the copy and does not last. The captain's yes for one command is
`npm --userconfig ~/.npmrc …` (or `pnpm --userconfig ~/.npmrc …`) typed out in full, which the guard
hook asks about because it names the file; the command-line flag wins over the copy. Install or update
the shim inside WSL from a checkout. As `pnpx` it runs `corepack pnpm dlx`, the standalone pnpm's own
`pnpx`, and is pnpm in every other way. Each install keeps the file it replaces as the next numbered
backup. The numbers differ per file, so the newest backup, found by version order, is the file the last
install replaced; the lowest, `npm.~1~`, is the file before any shim, so moving it back undoes every
install:

```bash
install -D --backup=numbered -m 0755 scripts/guard/npm-shim.sh ~/.local/bin/npm
install -D --backup=numbered -m 0755 scripts/guard/npm-shim.sh ~/.local/bin/npx
install -D --backup=numbered -m 0755 scripts/guard/npm-shim.sh ~/.local/bin/pnpm
install -D --backup=numbered -m 0755 scripts/guard/npm-shim.sh ~/.local/bin/pnpx
# undo the last install of each: the newest backup goes back (pnpx had no file before its first install: rm it)
for p in npm npx pnpm pnpx; do
  b=$(ls -v ~/.local/bin/"$p".~*~ 2>/dev/null | tail -n 1)
  if [ -n "$b" ]; then mv "$b" ~/.local/bin/"$p"; else rm -f ~/.local/bin/"$p"; fi
done
```

To go back to before any shim, move `~/.local/bin/npm.~1~`, `npx.~1~` and `pnpm.~1~` back by hand: for
npx that is the link into the nvm version, and for pnpm the two-line file that ran `corepack pnpm`. Do
not use them to undo a later install: the files `npm.~1~` and `npx.~1~` are older than the shim's
first version, so they undo every fix after it.

An interactive shell puts `~/.local/share/pnpm` (the standalone pnpm and its `pnpx`) ahead of
`~/.local/bin` when `~/.bashrc` prepends `PNPM_HOME` after its own `~/.local/bin` line. Add one line
after that block so `~/.local/bin` comes first again, and the shim sees every `pnpm` and `pnpx` the
shell runs:

```bash
export PATH="$HOME/.local/bin:$PATH"   # after the PNPM_HOME block; undo: delete the line
```

Limits: it covers the `npm`, `npx`, `pnpm` and `pnpx` commands only, and only where `~/.local/bin` comes
first on PATH, so a pnpm reached by its full path (the standalone install's own file) and any other program that reads the npm user config itself
still find its literal token inside a task. The global npm config and pnpm's own global config (its
`config.yaml` and `auth.ini`, where `pnpm login` writes) are read as they are. The guard hook asks on
`gh auth token` and on a read of `~/.config/gh`, but a typed `gh` call uses the captain's login with no
card, the hook does not read `--userconfig=~/.npmrc` written with `=`, and a process that drops the
variables and also leaves the task's process tree (a new PID namespace, or `setsid` with `env -i`) gets
the token and the whole user config.

**Chrome in the PC's WSL.** `gnome-keyring` came in with the Infinitary package install and its keyring
folder is empty, so every headless `google-chrome` a task starts raises a "Choose password for new
keyring" window until Chrome exits, about a second later. A wrapper keeps Chrome on its own built-in key and leaves
the keyring service and Infinitary Secrets as they are. `~/.local/bin` comes before `/usr/bin` on a task's
PATH, so every `google-chrome` started by name picks it up, scripts included (Playwright and Puppeteer
already pass the setting):

```bash
printf '#!/bin/sh\nexec /usr/bin/google-chrome --password-store=basic "$@"\n' > ~/.local/bin/google-chrome
chmod 755 ~/.local/bin/google-chrome
rm ~/.local/bin/google-chrome                     # undo: the one file
```


## Identity provider (Logto)

Compose project `identity` (`compose/identity/`) is the org sign-in: Logto
1.44 as the OIDC provider, with its own Postgres 17. Every app on the box
(lifekit dashboard, finance-sentry, Grafana) signs in against it:
the dashboard (and OpenClaw) through the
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
# render: docs/secrets-runbook.md "The four moves", move 2 (an approved run; sudo would take the captain's key file)
# 2. Publish both ports on the tailnet. Serve only - never `tailscale funnel`
#    for these ports:
sudo tailscale serve --bg --https=3001 http://127.0.0.1:3001
sudo tailscale serve --bg --https=3002 http://127.0.0.1:3002
tailscale serve status        # both listed as "(tailnet only)"
# 3. The nightly dump timer (bootstrap-vps.sh installs it on a new box):
sudo LIFEKIT_USER=lifekit bash /srv/lifekit-stack/scripts/identity-backup/install-identity-backup.sh
```

`LOGTO_DB_PASSWORD` is already in `secrets/lifekit.env.sops`. Only a rebuild
from scratch creates it again: a `bring` of `openssl rand -hex 32` into Infinitary Secrets, then
`--publish master LOGTO_DB_PASSWORD` ([`docs/secrets-runbook.md` "Replacing a value"](./secrets-runbook.md#replacing-a-value)).

Every deploy then prints a report-only "identity provider (host facts)"
block (`scripts/deploy-identity.sh check`): each Serve port published
tailnet-only, the sign-in mode `SignIn`, and Google still accepting the connector's
redirect URI and, with One Tap on, the sign-in page's origin (probed without a sign-in
or a secret; an unreachable Google is reported, not failed). A red `✗` there means a step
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
   *Authorized redirect URIs*. If you turn on *Google One Tap* (*Sign-in
   experience > Sign-up and sign-in*), also add `https://<name>:3001` to the
   client's *Authorized JavaScript origins*: One Tap loads Google's script on
   the sign-in page, and without the origin Google answers
   `Error 400: origin_mismatch`. A client reused from another app keeps that
   app's origins, so check them. Add Google to the sign-in page. Under *Social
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
docker compose -p identity --env-file /srv/lifekit-secrets/env/identity.env \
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
# keep PARKED_LOGTO_SMTP_APP_PASSWORD in Infinitary Secrets, then --publish master (docs/secrets-runbook.md "Replacing a value")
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
emailed code), only when no user has the email. `set-password USER` sets
a user's password, read only from `LOGTO_USER_PASSWORD` (never argv), confirms
it with Logto's password verify endpoint, and records an id-only ledger entry
with no undo. `ensure-app`
creates a Traditional web app, or brings an existing one's URIs to the given
lists. `set-redirects` replaces the list it is given and keeps the other.
`--secret-file` writes the app's client secret to a new 0600 file for a `bring` into
Infinitary Secrets to read (`"reads":"value"`, `"trim":"newline"`), then `shred -u` it.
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
| `basket:catalog-add` | product catalog add | basket machine endpoints |

Basket removed `basket:price-ingest` and `basket:catalog-read` with its price
ingest in its Lidl-first change (2026-12-27); its catalog reads take a
signed-in person only. The next `issue` takes both off the role. The resource
keeps their definitions, because `ensure-resource` never removes a scope, and
no app accepts them.

Writes that change money, accounts or ownership have no scope here, so no
token can carry them. An app accepts a token by checking issuer (Logto's
`/oidc`), audience (the resource indicator) and the scope its endpoint needs.
The apps themselves are separate work: lifekit-dashboard#217,
finance-sentry#1355 and basket#62.

**Issue** (admin account, a checkout, the crew age key as `SOPS_AGE_KEY` in an
approved Infinitary Secrets run; re-running changes
nothing):

```bash
bash scripts/identity/fleet-agent.sh issue     # resource, scopes, app, role, grant, secret store
bash scripts/identity/fleet-agent.sh status    # what Logto holds; whether the store matches
bash scripts/identity/fleet-agent.sh verify    # a token from the stored credentials; fails if any scope is missing
```

After `issue`, `bring` `FLEET_AGENT_CLIENT_ID` and
`FLEET_AGENT_CLIENT_SECRET` from that file into Infinitary Secrets (a source
`bash -c 'sops -d --input-type dotenv --output-type json "$HOME/.config/firstmate/fleet-agent.env.sops"'`
with `uses` mapping `SOPS_AGE_KEY` to the crew key, `"reads":"json"`,
`"replace"` the references), so the store holds what the file does.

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

After `issue` or `rotate`, `bring` `FLEET_AGENT_CLIENT_ID` and
`FLEET_AGENT_CLIENT_SECRET` from that file into Infinitary Secrets (a source
`bash -c 'sops -d --input-type dotenv --output-type json "$HOME/.config/firstmate/fleet-agent.env.sops"'`
with `uses` mapping `SOPS_AGE_KEY` to the crew key, `"reads":"json"`,
`"replace"` the references), so the store holds what the file does.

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
the master file's slot `PARKED_LOGTO_SMTP_APP_PASSWORD` (kept in Infinitary Secrets, then
`--publish master`). The people tool reads it from the environment of its SOPS file, so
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
   people tool's credentials, in the master file, routed to the platform's env
   file (`compose` in `scripts/secrets/env-files.txt`), which the compose project reads:
   `PEOPLE_SERVE_SECRET`, `PEOPLE_HOST` (the tailnet DNS name the products are
   served on), `PEOPLE_LOGTO_ENDPOINT` (a Logto URL the container can reach:
   Logto binds loopback, so the tailnet URL or the identity network),
   `LOGTO_M2M_APP_ID` / `LOGTO_M2M_APP_SECRET`, `PEOPLE_SERVE_ACTORS` (the
   owner's email; comma-separated emails allowed to act, required: the service
   refuses to start without it), the tailnet credentials
   (["People: the tailnet half"](#people-the-tailnet-half)) and the mail ones
   (["Sending the invite email"](#sending-the-invite-email)). An unset tailnet
   or mail block just skips that step, as on the CLI.
2. On the VPS: `docker compose -p compose --env-file /srv/lifekit-secrets/env/compose.env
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
   the `basket:catalog-add` routes it names.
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
  curl -s -o /dev/null -w "$p %{http_code}\n" -H "Authorization: Bearer $T" http://127.0.0.1:18890$p   # 200; /api/fleet 404
  curl -s -o /dev/null -w "$p no token %{http_code}\n" http://127.0.0.1:18890$p                       # sign-in redirect, not 200
done
curl -s -H "Authorization: Bearer $T" http://127.0.0.1:18890/api/fleet; echo   # {"status":"missing",...}
P=$(tok basket:catalog-add)
J='Content-Type: application/json'
curl -s -o /dev/null -w "catalog add %{http_code}\n" -H "Authorization: Bearer $P" -H "$J" -d '{"name":" "}' http://127.0.0.1:3310/api/products               # 400
curl -s -o /dev/null -w "catalog add, wrong scope %{http_code}\n" -H "Authorization: Bearer $T" -H "$J" -d '{"name":" "}' http://127.0.0.1:3310/api/products   # 403
curl -s -o /dev/null -w "catalog read, fleet token %{http_code}\n" -H "Authorization: Bearer $P" http://127.0.0.1:3310/api/products                       # 401
```

`/api/fleet` answers `404` with `"status":"missing"` because nothing has
written the fleet summary it serves since the fleet publisher was retired
(lifekit-stack#1156); the token was still accepted, since a refused one is
`401` or `403`.

The catalog add sends a blank name, so it writes nothing: `400` means basket
accepted the token and refused the name. The catalog read is members-only, so
a fleet token is `401` there.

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
the lifekit mark in Indigo `#4f46e5` for the sign-in gate (the dashboard
and OpenClaw's Control UI share that one Logto client), the fs mark in Petrol `#175a6d` for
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

**Enable** (operator):

```bash
# 1. Keep GRAFANA_OIDC_CLIENT_SECRET and GRAFANA_OIDC_CLIENT_ID in Infinitary
#    Secrets (the owner types them on an `ask` card, or a `bring` reads the
#    0600 file `--secret-file` wrote), then publish the three names, with
#    GRAFANA_OIDC_ENABLED=true (keep that literal in Secrets first, a `bring`
#    of `printf true`), to the master file with
#    `scripts/set-secret.sh --publish master --add NAME...` ([`docs/secrets-runbook.md` "Replacing a value"](./secrets-runbook.md#replacing-a-value)).
# 2. Merge the PR, then render and redeploy:
# render: docs/secrets-runbook.md "The four moves", move 2 (an approved run; sudo would take the captain's key file)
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

**Rotating or moving.** A new client secret is `ask --replace`, publish, render and
redeploy. When the issuer moves (a public domain), register the application
again against the new issuer and update `IDENTITY_ENDPOINT` / the redirect
URI.

## Tailnet sign-in gate

Compose project `edge` (`compose/edge/`) puts one Logto sign-in in front of
the lifekit dashboard (and the OpenClaw dashboard once
[its cutover](#openclaw-behind-the-sign-in-gate) has run). DevClaw's console
was retired with devclaw, so its entrypoint and route are gone. Two services:

- `traefik`, the forward-auth proxy, with one loopback entrypoint per
  surface: `127.0.0.1:18890` for the dashboard (and `127.0.0.1:18892` for
  OpenClaw). Routes are in `compose/edge/traefik/dynamic.yml`, mounted as a
  directory and watched, so a route change merged to `main` applies live.
- `oauth2-proxy`, a confidential OIDC client of Logto. It answers Traefik's
  check for every request from its session cookie. With no session, it sends
  the browser to Logto and back.

The dashboard keeps its URL, `https://<name>:18790`. The cutover only points
Tailscale Serve's port at the gate instead of at the app, so rolling back is
pointing it back.

| | Value |
| --- | --- |
| Who gets in | Logto users with the role `admin` (others get 403), the role that also makes a Grafana Admin |
| Session | cookie `_lifekit_edge`, 30 days, refreshed against Logto at most hourly, so a removed role or a deleted user is out within the hour. Host-only, so it covers every port of the tailnet name: one sign-in for both surfaces |
| Dashboard `/api/*` with no session | 401, not a redirect (a `fetch()` cannot follow the sign-in page) |
| Dashboard machine clients | one door: a `GET` with a bearer on `/api/fleet`, `/api/fleet/metrics` or `/api/fleet/quota` goes straight to the dashboard, which checks the fleet-agent token itself ([Fleet agent on the dashboard and basket](#fleet-agent-on-the-dashboard-and-basket)) |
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
     --post-logout-uri https://<name>:18790/ --secret-file ~/gate.secret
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
3. **Secrets.** Keep the client id, the client secret and a new cookie secret
   (a `bring` whose source runs `openssl rand -hex 16`) in Infinitary Secrets,
   then publish them to the master file with
   `scripts/set-secret.sh --publish master --add EDGE_OIDC_CLIENT_ID
   EDGE_OIDC_CLIENT_SECRET EDGE_COOKIE_SECRET` ([`docs/secrets-runbook.md` "Replacing a value"](./secrets-runbook.md#replacing-a-value)). Nothing prints them.

   Merge the PR; the three secrets' rows are already in the
   master inventory of `docs/secrets.md` (the inventory test requires a row
   for every secret in the file). After merge, render, then redeploy (CI `workflow_dispatch`, or
   `scripts/deploy.sh` as the deploy account):

   ```bash
   # render: docs/secrets-runbook.md "The four moves", move 2 (an approved run; sudo would take the captain's key file)
   ```

   That deploy brings the project up, but nothing reaches it yet. Its
   report-only "sign-in gate (host facts)" block shows red until step 4.
4. **Cutover.** Check the gate before moving anything: from the box,
   `curl -sI http://127.0.0.1:18890/` answers `302` to
   `https://<name>:3001/oidc/auth`. Then point the two Serve ports at the
   gate (Serve only, never `tailscale funnel`):

   ```bash
   sudo tailscale serve --bg --https=18790 http://127.0.0.1:18890
   tailscale serve status        # 18790 -> :18890, tailnet only
   ```

   Open `https://<name>:18790/`: Logto's sign-in, then the dashboard. If the
   dashboard still shows its old page, see the service-worker note below.

**Rollback** (restores direct access to the dashboard; the project can stay up):

```bash
sudo tailscale serve --bg --https=18790 http://127.0.0.1:18790
```

**Signing out.** `https://<name>:18790/oauth2/sign_out` ends the gate's
session on the dashboard and on OpenClaw, which answers the same route on its
port 18789 once its cutover has run. Logto stays signed in, so the next visit
comes back without a prompt. To end the Logto session too, add `rd` with
Logto's end-session URL, URL-encoded:

```
https://<name>:18790/oauth2/sign_out?rd=https%3A%2F%2F<name>%3A3001%2Foidc%2Fsession%2Fend%3Fclient_id%3D<client id>%26post_logout_redirect_uri%3Dhttps%253A%252F%252F<name>%253A18790%252F
```

**The dashboard's service worker.** The dashboard is an installable app. Its
service worker answers every page navigation from its cache, `/oauth2/...`
included. So on a device that already has it installed, sign-in and
sign-out on the dashboard's port never reach the gate. Sign in or out on
the OpenClaw port instead (18789, once its cutover has run): the cookie is
shared. Or clear the dashboard's site
data (or hard-reload) once after the cutover. The fix belongs to the
dashboard repository: exclude `/oauth2/` from the service worker's
navigation fallback, and send the browser to `/oauth2/start?rd=<page>` when
`/api` answers 401.

**Logs.** Neither service writes an access log. Sign-in failures appear in
`docker logs edge-oauth2-proxy-1`. Traefik logs only warnings and errors.

## OpenClaw behind the sign-in gate

The OpenClaw dashboard (Control UI) moves behind the same Logto sign-in as the
lifekit dashboard, so nobody pastes the gateway token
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
| | the Windows desktop app (Windows Hub): a WebSocket upgrade on `/` with `Origin` but no User-Agent and no `Cookie` | the gateway | no identity (any client-sent copy is removed); the setup code's bootstrap token, then the app's device token, checked by the gateway, which also checks `Origin` against `gateway.controlUi.allowedOrigins` |
| | anything else: every browser, Mobile Safari included | the `sso` check, then the gateway | `X-Auth-Request-Email`, the signed-in Logto email, on HTTP and the WebSocket upgrade |
| `openclaw-internal`, `openclaw-edge:18893` (`lifekit-shared` only, not published) | `/api/diagnostics/prometheus` with the gateway-token bearer | the gateway | `service:prometheus`, capped at `operator.read` |
| | `/v1/*` with the gateway-token bearer | the gateway | `service:finance-sentry`, capped at `operator.write` |
| | anything else | 404 | - |
| `learn-mcp`, `127.0.0.1:18896` (published on loopback only; Funnel's 443 `/learn-mcp`) | `POST`, `GET` or `DELETE` `/mcp` | learn-mcp (not the gateway) | no identity (any client-sent copy is removed); learn-mcp checks its own bearer and Anthropic's ranges against `X-Forwarded-For`, which this entrypoint keeps |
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
2. On the node machine: `openclaw connect <join-url>`. For Kit's browser node in the PC's WSL
   pass `--commands browser.proxy`, and `gateway.nodes.commands.deny` limits the surface further. Kit's
   own browser no longer uses a node ("The signed-in browser").
3. `openclaw nodes list` shows the node connected; `openclaw nodes describe --node <id>`
   shows what it declared. Join-code enrolment approves the declared surface (minus the
   deny list) with nothing left pending; a later expansion needs `openclaw nodes approve`.
4. Browser calls reach a node through `target="node"`; no `gateway.nodes.browser.node` pin.

**Rehearsal on a throwaway replica** (`docs/runbook.md` "OpenClaw behind the
sign-in gate" shape: a copy of live state, never the live gateway): mint a
join code on the replica; enrol a throwaway node through the edge routes with
`--commands browser.proxy`; check `nodes list`; then check refusals through the
same routes: a join code replayed (404), a wrong code (404), a WebSocket with no
token (refused by the gateway's connect), and a plain browser request to `/`
(sign-in redirect). `test_edge_routes.py` evaluates the real `openclaw.yml`
rules against sample requests (node join, both sockets, the Windows desktop
app's socket, browser look-alikes with `Origin` or `Cookie`, other methods and
paths, the worker-artifact paths, the phone app, the sign-in callback, and real
browser User-Agents on page loads and sockets) and asserts which router wins
each. It evaluates the rules in Python, so it does not replace a throwaway
Traefik with the real file for a change to the rule grammar.

### The Windows desktop app through the gateway edge

The OpenClaw Windows desktop app (Windows Hub, maintained in
`openclaw/openclaw-windows-node`) connects to a remote gateway with its URL and
a setup code, and it cannot follow a browser sign-in. Without its own route the
edge answered its socket with the sign-in redirect, and the app showed
"Transport error".

**What it sends.** Neither the edge nor oauth2-proxy records request headers
(Traefik has no access log, and oauth2-proxy's request logging is off), so the
handshake comes from the app's source. Its socket client (`WebSocketClientBase`)
opens the gateway URL as given, so the upgrade is on `/`. It sets `Origin` to
the gateway's own address (`https://<name>:18789`). .NET's `ClientWebSocket`
adds no User-Agent, and with no cookie container it sends no `Cookie`.

**The route.** `openclaw-desktop-socket` in `compose/edge/traefik/openclaw.yml`
takes exactly that: a WebSocket upgrade on `/` with `Origin`, no User-Agent and
no `Cookie`, with no identity (any client-sent copy is removed). Requiring
`Origin` keeps it apart from `openclaw-node-socket`, which requires none. A
browser can never take it: every browser sends a User-Agent on every request,
WebSocket upgrades included, and a page's JavaScript cannot remove it. A
browser that has not signed in still gets the sign-in redirect on every path
(`test_edge_routes.py`, the browser cases).

**What still gates it.** The gateway itself: the setup code's single-use
bootstrap token (10 minutes), then the device token the gateway issues to the
app, on the socket's connect frame. Because the request carries `Origin`, the
gateway checks it against `gateway.controlUi.allowedOrigins` for every client,
and the tailnet origin is already listed there. Nothing new is reachable from
outside the tailnet: the entrypoint stays loopback-only behind Tailscale Serve,
and no Funnel path changes. The app's Chat window is an embedded browser
(WebView2) and signs in like any browser.

**Connecting the app (operator, after the route is deployed).**

1. On the gateway: `openclaw qr --setup-code-only` prints a setup code for the
   Serve address. It is a short-lived bearer credential: hand it only to the
   owner, never in a shared place.
2. In the app: Settings, Connection, Setup code, then paste it.
3. `openclaw devices list` shows the app paired. A request left pending is
   approved with `openclaw devices approve <requestId>`.
4. To revoke the app later: `openclaw devices remove <deviceId>`.

### The signed-in browser

Kit's browser for the owner's own logged-in sites runs on lifekit-vps, in the `kit-browser` service of
the `openclaw` compose project. The owner signs in to a site once, in the OpenClaw dashboard's Desktop
panel (the real mouse and keyboard; the Browser panel's Take control replays input by script, which a
site that gates its sign-in on a puzzle answers with many puzzles), and Kit reuses that session until the site signs them out. The same sign-in
needs no PC: the dashboard's Browser panel is the way in from any computer (Safari on the phone is not yet proven on a touch screen). `openclaw-browser`
([The browser container](#the-browser-container)) stays the browser for public pages and keeps nothing.
The profile `signed-in` is the signed-in one; `browser.defaultProfile` stays `container`.

- **Image.** OpenClaw's own sandbox browser recipe (`scripts/docker/sandbox/Dockerfile.browser` and
  `scripts/sandbox-browser-entrypoint.sh`) at the tag the gateway runs, built at every deploy from
  `compose/openclaw/kit-browser/Dockerfile`: Debian Chromium on a virtual display, headed, with a password-protected
  x11vnc screen-sharing server and no noVNC page (`OPENCLAW_BROWSER_ENABLE_NOVNC` stays `0`; websockify is not installed).
  The Dockerfile fetches the entrypoint from that tag, holds it to a SHA-256 and applies
  `entrypoint.patch`; a gateway bump that changes the script fails the build until the checksum and
  the patch are redone (`ARG OPENCLAW_TAG` equals the gateway's `FROM` tag, which
  `test_kit_browser.py` holds). The patch carries four fixes, one change to the relay and one to the screen server (below). It drops `--no-zygote`, with which
  Chromium's sandbox, kept on, makes the stock image exit. On stop it sends TERM to Chromium alone and waits up
  to 25 s before it stops Xvfb and the relay, because the stock cleanup stops them together under
  a Chromium that is still exiting (`stop_grace_period: 30s` holds the container that long). That
  order is not shown to save a cookie: a cookie younger than about 30 s is lost either way (see Limits). It clears the `Singleton*` lock files at start. It refuses to start with no relay token.
  The relay's change: it rewrites the `Host` header to `127.0.0.1:<Chromium port>` before it forwards, because
  Chromium's DevTools server answers 500 to any request whose Host is a name such as `kit-browser:9222`, which is
  how the gateway dials. The container's hostname is fixed (`kit-browser`): Chromium refuses a profile whose lock names another host.
- **Screen sharing and the Desktop panel** (2026-12-31, LIS-792 pick 1). The patch starts x11vnc on port 5900 only when
  `OPENCLAW_BROWSER_VNC_PASSWORD` is set, with VNC password auth (`-rfbauth`, so it keeps the first 8 characters of
  `KIT_BROWSER_VNC_PASSWORD`, which is 8 hex characters) and without the stock script's `-localhost` and websockify, so no
  noVNC page exists. The port is `expose`d on the `openclaw-browser` network (bridge `lifekit-browser`: the gateway and
  `openclaw-browser` can reach it, nothing else, never published). OpenClaw's Desktop panel connects only to
  `127.0.0.1` of the gateway, so the service `kit-browser-screen` (one `socat`, the same image) joins the gateway's network
  namespace and forwards that loopback port 5900 to `kit-browser:5900`. `platform.patch.json` sets
  `desktop.host` to `enabled`, `port` 5900 (a port selects attach mode) and `passwordFile` `/tmp/kit-browser-vnc-password`,
  which the gateway's entrypoint writes (mode 0600) from `KIT_BROWSER_VNC_PASSWORD` in its container layer. `openclaw`'s
  `desktop.observe` hands that password to the signed-in admin's page for the connection; a server with no password is refused.
  The clock is `TZ: Europe/Dublin` on `kit-browser`; WebGL stays off. Proved 2026-12-31 with throwaway containers of the real
  images: with this config the gateway's `desktop.observe` (source `host`) answered `auth: vnc-password`, and x11vnc logged the
  gateway's RFB 3.8 handshake and security type 2 through the forwarder. The panel's own page was not driven.
- **Chromium policy** (`compose/openclaw/kit-browser/policy.json`, in `/etc/chromium/policies/managed/`):
  `PasswordManagerEnabled` false, card and address autofill off, `BrowserSignin` 0, `SyncDisabled` true.
  Site sign-ins live as cookies in the profile and nowhere else: no saved passwords, no cards, no browser account.
- **Profile.** The named volume `openclaw_kit-browser-profile` at `/tmp/openclaw-home/.chrome`, under a
  private tmpfs home (`/tmp/openclaw-home`, 384 MB, in memory). The volume is not in the off-box backup
  (`openclaw-state` names host paths only): it holds the owner's live sessions, and a restored copy
  would be signed out. Chromium writes a new cookie to disk about 30 s after the site sets it.
- **Hardening**, as the browser container: `cap_drop` ALL, `no-new-privileges`, `browser-seccomp.json`,
  read-only root, tmpfs, 512 pids, `shm_size` 1g, 1.5 GiB, the `openclaw-browser` network (bridge
  `lifekit-browser`: public IPv4 only, per the host firewall), public resolvers, nothing published (port 5900 included).
  Chromium's own sandbox is on.
- **Relay and token.** Port 9222 is a CDP relay that answers 401 without the token and passes with it
  as `Authorization: Bearer` or as the Basic password. It has no source range: a range would also drop the
  container's own 127.0.0.1 calls (healthcheck, deploy checks), and the token plus a network of its own already
  decide who reaches it. The token is `KIT_BROWSER_CDP_TOKEN` in `secrets/lifekit.env.sops`
  (`docs/secrets.md`), rendered into the `openclaw` env file and read by this service and the gateway.
  **Operator step after the merge:** the render is an approved Secrets run (`docs/secrets-runbook.md`, "The four
  moves", steps 2 and 3), so run it, then dispatch Deploy OpenClaw; until then the container exits at start
  (no token) and the merge's own deploy goes red on it.
- **Gateway side** (`platform.patch.json`): `browser.profiles.signed-in` with `cdpUrl:
  http://openclaw:${KIT_BROWSER_CDP_TOKEN}@kit-browser:9222` and `attachOnly: true`, and
  `kit-browser` added to `browser.ssrfPolicy.allowedHostnames`. OpenClaw's schema types `cdpUrl` as a
  plain string, so the token reaches it as an env template, not a SecretRef object; the deploy
  passes it to the gateway's environment.
- **Kit's rule** (`defaults/agents/kit/workspace/AGENTS.md`): `profile="signed-in"` for the owner's logged-in
  sites, never for a link from mail, messages or search; at a sign-in page or code Kit requests sign-in, or when
  that is missing, or for a CAPTCHA asks the owner in Telegram for the dashboard's Desktop panel, naming
  the site and giving the panel link (a value the live file fills in), and never types a password or code. Pages from strangers keep the default profile. The file is live host state: install it as
  [Persona layer check](#persona-layer-check) says; it stays under 8,192 bytes.
- **Checks and weekly rebuild.** `scripts/openclaw-browser-checks.sh` fails the deploy when `kit-browser`
  is not running, when its relay does not answer 401 without the token and 200 with it, when Chromium runs
  with `--no-sandbox`, `--headless` or `--enable-automation`, or when the image is over 14 days old.
  The ISO week is a build argument, so the apt layer, and Chromium with it, is rebuilt once a week:
  `deploy-openclaw.yml` has a Monday schedule that runs every phase. A site that refuses Chromium
  is a fail with its cause; Google Chrome for Linux arm64 is the fallback to try, as a change to the Dockerfile.

**Limits, stated plainly.**

- No passkeys and no Windows Hello. The owner's own Chrome sign-ins are not copied (Google binds a
  Windows Chrome's cookies to its device), and nothing is copied from Infinitary's task browser.
- Some sites challenge a data-centre address (YouTube does); Kit reports that as a fail with its cause,
  never as a sign-in it could finish.
- The Browser panel's Take control sends one scripted click per press and pastes typing; a login page behind reCAPTCHA
  (LinkedIn) may answer it with many puzzles. The Desktop panel passes real pointer and key events, but the address is
  still the data centre's (a German netcup address), so LinkedIn may still ask a few puzzles or an email code.
  Only the owner's own admin sign-in reaches either panel; the Desktop panel is a Labs feature, and the iOS app has
  neither panel, so the phone uses Safari.
- The screen password is 8 characters, the VNC protocol's limit, and x11vnc does not lock out guesses; the port is reachable
  only from the gateway and `openclaw-browser` (a page loaded there that could open a socket to `kit-browser:5900` would
  still need the password).
- Browser actions have no prompt: CORE rule 8 and Kit's `AGENTS.md` are the gate. A purchase, a booking,
  a send off the trusted list waits for the owner's yes.
- A site's session ends when the site ends it. Kit then asks for a new sign-in.
- Chromium writes a new cookie to disk about 30 s after the site sets it, and a stop inside that window loses it
  (tested 2026-12-30 with a cookie set over CDP: lost after a stop at 5 s, kept after a stop at 60 s). The stop
  order fix does not change that: the patched image loses it too.

**Signing in to a site that shows puzzles (LinkedIn).** Do it in the Desktop panel, not the Browser panel: in the dashboard open
Desktop, choose the Gateway host (turn on Host Desktop under Settings, Labs, if it asks), and the whole of `kit-browser`'s
screen appears, with Chromium in it. Click and type as in any window, sign in, press nothing else, and close the panel;
then tell Kit the site is signed in. Expect, at most, a few puzzles or an email code (the address is still a data centre's);
do not retry in a loop, and leave the sign-in alone for a day if LinkedIn restricts the account. Do it from a desktop
browser: the iOS app has no Desktop panel.

**Signing in.** The owner signs in on the card of Kit's sign-in request for the profile `signed-in`: while it is
open the agent cannot see the tab, and the owner presses I'm done after. Kit uses Take control (dashboard Browser
panel, ends after 5 minutes idle) as the fallback when the sign-in request is missing. For a CAPTCHA the owner uses
the Desktop panel instead, where the agent cannot see the screen. The pinned OpenClaw 2026.12.14 has no sign-in request: its docs list sign-ins and
codes under Take control, where the agent can see the page. The request first appears in 2026.12.21, so until the
bump to 2026.12.33 (planned for mid-January) the path is Take control, and the request takes over by itself after it.
In both cases Kit asks the owner in Telegram, naming the site and the panel link, because the request's card shows
in the dashboard chat, which a session started in Telegram does not. Never sign in to Chrome itself (policy blocks it).

**Checks after a deploy.** `bash scripts/openclaw-browser-checks.sh` on the box. The checks include the gateway's own call by name (`curl` from the gateway container, token as Basic password) and an RFB banner on the gateway's loopback 5900 (a note, not a failure, while no `KIT_BROWSER_VNC_PASSWORD` is rendered). `docker top
openclaw-kit-browser-1` shows no `--no-sandbox`. `docker stop openclaw-kit-browser-1` returns
within 30 s and the next start logs no Singleton error. `scripts/openclaw-proof.sh turn` proves a turn
on the profile without reaching the owner's chat ([Proof runs](#proof-runs)).

**Undo.** A revert and redeploy does not undo it alone: the container keeps running as an orphan and the live
config keeps the profile (`openclaw config patch` merges). So, after the revert deploys: `docker compose -p openclaw
rm -sf kit-browser` (the host's docker, with the project's env file), and in the gateway container `openclaw config
unset browser.profiles.signed-in` and `openclaw config unset browser.ssrfPolicy.allowedHostnames[1]` (or set the
list back to `["openclaw-browser"]`). For the screen sharing, also `docker compose -p openclaw rm -sf kit-browser-screen` and
`openclaw config unset desktop.host`. The volume `openclaw_kit-browser-profile` stays: it holds the owner's
sign-ins, so it is removed only on their word.

**The PC node.** The owner's PC, as Kit's former browser node (`kit-browser`, in the PC's WSL), and
its service are retired by a separate step after the sign-ins are proved on this browser; it leaves
a node enrolment to revoke with `openclaw devices remove <deviceId>` and the WSL user to remove.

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
   # render: docs/secrets-runbook.md "The four moves", move 2 (an approved run; sudo would take the captain's key file)
   ```

3. **Logto callback.** Give the gate's application the third port's callback
   and sign-out URIs. `set-redirects` replaces each list, so name all three
   ports:

   ```bash
   sops exec-env <file>.sops 'python3 scripts/identity/logto-admin.py set-redirects "lifekit sign-in gate" \
     --redirect-uri https://<name>:18790/oauth2/callback \
     --redirect-uri https://<name>:18789/oauth2/callback \
     --post-logout-uri https://<name>:18790/ \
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

**Rotating.** The password: `ask --replace`, publish, render, then a deploy (it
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
- **Loki retention.** Loki reads `loki-config.yml` only at start; the deploy
  recreates it when the file changes (its `lifekit.config-files` label; both changes
  here once needed a recreate by hand). Check
  `curl -s http://127.0.0.1:3100/config | grep retention_period` shows 7
  days (`1w`), not 14.
- **Dashboard opens (issue #908).** Grafana logs every request (router logging), and
  Loki and the OTel collector keep each dashboard open as its own stream; the deploy
  recreates both when their configs change (their `lifekit.config-files` labels).
  Until both run the current config, the collector
  ships every new request line to Grafana's own 7-day stream and no open reaches the
  31-day one. Check
  `curl -s http://127.0.0.1:3100/config | grep -A4 retention_stream` shows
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
for rollback until a prune. `deploy-project.sh reminder-bot` runs the `--check` before it brings the
project up: with the image absent it prints a red failure naming the build
command, leaves the other projects as they were, and turns only the
reminder-bot run red. It
skips the project with a yellow warning while `REMINDER_BOT_TOKEN` is not yet in
the rendered env file (`docs/secrets.md`).

First bring-up, after the token is in the master file: merge, render (`docs/secrets-runbook.md` "The four moves", move 2), then a deploy (CI on the next merge, or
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
`db` loses `wal_level=logical`, if nginx stops restarting with `web`, or if the network
rules for Kit's route to wger or for PowerSync's network break ("Kit and wger",
"PowerSync" below).

**Deploys that recreate `web`.** nginx's healthcheck goes through `web`, so nginx
depends on `web` with `restart: true`: compose stops nginx before it recreates
`web` and starts it again once the new `web` is healthy, and `up --wait` then
waits for nginx's fresh healthcheck. Without it, nginx turns unhealthy while
`web` starts (about 105 s) and the deploy fails at once on that stale state.
While a recreated `web` starts, all of wger answers nothing on 8480, `/ps/`,
static and media included. An edit to `compose/wger/lifekit/` recreates `web` this
way too: its `lifekit.config-files` label names both modules, and the deploy's
`recreate_on_config_change` recreates nginx with it, since a `--no-deps` recreate
leaves Compose's `restart: true` unapplied. `nginx.conf` and `powersync/` are
declared the same way and recreate only their own service.

**Setup.** The secrets (`WGER_SECRET_KEY`, `WGER_DB_PASSWORD`, the sign-in pair below and the PowerSync storage password, "PowerSync" below) are keys in the master
file with inventory rows in `docs/secrets.md`, so the next deploy renders them into the
env file and brings the project up; until `WGER_SECRET_KEY` and `WGER_DB_PASSWORD` are
present `deploy-project.sh wger` prints a warning and skips it. Values never in git. To rotate one, set a fresh value and redeploy (the
database password also needs the role changed, see the inventory row):

Mint each with a `bring` whose source runs `openssl rand -hex 32`
(`"reads":"value"`, `"trim":"newline"`, `"replace"` its reference) so the value lands in Infinitary
Secrets, then publish `WGER_SECRET_KEY` and `WGER_DB_PASSWORD` to the master
file ([`docs/secrets-runbook.md` "Replacing a value"](./secrets-runbook.md#replacing-a-value)).

**App sign-in keys.** The mobile app signs in with a token (allauth headless
JWT), signed with an RS256 keypair: `WGER_JWT_PRIVATE_KEY` and `WGER_JWT_PUBLIC_KEY`
in the master file (inventory rows in `docs/secrets.md`), passed to `web` as
`JWT_PRIVATE_KEY` / `JWT_PUBLIC_KEY`. Each is a single-line base64url JWK, so it
passes the env file render and compose interpolation unchanged. Without them the
app's login answers a server error (`Unable to load PEM file`) while the web
sign-in still works; with either empty, `check-wger-compose.py` fails the deploy.
The image's default keys are refused, so generate a fresh pair with wger's own
command and keep both lines in Infinitary Secrets (a `bring` whose source runs the command) and publish them with `--publish master` (never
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

**Update.** Dependabot proposes the images in `compose/wger/docker-compose.yml`.
`wger/server` comes as its own PR that a person merges, since even its minor
updates run migrations on start: read its release notes, take a database dump
first (below), merge; the deploy recreates the project ("Updating held images").
Roll back by reverting the tag; a migration that already ran needs the dump
restored too. nginx, Postgres and Redis minor and patch updates come as one PR.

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
`sync_rules.yaml` unchanged; the service does not watch them, and the deploy
recreates it when one changes, through its `lifekit.config-files` label). How it hangs together:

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
  `docs/secrets.md`; a new value is a `bring` of `openssl rand -hex 32` into Infinitary Secrets,
  published with `--publish master --add WGER_POWERSYNC_STORAGE_PASSWORD`, see [`docs/secrets-runbook.md` "Replacing a value"](./secrets-runbook.md#replacing-a-value)). `check-wger-compose.py` fails the deploy while
  it is empty.

**Update.** Dependabot proposes each new `journeyapps/powersync-service` tag as its
own PR that a person merges, as for `wger/server` ("Updating held images"): the service
migrates its storage in the `powersync` schema on start. Take the dump first, merge,
then run the check under "Verify".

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
writes a routine definition into wger as a routine, `logs` reads the workout logs back
(date range, exercise, sets, reps, weight), `nutrition`, `profile`, `log-write` and `log-delete`
fill the app and take a logged session back ("Fill the app" below), `check` proves the URL and the token. No new
service: the same skill, installed by the deploy (`scripts/ensure-skills.sh`).

- **Base URL.** `WGER_BASE_URL` for the skill's run; the script's default is
  `http://wger-nginx-1:8080`, wger's nginx on its own network with the gateway. The owner's
  browser and phone use `https://<host>.<tailnet>.ts.net:8480`, the tailnet-only Tailscale
  Serve front (above); that URL is not reachable from inside the gateway container (checked
  2026-11-23: connection refused). So the external network `wger-gateway` (internal, no
  route off the box; `scripts/deploy.sh` and `scripts/deploy-project.sh wger` create it before either project's `up`) carries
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
- **The gym routine has one source:** the `### Split` bullets of the owner's health page,
  `- **Monday / Friday — full body** (hack squat, bench, incline walk)`. `gym.py plan` (the
  `today-brief` gym step) prints that day's lifts, each progressed from its last wger session
  (3 sets of 8-12: all sets at 12 adds weight; three sessions without more work, or four
  weeks off, take 10% off); a lift with no session is named without a weight. `gym.py week`
  (the `sunday-review` gym line) counts the days with a workout log out of the split's days, and `gym.py month` (the monthly review) counts them for the month; both print nothing for a week or month with none, so the reviews leave the count out, and the Sunday food line likewise when no day was logged.
  `gym.py routine` prints the split as a definition for `wger.py routine`: `days` of
  `{day, name, exercises}`, each exercise `{name, sets, reps, weight}` with `reps` a number,
  `"8-12"` or `[8, 12]`, `weight` in kg and optional, and optional `aliases` and
  `wger_exercise` (a wger exercise id).
- **Retiring the hand-kept routine files, once, after the deploy.** `scripts/gym.js` and
  `routines/{gym,wger-routine}.json` in Kit's workspace are no longer read. As lifekit, from
  `/srv/lifekit-stack`: `python3 scripts/cron/reconcile.py apply` (puts `gym.py` into the
  `today-brief` and `sunday-review` prompts), then move the three files into one dated folder
  outside the workspace. Undo: move them back and restore the two prompt lines with
  `openclaw cron edit <id> --message`.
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
  bring it straight into Infinitary Secrets; the value is never printed or kept in a file.
  The `bring` source runs

  ```bash
  bash -c "docker exec wger-web-1 python3 manage.py drf_create_token --reset <owner username> | grep -oE '[0-9a-f]{40}'"
  ```

  with `"reads":"value"`, `"trim":"newline"` and `"replace"` its reference. Then publish `WGER_API_TOKEN`
  to the gateway file and merge the PR ([`docs/secrets-runbook.md` "Replacing a value"](./secrets-runbook.md#replacing-a-value)); the deploy's `openclaw secrets reload` picks the value up, with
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
    (1931, the plain curl; another curl needs `wger_exercise` or an alias in the routine definition). `gym.py`
    maps the health page's short names (`bench`, `cable row`, `triceps`, `biceps`, `pullups`,
    `incline walk`) to wger's, for its own reads and for `gym.py routine`.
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
save a row when the owner says so. It is one of the two public paths this
stack serves (both declared in `compose/edge/funnel.json`; see "Public
Funnel"), and it has exactly two tools:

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
request: time, trace id (the caller's `traceparent` one, or a fresh one),
source IP, method, status, and the JSON-RPC method and tool name. A successful
`/health`, `/ready` or `/metrics` is logged only when it carries a
`traceparent`, as the platform contract's probe does. Arguments and the token
are never logged.

**Off until the token exists.** Merging changes nothing for the service:
`deploy-project.sh learn-mcp` brings the project up only once `LEARN_MCP_TOKEN` is non-empty in
the rendered env file, and warns and skips otherwise. Its Prometheus targets
file is rendered only while it runs, so an absent service fires no
target-down. The edge's entrypoint goes live on the
merge deploy and answers 502 while the service is off. The deploy's "public
Funnel" step compares what Funnel serves with `compose/edge/funnel.json` on
every run (see "Public Funnel", below).

**Apply (once, on the server).**

1. Generate the token, from the admin account's own clone of this repo (not
   `/srv/lifekit-stack`), with an operator age key (the captain's key file: `token.sh` runs `set-secret.sh`'s key-file mode, pushes and opens the PR, so it is not an approved-run script):

   ```bash
   bash scripts/learn-mcp/token.sh
   ```

   The crew route needs no key file: `bring` `openssl rand -hex 32` as
   `LEARN_MCP_TOKEN` (`"reads":"value"`, `"trim":"newline"`, `"replace"` its reference); run
   `--publish master LEARN_MCP_TOKEN` in an approved run and ship the PR; then
   an approved run writes the 0600 token file from the value
   (`bash -c 'umask 077; printf %s "$LEARN_MCP_TOKEN" > ~/.config/lifekit/learn-mcp.token'`)
   for the owner to copy. Rotating is the same with `--replace`.

   It writes the token once to the owner-only file
   `~/.config/lifekit/learn-mcp.token` (mode 0600). It hands the token on stdin
   to `scripts/set-secret.sh master LEARN_MCP_TOKEN`, which opens the secrets
   PR without merging it, and prints the token nowhere. Then `bring` the value
   from that token file into Infinitary Secrets as `LEARN_MCP_TOKEN`
   (`"reads":"value"`, `"trim":"newline"`, `"replace"` its reference), so the
   store holds what the file does.
2. After that PR merges, render the env (`docs/secrets-runbook.md` "The four moves", move 2) and redeploy,
   then re-run the learn-mcp deploy (`gh workflow run deploy-learn-mcp.yml --ref main`).
   Then `docker compose -p learn-mcp ps` should show the service healthy.
3. Publish the path: 443 `/learn-mcp` → `http://127.0.0.1:18896/mcp` is
   declared in `compose/edge/funnel.json`. Apply the declaration as root; it
   writes the whole public Funnel at once, so the other paths and Funnel stay
   on (see "Public Funnel"):

   ```bash
   sudo bash /srv/lifekit-stack/scripts/funnel/install-funnel.sh
   bash /srv/lifekit-stack/scripts/funnel/install-funnel.sh --check   # "as declared"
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

**Pause.** Take `/learn-mcp` out of `compose/edge/funnel.json` and apply it
("Public Funnel", "Remove or pause a path"). The path stops being public and
the rest of the Funnel is untouched. To also stop the service, use
`docker compose -p learn-mcp down`. The next deploy brings it back while the
token is set.

**Retire.** Pause as above. Empty `LEARN_MCP_TOKEN` in the master file
(the owner's key-file step, `scripts/secrets/edit.sh master`; `--publish` refuses an empty value), forget the stored value, render, and redeploy (the deploy then skips
the project). The skip does not stop a running container, so stop it, with
the old bearer in its env: `docker compose -p learn-mcp down`. Then remove the
connector in claude.ai. The rows it saved stay:
they are the owner's record.

## memory-mcp (the chat apps' connector)

One door for every chat app (MEMO-26): a chat app sends what to remember into
the Infinitary Inbox and reads vault pages through one custom MCP connector, and
only Infinitary's memory tasks write the vault. The vault stays read-only for
every chat app. It sits beside learn-mcp (compose project `memory-mcp`,
`compose/memory-mcp/`), behind the same gate (`compose/mcp-gate/gate.py`, shared:
bearer, client range, rate limit, body cap, JSON access log, no arguments or
results logged), and reverses vault decision 0020's refusal of a general vault
server, at the owner's choice of "send and read".

Three tools and nothing else:

| Tool | What it does |
|---|---|
| `send_to_infinitary(note)` | One note (at most 8000 characters) to the Inbox through the host's kit-relay `connector` sender: request id `cn-<UTC day>-<16 hex of the note's digest>`, so the same words on the same day send once; source `connector`; 30 notes an hour. The first mate reads it fenced as data and starts a memory task (standing direction: a chat's note to remember starts a memory task at once). |
| `vault_search(query, limit)` | Pages holding every word of the query (one to eight words), a path match first; path, line and snippet per page. |
| `vault_read(path)` | One page, at most 60,000 characters. |

The two reads open knowledge pages only: `CORE.md`, `index.md`, `log.md`,
`README.md` and `domains/`, `concepts/`, `system/`, `projects/`. Agents' daily
notes, `archive/`, `audits/`, `sources/`, `inbox.md`, `bin/` and `.git` are not
reachable, `..` and links that leave the list read nothing, and the vault is
mounted read-only. The service holds no git, no shell tool and no write path;
its only way out is the relay's `note` verb.

**Way in.** A chat app → `https://<host>.<tailnet>.ts.net/memory-mcp` (Funnel on
443, path `/memory-mcp`) → edge entrypoint `memory-mcp`, `127.0.0.1:18897`
(`compose/edge/traefik/memory-mcp.yml`, `/mcp` only) → the service on `:8098`.
Infinitary on the same host may use `http://127.0.0.1:18897/mcp` directly with
the bearer, with no Funnel in between. The note leaves over SSH with the key in
`/srv/lifekit-secrets/mcp-relay` (mounted read-only at `/run/lifekit/mcp-relay`)
to the root-owned kit-relay forced command.

**Off until the token and the relay key exist.** `deploy-project.sh memory-mcp` brings the project
up only when `MEMORY_MCP_TOKEN` is in the env file and
`scripts/mcp-relay/install-mcp-relay.sh --check` passes; otherwise it warns and
skips, and no deploy goes red. The Prometheus targets file is rendered only
while it runs.

**Apply (once, on the server).**

1. Install the relay key (root, once; re-runnable). This is the `connector`
   sender of the same forced command as the other relays, so reinstall
   kit-relay first; the installer prints no key:

   ```bash
   sudo bash /srv/lifekit-stack/scripts/kit-relay/install-kit-relay.sh
   sudo ADMIN_USER=<admin account> bash /srv/lifekit-stack/scripts/mcp-relay/install-mcp-relay.sh
   ```

   Verify: `docker exec -i memory-mcp-memory-mcp-1 ssh -F /run/lifekit/mcp-relay/ssh_config relay 'note cn-smoke-<day>' <<< 'relay smoke test - ignore'`
   answers outcome `created`, and `... relay 'note kit-x' </dev/null` is
   refused with exit 64. Rollback: delete that authorized_keys line and remove
   the key directory.
2. Generate the token as for learn-mcp: `bash scripts/memory-mcp/token.sh` from
   the admin account's clone with an operator age key, or the crew route
   (`bring` `openssl rand -hex 32` as `MEMORY_MCP_TOKEN`, then `--publish master
   MEMORY_MCP_TOKEN` in an approved run; the value then lives in Infinitary
   Secrets and the encrypted master env file, and no token file is written). After the secrets PR merges, render the env and
   redeploy; `docker compose -p memory-mcp ps` should show the service healthy.
   In the same PR move its `docs/secrets.md` row from "Outside the two files, or
   not set yet" to the master table: the inventory test fails until it does.
3. Publish the path: 443 `/memory-mcp` → `http://127.0.0.1:18897/mcp` is
   declared in `compose/edge/funnel.json` beside learn-mcp's. Apply the
   declaration as root (see "Public Funnel"):

   ```bash
   sudo bash /srv/lifekit-stack/scripts/funnel/install-funnel.sh
   bash /srv/lifekit-stack/scripts/funnel/install-funnel.sh --check   # :443/learn-mcp, :443/memory-mcp, "as declared"
   ```

**Add it to the apps (owner).**

- claude.ai: **not added yet.** The owner chose on 31 Dec to leave it for now.
  To add it later: Plugins → Add → Add custom connector, server URL
  `https://<host>.<tailnet>.ts.net/memory-mcp`, sign-in method API key, sent as
  `Authorization: Bearer`, with the value of `MEMORY_MCP_TOKEN` (master) from
  Secrets. The owner's copy of the token is in Secrets; there is no token file on
  lifekit-vps. Then permissions: `vault_search` and `vault_read` always allowed,
  `send_to_infinitary` ask every time until the owner trusts it.
- Infinitary: **added as `memory-vault`**, an MCP program entry in Infinitary's
  integrations. It runs `uvx --from mcp-proxy==0.15.4 mcp-proxy --transport
  streamablehttp http://127.0.0.1:18897/mcp` on demand, with the memory-mcp token
  from Secrets sent as its bearer (`API_ACCESS_TOKEN`). Its actions are
  `vault_search`, `vault_read`, `read_resource` and `send_to_infinitary`, each
  set to ask until the owner allows it. On 31 Dec one `vault_read` of `CORE.md`
  through the entry reached memory-mcp as a signed-in tools call, logged with
  the tool name only. Address entries cannot take this bearer: they sign in only
  through an OAuth challenge (a 401 with `WWW-Authenticate`), which memory-mcp
  does not send.
- Status on 31 Dec: one signed-in tools call (`vault_read`) from the Infinitary
  entry. No chat app has connected yet. The memory-mcp container is healthy, and
  one request without the bearer was refused with 401.
- ChatGPT stays read-only for now (custom MCP servers need Business or
  Enterprise/Edu). Adding it later is the same address and bearer, plus its
  outbound range in `MEMORY_MCP_ALLOW_CIDRS`.

**Verify.** Through the public path with no token: 401, or 403 from outside the
allowed ranges. From claude.ai: ask it to remember one fact; an Inbox note with
source `connector` appears in Infinitary and a memory task writes the page. The
access log (`docker logs memory-mcp-memory-mcp-1`) shows the tool name and no
note text. learn-mcp's client-address gap applies here as well: read
`client_address` in the first lines.

**Rotate, pause, retire** are learn-mcp's with the names changed: re-run the
token step, then give the new value to the `memory-vault` Infinitary entry again
(its copy is separate, so the old bearer gets 401s until it is given); take
`/memory-mcp` out of `compose/edge/funnel.json` and apply it, and
`docker compose -p memory-mcp down`; to retire, also empty `MEMORY_MCP_TOKEN`,
remove the `memory-vault` entry from Infinitary's integrations, and remove the
relay key and its authorized_keys line.

### Public Funnel

`compose/edge/funnel.json` is the whole public Funnel: each Funnel port, each
path on it and the loopback target behind it. Nothing else may be public. It
declares two paths, both on 443:

- 443 `/learn-mcp` → `http://127.0.0.1:18896/mcp`, the study coach's connector;
- 443 `/memory-mcp` → `http://127.0.0.1:18897/mcp`, the chat apps' connector.

A deployment with nothing public declares `{"funnel": {}}`.

**Apply** (root: tailscaled accepts a path handler from root only, so the
deploy account cannot):

```bash
sudo bash /srv/lifekit-stack/scripts/funnel/install-funnel.sh      # apply, then stamp the funnel component
bash /srv/lifekit-stack/scripts/funnel/install-funnel.sh --print   # what an apply would write; writes nothing
bash /srv/lifekit-stack/scripts/funnel/install-funnel.sh --check   # the live Funnel against the file
```

The apply reads the node's serve config. Each declared port gets exactly the
declared handlers with Funnel on, and Funnel goes off on every other port,
which stays served, tailnet-only. The result is written in one LocalAPI call
with `If-Match`, the call the `tailscale` CLI itself makes. No path is dropped,
Funnel is never off along the way, and every tailnet-only port is copied
through unchanged. A live config that already matches is not written. Before a
write the apply saves the previous config, root-only, under
`/var/lib/lifekit/funnel/`, and prints the undo:

```bash
sudo bash /srv/lifekit-stack/scripts/funnel/install-funnel.sh --restore /var/lib/lifekit/funnel/serve-config-<time>.json
```

**Never change a Funnel port by hand** with `tailscale serve` or
`tailscale funnel` (`--set-path`, `off`, a new target). Each call edits the
shared listener from its own flags: `tailscale serve` on a Funnel port turns
Funnel off for the whole port (serve means tailnet-only), and a sibling path
has been lost the same way. Both happened on this host when a path was added
by hand.

**What the deploy does.** `funnel` is a root host step
(`scripts/release-gauge/components.txt`): when the file changes on main, the
deploy lists `sudo bash /srv/lifekit-stack/scripts/funnel/install-funnel.sh`
under "needs host step" (see "Deploy ends needs host step"). Every deploy also
runs `--check` in its "public Funnel" step and compares the live Funnel with
the file exactly. Any of these is a difference:

- a declared path that is not served, or Funnel off on a declared port;
- a public path or port that the file does not name;
- another target behind a declared path.

The deploy then prints `✗ public Funnel: the live Funnel differs from
compose/edge/funnel.json …`, with one `tailscale funnel :<port><path> …` line
per difference above it. It adds the same `funnel` host step, so the deploy
ends in "needs host step" and the step reaches the inbox.

- **Add a path**: only with the owner's approval. Add it to the file in a PR,
  with its edge entrypoint (as learn-mcp's and memory-mcp's), and apply it
  after the merge.
- **Remove or pause a path**: remove it from the file in a PR and apply it
  after the merge. To take it off at once, apply an edited copy, which stamps
  nothing:
  `sudo FUNNEL_DECLARATION=<edited copy> bash /srv/lifekit-stack/scripts/funnel/install-funnel.sh`.
  Open the PR with the same edit right away: until it merges, the deploy
  reports the difference and lists the host step, and applying the file from
  main would publish the path again.
- **A difference the deploy reports** (a path dropped, Funnel off, something
  else public): apply the file. That restores exactly the declared set.

## Error tracker and its door

One error tracker for every kept project, and one door that turns each new or returning
problem into one Infinitary Inbox note (plan LIS-295, part tracker-door). People notice
nothing in the apps; the first mate gains a note per problem to triage.

**Parts.** Compose project `bugsink` (`compose/bugsink/`, deployed by
`scripts/deploy-project.sh bugsink` through `deploy-bugsink.yml`):

| Service | What it is | Memory limit |
| --- | --- | --- |
| `bugsink` | Bugsink 2.7.3 (pinned, multi-arch image), a Sentry-compatible tracker: Sentry's own SDKs send to it. SQLite on `/srv/bugsink`, no registration, no phone-home. | 448 MiB |
| `error-door` | The webhook receiver (`compose/bugsink/door/error_door.py`, standard library only): keeps, spools and sends the note, and reports the daily canary. | 64 MiB |

Together 512 MiB, the `bugsink` group of `docs/resource-budget.md` (0.5 GiB, taken from the
crew's share). Bugsink migrates its database on start, so `bugsink/bugsink` is in
`.github/dependabot-hold.txt`: an update is a person's merge.

**One Bugsink project per running service.** The project's name is the service's name in
lowercase words and hyphens, because the note's request id carries it. Server-side
SDKs send to `http://<key>@bugsink:8000/<id>` on `lifekit-shared`. A browser reporter sends
to the same project through the edge only: entrypoint `errors-ingest`,
`127.0.0.1:18898` (`compose/edge/traefik/errors.yml`), which passes `POST` and `OPTIONS` on
`/api/<id>/envelope/` and `/api/<id>/store/` and nothing else, published on the tailnet by
Tailscale Serve (step 5). No Funnel path carries it (`compose/edge/funnel.json` is unchanged).
Bugsink's own pages and API answer on `127.0.0.1:18899` and, as `bugsink:8000`, to every
container on `lifekit-shared` (the SDKs need that path); they are never on the edge or a Funnel
path. Each DSN is a credential kept
as a secret of the service that sends with it (`docs/secrets.md`); its key is the only thing
that authorizes an event.

**The door.** Bugsink's custom webhook (Alerting settings of each project, reasons NEW and
REGRESSED; its Test button sends TEST) posts to `http://error-door:8100/hook/<token>`. The token is a random path segment the door
makes at its first start and keeps in its spool (`door-spool/hook-token`); `add-project.sh` reads it
into each project's webhook URL, and the door refuses (403) any other caller, because every
container on `lifekit-shared` can reach the door. Bugsink's
outbound policy (`ALERTS_WEBHOOK_OUTBOUND_MODE=allowlist_only`, allow list `error-door`)
lets it reach that host and no other. The door:

- keeps the project, the issue number, the exception class as the title, the culprit
  (Bugsink's transaction name, `not recorded` when the SDK sets none), the reason, the event
  counts, first and last seen and the link, each cut to one line (any sender with a DSN sets
  the transaction, so a line break in it must not add lines to the note); it drops the issue's event value and Bugsink's
  own title, which both carry the value, since a value can hold a token or an account number;
- spools the note first, answers Bugsink `200` at once, and a sender thread hands it to
  kit-relay's `errors` sender as `err-<project>-<issue>-<reason>` (reason `new`, `regressed` or
  `test`). `<issue>` is the issue's UUID, so a project recreated under the same name (the answer
  to an exposed DSN) never repeats an id the Inbox has recorded; a regression adds the event
  count, `err-<project>-<uuid>-regressed-<count>`, so a second return is its own note. A TEST
  message carries the day, `err-<project>-<YYYYMMDD>-test`;
- on exit 75 (rate limit of 30 an hour, Infinitary closed, Inbox off) keeps the note and
  asks again every minute, and after a restart; on 64 or 65 (refused for good) it drops the
  note and logs why; past 500 waiting notes the oldest goes, loudly (`docker logs`);
- sends nothing twice: the Inbox records a request id once, so a repeated webhook, a resend
  after a crash or a second NEW for the same issue is a replay (`"outcome":"replay"`).
  Bugsink itself alerts once per new issue and once per regression, so a problem that keeps
  happening makes one note until someone resolves it and it returns (REGRESSED).

An UNMUTED alert is answered `ignored`. A resolved issue that returns is the REGRESSED note;
marking an issue resolved is the fix task's last step.

**Watching the door.** Plain code, no model. Once a day (06:00 UTC, `ERRORS_CANARY_HOUR`)
the door reports a `DailyCanary` exception to the Bugsink project `canary` with one new
fingerprint a day, which is a NEW issue, a webhook, and the note
`err-canary-<uuid>-new`, which says "the daily check of the error door; nothing needs fixing"
(every note of the project `canary` carries that line). That one
note a day proves the whole path. The critical Grafana alert `error-door-silent` (group
`error-tracker`) fires when `error_door_last_note_sent_timestamp_seconds`, which the door
keeps from the relay's last accepted note (its first start counts until one has gone out), is
older than 26 hours, or absent while Prometheus scrapes the door. A project not yet brought up
has no scrape target (`deploy-project.sh` writes it only when the project is up), so nothing
pages before setup ends. Its description lists where to look; the spool is
`/srv/bugsink/door-spool/pending`.

**Operator steps** (once, after the merge; the deploy cannot do them: no sudo, and a key goes
into the admin account's `authorized_keys`). The first `deploy-bugsink` run after the merge goes
red, because the project's env file is not rendered yet. Once step 2's render is done, the deploy
warns and skips until step 1's relay key is installed, and then brings the project up.

1. The relay with its new `errors` sender, then the door's relay key, the data directory and the
   spool (root, re-runnable; `--check` is the deploy's readiness test):

   ```bash
   sudo bash /srv/lifekit-stack/scripts/kit-relay/install-kit-relay.sh
   sudo ADMIN_USER=<admin account> bash /srv/lifekit-stack/scripts/errors-relay/install-errors-relay.sh
   ```

   It creates `/srv/bugsink` (owner uid 14237, Bugsink's user) with `door-spool` inside (uid
   1000, the door's), mints the key under `/srv/lifekit-secrets/errors-relay`, pins the host key and
   appends `restrict,command="/usr/local/libexec/kit-relay errors",from="172.16.0.0/12" <key>` to the admin account's
   `authorized_keys`.
2. The two secrets, `BUGSINK_SECRET_KEY` and `BUGSINK_CREATE_SUPERUSER` (`<email>:<password>`,
   the first and only account), ship in the pull request that adds the project: the crew
   generated them in Infinitary Secrets and published them with `set-secret.sh --publish master
   --add`. After the merge, render the master file on the box (`docs/secrets-runbook.md` move 2),
   then run the deploy: `gh workflow run deploy-bugsink.yml`.
3. One project per service, `canary` first. `scripts/errors/add-project.sh <name>` creates the
   Bugsink project and its alert webhook (it finds them again on a re-run) and prints the DSN as
   its only output, so it never runs on a terminal. The crew keeps the DSN with one
   `infinitary-secrets-axi bring` whose source runs it on the box (`"run":["bash",
   "/srv/lifekit-stack/scripts/errors/add-project.sh","canary"]`, `"reads":"value"`, `"trim":"newline"`),
   then writes it to the master file with a `--publish master --add ERRORS_CANARY_DSN` run in a
   pull request that also adds `ERRORS_CANARY_DSN bugsink` to `scripts/secrets/env-files.txt` (the
   key cannot exist before the tracker runs, so that change comes after the deploy). Once it is
   merged and rendered, the door reports the daily canary from its next start (the next deploy).
   Every other service's DSN is a secret of that service's own project.
4. Check it from the box: the canary's note arrives within a day, or force one now by
   removing the marker and restarting the door:
   `docker exec bugsink-error-door-1 rm -f /spool/canary-last; docker restart bugsink-error-door-1`
   (at or after 06:00 UTC), then
   `docker exec bugsink-error-door-1 python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8100/metrics').read().decode())"`
   shows `error_door_last_note_sent_timestamp_seconds` move and the Inbox holds `err-canary-<uuid>-new`.
5. Browsers on the tailnet (needed once a browser reporter exists, part browser-reporter): root,
   once. The ingest paths are published on the tailnet port 18898, never as a Funnel path:

   ```bash
   sudo tailscale serve --bg --https=18898 http://127.0.0.1:18898
   tailscale serve status   # 18898 -> :18898, tailnet only
   ```

6. Retire the finance-sentry sender's key, since finance-sentry dropped problem reports
   (admin account; the sender's section is gone from this runbook):

   ```bash
   sed -i '/kit-relay finance-sentry/d' ~/.ssh/authorized_keys
   sudo rm -r /srv/lifekit-secrets/fs-relay
   ```

**This stack's own services report here too** (plan LIS-295, part stack-report). learn-mcp,
memory-mcp, container-exporter (Python, `compose/errors-report/errors_report.py`) and
notify-relay (Node, `report.js`) each send to their own Bugsink project, named for the service,
with the release set to the deployed commit: `LIFEKIT_RELEASE`, which `deploy.sh` sets to the
newest commit that touched the platform's build inputs and `deploy-project.sh` to the commit it
deploys. An event keeps the exception's type, its stack and the log message's template; it drops
the exception's message, local variables, request, user and breadcrumbs, so a note body or a
learning row never leaves (the tests read the bytes that would). Only code defects reach the
tracker: a Telegram send that fails or a Docker daemon that cannot be read is logged and alerted
as before. To switch one on, per service, once the tracker runs (step 3 above):

1. `scripts/errors/add-project.sh <service>` (service name: `learn-mcp`, `memory-mcp`,
   `container-exporter`, `notify-relay`) prints the DSN; keep it as the service's secret
   `LEARN_MCP_ERRORS_DSN`, `MEMORY_MCP_ERRORS_DSN`, `CONTAINER_EXPORTER_ERRORS_DSN` or
   `NOTIFY_RELAY_ERRORS_DSN`, routed to the project's env file in `scripts/secrets/env-files.txt`.
2. After the next deploy of that service, report the deliberate test exception from inside its
   container; it shows as one tracker issue (a repeat joins it):

   ```bash
   docker exec learn-mcp-learn-mcp-1 python -c "import errors_report as e; e.selftest('learn-mcp')"
   docker exec memory-mcp-memory-mcp-1 python -c "import errors_report as e; e.selftest('memory-mcp')"
   docker exec compose-container-exporter-1 python -c "import errors_report as e; e.selftest('container-exporter')"
   docker exec compose-notify-relay-1 node server.js --selftest
   ```

   (Container names are the compose project's; `docker ps` lists them.) The issue's note reaches
   the Inbox as `err-<service>-<uuid>-new`; mark the issue resolved afterwards.

**Failures.** The alert's description names them. A 403 in a project's alert log: the door's hook
token changed (its spool file was lost), so the stored webhook URL is stale; re-run
`add-project.sh <name>` for each project with its output discarded, which stores the current
token. An issue created but no note: Bugsink's
Alerting settings page for the project shows the webhook's last failure and status
(`error-door` down, or a hostname other than `error-door`); `docker logs bugsink-error-door-1`
shows a note the relay refused. A note stuck in `door-spool/pending` with exit 75 waits for
Infinitary; exit 78 (`unknown sender`) means the installed kit-relay is older than the
`errors` sender. `Permission denied (publickey)` means step 1's line is missing.

**Rollback.** `docker compose -p bugsink --env-file /srv/lifekit-secrets/env/bugsink.env -f
/srv/lifekit-stack/compose/bugsink/docker-compose.yml down` stops both services and keeps
`/srv/bugsink`; delete the `errors` line from the admin account's `authorized_keys` and
`sudo rm -r /srv/lifekit-secrets/errors-relay` to remove the key; `sudo tailscale serve
--https=18898 off` unpublishes the ingest paths. Nothing else depends on the project; a
service whose DSN points at it keeps running, since the SDKs drop events they cannot send.

## Service levels

Plan LIHG-88, part S6: every API job keeps 99.5% of its requests without a 5xx and 95% within
0.5 s, each over 30 days. People notice nothing in the apps; the crew gains an Inbox note when
an API starts burning its error budget too fast.

- **Input.** ASP.NET Core's `http_server_request_duration_seconds` histogram. `finance-sentry-api`
  and `basket` keep its `_bucket` and `_count` series at scrape (`prometheus.yml`, census rows in
  `docs/metrics-census.md`): 432 series today (384 and 48, counted on the targets' `/metrics`),
  under the 1,000 that would make the method label go first. A later API job names the same two
  series in its `metric_relabel_configs` and gets a census row; the platform contract's
  `request-duration` item warns while a service with an API serves none.
- **Recording rules** (`prometheus/rules-service-levels.yml`, unit tests in
  `prometheus/tests/`): per job, `lifekit:api_requests:rate<w>` (requests per second),
  `lifekit:api_5xx_ratio:rate<w>` and `lifekit:api_within_500ms_ratio:rate<w>` for `<w>` of `5m`,
  `30m`, `1h`, `6h` and `30d`. Health routes and `/metrics` are not counted. The 30-day requests
  per second divides by 30 days, so it understates until the series is that old; the ratios do not.
- **Alerts** (Grafana group `service-levels`): the availability budget is 0.5% of requests and
  the latency budget 5%. The fast pair fires when both the 1h and the 5m window burn 14.4 times
  the budget (7.2% 5xx; 72% over 0.5 s), the slow pair when both the 6h and the 30m window burn
  6 times it (3%; 30%), and only with at least 20 requests in the long window. Each is labelled
  `inbox: errors`: `policies.yml.tmpl` routes it to the `errors-door` contact point, which posts
  to error-door's `/grafana/<token>` path over `errors-hook` (an internal network of Grafana and
  error-door alone; `deploy.sh` and `deploy-project.sh bugsink` create it), and the door makes one Inbox note
  `err-<job>-slo-<alert>-<minute it began firing>` (source `errors`). Nothing reaches Telegram; a
  repeat of one firing is a replay. The Alert remedies rows send the note to the `fix-a-defect`
  skill.
- **The token.** `scripts/deploy.sh` reads the door's hook token from its spool and renders it
  into `contact-points.yml` (gitignored). While the bugsink project is not up the token is
  `pending`, the door answers 403 and `grafana-notification-delivery-failing` reports it: run
  `scripts/deploy.sh` once the project is up.
- **Box dashboard.** The row "API service levels" shows requests per second, the 5xx share and
  p95 per job.
- **Rollback.** Revert the change and redeploy: the rules, alerts and contact point go, the
  scrape keeps only what it kept before.

## Ledger persona from finance-sentry

finance-sentry's `agent/ledger/` is the source of truth for the finance agent's
persona (its README, "Composition model"): the OpenClaw persona is
`persona.core.md` + `adapters/openclaw.md`. `scripts/ledger-persona/ledger-persona.py`
fetches those two files at the commit in `scripts/ledger-persona/PIN` (read-only,
through `gh api` on the contents API with gh's existing login; no secret is
added), joins them with a `---` rule, and writes the result to the finance
agent's workspace `AGENTS.md`. Bump the pin by a PR that edits `PIN`.

Ledger runs the thesis review loop: finance-sentry emits `ThesisReviewDue` and
`CandidateReviewDue` companion events, and the pulse (`scripts/finance-pulse.md`, step 1)
hands them to the persona's review loop. Under the pinned rulebook thesis writes are
the owner's: Ledger reads theses and proposes a revision through P2 (the owner confirms
there). The pulse prompt's step 1 does not match this yet: it still tells Ledger to
`save_thesis` a review-loop revision itself. Ledger never promotes a candidate itself:
promotion is the owner's, filed as a proposal through P2. A thesis revision that
comes from a coverage memo or news (step 7) is proposed through P2 the same way; Ledger
does not ask the owner in a chat message to confirm either. Only candidates and the
watchlist are Ledger's own writes, with no confirm step. Step 7 reads
`list_coverage` and new memos once a day, on the first run (the 09:20 run, whose gate
wake reason holds `coverage memos:`, as the Sunday one holds `weekly digest:` for the
digest), and stays silent when nothing changed.

Every deploy runs `install` and then `check` as `lifekit` (no sudo; a step near
the end of `scripts/deploy-openclaw.sh`), so a merged `PIN` bump reaches the live persona
without a manual step. Before that, the pull request's `data-flow` job composes the
persona at the new `PIN` and fails it when it names a vault write Ledger's contract
does not declare ([Actor data contracts](#actor-data-contracts), "Persona writes").
`install` is idempotent: when `AGENTS.md` already equals the composed persona it
reports `unchanged` and writes nothing. A failed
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
$S install   # write AGENTS.md (a replaced live edit is kept in ~/.local/state/lifekit/ledger-persona)
```

The workspace defaults to `/srv/openclaw/config/agents/finance/workspace`;
override with `--workspace DIR` or `LEDGER_WORKSPACE`. `install` refuses a
persona over OpenClaw's `bootstrapMaxChars` (20,000 characters), because the
agent would load it truncated; `--allow-oversize` overrides. The pin must be
at or past finance-sentry's trim under that limit (#968; the composition is about
19,800 characters at the 2026-11-17 pin, it was about 23,300 before the trim). Only `AGENTS.md` is
written: `MEMORY.md` and `USER.md` come from the vault by their own deploy
step (see [Workspace memory and profile files](#workspace-memory-and-profile-files)),
and the other workspace files stay host state. `install`
changes a file the agent reads on its next session and restarts nothing.

finance-sentry's framework primer (served by its MCP server) is Ledger's only
big-picture source, so `check` also fails when a retired copy is back in the
workspace: a `RETIRED_PATHS` entry (`skills/project-context`,
`repos/finance-sentry`) exists, or a line of `MEMORY.md` or `SOUL.md`
matches a `STALE_MARKERS` pattern (the old stack, Plaid, DevClaw, the wiki
tools, the old repo location, the Kit relay). Each hit prints as a `stale:`
line before the `AGENTS.md` diff. `SOUL.md` holds Ledger's own text and
`MEMORY.md` is a vault pointer that carries no facts, so both are scanned for
known markers, never compared with canonical text: only a reintroduced copy
alerts. `USER.md` is not scanned: it is the vault's profile page, which the
deploy writes. A new retired copy is a new entry in either list.

A deploy overwrites a live edit of `AGENTS.md`, so fold any live-only change
worth keeping into finance-sentry before merging. To preview what a deploy will
write, run `check` and read the diff. The edit is not lost: `install` keeps the
replaced file as `AGENTS.md.<UTC stamp>` in the deploy account's
`~/.local/state/lifekit/ledger-persona/` (`--keep-dir` overrides it) and prints
its path in the deploy log. It keeps nothing in the workspace, which sits in the
gateway's state folder (see "Keep no hand-made copies"). A pin bump keeps
nothing either: `install` records what it wrote in `installed.sha256` there, and
a live file that matches is the old composition, which finance-sentry rebuilds
at the old pin. To roll back, compose at the old pin (`install --pin <sha>`) or
copy a kept edit back over `AGENTS.md`; delete a kept edit once it is folded in.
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

**Kit's rule reaches the live Kit workspace by hand**: it is one of the hard
rules in Kit's `AGENTS.md`, installed per
[Persona layer check](#persona-layer-check). No restart; Kit reads it on its next
session.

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
  matches `WORKSPACE_ALLOW` in the script: the OpenClaw bootstrap files (a copy
  of one, such as `AGENTS.md.bak` or `AGENTS.md.pre-persona-install`, is a hit;
  see "Keep no hand-made copies"), OpenClaw's own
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
  notification policy mutes off the owner's phone, so it shows in Grafana. A run that cannot finish leaves the file untouched, so *host
  systemd unit is down or failed* and then *textfile metrics are stale* report
  it instead.

By hand, on the box as the admin account (read-only):

```bash
bash /srv/lifekit-stack/scripts/ledger-drift/lifekit-ledger-drift.sh; echo "exit=$?"
```

When it alerts: read the file. Anything still true goes into finance-sentry as
a proposal for Ledger to act on (Ledger proposes a thesis revision for the owner to confirm; only candidates and the watchlist are Ledger's own writes); then retire the file by hand (the check never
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
| `subscription` (the default) | the Claude Code runtime (`claude-cli`): OpenClaw launches `claude`, the image's token wrapper around the unmodified binary | the shared Claude account quota | Claude Code's own credential: the one-year setup token `CLAUDE_OAUTH_TOKEN`, which the wrapper puts in `CLAUDE_CODE_OAUTH_TOKEN` for the Claude Code process only (`docs/secrets-runbook.md` "Claude service token"; with the token unresolved Claude Code is signed out, the gateway's stored login having been signed out on 2026-12-20); `auth.order.anthropic` is empty |

The box runs in `subscription` mode and holds no Console key: the last one answered
401 from 2026-11-14 and was removed from the gateway file, together with every
agent's `anthropic:api-key` profile. `api` mode therefore needs a new key first
("Putting a key in place", below); `auth-mode.sh api` then adds the profiles.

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
`agent:<id>:proof-auth-check-<time>` each run, a proof session: nothing delivered, deleted after the turn so it
leaves no chat in the agent's list; a failed delete is only said, and the switch stands on the turn) and requires it to be answered by
the new mode's provider (`anthropic` for `api`, `claude-cli` for
`subscription`). The check turns run with `--thinking low`: `off` is rejected by
some models on the direct runtime (`claude-opus-5-5`), and `low` is accepted by
every model in both modes. If the patch, the restart or a turn fails, the previous values
are patched back and the command exits 1. The rollback sets every key the switch
changed back to its exact old value and **deletes** (null) any key or whole
profile that did not exist before (for `api`, the `anthropic:api-key` profile),
so it validates against the schema; a rollback that still fails prints
`ROLLBACK FAILED`, and exits 3 instead of 1 when the gateway is no longer
healthy and started by then. A switch that would change keys refuses with exit 3, config
untouched, unless the gateway is healthy (or running with no healthcheck) and its
`/startupz` says `started` first; after a restart it waits for both again
before the turns (a healthy gateway may still be starting, and a patch, reload
or turn sent then fails). Switching to the mode already active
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
be healthy and started (`/startupz`) and runs `secrets reload`. Then re-run `auth-mode.sh api`, which finds
the profiles in place and goes on to the mode switch and the per-agent turns.
Expect the assistants to be down for the length of that one-shot.

**Putting a key in place (captain).** Create a Console key, then have the crew ask for it
(`infinitary-secrets-axi ask`, or `ask --replace`) as `ANTHROPIC_API_KEY`: a card with a masked field. The crew then
publishes it to the gateway file (`--publish gateway --add` for a new name)
and opens the PR; merge it once CI is green ([`docs/secrets-runbook.md` "Replacing a value"](./secrets-runbook.md#replacing-a-value)). The OpenClaw
deploy after the merge runs `openclaw secrets reload`; then check it:

```bash
bash auth-mode.sh probe     # one JSON line: ok | rejected | exhausted | limited | unknown | no-key
```

`probe` resolves the SecretRef inside the gateway and sends a 1-token request
to the Messages API (`openclaw models status --probe` refuses to run while the
gateway is up); it prints the verdict only, never the key. `rejected` is an
invalid or revoked key, `exhausted` a key with no credit left, and `no-key` the
state with no key in the file.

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
  tokens (Sonnet 5.x 2/10, older Sonnet 3/15, Opus 5.x 4/20, older Opus 5/25, Haiku 4.x 1/5; cache write 1.25x, cache read
  0.1x of the input price). A model with no row is priced at the dearest tier
  and counts in `unpriced_tokens` of `spend_guard.py report --json`: add a row
  when that is above 0. The figure is an estimate (list prices, 5-minute cache assumed),
  not an invoice.
- **The credit** lives in `scripts/openclaw-auth/credit.json`: `credit_usd`,
  `since` (UTC) and `fallback_percent` (95). **A later top-up is a one-line
  edit**: add the amount to `credit_usd` and leave `since`; for a fresh credit
  period set both. Merge it like any change; the guard reads the deployed
  checkout.
- **Metrics** (`openclaw_api_spend.prom`): `openclaw_api_credit_used_percent`
  (not in `subscription` mode), `openclaw_api_key_probe_ok` (api mode only) and
  `openclaw_api_fallback_active{reason}`. In `subscription` mode nothing draws the
  credit, so the guard writes no credit gauge and the three credit alerts resolve;
  the ledger keeps counting, and `auth-mode.sh status` and `spend_guard.py report`
  still show the estimate. The gauge returns on the first pass that reads `api` or
  `mixed`. Each pass that reads the mode keeps it in `last-mode.json` in the state
  dir, and a pass that cannot read it follows that file (no file: it writes the
  gauge), so one failed read neither raises nor clears a credit alert.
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
  once, all three quiet in `subscription` mode; and `openclaw-api-fallback-engaged`
  (critical), which names the reason. A flip the guard makes itself drops the credit
  gauge in the same pass, so the fallback alert replaces the band alert.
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
  and only for `youtube.com`, `googlevideo.com`, `ytimg.com`,
  `instagram.com`, `cdninstagram.com` and `fbcdn.net` (the last three served video
  evaluation's fetches, retired in lifekit-stack#1086), or a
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
in "Kit's relay to Infinitary", First key step 4 (`agents.entries.<id>.skills`, a config patch
replaces arrays). An agent whose exec asks the owner (Kit, Ledger, career) also holds the `transcript.py` grant
in `scripts/agents/manifest.yaml`, or each chat use waits for the owner's approval; `test_skill_commands.py`
fails on an agent the skill's row names without it. Bump yt-dlp by editing the `fetch` entry's `url` and `sha256` in the
manifest row (the sum is the release's `SHA2-256SUMS` line for `yt-dlp`) and merging it;
YouTube changes break old yt-dlp, so bump first when fetches start failing with
anything but the PC-off line.

**Verify** from inside the gateway (the tunnel must be up):

```bash
G=openclaw-openclaw-gateway-1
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
- `/srv/openclaw/secret-key/` — a legacy encrypted-sidecar recovery key; it does not protect current SQLite rows, but OpenClaw's guide says to keep all three folders, so keep backing it up
- `/srv/openclaw/workspace/` — workspace skills (recoverable from this repo, but having a local copy is faster)
- `/srv/openclaw/backups/identity/` — nightly dumps of the identity provider's database (users, sign-in settings, OIDC clients and signing keys; [Identity provider (Logto)](#identity-provider-logto) has the restore)

On the maintainer's box several stores also go off-box nightly, encrypted;
[Off-box backup (R2)](#off-box-backup-r2) lists which. Snapshot the rest via your
provider's backups or rsync to another box.

### Memory-vault sync

`memory-sync.timer` runs `memory-sync.service` as `lifekit` every 15 minutes,
and the service runs the vault's own tick, `/srv/memory/bin/sync.sh`, the same
script every live clone of the vault runs. The vault owns its behaviour and its
tests (`bin/selftest.sh`), so the tick changes with a vault merge and the next
rebase, not with a deploy here. The unit sets what is this box's: the commit
identity (`Kit (lifekit-vps)`), the host label in the commit message
(`MEMORY_SYNC_HOST=lifekit-vps`) and `HOME` (`MEMORY_SYNC_HOME=/home/lifekit`).

Each tick commits the vault's changes (`auto: lifekit-vps sync <time>`),
fetches, rebases onto `origin/main` and pushes `HEAD:main`. It never stashes
and never picks a side: a rebase conflict aborts the rebase, fails the run and
leaves both versions where they were. `log.md` files merge by union through
the vault's `.gitattributes`. The service skips (not fails) while
`/srv/memory` has no `.git`, so a fresh box does not page before the vault is
copied in. Each tick also:

- re-sets `core.hooksPath=bin/hooks`, so every other commit in that clone
  (agents, `bin/log.sh`) goes through the hook;
- stages every change and lints it with `bin/lint.sh --changed` the way the
  commit hook does, so a page's `updatedAt` is judged on the day of the commit,
  not the day of the edit. It commits every file that passes and leaves the red
  ones on disk uncommitted, named in `/srv/memory/.lint-failed`. The marker goes
  away on the first tick with no red file. The tick commits with `--no-verify`
  because it has just run the same check on exactly what it stages;
- rebases in a temporary worktree when red edits to tracked files are on disk,
  then moves the branch with `git checkout`, which keeps them. If the remote
  changed one of those same files the checkout refuses and the run fails.

While a `/srv/memory/.model-pass` lock file is under an hour old, the
tick does nothing. Nothing writes one since the model pass was retired
([Vault writer (host timers)](#vault-writer-host-timers)); the vault's own
sync keeps the check.

**When it fails** (the *host systemd unit is down or failed* alert names
`memory-sync`, or the deploy's report-only line is red):

```bash
cat /srv/memory/.sync-failed       # line 1: time, step=<lock|hooks|commit|lint|fetch|rebase|checkout|push>, exit code; then git's last 5 stderr lines
cat /srv/memory/.lint-failed       # red files left uncommitted, if any
journalctl -u memory-sync.service -n 50
```

- `step=rebase`: a real conflict with the other clone; the last line of
  `.sync-failed` names the conflicted pages. Resolve it by hand as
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
- No `.sync-failed` but the unit failed with exit 127: the clone has no
  `bin/sync.sh` (the journal says so). Bring the clone back to the vault's
  `main`, which ships it.

The next successful tick removes `.sync-failed`; `sudo systemctl reset-failed
memory-sync.service` clears the unit state once the cause is gone. A red file
in `.lint-failed` is not a failure: the rest of the vault keeps syncing.

**Operator step (live install):** the installer writes `/etc/systemd/system`,
so a merge does not install it (the deploy only reports drift). It also
removes `/usr/local/bin/memory-sync.sh`, the copy of the tick the service ran
before it moved into the vault. Run on the box, as the admin account:

```bash
sudo bash /srv/lifekit-stack/scripts/sync/install-memory-sync.sh
sudo systemctl start memory-sync.service && systemctl show memory-sync.service -p Result
```

### Retired openclaw-config mirror

The `lifekit-hq/openclaw-config` mirror, a 15-minute copy of `openclaw.json` and the
agents' top-level workspace files, is retired. The off-box backup's `openclaw-state`
set carries both, and `verify` checks that the state holds `openclaw.json` and agent
workspace files. The repo's git history stays readable after it is archived.

**Operator step (live box, as the admin account, after this merges):** the repo no longer
installs the timer, so remove it from the box:

```bash
sudo systemctl disable --now openclaw-config-sync.timer
sudo rm -f /etc/systemd/system/openclaw-config-sync.service /etc/systemd/system/openclaw-config-sync.timer /usr/local/bin/openclaw-config-sync.sh
sudo systemctl daemon-reload
```

The `/srv/openclaw-config` clone is left in place; removing it is the captain's call.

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
  `~/.claude/hooks/session-context.sh`, which prints the parked state of the
  project a session opens in, and `~/.claude/hooks/vault-core.sh`, which
  injects `~/memory/CORE.md`. Both are silent where there is no vault. The
  vault's own `bin/session-context.sh` is no longer wired; an entry an earlier
  install wrote for it is removed. It is a merge: other keys and other hooks
  stay as they are.
- `hooks/session-context.sh`, `hooks/vault-core.sh` and `CLAUDE.md`, the vault
  pointer, come from `defaults/claude-home/`. The `CLAUDE.md` it replaces the
  first time is kept once as `CLAUDE.md.pre-vault-pointer`. A deploy rewrites
  hand edits to any of them.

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
as `lifekit` (it owns the state, reads its env file `env/offbox-backup.env`
and is in the docker group).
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
| `nutrition-claw.tar.zst.age` | `/var/lib/lifekit/state/nutrition-claw/` (Kit's meal log from before food moved to wger) | tar + zstd of the whole directory |
| `life-state.tar.zst.age` | `/var/lib/lifekit/state/life-state/` (Kit's daily state) | tar + zstd of the whole directory |
| `openclaw-secret-key.tar.age` | `/srv/openclaw/secret-key/` | tar piped into `age`: the key never touches disk in plaintext |
| `openclaw-sqlite.tar.zst.age` | the state's `*.sqlite` databases | copied with SQLite's backup API (consistent while the gateway writes) into the unit's private `/tmp`, removed after |
| `openclaw-state.tar.zst.age` | `/srv/openclaw/config/` | tar + zstd, minus the exclusions below |
| `MANIFEST.json` | | written last: names, sizes and sha256 of the ciphertexts, the recipients, skipped stores. A set without it is incomplete and is deleted by the next run |

The state archive leaves out what is regenerated or reinstalled:
browser caches and model downloads, `tools/` (agent toolchains), `npm/` (codex's npm project; the
state-dir plugins in `extensions/` come back without their `node_modules`, and
the deploy reinstalls them, "Official plugins in the state dir"),
`cache/`, `tmp/`, `logs/`, `node_modules`, .NET build output, the archives of
sessions already migrated into SQLite, codex `logs_*` databases, and
`*.pre-startup-migration-*.bak` copies (the only `.bak` files it leaves out). The full list is `STATE_EXCLUDES` in the script.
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

**Switching it on.** Until `env/offbox-backup.env` has the four R2 values, both timers run,
log one `not configured (missing ...)` line and exit 0: nothing is uploaded,
nothing alerts. The values and `OFFBOX_BACKUP_AGE_IDENTITY` are in the master
file already (firstmate copied them sops-to-sops and minted the identity
straight into it); on the live box, once:

1. Render: move 2 of `docs/secrets-runbook.md`, "The four moves". No redeploy:
   the timers read `env/offbox-backup.env` on each run.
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
and their files counted against the manifest, a tar listing of the state with `openclaw.json` and agent workspace files in it, `PRAGMA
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

  The tars leave out `node_modules`, so a `state-plugins.txt` plugin with
  runtime dependencies (Lobster today) comes back with an error status
  ("required dependencies are missing"); the deploy below reinstalls each one.

  The restored state can carry the SQLite Gateway owner lease of the gateway
  that was running when the set was taken. Before the gateway starts on it,
  inspect it, then run `--confirm` with the returned `confirmation` only if it
  reports `present: true`, as "Restore after a migrating bump" does (`oc` is
  defined under "The one-rollback rule", above that section):

  ```bash
  oc run --rm --no-deps -T --entrypoint openclaw openclaw-gateway gateway recover-lock --json
  oc run --rm --no-deps -T --entrypoint openclaw openclaw-gateway \
    gateway recover-lock --confirm "<confirmation>"
  ```

  Then start the gateway with `bash scripts/deploy-openclaw.sh`.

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

## Alert remedies

What an agent working an alert may do about each
provisioned rule without asking, and when it reports up. Every row may always
run read-only diagnosis — the rule's own description commands, `docker
logs/inspect/stats`, `journalctl`, `systemctl status` — at no cost.

**Production test for containers.** A container is production only if its
compose project label is one of `compose openclaw identity edge reminder-bot finance-sentry
dashboard backstage basket wger learn-mcp memory-mcp bugsink` (the projects in
`scripts/lib/deployed-projects.json`) **and** its `com.docker.compose.oneoff`
label is `False`, which `docker compose up` sets on the service containers it
creates:

```bash
docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.oneoff"}} {{.Name}}' <container>
```

Everything else is scratch: a throwaway stack from a worker, a `docker compose
run` one-off (`True`), or a `docker run` of a service's image (`<no value>`).
Compose stamps the project and service labels on every image it builds, so a
`docker run` of the gateway image carries `project=openclaw` and only the
oneoff label tells it apart. The paging container rules select by the same
test (`declared_service_selector` in `scripts/lib/deployed_projects.py`), so
they page for production containers only, and the nightly prune removes a
scratch container a day after it exits ("Scheduled Docker image and
build-cache prune").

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
| `container-exited-abnormally` (critical) | `docker logs --tail 100 <c>` into the report. Fires for production containers only (the test above) | `docker start <c>` | R3 at once |
| `container-stopped-or-vanished` (critical) | Compare `git log --since=24h` of the owning repo: a container retired or renamed by a merge is log-only (the rule clears itself in about 30 min) | Bringing a production service back | Not explained by a merge: R3 |
| `container-restarting` (critical) | `docker logs --tail 50 <c>`. Fires for production containers only | Any intervention on a production container | Looping 15 min: R4 |
| `container-restarting-slow` (critical) | As `container-restarting` | As `container-restarting` | R3 |
| `container-unhealthy` (critical) | `docker inspect --format '{{json .State.Health}}' <c>`. Fires for production containers only | Production restart | Unhealthy 15 min: R3, and R4 if it is down |
| `docker-exporter-scrape-errors` (critical) | `docker logs compose-container-exporter-1 --tail 50`; treat the container rules above and `container-oom-killed` / `container-near-memory-cap` as blind until it clears | Recreating the exporter outside a deploy | R1 |
| `container-oom-killed` (critical) | `docker inspect -f '{{.State.OOMKilled}} {{.State.ExitCode}}' <c>` and `docker logs --tail 100 <c>`, then ISSUE raising `mem_limit` (the deploy recreates it). Fires for production containers only; a crew container's OOM kill shows in the host memory rules | Live `docker update --memory` | R3 at once |
| `root-filesystem-low-space` (warning) | `df -h /`, `docker system df`; delete backed-up leftovers (the prune policy and "Rollback images" above); have workers clear their worktree build output. Verify free space is back above 10% | Any prune outside the installed timers | Free space under 10%, or no improvement in 24 h |
| `tmp-filesystem-nearly-full` (warning) | As `root-filesystem-low-space`; verify `df -h /tmp` ("Moving /tmp off RAM") | Root-owned leftovers | As `root-filesystem-low-space` |
| `host-ram-nearly-exhausted` (critical) | `ps -eo pid,ppid,rss,etime,cmd --sort=-rss \| head -20`; `kill -TERM` a runaway host `ng test` and its headless-chrome children; pause new worker launches; have .NET workers use `-m:1`. Verify available RAM is above 10% within 15 min | Stopping anything else (a compose container, a daemon, a session) | R1 at 15 min: R4 (the box is at risk) |
| `host-swap-and-ram-pressure` (warning) | As `host-ram-nearly-exhausted` | As `host-ram-nearly-exhausted` | R1 |
| `textfile-collector-stale` (warning) | `journalctl -u <writer> -n 30`. Quota telemetry returning 429 is not exhaustion: log-only. Once the cause is fixed, start the writer unit once and verify the file's mtime advances | Unit file edits | Stale over 2 h for a non-quota file, or R2 |
| `textfile-collector-scrape-error` (warning) | `docker logs compose-node-exporter-1 --tail 50`; a malformed repo gauge: ISSUE | | Still firing after 1 h |
| `host-unit-down-or-failed` (warning) | `systemctl status <u>`, `journalctl -u <u> -n 50`. A failed one-shot unit may be reset (`reset-failed`) and started once after its cause is fixed; the `lifekit-docker-prune` red from an unlabelled `:prev` image is by design ("Rollback images"); repo bugs: ISSUE. Verify the unit is active | Runner units, docker, containerd, tailscaled and the prune units | Backup or verify unit red 2 nights; any unit red 24 h |
| `host-timer-failed` (critical) | "Host unit gauge": `systemctl status <u>.timer <u>.service`, `journalctl -u <u>.service -n 50`. Once the cause is fixed (a sign-in refreshed, a service it calls back up), `sudo systemctl start <u>.service` once; verify the run exits 0 and the alert resolves within 15 min. Repo bugs: ISSUE | Unit file edits, re-installing the timer, a sign-in | First firing: the job has stopped doing its work |
| `claude-quota-behind-pace` (warning) | Log-only: low usage is not a reason to change work | | Never |
| `claude-quota-nearly-exhausted` (critical) | Log-only; pausing and resuming at the reset belongs to the fleet owner | | One report per weekly window, keyed by the reset date |
| `claude-quota-runway-short` (warning) | Log-only: burning the quota down before the reset is intended | | Never |
| `host-memory-pressure` (warning) | As `host-ram-nearly-exhausted` at lower urgency; the annotation's top-3 groups say where to look | As `host-ram-nearly-exhausted` | Firing 60 min, or a group over its `docs/resource-budget.md` line on 3 days in 7 |
| `container-near-memory-cap` (warning) | `docker stats --no-stream <c>`; ISSUE: a PR raising `mem_limit` | Live limit change | R2, or it reaches `container-oom-killed` |
| `host-swap-high` (warning) | Log-only unless `host-ram-nearly-exhausted` or `host-memory-pressure` also fires (a full swap with free RAM is steady state) | | As `host-memory-pressure` |
| `notify-relay-cannot-deliver` (critical) | `docker logs compose-notify-relay-1 --tail 100` | Repairing the Telegram bot setup | At once: R4 (the owner's incident path is down) |
| `openclaw-run-failed` (critical) | `docker exec openclaw-openclaw-gateway-1 openclaw cron list --all`, `cron runs <id> --limit 5`, `tasks list --status failed`. Timeouts and "receipt authority unavailable" are transient: log-only (the next scheduled run is the retry). An MCP-start failure (error `Claude Code started without the OpenClaw MCP server`): re-run that job once, `cron run <id> --wait --wait-timeout 10m`, only when the failed run is the job's latest and no re-run of it was made yet; verify the re-run ended ok in `cron runs <id> --limit 2` ("MCP-start failures" below). A config or code cause: ISSUE | A gateway restart; any other manual re-run of a job that announces to the owner | The same job fails 3 in a row, or one error class 3 or more times in 7 days: ISSUE and report. An auth-class error: report |
| `claude-code-off-setup-token` (warning) | `docker exec openclaw-openclaw-gateway-1 claude auth status --json` (authMethod, no token value) and the wrapper's "setup token unavailable" line in the gateway log (`docs/secrets-runbook.md`, "Claude service token") | Fixing the SOPS mount, the gateway age key or the value, then a gateway restart | First firing |
| `credential-expiring` (warning) | The labels say which sign-in; read its date with `claude auth status --json \| jq .loginExpiresAt` as the named home's user (for `infinitary-login` with `CLAUDE_CONFIG_DIR` set to the account folder; dates, no token; `docs/secrets-runbook.md`, "Credential expiry") | Nothing: renewing a sign-in is the owner's | First firing: the admin login runs firstmate and every worker, so an owner report at once; an already ended one: R4 |
| `setup-token-expiring` (warning) | The labels name the credential and its home; a `setup-token`'s date is declared in `scripts/credential-expiry/fixed-dates.json` (no command dates it; prepare the branch with the date edits, `docs/secrets-runbook.md`, "Claude service token") | Renewing the token or profile | First firing: it ends on a hard date, so an owner report at once with the days left; an already ended one: R4 |
| `credential-refresh-failing` (warning) | `journalctl -u lifekit-claude-auth-expiry.service -n 30`; the labels name the grant (`docs/secrets-runbook.md`, "Credential expiry") | Authorizing the grant again | First firing: an owner report at once |
| `credential-expiry-unknown` (warning) | `sudo systemctl start lifekit-credential-expiry.service lifekit-claude-auth-expiry.service`, then both units' `journalctl -u <unit> -n 30` and the `.prom` lines with value 0 | A signed-out home: the owner signs in as that user, or a PR removes its `--home` from the unit | Firing 24 h |
| `ledger-finance-drift` (warning) | Read the drifting file; with no finance facts in it, a PR adding it to `WORKSPACE_ALLOW` | Carrying the facts to finance-sentry and retiring the file | Finance facts present: one request for a decision |
| `openclaw-api-credit-50` (warning) | `bash /srv/lifekit-stack/scripts/openclaw-auth/auth-mode.sh status` for the estimate and key state ("OpenClaw auth mode") | Top-ups, key changes, switching modes | Log-only; the 75% rule is the page |
| `openclaw-api-credit-75` (critical) | As `openclaw-api-credit-50`; report the estimate and the days left at the current burn | Top-ups (captain: Console credit, then `credit_usd` in `scripts/openclaw-auth/credit.json` by PR) | One request for the captain: top up or let the guard fall back at 95% |
| `openclaw-api-credit-90` (critical) | As `openclaw-api-credit-50` | Top-ups and `auth-mode.sh` switches | One request for the captain: top up now, or accept the automatic fallback to the subscription |
| `openclaw-api-fallback-engaged` (critical) | Read the `reason` label; `auth-mode.sh status` confirms mode `subscription` and a verified turn; report which cause fired | `auth-mode.sh api` and key or credit changes | One request for the captain: new key or top-up, then `auth-mode.sh api` |
| `finance-backup-verify-stale` (warning) | `docker logs finance-sentry-api --since 2h \| grep -i restore`; ISSUE in finance-sentry | | Unverified over 14 days (data at risk) |
| `finance-retention-stale` (warning) | As `finance-backup-verify-stale` for the retention jobs; ISSUE | | 3 days |
| `finance-job-consecutive-failures` (warning) | Grep the job in the API logs; a provider outage or rate limit is log-only; a code cause: ISSUE | An expired bank consent or API key | A credential cause: report. Failing over 24 h |
| `unrouted-check-stale` (critical) | "Daily unrouted check": `unrouted.py --check` for the missed day, `systemctl status lifekit-unrouted.timer lifekit-unrouted.service`, `journalctl -u lifekit-unrouted.service -n 50`. A failed run whose cause is fixed (the gateway was down, a sign-in refreshed): `sudo systemctl start lifekit-unrouted.service` once; verify `unrouted.py --check` exits 0 | Re-installing the timer, a sign-in for `claude`, `gh` or the Infinitary app | First firing: owner captures wait unchecked |
| `intake-spool-stuck` (critical) | "Intake door": read each spooled file's `last_reason`. With the cause fixed, `spool.mjs retry` once (the Inbox records a request id once, so a retry files nothing twice); verify `spool.mjs count` shows `pending` 0 | Opening the Infinitary app, switching its Inbox on, repairing the `oc-relay` key | First firing: an owner capture has reached no queue |
| `app-door-unanswered` (critical) | "Infinitary door": `journalctl -t kit-relay -n 20` for the relay's refusals; as the admin account `systemctl --user status com.getinfinitary.infinitary.run.service`, `ps -o pid,etime,rss,pcpu -C infinitary` and the `[ticker]` lines of `journalctl --user -u com.getinfinitary.infinitary.run.service -n 200`; check the preload library is loaded. The keepalive ("Infinitary keepalive") starts a closed app within 2 minutes and restarts a silent one once, 10 minutes in: `journalctl -u lifekit-app-watchdog.service -n 20` says what it did. Verify the next read answers (`lifekit_app_door.prom` has no `unanswered_since` line) | A second restart in one silence (each ends the app's work in flight), installing or removing the preload library | First firing: no hand-off reaches the Inbox |
| `service-not-ready` (critical) | "Readiness alert": `docker ps -a`, `docker logs --tail 100 <c>`, then `curl` the `lifekit.contract.ready` path on the container address; a service retired by a merge clears itself in 30 min | Production restart | First firing: R3 |
| `grafana-notification-delivery-failing` (critical) | `docker logs compose-grafana-1 --since 30m \| grep -i notif` | Repairing the Telegram bot setup | R1: R4 (the phone path is blind) |
| `grafana-rule-evaluation-failing` (critical) | Grafana's log names the rule uid; ISSUE: a fix PR to the rule file (the deploy reloads Grafana) | | R2, or over 2 h |
| `prometheus-config-reload-failing` (critical) | `docker logs compose-prometheus-1 --tail 50`; ISSUE | | R1 |
| `prometheus-tsdb-compaction-failing` (warning) | Logs and `df` | Anything on the `prometheus_data` volume | Second firing |
| `prometheus-notifications-dropped` (critical) | Logs | | R1 |
| `weekly-release-not-merged` (warning) | `gh-axi run view <run id from the alert's run_url> -R <repo> --log-failed`. A flaky run: `gh-axi workflow run weekly-release.yml --ref main -R <repo>`. A real failure: fix the release PR's failing check | | Unmerged after 2 re-runs or 7 days |
| `agent-mail-sent` (critical, Loki) | `docker logs --since 1h openclaw-google-workspace-mcp-1 \| grep send_gmail_message`; match each send to an explicit request and to a `mail-gate: allowed a send` line in `docker logs --since 1h openclaw-openclaw-gateway-1` ("Mail gate") | | Any send with no matching request, or with no gate line (it went around the gate): R4 (security) |
| `api-availability-fast-burn` (warning, Inbox) | Inbox note `err-<job>-slo-...`, not Telegram. Run the `fix-a-defect` skill: the `job` label names the API; read its 5xx answers (`docker logs --since 1h <container> \| grep -i error`), group them by `http_route` in Prometheus (`sum by (http_route) (rate(http_server_request_duration_seconds_count{job="<job>", http_response_status_code=~"5.."}[1h]))`), reproduce, fix the class. The fix ships as a pull request, never a live change on the box | Restarting the API only when it is also down (R3) | Fired 2 or more times in 7 days: R2; 5xx still above the line 1 h after the fix merged: R1 |
| `api-availability-slow-burn` (warning, Inbox) | As `api-availability-fast-burn` | As `api-availability-fast-burn` | As `api-availability-fast-burn` |
| `api-latency-fast-burn` (warning, Inbox) | As `api-availability-fast-burn`, with the slow route from `sum by (http_route) (rate(http_server_request_duration_seconds_bucket{job="<job>", le="0.5"}[1h])) / sum by (http_route) (rate(http_server_request_duration_seconds_count{job="<job>"}[1h]))`, lowest first | As `api-availability-fast-burn` | As `api-availability-fast-burn` |
| `api-latency-slow-burn` (warning, Inbox) | As `api-latency-fast-burn` | As `api-availability-fast-burn` | As `api-availability-fast-burn` |
| `external-heartbeat-watchdog` | None: it fires by design (`heartbeat.yml.tmpl`) and carries no signal | | Never |

A remedy that is not in the table is not unattended: report up with the diagnosis.

**Failed runs on main.** A failed workflow run on `main` (CI, a deploy, the weekly release or
the health run) is not a provisioned rule, so no row above covers it. The agent working it reads
the failed job's log (`gh-axi run view <run id> -R lifekit-hq/lifekit-stack --log-failed`) and
runs the `fix-a-defect` skill: detect, triage with severity, reproduce, fix the class, verify
with a quiet run, learn. The fix ships as a pull request, never as a live change on the box. A
failed deploy of a production service is R3 as the table says.

**MCP-start failures (`openclaw-run-failed`, lifekit-stack#897).** A cron agent turn on the
`claude-cli` runtime can fail at start-up with `Claude Code started without the
OpenClaw MCP server (status failed). The CLI process was retired; retry the request to start a
fresh process.`: the anthropic plugin reads Claude Code's start-up message, finds the OpenClaw
MCP server not connected, and retires the process at that message. The run's tools, the
message tool among them, are behind that very server and the run ends in an error, so it sent
nothing and a re-run cannot duplicate a message. The scheduler does not re-run it: a recurring
job re-runs early only for errors its transient classifier matches (rate limit, overload,
network, timeout, server error), that classifier has no config key or `cron` flag, and this
message matches none of them (checked against OpenClaw 2026.12.2, and the
same code in 2026.12.4 and 2026.12.6-beta.2). Left alone, the occurrence is lost until the
next scheduled run (leetcode-daily on 2026-12-07). So the agent working the alert
re-runs the job once, as the row says; a second MCP-start failure for the same occurrence is
not re-run again but reported, since a repeat means the server is failing to start, not a
one-off. The gateway's `openclaw` lets that `cron run` through only while the job's latest run is
such a failure, and refuses a forced run of a live job otherwise ("Proof runs"). Command payloads start no Claude Code process and cannot fail this way.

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
4. **Anthropic auth failing** — `bash /srv/lifekit-stack/scripts/openclaw-auth/auth-mode.sh status` says which mode the box is in and whether the key probe is accepted ("OpenClaw auth mode" above). In `api` mode a `rejected`/`exhausted` probe or a profile disabled for billing means the spend guard flips to `subscription` on its next pass (or run `auth-mode.sh subscription` now); in `subscription` mode check `docker exec openclaw-openclaw-gateway-1 claude auth status --json`: `authMethod` must be `oauth_token` (the setup token); `loggedIn: false` means the token did not resolve (the gateway has no stored login since 2026-12-20), so fix the token source (`docs/secrets-runbook.md` "Claude service token") rather than re-logging in. The key's rotation and the SecretRef refs are in `docs/secrets-runbook.md`, "Claude service token"; `openclaw secrets audit --allow-exec` must show no unresolved ref.

## When a skill says "command not found" or "sharp: missing native binary"

Symptom: a skill that worked on the laptop fails on the VPS with `command not
found: life-state`, or `Error: Could not load the "sharp" module using the
linux-arm64 runtime` (any skill with native deps).

Root cause: `rsync` from the laptop copies the skill source, but skips the
platform-specific bits — `node_modules/` built for the wrong arch, or a CLI
binary that was `npm install -g`'d on the laptop and never replayed on the
VPS.

`scripts/deploy-openclaw.sh` now reinstalls every skill's `package.json` inside the
gateway container after rsync, and `compose/openclaw-gateway/Dockerfile`
bakes in `python3 / make / g++` so native modules (sharp ships a vendored libvips;
better-sqlite3, etc.) can rebuild on-host. That covers the per-skill
`node_modules` case automatically — re-run `scripts/deploy-openclaw.sh` and the
`sharp` error should clear.

Skill CLIs that live outside this repo (e.g. `life-state`, which is built
from `~/projects/life-state` on the maintainer's laptop) are NOT handled
automatically — they have to be installed once on the VPS after the first
rsync. Inside the gateway container:

```bash
docker compose -p openclaw -f compose/openclaw/docker-compose.yml --env-file /srv/lifekit-secrets/env/openclaw.env \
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
docker compose -p openclaw -f compose/openclaw/docker-compose.yml --env-file /srv/lifekit-secrets/env/openclaw.env \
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
# 2. On the new VPS. The bootstrap joins the tailnet, then closes public SSH
#    (see "Host firewall (nftables)" above): reconnect over the tailnet after.
git clone https://github.com/lifekit-hq/lifekit-stack.git /srv/lifekit-stack
cd /srv/lifekit-stack
sudo TAILSCALE_AUTH_KEY=<auth-key> TAILSCALE_HOSTNAME=<host-name> ./scripts/bootstrap-vps.sh
# Restore the age key that decrypts secrets/ (from your private backup, NOT this repo), then:
./scripts/secrets/render-stack-env.sh
./scripts/deploy.sh
./scripts/deploy-openclaw.sh

# 3. Restore /srv/memory/ from your private vault mirror (see "Backups" above -
#    it is plaintext, and only as fresh as its last push). The deploy in step 2
#    already populated /srv/memory/ (system/modules.yaml), so a clone into it would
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
#    above, restoring by hand). The secret key is a legacy recovery key that does
#    not protect current SQLite rows; restore it anyway, with the other folders.
```

Total recovery time: ~30 minutes if your backups are current.

## Health check chain

When the OpenClaw phases run, the deploy polls the gateway's `/readyz` (`scripts/deploy-openclaw.sh`), up to 180 seconds:

```bash
GW=openclaw-openclaw-gateway-1
source /srv/lifekit-stack/scripts/lib/openclaw-gateway.sh   # sets OPENCLAW_READYZ_PROBE
docker exec "$GW" node -e "$OPENCLAW_READYZ_PROBE"   # exits 0 on HTTP 200
docker exec "$GW" openclaw channels status --probe   # prints each account's state
```

`/readyz` answers 200 only once admission is ready and every configured channel account passes its deep readiness check; a miss fails the deploy. `channels status --probe` only prints the account lines for the log (it exits 0 for an unhealthy account), so read it when `/readyz` misses. The smoke phase then sends one real agent turn per runtime. Manual `git revert` + re-deploy is the v0.x rollback path; auto-revert is on the v1 roadmap.

## When to scale up

Symptoms of an undersized VPS:

- `dmesg | grep -i oom` shows the kernel killing containers.
- `docker stats` shows persistent CPU saturation.
- OpenClaw logs say "polling timeout" frequently.

Most VPS providers offer a live resize to a larger plan (no data loss). For larger jumps, snapshot first.

## When to ask for help

Open a [GitHub Issue](https://github.com/lifekit-hq/lifekit-stack/issues) with:

- The deployed commit: `git -C /srv/lifekit-stack rev-parse HEAD`
- `docker compose version`
- VPS provider + plan
- `docker compose logs --tail 200` (sanitized — never paste tokens)
- What you tried before opening the issue

Other providers are accepted, but no official SLA in v0.x.

## Claude Code OpenTelemetry

Claude Code's built-in OTLP export replaces, once the numbers agree, the
hand-made `claude_quota_share_percent` path (`scripts/quota-share`, which
parses session transcripts, + the `quota-share` section of `scripts/host-gauge/lifekit-gauges.sh`).
**The firstmate part of that path is retired** (2026-12-23): `quota-shares.json`
has no firstmate consumer, so the gauge publishes no firstmate share.
**The rest is not retired yet**: keep it running for crew and OpenClaw until
crew's native usage agrees with its transcripts each day for a full week (step 5).
The "Claude Code usage" dashboard
(`compose/observability/grafana/provisioning/dashboards/lifekit/claude-code.json`)
puts native (left) and transcript-derived (`claude_quota_share_percent`, right)
side by side on its top row, but the two bars divide by different consumer
sets: the native share divides by the consumers that export OTel only
(firstmate and `crew`), the transcript share by the consumers the parser
measures (`crew` and OpenClaw). Their bars do not match and are not compared;
only crew is, as weighted units (step 5).

Path: Claude Code (host) -> `127.0.0.1:4318` (otel-collector, loopback bind).
Metrics -> `metrics` pipeline (arrival-time stamp, `deltatocumulative`) -> `prometheus` exporter
`:8889` -> Prometheus job `otel-collector-metrics` -> Grafana. Events
(`OTEL_LOGS_EXPORTER=otlp`) -> `logs` pipeline (`otlp` receiver, next to
`filelog/docker`) -> Loki. Resource attributes become metric labels (`consumer`,
`fm.home` -> `fm_home`) and Loki structured metadata. The dashboard applies
quota-share's weights in PromQL (input + 5*output + 1.25*cacheCreation +
0.1*cacheRead, x5/3 Opus/Fable, x1/3 Haiku); its bottom row splits tokens and
cost by `fm_home`. The captain's PC is not measured, as in the script: the
collector is loopback-only, so the PC needs its own path to 4318 first (a
follow-up).

Concurrent sessions: with `OTEL_METRICS_INCLUDE_SESSION_ID=false` (step 2),
every Claude Code process on the same model writes the same delta stream, and
`deltatocumulative` drops a point that arrives after another process's later
one (out-of-order or older-start). The `metrics` pipeline therefore stamps each
delta point with its arrival time first (`transform/delta_arrival`, after
`batch`), which makes the collector the stream's one writer, so it adds every
point. Keep the session id off: a session id would put a new series in
Prometheus for every session, and `increase()` takes a new series' first value
as its baseline, so each session's first export would go uncounted. The drop
counters live only on the collector's own `/metrics` (Prometheus does not keep
them); this prints nothing while it has dropped no point since it started:

```bash
ip="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' compose-otel-collector-1 | cut -d' ' -f1)"
curl -s "http://${ip}:8888/metrics" | grep '^otelcol_deltatocumulative_datapoints_dropped'
```

### Operator steps

1. Merge the PR; the `deploy` job reloads Grafana provisioning and recreates
   the collector, which has no hot reload: its `lifekit.config-files` label
   names its config file, and the deploy recreates it when that file is newer
   than the running container. To recreate it by hand on the VPS:

   ```bash
   cd /srv/lifekit-stack
   docker compose --env-file /srv/lifekit-secrets/env/compose.env -f compose/docker-compose.yml \
     up -d --no-build --force-recreate otel-collector
   ```

   Check:
   `curl -s -o /dev/null -w '%{http_code}\n' -X POST -H 'Content-Type: application/json' -d '{}' http://127.0.0.1:4318/v1/logs`
   prints `200` (it printed `404` before the logs pipeline took `otlp`), and
   Prometheus target `otel-collector-metrics` is up.
2. Set the environment at user scope on the host, in the admin account's
   `~/.claude/settings.json` `env` block (it covers every Claude Code session
   that account starts: the fleet homes, their workers and no-mistakes runs).
   `consumer=firstmate` names the fleet's sessions (quota-share stopped
   measuring them on 2026-12-23):

   ```bash
   jq '.env += {
     "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
     "OTEL_METRICS_EXPORTER": "otlp",
     "OTEL_LOGS_EXPORTER": "otlp",
     "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
     "OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:4318",
     "OTEL_METRICS_INCLUDE_SESSION_ID": "false",
     "OTEL_RESOURCE_ATTRIBUTES": "consumer=firstmate",
     "OTEL_LOGS_EXPORT_INTERVAL": "30000"
   }' ~/.claude/settings.json > ~/.claude/settings.json.new \
     && mv ~/.claude/settings.json.new ~/.claude/settings.json
   ```

   Leave `OTEL_LOG_USER_PROMPTS` and `OTEL_LOG_TOOL_DETAILS` unset: prompt text
   and tool arguments are then never exported (events keep a prompt's length
   and a tool's name).

   `OTEL_LOGS_EXPORT_INTERVAL=30000` is a workaround, not a tuning choice. The
   Infinitary app's loopback relay on `127.0.0.1` stalls at each minute turn and
   closes Claude Code's log connection with a batch unread; Claude Code drops
   that batch without a retry, so Loki misses events (the `event_sequence` numbers
   jump). Claude Code's default is 5 s; in a reproduction of the relay, a 30 s
   interval lost no batches. The cost: events reach Loki and the app up
   to 30 s late, and a session killed mid-interval loses up to 30 s of events.
   Remove the key once the relay's keep-alive is fixed. Infinitary's crew
   sessions take their `OTEL_*` values from this block, so the key reaches them
   too. Check: after a new crew session has made a request, its events in Loki
   arrive about 30 s apart, and its `event_sequence` values have no jumps after
   the first dozen (a process's first numbers can skip for reasons the relay
   does not explain).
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

   Tag the Infinitary app's crew sessions `consumer=crew`, in the `env` block of
   each `~/.claude-infinitary-<account>/.claude.json` of the admin account. The
   app starts them with `CLAUDE_CONFIG_DIR` set to that directory and with every
   settings source off, so no `settings.json` in it is read; it copies the
   user-scope `OTEL_*` values of step 2 into their environment, and Claude Code
   lays the `env` of the config directory's `.claude.json` over that. Run as the
   admin account, and again after the app signs in to another Claude account
   (a new directory):

   ```bash
   (umask 077
   for f in ~/.claude-infinitary-*/.claude.json; do
     [ -f "$f" ] || continue
     jq '.env.OTEL_RESOURCE_ATTRIBUTES = "consumer=crew"' "$f" > "$f.new" && mv "$f.new" "$f"
     echo "$f $(jq -r .env.OTEL_RESOURCE_ATTRIBUTES "$f")"
   done)
   ```

   It prints `consumer=crew` for each directory. Crew sessions already running
   keep `consumer=firstmate` until they end. To undo, run it with
   `del(.env.OTEL_RESOURCE_ATTRIBUTES)` as the jq filter.
4. After the sessions restart and do some work, confirm:

   ```bash
   curl -s 'http://127.0.0.1:9090/api/v1/query' --data-urlencode 'query=count by (__name__, fm_home) ({__name__=~"claude_code_(token_usage_tokens|cost_usage_USD)_total"})' | jq -c '.data.result[].metric'
   curl -s -G 'http://127.0.0.1:3100/loki/api/v1/query_range' --data-urlencode 'query={service_name="claude-code"}' --data-urlencode 'limit=5' | jq '.data.result | length'
   ```

   The first lists both metric names for each home; the second is non-zero. After
   a crew session started since the tag has made a request, the second with
   `query={service_name="claude-code"} | consumer="crew"` is non-zero too.
   If a metric name differs, fix the expressions in `claude-code.json`. In
   Grafana Explore (Loki), `{service_name="claude-code"} | fm_home="<home>"`
   shows one home's events; `event_name` (e.g. `api_request`, `tool_result`)
   is structured metadata.
5. Once the export has run for a full week, compare crew's native usage with
   the crew's transcripts, day by day, as the admin account on the VPS:

   ```bash
   cd /srv/lifekit-stack
   python3 scripts/quota-share/crew_agreement.py --start 2026-12-17T00:00:00Z --days 7
   ```

   Per day it prints the native figure (the weighted increase of
   `claude_code_token_usage_tokens_total{consumer="crew"}` over that day,
   weighted as the dashboard weights it), the transcript figure (every request
   in the crew config directories' session logs, each counted once) and the
   difference as a share of the transcript figure.
   It exits 0 only when every day is within 2% either way, 1 when a day is
   outside 2%, and 2 when a source cannot be read or the week has not ended.

   Start the week at the first UTC midnight after every crew session that began
   before step 3's tag went live has ended. Until then those sessions export as
   `consumer=firstmate`, so their requests are missing from the crew series. On
   this deployment the last of them ended at 2026-12-16 23:09 UTC, so the week
   starts 2026-12-17 00:00 UTC. A run that starts earlier counts those requests
   on the transcript side only.

   The check reads the session logs through `quota_share.py`'s own reader, so
   it counts the requests that script's crew figure counts: the transcripts,
   subagent transcripts, and the compaction calls Claude Code keeps in
   model-calls records (`scripts/quota-share/README.md`). Native counts those
   compaction calls too; leaving them out would put native above the
   transcripts by each day's compaction share (about 1.5% of crew in December
   2026), which hides up to that much native loss. Native also counts the
   web-search and web-fetch calls, whose records carry no usage (about 0.1%),
   so it may run above the transcripts. Lost metric batches push it below:
   a batch the collector never receives takes its units out of native, and
   nothing adds them back. The 2% margin must absorb both the native-only
   calls and the lost batches. A light day can fail on losses alone.

   The firstmate figure is no longer compared: the firstmate consumer left
   `quota-shares.json` on 2026-12-23. When crew agrees for a week, retiring the
   crew part of `scripts/quota-share` is a separate change; OpenClaw keeps the
   parser until its sessions export.

   Record, 2026-12-24: step 5 fails for the week 2026-12-17 to 2026-12-24 UTC.
   The check ran on main at 874e4751, after the change that counts compaction
   calls on the transcript side, and exited 1. Five of seven days are within
   2%. Two are outside: 2026-12-18 at -2.83% and 2026-12-19 at -3.65%, native
   below the transcripts. The 2026-12-19 gap is explained: a native token series
   that stayed quiet for more than 24 hours restarted at the collector and
   lost one compaction call's units, because the collector's stale-series limit
   was shorter than the exporter's expiry (since fixed: the `max_stale` note
   below). The 2026-12-18 gap is lost metric batches. Twelve of Claude Code's
   metric batches never reached the collector that day: eight periodic 60-second
   batches mid-session and four final flushes at process exit, 1,382,528 units
   together. The loss is in the first hop, between the Claude Code process and
   the app's loopback receiver: the log events of the same requests arrived, so
   only the metric batch was lost mid-session. Why that hop drops them is not
   established; the collector shows no drop, and the receiver's forward to it
   explains only a few. Native-only calls (about 219,000 units that day) offset
   part of the loss, leaving -2.83%. Lost batches by UTC day, as units and share
   of the transcripts: 17 December 2,153,519 (1.2%, 23 batches); 18 December
   1,382,528 (3.4%, 12); 20 December 2,161,316 (2.3%, 37); 21 December
   3,770,400 (1.3%, 82); 22 December 2,529,245 (0.7%, 46); 23 December
   1,934,013 (0.7%, 29). On 19 December one batch of 103,672 units (3.8%) was
   lost too; net of native-only calls that is the 98,819 units the stale-series
   explanation above gives, so the 19 December cause is not yet settled. The week
   does not agree, so the
   crew part of `scripts/quota-share` stays in place until a full week agrees.

Notes: the `devclaw_tokens_total` input went with devclaw (2026-12-17); the
script has no metric-based consumer now.
`metric_expiration` is 8d, so a consumer that stops reporting disappears from
the dashboard after a week. Events keep Loki's 7-day retention.
`deltatocumulative` keeps a quiet stream an hour longer than that (`max_stale`
193h; `scripts/tests/test_otel_collector_stream_life.py` holds the order), so a
series that resumes within 8 days adds to the value Prometheus already holds.
Before 2026-12-24 `max_stale` was 24h: a series quiet for more than a day
restarted at its next delta while the exporter still served its old value, and
Prometheus counted only the new value minus the old one (about 175,500 crew
units from 2026-12-16 to 12-24, 0.015% of crew, but one compaction call's
98,819 units on 12-19). A series quiet for more than 8 days disappears from
Prometheus; when it returns, `increase()` over a range that starts after it
disappeared takes its first value as the baseline. Recreating the collector
empties both, so each series restarts at its next delta: Prometheus reads a
drop as a reset and counts it whole, but a delta at or above the old value
counts only the difference.

The metrics census (`docs/metrics-census.md`, issue #802) found no
`claude_code_*` series in the 30 days to 2026-12-07 and kept this path on
trial: the next monthly census drops it unless the dashboard has been opened
or another reader names its series.

OpenClaw vault search (`memory.search.extraPaths` over the vault mount) is
already in `compose/openclaw-gateway/platform.patch.json` (#192, see "Vault
search for every agent"); nothing further was needed for vault decision 0013
step 1.

### Show each item once

The morning brief and the digest say what changed since their last message (LIS-496, part fresh-list;
the pattern of ChatGPT Pulse and Claude's daily digests). `skills/needs-you/fresh.py` keeps one record,
`needs-you/shown.json`, beside the ledger and under the ledger's own lock. Every item has a stable key:
`deadline:<id>@<due>`, `next:<slug>@<due>`, `mail:<Gmail message id>`, `line:<hash of sender and subject>`; each carries its first and last day shown and a
fingerprint of its words. The card scripts read it when they build a card and write it when the send is
confirmed (`card.py sent`), so a digest that never went out records nothing. The brief is the exception:
`card.py brief` records what the message shows when it runs, before the send, since the brief has no saved
message to confirm.

- An item shows in full once. It shows again when its fingerprint changed (a deadline's words or date; a mail's words never count, since every run rewords them, a new mail has a new
  id), when its date is within 2 days (overdue ones included), or when the owner asks: the brief's
  Held back section lists what the message held back.
- An item a sent card no longer carries is done and leaves the record, so the same deadline a month
  later is new. A brief whose Gmail read failed (`mail_checked: false`) forgets no mail.
- The digest's open decisions are not in the record: the ledger keeps the days each one was listed, and the
  digest lists one at most once a day and on three days, then files it for firstmate's Monday card ("Asking a
  decision once, then daily, then on the Monday card"). Until Dec 27 a decision listed on 3 cards and 7 days old
  was parked in a Monday line; the card's removal cut that, and from then every digest listed every decision.
- The digest's mail section is filtered the same way, a need-you line by the words before its colon.

Job scratch was tried first. On 2026.12.14 (Dec 26, a throwaway `kit` cron job, `claude-cli`, no delivery,
`tools: automations`): the `automations` tool was offered, `scratch_get` read revision 0, `scratch_set` with
`expectedRevision 0` stored `PROOF-ONE`, `openclaw cron scratch <id>` read it back at revision 1, and the next
run's context carried it. It was not used because scratch is private to one job (the docs: "They do not
grant access to another job's scratch"), while the brief and the digest show the same decisions in one
message, and because the cards are built by scripts that make no tool call; the model would have had to
carry the record by hand. The job was removed afterwards. Two model turns were used.

The deploy installs `fresh.py` with the skill; run `python3 scripts/cron/reconcile.py apply` and
`scripts/ensure-skills.sh` after merge for the prompts, the `file_intake` tool and the script. Undo: revert
the pull request and redeploy; `needs-you/shown.json` is then ignored, and deleting it only makes every
item new once.
