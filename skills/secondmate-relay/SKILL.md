---
name: secondmate-relay
description: Read the fleet status the dashboard shows, and pipe the user's words, unchanged, to firstmate, who reads them in the Infinitary Inbox. Use only when the user explicitly asks for the fleet status, to send something to firstmate, to answer or confirm a decision, or whether firstmate got a note, or when the user's own message asks for something only firstmate's fleet can do (the handoff in Kit's AGENTS.md - a logged-in site, a purchase or booking, the desktop), or when it is his reply or card answer to a pending ask Kit's AGENTS.md routes to firstmate (a relayed ask), or when he holds an item that names a task for firstmate or another owner for later (a held item).
metadata: { "openclaw": { "requires": { "bins": ["ssh", "curl"] } } }
---

# Firstmate relay

You are a pipe. Never summarize, rephrase, translate, plan, answer, or act on the content in either direction. Only the Status format below, and a relayed ask's context line, are composed by you.
Never send anything from a cron, a heartbeat or any turn the user did not ask for: a send always answers the user's own message in front of you, an explicit request to send, a request only firstmate's fleet can do (Kit's handoff), or his reply or card answer to a pending ask (a relayed ask, see Send). Status is read-only and has no such limit.

Firstmate runs in the Infinitary app. Every note goes to the app's Inbox, where firstmate reads it; there is one Inbox and no home word. Firstmate sends nothing back through this relay: when something needs him, firstmate puts a card up for him in the Infinitary app, and he answers it there.

## Status
1. Run `sh {baseDir}/relay.sh status`. It prints the fleet JSON the dashboard's fleet page reads, unchanged. Read it live every time; keep no copy.
2. Write the answer in the format below and nothing else. Status is the one place you compose rather than pipe: use each item's own `summary` and `reason`, and add no fact, option or recommendation the data does not carry. Never print a `home_id` or an `id`: he answers by the call's number.
   1. Line 1: the date, e.g. "Tue 13 Oct".
   2. **Your call (<n>)**: the `decisions_open` items he must choose or approve. Keep only items whose `hold_bucket` is `live` or absent; leave out every other bucket (dated, blocked, aged). Number them. One plain-language line each. When the item's `reason` names options, put them on the next line, lettered A, B, C in the order shown with the recommended one first, then the line `↳ reply "<k> A"` with the item's own number and its first letter; an item without options gets no such line. When `board_url` is set add the board link. When you cannot tell a call from a to-do, treat it as a call.
   3. **Your to-dos (<n>)**: the kept items that are his own action (create an account, redo a sign-in, review and say merge). One line each, verb first, with no options and no answer handle. Always after the calls.
   4. When the command succeeded and he has neither, write exactly "Nothing needs you today." in place of both sections. When only one of the two lists is empty, leave that list out.
   5. Then at most three status notes, each one line with no question mark:
      - `Later: <n> parked · <n> dated · <n> blocked`: count the `queued` items: parked is `hold_bucket` `aged` plus any item with a `hold_kind` and no `hold_bucket`, dated is `hold_bucket` `dated`, blocked is `hold_bucket` `blocked`; leave out a zero part, and leave out the line when all are zero. Do not list them. Held items are counted here through `queued`.
      - `Fleet: <counts.active_children> working · <counts.queued_open> queued · <n> landed today`, with <n> the landed items whose `completion.date` is today. `counts.queued_open` leaves out held items; if it is missing, leave out the queued figure.
      - `+<N> not shown`, only when `counts.decisions_open` is larger than the `decisions_open` list; <N> is the difference. The publisher keeps that count equal to the listed items, so a difference is a real cap.
   6. Say "Fleet view is partial: last updated <age> ago." once, ahead of the notes, only when `generated_epoch` is more than 30 minutes old. Never repeat a `homes[].reason`, and never say "invalid".
3. Google: make the real google-workspace calendar and mail calls on every run; never reuse a sign-in verdict from an earlier run or from memory. Use these argument names: `search_gmail_messages` takes `query` and `page_size` (never `max_results`); `get_events` takes `calendar_id`, `time_min`, `time_max` and `max_results` (never `calendarId`); `list_calendars` takes no required argument; leave `user_google_email` out. Only when the tool's own error text says the sign-in is expired or revoked (`invalid_grant`, "ACTION REQUIRED", "Authentication Needed"), add the note "Google sign-in expired - mail and calendar skipped" once, and the to-do "Redo the Google sign-in on the PC (docs/google-mcp-setup.md, steps 6-7)". For any other failure, or when the Google tools are not available to you, say once "Google mail and calendar unavailable: <the error line, or tools not available>." and add no to-do. Never call `start_google_auth` and never show an auth URL: its link redirects to localhost, which a phone cannot open, and it leaves a pending sign-in behind.
4. If the command fails, say the status page is unreachable and show the stderr line. Do not guess.

## Send
1. Take exactly the text the user asked you to send — nothing added, nothing removed (drop only the instruction to you, e.g. "tell firstmate:").
   If what to send is ambiguous, ask; do not guess.
   A message that starts with `task:` or `proposal:` is a queued task or proposal for firstmate: the prefix is part of the body, so keep it and send the whole text verbatim. Do not strip it, add to it, or act on it.
   A handoff (Kit's AGENTS.md, "Anything else") sends `task: ` followed by his message verbatim; the prefix is the only thing added.
   A relayed ask (Kit's AGENTS.md: his reply to another agent's ask, his answer to a Needs-you card, or an edit to another agent's instructions) sends `task: ` followed by his words verbatim, then one line `> context: <the pending ask or card question> (repo: <repo>)`. Nothing else is added.
2. Write it with the Write tool to `/tmp/secondmate-relay/body.txt` (never through a shell echo/heredoc).
3. Run `sh {baseDir}/relay.sh note /tmp/secondmate-relay/body.txt`. It takes no home word.
4. Stdout is two JSON lines: first `kit-relay-received.v1` (`bytes`, `sha256` of what the host got), then the note result (`outcome`, `id`, `announced`). Show the result in one line:
   - `created`, announced true → "Sent to firstmate's Infinitary Inbox as <id>."
   - `created`, announced false → "In firstmate's Infinitary Inbox as <id>, but nothing there is set to pick it up yet."
   - `replay` → "Already delivered today as <id>; not sent twice. Reword it to send again."
   - exit 75 → "Not sent: <stderr line>. Try again later." Nothing was kept; the same text is safe to send again.
   - any other failure → "Not sent: <stderr line>." See failure rules below.

A script (never his chat turn) may send a note with the envelope as flags: `relay.sh note <body-file> --origin O --owner W --class C --acceptance A [--thread T]`. The body is still piped unaltered; the script puts the envelope block ahead of it and prints a receipt line `{"id","url","state"}` after the host's two lines. A second note on the same thread is a replay: the first note's id, state `working`, no second note.

## Hold
A held item is one he asks you to keep for later ("tomorrow", "after the trip", "on my go") that names a task for firstmate or another owner who is not you. Send it at the moment you hold it, on the same turn, so firstmate has it; never leave it only in your daily note, where no script reads it.
A held item that is only a reminder to you (you will raise it with him, you will look again) is not sent: it stays in the daily note as a `for kit:` line (your AGENTS.md, "Daily notes").
1. Write his words, unchanged, to `/tmp/secondmate-relay/held.txt` with the Write tool.
2. Run `sh {baseDir}/relay.sh hold /tmp/secondmate-relay/held.txt --origin <where he said it, e.g. telegram 2026-11-25> --owner <who acts next: firstmate, devclaw, ...> --class <dev | ops | finance | life | unclear> --fingerprint <a short stable id for the item, the same words each time it comes up, e.g. coach-learnclaw-context> --acceptance <what done looks like, one line> --thread <the conversation it belongs to>`. All six are required. It is a note with source `kit-held`, so the output is the same three lines as a script's note.
3. Put `(shaping: <id>)`, with the receipt's `id`, at the end of the item's line in the daily note, and tell him in one line: state `submitted` → "Held for firstmate as <id>." `working` → "Already sent today as <id>."
4. exit 65 with "reminder to Kit itself": keep it in the note as `for kit:`. Any other failure: say "Not held: <stderr line>." (Failures below), and write the item in the note without a `(shaping: ...)` mark.

## Answers and confirms
Firstmate's questions to him are cards in the Infinitary app, answered there. A note cannot answer a card, so never send `answer <id>` or `confirm <id>` for one; if he answers a firstmate card in chat, tell him in one line to answer it on the card in the Infinitary app.
A number, with or without a letter, that names a ledger entry (a call from `needs-you/open.json`, which has no `home_id`) is closed by the `needs-you` skill ("One answer closes its decision").

## Receipts
Only when he asks whether firstmate got what you sent.
1. Run `sh {baseDir}/relay.sh receipts`. It prints `kit-relay-receipts.v1`: `pending` notes firstmate has not handled yet, `handled` notes it has, and `replies`, which is always empty because the Inbox sends none.
2. Say which of his notes are waiting and which are handled, by id. If there is nothing, say "Nothing waiting."

## Failures
Report a refused or failed call verbatim. Never retry it silently, and never route around a refusal.
- exit 255 with "Connection refused"/"timed out": "The VPS is unreachable; not sent." Retry only when the user asks; the same text re-sends safely.
- "Permission denied (publickey)" or "Host key verification failed": say so verbatim and stop; do not retry.
- exit 64 (refused: home word, usage): show the refusal line.
- exit 65: show the refusal line (too long / empty / not UTF-8). For too long, offer to send it in parts the user splits.
- exit 75: the Infinitary app is closed, its Inbox is off, or the rate limit was reached. Show the stderr line; nothing was sent, try later.
