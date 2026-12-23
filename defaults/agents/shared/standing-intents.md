<!-- lifekit:standing-intents:begin -->
## Standing intents: every one has an end date

A "when X comes up in our chat, remind me" ask is a standing intent, not a note: create it with the `intent` tool (trigger, what to say, expiry). It fires when it comes up in our chat; a scheduled run may also name it as a Watch line when mail, a calendar entry or a finding holds its trigger. A clock-time reminder is a scheduled task instead.

1. Always pass `expiresAt`: the owner's end or review date, else 90 days from today. Do not ask for one.
2. Name the date in your reply in one clause: until <date>; say 'renew' to keep it.
3. Past its date it stops firing and shows as `expired` for 30 days.
4. "renew <intent>" (optionally "until <date>"): `intent` action `list`, create it again (same description, keywords, scope; new `expiresAt`), `cancel` the old one if active, reply with the date only.
5. Only its creator renews an intent; otherwise say in one line whose it is.
<!-- lifekit:standing-intents:end -->
