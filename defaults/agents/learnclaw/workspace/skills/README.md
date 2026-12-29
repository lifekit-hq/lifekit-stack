# Learnclaw's workspace skills

The agent's allowlist is `agents.entries.learnclaw.skills` in the live `openclaw.json` (host state); a skill resolves when its `SKILL.md` is on a skill root the gateway reads (bundled, `<workspace>/skills/<name>/`, or `skills.load.extraDirs`).

## The declared set

| Skill | What learnclaw uses it for |
| --- | --- |
| `learning-record` | Reading the artefact record with its projections computed now, appending one row per artefact step, moving a topic on In-progress or Solid, and applying a session-goal or track change the owner said yes to. The only vault write learnclaw has. |
| `leetcode-daily` | The daily LeetCode problem: the cron's pick and send, recording a problem done or skipped, and the weekly solved count Kit's check-in reads. Writes only through `learning-record`. |
| `learnharness` | Reading the LearnHarness learning record (sessions, answers, thinking, confidence, knowledge graph) from the synced copy at `~/.life-state/learnharness/data`. Read-only; LearnHarness's own skill, unedited. |

All three are rows of `scripts/skills/manifest.yaml`, installed into this workspace by `scripts/ensure-skills.sh` on every deploy. `learnharness` is fetched from upstream (amosblomqvist/learnharness) at a pinned commit and checked file by file; it is never copied into this repo or edited. `learning-record` and `leetcode-daily` are vendored in this repo (`skills/learning-record/`, `skills/leetcode-daily/`). `scripts/ensure-agents.sh` installs `AGENTS.md`, `SOUL.md`, `IDENTITY.md` and this file (learnclaw's row in `scripts/agents/manifest.yaml`).

## Check

```bash
# Run inside the gateway container.
openclaw skills --agent learnclaw list       # learning-record, leetcode-daily and learnharness should read ready
```
