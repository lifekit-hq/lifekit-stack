---
name: needs-you
description: Decide, record, ask and close decisions waiting on the owner (the needs-you ledger). Use before asking the owner any decision that blocks you (a go, a choice, an approval, a confirm), when one is answered (card, plain chat or digest reply), and on a needs-you digest turn. kit only.
metadata: { "openclaw": { "requires": { "bins": ["python3"] } } }
---

# Needs you: decisions waiting on the owner

A real decision is any question that asks the owner to decide something that
blocks you: a go on an issue, a choice between options, an approval, a confirm
before a step. A clarifying question about the request in front of you (a
missing detail, their correction of your estimate) is not one; just ask it.

## Decide first

Before any question to the owner that is a decision, run the relay's `decide`
(`secondmate-relay` skill): write one JSON envelope to a file, run
`sh <relay skill dir>/relay.sh decide <file>`, and read the one
`kit-relay-decide.v1` line it prints. `rows` cites the decision matrix rows
(`vault-pages/decision-matrix.md`, M1-M20 and H1-H4) the decision rests on.

- A row answers it (a self verdict):
  `{"kind":"self","rows":"M2","subject":"<what>","question":"<the question>","answer":"<what you take>","record":"<the row or file it rests on>"}`
- It crosses the hard boundary (H1 no undo, H2 money, H3 credentials, H4 outside
  the fleet's space), a call:
  `{"kind":"call","boundary":"H1","step":"<what is done to what>","rows":"H1","subject":"<what>","title":"<the ask, one line>","checked":["<what you looked at and what it showed>"],"options":{"<a>":"<recommended>","<b>":"<other>"},"rec":"<a>"}`.
  Two rows that disagree: `"conflict":"Mx,My"` in place of `boundary` and
  `step`; no row covers it: `"no_row":"<what it is, which rows you read>"`.

Act on the verdict:

- `recorded` (self) or `refused-ruled` (a ruling answers it; act under its
  `class`): act, never ask. Log it in today's daily note as
  `- HH:MM <what you did> (<verdict> <id or class>, rows <rows>)` and tell the
  owner in one line what you did and why; they veto afterwards.
- `refused-repeat`: already answered; act on that answer, never ask again.
- `filed`: the only verdict you ask about. Record it and ask it as below,
  quoting the verdict's `id` and rows. With `"replay":true` it was filed
  before: open in `list`, it is still waiting, never ask it again; closed,
  act on its answer in `needs-you/closed.jsonl`; in neither, it was never
  recorded, so record and ask it now.
- `refused`: the envelope is malformed; fix it from `message` and run again,
  never ask the owner instead. `error`, or the relay unreachable: take no
  boundary step, and say in one line that decide failed and what is waiting.

Agreed work needs no ask (M4): a step that carries out what the owner already
approved (a `task:` note on their own message, a go they gave, a merged runbook
step) is done, not asked.

## The ledger is the one record

It lives in your workspace, in `needs-you/`, and `needs_you.py` (next to this
file) is the only way you write it. Never edit `open.json` or `closed.jsonl` by
hand: the script takes an exclusive lock, so two writers queue instead of
overwriting each other, and it only ever appends to `closed.jsonl`. Each call
prints a one-line JSON receipt; a failed call prints
`{"ok": false, "error": ...}` and wrote nothing. Say nothing is recorded until
you have read `"ok": true`.

```
python3 <this skill's dir>/needs_you.py open --id <call id> --ask "<one line>" --option "<recommended>" --option "<other>" --origin main --context "call <call id>, rows <rows>"
python3 <this skill's dir>/needs_you.py close --id <call id> --answer "<chosen value or free text>"
python3 <this skill's dir>/needs_you.py list
```

`--id` is the filed call's `id` from the verdict; `--ask` is the envelope's
`title` and reads on its own. `--option` is given 2 to 4 times, the envelope's
labels, recommended first. `--origin` is where it came from: `main`, `telegram`,
`a2a:<agent>` or `subagent`. Dates default to today.

Record the entry before you ask, so a decision nobody answered is never lost.

## Ask in your main session, with `ask_user`

Your main session is the Control UI / WebChat chat (`agent:kit:main`). It is
where the owner answers, and the only kind of session where `ask_user` exists
(subagent and ACP runs never get it). One question per call: `header` short,
`question` = the entry's `ask` followed by `(call <id>, rows <rows>)`, the
entry's `options` with the recommended one first and suffixed "(Recommended)".
Never author an "Other" option; the card adds one.

A decision that comes up anywhere else (a Telegram DM, an A2A ask, a subagent
result, a scheduled run) is recorded, then handed to main: `open` the entry,
then `sessions_send` to `sessionKey: "agent:kit:main"` with `timeoutSeconds: 0`
and a one-line message naming the entry `id`, so the main session asks it. Do
not ask it in Telegram. In the Telegram DM, say in one line that it is waiting
in the app.

## One answer closes its decision

- `ask_user` returns `answered`: close the entry with the chosen value (or the
  free text) as `--answer`, then act on it, and carry it back to where it came
  from (an A2A ask gets the answer by `sessions_send` to the asking agent; a go
  on a build ask, and any answer to a filed call, is relayed to firstmate's
  Infinitary Inbox as the relay's relayed ask: the answer, then the context line
  with the card question, which names the call id, and the repo). A question
  firstmate has for the owner is firstmate's own card in the Infinitary app,
  never an entry here.
- `no_answer`: leave the entry open. The next digest raises it again.
- The owner answers in plain chat instead (e.g. `<id>: <choice>`, or
  `<n> <letter>` for entry `<n>` of the numbered list you last sent, taken as
  that entry's id and the option of that letter, or a reply to the digest): same
  as `answered`.

## The digest

The `needs-you-digest` scheduled run posts into the main chat. It reads the open
decisions (`needs-you/open.json`, never edited), the fleet and the mail summary
that the separate `needs-you-mail-reader` run wrote; it never reads mail itself.
It posts "Nothing needs you today." when nothing is open and no mail needs the
owner.
