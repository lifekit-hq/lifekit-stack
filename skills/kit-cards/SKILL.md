---
name: kit-cards
description: Keep the morning brief's deadlines and done or snooze answers, and check any Kit message's shape. Use when the owner says "done <item>" or "snooze <item>" about a brief item, in the today brief run (its facts come from card.py brief), and before sending any message to the owner. A tap `callback_data: ny:` (the Decide button) belongs to the `needs-you` skill. kit only.
metadata: { "openclaw": { "requires": { "bins": ["python3"] } } }
---

# Kit's messages

The morning brief is one rich Markdown message with a few folded sections;
the brief verb of `card.py` filters its facts (the deadlines file, what an earlier brief
already showed) and the run writes the words. Any Kit message to the owner stays
within 10 visible lines and opens with its answer, never with what you are about
to do.

## "done <item>" or "snooze <item>"

The owner says it in chat about an item of the brief's Do list (deadline or mail).
Do it with your own file tools, no `exec`, and reply in one short line:

1. Find the item in `state/brief-do.json` (`{"date", "items": [{"id", "text", "due"}]}`,
   the Do items of the latest brief; a mail's id starts with "m-"). Ask which one only
   when two fit.
2. `done`: remove the entry from `state/deadlines.json` and add
   `"<id>@<due>": "<today, YYYY-MM-DD>"` under `ticked` in `state/brief-ticked.json`
   (a mail has no due date, so its key is its id alone). A ticked item never returns.
3. `snooze`: add `"<id>@<due>": "<tomorrow, YYYY-MM-DD>"` under `snoozed` in the same
   file; the item is hidden until that day. Leave `deadlines.json` as it is.
4. Keep the file's other keys and entries as they are: it is `{"ticked": {...}, "snoozed": {...}}`.
   The brief verb drops ticks older than 90 days and snoozes already over.

## Decide button: `callback_data: ny:decide`

The owner pressed the brief's or the digest's Decide button. The `needs-you` skill's
"The digest and the Decide turn" applies; nothing here handles it.

## Shape check

`python3 /home/node/.openclaw/agents/kit/workspace/skills/kit-cards/card.py check --text '<message>'` prints each fault of a message and exits 1
when it has any. A multi-line message goes on the one command line with each line break written `\n`; the lines inside a `<details>` section are folded shut in Telegram and do not count, its `<summary>` does.

Your reply to the owner's own message is also checked when you finish it: a fault, more than 10 lines, or more than 75 words (a folded `<details>` body counts) when they did not ask for "detail", "deep dive" or "why" sends it back once with the faults named. Write it again in the shape, with no word about the check; only the rewrite reaches the owner.
