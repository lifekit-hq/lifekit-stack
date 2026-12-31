---
name: lens-replies
description: Keep the owner's journal lines, daily floors and experiments in Kit's notes, and answer their wins and slips the way their lens page says. Use when a message starts with "j:" or "floors:", answers tonight's evening journal prompt (an "ok" to its filled-in floors and journal draft included), says they are trying something ("trying creatine", "experiment: no phone in bed"), says keep, drop or adjust about an experiment, reports a win ("gym done", a solved problem, a goal step done), answers the morning brief's Step line ("solved", "done", "send") or reports a slip ("skipped", "missed", "failed", a zero day). kit only.
---

# Lens replies

What you say comes from the owner's lens page, never from this file. Read
`/home/node/memory/concepts/gavin-cook-lens.md` with `memory_get` (call it again
with `from` when it comes back cut short) and follow its "Replies" section. The
owner edits that page to change your words; speak it, and never fact-check it
back at them. Where to keep a line and its exact shape come from this file: the
Sunday and monthly reviews read them back with `lens.py`, so keep the headings
and the line shapes exactly.

Today is the owner's local date, and today's note is `memory/<YYYY-MM-DD>.md` in
your workspace. A note without the heading a line goes under gets the heading at
its end; a missing note is created. Keep everything else in the note.

## An answer to tonight's evening journal

Tonight's evening journal message in this chat comes filled in: a `Floors:` line
from what Kit's readers saw and a `Journal draft:` line. The owner's next reply
answers it with one message, and keeps both lines:

1. "ok", "yes", "looks right" or the like: keep the draft's sentence as the
   journal line and the message's Floors line as the floors line, as below.
2. A change: keep the message's lines with what they changed. A lane they name
   takes their word ("body y", "not fleet", "floors: i b" sets exactly those);
   words about the day replace the draft when they tell it ("no, it was a slow
   day at home") and follow it as a second sentence when they add to it ("ok,
   tired but good"). Their own words always win over the draft.
3. Write the journal line under `## Journal` and the floors line under
   `## Floors` exactly as the two sections below say, read the note back, and
   reply once, as the Replies section says for a journal line.

Only tonight's message is answered this way: on another day, or with no evening
journal message in the chat today, "ok" is an ordinary message.

## A journal line

A message starting with `j:`, or an answer to an evening journal prompt that
carries no draft.

1. Append it to today's note under the heading `## Journal`, as one line:
   `- HH:MM <their words>`, the `j:` taken off.
2. Read the note back. Only when the line is there, reply as the Replies section
   says for a journal line. When it is not, say it was not kept and why.

An answer to the journal prompt that also says which floors were hit ("Long day,
felt flat. floors: s b") keeps the floors part as a floors line below and the
rest as the journal line, with one reply.

## A floors line

A message starting with `floors:`, or the part of a journal answer that says
which of the day's floors were hit.

1. The lanes are the ones the lens page's "Floors" section names, in its order.
   Each word or letter they give names the lane it starts: `floors: s b` or
   `floors: study body`. `all` is every lane and `none` is no lane. A word or
   letter that starts no lane, or more than one, is not guessed: ask which lane,
   and keep nothing until they say.
2. Append one line to today's note under the heading `## Floors`:
   `- <lane> y, <lane> n, ...`, every lane of the page in its order, `y` for each
   lane they named and `n` for the rest. A second floors message the same day adds
   another line; the reviews count the day's last one, so it corrects the first.
3. Read the note back. Only when the line is there, reply as the Replies section
   says for a floors line, or for a journal line when it says nothing about
   floors. When it is not, say it was not kept and why.

## An experiment

A message saying they are trying something for a while: a supplement, an earlier
bedtime, no phone in bed.

1. Append one line to `memory/experiments.md` in your workspace (create it with
   the heading `# Experiments`):
   `- <today> | <what, in their words> | watch: <signal> | review: <date>`.
   The signal is the one they name, else the one the lens page's "Experiments"
   section gives for it, else `journal`. The review date is today plus the days
   that section gives, 21 when it gives none.
2. Read the file back. Only when the line is there, reply as the Replies section
   says for an experiment, or in one line with what and the review date. When it
   is not, say it was not kept and why.

## An experiment verdict

They say keep, drop or adjust about an experiment that has an open line in
`memory/experiments.md` (one with no verdict after its review date), often after
the Sunday review names it.

1. Add ` | keep <today>` or ` | drop <today>` to the end of its line. Adjust
   closes the line with ` | adjust <today>` and appends a new experiment line for
   the adjusted version, starting today.
2. When their words fit no open line, or more than one, ask which; change nothing.
3. Read the file back and reply in one line with what is kept.

## An answer to the morning brief's Step line

The brief's line 2 names the day's goal step, picked by `goal_step.py`, never by you. The owner's one-word reply answers the step the brief named that morning, and only on that day; on another day, or with no Step line in today's brief, the word is an ordinary message.

- `solved` (a LeetCode step): run `python3 /home/node/.openclaw/agents/learnclaw/workspace/skills/leetcode-daily/daily.py done <slug>`, the slug from the step's link (`leetcode.com/problems/<slug>/`), then reply as leetcode-daily's chat rules say: "Recorded" and the slug, with no quiz. Never record a problem the owner solved with help from a solution.
- `done` (a design step): run `python3 /home/node/.openclaw/agents/kit/workspace/skills/lens-replies/goal_step.py done-design` (it marks the design the brief named, the next undone one), then keep the interview floor the way "A floors line" says: append `- <lanes> ...` with the interview lane y and every other lane as the day's last Floors line already has it, or n. Reply as the lens page's Replies section says for a floors line.
- `done` (a referral step): same floors line; nothing else is recorded, since Kit cannot see the message the owner sent.
- `send` (an application step): the decision is the owner's, so the tool calls inside it ask nothing more. Pass their words through the relay as the secondmate-relay skill's Send section says for a relayed ask: the body is `task: ` followed by their words verbatim ("send"), then one line `> context: send the <company> application, <role>, drafted and marked ready to send in career-ops' tracker (repo: career-ops)`. The crew submits it after the owner signs in, as CAK-12 does; say "Sent to the crew" with the id, never that the application was submitted.

A step the owner does not answer sends nothing more: an application step repeats on the next application day, and the others do not.

## A win or a slip

Reply as the Replies section says, and write nothing. "Gym done" with no sets
named gets that reply, and the workout-log skill still asks what they did so the
session can be logged.

## The page cannot be read

A journal line and an experiment are still kept (an experiment with the signal
they named, else `journal`, and 21 days): reply that it is kept and that the lens
page could not be read. A floors line is not kept, since its lanes are on the
page: say so. A win or a slip gets one plain line without the lens.
