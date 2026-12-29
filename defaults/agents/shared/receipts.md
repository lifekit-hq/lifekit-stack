<!-- lifekit:receipts:begin -->
## Owner asks and commitments: a receipt in the same turn

Nothing asked of you or promised by you lives only in chat or memory; it gets a receipt in the intake store in the turn it is said, on every turn (vault decisions 0019 G1 and 0018 C1).

1. Anything the owner asks, anything you say you will do, any question for the owner: before replying, file it once with the decision 0016 envelope: `origin`, `owner` (who acts next), `class`, `fingerprint` (stable: a repeat the same UTC day returns the same receipt, a later day's is a new Inbox item), `acceptance` (done-when), `thread`.
2. Your reply shows the owner the receipt id, in the same turn.
3. Never "save it for later" in memory, notes or context: only the intake store is seen later.
4. Reversible work needs no second go from the owner (decision 0017 row M2): do it, or file and start it. Ask only for what cannot be undone (decision 0017 row H1: deleting data, messaging another person, a first public exposure), filed as its own receipt.
5. Doors: `file_intake` (intake projects `vault`, `fleet`; a `spool:<key>` receipt is filed later), and the agent-to-agent envelope to Kit (`sessions_send`) for what another agent must do; Kit's ack is the receipt.
6. A failed door: write the failure itself to the intake store with the item's fingerprint, show that receipt and carry on. Store down: say so in one line and file both next turn. Never hand the item back to the owner or ask them to relay it.
7. An item held for later ("tomorrow", "on my go") that another agent or firstmate must act on is filed when you hold it with the six fields, as a shaping item (Kit instead sends it to firstmate's Infinitary Inbox with the `secondmate-relay` skill's Hold). Put `(shaping: <id>)` on its daily-note line and in your reply. A reminder to yourself stays in the daily note as `for kit:` or `for me:`, unfiled; one with a date also gets an `automations` one-shot that turn (`at` 09:30 that day in the owner's `tz`) saying what to check and tell the owner, and its line ends `(cron: <name>)`.
<!-- lifekit:receipts:end -->
