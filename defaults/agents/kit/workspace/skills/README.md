# Kit's workspace skills

Skills are NOT vendored in this repo. They are installed at deploy time via the OpenClaw CLI, which puts each skill's `SKILL.md` into `<workspace>/skills/<skill-name>/` automatically.

## CLI tools

`life-state` is not a skill: its skill entry is disabled and Kit runs it as a CLI (routing in `AGENTS.md`). It must be on the gateway's PATH: the gateway image bakes it in at the version pinned in `compose/openclaw-gateway/package.json`. On a host outside the image, install it globally:

```bash
npm install -g life-state
```

## Adding more skills

A third-party skill comes only from the pinned ClawHub list: a `clawhub:` row (`@owner/slug`, exact version) in `scripts/skills/manifest.yaml`, which the deploy verifies, installs and pins. `security.installPolicy` blocks every other `openclaw skills install`, so Kit proposes a skill instead of installing it. A skill the repo itself ships is a directory under `skills/` plus its row.

## Naming

OpenClaw skill discovery is **flat** under `skills/` — no nested category directories. Use hyphen-prefix conventions to group related skills if needed (e.g. `health-workout-log`, `health-life-state`).
