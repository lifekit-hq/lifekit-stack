# Customizing skills

A workspace skill is a `SKILL.md` file (plus optional helpers) that OpenClaw discovers and routes intent to. In `lifekit-stack`, the skills this repo ships are system skills: wiring that belongs to the stack, with no personal data in it.

## File layout per skill

```
skills/<skill-name>/
├── SKILL.md            # the prompt
├── README.md           # what this skill does and what it expects
└── (optional helpers)  # scripts, data files, etc.
```

The files are copied as they are. `scripts/ensure-skills.sh` copies each declared skill's files into the gateway's state directory on every deploy; nothing renders them first, so `SKILL.md` holds plain text.

## Declaring a skill

Every skill is one row of [`scripts/skills/manifest.yaml`](../scripts/skills/manifest.yaml): its agent, its source directory, its files and any pinned fetch or setup step. `scripts/skills/reconcile.py --check` is the read-only check the deploy runs, and it goes red when a live skill drifts from its row. An agent's tool allowlist is host state and is not in the manifest; `docs/runbook.md` ("Skill declarations check") says how the check reads it.

## Personal values

Keep personal values out of the repo. Do not write a personal value into `SKILL.md`. Personal data belongs on the host, outside this repository.

## Adding a new skill

1. **Pick a name.** Kebab-case. Examples: `gym-buddy`, `book-tracker`, `expense-logger`.

2. **Create the directory:**

   ```bash
   mkdir -p skills/your-skill/
   ```

3. **Write `SKILL.md` and `README.md`.** The README says what the skill does and what it reads.

4. **Add its row** to `scripts/skills/manifest.yaml`, then run `python3 scripts/skills/reconcile.py --check` to confirm the row matches the repo.

5. **Audit against `PRIVATE.md`.** Run:

   ```bash
   gitleaks detect --source skills/your-skill/
   ```

6. **Open a PR** with `feat(skills): add your-skill` as the commit subject.

## OpenClaw skill conventions

This repo's skill rows sit on top of OpenClaw's own skill model. For the underlying primitives (how OpenClaw discovers, scopes and routes skills), see [OpenClaw's docs](https://docs.openclaw.ai/).
