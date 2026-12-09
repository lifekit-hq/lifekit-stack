# skills/

Two kinds of skills live here:

**System skills** (committed to this repo) — wiring skills that are part of the stack itself, not personal content. They encode how OpenClaw interacts with the deployed modules.

**Personal skills** (not committed) — your personal vocabulary, routines, and preferences. These stay on disk and get rsynced to the VPS at deploy time.

## System skills

Every system skill but `lifekit-router` is one row of [`scripts/skills/manifest.yaml`](../scripts/skills/manifest.yaml) (its agents, source, files and any pinned fetch or setup): `scripts/ensure-skills.sh` installs them all on every deploy, and `deploy.sh`'s skill check fails the deploy when a live skill drifts from its row (`docs/runbook.md`, "Skill declarations check"). A new skill is a directory here plus its row; allowlists stay host state.

| Skill | Purpose |
|---|---|
| `lifekit-router` | Route every user intent to the right capability module using `~/memory/system/modules.yaml`. Not used by Kit, which routes by its own `AGENTS.md` and hands logged-in sites, purchases or bookings, and desktop work to firstmate |
| `secondmate-relay` | Kit pipes the user's words, unchanged, to the captain inbox of the main firstmate (`firstmate`) or the VPS second mate (`fm-vps`, the default) and shows its replies unchanged, through the host's `kit-relay` forced command (`scripts/kit-relay/`); `relay.sh status` reads the fleet JSON the dashboard's fleet page uses (`lifekit-dashboard:8080/api/fleet`), read-only. Declared for kit's workspace; kit's skill allowlist is an operator patch (`docs/runbook.md`, "Kit's second-mate relay") |
| `workout-log` | Kit logs a gym session from one typed or spoken line through the `workout-claw` CLI baked into the gateway image (spaces in names, kg/lb, uneven sets), confirms it in one line read back from `workout-claw summary`, and answers "what did I do last <lift>"; `wger.py` writes Kit's `routines/gym.json` into wger as a routine, fills its nutrition plan and profile, mirrors each logged session into wger's workout logs (workout-claw stays the record) and reads those logs back, with the token from the gateway secrets (`docs/runbook.md`, "Kit and wger"). Declared for kit's workspace; the allowlist is an operator step (`docs/runbook.md`, "Kit's workout log") |
| `video-eval` | One intake judge for videos, asking adoption first: a YouTube or Instagram link (or a video file) the owner sends Kit, or one firstmate or a scout files from the host (`scripts/video-eval.sh`), is queued on the shared `job-queue`. When the owner's PC is on, the queue's runner fetches it through the PC: YouTube captions first, else the audio, transcribed locally with the image's `whisper`. Kit then judges it in one pass against the versioned rubric (`rubric.md`). The rubric covers what it is, its claims and how they hold, what in it we could adopt for the owner's goals, what adopting it takes and an adopt / accept / park / drop verdict with a reason code; claim-check is a mode of it. A Kit item gets a three-line answer, other producers poll `status`. Reports and the append-only index stay in `~/.life-state/intake/` on the VPS, never published, and a repeat answers with its earlier verdict. Declared for kit's workspace; kit's allowlist and the goals file are operator steps (`docs/runbook.md`, "Video evaluation") |
| `learning-record` | learnclaw's one write path into the vault: `record.py status` computes the learning loop's projections (last artefact, checkpoints met by an artefact row, due or missed, what each open topic lacks) from the artefact record on `domains/learning/learning.md` at read time, and `record.py append` adds one row, runs the vault's own lint on the page and puts it back on any finding; it never commits. `record.py progress` moves a topic on the page's In-progress or Solid list the same way and records it as a self decision through the kit-relay `decide` verb; `record.py ask` files a focus-list, Backlog or track change as a call for the owner. Declared for learnclaw's workspace; the agent and its allowlist are operator steps (`docs/runbook.md`, "learnclaw (the learning loop)") |
| `needs-you` | kit's needs-you ledger writer: `needs_you.py open` and `close` take an exclusive lock on the ledger, replace `open.json` whole, only ever append to `closed.jsonl` and print a receipt, so two writers cannot overwrite each other. Declared for kit's workspace; the allowlist and the live `AGENTS.md` merge are operator steps (`docs/runbook.md`, "Kit's needs-you decisions and the daily digest") |
| `job-queue` | The shared, typed queue for work that waits for an egress the server lacks (today the owner's PC through the yt-tunnel relay; configured by `LIFEKIT_EGRESS_PROXY`): one private file per job, deduplicated per key, run one job at a time by the queue itself (a runner the gateway's long-lived `jobq.py launcher` starts when the gate of kit's `job-queue-drain` cron row claims a job whose egress answers; kit's turn only answers from the finished run's output), with bounded attempts and exactly one answer per job. It is also the fleet store: items carry a type and a pipeline stage, and record-only kinds are kept for their owners to claim and never run. Declared for the gateway's shared skills dir; its drain cron row is `job-queue-drain` in `scripts/cron/manifest.yaml` (`docs/runbook.md`, "Shared job queue") |
| `youtube-transcript` | Plain-text captions of a YouTube video so an agent can summarize it, fetched with a pinned yt-dlp through an SSH SOCKS tunnel to the owner's PC (YouTube refuses the VPS IP); answers `transcript unavailable - the PC is off` when the PC is off. Tunnel unit: `scripts/yt-tunnel/`; declared for the gateway's shared skills dir with its pinned yt-dlp (`docs/runbook.md`, "YouTube transcripts through the PC"). Its `media.py` (the egress fetch, captions, `.vtt` to text, the yt-dlp downloads and whisper) is shared: `video-eval` imports it |

## Personal skills (v0.x)

## Why

`lifekit-stack` ships the *infrastructure layer* — Docker Compose for OpenClaw + lifekit-curator, the host bootstrap script, the deploy script. Workspace skills are *personal content*: they encode how you specifically want your agent to behave, your specific vocabulary, your scheduled routines, your domain interests. Bundling them in the public template would either:

- Bake one person's preferences into a "shared default" that doesn't fit anyone else, or
- Force every skill to be parameterized via Jinja2 templates (the wizard / parameterization work that's on the deferred-polish list — see `~/.life/system/lifekit-stack-execution-plan.md`).

So in v0.x, **your skills live at `~/.openclaw/workspace/skills/` on your laptop** and get `rsync`'d to the VPS at deploy time. They're never committed to git.

## How to get your skills onto the VPS

From your laptop, once after `scripts/bootstrap-vps.sh` finishes:

```bash
rsync -av --delete \
  ~/.openclaw/workspace/skills/ \
  <vps-tailscale-name>:/srv/openclaw/workspace/skills/
```

Then on the VPS, restart the gateway so it picks up the new skill manifest:

```bash
docker compose -p openclaw -f compose/openclaw/docker-compose.yml --env-file /srv/lifekit-secrets/stack.env \
  restart openclaw-gateway
```

## What's coming later

When the wizard (`lifekit init-stack`) ships, this directory will hold **parameterized neutral skills** — `{{ user.name }}` substitutions, defaults for everything personal. Users will pick which skills to enable via the wizard; the wizard renders the templates with their values, lands the result in `/srv/openclaw/workspace/skills/`.

See `docs/customizing-skills.md` for the eventual convention.

For now: skills stay on disk. Repo stays clean.
