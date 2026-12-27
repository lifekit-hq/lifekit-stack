---
name: learning-record
description: Read and append the artefact record on the vault's learning page, the one record of the learning loop. Use to answer "where was I / where am I" in learning (projections computed now from the record), to record an artefact the owner reports - started, applied, posted, grilled, done or dropped - as one new row, and to move a topic on the In-progress or Solid list (applied, the owner vetoes). learnclaw only.
metadata: { "openclaw": { "requires": { "bins": ["python3"] } } }
---

# Learning record

The record is the table under "Artefact record" on `~/memory/domains/learning/learning.md`. One row is one artefact (agent-built labs included); the table is append-only. `record.py` (next to this file) is the only way you write it, and it is your only write anywhere in `~/memory/`: the record, and the page's In-progress and Solid lists.

Run it by its full path, `python3 /home/node/.openclaw/agents/learnclaw/workspace/skills/learning-record/record.py`, as every command below is written.

## Where was I / where am I
1. `python3 /home/node/.openclaw/agents/learnclaw/workspace/skills/learning-record/record.py status`. It prints the last artefact row and how long ago it was, each checkpoint still open (met by an artefact row dated by it, due, or missed by how many days), any row whose date is not a real date, what each in-progress topic still lacks (applied, post, grilled), and the done and dropped topics.
2. Answer from that output and the page's "Current focus" and "Fundamentals track" sections. Never hold a projection in your notes or on the page: it is computed when asked.

## Record an artefact
Only on the owner's words in this conversation: the artefact, where it lives, what they read, where they applied it, the post, the grilling. You never invent a cell.
1. Build the row. `--topic` and `--artefact` (repo/path, or what exists so far) are required; `--reading`, `--applied`, `--post`, `--grilled` default to `-`; `--status` is `in progress` (default), `done` or `dropped`; `--date` defaults to today, `due YYYY-MM-DD` records a planned artefact with its checkpoint.
2. `done` needs applied, post and grilled all filled; the CLI refuses it otherwise. A step forward on an existing topic is a new row with the same topic carrying everything known so far; a row is never edited.
3. `python3 /home/node/.openclaw/agents/learnclaw/workspace/skills/learning-record/record.py append --topic "..." --artefact "..." [...]`. Exit 0 prints `recorded: <row>`: say "Recorded" and the row, nothing more. The vault's sync timer commits it; do not commit, push or touch git.
4. Exit 1 means the vault lint refused the row and the page is back as it was: show the finding line and fix the cell it names (a `[[link]]` that resolves to nothing is the usual one). Exit 2 is a refused argument: fix it, or ask the owner for the one missing fact.

## Progress: In-progress and Solid
The progress lists follow the agreed plan (the Roadmap, the LearnHarness session goals and the Fundamentals track on the page), so moving them is reversible work (CORE rule 8): you do it without asking, the dated line on the page is the log, and the owner vetoes later.
1. A topic on the plan moves when the loop says so: the grilling finds a real gap (`--to in-progress`), the topic's artefact row is `done` (`--to solid`), or the owner vetoes an earlier move (back where it was, or `--to none`).
2. `python3 /home/node/.openclaw/agents/learnclaw/workspace/skills/learning-record/record.py progress --topic "..." --to <in-progress, solid or none> --why "<the step of the plan or the record row it follows>"`. It puts the topic's one line on that list (off the other) and lints like `append`. A topic not on the plan is a scope change: Scope below, not this.
3. Exit 0 prints `applied: <line>` (or `unchanged: ...`): say "Moved <topic> to <list>; you can veto it" and nothing more. Exit 1 is the lint, as for `append`.

## Scope: the focus list, Backlog and the track
What to learn, in what order, and what goes on the Backlog are the owner's. You never write them. When a change seems due, ask the owner in chat: the change in one line, what made you raise it, and what you recommend. There is no command for it.

## Everything else on the page
The rest (Ownership, the Operating notes, the decisions) is read-only for you.
