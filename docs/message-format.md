# Message format — the notification envelope

`notify-relay` is the only renderer of owner-facing notifications. Producers do not compose
strings: they `POST /notify` a small JSON envelope and the relay renders Telegram HTML. One
grammar, whichever producer is talking — the reader can tell who is speaking and whether to act.

The renderer is `compose/notify-relay/render.js` (pure, no I/O); its tests in
`compose/notify-relay/test/` are the executable form of this page. When they disagree, the tests
win and this page is wrong.

## The envelope (v1)

```json
{
  "level":    "act | wait | good | info",
  "source":   "devclaw",
  "subject":  "issue-819",
  "headline": "needs a decision",
  "body":     "Which hosts count as private? Artifactory and GitLab are unhandled.",
  "detail":   "optional long text — rendered collapsed",
  "action":   "decide(issue-819, artifactory)",
  "links":    [{ "text": "PR #820", "url": "https://github.com/..." }]
}
```

| Field | Required | Meaning |
| --- | --- | --- |
| `level` | yes | One of `act`, `wait`, `good`, `info` — see below. Nothing else encodes urgency. |
| `source` | yes | Who is talking: `devclaw`, `grafana`, an OpenClaw agent id. Short, stable, lowercase. At most 64. |
| `subject` | yes | What it is about: an issue, a task, a service. Short — it shares line 1. At most 128. |
| `headline` | yes | The one line that shows on a lock screen. Never truncated; at most 800, longer is rejected. |
| `body` | no | A paragraph of plain text. Shown in full, truncated after `detail`. |
| `detail` | no | Long text (a stack trace, a spec excerpt). Always collapsed; truncated first. |
| `action` | no | The command or decision the reader should take. Rendered for `act` and `wait` only. At most 400. |
| `links` | no | `[{ text, url }]`, at most 3 entries; `text` at most 100, `url` at most 500. Rendered as anchors on their own line; entries missing either key are dropped. |

`POST /notify` with any of the four required fields missing or empty, an unknown `level`, or a
field over its limit (counted after HTML escaping — rule 6), answers `400` with the problems listed
and sends nothing.

## Levels

The one question a phone notification must answer is **do I act, now?** `level` answers it.

| level | Glyph | Means | Reader does | `action` rendered? |
| --- | --- | --- | --- | --- |
| `act` | 🔴 | broken now | act now | yes |
| `wait` | 🟡 | waiting on you | act when you can | yes |
| `good` | 🟢 | recovered / finished | nothing | **never** |
| `info` | ▪️ | progress | nothing, ever | no |

A producer that cannot pick one of the four is over-notifying. There are no other levels.

## Rendering rules

1. **Line 1 stands alone.** It is all that shows on a lock screen:
   `<glyph> <b>source</b> · <b>subject</b> — headline`.
2. **`action` renders only for `act`/`wait`**, always last, always as `→ <code>…</code>` so it is
   tap-to-copy.
3. **`good` and `info` never render `action`**, even when the envelope supplies one. A resolved
   message must not tell the reader to fix something at 3am; the renderer enforces it so no
   producer has to.
4. **`detail` always renders inside `<blockquote expandable>`** — collapsed by default, tap to
   open. A stack trace costs one line until wanted.
5. **Every interpolated value is HTML-escaped** (`&` `<` `>`; `"` too inside `href`). Producers
   send plain text and never markup: a `TypeError: expected <str>` in an error body arrives as
   text, not as a rejected entity.
6. **Truncate before Telegram does.** Telegram caps a message at 4096 characters; the relay keeps
   3500 (`MAX_MSG_CHARS`) of headroom. The fields it never cuts are bounded instead: `source` 64,
   `subject` 128, `headline` 800, `action` 400, and at most 3 `links` with `text` 100 and `url` 500
   each — counted in characters after HTML escaping (`&` counts 5, `<` and `>` 4, `"` in a `url`
   6). `POST /notify` rejects an envelope over any of them with a 400 naming the field and its
   limit, and sends nothing; a headline is never silently cut. `detail` is truncated first, then
   `body`; together the limits leave room under the cap even with both emptied, so every accepted
   envelope renders to at most 3500. Cuts land on code-point boundaries and end with `…`.
7. `<code>` never contains another tag and blockquotes never nest (Telegram entity rules), so the
   renderer emits `action` and `detail` as escaped text only.

Block order: line 1, `body`, `detail`, `links`, `action`. Empty fields produce no line.

### Rendered examples

```html
🟡 <b>devclaw</b> · <b>issue-819</b> — needs a decision
Which hosts count as private? Artifactory and GitLab are unhandled.
<blockquote expandable>Spec 030 FR-005a names only npm.pkg.github.com…</blockquote>
→ <code>decide(issue-819, artifactory)</code>
```

```html
🔴 <b>grafana</b> · <b>devclaw</b> — is down
Not scraped for 3m — dead, crash-looping, or off lifekit-shared.
→ <code>docker compose -p devclaw up -d</code>
```

```html
🟢 <b>grafana</b> · <b>devclaw</b> — recovered after 5m
```

```html
🟢 <b>devclaw</b> · <b>issue-819</b> — closed, PR #820 merged
Nested .npmrc advisory shipped. 2 follow-ups filed.
<a href="https://github.com/...">PR #820</a>
```

Note what is absent from both `good` messages: no remediation, no repeated firing description.

## Transport

`POST /notify` on `notify-relay` (`http://notify-relay:8090/notify` inside the compose networks)
with `content-type: application/json`. `200 {"ok":true}` once Telegram accepted the message,
`400` for a bad envelope, `502` when Telegram refused it. The relay sends with
`parse_mode: "HTML"` and web-page previews disabled.

## The Grafana exemption

Grafana's alert rules (`compose/observability/grafana/provisioning/alerting/`) post to Telegram
**directly** and re-implement this grammar in the Go template of
`contact-points.yml.tmpl`. Routing them through the relay would let a dead relay swallow the critical
alarms — the reason they were wired direct in #133. This is a named
~40-line duplication, not an oversight: the template renders a firing alert as an `act` message
(`source` `grafana`, `subject` = the rule name, `headline` = the rule's `summary`, `body` = its
`description`) and a resolved one as a `good` message with no description and no remediation.
On the resolved line the `subject` is whatever identifies the alert that cleared: the `name` label
for the container rules, the `exported_job` label for the finance-sentry job-failure rule (one alert
per Hangfire job), the `repo` label for the weekly-release rule (one alert per repo), the `unit`
label for `host-timer-failed` (one alert per host timer), the `job` label for `scrape target is
down` (the only rule that fires per scrape target), and the rule name for every other rule. Those
five rule families are multi-series
and the notification policy groups by `alertname`, so a rule-name subject would render two
recoveries in one group as the same line; every other rule fires once, and its `job` label names
the exporter that produced the series rather than what the alert is about.
A NoData or Error evaluation carries no values and no series labels. A rule whose `noDataState` or
`execErrState` is `Alerting` sends it with the rule's summary and description, and the alerting UI
shows them for every rule. So a value read in either is guarded:
`{{ if $values.B }}{{ humanizeDuration $values.B.Value }}{{ else }}(no value){{ end }}`.
Unguarded, Grafana keeps the raw template or prints `%!f(<nil>)`. An annotation that reads a series
label is guarded whole on the label it names, and says instead that its query failed or returned no series:
`{{ if $labels.name -}} ... {{- else }}the container healthcheck query failed or returned no series{{ end }}`.
Unguarded, each label prints `[no value]`.
`scripts/tests/test_alert_annotations.py` renders every rule in the pinned Grafana, once with an
empty Prometheus and once with none, and fails on any of these or on an empty annotation.

A query error on a rule whose `execErrState` is `Error` reaches Telegram differently. Grafana renames
the alert `DatasourceError` and labels it with the failed datasource (`datasource_uid`), and the policy
groups by `alertname` and `datasource_uid`. So each datasource that stops answering is one message,
not one block per rule. That message is an `act` message whose headline counts the rules that could
not query the datasource and whose `body` names them (the `rulename` label). Its `detail` quotes the
query error Grafana recorded on the first of them (the `Error` annotation). Its resolution is one
`good` line that counts the rules. Grafana's provisioning expands `$NAME` in the template from the
environment, so the template names no variable. The template cannot truncate, so the same test sends
every paging `DatasourceError` group, from the evaluation with no Prometheus and no Loki, through the
policy and the template as Grafana provisions it. It fails on a message over Telegram's 4096
characters, on a tag left open, on a rule the message does not name, and on a datasource whose error
it does not quote.

Those per-alert messages hold for a group of up to three alerts. A larger group lists its firing
alerts in one block: a compose project going down, or every scrape target, fails one rule for up to
every container or target at once, and one block per alert passed Telegram's limit at 10 to 16 of
them. The block's line 1 is an `act` line whose headline counts the firing alerts, its `body` is each
firing alert's summary on a line of its own (every summary names its container or target), and its
`detail` quotes the first one's description. The resolved alerts keep their `good` line each, naming
the instance that cleared, and every group lists its firing alerts before its resolved ones. A group
lists at most 40 lines: past 40 alerts it lists at most 40 firing summaries, then how many more fire,
and one `good` line that counts the resolved alerts. The same test previews every rule against a
Prometheus that scrapes the real scrape config, where every target is unreachable except Prometheus,
Grafana and container-exporter, and in container-exporter's place the exporter's own rendering
reports every container of the box failing in one way after another. It sends each paging group
through the policy and the template at every step of an onset and of a recovery, and fails on a
message over 4096 characters, on a tag left open, and on an alert, firing or resolved, that the
message does not name.
Any future producer whose whole job is to report that other things are down gets the same
exemption; everything else goes through the relay, except Kit's one-shot notices (below).

## Kit one-shot notices

A notice that Kit sends to the owner at a set time ("Kit will tell you") does not go through the relay: it is a
one-shot OpenClaw cron job on agent `kit` that announces plain text to the owner's Telegram DM, scheduled and
checked for delivery by `scripts/kit-notify.sh`. The envelope does not apply to it. See `docs/runbook.md`,
"Kit one-shot notice".

## Agent cards

A card is a Kit message with inline buttons in place of free text. It is not a notification: it does not go
through the relay, and the envelope does not apply. One card is left: the needs-you digest
(`docs/runbook.md`, "The digest and the Decide turn"), which is a short list with one `Decide (N)` button
(`ny:decide`, below, "Needs-you digest and the Decide turn"), and its push, the same list of the decisions another
agent just opened. The 09:30 morning brief, the Sunday review, the goal check-in and the evening journal
prompt are not cards: each is one Markdown message ("Rich messages" below; `docs/runbook.md`, "Kit's morning
message"). The Monday AI brief is the same kind of message (`docs/runbook.md`, "Weekly AI brief"): a head line,
then one section per topic, each topic a `<details><summary>` section while Kit's bot account has rich messages
on and a plain heading with its bullets otherwise.

Shape, owned by one module (`skills/kit-cards/cardshape.py`) that the card script and the daily unrouted
check both import:

- At most 10 lines; empty parts are left out; the answer comes first, never working notes ("Let me
  check ...").
- No fault lines. A source that failed goes to the crew through Kit's relay; the message says only "mail not
  checked" and leaves a failed calendar, watch list or gym plan out.
- Buttons go in the message tool's `presentation` (one `buttons` block per row, at most 3 buttons a row,
  OpenClaw cuts labels at 64; card.py keeps them to 22 characters). Each callback value is at most 62 bytes (Telegram's 64 minus the 2 OpenClaw keeps),
  shaped `ny:<verb>` or `ny:<entry>:<letter>`. A tap reaches Kit as the text `callback_data: <value>`.
- Every send and edit names its `target`: a cron run's message tool refuses one that does not ("Explicit
  message target required for this run", OpenClaw 2026.12.14). A send copies `channel`, `target` and
  `accountId` from the "Message delivery destination metadata" OpenClaw adds after an announcing row's
  prompt (the row's own delivery target, so no chat id is in git); an edit takes the `target` card.py prints,
  the chat its `sent` call saved. The cron declarations check flags a prompt that asks for a send or an edit
  with no target (rule `message_target`).
- A cron run that sends with the message tool to its own target has delivered, so OpenClaw skips the
  fallback announce.
- The gateway keeps the cap on the way out. A run checks its draft with `card.py check`, an exec call, which
  never runs when the run's exec is denied: on 27 Dec the Sunday review sent an 11-line fault report. So the
  `intake-door` plugin folds every Kit message on Telegram past its ninth visible line into one closed
  `<details><summary>More</summary>` section, as cardshape counts lines. The first lines go out as written
  and nothing is lost (`docs/runbook.md`, "Kit's line cap at the gateway").

`skills/kit-cards/card.py` builds the digest message, checks any message's shape and writes the morning brief's
filtered facts. The unrouted check files each Kit session of a day that
sent a message over 10 lines or opening with working notes to the Infinitary Inbox (one item per session and
day, no chat words in it).


## Rich messages

Kit's Telegram account has `channels.telegram.accounts.default.richMessages` on
(`compose/openclaw-gateway/platform.patch.json`): OpenClaw turns the Markdown of every message the account
sends into a Telegram rich message (Bot API 10.3), headings, lists and `<details><summary>` sections included.
The key is per bot account, so it covers Kit's chat replies too; the finance, career and reading bots stay off.

The Sunday review, the goal check-in and the evening journal prompt each write one Markdown message as the
run's final reply and the cron announce delivers it: no message-tool send, no buttons, no stored state.

The 09:30 morning brief is the same Markdown message, sent with the message tool (to the row's own target,
as the card rules above say) because it may carry one button. Its order is: line 1, the date and the gym split
or "rest day" in bold; the Floor line; Do (at most 3: today's and overdue deadlines, then mail that needs an
action; an overdue deadline stays until the owner says it is done or snoozes it); Next 7 days (at most 3);
Calendar (real events; a clash noted); Watch (only on a match); "mail not checked" only when Gmail failed.
Day plan, Workout (gym days) and Held back (items an earlier brief showed in full, unchanged, not due within
2 days) are `<details><summary>` sections. The one button is `Decide (N)`, callback `ny:decide`, shown only
when decisions are open: a tap starts the Decide turn. The owner
says `done <item>` or `snooze <item>` in Kit's chat and Kit edits `state/deadlines.json` and
`state/brief-ticked.json` with its file tools (`skills/kit-cards/SKILL.md`). `card.py brief` is the one call
that filters the facts. There are no done or snooze buttons and no redraw.

- The shape is the card's: at most 10 visible lines, the answer first, no working notes, no fault lines. A
  `<details><summary>` section is folded shut in Telegram, so only its `<summary>` line counts (the Sunday
  review's Shopping list, Journal and Experiments, the check-in's Past weeks). The owner opens and closes it in
  the app; nothing reaches Kit.
- Before its final reply a run checks the draft with `card.py check --text '<message>'` (line breaks written
  `\n`), which prints each fault and exits 1, and shortens the draft until it prints nothing. A message that
  still runs past the cap is folded by the gateway (Agent cards, above).
- A source that failed is left out of the message and filed once with `card.py intake` and the `file_intake`
  tool, never sent to the owner.
- The evening journal has no Skip tonight: not replying skips.
- A line written flush left right after a list item would be read as more of that item, so the gateway puts
  a blank line before it on every rich message (`docs/runbook.md`, "List ends in rich messages"): the Do
  list ends before Next 7 days and a section after a list stays a section. Inside a section a list shows as
  plain `•` lines.
- Some Desktop, Web, Android and third-party Telegram clients may draw a rich message as unsupported
  (OpenClaw's `channels/telegram/rich-messages.md`). If the owner sees that, set the key back to `false` by
  pull request; the deploy applies it with no restart. With the key off the gateway folds nothing, since a
  `<details>` tag would reach the owner as text, and a message past the cap goes out as written.

## Kit chat replies

A free-form chat reply follows the card's rule, as every Kit message does: the answer comes first, at most 10
lines (`cardshape.MAX_LINES`), what is empty left out, never working notes. Method, sources and caveats wait
until the owner asks ("detail", "why"), and the detail also comes in at most 10 lines. A reply that runs past
the cap anyway is folded by the gateway like every Kit message (Agent cards). Kit reads the rule in
its `SOUL.md` "Answer shape" section, whose budget line the shared `reply-shape` block replaces
(`defaults/agents/shared/reply-shape.md`, `docs/runbook.md` "Kit's chat replies keep the card shape"), and
whose format line the shared `reply-format` block replaces: bullets by default, a bold answer line and up to 5
short bullets, one fact each (`defaults/agents/shared/reply-format.md`).

Every reply to the owner's own message is checked before it goes out. The gateway image's Claude Code Stop hook
(`compose/openclaw-gateway/managed-settings.json`) runs `card.py stop` at the end of each turn. A reply with
a card fault, more than 10 lines, or more than 75 words (`cardshape.MAX_WORDS`) when the owner's message did not
ask for "detail", "deep dive" or "why" goes back once, with the faults named. The model writes it again and
OpenClaw sends only the rewrite: the draft never reaches Telegram. The rewrite goes out as written, whatever its
length, so a turn goes back at most once, and the gateway's fold still caps its lines. A scheduled run, a
message from another agent or a tool's completion, another agent's turn and a turn whose transcript the check
cannot read stop as they are. The check lives in Claude Code and not in OpenClaw because OpenClaw
2026.12.14 does not run its own `before_agent_finalize` revise hook for Claude CLI turns, and runs those turns
with every user and project hook off; a machine policy hook still runs.

Working notes on Telegram, as a scratch gateway showed them (OpenClaw 2026.12.14, Claude CLI runtime, a fake
Bot API and model):

- OpenClaw's own system prompt asks for one short sentence before each tool batch. With `streaming.mode:
  "progress"`, Telegram's default and pinned in `compose/openclaw-gateway/platform.patch.json`, that sentence
  is only the headline of a status draft. The gateway deletes the draft once the reply or the error notice
  lands, and the reply leaves the sentence out. No mode keeps it off the screen while Kit works.
- `off` glues the sentence into the reply. `partial` and `block` show it in a `Working` preview, deleted the
  same way as the draft.
- A cron run's fallback announce sends every text of the run joined by a blank line, the notes included. A run
  that sends with the message tool and ends with `NO_REPLY` sends nothing more.

The unrouted check counts what reached the owner: the final text of each turn once (the gateway stores a
Claude CLI turn as one record per text segment, with the turn's run id), nothing of a turn that failed, the
gateway's own delivery record in place of the turn's final, and one copy of an answer that two sessions hold
(the main session's record and its Telegram mirror), filed under the later session. A scheduled turn counts
only by the copy the owner's chat keeps of its announce or its message tool's sends, never by its own texts,
in its cron session or in the main session where the needs-you digest runs: on 27 Dec the evening digest's last
text, "Running the digest workflow.", was never sent, because the message tool had sent the list. A turn
another agent's message started, in any session, counts the same way: OpenClaw hands its reply back to that
agent and posts it to no chat. A peer message that joined the owner's running turn leaves that turn's reply
counted. A proof session ("Proof runs" in `docs/runbook.md`) and a subagent's session count not at all.

## Needs-you digest and the Decide turn

The digest (the `needs-you-digest` cron, 09:00 and 17:00 Europe/Dublin) is a short
list the owner reads at a glance, not a card Kit redraws: at most 10 lines, a date and `Needs you (N)` line, one
line per open decision (a mail reply names the sender and subject only), at most six, then `+ k more`, the
digest's own FYI, check, watch and mail lines, and one inline button `Decide (N)` with the callback value
`ny:decide` (62 bytes at most, like every callback). `skills/kit-cards/card.py digest` builds it from the
ledger, so no model copies a decision's words. A decision is listed in at most one digest a day: a later digest
that day counts it in one `asked earlier today` line and in the button. After it was listed on three days the
digest leaves it out and files it for firstmate's Monday card (`docs/runbook.md`, "Asking a decision once, then
daily, then on the Monday card"). With no decision open the 17:00 digest still says so; the
09:00 run sends nothing after a brief unless a decision opened after the brief counted its Decide button and no
push sent it.

A decision another agent asks Kit for (an A2A ask) does not wait for the digest: between 08:00 and 22:00
Europe/Dublin the `needs-you-push` row sends it a minute or two after it opens, as one message built by
`skills/kit-cards/card.py push`: a `New decision from <agent>` line, one numbered line per new decision (the
digest's line), `+ k waiting from before` when older decisions are open, and the same `Decide (N)` button
counting every decision a tap asks. It counts as the day's listing. One opened at night waits for the morning
brief's Decide button (`docs/runbook.md`, "Pushing another agent's decision as it opens").

The tap is an ordinary Kit chat turn (`callback_data: ny:decide`), so it can use OpenClaw's own question
tool, which a scheduled run never has. For each open decision, oldest first, Kit calls `ask_user` once with the context in the question text (a text sent
before the call is only a status line that is deleted when the turn ends): one single-select question, 2 to 4 options from the ledger with the
recommended one first and ` (Recommended)`, no authored Other option (Telegram adds its own `Other…` button),
`timeoutSeconds` 900. On Telegram that is one message with a full-width button per option. Kit records the
answer through `needs_you.py close`. A mail reply's `Send` and an appointment's `Add` still close nothing: Kit
asks a second prompt: a mail's is the mail gate's approval, which names the address, an event's is an `ask_user` naming it. A picked `Skip` closes the decision
and sends nothing. On no answer, or a timeout, or typed words that do not answer it, the
decision stays open for the next digest and Kit never decides it; OpenClaw's own text after a
missing answer says to continue with best judgment, and Kit's `AGENTS.md` and the `needs-you` skill override
it. The wait lasts up to 15 minutes and is lost if the gateway restarts, so the decision is simply asked again
at the next digest. A button of a digest sent before this change (`ny:<entry>:<letter>`, `ny:all`, `ny:back`)
answers that it is out of date and changes nothing.

## Not a notification: in-app decisions

This page governs messages pushed to the owner's Telegram. Kit's decision prompts
(`ask_user` cards) are conversation instead: they are
committed into kit's own Control UI chat, or its Telegram chat for the mail second prompt (the gateway's plugin approval), and the app renders
them. The twice-daily needs-you digest and its push are plain lists with one Decide button (above). None of them passes through
the relay, and the envelope does not apply to them. The digest's failure alert is the
OpenClaw cron alert, sent through kit's Telegram bot like the career weekly alert
(`docs/runbook.md`, "Kit's needs-you decisions and the daily digest"); so is the push's.
