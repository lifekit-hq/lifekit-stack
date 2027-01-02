# OpenClaw Agent Design

How lifekit-stack shapes its OpenClaw agents: one general-purpose agent, a small set of domain agents, and the rules that keep each one reviewable.

This page is the design, not a mirror of live state. The live fleet is host state: `agents.entries`, `bindings` and `channels` in `/srv/openclaw/config/openclaw.json`, and the cron jobs in the gateway's own store. Read those for what is running today (`openclaw agents list --bindings`, `openclaw cron list --all`). History: rewritten 2026-05-25 to a single Kit after a failed multi-agent attempt (see [the lesson](#the-2026-05-25-lesson-still-holds)); rewritten again 2026-09-28 for the fleet reshape that retired the nameless `fable` and `main` agents and gave `career` and `social` real work; updated 2026-10-07 when kit became the front door (health folded into kit, `social` and `learning` retired, `career` paused); updated 2026-10-28 when the learning loop came back as `learnclaw`.

---

## Shape: kit plus domain agents

- **kit** is the front door and the general-purpose agent: the default and system agent, the catch-all for Telegram traffic nothing else claims, and the dispatcher for domain work that arrives there. Anything without a domain agent is kit's, including food and workouts (it runs the `life-state` CLI and the `workout-log` skill, which writes workouts and food to wger, itself, with targets read from the vault's `domains/health.md`) and dev work (autonomous builds go to firstmate, see [DevClaw - retired](#devclaw---retired)).
- **Domain agents** each own one domain, with their own workspace, memory, sessions and, where the owner talks to them directly, their own Telegram bot. Since 2026-10-09: `finance` and `career`; since 2026-10-28 also `learnclaw`.
- **One gateway, one config.** Every agent runs in the same `openclaw-gateway` container on the `claude-cli` agent runtime (`agentRuntime.id`, set per Claude model entry; only the `openai/gpt-5.5` entry keeps `openclaw`), authenticated by the owner's Claude subscription by default ([[pro-subscription-is-the-design]] in memory). `scripts/openclaw-auth/auth-mode.sh` switches the whole box to the prepaid Anthropic API key and back, with a spend guard that falls back automatically (`docs/runbook.md`, "OpenClaw auth mode"); a domain agent never brings a paid service with it.

| Agent | Domain | How work reaches it |
| --- | --- | --- |
| kit | Everything without a domain agent, including food, workouts and daily state; dispatch | Telegram default account plus the `telegram:*` catch-all |
| finance | Investing, finance-sentry companion | Own Telegram account, inbound hook |
| career | Career plan, job search, LinkedIn as a job-search tool (read-only, drafts-only). Paused: `career-weekly` is disabled until the job hunt restarts; the agent and its bot stay | Own Telegram account |
| learnclaw | The learning loop: the artefact record on the vault's `domains/learning/learning.md`, predict-read-build-apply-post, the grilling. It grills and never teaches; agents build the artefacts, the owner writes only practice problems | Control UI chat, its own Telegram bot (`reading`) and a subagent role under kit; one cron, the daily LeetCode problem (`docs/runbook.md` "learnclaw (the learning loop)", "Daily LeetCode problem") |

The table is the intended route; `openclaw agents list --bindings` is the truth.

Retired on 2026-10-07: `health` (its food and workout duties and its three disabled nudge crons moved to kit; it never had a channel), `social` and `learning` (deleted with `openclaw agents delete`, their Telegram accounts `social` and `reading` disabled rather than left to fall through to kit). Retired on 2026-10-09: `devclaw` (its binding, Telegram account, MCP server and morning-brief cron removed; see [DevClaw - retired](#devclaw---retired) for where build work goes). Re-adding a domain means passing the test below again: the learning loop did on 2026-10-28 as `learnclaw`, with a contract in git, the Control UI chat and kit's subagent route, and the artefact record as its work. The old `learning` agent's state is not reused; the `reading` bot was re-enabled on 2026-11 for learnclaw's daily LeetCode problem.

### What makes an agent earn its entry

The 2026-09-28 inventory found four of nine agents with no real work: two with no identity or contract at all, two fully provisioned but reached by nothing. An agent entry exists only when it has all of:

1. **A contract in git** - `defaults/agents/<id>/workspace/` with `IDENTITY.md` (name, emoji, one-line domain), `SOUL.md` (persona) and `AGENTS.md` (domain, what it hands back, sources of truth, hard rules).
2. **A route** - a binding that sends real traffic to it, or a documented subagent role under kit.
3. **Work that shows it is alive** - at least one delivering automation with failure delivery, or an interactive channel the owner actually uses. An agent whose only automation reviews its own skill list is idle, and nothing would notice it breaking.

A domain that fails the test is a skill in kit, not an agent.

---

## Where things live

| What | Where |
| --- | --- |
| Agent entries (identity, model, skills allowlist, tools, subagents) | `agents.entries.<id>` in the live `openclaw.json` (host state), except each agent's `tools.agentToAgent.send` (and Kit's `tools.profile` and `tools.alsoAllow`, and the `tools.fs.workspaceOnly` of every agent but the reader), shipped in `defaults/agents/<id>/agent.json` and converged with the global allow list by `scripts/agents/reconcile.py`, whose manifest `scripts/agents/manifest.yaml` declares every agent's id, workspace, model and definition and checks the live entry against them on each deploy (`docs/runbook.md`, "Agent declarations check") |
| Routing | top-level `bindings` in the live `openclaw.json`; change with `openclaw agents bind` / `unbind` |
| Telegram bots | `channels.telegram.accounts.<id>` in the live `openclaw.json` |
| Cron jobs | the gateway's store, not `openclaw.json`; `openclaw cron add` / `edit` / `rm`. Git-side declarations: `scripts/cron/manifest.yaml`, reconciled by `scripts/cron/reconcile.py` (`docs/runbook.md`, "Cron declarations check"); rows it does not name are operator steps in `docs/runbook.md` |
| Platform keys (logging, diagnostics, plugins, memory search, hooks) | `compose/openclaw-gateway/platform.patch.json`, applied by `deploy-openclaw.sh` |
| Workspace `MEMORY.md`; the one `USER.md` every agent reads (`sharedUserDir`) | the vault pointer in `defaults/workspace-pointers/` and the vault profile page, written by `deploy-openclaw.sh` |
| Workspace templates | `defaults/agents/<id>/workspace/`, copied into the agent's workspace by hand, except learnclaw's and the reader's, which the deploy installs (their `contract` in `scripts/agents/manifest.yaml`, `scripts/ensure-agents.sh`) (resolve the path with `openclaw agents list --json`; container paths under `/home/node/.openclaw/` map to `/srv/openclaw/config/` on the host) |
| Persona blocks shared by every agent with a door (development-class problems, agent-to-agent envelope, owner-ask receipts) | `defaults/agents/shared/*.md`, delivered to each prompt by OpenClaw's Agent Guidance plugin (`scripts/ensure-agent-guidance.sh`, `platform.patch.json`; the reader has none); `scripts/ensure-dev-problem-block.sh` removes their old copies from `SOUL.md` and keeps the blocks fewer agents use there: standing-intents for Kit and Ledger, reply-shape and reply-format for Kit (`docs/runbook.md`, "Shared agent guidance", "Standing intents carry an end date", "Kit's chat replies keep the card shape") |
| Skills | the repo's skills (`skills/`, plus pinned upstream copies): `scripts/skills/manifest.yaml`, reconciled by `scripts/skills/reconcile.py` (`docs/runbook.md`, "Skill declarations check"); which ones an agent sees is its allowlist, host state. See each workspace's `skills/README.md` |

The platform half is in git and deployed on merge; the per-agent half (entries, bindings, channels, crons, auth) is host state and ships as operator steps in the PR that changes it. See `docs/runbook.md`, "Host-config patch".

### Routing

A binding matches a channel and optionally an account or peer; the most specific match wins, so `telegram:career` beats kit's `telegram:*`. A Telegram bot with no binding of its own falls through to kit, so a domain agent reached by its own bot needs its own binding. Retiring an agent means removing its bindings and disabling or rebinding its bot, not only its entry. Disabling a Telegram bot also drops its `botToken` ref from the platform file (`docs/runbook.md` "Telegram bot tokens: enabled accounts only").

### Decisions waiting on the owner

Decisions are asked in the OpenClaw app and answered by tap in Telegram. kit keeps the one ledger of open decisions in its workspace. It asks each one with `ask_user` in its main Control UI chat, and a twice-daily digest (09:00 and 17:00 Europe/Dublin) lists the open decisions in its Telegram chat, one line each, each in at most one digest a day and on three days at most before it goes to firstmate's Monday card, with one `Decide (N)` button; the tap starts a Kit chat turn that asks each decision with `ask_user` (native Telegram buttons); a mail reply or calendar add answered Send or Add then confirms in a second native prompt that names the address or event, which the mail gate accepts there as it does in the app. The mail is read beforehand by a separate isolated cron run allowed only the two Gmail read tools. See the `needs-you` skill and `docs/runbook.md` ("Kit's needs-you decisions and the daily digest", "The digest and the Decide turn").

### Workspaces and memory

Each agent's workspace holds its bootstrap files (`AGENTS.md`, `SOUL.md`, `IDENTITY.md`, and `USER.md` (the owner's profile page) and `MEMORY.md` (a pointer to the vault), which every deploy rewrites - `docs/runbook.md` "Workspace memory and profile files"), daily notes under `memory/` (for Kit that directory is the vault's `agents/kit/memory/`, bind-mounted - `docs/runbook.md` "Agent memory in the vault"), and its installed skills. The vault is mounted read-only for every agent (`~/memory`, searchable through `memory.search`), with the learning page's `domains/learning/` and Kit's notes read-write over it; agents propose vault edits rather than writing there, and each agent's reads and writes are its contract (`docs/runbook.md` "Actor data contracts").

Claude Code's own auto-memory (`~/.claude/projects/<workspace>/memory/`) is off for every agent: it is per-machine, invisible to the vault and to the projects that own the data, and it drifts. The OpenClaw image locks it off with a root-owned managed settings file that a workspace settings file cannot override (`docs/runbook.md` "lifekit Claude Code home").

### Finance data and Ledger

Ledger (agent id `finance`) holds no finance facts of its own; finance-sentry is the one store, and the flow is built so that stays true without cleanups:

- **Reads** go to finance-sentry over its MCP server (`finance-sentry-mcp` on the shared network), including the framework primer that is Ledger's only big-picture source (`docs/runbook.md` "Ledger persona from finance-sentry").
- **Changes** to finance data: Ledger writes candidates and the watchlist itself (audited, no owner confirm), while thesis writes are the owner's and Ledger reads theses and proposes revisions (the pinned Ledger rulebook, [finance-sentry#1610](https://github.com/lifekit-hq/finance-sentry/pull/1610); candidates and watchlist per [finance-sentry#1383](https://github.com/lifekit-hq/finance-sentry/pull/1383), [#1385](https://github.com/lifekit-hq/finance-sentry/pull/1385)). finance-sentry still refuses `delete_thesis`, `register_thesis_source`, `save_ips` and `record_risk_remeasurement` to service tokens such as Ledger's ([finance-sentry#1164](https://github.com/lifekit-hq/finance-sentry/pull/1164)); that boundary is enforced in finance-sentry, not here. `decide_recommendation` stays open for a verdict the owner gives Ledger in chat.
- **Nowhere else to keep facts.** Auto-memory is locked off (above), and the workspace holds only bootstrap files, OpenClaw state, inbound media, its daily notes in `memory/` (the vault is read-only to Ledger; a durable fact goes through `file_intake` with project `vault`), skills and Ledger's MCP helpers.
- **A check, not a cleanup.** `lifekit-ledger-drift.timer` reports any file in Ledger's auto-memory dir, or in its workspace outside that allowlist, as the *Ledger finance drift* alert, a warning that shows in Grafana and does not page the owner's phone. It never deletes or moves a file; the owner decides (`docs/runbook.md` "Ledger finance drift").

---

## Boundary rules: agent, skill, or MCP

| Question | If yes | If no |
| --- | --- | --- |
| Is it a separate domain the owner talks to directly, with its own voice, memory and automation? | Domain agent (and it must pass the test above) | Skill in kit or in an existing domain agent |
| Does it have a real backing CLI with its own data? | Workspace skill; the CLI owns the data | Direct handling |
| Does it outlive one chat turn (multi-hour, callback-driven) or already exist as an MCP server? | MCP (google-workspace, finance-sentry) | Skill or direct |

What this rules out:

- An agent per domain by default. Health was a kit subagent the owner never talked to directly, so on 2026-10-07 it became kit's own skills instead.
- An agent with no written purpose. If no one can say what it is for, it is retired, not tolerated.
- Wrapping a local CLI in an MCP server just to be consistent. Skills are the consistency.

---

## The 2026-05-25 lesson still holds

The first v2 design was a multi-agent modular monolith: an orchestrator dispatching to domain agents through `agentToAgent`, with per-agent tool restrictions as the isolation. Under `claude-cli` it failed: per-agent `tools.allow` / `tools.deny` were not enforced (the runtime spawned Claude Code with its full default toolbox), `agentToAgent` never appeared as a callable tool, and the orchestrator twice wrote fabricated workout logs into the vault instead of delegating.

The current shape does not repeat that design:

- **Routing is the gateway's job, not the model's.** Work reaches a domain agent through a binding or an explicit kit subagent call, not through an orchestrator deciding to delegate.
- **The separation that holds is workspace, memory, sessions and channel.** Per-agent tool policy is enforced under `claude-cli` as of OpenClaw 2026.11.4, for the shape the `reader` agent ships (`tools.allow` + `tools.deny` with no `tools.profile`, `tools.exec.mode: allowlist` with one allowlisted path): the gateway builds the claude argv with `--strict-mcp-config`, `--tools` and `--allowedTools` from that policy and refuses a run it cannot cap, and `scripts/agent-canary/run.sh reader` proves on a real managed turn that a denied call is refused (Gmail send and draft, any other command, file, web, message, cron and sessions tools). All four ship `tools.profile` `coding` with their file tools confined to their workspaces (`tools.fs.workspaceOnly`; `scripts/agents/reconcile.py` refuses an entry with no tool cap that lacks it), and each of the four has a canary of its own (`scripts/agent-canary/agents/<id>/cases.json`) that pins the tools its entry may be offered and the calls that must be refused; where the entry reaches more than the design intends, the case says `open gap` (runbook "The other agents' canaries"). Gmail send is offered only to Kit, whose work needs it; Ledger, career and learnclaw deny it. The calendar writer's deny on every other agent but Kit has its own canary (`scripts/calendar-deny-canary/run.sh`, runbook "Calendar writer deny"). A new agent ships no entry without one; the first design's failure (May 2026) is not a reason to read an entry that has no canary as a boundary. A cron job's own tool allow-list (`--tools`, stored as `payload.toolsAllow`) was verified as enforced per run under the `openclaw` runtime the agents used then and is not re-verified under `claude-cli`; the reader agent's own cap is what the needs-you mail reader and the document door now rest on. Nothing may reach the reader either: agent-to-agent stays on so every agent can message Kit, narrowed by `tools.agentToAgent.allow` to every agent the repo defines except the reader (both ends must match it, so there is no one-way rule and the reader cannot send either) and by each agent's shipped `tools.agentToAgent.send` (`["kit"]` for every agent but Kit), and `scripts/agents/reconcile.py` derives and converges both and reports an enabled flag with no allow list as drift. Three plugins gate tool calls by policy: the `mail-gate` plugin refuses every Gmail send the owner did not answer Send to, on an `ask_user` naming its addresses (runbook "Mail gate"); `lobster-gate` (`compose/openclaw-gateway/plugins/lobster-gate`) lets the Lobster tool run only as agent kit's digest workflow; and `exec-single` (`compose/openclaw-gateway/plugins/exec-single`) refuses, in an unattended run, an exec line of several parts or one that writes the home folder as `~`. Beyond it, server-side scoping is the strongest boundary, then the hard rules in each `AGENTS.md` and the owner's review of drafts.
- **Domain agents that act outward stay drafts-only.** `career` never posts, messages or submits on the owner's behalf.

---

## DevClaw - retired

The `devclaw` agent and its `devclaw` MCP server entry retired on 2026-10-09. Autonomous build work is a `kit-relay` note: kit (or a specialist such as Ledger) files no issue itself; the ask reaches firstmate through `secondmate-relay`, and firstmate files an issue only when the ask is work. The devclaw-mcp service and its compose project belong to the devclaw repo, not to this fleet. Since 2026-11-05 kit can call its MCP tools through a new `mcp.servers.devclaw` entry (there is still no `devclaw` agent), see `docs/runbook.md` "DevClaw MCP server (per-agent half)"; every agent files a development-class problem through the intake door, the `intake-door` plugin's `file_intake` tool (`docs/runbook.md`, "Intake door").

The agent entry and its system-owned `skill-collection-review-devclaw` cron are removed with `openclaw agents delete devclaw --force` once the deploy that drops the devclaw memory bind mount from the gateway has run (the delete moves the agent's directories to the trash, and the mount would be in that path). `config patch`/`config unset` refuse to drop a roster entry.

---

## North star: Grok Bot

Grok Bot is the agent product in the Grok line (grok.com/product/bot, beta since August 2026). It is not the Grok chat on grok.com or the Grok apps. We aim our OpenClaw agents at its fifteen abilities as inspiration, follow OpenClaw's documentation for how to build each one, and state every documented limit and caveat here instead of claiming more than the agents do.

**These ratings are for OpenClaw 2026.12.14 and are dated 2026-12-23.** They go stale when OpenClaw or the fleet changes. Re-rate a row when either does.

States: **Reachable** runs on the box today. **Partly** runs in part, with the gap named in the row. **Out of reach** has no documented path on our setup. Maturity levels are OpenClaw's, from [the maturity taxonomy](https://docs.openclaw.ai/maturity/taxonomy). Team-only features of Grok Bot are not rated, because this stack serves one owner.

| Grok Bot ability | Our state | Held by | OpenClaw docs that bound it | Documented caveat (maturity) | Open work |
| --- | --- | --- | --- | --- | --- |
| A computer with your sign-ins | Partly | kit | [Browser profiles](https://docs.openclaw.ai/tools/browser/profiles) | Kit's `signed-in` browser profile is a Chromium on lifekit-vps that keeps your site sign-ins; you sign in once on a sign-in request's card, with the dashboard's Desktop panel (real pointer and key input, Labs, attached to the browser's password-protected screen server) for a CAPTCHA or a site that answers scripted input with puzzles, or Take control in the Browser panel (it ends after 5 minutes idle; browser: M3 Beta; the pinned 2026.12.14 has no sign-in request, so Take control is the path until the bump to 2026.12.33, where the request takes over; Kit asks in Telegram either way), and Kit reuses the session until the site ends it. No passkeys, no copy of your own Chrome sign-ins, some sites challenge a data-centre address, and the iOS app has no Browser panel (the phone uses Safari). Computer use is a Labs feature, off by default; desktop apps and files go to firstmate | A signed-in Chromium container with its own profile volume; no PC needed |
| Learns a task by watching you | Out of reach | none | [Skill Workshop](https://docs.openclaw.ai/tools/skill-workshop) | Learns from the conversation or named sources only; background review does not run on claude-cli | Capturing a person's steps as a skill; OpenClaw documents no such path |
| Memory and skills learned from chat | Partly | kit | [Memory](https://docs.openclaw.ai/concepts/memory) | "Does not enforce policy"; the knowledge flush never runs for CLI sessions (memory: M3 Beta) | Asked-for saves and `/learn` work under claude-cli (scripted-model proof, 2026-12-24); background review and unused-skill cleanup never run on claude-cli; automatic learning is off. Unproven with a real model |
| Connectors to your apps | Reachable | kit, finance | [MCP](https://docs.openclaw.ai/tools/mcp) | Per-person sign-in needs a public HTTPS origin (external apps: M2 Alpha) | Per-person sign-in for connectors, which needs a public origin we do not run |
| Routines on a schedule | Reachable | kit, finance, learnclaw, reader | [Cron jobs](https://docs.openclaw.ai/automation/cron-jobs/how-it-works) | The Gateway must run for schedules to fire; scheduled runs get no approval prompt, so off-list commands are denied (automation: M3 Beta) | None planned: the canaries pin no open gap |
| Starts when mail or an event arrives | Partly | reader, finance | [Gmail](https://docs.openclaw.ai/automation/cron-jobs/gmail), [IMAP](https://docs.openclaw.ai/automation/imap) | Gmail push needs a public HTTPS endpoint; IMAP needs none but only reads (event ingress: M3 Beta) | A mail-arrival trigger over IMAP, which needs no public endpoint |
| Chat where you already are | Reachable | kit, finance, learnclaw, Control UI | [Telegram](https://docs.openclaw.ai/channels/telegram) | Telegram uses long polling, so no public URL (Telegram: M3 Beta). Teams cannot reach localhost (M2 Alpha) | A second chat place such as Slack, which needs no public URL; not set up |
| Voice notes and live talk | Partly | kit | [Talk](https://docs.openclaw.ai/nodes/talk), [TTS](https://docs.openclaw.ai/tools/tts) | Realtime talk needs an OpenAI or Google key; voice wake runs only in the phone and Mac apps (voice: M2 Alpha) | Live talk through a provider that needs no paid service; whether one fits is unchecked |
| Phone calls and meetings | Out of reach | none | [Voice Call](https://docs.openclaw.ai/plugins/voice-call), [meeting plugins](https://docs.openclaw.ai/plugins/meeting-plugins) | Voice Call needs paid telephony and a public webhook (M1 Experimental); talking back in a meeting fails headless | A telephony provider and a meeting-audio path, both paid or desktop-bound |
| Agents that hand work to each other | Reachable | kit, finance, learnclaw | [Multi-agent routing](https://docs.openclaw.ai/concepts/multi-agent), [subagent tools](https://docs.openclaw.ai/tools/subagents/tool-reference) | Background CLI work stops at the parent's timeout; native child agents are not tracked (agent runtime: M3 Beta) | Background work that outlives one turn; none is set up |
| Asks before risky actions | Partly | kit, mail gate | [Exec approvals](https://docs.openclaw.ai/tools/exec-approvals), [CLI backends](https://docs.openclaw.ai/gateway/cli-backends) | Approvals are "not a per-user auth boundary"; they do not gate Claude's own tools; browser and computer actions have no prompt, so a written rule is their only gate; the prompt-injection screen is off by default (approvals: M3 Beta) | Approvals for the finance and learnclaw shell; a prompt-injection screen |
| Buys, books and pays for you | Out of reach | none | [Browser profiles](https://docs.openclaw.ai/tools/browser/profiles) | No shopping or payment feature is documented; a checkout is handed to a person to review | None planned: the owner presses pay |
| Answers about money and health | Partly | finance (money), kit (food, workouts) | [HealthKit](https://docs.openclaw.ai/platforms/ios-healthkit) | Health needs an iOS node, and "multi-day and historical summaries are not supported" (iOS: M4 Stable) | An iPhone node that is online to supply health data |
| Builds and publishes apps | Partly | kit, which asks firstmate to build | [Show widget](https://docs.openclaw.ai/tools/show-widget), [portals](https://docs.openclaw.ai/gateway/portals) | A widget reaches Telegram only as a Bot API 10.4 widget (`channels.telegram.widgets`, OpenClaw 2026.11.5): a private chat only, buttons only, never from a detached cron run, and unsupported on older Telegram clients; Telegram inline buttons need no widget and work in a cron run's message-tool send (`docs/message-format.md`, "Agent cards"); portals use Serve, never Funnel; Canvas is macOS only; no publishing feature is documented | A public publishing path; none is documented for us |
| Phone, watch and desktop apps | Partly | none; the iPhone nodes are paired but offline | [Nodes](https://docs.openclaw.ai/nodes), [iOS](https://docs.openclaw.ai/platforms/ios) | The loopback bind is not reachable from a phone; Tailscale identity does not authenticate a node (iOS: M4 Stable). Watch apps are M1 Experimental (41%). The PC node caveats are in the sign-ins row | Bring the iPhone nodes online |

Count: 4 reachable, 8 partly, 3 out of reach.

**Where the docs are silent for claude-cli.** Treat these as unknown, not as working:

- Whether Take control works in a headless browser: the browser login page says a headless shell "cannot show a login window". The signed-in browser runs headed on a virtual display for that reason.
- Whether Goal turns continue automatically on claude-cli: the Goal page says other external runtimes do not start them and does not name claude-cli.
- Whether memory-core's pre-compaction flush runs when Claude compacts natively.
- Whether deep research's "configured search/fetch tools" include Claude Code's own WebSearch.

**Limits every agent shares on our runtime.** All agents run on the `claude-cli` runtime, which loads none of Claude's own settings, hooks, plugins or auto-memory ([CLI backends](https://docs.openclaw.ai/gateway/cli-backends)). Claude's own tools pass OpenClaw's hooks but skip its approvals, so the mail gate hook still holds where approvals do not. Each agent's tool limits are proven by a canary run on a real managed turn (`scripts/agent-canary/run.sh <agent>`), against the shipped entry and a copy of the gateway's global tool list. Every agent's file tools stay in its workspace (the reader's cap grants none), and no agent gets Claude's own web search: OpenClaw drops it from a workspace-confined turn, so Kit, Ledger, learnclaw and career search with OpenClaw's own `web_search` through SearXNG, which the canaries do not see (it needs a state-dir plugin they do not enable). It pins no gap open: the Gmail send tool reaches Kit alone, whose work needs it and which holds it behind the mail gate, and Ledger, career, learnclaw and the reader are refused it. The calendar writer's deny on every agent but Kit has a canary of its own.

**Limits of Grok Bot itself, for the same comparison.** Its rules are a prompt checked by a review model, so it trusts the model to follow them. A site signed in by one Bot is reachable by all Bots. It has no separate spend cap, and a busy routine can use a week of usage in a day. It is paid only.

**Sources for Grok Bot:** the [product page](https://grok.com/product/bot), the [changelog](https://grok.com/product/bot/changelog), and the guides [Grok Bot 101](https://grok.com/guides/bot/grok-bot-101), [Grok Bot for Admins](https://grok.com/guides/bot/grok-bot-for-admins), [Grok Bot for Work](https://grok.com/guides/bot/grok-bot-for-work) and [Giving Grok Bot a Voice](https://grok.com/guides/bot/giving-grok-bot-a-voice). Read on 2026-12-23.

**Rule.** A change that claims a new agent ability updates its row in this table in the same pull request. The row cites the OpenClaw docs page that bounds the ability and one real-turn proof: a committed canary that runs a real managed turn (such as `scripts/agent-canary/run.sh`), or a dated description of such a turn. A transcript from a live turn carries the owner's data, so it stays out of the repository (`docs/PRIVATE.md`).

---

## Further reading

- `docs/runbook.md` - host-config patches, cron recreation, backups
- `defaults/agents/*/workspace/` - the agent contracts
- [OpenClaw multi-agent routing](https://docs.openclaw.ai/concepts/multi-agent) and [channel routing](https://docs.openclaw.ai/channels/channel-routing)
- [OpenClaw skills](https://docs.openclaw.ai/tools/skills) and [system prompt](https://docs.openclaw.ai/concepts/system-prompt)
