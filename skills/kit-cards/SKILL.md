---
name: kit-cards
description: Redraw a Kit card when the owner taps one of its buttons, and build and check every Kit card's shape. Use when a message starts with "callback_data: brief:", "callback_data: sun:", "callback_data: chk:", "callback_data: jrn:" or "callback_data: ai:" (a tap on the morning brief, Sunday review, goal check-in, journal or AI brief card), and before sending any card with buttons. kit only.
metadata: { "openclaw": { "requires": { "bins": ["python3"] } } }
---

# Kit cards

A card is one short Telegram message with inline buttons: at most 10 lines, no
working notes, no fault lines, at most 3 buttons per row, every callback value at
most 62 bytes. `card.py` builds a card and refuses one that breaks the shape, so
send what it prints and nothing of your own.

## A tap: `callback_data: <card>:<verb>...`

The owner pressed a button on one of Kit's cards: `brief:` the morning brief, `sun:` the Sunday review, `chk:` the goal check-in, `jrn:` the evening journal, `ai:` the AI brief. Do exactly this, in order:

1. Run `python3 /home/node/.openclaw/agents/kit/workspace/skills/kit-cards/card.py tap '<the whole callback_data value>'` (one command, the value
   in single quotes). It saves the tap (a done tick is kept for 90 days, a snooze until tomorrow) and prints
   one JSON line.
2. When the line has `"stale": true` or `"unchanged": true`, reply with its `answer` and stop.
3. Otherwise call the `message` tool with `action: "edit"`, `channel: "telegram"`,
   `target`, `chatId`, `messageId`, `content` and `presentation` taken as they are from the line
   (an edit has no copy of the old keyboard, so the whole `presentation` goes with it;
   a line with no `presentation` leaves the buttons off).
4. Reply with `NO_REPLY` and nothing else: the card is the answer.

Verbs: `ny` opens the decisions the digest joined to the card (its buttons are `ny:` taps, which the `needs-you` skill handles), `done:<id>` ticks the item (a ticked item never returns), `snooze:<id>` hides
it until tomorrow, `gym` shows the workout, `plan` shows the day's timed blocks and
`earlier` lists what the brief held back because an earlier brief showed it, and `back` returns to the card. The other cards' buttons open a detail (Shopping list, Journal,
Experiments, Past weeks, a topic's items) or close the card (Skip tonight); their values end in a
4-character token, and a tap on an older card of the same kind answers "stale" and changes nothing. A command that exits non-zero printed why on stderr: reply
with that one line.

## Shape check

`python3 /home/node/.openclaw/agents/kit/workspace/skills/kit-cards/card.py check --text '<message>'` prints each fault of a message and exits 1
when it has any. Any Kit message to the owner stays within 10 lines and opens with its
answer, never with what you are about to do.
