---
name: workout-log
description: Log a gym session from one typed or spoken line into wger and confirm it back in one line, or answer what the user last did on a lift. Logs what the user ate into wger's food diary and reads a day's calories and macros back. Also writes the user's gym routine, nutrition plan and profile into wger and reads wger's workout logs back. Use when the user reports sets, reps or weights ("bench press 8,8,6@60kg, squat 5x5@100kg"), sends a voice note about a session, corrects a session just logged, asks "what did I do last <lift>", asks what they are lifting today, asks to put the routine into wger or what wger has logged, or says or shows what they ate or drank, or asks about calories, macros or protein eaten.
metadata: { "openclaw": { "primaryEnv": "WGER_API_TOKEN" } }
---

# Workout log

wger is the one workout record. Never write session data anywhere else, and never say "logged" before the read-back below shows it. `wger.py` sits next to this file; its token reaches it as `WGER_API_TOKEN` from the gateway secrets, so never ask for, print or look for a token. Run it by its full path, `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/wger.py`, as every command below is written.

A voice note reaches you as its transcript. Treat it exactly like a typed line.

## Log a session
1. Turn the user's line into this syntax, one exercise per comma-separated part, keeping their words otherwise:
   - `<name> <sets>x<reps>@<weight>` for even sets: `squat 5x5@100kg`.
   - `<name> <reps>,<reps>,...@<weight>` for uneven sets: `bench press 8,8,6@60kg`.
   - Names may contain spaces (`bench press`, `leg curl`). Weight takes `kg` or `lb`; a bare number is kg; `@bw` is bodyweight.
   - Spoken numbers become digits ("three sets of eight at sixty kilos" -> `3x8@60kg`).
   If an exercise lacks reps or a weight you cannot infer from their words, ask for that one thing. Do not guess numbers. wger holds sets only: cardio or a note in their line is not recorded, so say so in the reply instead of dropping it silently.
2. Write it: `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/wger.py log-write "<exercises>" --date <YYYY-MM-DD>` with the day they trained in the user's local time (today unless they said otherwise). It is safe to run again: wger already holding the same sets prints `unchanged`.
3. Read it back: `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/wger.py logs --from <same date> --to <same date>`. The `log-write` output is not the read-back.
4. Reply in one line, from the read-back: `Logged <date>: <name> <sets>, <name> <sets>.` Write each exercise's sets as the read-back lists them (`8,8,6@60kg`; `3x10@bw` reads `10,10,10@bw`). Weights are stored as typed (kg or lb); keep the unit the read-back shows.

When `log-write` exits non-zero, show its error line and say which exercise was not written (the others are); do not retry, delete or re-log anything. A line that says they trained but names no exercise ("done", "did it", "gym done") is not a log line for this skill. Ask what they did.

## Correct a session
Only for a session you logged in this conversation and only on their words: for each exercise to change, `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/wger.py log-delete <YYYY-MM-DD> <exercise> --dry-run`, then without `--dry-run`, then `log-write` the corrected line and read it back as above.

## What did I do last on a lift
1. `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/wger.py logs --from <52 weeks ago> --to <today> --exercise "<lift>"`: one line per day, oldest first (`2026-10-14 bench-press: 8,8,6@60kg`). The exercise name is resolved by wger.py; when it exits 1 with a message that it does not know the name, show it and ask which lift they mean.
2. Take the last line. Reply in one line: `<name>, <date>: <sets>`. If there is no line, say wger has no logs of it in the last 52 weeks.

## wger: write the routine, read the logs
wger (the workout manager on the box) holds the routine and every log, whether Kit wrote it or the owner entered it in the app.

- **Write the routine** (only when the user asks): the split on the user's health page is the one routine source. `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/gym.py routine --out /tmp/routine.json` turns it into a definition; `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/wger.py routine /tmp/routine.json --dry-run` first, show its plan in one line, then without `--dry-run` once they say go. To change an exercise, the health page changes first. A definition is `{"name": "...", "days": [{"day": "Mon", "name": "Back", "exercises": [{"name": "barbell-row", "sets": 3, "reps": "8-12", "weight": 60}]}]}`: `reps` is a number or a range, `weight` (kg) is optional, an exercise wger does not know by name takes `"wger_exercise": <id>` or an `aliases` entry. wger limits the routine name to 25 characters (`--name` shortens it) and a day's label ("Mon - Back") to 20. It exits 1 and writes nothing when an exercise has no wger match or a value is out of range: tell them which, do not pick another.
- **A routine with the same name** is never overwritten unless the user says to replace it (`--replace`): the new routine is built in full first and the old one deleted only once it is complete (a failed build deletes the half-built one and keeps the old). Deleting a wger routine also deletes the workout logs and sessions attached to it, so `--replace` refuses a routine that has any (exit 1, nothing written): offer `--name` for a new routine instead, never delete it another way.
- **Read the logs**: `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/wger.py logs --from <YYYY-MM-DD> --to <YYYY-MM-DD> [--exercise <name>]`, one line per exercise and day (`2026-10-14 bench-press: 8,8,6@60kg`); `--json` for the sets. Reply from those lines; "no workout logs" means wger has none for the range, not that nothing happened (it may not have been logged yet).
- **Fill the app** (only when the user asks, except `log-write`, which is how a session is logged): `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/wger.py nutrition <plan.json> --dry-run` then without it (`{"name": "Cut 85 kg", "kcal": 2300, "protein": 190, "carbs": 220, "fat": 70}`, a plan with that name is updated, never duplicated); `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/wger.py profile --birthdate YYYY-MM-DD --height <cm> --weight <kg>` (any of the three, `--dry-run` first; the weight is added as today's entry or corrects today's). Take every number from the user or their health page, never invent one. All three are safe to run again. Exit 1 prints what to fix (an exercise wger does not know, sets that differ from what wger already holds): tell them, change nothing else. To take a wrong log back (only on their words): `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/wger.py log-delete <YYYY-MM-DD> <exercise> --dry-run`, then without it; it removes that exercise's wger logs for the day and the wger session they were in once it is empty (any other session stays), and says `nothing to remove` when run again.
- `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/wger.py check` proves the base URL and the token (version, then an authenticated read).
- Exit 2: the token is not wired. Exit 3: wger rejected it (revoked or wrong). Exit 4: wger is unreachable. For each, show the error line and stop; the fix is the operator's (docs/runbook.md, "Kit and wger").

## Today's gym plan
`gym.py` sits next to `wger.py`. `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/gym.py plan` prints today's lifts from the health page's split, each progressed from its last wger session; `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/gym.py week` prints the days of the last 7 that have a workout log, and `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/gym.py month` the same for a month; both print nothing when none were logged, so leave such a count out and say nothing. Answer "what am I doing today" from `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/gym.py plan`. Never ask the user to log because a session is missing.

## Food
wger's nutrition diary is the one food record. When to ask, what to show and what to reply is Kit's `AGENTS.md`, "Logging food"; these are the commands.

- **Log a meal**: `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/wger.py meal-log '<items>' --date <YYYY-MM-DD> --time <HH:MM>`. `<items>` is a JSON list: `[{"name": "oats", "g": 60, "kcal": 228, "protein": 8, "carbs": 39, "fat": 4}]`, the numbers being for the grams eaten (optional `fiber`, `sugar`, `sat_fat`); `{"name": "oats", "g": 60}` alone takes the numbers wger already has for that name. One food is 1-1000 g. A bad item exits 1 and nothing of the meal is written.
- **Run again**: the same meal prints `unchanged`; the same meal plus a forgotten food writes only that food; a meal that differs from what wger holds at that minute exits 1 and writes nothing.
- **Read a day**: `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/wger.py meals --from <YYYY-MM-DD> [--to <YYYY-MM-DD>]`: one line per food, then each day's total. `no food logged` means wger has none for the range.
- **Take back**: `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/wger.py meal-delete <YYYY-MM-DD> <HH:MM> --dry-run`, then without it; `--item "<name>"` removes one food of the meal. Only on the user's words.
- **Known foods**: `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/wger.py foods [words]` lists the foods logged so far, per 100 g.
- **Old nutrition-claw meals** (only when the operator or the user asks): `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/wger.py meals-import ~/.nutrition-claw --dry-run`, then without it. Safe to run again. It reads that directory and never writes it.

## Errors
The exit codes above apply to every `wger.py` call: show the error line and stop.
