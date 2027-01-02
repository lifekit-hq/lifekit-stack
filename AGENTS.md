# lifekit-stack

## What this is

A reference deployment of a personal-AI stack: a bash bootstrap and Docker Compose that run
[OpenClaw](https://openclaw.ai/) and [lifekit](https://github.com/lifekit-hq/lifekit) with
parameterized workspace skills on a VPS (reference: arm64, 15.6 GiB RAM, Debian 13, Tailscale-only,
loopback binds, and two Funnel paths on 443, for learn-mcp and memory-mcp). Its maintainer is Denys; the release line is
pre-1.0 (v0.x).

## Commands

```bash
pre-commit run --all-files                 # THE local gate: exactly what CI's lint job runs
python3 -m venv .venv && .venv/bin/pip install --quiet -r requirements.txt
.venv/bin/python -m pytest compose/container-exporter/tests compose/learn-mcp/tests compose/memory-mcp/tests compose/errors-report/tests compose/bugsink/tests scripts/quota-share/tests scripts/ops-report/tests scripts/tests   # the CI tests job
(cd compose/notify-relay && npm ci --ignore-scripts && node --test)   # notify-relay renderer + route tests (CI runs them in the image its Dockerfile names)
(cd scripts/guard && node --test)          # guard hook + installer tests (CI runs them in node:22-trixie-slim)
bash scripts/check-doc-drift.sh            # README <-> compose service-count parity
```

The full suite (the pytest, notify-relay and guard jobs above) runs on GitHub-hosted CI, in
`ci.yml`'s `ubuntu-latest` jobs, not on the VPS. A heavy local run (the full pytest suite, a
container build) takes one of the two heavy slots of `scripts/nm-heavy-slot.sh <command>`
(`/srv/lifekit-stack/scripts/nm-heavy-slot.sh` on lifekit-vps); at most 2 run at once on the box.

Deploy is not a laptop command. Every merge to `main` deploys through CI workflows on the VPS
deploy runner. `deploy.yml` runs `deploy.sh` (`git reset --hard` to the commit CI passed on)
for the platform, identity and edge, as the `lifekit` account. OpenClaw deploys in its own workflow,
`deploy-openclaw.yml`, which runs `scripts/deploy-openclaw.sh` after CI passes: its checks (Ledger
persona, cron, skill and agent declarations, persona layers, Kit's vault pages, the gateway relay key,
the contract check of the `openclaw` project) run on every merge, and its seven phases only when an
OpenClaw path changed since OpenClaw's own last green deploy (`refs/lifekit/last-deployed`, path list
`scripts/lib/openclaw-paths.sh`, runbook "Path-gated OpenClaw deploys"). So an OpenClaw failure turns
only that run red. wger, learn-mcp, memory-mcp, bugsink (the error tracker and its door) and reminder-bot each deploy in their own workflow
(`deploy-<project>.yml`, one reusable `deploy-project.yml`) through `scripts/deploy-project.sh
<project>`: a GitHub-hosted job diffs the project's files (`scripts/lib/deployed-projects.json`,
"deploys") against that workflow's last green run, and only a change starts the VPS job, so a failure
turns only that project's run red (runbook "Per-project deploys"). One host lock keeps the deploy
scripts from overlapping. Manual paths: `workflow_dispatch` on CI (deploys the platform, OpenClaw's
every phase and every project) or on a workflow (always deploys it), or `scripts/deploy.sh`,
`scripts/deploy-openclaw.sh` and `scripts/deploy-project.sh <project>` on the VPS, which are idempotent.
Host-level changes use the `denys` account (sudo); see `docs/stack-reference.md` "VPS users".

## Where truth lives

- Domain words: [CONTEXT.md](CONTEXT.md).
- Compose projects (`compose/` holds `compose`; `openclaw/`, `identity/`, `edge/` and `reminder-bot`
  are their own projects on the VPS): the observability stack, the OpenClaw gateway, Logto and the
  tailnet sign-in gate. Grafana reads provisioning at startup only, so provisioning changes need a
  `deploy.sh` reload after merge. Any other service that reads a mounted config file only at start
  names it in its `lifekit.config-files` label, and the deploy recreates the service when that file changes.
- `scripts/`: `deploy.sh` (idempotent redeploy of the platform, identity and edge; sources
  `lib/deploy-common.sh`), `deploy-openclaw.sh` (OpenClaw's phases and checks, same library),
  `deploy-project.sh` (one project's deploy, same library), `bootstrap-vps.sh`, `check-doc-drift.sh`, `host-firewall.sh` (nftables,
  runbook "Host firewall (nftables)"), `docker-builder-gc.sh` and `tmp-scratch-policy.sh` (both need
  an operator step, see the runbook), `memory-audit/`, `quota-share/` (read-only report; see its
  README), `identity/` (scripted Logto admin), `ledger-persona/`.
- `skills/`: system workspace skills, copied as they are; each is one row of `scripts/skills/manifest.yaml`. Never personal data.
  `defaults/`: agent workspace defaults (the AGENTS.md contract, modules.yaml, openclaw config).
- Runbooks and specs: [docs/runbook.md](docs/runbook.md), [docs/platform-contract.md](docs/platform-contract.md),
  [docs/secrets.md](docs/secrets.md), [docs/secrets-runbook.md](docs/secrets-runbook.md),
  [docs/openclaw-agent-design.md](docs/openclaw-agent-design.md), [docs/message-format.md](docs/message-format.md)
  (the one owner-notification wire format), [docs/PRIVATE.md](docs/PRIVATE.md) (read before committing).
- The live OpenClaw config (`/srv/openclaw/config/openclaw.json`) has two halves. Platform keys
  (logging, diagnostics, plugin enables, auth rate limit, memory search, inbound hooks, each Telegram
  account's `botToken` as a `${VAR}` or SOPS reference) live in `compose/openclaw-gateway/platform.patch.json`.
  `deploy-openclaw.sh` compares it with the live file and applies it with `openclaw config patch` only when a
  key differs. The personal half (`agents.entries`, channels, auth profiles, MCP tokens) is host state,
  hand-edited and kept off the box by the nightly backup's `openclaw-backup` archive (runbook
  "Off-box backup (R2)"; the old config mirror repo is retired); a change that needs it ships as an
  operator step in the PR description. Check keys against the installed schema (`openclaw config
  schema` inside the gateway), not only the docs.
- The agent fleet's design is `docs/openclaw-agent-design.md`. Cron jobs live in the gateway store
  (`cron add`/`edit`), not in the config file; agents are removed with `openclaw agents delete <id>`.
- Official plugins the image does not ship (e.g. diagnostics exporters, the searxng search provider) get
  core capabilities only as a trusted install in the state dir, which the deploy makes at the core
  version for each one in `compose/openclaw-gateway/state-plugins.txt`. A copy baked into the image or
  loaded via `plugins.load.paths` loads untrusted and silently gets nothing.

## Held paths

No path holds a merge. Only a merge that runs a destructive migration waits for the owner's click
(the rule in the Gotchas below).

## Gotchas

- Deploys hang off push to `main`, not off a release. The VPS tracks `main` continuously; release
  PRs and tags are for the template consumers.
- The release workflows sign in as the `lifekit-release-bot` GitHub App (`RELEASE_APP_ID` variable,
  `RELEASE_APP_PRIVATE_KEY` secret), never `GITHUB_TOKEN`: its pushes fire no workflows, so a release
  PR would never get its checks. The weekly release runs Mondays 00:07 UTC.
- Docker images are not built per pull request (the runner is the production VPS). hadolint lints
  every Dockerfile on every PR, and the images build at deploy. The one exception is
  `.github/workflows/openclaw-rehearsal.yml`, which rehearses the gateway image against a copy of live
  state (`scripts/rehearse-openclaw-bump.sh`) and is not a required check.
- Only the jobs that need the box run on its two self-hosted runners (`deploy`, `secrets-gateway-decrypt`,
  `data-flow`, `agent-canary`). Every other job runs on GitHub-hosted runners. A job main's deploy waits
  on asks for `lifekit-deploy`, the deploy runner's one label; every other one asks for `self-hosted`,
  so pull request jobs never fill the deploy runner (runbook "Runner lanes", `test_runner_lanes.py`).
- hadolint runs at `--failure-threshold error`. Its accepted warning backlog (DL3006, DL4006, DL3016,
  DL3042) prints but does not block; revisit it rather than loosen the threshold.
- lifekit-vps is production: no daemon restart, no data or volume deletion, and no pruning outside the
  installed prune timer.
- A proof never reaches the owner's chat. Prove an automation or a turn on the live gateway with
  `scripts/openclaw-proof.sh row|turn`, never a forced `cron run` of a live row or a turn in an agent's own
  session; the gateway's `openclaw` refuses those (exit 77) and holds back every delivery of a proof
  (runbook "Proof runs").
- Green pull requests merge themselves, except one that runs a destructive migration: it waits for
  the owner's click. A red pull request never merges without the owner's explicit
  waiver. Dependabot bumps wait for a person: a major or a 0.x minor gets the label `major`, and
  routine bumps merge themselves once the required checks pass. The auto-merge drill (one revert and
  redeploy of a merged routine bump) has run here; the Hold job of the caller `.github/workflows/dependabot-auto-merge.yml`
  sets `AUTO_MERGE` to true, Allow auto-merge is on, and a patch or minor merges itself once the required checks pass (Pre-commit, Gitleaks, the three Tests jobs, Standard and the CodeQL alerts gate). Main's ruleset requires those checks by their exact names, so a rename of any of them updates the ruleset in the same change, or every pull request waits on a check that no longer reports.
  Main has a merge queue: a green pull request goes into it and merges only once the required checks pass on main plus the pull requests ahead of it, in CI's `merge_group` run (runbook "Merge queue", with its undo). `scripts/tests/test_merge_queue.py` holds the required names and fails a rename, or a required job that does not run on a merge group.
  Dependabot proposes Docker Hub images only. An update of an image in `.github/dependabot-hold.txt` (wger and PowerSync
  migrate their database on start; a Python base update is a Python version jump CI does not test) never merges itself: the Hold job labels it `held` (runbook "Updating held images").
- Personal-AI discussions touch personal data. Treat details others share in issues with discretion,
  and keep names, IDs, schedules and account details out of the repo: skills hold no personal values.
