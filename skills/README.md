# skills/

Two kinds of skills live here:

**System skills** (committed to this repo) — wiring skills that are part of the stack itself, not personal content. They encode how OpenClaw interacts with the deployed modules.

**Personal skills** (not committed) — your personal vocabulary, routines, and preferences. These stay on disk and get rsynced to the VPS at deploy time.

## System skills

Every system skill is one row of [`scripts/skills/manifest.yaml`](../scripts/skills/manifest.yaml) (its agents, source, files and any pinned fetch or setup): `scripts/ensure-skills.sh` installs them all on every deploy, and `deploy.sh`'s skill check fails the deploy when a live skill drifts from its row (`docs/runbook.md`, "Skill declarations check"). A new skill is a directory here plus its row; allowlists stay host state.

| Skill | Purpose |
|---|---|
| `secondmate-relay` | Kit pipes the user's words, unchanged, to firstmate's Infinitary Inbox through the host's `kit-relay` forced command (`scripts/kit-relay/`). Declared for kit's workspace; kit's skill allowlist is an operator patch (`docs/runbook.md`, "Kit's relay to Infinitary") |
| `workout-log` | Kit logs a gym session from one typed or spoken line (spaces in names, kg/lb, uneven sets) into wger, the one workout record, confirms it in one line read back from wger, and answers "what did I do last <lift>"; `wger.py` writes the session as wger workout logs and reads them back, writes Kit's `routines/gym.json` into wger as a routine, fills its nutrition plan and profile, logs and reads meals in wger's food diary, with the token from the gateway secrets (`docs/runbook.md`, "Kit and wger"). Declared for kit's workspace; the allowlist is an operator step (`docs/runbook.md`, "Kit's workout log") |
| `video-eval` | One intake judge for ideas, links, notes and repos, asking adoption first. The judged report follows the versioned rubric (`rubric.md`): what it is, its claims and how they hold, what in it we could adopt for the owner's goals, what adopting it takes and an adopt / accept / park / drop verdict with a reason code; claim-check is a mode of it. Kit files what the owner sends. Video intake is retired: a YouTube or Instagram link, or a video file, gets the retired reply and nothing is queued. Reports and the append-only index stay in `~/.life-state/intake/` on the VPS, never published, and a repeat answers with its earlier verdict. Declared for kit's workspace; kit's allowlist and the goals file are operator steps (`docs/runbook.md`, "Video evaluation") |
| `kit-cards` | Kit's morning brief facts and Telegram cards: `card.py brief` filters the brief's deadlines and keeps what an earlier brief showed (the run writes the one Markdown message), `card.py` also builds the needs-you digest card, redraws it on a `callback_data: ny:*` tap and checks any message's shape; `cardshape.py` holds the shape rules the daily unrouted check imports. Declared for kit's workspace; the allowlist is an operator step (`docs/runbook.md`, "Kit's morning message") |
| `lens-replies` | Kit keeps the owner's `j:` journal lines (and answers to the evening journal prompt) under `## Journal` and their `floors:` lines under `## Floors` in its daily note, keeps experiments in `memory/experiments.md`, and answers a win or a slip; what it says is the Replies section of the vault lens page `concepts/gavin-cook-lens.md`, which the owner edits with no deploy. `lens.py` reads those lines back for the Sunday and monthly reviews. Declared for kit's workspace; the allowlist is an operator step (`docs/runbook.md`, "Kit's lens routines") |
| `learning-record` | learnclaw's one write path into the vault: `record.py status` computes the learning loop's projections (last artefact, checkpoints met by an artefact row, due or missed, what each open topic lacks) from the artefact record on `domains/learning/learning.md` at read time, and `record.py append` adds one row, runs the vault's own lint on the page and puts it back on any finding; it never commits. `record.py progress` moves a topic on the page's In-progress or Solid list the same way. A change to the LearnHarness session goals or their tracks is asked of the owner in chat, and once they say yes `record.py goal` (add, reword, move or drop a goal) and `record.py track` (add, rename or drop a track) apply it with the same lock and lint; a Backlog change has no command. Declared for learnclaw's workspace; the agent and its allowlist are operator steps (`docs/runbook.md`, "learnclaw (the learning loop)") |
| `needs-you` | kit's decision procedure (act or ask by reversibility, record, ask, close) and needs-you ledger writer: `needs_you.py open` and `close` take an exclusive lock on the ledger, replace `open.json` whole, only ever append to `closed.jsonl` and print a receipt, so two writers cannot overwrite each other. Declared for kit's workspace; the allowlist and the live `AGENTS.md` install are operator steps (`docs/runbook.md`, "Kit's needs-you decisions and the daily digest") |
| `youtube-transcript` | Plain-text captions of a YouTube video so an agent can summarize it, fetched with a pinned yt-dlp through an SSH SOCKS tunnel to the owner's PC (YouTube refuses the VPS IP); answers `transcript unavailable - the PC is off` when the PC is off. Tunnel unit: `scripts/yt-tunnel/`; declared for the gateway's shared skills dir with its pinned yt-dlp (`docs/runbook.md`, "YouTube transcripts through the PC"). Its `media.py` holds the egress fetch, captions, `.vtt` to text, the yt-dlp downloads and whisper |

## Personal skills (v0.x)

## Why

`lifekit-stack` ships the *infrastructure layer* — Docker Compose for OpenClaw + lifekit-curator, the host bootstrap script, the deploy script. Workspace skills are *personal content*: they encode how you specifically want your agent to behave, your specific vocabulary, your scheduled routines, your domain interests. Bundling them in the public template would either:

- Bake one person's preferences into a "shared default" that doesn't fit anyone else, or
- Force every skill to be parameterized via Jinja2 templates (parameterization, not built yet).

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
docker compose -p openclaw -f compose/openclaw/docker-compose.yml --env-file /srv/lifekit-secrets/env/openclaw.env \
  restart openclaw-gateway
```

## What's coming later

Parameterized neutral skills are not built yet. The plan is for this directory to hold templates with `{{ user.name }}` substitutions and defaults for everything personal, and for a render step to write each result into `/srv/openclaw/workspace/skills/`. No tool renders these templates today.

See `docs/customizing-skills.md` for the eventual convention.

For now: skills stay on disk. Repo stays clean.
