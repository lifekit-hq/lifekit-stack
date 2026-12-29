---
name: secondmate-relay
description: Pipe the user's words, unchanged, to firstmate, who reads them in the Infinitary Inbox. Use only when the user explicitly asks to send something to firstmate, to answer or confirm a decision, or whether firstmate got a note, or when the user's own message asks for something only firstmate's fleet can do (the handoff in Kit's AGENTS.md - a logged-in site, a purchase or booking or the desktop - when the owner's PC is not connected or cannot do it), or when it is his reply or card answer to a pending ask Kit's AGENTS.md routes to firstmate (a relayed ask), or when he holds an item that names a task for firstmate or another owner for later (a held item), or when he says "remember this" or asks to remember something for the long term (a remember line), or when his ask needs a ClawHub skill that is not on the pinned list (a skill proposal), or when he asks whether firstmate or Infinitary is running or to start or restart it.
metadata: { "openclaw": { "requires": { "bins": ["ssh"] } } }
---

# Firstmate relay

You are a pipe. Never summarize, rephrase, translate, plan, answer, or act on the content in either direction. A relayed ask's context line is the only text you compose.
Never send anything from a cron, a heartbeat or any turn the user did not ask for, except the one fault note a `kit-cards` card (the today brief or needs-you digest) sends when a source failed (`kit-cards` `python3 /home/node/.openclaw/agents/kit/workspace/skills/kit-cards/card.py fault`, then `sh /home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh note secondmate-relay/body.txt`): a send always answers the user's own message in front of you, an explicit request to send, a request only firstmate's fleet can do (Kit's handoff), or his reply or card answer to a pending ask (a relayed ask, see Send).

Firstmate runs in the Infinitary app. Every note goes to the app's Inbox, where firstmate reads it; there is one Inbox and no home word. Firstmate sends nothing back through this relay: when something needs him, firstmate puts a card up for him in the Infinitary app, and he answers it there.

## Send
1. Take exactly the text the user asked you to send — nothing added, nothing removed (drop only the instruction to you, e.g. "tell firstmate:").
   If what to send is ambiguous, ask; do not guess.
   A message that starts with `task:` or `proposal:` is a queued task or proposal for firstmate: the prefix is part of the body, so keep it and send the whole text verbatim. Do not strip it, add to it, or act on it.
   A remember line (he says "remember this", "remember that ..." or asks to keep a fact, decision or preference for the long term) sends `remember: ` followed by his words verbatim; the prefix is the only thing added. The vault is written only by Infinitary's memory tasks, so never say it is written to the vault: say it was sent. exit 75: tell him it was not sent and keep the line in the daily note as `- [ ] for kit: resend remember: <words>` so it is not lost.
   A handoff (Kit's AGENTS.md, "Anything else") sends `task: ` followed by his message verbatim; the prefix is the only thing added.
   A relayed ask (Kit's AGENTS.md: his reply to another agent's ask, his answer to a Needs-you card, or an edit to another agent's instructions) sends `task: ` followed by his words verbatim, then one line `> context: <the pending ask or card question> (repo: <repo>)`. Nothing else is added.
   A skill proposal (his ask needs a ClawHub skill that is not on the pinned list; Kit's AGENTS.md, "Links, repos and tools") is a relayed ask whose context line is `> context: proposed skill @owner/slug@version`; never install the skill.
2. Write it with the Write tool to `secondmate-relay/body.txt` in your workspace (never through a shell echo/heredoc).
3. Run `sh /home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh note secondmate-relay/body.txt`, with that relative path (any other path asks the owner first). It takes no home word.
4. Stdout is two JSON lines: first `kit-relay-received.v1` (`bytes`, `sha256` of what the host got), then the note result (`outcome`, `id`, `announced`). Show the result in one line:
   - `created`, announced true → "Sent to firstmate's Infinitary Inbox as <id>."
   - `created`, announced false → "In firstmate's Infinitary Inbox as <id>, but nothing there is set to pick it up yet."
   - `replay` → "Already delivered today as <id>; not sent twice. Reword it to send again."
   - exit 75 → "Not sent: <stderr line>. Try again later." Nothing was kept; the same text is safe to send again.
   - any other failure → "Not sent: <stderr line>." See failure rules below.

A script (never his chat turn) may send a note with the envelope as flags after the body file: `--origin`, `--owner`, `--class`, `--acceptance` and an optional `--thread`. The body is still piped unaltered; the script puts the envelope block ahead of it and prints a receipt line `{"id","url","state"}` after the host's two lines. A second note on the same thread is a replay: the first note's id, state `working`, no second note.

## Hold
A held item is one he asks you to keep for later ("tomorrow", "after the trip", "on my go") that names a task for firstmate or another owner who is not you. Send it at the moment you hold it, on the same turn, so firstmate has it; never leave it only in your daily note, where no script reads it.
A held item that is only a reminder to you (you will raise it with him, you will look again) is not sent: it stays in the daily note as a `for kit:` line (your AGENTS.md, "Daily notes").
1. Write his words, unchanged, to `secondmate-relay/held.txt` in your workspace with the Write tool.
2. Run `sh /home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh hold secondmate-relay/held.txt --origin <where he said it, e.g. telegram 2026-11-25> --owner <who acts next: firstmate, devclaw, ...> --class <dev | ops | finance | life | unclear> --fingerprint <a short stable id for the item, the same words each time it comes up, e.g. coach-learnclaw-context> --acceptance <what done looks like, one line> --thread <the conversation it belongs to>`. All six are required. It is a note with source `kit-held`, so the output is the same three lines as a script's note.
3. Put `(shaping: <id>)`, with the receipt's `id`, at the end of the item's line in the daily note, and tell him in one line: state `submitted` → "Held for firstmate as <id>." `working` → "Already sent today as <id>."
4. exit 65 with "reminder to Kit itself": keep it in the note as `for kit:`. Any other failure: say "Not held: <stderr line>." (Failures below), and write the item in the note without a `(shaping: ...)` mark.

## Answers and confirms
Firstmate's questions to him are cards in the Infinitary app, answered there. A note cannot answer a card, so never send `answer <id>` or `confirm <id>` for one; if he answers a firstmate card in chat, tell him in one line to answer it on the card in the Infinitary app.
A number, with or without a letter, that names a ledger entry (a call from `needs-you/open.json`, which has no `home_id`) is closed by the `needs-you` skill ("One answer closes its decision").

## Receipts
Only when he asks whether firstmate got what you sent.
1. Run `sh /home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh receipts`. It prints `kit-relay-receipts.v1`: `pending` notes firstmate has not handled yet, `handled` notes it has, and `replies`, which is always empty because the Inbox sends none.
2. Say which of his notes are waiting and which are handled, by id. If there is nothing, say "Nothing waiting."

## Steps
A read that sends nothing, so a cron may run it: the monthly lens review runs `sh /home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh steps` for the fleet's closed steps, last month and the month before (`sh /home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh steps 2026-10` names another month). It prints one `kit-relay-steps.v1` line; the review's own message says how to word it. Never run it to answer a note or a card.

## Day
A read that sends nothing: the evening journal's prefill (lens.py day) runs `sh /home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh day` for the fleet floor, the cards the owner answered today and the fleet's changes merged today (`sh /home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh day 2026-12-26` names another day). It prints one `kit-relay-day.v1` line. Never run it to answer a note or a card.

## App
Whether the Infinitary app firstmate runs in is up, and the host's keepalive on demand. Run it when he asks whether firstmate or Infinitary is running, or asks to start or restart it, and once after a call fails with exit 75 saying Infinitary is not open or did not answer.
1. `sh /home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh app status` prints `lifekit-app-status.v1` in TOON, one `key: value` per line: `unit` (`active` is running; `gone` means the app took its service away), `since`, `boot_start` (`on`: it starts at boot), `app` (`connected` when ready, `stopped`), `door` (`answers`, `silent` since `door_silent_since`, or `unread`). Say in one line whether it runs and answers, and since when.
2. `sh /home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh app restart` starts a stopped app, turns its boot start back on, and restarts one only while its door is silent; it never restarts one that answers. It prints `lifekit-app-restart.v1`: `steps[N]:` (what it did: `enable`, `start`, `restart`; `steps[0]:` is nothing), `reason`, and the status after, indented under `status:`. Say what it did in one line, from `steps` and `reason`.
3. A start or restart ends firstmate's work in flight, so say so after either. Never run `app restart` from a cron or heartbeat, or twice for one failure.
4. After a failed note: when `steps` names `start` or `restart`, send the same note once more (a replay if it already arrived); otherwise report both answers.
- exit 69: it ought to run and nothing the keepalive may do starts it; show `reason`, which needs him on the host.

## Failures
Report a refused or failed call verbatim. Never retry it silently, and never route around a refusal. The one retry is App's: once, after `app restart` started the app.
- exit 255 with "Connection refused"/"timed out": "The VPS is unreachable; not sent." Retry only when the user asks; the same text re-sends safely.
- "Permission denied (publickey)" or "Host key verification failed": say so verbatim and stop; do not retry.
- exit 64 (refused: home word, usage): show the refusal line.
- exit 65: show the refusal line (too long / empty / not UTF-8). For too long, offer to send it in parts the user splits.
- exit 75: the Infinitary app is closed, its Inbox is off, or the rate limit was reached. Show the stderr line; nothing was sent, try later. When it says Infinitary is not open or did not answer, run App's `app restart` first.
