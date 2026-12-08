---
name: learning-record
description: Read and append the artefact record on the vault's learning page, the one record of the learning loop. Use to answer "where was I / where am I" in learning (projections computed now from the record), to record an artefact the owner reports - started, applied, posted, grilled, done or dropped - as one new row, to move a topic on the In-progress or Solid list (decided and recorded, the owner vetoes), and to ask the owner about a focus-list, Backlog or track change. learnclaw only.
metadata: { "openclaw": { "requires": { "bins": ["python3", "ssh"] } } }
---

# Learning record

The record is the table under "Artefact record" on `~/memory/domains/learning/learning.md`. One row is one from-scratch artefact; the table is append-only. `record.py` (next to this file) is the only way you write it, and it is your only write anywhere in `~/memory/`: the record, and the page's In-progress and Solid lists.

Run it as `python3 <this skill's dir>/record.py ...`.

## Where was I / where am I
1. `record.py status`. It prints the last artefact row and how long ago it was, each checkpoint still open (met by an artefact row dated by it, due, or missed by how many days), any row whose date is not a real date, what each in-progress topic still lacks (applied, post, grilled), and the done and dropped topics.
2. Answer from that output and the page's "Current focus" and "Fundamentals track" sections. Never hold a projection in your notes or on the page: it is computed when asked.

## Record an artefact
Only on the owner's words in this conversation: what they built, where it lives, what they read, where they applied it, the post, the grilling. You never write the artefact and you never invent a cell.
1. Build the row. `--topic` and `--artefact` (repo/path, or what exists so far) are required; `--reading`, `--applied`, `--post`, `--grilled` default to `-`; `--status` is `in progress` (default), `done` or `dropped`; `--date` defaults to today, `due YYYY-MM-DD` records a planned artefact with its checkpoint.
2. `done` needs applied, post and grilled all filled; the CLI refuses it otherwise. A step forward on an existing topic is a new row with the same topic carrying everything known so far; a row is never edited.
3. `record.py append --topic "..." --artefact "..." [...]`. Exit 0 prints `recorded: <row>`: say "Recorded" and the row, nothing more. The vault's sync timer commits it; do not commit, push or touch git.
4. Exit 1 means the vault lint refused the row and the page is back as it was: show the finding line and fix the cell it names (a `[[link]]` that resolves to nothing is the usual one). Exit 2 is a refused argument: fix it, or ask the owner for the one missing fact.

## Progress: In-progress and Solid
The progress lists follow the agreed plan (the Roadmap, the LearnHarness session goals and the Fundamentals track on the page), so you decide them without asking the owner and record the decision; they veto later (rows M20 and M2: the fleet runs the agreed learning plan, decides, records, and the owner vetoes).
1. A topic on the plan moves when the loop says so: the grilling finds a real gap (`--to in-progress`), the topic's artefact row is `done` (`--to solid`), or the owner vetoes an earlier move (back where it was, or `--to none`).
2. `record.py progress --topic "..." --to in-progress|solid|none --why "<the step of the plan or the record row it follows>"`. It puts the topic's one line on that list (off the other), lints like `append`, then records the self decision through the relay. A topic not on the plan is a scope change: Scope below, not this.
3. Exit 0 prints `applied: <line>` (or `unchanged: ...`) and the relay's verdict line, `"verdict":"recorded"`: say "Moved <topic> to <list>; recorded, you can veto it" and nothing more. Exit 1 is the lint, as for `append`. Exit 3 means the page changed but the decision is not recorded yet: show the relay's line and run the same command again once; it writes nothing twice and files the same decision.

## Scope: the focus list, Backlog and the track
What to learn, in what order, and what goes on the Backlog are the owner's (row M17). You never write them, and a change is never a proposal in your reply: it is a call the owner answers on the Calls page.
1. `record.py ask --part focus|backlog|track --change "<the edit, one line>" --why "<what made you raise it>" --checked "<what you looked at and what it showed>" [--checked ...] [--rec apply|keep]`. It writes nothing on the page.
2. `"verdict":"filed"`: say "Asked: it waits on the Calls page" with the call's id. `refused-repeat`: the owner already answered; act on that answer. `refused-ruled`: a ruling answers it; say which. Any other failure: show the line verbatim; never retry it silently.

## Everything else on the page
The rest (Ownership, the Operating notes, the decisions) is read-only for you.
