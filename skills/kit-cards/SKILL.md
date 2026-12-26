---
name: kit-cards
description: Redraw the morning brief card when the owner taps one of its buttons, and build and check every Kit card's shape. Use when a message starts with "callback_data: brief:" (a tap on the today brief card: done, snooze, gym, plan, ny or back), and before sending any card with buttons. kit only.
metadata: { "openclaw": { "requires": { "bins": ["python3"] } } }
---

# Kit cards

A card is one short Telegram message with inline buttons: at most 10 lines, no
working notes, no fault lines, at most 3 buttons per row, every callback value at
most 62 bytes. `card.py` builds a card and refuses one that breaks the shape, so
send what it prints and nothing of your own.

## A tap: `callback_data: brief:<verb>[:<id>]`

The owner pressed a button on the morning brief. Do exactly this, in order:

1. Run `python3 {baseDir}/card.py tap '<the whole callback_data value>'` (one command, the value
   in single quotes). It saves the tap (a done tick is kept for 90 days, a snooze until tomorrow) and prints
   one JSON line.
2. When the line has `"stale": true` or `"unchanged": true`, reply with its `answer` and stop.
3. Otherwise call the `message` tool with `action: "edit"`, `channel: "telegram"`,
   `chatId`, `messageId`, `content` and `presentation` taken as they are from the line
   (an edit has no copy of the old keyboard, so the whole `presentation` goes with it;
   a line with no `presentation` leaves the buttons off).
4. Reply with `NO_REPLY` and nothing else: the card is the answer.

Verbs: `ny` opens the decisions the digest joined to the card (its buttons are `ny:` taps, which the `needs-you` skill handles), `done:<id>` ticks the item (a ticked item never returns), `snooze:<id>` hides
it until tomorrow, `gym` shows the workout, `plan` shows the day's timed blocks and
`back` returns to the card. A command that exits non-zero printed why on stderr: reply
with that one line.

## Shape check

`python3 {baseDir}/card.py check --text '<message>'` prints each fault of a message and exits 1
when it has any. Any Kit message to the owner stays within 10 lines and opens with its
answer, never with what you are about to do.
