# Fleet publisher output contract

`fleet-publisher.sh` reads each fleet home's `state/home-summary.json`
(schema `fm-secondmate-home-summary.v1`, read as-is) and writes one merged
`OUT_DIR/home-summary.json` plus `OUT_DIR/reports/` and, from the homes' daily
fleet metrics, `OUT_DIR/metrics/daily.jsonl`, plus the sanitised quota copies (last sections). The homes are
`FM_HOMES`, a space-separated list of absolute paths (default `FM_HOME` alone); a
home's id is its directory's basename and must be unique. The dashboard binds to
this output, not to the source summaries. Operations (install, alerts, metrics) are in
`docs/runbook.md` "Fleet publisher"; behaviour is pinned by
`scripts/tests/test_fleet_publisher.py`.

Every source field passes through unchanged, except that `decisions_open` and
`counts.decisions_open` gain the home's aged captain calls and lose a child home's
folded decisions (both below); the fields below are
added or, with more than one home, aggregated. The fleet homes are only ever read (files,
`fm-captain-hold.sh binding`, `tasks-axi show`, `fm-fleet-snapshot.sh --contribution-input`, and for the status page
`fm-tasks-axi.sh list`/`show`), except for the opt-in
call boards (below, "Call boards") and the monthly ledger rotation (below, "Ledger rotation").

| Where | Field | Meaning |
| --- | --- | --- |
| top | `published_epoch` | Publish time |
| top | `status_page` | The living status page's sections (schema `fleet-status-page.v1`, below), or `null` when they could not be built |
| top | `queue_runway` | How far the weekly quota gets through the open work (schema `fleet-queue-runway.v1`, below, "Queue runway"), or `null` when it could not be built |
| top | `scheduled` | The fleet's scheduled work as one list: every repo timer, every OpenClaw cron row, and Kit's and Ledger's standing intents, active or recently expired (below, "Scheduled work"); `[]` when it cannot be built |
| top | `homes[]` | One entry per home, in `FM_HOMES` order: `id`, `path`, `published`, `valid`, `reason`, and for a published home its `schema`, `generated_epoch`, `state`, `counts`, `invalidity` |
| every item of every top-level list | `home_id` | The id of the home the item came from (`active_children`, `decisions_open`, `holds`, `queued`, `landed`, `endpoints`, `omitted`) |
| `homes[]` | `invalidity` | The home summary's own `invalidity` (`{kind, ids}`: why `valid` is false, e.g. kind `terminal_in_flight` for finished work still waiting on validation or merge), passed through as-is; `null` when the summary has none |
| `counts` (object, and each `homes[].counts`) | `queued_open` | The queued items with no hold: neither `hold_kind` nor `hold_bucket` set. `counts.queued` still includes held ones |
| `decisions_open[]` | `board_url` | The open Lavish session for the decision, else the first http(s) address in its `question`, `reason`, `summary`, `status` or ask question (a Lavish `/session/<id>` address on a host the home's Lavish sessions use, any host when none is known, before any other link), else `null` |
| `decisions_open[]` | `ask.link` | When the item has an `ask` with no link, its `board_url` |
| `active_children[]`, `queued[]`, `holds[]` | `open_url` | The same board address as `board_url`, found the same way; absent when the item has none |
| `landed[]` | `report_url` | The served copy of the item's finished `report.md`, else `null` |
| `active_children[]` | `started_at` | Epoch of the task's latest `task.dispatched` in the home's ledger; absent when the ledger has none |
| `landed[]` | `landed_at` | Epoch of the task's latest `task.merged` in the ledger, else its latest `task.cleaned_up`; absent when neither exists |
| `queued[]` | `priority` | The number in the item's `(priority: N)` on its `- [ ] <id> - ...` line in the home's `data/backlog.md`; absent when the line has none |
| `decisions_open[]` | `ask` | The validated `data/<id>/ask.json` when the snapshot's own item has no `ask` (below) |
| `decisions_open[]` | `ask.detail` | The ask file's `detail` text (below); absent when the file has none or it fails its check |
| `decisions_open[]` | `days_waited` | Whole days the call has waited, a number and nothing else: since the home ledger's `needs-decision` line for it, else its `hold_age_days` plus the whole days since the summary's `generated_epoch` (so it grows on each day's run even from an unchanged summary); `null` when neither is known |
| `decisions_open[]` | (aged captain calls) | A captain call the summary buckets `aged` (`hold_bucket`, below) is listed too, and counted in `counts.decisions_open` |

- **One home** (today's single `FM_HOME`): the output is that home's summary with
  the fields above added; nothing else changes.
- **More than one home**: every top-level list is the homes' lists concatenated
  in `FM_HOMES` order. `generated_epoch` is the oldest home's (so staleness shows
  when any home stops refreshing), `valid` is true only when every home is valid
  and published, `reason` is each home's reason as `<id>: <reason>` joined with
  `; ` (else `null`), and `counts` sums each numeric count. Every other top-level
  field (`schema`, `home`, `state`, `contributions`, ...) is the first home's;
  `homes[]` has each home's own.
- **A child home's decisions count once.** A home's `data/secondmates.md` lists its
  secondmates as `- <id> - ... (home: <path>; ...)`. When that `home:` path is a home
  this run also publishes, the parent's `decisions_open` items whose `id` is that
  secondmate id (the parent folding its child's waits in) are left out of the lists,
  `counts.decisions_open` (the home's own and the summed one), `fleet_decisions_open`
  and the oldest-decision age: the child's own summary is authoritative, and the
  published count equals the listed items. A count beyond the list's cap loses only
  the folded items that are listed. Items naming a secondmate whose home is not
  published (or whose summary is unreadable) are kept.
- **Aged captain calls stay counted.** The home summary buckets an undated captain
  hold older than its `FM_SNAPSHOT_UNDATED_HOLD_AGE_DAYS` (14 by default) as
  `hold_bucket: "aged"` and leaves it out of `decisions_open`, though the captain
  still owes it. The summary carries it as a `queued` row; the publisher adds each
  such row not already listed to `decisions_open` in the snapshot's captain-hold
  shape (`id`, `key` = `id`, `verb: "captain-hold"`, `summary` = the row's
  `title`, `reason` = its `hold_reason`, `question`, `hold_until`, `hold_bucket`,
  `hold_age_days`, `source: "backlog"`), raises `counts.decisions_open` by the
  number added, and counts them in `fleet_decisions_open` and the oldest-decision
  age. The `queued` row itself stays, and the rows the summary's cap cut are
  seen too (next point).
- **Every queued item is listed.** The home summary lists at most its cap of
  `queued` rows (`FM_SNAPSHOT_SECONDMATE_QUEUED`, 20) and counts the rest in an
  `omitted` entry `{surface: "queued"}`; the rows it cuts are the oldest, so an
  aged captain call or a priority-0 row is the first to go. When a summary
  carries that entry, the publisher reads the home's backlog with the home's own
  `bin/fm-fleet-snapshot.sh --contribution-input` (the summary's parser and hold
  classifier; it observes no worker and writes only temp files, under the run's
  working directory) and appends every queued row the list lacks, in the
  summary's row shape and order (unless live-held, newest filed first; then the
  live-held), and drops the `omitted` entry. A row is queued as the summary
  counts it: a structured record that is `queued`, carries a `hold_bucket`, or is
  an in-flight held one not among `active_children`. The read runs only for a cut
  list; when it fails, times out (20 s), or a row it adds matches a credential
  pattern, the list and its `omitted` entry stay as the summary gave them and
  stderr says why. `holds` keeps the summary's cap.
- **`queued_open`** is read from each home's `queued` list, so it is exact once that
  list holds every queued item; if the cut list could not be completed it counts the
  listed unheld items (the live-held ones sort last, so they are cut first). A home with no `counts` object, or
  no `queued` array, gets no `queued_open`.
- **Unreadable home**: a home whose summary is missing, malformed, or matches a
  credential pattern is left out of the lists and listed in `homes[]` with
  `published: false`, `valid: false` and a `reason`; the rest still publish and
  the run exits nonzero. When no home can be published nothing is written.
- **Ids are per home.** Two homes can hold the same task or decision id (one
  home can even repeat an id across its own decisions), so a consumer keys an
  item by `home_id` plus `id`, and routes an answer to the inbox of `home_id`.
- **`board_url`**: an open Lavish session fed by the home's captain-hold binding
  (`fm-captain-hold.sh binding lavish-<session id>`, run with `FM_HOME` set to that
  home, succeeds) whose file lives under the hold's origin task directory
  (`Captain hold origin:` in `tasks-axi show`, run only for decisions the home's own
  `tasks-axi list` returned, so one with no backlog record is silent), or whose binding names the
  decision (`fm-captain-hold.sh bind lavish-<session id> <decision id>` attaches an
  existing board to a call, wherever its file lives). Falls back to the newest open session under the home's
  `data/<decision id>/`, else the http(s) address in the item's own text (see the
  table), else `null`. `tasks-axi` finds the backlog from its
  working directory, so the publisher runs it from the home, at the absolute
  path in `TASKS_AXI` (the installer resolves it for the admin account and the
  unit carries it; the publisher puts its directory, and so node, on `PATH`). A
  failed lookup is logged to stderr and the decision falls back to the directory
  lookup.
- **Call boards (opt-in).** With `FLEET_LAVISH_AXI` set to the absolute path of
  `lavish-axi`, an open decision whose `ask` has options and that has no board yet
  gets one: `call_boards.py` (installed as `/usr/local/bin/lifekit-fleet-boards.py`)
  writes `data/<decision id>/.lavish/board.html` (question, options with the
  recommended one preselected, a free-text box when the ask allows one, a button
  that queues the `answer <decision id>: <label>` note the dashboard also sends),
  opens it as a Lavish session, and binds the session to the decision through that
  home's captain-hold CLI. The row carries the address in the same publish. At most
  three boards open per run; a decision whose `board.html` exists is never
  reopened (a board the captain ended stays ended, a refused open is not retried
  every minute). A failure is logged to stderr and the decision keeps `board_url`
  `null`. This is the only place the publisher writes into a fleet home. The board
  needs a listener to deliver the queued answer to the home's inbox: arming it
  (`fm-procevent-lavish.sh arm`) is the home's own step.
- **`report_url`**: landed items whose `report_path` (relative to the home) is a
  regular `.md` file under the home's `data/`, free of credential patterns and
  at most 2 MiB, are copied to `OUT_DIR/reports/<id>/report.md`; the url is
  `REPORT_URL_BASE/<id>/report.md` (default base `reports`). The url is relative
  to the published summary and the dashboard resolves it; the route serving
  `OUT_DIR/reports/` is the dashboard's. Report ids share one namespace across
  homes: on a clash the first home listed keeps the report and the later item's
  `report_url` is `null`. Reports that fail a check are skipped, never linked.
  Files are replaced one rename at a time, so a report the previous summary
  linked is never briefly absent.

- **`ask`**: read only for a decision whose snapshot item has no `ask` (the
  snapshot's own wins). The file must be a regular file whose real path lies
  under the home's `data/`, at most 64 KiB, free of credential patterns, and
  the contract's shape (`docs/decision-contract.md` "Where the options come
  from"): a non-empty `question`, at most 6 `options` (`id` slug, `label`,
  at most one `recommended`, and it first), boolean `free_text_allowed`, and
  an optional `https://` `link`. It is published normalised (`recommended`
  always a boolean, `link` `null` when absent). An invalid file is logged and
  skipped; the decision then carries no `ask`, as before. An optional `detail`
  (the full question text, each bundled item with its recommendation) is
  published as `ask.detail` when it is a non-empty string of at most 8000
  characters; a `detail` over that limit or not a string is dropped and the
  rest of the ask is still published. An ask without `detail` publishes as it
  did before the field existed.
- **The PC (remote home).** The publisher reads the PC's own secondmate
  summary itself, so the row follows the PC without anyone running a command.
  Every `PC_FETCH_EVERY` seconds (default 300, a slow section, so it never
  delays the freshness stamp) it runs, from the fleet home that registers the
  PC (`PC_FETCH_HOME`, else the first home in `FM_HOMES` order with an
  executable `bin/fm-on.sh` and a `- pc - ` line in `data/secondmates.md`),
  `fm-on.sh pc fm-remote-file.sh get state/home-summary.json 1048576` over
  ssh, bounded by `PC_FETCH_TIMEOUT` seconds (default 45). A home summary with
  no credential atomically replaces `pc-summary.json` (mode 600) in the state
  dir; a failed, hung, oversized or bad read is logged and keeps the previous
  copy, which ages until the row goes `off`. The row's source is the fresher
  (by `generated_epoch`) of that copy and the snapshot cache: the single
  `*.json` in the first home's `state/secondmate-summary-cache/` (a home with
  none, or several, is skipped), which only an on-demand firstmate fleet
  snapshot writes. `PC_SUMMARY_FILE` names the only source instead. With no
  source there is no PC entry. `homes[]`
  gains one entry appended after the aggregation:
  `{id: "pc" (PC_HOME_ID), path: null, published: true, remote: true, valid: true, reason: null, last_seen_epoch, state}`.
  `state` is `working` (the summary has active children), `idle`, or `off`
  (older than `PC_STALE_SECONDS`, default 1200, or missing, unreadable, not a
  home summary, or credential-bearing; then `last_seen_epoch` is the summary's
  time, or `null`). It carries no counts and contributes no list items. It never affects the fleet's `valid`,
  `reason`, `counts` or `generated_epoch`, never fails the run, and is left out of the `fleet_home_summary_*` metrics: a PC
  that is off is normal.

## Run cadence and what a loaded host does

The timer fires every minute, and a run that outlasts a minute delays the next
one, so a heavily loaded host cannot be allowed to turn the slow helpers into
the stamp's critical path. Order and cadence of a run:

| Section | Cadence | Writes | Unloaded cost (live host) |
| --- | --- | --- | --- |
| ledger rotation (`FLEET_LEDGER_ROTATE`, see "Ledger rotation") | every run; a home rotates once a UTC month | `state/fleet-ledger-archive/` and `state/fleet-ledger.jsonl` in each fleet home | under 1 s (a home not due costs one glob; a 43 MB ledger rotates in about 1 s) |
| homes (read each home, join boards, reports, hold origins) | every run | the merged summary | 8 s |
| `status_page` (`fleet_status.py`) | every run | `status_page` in the summary | 3 s |
| `queue_runway` (`queue_runway.py`) | every run | `queue_runway` in the summary | under 1 s |
| publish (the summary, `fleet.prom`) | every run | `home-summary.json`, `fleet.prom` | under 1 s |
| daily metrics, quota history and snapshot | every run | `metrics/` | under 1 s |
| taken-for-you feed | every run | `taken-for-you.json` | under 1 s |
| screen changes feed (`screen_changes.py`, gh) | every `FLEET_SCREENS_EVERY` s (default 300) | `screen-changes.json`, `screen-changes/` | 18 s |
| activity journal (`activity_journal.py`) | every `FLEET_JOURNAL_EVERY` s (default 900) | `journal/` | 19 s |
| scheduled work, gateway side (`scheduled.py gateway`) | every `FLEET_SCHEDULED_EVERY` s (default 900) | `scheduled-gateway.json` in the state directory, joined into `scheduled` from the next run | 11 s |
| the PC's own summary (`fm-on.sh` over ssh, see "The PC (remote home)") | every `PC_FETCH_EVERY` s (default 300) | `pc-summary.json` in the state directory, read into the PC entry from the next run | bounded by `PC_FETCH_TIMEOUT` (default 45 s) |

- **The stamp comes first.** `fleet.prom` (`fleet_summary_generated_timestamp_seconds`,
  `fleet_publisher_last_success_timestamp_seconds`) is replaced before any slow
  helper starts, so a slow helper never delays it.
- **A section that is not due leaves its previous output as it was.** Cadence stamps
  are the files `cadence-<section>` in the publisher's state directory, kept on the
  run's own clock (`FLEET_NOW` when pinned); a stamp from the future counts as due.
  A helper that fails is retried on its cadence, not every minute.
- **A run budget.** A slow section does not start once the run is `FLEET_SLOW_BUDGET`
  seconds old (default 120); it keeps no stamp, so it is due again next run.
- **A run that fails still refreshes the freshness gauges.** If a run dies before
  `fleet.prom` is replaced, the four freshness gauges (`fleet_summary_valid`,
  `fleet_summary_generated_timestamp_seconds`, `fleet_home_summary_valid{home}`,
  `fleet_home_summary_generated_timestamp_seconds{home}`; plus `fleet_home_summary_invalid_reason{home,kind}` for an invalid home) are rewritten in place from
  each home's own summary; every other line, and the last-success time, stay the
  last good run's. The value is the home's real `generated_epoch`, so a home whose
  own loop died still ages. With no readable home nothing is touched, so the
  stale-file rules fire.
- **The run owns its working directory.** It is `OUT_DIR/.work.*` (mode 700), not a
  `/tmp/tmp.*`, so no temp cleaner on a busy host can remove it between two steps.
  A directory a killed run left is removed once it is a day old.
- **Timings.** Every run ends with one stderr line in the unit's journal, e.g.
  `fleet-publisher: timings_ms total=19950 homes=14560 status_page=3907 publish=189 ... skipped=screens:cadence,journal:cadence`.

## Ledger rotation (`<home>/state/fleet-ledger-archive/`)

Firstmate's ledger, `<home>/state/fleet-ledger.jsonl`, is never rotated by
firstmate and grows until it is truncated; on the main home most of it is the
relayed `task.status` text of the second mates. With `FLEET_LEDGER_ROTATE` set to
the installed `lifekit-fleet-ledger-rotate.sh` (the installer sets it), every
publisher run first hands every fleet home to `ledger-rotate.sh`, before any
ledger is read that run, so the publisher is never reading a ledger while it is
rewritten. Once per UTC month per home, the first run of the month:

- takes the home's ledger writer lock, `state/.fleet-ledger.lock`, through the
  home's own `bin/fm-wake-lib.sh`, so firstmate appends no record mid-rotation
  (its writer waits for the lock, then appends to the new file);
- moves every record older than 35 days, and any line with no numeric `ts`, to
  `state/fleet-ledger-archive/fleet-ledger.<YYYY-MM-DD>.jsonl.gz` (directory mode
  700, file mode the ledger's), and only then renames the newer records over the
  ledger. The earliest `needs-decision` record of each (task, key) stays in the
  live file whatever its age. Each line lands on exactly one side and each side
  keeps file order: the archives and the live file together are the whole
  history, with no overlap, but a kept `needs-decision` record sits in the live
  file after archived records written later than it, so reading the archives
  and then the live file is not chronological. A crash between the two steps
  leaves duplicates, which the ledger contract already tells readers to
  tolerate, never a loss.

The 35 days kept cover every windowed reader's lookback: the dashboard's 7-day
windows, the activity journal's 14 catch-up days with their 14-day repo
lookback, and the weekly fleet numbers, so the first week after a rotation
computes as before. A call's `days_waited` and the
`fleet_oldest_decision_age_seconds` gauge count from its first `needs-decision`
record however old, which is why that one record is kept. A task's `started_at` falls back to nothing once its `task.dispatched` record is
archived, which takes 35 days of the task being open.

Firstmate's per-task offsets, `state/.<task>.fleet-ledger-offset` (in the main
home `.pc.fleet-ledger-offset` and `.vps.fleet-ledger-offset`, the second mates'
relayed status logs), are byte offsets into each task's status log, not into the
ledger. The publisher keeps no offset into the ledger (it reads the whole file
every run), so a rotation leaves every offset valid, and they are left alone:
resetting one would record that whole status log again.

A home already rotated this month is skipped with one glob. A home with no or an
empty ledger is skipped silently. A home whose ledger is not the publisher
account's, that has no `bin/fm-wake-lib.sh`, or whose lock is not free within
`LOCK_WAIT` seconds (default 30) is not rotated: the helper says so on stderr,
the run exits 1 (`fleet-publisher: a ledger was not rotated; it is tried again
next run`), and the next run tries again. Archives are never removed by the
stack; read one with `zcat`.

## Scheduled work (`scheduled`)

One entry per thing that runs on a schedule, built by `scheduled.py` (installed
as `lifekit-fleet-scheduled.py`), sorted timers, cron rows, intents, then name:

| Field | Meaning |
| --- | --- |
| `kind` | `timer` (a `scripts/**/*.timer` unit), `cron` (an OpenClaw cron row) or `intent` (a standing intent) |
| `name` | The timer unit, the cron row's name, or the intent's description (whitespace folded, 120 characters at most) |
| `owner`, `owner_kind` | The service the timer starts (`unit`), or the agent id of the cron row or intent (`agent`; Ledger is `finance`); `null` for a missing cron row |
| `schedule` | The timer's `On*=` keys joined with `; `; `cron <expr> (<tz>)`, `every <n><unit>` or `at <iso>` for a cron row; `when: <trigger keywords>` for an intent |
| `next_run_epoch`, `last_run_epoch` | From `systemctl list-timers` or the cron row's state; an intent's last run is its last firing and it has no next run; `null` when unknown |
| `last_result` | The service's systemd `Result` (`running` while it runs), the cron row's last run status, or the intent's status (`pending`, `armed`, `fired`, or `expired` once its date has passed: it no longer fires) |
| `script` | The repo file that declares it: the `.timer` file, or `scripts/cron/manifest.yaml` for a declared cron row; `null` for a live row nothing in the repo declares, and for intents |
| `state` | `live`; `disabled` (a cron row switched off); `missing` (declared in the repo but absent from systemd or the gateway); `unknown` (that side could not be read, or its cached gateway rows are stale) |
| `stale_seconds` | Cron rows and intents only, and only when `unknown` from the gateway side: how long ago that part was last read; `null` when it never was |
| `expires_epoch`, `id` | Intents only: when it lapses, and its id |

- **Declared comes from the checkout, at install.** The installer writes
  `lifekit-fleet-scheduled.json` beside the script (`scheduled.py manifest`): the
  repo's timer files and the cron rows `scripts/cron/manifest.yaml` declares
  (`check-cron-declarations.sh --list`, the same rows the deploy check
  compares), each with the agent its manifest entry names (`null` for a row
  created by hand, which names none), which owns the stalled row when the
  gateway lists no such cron (see "Stalled items"). The publisher never reads
  the checkout; a new timer or declared row shows after a re-install.
- **Live comes from systemd every run, and from the gateway on cadence.**
  `openclaw cron list --all --json` takes about ten seconds, so the slow
  `scheduled` section caches it with the intents in the state directory, and
  every run joins the cache. Each part (cron rows, intents) is stamped with
  the time it was read; a read that fails keeps that part and its old stamp.
  A part last read more than three cadences ago (`3 × FLEET_SCHEDULED_EVERY`)
  lists its rows, and for cron the declared ones too, as `unknown` with
  `stale_seconds`, never as `live` or `missing`.
- **Standing intents** live in each agent's own SQLite store,
  `agents/<agent id>/agent/openclaw-agent.sqlite` under the gateway state
  directory, table `standing_intents` (OpenClaw docs, concepts/standing-intents).
  They are read read-only in the gateway container for the agents in
  `FLEET_INTENT_AGENTS` (default `kit finance`: Kit and Ledger); `pending`,
  `armed` and `fired` ones are listed, and `expired` ones for 30 days after
  their date (`EXPIRED_LISTED_DAYS`). Every intent carries an expiry and stops
  firing at it (the "Standing intents" persona block, `docs/runbook.md`); a row
  whose expiry has passed is listed as `expired` even while its cached status
  is still active. An agent with no store file or no
  `standing_intents` table is skipped; the other agents' intents are still
  listed. Any other store error (a changed schema, a lock) fails the intents
  read, so it keeps its previous rows and ages to `unknown`.
- **Nothing private is kept.** Payloads, prompts, delivery targets, senders and
  cron row ids are dropped before the cache is written; the summary's credential
  check covers the list too.
- Env for tests and drop-ins: `FLEET_SCHEDULED` (helper), `FLEET_SCHEDULED_MANIFEST`,
  `FLEET_SYSTEMCTL`, `FLEET_CRON_CMD`, `FLEET_INTENTS_CMD` (a command printing the
  CLI's JSON or a JSON list of intent rows; empty skips that read).

## Status page sections (`status_page`)

`fleet_status.py` (beside the script; installed as
`/usr/local/bin/lifekit-fleet-status.py`; `FLEET_STATUS` overrides it) builds
the sections the dashboard landing renders. It reads structured sources only,
and only the on-host homes in `FM_HOMES`: the PC is never read here. Each home is read with
`FM_HOME` set to it, through its own `bin/fm-tasks-axi.sh` (with `TASKS_AXI`'s
directory on `PATH`). Per-home freshness stays in `homes[]` (above). The host
and quota series (lanes, caps, quota runway, the fleet decay alerts) are not
re-rendered here: the Grafana box dashboard draws them, and `box_dashboard`
links it (issue 940).

| Field | Meaning |
| --- | --- |
| `schema`, `generated_epoch` | `fleet-status-page.v1`, the publish time |
| `records[]` | Every open record each home's backlog lists, and each done record closed within the last 7 days (`list --limit 1000`; a list that fills the limit adds an `errors[]` line): `id`, `home_id`, `title`, `state` (`queued`, `held`, `in_flight`, `done`), `repo` (the record's own, `null` when it has none), `kind`, `priority` (number or `null`), `blocked`, `closed` (date or `null`), `pr_url` (its first `pr:` link), `issues` (`owner/repo#N` of each GitHub issue link), `hold` |
| `records[]` | `created`, `stalled` | `created` is the record's creation date (`null` when it has none). `stalled` is `null` or `{since, threshold, owner}` (below); only an in-flight record (backlog rule) or a held record in Shape can carry it; a queued one never does |
| `records[].hold` | `null` unless held: `{kind, owner, until, reason}`. `owner` is `captain` (a captain call), `external` (an outside wait), else `firstmate` (parked, or a kind it does not know); `until` and `reason` are the restart condition |
| `projects[]` | One row per project (see "One row per project"), then `name: "no project"` (`repo: null`) for records without one: `github` (owner/name), `in_flight`, `queued`, `held`, `held_external` (the held ones whose `hold.owner` is `external`: blocked on an outside party, shown as a state and never sent as a message), `last_landed` (`{id, home_id, title, closed, pr_url}` of the latest done record closed in the last 7 days, else `null`), `open_prs` and `open_prs_as_of` (epoch), `plan_url`. Busiest first, "no project" last |
| `queue` | `count` (open queued records, all homes), `held`, `held_external` (as in `projects[]`), `top` (10: `id`, `home_id`, `title`, `repo`, `priority`, `blocked`, `stalled`), `throughput` (`{days: 7, from, to, days_with_data, merged_prs, runs}` over the 7 whole UTC days before today, from the daily metrics), from which the dashboard computes an ETA |
| `intake` | The shared job queue's depth: `{waiting, running, done_24h, failed_24h}`, or `null` |
| `intake_spool` | The intake door's held hand-offs: `{pending, oldest_epoch}` (`pending` = occurrences waiting for the retry, `oldest_epoch` = when the oldest was spooled, `null` when none is), or `null` |
| `ops_spool` | The ops door's spooled Tier 2 calls waiting for the host drainer, the same shape: `{pending, oldest_epoch}` (the oldest file's modification time), or `null` when `FLEET_OPS_SPOOL_DIR` is unset or its directory is missing or unreadable |
| `box_dashboard` | The page header's plain link to the Grafana box dashboard: `{title: "Box at a glance", link}`, `link` being `FLEET_GRAFANA_URL` (Grafana's root URL) plus `/d/lifekit-box`; `null` when `FLEET_GRAFANA_URL` is unset, empty or not `https://`. The installer sets it (below, "Box dashboard link") |
| `how_it_works[]` | `{id, title, url}` for `intake` and `queue-to-merge`: the workflow's vault owner page (`system/workflows/<id>.md`), `url: null` when the vault lacks it |
| `stalled[]` | The stalled items grouped by owner (see "Stalled items"): one group per configured owner, `{owner, count, items[]}`, or `null` when the thresholds could not be read |
| `stalled_sources` | Per source (`backlog`, `github`, `jobq`, `a2a`, `clip`, `scout`, `scout_judge`, `kit_held`, `unrouted`, `installed`, `learnharness`, `shape`, `doc_door`, `needs_you`, `finance`, `devclaw`, `inbox`, `cron`, `intake_spool`, `ops_spool`, `intake`): `{read, reason}` (`learnharness` adds `synced_at`, the epoch of the last pull that succeeded; `kit_held`, `unrouted`, `shape`, `doc_door`, `needs_you`, `finance`, `devclaw`, `inbox`, `cron`, `intake_spool`, `ops_spool` and `intake` add `open`, every listed item, stalled or not; `inbox` adds `oldest` too, the oldest pending note's `at` as epoch seconds, `null` with none, and `stalled` and `oldest_stalled`, the count and oldest `at` of the notes past `inbox.hours` (published as `fleet_stalled_items` / `fleet_stalled_oldest_age_seconds{source="note"}`) (`finance`, `intake_spool` and `ops_spool` add it too, the oldest item's epoch; `intake` adds `stages`, `open` and `oldest` per stage `capture`, `evaluate`, `shape`); `scout_judge` adds `announced`, every announced candidates day, and `lag_days`, the days since the oldest announced day newer than the newest judged day was announced, 0 when the judge is current even if older days stay unjudged (published as `fleet_scout_judge_lag_days`); `unrouted` adds `ran_at`); `read: false` says why a source contributed nothing (for `clip`, why it read only in part), or `null` with `stalled` |
| `problems` | The brief's Problems line (below): `{count, shown[], more, line}`, or `null` when there are none |
| `external_waits[]` | The open issues of the registered projects whose fix waits on someone outside the fleet, oldest first: `{id` (`owner/repo#N`), `github`, `title`, `url`, `blocked_on` (who, from the `blocked-on:` line of the intake door's envelope block, `null` for a labelled one), `since` (the issue's creation, epoch)`}`. An issue is one when the door wrote that line (the agent passed `file_intake`'s `blocked_on`) or it carries a `github.external_labels` label (`blocked-external`). An externally blocked item is a state here, never a stalled row, a Shape row, a problem, a count in the `github-issues` pipeline row, or a message; `[]` when there are none |
| `clip_queue` | One row per clip channel (see "Clip queue"): `{schema, channels[], egress, queue_run, unavailable[]}`, or `null` when there is no clip queue directory |
| `items[]`, `item_sources` | One record per open finance item, needs-you decision, doc-door document, devclaw goal or task and unrouted ask or promise, with the item envelope (see "Queue items"), and each source's `{read, reason}` |
| `pipeline[]` | One row per item type x stage of decision 0019's six-stage model, in stage order (see "Pipeline view"): `{id, type, stage, owner, stores, count, oldest_age_s, threshold_s, read, reason, stalled}` |
| `goal_outcomes[]`, `goal_sources` | Per ranked goal of the goals page, what landed in the last 7 days in the owner's terms (see "Goal outcomes"): `{goal, outcomes[], landed_count, since}`, and each outcome source's `{read, reason}`; both `null` when the goal map could not be read |
| `decision_measures` | The owner's decision measures for this week and the last completed one, with the target and its date (see "Decision measures"); `{read: false, reason}` when the source is not read |
| `queue_truth` | Whether the queue says what a worker can pick up (see "Queue truth"): `{read, reason, ready_label, note, rows, issues}`, each side `{read, reason, count, offenders[]}`, its count and offenders `null` when unread |
| `delivered[]` | The 3-line outcomes of accepted decisions whose items are all closed (see "Delivered decisions"), or `null` when the mark file could not be read |
| `follow_ups[]` | The owner pages still to be written |
| `errors[]` | One line per source that could not be read this run |

- **Records** are read whole. A row the list truncates (a long title) is read
  again with `show <id> --full`; the resolved row is cached in the publisher's
  state directory (`status-records.json`) against the list line, so an
  unchanged record is not shown again. The shows share a 20 s budget per run;
  a cut row past it, or whose `show` fails, keeps the list's cut cells (as
  does a field `show` leaves out), is not cached, and is counted in `errors`.
  The cache still saves, so a cold cache fills over a few runs. A record whose
  text matches a credential pattern is left out and counted in `errors`. A missing `repo` is
  never an error: the record shows under "no project".
- **Repo to GitHub**: a `repo` already of the form owner/name is used as is;
  any other is the `origin` of the first home's `projects/<repo>` clone. No
  clone means `github`, `open_prs` and so on are `null`.
- **One row per project**: spellings of one repo are one row. A project is the
  repo's name (after any owner/) or its `FLEET_PLAN_MAP` entry, so `x`, `owner/x`
  and an alias mapped to `x` (`"vault=x"`) count together, with their counts
  summed; a spelling with no slug joins the project's only known slug, while
  `a/x` and `b/x` stay two rows. The row's `repo`/`name` is its owner/name
  spelling when a record used one, else the alphabetically first short name.
  `vault=memory` is built in; further aliases are host config (`FLEET_PLAN_MAP`),
  which the installer carries into the unit like `FM_HOMES`
  (`sudo FM_HOMES="..." FLEET_PLAN_MAP="<repo>=<project> ..." bash install-fleet-publisher.sh`),
  and a re-install without it leaves the unit with none.
- **Clip queue**: read from clip's own default directory, `~/clip-data/queue`
  of the account the unit runs as. The installer has no clip option:
  the former `FLEET_CLIP_STATS_FEED` pointed at a `stats.jsonl` nothing writes
  (issue 692), and the publisher ignores it if an older unit still carries it.
- **Open PRs**: `FLEET_GH` (default `gh`; empty skips) `pr list -R <owner/name>
  --state open`, cached per repo for `FLEET_PR_TTL` seconds (default 600) in
  `status-open-prs.json`. Refreshes share a 15 s budget per run; a failed or
  skipped refresh keeps the last count and its `open_prs_as_of` and adds an
  `errors[]` line.
- **Plan link**: the vault (`FLEET_VAULT`, default `/srv/memory`) page
  `projects/<p>/plan.md`, where `<p>` is the repo's name (after any owner/) or
  its entry in `FLEET_PLAN_MAP` (`"<repo>=<project> ..."`, host config; built
  in: `vault=memory`), linked
  on GitHub from the vault's own `origin`; `null` when there is no such page.
- **Box dashboard link**: `FLEET_GRAFANA_URL` in the unit, which the
  installer takes as given (set but empty: no link) or, unset, derives as
  `https://<the host's tailnet name>:3000` from `tailscale status --json`
  (`Self.DNSName`, Grafana's tailnet port); no name found, no link.
- **Intake** runs `jobq.py depth` in the running `openclaw-gateway` container
  with `docker exec`. That is the production gateway, found as
  `scripts/lib/openclaw-gateway.sh` finds it: its compose labels plus
  `oneoff=False` and the deploy checkout's compose dir
  (`OPENCLAW_GATEWAY_WORKDIR`), so a canary or rehearsal of the same image is
  never asked; two matches are an error, not a guess. `FLEET_INTAKE_CMD` replaces
  that command (empty skips intake). Counts only: no job, label or result.
- **Intake spool** reads the intake door's spool in the gateway the same way
  (`docs/runbook.md`, "Intake door"): a short Python reader (`SPOOL_READER` in
  `fleet_status.py`) that counts the spool as `spool.mjs count` does and adds
  the oldest occurrence's key, project, attempt count and last reason, so the
  door's own code is not touched. `FLEET_INTAKE_SPOOL_CMD` replaces it (empty
  skips it; unset skips it too when `FLEET_INTAKE_CMD` is set); a replacement
  printing only `spool.mjs count`'s fields still works, its stalled row bare.
  No item text beyond the project name and devclaw's refusal reason.
- **Ops spool** reads `FLEET_OPS_SPOOL_DIR` (default
  `/var/lib/lifekit/ops-door/escalations`, the receiver's spool the
  `ops-door-escalate` timer drains; `docs/runbook.md` "Ops door") from the
  host: its `*.json` files (`done/` holds the filed ones) are the calls
  waiting. Unset or empty skips it; a missing directory (the installer has not
  run) leaves the source `read: false`.
- **Failure** of any source empties its own part and adds an `errors` line.
  The helper is bounded to 50 s; if it fails, overruns, prints no JSON object,
  or prints anything matching a credential pattern, `status_page` is `null` and
  the rest of the summary publishes as before.

## Stalled items (`status_page.stalled`)

One mechanical check over native age, no model (decision 0016, queue mechanics;
the envelope and receipt every door carries are the vault build standard
"Envelope and receipt at every door", 2026-11-16, and are not restated here).
An item whose state has not changed for its queue's threshold is `stalled`,
with its owner. The thresholds are **one config block**, `fleet-stalled.json`
beside `fleet_status.py` (installed beside it as `lifekit-fleet-stalled.json`;
`FLEET_STALLED_CONFIG` names another file). It is the only place the numbers
live: the dashboard reads the result, never decides. Change a number there and
the next run changes the result; there is no code change. A missing or malformed
file marks nothing (`stalled` and `stalled_sources` are `null`, one `errors[]`
line), never a guess.

| Queue | Stalled when (default) | Config key | `since` | Owner |
| --- | --- | --- | --- | --- |
| GitHub issue of a registered project (a project whose backlog records name a GitHub repo) | open, no `held_labels` label, not in Shape (the Shape row ages those), not an external wait (`external_waits[]`), no update for 7 days | `github.days`, `github.held_labels`, `github.external_labels` | the issue's `updatedAt` | its `ops`/`dev`/`finance`/`life` label (or `class:<x>`), else `github.repo_owners[<owner/name>]`, else `github.default_owner` (`dev`) |
| Firstmate backlog record | `in_flight`, no status line for 48 hours (a `queued` record has no worker to write one, so it is never a row: its wait is the queue's, issue 836; held and done keep their own buckets) | `backlog.hours` | the newer of the record's creation date and the last `[at=<epoch>]` in `<home>/state/<id>.status` | `firstmate` |
| jobq job | attempts exhausted (`attempts` at the queue's `max_attempts`, `failed` or `queued`), or `queued` more than 24 hours | `jobq.waiting_hours` | finish time (exhausted) or `queued_at` | the envelope's `class` when it is an owner, else `firstmate` |
| A2A thread | open and past its own `deadline`, or no turn for 24 hours | `a2a.idle_hours` | the `deadline`, or the last turn | the thread's `owner` when it is one, else `firstmate` |
| Clip channel | `buffer_days` under `clip.buffer_floor_days` (1), or no post inside `clip.slot_window_hours` (30; a channel that never posted counts), or a source in `failed/` older than `clip.failed_hours` (72), in `running/` older than `clip.running_hours` (6), or the oldest `pending/` source older than `clip.pending_hours` (168) while the row's `waiting_on` is `none` (the egress is up or unknown; a down egress is its own wait), or a PC hand-off clip lists in `daily-check.json` as `handoffs_stalled` (running past clip's own `pc_handoff_hours`; no key here, the row's threshold is 0). Each rule is its own row (`id` `<channel>:<reason>` for the last four) and a rule whose key is missing is off | `clip.buffer_floor_days`, `clip.slot_window_hours`, `clip.failed_hours`, `clip.running_hours`, `clip.pending_hours` | the last post (or the slot, never posted), or the check time for a short buffer; the oldest source's file time for failed and running; its `added:` time for pending; the oldest hand-off's `running_at` (the check time when it has none or it is unreadable) | `clip.owner` (`firstmate`) |
| Scout | no new candidates file for `scout.idle_hours` (96) | `scout.idle_hours` | the newest `candidates/*.txt` of `FLEET_SCOUT_STATE`, by modification time | `scout.owner` (`firstmate`) |
| Scout judging | a candidates day announced (`candidates/<day>.sent`) for `scout.judge_hours` (24) with no row dated that day in the judging home's `data/scout/judged.tsv` and no `data/scout/digest/<day>.md` (`FLEET_SCOUT_JUDGE`): `.sent` is the announcement, only the judge's record clears it | `scout.judge_hours` | the day's `.sent` modification time | `scout.owner` (`firstmate`) |
| Kit's held item | an open line of Kit's daily notes that names a fleet task and has no shaping item, for `kit_held.hours` (24) | `kit_held.hours` | when `kit_held.py check` first saw it unfiled | `kit_held.owner` (`firstmate`) |
| Installed component (a host unit or workspace piece an `install-*`/`ensure-*` script deploys) | origin/main changed a path the component owns (`scripts/release-gauge/components.txt`) more than `installed.behind_hours` (24) ago and its installer has not run since, or it has had no stamp (never installed) for that long | `installed.behind_hours` | the commit time of the oldest change on main not installed (`lifekit_component_behind_since_seconds` in `FLEET_INSTALLED_PROM`), or for an unstamped component the first run that saw it unstamped | `installed.owner` (`ops`) |
| Deploy end state (issue 844: `deploy-state.json`, `FLEET_DEPLOY_STATE`, written by every `deploy.sh`) | the last deploy ended `needs-host-step` (everything it owns passed; an installer the deploy could not run or complete is still to run - `steps[].command` is the exact command) or `failed`, for more than `deploy.hours` (1); the next deploy clears it | `deploy.hours` | when that deploy ended | `deploy.owner` (`ops`) |
| LearnHarness record (issue 691: learnharness-sync's `.synced-at`, `FLEET_LEARNHARNESS_SYNCED`) | its last pull from the PC that succeeded is older than `learnharness.hours` (48): the PC has been off, or the pull fails. One row, `id` `learnharness`, `title` `LearnHarness record`; a record, not an item store, so no envelope fields | `learnharness.hours` | the last pull that succeeded | `learnharness.owner` (`ops`) |
| Intake index row (issue 740: an `idea` item whose row in `FLEET_INTAKE_INDEX`, default `/var/lib/lifekit/intake/index.md`, is still open; the newest row of a source counts) | Capture: no verdict for `intake.idea.capture.hours` (48; `evaluate-pending`). Evaluate: `park` with a `recheck` date that passed `intake.idea.evaluate.recheck_grace_hours` (0) ago (`recheck-due`). Shape: `accept` or `adopt` with no `status` for `intake.idea.shape.hours` (48; `not-shaped`, which also catches rows dated before the shaper's `.shape-since`). A row with a `status` (`shaping`, `handed-off`, `dropped`) is the shaping item's or the issue's, and a `drop` is done. A stage left out of the block has no rule; thresholds are keyed by kind and stage, never by store | `intake.idea.capture.hours`, `intake.idea.evaluate.recheck_grace_hours`, `intake.idea.shape.hours` | the row's `date` (midnight UTC; the index keeps no time); for `recheck-due` the `recheck` date | `intake.owner` (`firstmate`) |
| Shape stage (decision 0019, amended 2026-11-26) | in Shape for `shape.days` (3): a captain-held backlog record whose id starts with one of `shape.id_prefixes` (`shape-`, the intake shape step's accepted idea; `held-`, Kit's held item), or an open issue of a registered project that carries an owner ask (a label starting with one of `shape.ask_label_prefixes`, the intake door's `intake:<fingerprint>` receipt) and not `shape.ready_label` (`ready`) | `shape.days`, `shape.id_prefixes`, `shape.ask_label_prefixes`, `shape.ready_label` | an issue's `createdAt`; a record's creation date, else the first run that saw it in Shape | `shape.owner` (`firstmate`) for a record; an issue's owner as in the GitHub row |
| Daily unrouted check | no run for `unrouted.hours` (26: a daily job that missed a day); the title names the first day not yet processed; and, as a `gap` row, days its backfill bound cut (more than 7 missed days: the check read the newest 7), for the 7 days the state keeps the note | `unrouted.hours` | the last run's `ran_at` in `FLEET_UNROUTED_STATE`; before a first run, the modification time of the file's directory (the installer's state dir); a gap row, when the check noted it | `unrouted.owner` (`firstmate`) |
| Open doc-door document | open (report, Drive filing, report copy or vault log line still to do) for `doc_door.open_hours` (24) | `doc_door.open_hours` | when the door took the document in | `doc_door.owner` (`life`) |
| Open needs-you entry | open in Kit's ledger for `needs_you.hours` (24) | `needs_you.hours` | the entry's `opened` date | `needs_you.owner` (`life`) |
| Pending finance item (an `alert`, `companion-event`, `thesis-revision` or `recommendation` of `FLEET_FINANCE_CMD`; the row is that `kind` at stage `evaluate`, the store `finance-db` a detail field) | pending for `finance.hours` (48) | `finance.hours` | the item's `since`; an item without one is never a row | `finance.owner` (`finance`) |
| Open devclaw goal or task | its `since` older than `devclaw.idle_hours` (48) | `devclaw.idle_hours` | the envelope's `since` (a goal's latest session start or end, else its creation; a task's start or creation) | the envelope's `class` when it is an owner (`dev`), else `devclaw.owner` (`dev`) |
| fm-inbox note (`<home>/state/inbox/*.note` of each home; acknowledging moves it to `handled/`) | pending for `inbox.hours` (48) | `inbox.hours` | the note's `at` | `inbox.owner` (`firstmate`) |
| Intake-door spool (issue 744: a hand-off the door could not file stays in its spool, retried every ten minutes) | its oldest hand-off has waited `intake_spool.hours` (6): one row for the spool, the oldest hand-off's, carrying its `attempts` and `last_reason` (devclaw's refusal), `pending` (all waiting), `kind` `idea`, `stage` `capture`, `store` `intake-door`, `state` `spooled`; `id` is the hand-off's key, `title` `intake hand-off for <project>` | `intake_spool.hours` | when the oldest hand-off was spooled | `intake_spool.owner` (`ops`) |
| Ops-door spool (issue 744: a repeated alert's Tier 2 call waits here for the host drainer, which runs every minute) | its oldest call has waited `ops_spool.minutes` (15): one row for the spool, the oldest call's, with `pending`, `kind` `ops`, `stage` `capture`, `store` `ops-door`, `state` `spooled`; `id` is the call id, `title` the call's. The drainer keeps no attempt count: `attempts` is `null`, and `last_reason` is `malformed request` when the drainer would refuse the file, else `null` | `ops_spool.minutes` | the oldest call file's modification time | `ops_spool.owner` (`ops`) |
| OpenClaw cron job (issue 738: the enabled rows of `openclaw cron list`, as `scheduled.py gateway` caches them in `scheduled-gateway.json` of the state directory) | its last `cron.failed_runs` (2) runs in a row failed (`consecutiveErrors`; a failed last run with no count is one), or its next run time passed more than `cron.late_hours` (6) ago, or the repo declares it (the install-time manifest, `FLEET_SCHEDULED_MANIFEST`) and the gateway lists no row of that name (`run-missing`, since the install). One row per job, the failure first; the cache must have been read within the hour, else the source is unread | `cron.failed_runs`, `cron.late_hours` | the last run (failed), or the missed next run time (late) | the job's agent when it is an owner, else `cron.owner` (`ops`); a declared row whose manifest entry names no agent (one created by hand) falls to `cron.owner` |
| Captain call | not marked stalled: every open call, aged ones included (above, "Aged captain calls stay counted"), is listed in `decisions_open` with its `days_waited` | - | - | - |

- **Shape.** `records[].stalled` and `queue.top[].stalled` are `null` or
  `{since, threshold, owner}` (epoch seconds; `threshold` 0 for a rule with no
  duration, an exhausted job or a passed deadline). `stalled[]` is
  `[{owner, count, items: [{source, id, home_id, title, url, reason, since,
  threshold}]}]` in the config's `owners` order (a count of 0 is kept), oldest
  `since` first. `source` is `backlog`, `issue`, `job`, `thread`, `clip`, `scout`, `scout-judge`, `held`, `installed`, `learnharness`, `shape`, `doc`, `devclaw`, `note`, `cron`, `intake-spool`, `ops-spool`, `intake-index` or `unrouted`; `reason` is
  `no-status-line`, `no-update`, `attempts-exhausted`, `waiting`,
  `past-deadline`, `no-turn`, `no-post`, `buffer-short`, `failed-old`, `running-stuck`, `pending-aged`, `no-output`, `not-judged`, `not-filed`, `behind-main`, `unstamped`, `needs-host-step`, `deploy-failed`, `not-synced`, `not-ready`, `open`, `idle`, `unacknowledged`, `run-failed`, `run-late`, `run-missing`, `spool-aged`, `no-run` or `gap` (a `cron` row's `id` is `<agent>:<job name>`; an `installed` row's `id` and `title` are the component name; a `doc` row's `id` is the doc id and its `title` the report's, `null` before one is filed; a `devclaw` row's `id` is the envelope's `id` and its `title` the `ref`; a `scout-judge` row's `id` is the candidates file's name and it adds `lenses`, the file's line count per lens, also in its `title`; a `note` row's `id` is the note's `id` and its `title` `fm-inbox note from <source>`, never the body). The schema stays `fleet-status-page.v1`; these
  are new optional keys, and a consumer that ignores them is unchanged. The
  dashboard's rendering is its own issue.
- **GitHub issues** come from `gh issue list -R <owner/name> --state open`
  (200 at most; a full page adds an `errors[]` line), read in the same per-repo
  refresh, TTL and 15 s budget as the open PR count and cached beside it in
  `status-open-prs.json`; a failed refresh keeps the last issues, but queue truth
  and the Shape check count a list last read more than twice `FLEET_PR_TTL` ago
  as not read. The body is
  read only for the door's `blocked-on:` line (`external_waits[]`) and is not
  cached.
- **Jobs** come from `jobq.py list --json` in the gateway (`docker exec`, as
  intake), read once per run for both these rows and the jobq items (see "Queue
  items"): one envelope per job, never a label, payload or result.
  `FLEET_JOBS_CMD` replaces the command (empty skips); unset, it is skipped when
  `FLEET_INTAKE_CMD` is set.
- **A2A threads** come from `FLEET_A2A_CMD`, a command printing a JSON list of
  `{thread, owner, deadline, last_turn, state, title}` (times as epoch or ISO;
  a thread whose `state` is completed, failed, canceled or rejected is closed).
  The installer pins `a2a_threads.py` (installed as `lifekit-fleet-a2a.py`), which
  prints the open threads from a cache (`/var/lib/lifekit-fleet/a2a-threads.json`)
  and never calls the gateway. `lifekit-fleet-a2a.timer` (every 20 minutes) fills the
  cache with `--refresh`: it reads the shared A2A envelopes (#542) out of the gateway's
  session records through the openclaw CLI inside the production gateway
  (`openclaw sessions list`, then `openclaw gateway call sessions.get` per session;
  never the config file). The CLI is slow (about 12 s per session, 17-19 s for the
  list), so a pass re-reads only new or changed sessions, newest first, inside a 420 s
  budget counted after the list, saving the cache after each session; a re-read keeps the
  session's earlier cached turns, so envelopes that scrolled out of the 200-message window
  still count. The first fill of ~460 sessions takes about 14 passes (roughly five
  hours); until a pass has attempted every session the source reads as unreadable, not empty. A
  session whose read fails counts as attempted: the cache records it as skipped with its
  reason, keeps its earlier turns, and retries it after an hour, behind the other sessions.
  When more than a quarter of the cached sessions are skipped the source reads as
  unreadable too ("too many sessions unread"), so a gateway-wide read failure never shows
  as an empty queue; one bad session leaves it readable.
  Each finished pass stamps the cache with its time; a cache not refreshed in the last hour
  (six timer runs) reads as unreadable too (`cache is stale`), never as frozen threads. A thread is stalled past its `deadline`, or with
  no turn for the `a2a` hours in `fleet-stalled.json`. With `FLEET_A2A_CMD=` empty
  the source is `{read: false, reason: "intentionally unread: FLEET_A2A_CMD is not set"}`.
- **Clip and scout** thresholds are optional blocks of `fleet-stalled.json`; a
  file without one leaves that source unread (`stalled_sources` says so). The clip
  rows are read from the clip queue directory (see "Clip queue" below); the scout reads
  `FLEET_SCOUT_STATE` (its state dir, `~/.local/state/lifekit-scout` by default for
  the scout's own unit; the publisher does not guess it, so unset the source is
  `read: false`), and a state dir with no candidates file yet is unread, not stalled.
  Scout judging (`scout_judge`) also needs `FLEET_SCOUT_JUDGE`, the firstmate home
  that judges (the scout note's `FM_INBOX_HOME`); unset, a missing `judge_hours`, or a
  home with neither `judged.tsv` nor `digest/` is `read: false`, never all-stalled.
- **Kit's held items** (lifekit-stack#684) come from `FLEET_KIT_HELD_CMD`, a
  command printing the JSON list `scripts/kit-held/kit_held.py check` prints
  (`{id, note, title, since}`: open lines of Kit's daily notes that name a fleet
  task and carry no `(shaping: <id>)` of an existing shaping item). An item is a
  stalled row (`source` `held`, `reason` `not-filed`) once it has waited
  `kit_held.hours`; `stalled_sources.kit_held.open` counts all of them. The installer
  defaults the command to the installed `kit_held.py check`; unset (installed with
  `FLEET_KIT_HELD_CMD=`), or with no `kit_held` block, the source is `read: false`. Setup: docs/runbook.md,
  "Held items become shaping items".
- **Installed components** (issue 689) are an optional `installed` block too. The
  source is the gauge collector's `lifekit_installed.prom` (`FLEET_INSTALLED_PROM`,
  default `lifekit_installed.prom` in the publisher's textfile directory; `docs/runbook.md` "Installed components behind main"): a
  component reading 1 whose oldest uninstalled change is older than
  `behind_hours` is a row. A component with no stamp yet (-1) has no commit to age: the
  first run that sees it starts a clock (`installed-unstamped.json` in the state dir, dropped
  once it is stamped) and it is a row (`reason` `unstamped`) after the same `behind_hours`; a file unset, unreadable or not rewritten for an hour leaves the
  source `read: false`.
- **The two door spools** (issue 744) are optional `intake_spool` (`hours`) and
  `ops_spool` (`minutes`) blocks, each with the usual `owner`. Both hold items
  at the Capture stage, so a row carries `kind`, `stage`, `store` and `state`
  and the store is a detail of it; the oldest waiting item makes the one row of
  its spool, and `stalled_sources.<block>.open` counts every item waiting. A
  spool that could not be read is `read: false`, never read as empty.
- **The deploy's end state** (issue 844) is an optional `deploy` block. The source is
  `deploy-state.json` (`FLEET_DEPLOY_STATE`, default `/var/lib/lifekit/deploy-state.json`; `docs/runbook.md`
  "Deploy ends needs host step"): a `needs-host-step` or `failed` state older than `hours` is one
  `deploy` row (`id` the state, `title` `deploy: <components>` or `last deploy`). `ok`, or a fresher
  state, is no row; a file unset, unreadable or of an unknown state leaves the source `read: false`.
- **The LearnHarness record** (issue 691) is an optional `learnharness` block. The source is
  `.synced-at` (`FLEET_LEARNHARNESS_SYNCED`, default `/var/lib/lifekit/learnharness/data/.synced-at`,
  readable by the admin account through the `lifekit` group; `docs/runbook.md` "learnclaw"), which
  learnharness-sync writes after each pull that succeeded as `YYYY-MM-DDTHH:MM:SSZ`; a failed pull
  leaves it as it was. Older than `hours` is one `learnharness` row (`reason` `not-synced`). The file
  absent (never synced since install), unset or of another shape leaves the source `read: false`.
- **The Shape stage** (issue 695) is an optional `shape` block. Shape is a small
  step (done-when, owner, class, one matrix answer), so an item parked there with
  no timer is the stall this shows: a `shape` row (`reason` `not-ready`) once it
  has been in Shape `shape.days`. It leaves the panel when it leaves Shape: an
  issue that gets `ready` or is closed, a shaping record that is answered (its
  captain hold released) or closed. An issue in Shape is aged by this clock
  only, never also as a `no-update` row; a `held_labels` label does not stop
  the clock, an external wait (`external_waits[]`) is not in Shape at all. A record with no creation date ages from the first run that saw it
  in Shape (`shape-seen.json` in the state dir; dropped once its home is read
  and the record has left Shape). `stalled_sources.shape.open` counts every item
  in Shape, stalled or not; it is `read: false` while a home's backlog or a
  registered project's issues are unread.
- **Open doc-door documents** (lifekit-stack#693) come from `door.py list --json`
  in the gateway (`docker exec`, as the job ages: the door's state is mode 700 to
  its writer and is never read as files). `FLEET_DOC_DOOR_CMD` replaces the
  command (empty skips); unset, it is skipped when `FLEET_INTAKE_CMD` is set. One
  read feeds both the stalled rows and the queue items below. Their threshold is
  an optional `doc_door` block; without it the stalled source is `read: false`.
- **Open needs-you entries** come from Kit's ledger (`FLEET_NEEDS_YOU_LEDGER`, see
  "Queue items"), read once per run for both these rows and the queue items. Their
  threshold is an optional `needs_you` block; without it the stalled source is
  `read: false`. An entry with no readable `opened` date is never a row.
- **Pending finance items** come from `FLEET_FINANCE_CMD` (see "Queue items"), read
  once per run for both these rows and the queue items. Their threshold is an
  optional `finance` block; without it the stalled source is `read: false`. An item
  with no `since` is never a row.
- **Open devclaw goals and tasks** (lifekit-stack#754) come from
  `FLEET_DEVCLAW_CMD` (see "Queue items"), read once per run for both these
  rows and the queue items. Their threshold is an optional `devclaw` block;
  without it the stalled source is `read: false`. `stalled_sources.devclaw.open`
  counts every listed goal and task, stalled or not.
- **fm-inbox notes** (issue 735) are an optional `inbox` block. Each home's
  `state/inbox/*.note` is read for its header (`id`, `at`, `source`; the body
  is never read past the header); a note is a `note` row (`reason`
  `unacknowledged`) once its `at` is `inbox.hours` old. A home with no inbox
  directory has no notes; an unreadable one adds an `errors[]` line and leaves
  `stalled_sources.inbox` `read: false`.
- **The daily unrouted check** (lifekit-stack#687) writes `unrouted.json`
  (`FLEET_UNROUTED_STATE`, `/var/lib/lifekit-fleet/unrouted/unrouted.json` on the
  VPS). Its dead-man is one `unrouted` row (`id` `unrouted-check`, `reason`
  `no-run`, title `the daily unrouted check: rerun unrouted.py --day <day>`, the
  day after the state's `last_day`, the last day processed) once its `ran_at` is
  `unrouted.hours` old; a run that could not read
  the chats records nothing, so the row shows it. The check backfills every missed
  day on its own run, up to 7; each gap it cut past that bound (`gaps` in the
  state) is one more `unrouted` row, `id` `unrouted-gap-<first cut day>`, `reason`
  `gap`, `since` when the check noted it, an alert like the dead-man. With no `unrouted.json` yet, the
  row (titled `the daily unrouted check`) counts from the modification time of its
  directory, the state dir the installer creates, so a check that never ran once
  stalls too; the items source is then `read: false` and adds that time as
  `installed_at`. One read feeds the row and the `unrouted` items below. Unset, or
  missing with no directory either, or with no `unrouted` block, the source is
  `read: false`. Setup: docs/runbook.md, "Daily unrouted check".
- **Failure** of one source empties only its own rows, sets its
  `stalled_sources` entry to `read: false` and adds an `errors[]` line.

## Problems (`status_page.problems`)

What is wrong today, computed mechanically from the stalled rows above (stalled
backlog items, issues, jobs and threads; an exhausted job is the failed
scheduled job). No new detector: red CI on a default branch is not read by the
publisher, so it is not a problem here until a source for it exists.

- **Shape.** `count` (all problems), `shown` (the 3 oldest by first-seen, each
  `{source, id, home_id, owner, reason, label, url, first_seen, age_days}`),
  `more` (`count` minus 3, else 0) and `line`, the one brief line
  `Problems: <what> (<owner>, <n>d); ...; +<N> more`. No problems: `problems`
  is `null` and the brief prints no line.
- **Age** is whole days since the first run that saw the problem, not the item's
  own `since`. The first-seen mark lives in the publisher's state
  (`problems-seen.json`) and is dropped only when a run that read the problem's
  source no longer finds it, so the age resets only when the problem clears; a
  source that could not be read keeps its marks. The backlog's `no-status-line`
  marks of queued records (issue 836: about 100 of them, first seen 2026-11-22)
  go on the first run after that rule stopped covering queued records. An
  unreadable mark file gives `problems: null` and an `errors[]` line.
- **The brief** (`scripts/ensure-today-brief-fleet.sh`) prints `line` exactly,
  as one line of its Fleet part, so the 12-line cap holds.

## Clip queue (`status_page.clip_queue`)

One row per clip channel, read only from the clip queue's own outputs in its
directory (`~/clip-data/queue`; no directory leaves the section `null`). Nothing is written to them and clip is not changed. Per
decision 0019 the queue directories and `events.jsonl` are the owning store;
no derived feed is read.

| Source | What it feeds |
| --- | --- |
| `daily-check.json` (clip-daily-check) | `waiting` (`buffer_waiting`), `buffer_days`, the stall check (`last_post`, `slot`, `checked_at`), and any channel beyond the five |
| `egress.json` | `egress` on every row and the section's `egress` |
| `queue-run.json` | the section's `queue_run` |
| `events.jsonl` (appended by `clip run-queue`) | `events_7d` (`published`, `judged`, `failed` events of the last 7 days) and `last_published_at` (the newest `published` event); only its newest 4 MiB are read |
| `<channel>/{pending,running,done,failed}/` | `counts` (files in each state directory; a state directory the channel lacks counts 0) and `oldest` (age in seconds of the oldest `added:` line in `pending/`); failed and running sources age by file modification time |

- **Rows.** `channels[]` has `cosmos`, `mind`, `neural`, `yc` and `vice-footage`
  always (then any other channel `daily-check.json` lists), each
  `{queue, status, count, oldest, waiting_on, buffer_days, counts, events_7d,
  last_published_at, egress, stalled, stalled_reason, unavailable[]}`:
  `queue`, `count` and `oldest` are decision 0019's names (`count` is `buffer_waiting`, `oldest` the age in seconds); `waiting_on` is `egress` while the egress is not `up`, else `none`; `oldest` is `null` when nothing waits, `buffer_days` as clip counts it,
  `egress` the queue-wide state (`up`, `pc-down`, `relay-down`, `bot-check`,
  `cookies-stale`), `stalled` the flag the stalled sources use (`stalled_reason`
  the first of `no-post`, `buffer-short`, `failed-old`, `running-stuck`, `pending-aged`). Each row also carries the item envelope (see
  "Queue items"): `owner: "clip"` (the clip pipeline), `class: "ops"`, `store:
  "clip-queue"`, `ref` the channel name; no `acceptance`.
- **Unavailable, never zero.** A missing or unreadable input, or a channel absent
  from it, gives `null` for the numbers it feeds and names them in the row's
  `unavailable[]`; a real zero stays `0`. `status` is `unavailable` when the channel
  has no `daily-check.json` entry. A channel with no directory has `counts: null`.
- **Missing sources are said once.** The section's `unavailable[]` lists the
  unreadable input files and `stalled_sources.clip.reason` names them
  (`unread: events.jsonl`) with `read: false`; the inputs that did read still give
  their numbers and stall check. A clip Problems-line mark is kept or dropped by
  whether `daily-check.json` read, not by this flag, so a missing `events.jsonl`
  does not pin it. No directory at all is `{read: false, reason: "no
  clip queue directory"}`. None of these is an `errors[]` line: a
  missing clip output is the clip pipeline's state, not a publisher fault.
- **Section.** `{schema: "fleet-clip-queue.v1", channels[], egress: {state, since},
  queue_run: {at, age_s}, unavailable[]}`.

## Queue items (`status_page.items`)

One record per open item of the low-volume queues that have no record of their
own on the page, each carrying the item envelope of decision 0019 (it extends
0016's): who owns the next move, the class, and the one store that owns the item,
so the dashboard can link through. Read-only; no store is written.

| Source | Read from | `owner` / `class` | `store` | `ref` |
| --- | --- | --- | --- | --- |
| `finance` | `FLEET_FINANCE_CMD`, a command printing a JSON list of `{kind, id, title, acceptance, url, since}` (`kind` one of `alert`, `companion-event`, `thesis-revision`, `recommendation`; the last three keys optional) | `finance` / `finance` | `finance-db` | `url`, else `<kind>/<id>` |
| `needs-you` | `FLEET_NEEDS_YOU_LEDGER`, the path of Kit's `needs-you/open.json` (the installer's read-only bind, see "Wiring"; `kind` `decision`; a missing file is not read, reason `needs-you ledger missing`) | `kit` / `life` | `needs-you` | the entry `id` |
| `jobq` | `jobq.py list --json` in the gateway, the same read as the stalled jobs (`FLEET_JOBS_CMD` replaces it); only jobs `queued` or `running`, `kind` the job's kind | the envelope's `owner` (else the skill that answers the job) / its `class` (else `unclear`) | `jobq` | the job id |
| `doc-door` | `door.py list --json` in the gateway (`FLEET_DOC_DOOR_CMD` overrides; `kind` `document`, `title` the report's, `null` before one is filed) | the entry's `owner` (`reader`) / `life` | `doc-door` | the doc id |
| `devclaw` | `FLEET_DEVCLAW_CMD`, a command printing devclaw's `devclaw tasks --json` (devclaw#1070): a JSON list of envelopes `{id, kind, store, ref, refs, stage, state, since, owner, class}`; an entry whose `id` is not `devclaw:<id>` or whose `store` is not `devclaw` is skipped | the envelope's `owner` / `class`, as given | `devclaw` | the envelope's `ref` |
| `unrouted` | `FLEET_UNROUTED_STATE`, the daily unrouted check's `unrouted.json` (`kind` `unrouted`, `title` `<agent> <day>: <quote>`, `origin` the agent, `state` `filed <door receipt>` or `not filed`; the asks and promises of the last 7 days with no receipt; a missing file is not read) | `firstmate` / `unclear` | `unrouted` | the item's fingerprint |
| `intake-index` | `FLEET_INTAKE_INDEX`, the intake `index.md` (issue 740; kind `idea`, `title` the row's, `ref` its source URL, `origin` its origin, `since` its date at midnight UTC; `stage` `Capture` (no verdict yet), `Evaluate` (`park`) or `Shape` (`accept`/`adopt` with no `status`); `state` `submitted` with `native_state` `captured`, `parked` or `accepted`; a row with a `status` or a `drop` is no item here, and only the newest row of a source counts; a missing file or a row of an unknown width is not read) | `firstmate` / `unclear` | `intake-index` | `<source>@<rubric>` |

- **Shape.** `items[]` is `[{id, source, kind, title, owner, class, store, ref,
  since, acceptance, origin, state, fingerprint, thread, stage, profile}]`
  (decision 0019): `id` is `<store>:<native id>`, `since` the item's own time
  (epoch, `null` when it has none), `acceptance` its one-line done-when, `origin`
  its door, `fingerprint` its content hash (the #1023 repeat rule across stores),
  `thread` its conversation, `stage` its stage as the source names it, `state` its
  **A2A name** (`submitted`, `working`, `input-required`, `auth-required`,
  `completed`, `failed`, `canceled`, `rejected`) and `profile` `{id, version}`,
  the flow it belongs to (`finance`, `life`, `mail-doc`, `build`, `chat-ask`, each
  at version `1`; a job or devclaw envelope that names its own profile, as an
  object or `id@version`, wins, and one without a usable id and version is
  `null`, never a guessed version; jobq items carry none otherwise). **Every item
  carries every one of those keys, `null` when its source does not hold it:** a
  record without one still publishes, never fails.
  A source's own state is mapped to its A2A name (doc-door `report-pending` ->
  `submitted`, `drive-pending`, `copy-pending` and `log-pending` -> `working`;
  unrouted `not filed` -> `submitted`, `filed <receipt>` -> `working`; devclaw
  `new`, `pending` -> `submitted`, `running`, `in_progress` -> `working`,
  `blocked` -> `input-required`, `done` -> `completed`, `cancelled` ->
  `canceled`); a state with no mapping publishes `state: null`, and whenever the
  native name differs from the A2A one it is kept in `native_state`. A needs-you
  record carries the ledger entry's own `origin` (`main`, `telegram`, `a2a:<agent>`
  or `subagent`; `null` when the entry has none) and the `acceptance` line "The owner
  answers in Kit's chat", with its options when it has them.
  A jobq record adds its `stage` (the pipeline stage the item carries, `Capture` to
  `Learn`; else the queue's own, `queued` or `running`), its `type` when it has one
  (`idea`, `ask`, `alert`, `scout`, `needs-you`, `doc`), its A2A `state`
  (`submitted`, `working`), and `fingerprint` and `thread` when its envelope has them;
  a queued one adds `waiting_on` (`egress`: its probe host must answer through the
  egress, by default the PC relay; `turn`: it runs when no other job is running;
  `claim`: a record-only item nobody has claimed) and
  `waiting`, that reason in one line.
- **devclaw items** publish the envelope's fields as given: `id` (already
  `devclaw:<id>`), `kind` (`goal`, `task`), `ref`, `refs` (every issue of a
  goal), `stage`, `state`, `owner` and `class`, with `since` turned into the
  page's epoch, plus `origin`, `acceptance`, `fingerprint`, `thread` and `profile` when the
  envelope has them. The export carries no issue text (the issue owns the item),
  so the `title` is the `ref`. The `state` is mapped to its A2A name as above.
- **Sources.** `item_sources` is `{finance, needs_you, jobq, doc_door, devclaw, unrouted, intake_index}`, each `{read, reason}`
  like `stalled_sources`: unset, the source is `read: false` and says so. An
  unreadable source adds an `errors[]` line; an item matching `CREDENTIAL_RE` is
  withheld and counted in `errors[]`.
- **The finance command.** `finance_items.py` (installed as
  `/usr/local/bin/lifekit-fleet-finance.py`) is the VPS's `FLEET_FINANCE_CMD`: it
  prints finance-sentry's pending thesis revisions and recommendations (not yet
  expired) and the companion events Ledger has not delivered (held-for-digest left
  out), each with a one-line `acceptance` and an epoch `since`. The list is the
  raw table read and does not apply finance-sentry's reconcile step
  (`SyncFailureReconciler`): a resolved alert's companion event can still show
  until Ledger next polls the pending-events API, and a held-for-digest event
  appears late, only once a Ledger poll promotes it. finance-sentry is
  multi-user, so every list holds only the owner's rows: `FLEET_FINANCE_OWNER`
  is the owner's finance-sentry `UserId` (a GUID, host config), passed to psql
  as a variable; unset or empty, the command queries nothing and exits nonzero
  with `finance owner not configured`, so the source reads `read: false`. `--base-url <the
  app's public URL>` adds a companion event's app link as `url`; the others carry
  none. It reads with one SELECT through `docker exec` into finance-sentry's
  postgres container (by compose labels), in a read-only session, and exits
  nonzero printing nothing when it cannot read. It also prints the owner's
  finance decisions of the last 7 days, `kind: decision` rows (a thesis revision
  or recommendation the owner confirmed or rejected, `since` the decision time):
  the items reader skips them, and they feed "Goal outcomes".
- **The devclaw command.** `devclaw_items.py` (installed as
  `/usr/local/bin/lifekit-fleet-devclaw.py`) is the VPS's `FLEET_DEVCLAW_CMD`: it
  runs devclaw's own read-only export, `devclaw tasks --json`, with `docker exec`
  in the devclaw container (compose project `devclaw`, service `devclaw-mcp`, by
  labels) and prints its list unchanged. The export opens devclaw's state
  read-only and prints no issue text or session content. A failed read (no
  container, a failing command, output that is not a JSON list) exits nonzero
  printing nothing, so the source reads `read: false` with an `errors[]` line
  and the rest of the page still publishes.
- **Wiring.** The installer carries `FLEET_NEEDS_YOU_LEDGER`, `FLEET_FINANCE_CMD`,
  `FLEET_FINANCE_OWNER` (refused unless a GUID), `FLEET_DEVCLAW_CMD` (and `FLEET_SCOUT_STATE`, `FLEET_SCOUT_JUDGE` for the stalled sources, `FLEET_UNROUTED_STATE` for both) into the
  unit, each only when set and non-empty. `FLEET_KIT_HELD_CMD` is carried too, defaulting to
  the installed `kit_held.py check` (see "Kit's held items" above), and `FLEET_A2A_CMD`,
  defaulting to the installed `a2a_threads.py` (see "Stalled items" above). The ledger defaults to Kit's
  (`/srv/openclaw/config/agents/kit/workspace/needs-you/open.json`); since Kit's
  workspace is not the admin account's to read, the unit binds the ledger's
  directory read-only at `/run/lifekit-fleet-needs-you` and points the variable
  there. Installed with `FLEET_NEEDS_YOU_LEDGER=`, the unit carries no ledger and
  needs-you is not read.
- **Schema.** Still `fleet-status-page.v1`: `items`, `item_sources` and the clip
  rows' envelope keys are new optional keys, and a consumer that ignores them is
  unchanged. The dashboard's rendering is its own issue.

## Pipeline view (`status_page.pipeline`)

Decision 0019 ("Four stores, one pipeline"): one pipeline, separated by item type,
through six stages (Capture, Evaluate, Shape, Build, Deliver, Learn). The
publisher emits one row per item type x stage, never one per store; the store is
a detail of the row. Rows come from what the same run already read: no store is
read twice or written.

`{id, type, stage, owner, stores, count, oldest_age_s, threshold_s,
read, reason, stalled}`, in stage order, `id` being `<type>:<stage>`:

- `type` is `build`, `idea`, `scout`, `clip`, `finance`, `doc`, `ask`, `alert` or
  `ops`; `stage` is `capture`, `evaluate`, `shape`, `build`, `deliver` or `learn`.
- `stores` are the native stores counted into the row (today the legacy store of
  each type: fleet-store sources, `gh`, `clip-queue`, `finance-db`). An item is
  never counted twice: a GitHub issue owns a build item, so a queued or in-flight
  backlog record that links an open issue, or a devclaw goal that refs one, is
  that issue and is left out of the count (and of its `oldest_age_s` and
  `stalled`); one with no open issue behind it is its own build item.
- `count` adds the counted stores, `oldest_age_s` is the oldest of them (null
  when nothing waits), `threshold_s` the tightest rule among them and `stalled`
  how many items are past their own rule; `threshold_s` and `stalled` are null
  when no rule governs the row (no threshold in `fleet-stalled.json`). `stalled`
  counts only stalled rows of the row's own items, so it never exceeds `count`.
- `owner` is the `owner` of the row's source in `fleet-stalled.json` (the GitHub
  block's `default_owner`), the same owner its stalled rows carry. It is null when
  no store of the row has one there (jobq, A2A, the backlog) or when the
  stores name different owners.
- **Alerts are their own row.** The stalled rows that are signals, not items of a
  queue (the daily unrouted check's dead-man `no-run`, a job past its attempts,
  a clip channel's own rules: `no-post`, `buffer-short`, `failed-old`,
  `running-stuck`), count in `alert:capture` (store `stalled-rules`; `stalled`
  equals `count`), never in the row of the queue they were raised on, and a
  queued job past its attempts is left out of `ops:build`'s count. The row is
  read only when the unrouted check, the job queue and the clip queue all are.
- **Unread is never zero.** A row is `read: false` with a `reason` and null
  `count`, `oldest_age_s` and `stalled` when any counted store is unset,
  unreadable or has no adapter yet (a partial sum is never published as the
  whole; with several stores the reason names each). A source read as empty is
  `read: true`, `count: 0`. A GitHub list that hit the 200-issue limit is
  unread too: the oldest issues are the ones dropped.

| `id` | Counted stores (source) |
| --- | --- |
| `ask:capture` | `fm-inbox` (inbox notes), `unrouted` |
| `idea:capture` | `intake-spool` (held hand-offs; `stalled` counts the `intake_spool.hours` row), `intake-index` (rows with no verdict yet; `stalled` counts the `evaluate-pending` rows) |
| `ops:capture` | `ops-door-spool` (spooled Tier 2 calls; `stalled` counts the `ops_spool.minutes` row, unread when `FLEET_OPS_SPOOL_DIR` is unset) |
| `alert:capture` | `stalled-rules` (the dead-man and spent-job stalled rows) |
| `scout:evaluate` | `scout` (announced candidate days not yet judged) |
| `idea:evaluate` | `intake-index` (parked rows; `stalled` counts the `recheck-due` rows, unread when `FLEET_INTAKE_INDEX` is unset or the index cannot be read) |
| `idea:shape` | `intake-index` (`accept`/`adopt` rows with no `status`; `stalled` counts the `not-shaped` rows; a `shaping` row is counted by `build:shape`) |
| `finance:evaluate` | `finance-db` |
| `ask:shape` | `kit-notes` (Kit-held), `needs-you` |
| `build:shape` | `backlog-dispatch` (the Shape clock: records and issues with an owner ask, not `ready`) |
| `build:build` | `gh` (open issues of registered projects, less those in Shape and the external waits), `backlog-dispatch` (queued and in-flight records linking no open issue), `devclaw` (goals and tasks with no ref to an open issue) |
| `clip:build` | `clip-queue` sources in `pending/` (read only when every channel is) |
| `ops:build` | `jobq` |
| `ask:build` | `a2a` open threads |
| `clip:deliver` | `clip-queue` buffer (`buffer_waiting`); no rule stalls a buffered clip, the channel rules are alerts |
| `doc:deliver` | `doc-door` |
| `build:deliver` | `release-gauge` (components behind main) |
| `ops:deliver` | `openclaw-cron`: no status-page adapter (the summary's `scheduled` list), unread |
| `ask:learn` | `decision-measures`: no adapter yet, unread |

When a type's store moves to the fleet store, its row changes its `stores`, not
its key. Optional key; `fleet-status-page.v1` is unchanged for consumers that
ignore it. The sources that gained `open`/`oldest` for this (`shape`, `kit_held`,
`a2a`, `scout_judge`, `installed` in `stalled_sources`) add them as optional keys.

## Goal outcomes (`status_page.goal_outcomes`)

The life-side scoreboard: per goal of the vault's goals page, in its rank order,
what landed in the last 7 days in the owner's terms, not PR titles.

- **The goal map.** `fleet-goals.json` (beside the helper, installed as
  `/usr/local/bin/lifekit-fleet-goals.json`; `FLEET_GOALS_CONFIG` overrides) names
  the goals page (`page`, under `FLEET_VAULT`), the window (`days`), the machine
  repos (`machine`), and per goal its `anchor` (the line the page names it with)
  and the `repos`, `stores` and job `classes` that feed it. A repo, store or class
  feeds at most one goal; a machine repo (the fleet's own: lifekit-stack,
  fleet-policy, memory, firstmate) feeds none, since it is how the work is done,
  not an outcome. A missing or malformed map publishes `goal_outcomes: null` with
  an `errors[]` line.
- **Rank.** Goals are ordered by where their anchor sits on the goals page. A goal
  the page no longer names is left out, and a numbered goal heading (`## N. ...`)
  the map lacks is named, each with an `errors[]` line; an unreadable page keeps
  the map's order.
- **Outcomes.** Each is `{text, kind, ref, at}` (`at` epoch seconds), newest
  first, at most 20 per goal; `landed_count` counts them all, and a goal with
  none publishes `landed_count: 0` and `outcomes: []`, never no row. `since` is
  the window's start.
  - `pr`: a PR of a goal repo the fleet merged in the window (a `task.merged`
    event in a home's `state/fleet-ledger.jsonl`), whose first closing issue that
    carries a Done when gives the text (its inline text, else its bullets joined
    with `; `). A PR whose issues carry none is not an outcome. The PR and issue
    are read with `gh`, at most 15 s a run and none once the run is 40 s old
    (the helper is bounded to 50 s); a merged PR's answer is cached in
    `status-goal-prs.json` until it leaves the window, so a backlog converges over a few runs while
    `goal_sources.pr` reads `read: false`.
  - `item`: a job the queue finished in the window that carries an `acceptance`
    line (the text), mapped by the `jobq` store, else its class.
  - `clip`: a clip the queue published in the window (`events.jsonl`), mapped by
    the `clip-queue` store; `ref` is its URL. The text is `<channel> clip
    published`, plus `, public <day>` when the upload is scheduled to go public
    or `, private` when it went up private with no schedule (clip's default); a
    private upload still counts, and a later `made_public` event is not read.
  - `finance`: a finance decision (the finance command's `decision` rows), mapped
    by the `finance-db` store; `ref` is `<kind>/<id>`.
- **Withheld.** An outcome that matches `CREDENTIAL_RE` is left out and not
  counted, with one `errors[]` line; the rest of the page still publishes.
- **Sources.** `goal_sources` is `{page, pr, clip, finance, jobq}`, each `{read, reason}` (`page`: whether the goals page was read for the rank).
- **Schema.** Still `fleet-status-page.v1`: both keys are new optional keys. The
  dashboard's rendering is its own issue.

## Decision measures (`status_page.decision_measures`)

Decision 0017's three measures, so the page shows whether the owner is being
asked less: calls that reached them (target under 10 a week by 2026-12-21), how
often they picked the recommendation, and their reversals (each one a
calibration miss). `decision_measures.py` (beside the script; installed as
`/usr/local/bin/lifekit-fleet-measures.py`, the unit's `FLEET_MEASURES_CMD`)
prints the object and `fleet_status.py` publishes it as given. It is read-only:
it runs fleet-policy's `register --json` (`fleet-register.v1`, the `numbers`
of docs/register.md there) twice, `--week current` for this week and no
`--week` for the last completed one, without `--out`, so fleet-policy writes
nothing. The command is `FLEET_POLICY_BIN` (default
`~/.local/bin/fleet-policy` of the admin account the unit runs as). fleet-policy's
`register --json` is the only source: it has no separate measures output.

```json
{"read": true, "reason": null, "source": "fleet-policy register --json",
 "target": {"measure": "reached_him", "under_per_week": 10, "by": "2026-12-21", "decision": "0017"},
 "this_week": {"read": true, "reason": null, "week": "2026-W50", "from": "2026-12-07",
               "to": "2026-12-13", "complete": false, "recorded": true,
               "reached_him": 7, "reached_him_by_actor": {"agent": 1, "lifekit-vps": 6},
               "reached_him_by_home": {"fm-vps": 7}, "answered": 4,
               "picked_recommendation": 3, "recommendation_pick_rate": 0.75, "reversals": 1},
 "last_week": {"read": false, "reason": "fleet-policy register unreadable (TimeoutExpired)"}}
```

- **Counts.** `reached_him` is the distinct calls filed in the week, split by who
  filed them (`reached_him_by_actor`) and where from (`reached_him_by_home`).
  `answered` are the answers whose recommendation is known and
  `picked_recommendation` those that took it, `recommendation_pick_rate` their
  share. `reversals` are the owner's reversals dated in the week. A week whose
  `complete` is false is "so far". Only these counts are published, never an
  item, subject or answer.
- **Missing is not zero.** A week whose read fails (no fleet-policy, a failing
  or slow command, output that is not a `fleet-register.v1` document) is
  `{read: false, reason}` with no counts. A week no decision record reaches back
  to is `read: true, recorded: false` with every count `null`, as fleet-policy
  gives it. A count that is not a non-negative integer is `null`. The top-level
  `read` is true only when both weeks were read, and `reason` names the unread
  ones.
- **The target.** `target` is decision 0017's, kept in `decision_measures.py`:
  `reached_him` under 10 a week by 2026-12-21.
- **Unset or failing.** With `FLEET_MEASURES_CMD` unset the key is
  `{read: false, reason: "FLEET_MEASURES_CMD is not set"}`; a command that fails
  or prints anything but a JSON object gives `{read: false, reason}` and an
  `errors[]` line. The rest of the page still publishes.
- **Wiring.** The installer carries `FLEET_MEASURES_CMD` into the unit,
  defaulting to `python3 /usr/local/bin/lifekit-fleet-measures.py` (set but
  empty: not read).
- **Schema.** Still `fleet-status-page.v1`: `decision_measures` is a new optional
  key. The dashboard's rendering is its own issue.

## Queue truth (`status_page.queue_truth`)

A queued build row should mean an open issue labelled ready that a worker can
pick up, or carry its real wait as a hold; a ready issue should have a row
(issue 1020). `fleet_status.py` checks both every run from what it already
read: every home's backlog (done rows of any age included) and the open issues,
with their labels, of each registered project and of each repo only a done row
older than the 7-day window names (refreshed after the projects' own, in the
same 15 s budget). It writes nothing to either. A repo no backlog row of any age
names in any home is not checked; `note` says so. Nor are the ready issues of a
repo only old done rows name whose issues could not be read (issues disabled, a
deleted repo): `note` names it, the sides stay read, and its refresh is not
tried again for `FLEET_PR_TTL` (a queued row naming one of its issues leaves
`rows` unread).

```json
{"read": true, "reason": null, "ready_label": "ready",
 "note": "a repo no backlog row of any age names in any home is not checked",
 "rows": {"read": true, "reason": null, "count": 1, "offenders": [
   {"id": "t-abc", "home_id": "fm-vps", "title": "alpha#12", "issue": "o/alpha#12",
    "url": "https://github.com/o/alpha/issues/12", "reason": "not-ready"}]},
 "issues": {"read": true, "reason": null, "count": 1, "offenders": [
   {"issue": "o/alpha#14", "title": "Fix it", "url": "https://github.com/o/alpha/issues/14",
    "reason": "row-done", "rows": ["fm-vps/t-old"]}]}}
```

- **Rows** (`rows`): every `queued` ship record with no hold (a held row carries
  its wait and is never listed) whose issue is not open and labelled ready.
  The row's issue is its first GitHub issue link, else the `<repo>#<n>` its
  title starts with (the short repo name resolves through the projects table);
  an issue named later in the title is prose. `reason` is `no-issue` (the row
  names none), `unknown-repo` (its repo is no registered project), `not-open`
  (closed, or not among the open issues) or `not-ready` (open, unlabelled).
- **Issues** (`issues`): every open issue labelled `shape.ready_label`
  (`ready`) of a registered project that no queued, held or in-flight row names
  (`no-row`), or that only done rows name (`row-done`, listed in `rows`).
- **Missing is not zero.** A side whose sources were not all read (a home's
  backlog unreadable or at the 1000-row list limit, an issue list not read,
  last read more than twice `FLEET_PR_TTL` ago or at the 200-issue limit,
  `FLEET_GH` empty) is `read: false` with a `reason` and `count` and
  `offenders` `null`. The top-level `read` is true only when both sides were.
- **The notice.** `queue_truth_alert.py` (beside the script; installed as
  `/usr/local/bin/lifekit-fleet-queue-truth-alert.py`, `FLEET_QUEUE_TRUTH_ALERT`
  overrides) runs after each publish. It keeps a clock per side in
  `STATE_DIR/queue-truth-alert.json`: a count above zero starts it, a zero
  stops it, an unread side leaves it. Once a clock has run a day, on a run
  that reads its side above zero, it sends one
  `wait` envelope (`source` `fleet`, `subject` `queue-truth`, the offenders by
  row id or issue) through notify-relay with `docker exec`, then again each day
  while a count stays above zero. `FLEET_NOTIFY_DOCKER` overrides the docker
  binary; empty, the clocks run and nothing is sent. A failure is logged and
  retried next run, never fatal to the publish.
- **Schema.** Still `fleet-status-page.v1`: `queue_truth` is a new optional
  key. The dashboard's rendering is its own issue.

## Delivered decisions (`status_page.delivered`)

When every item of an accepted decision record is closed, the publisher marks the
decision delivered, once, and posts a 3-line outcome (no model: it is composed from
the record and its closed items). The dashboard's fleet page reads it from
`status_page.delivered`; the 08:30 `today-brief` carries it through
`relay.sh status` (`scripts/ensure-today-brief-fleet.sh`).

- **Records** are `FLEET_VAULT/system/decisions/NNNN-*.md` with `status: accepted`.
  A record's items are its frontmatter `items: [owner/repo#N, ...]`; a record without
  one takes its items from `backfill` in `fleet-decisions.json` (installed beside the
  helper as `lifekit-fleet-decisions.json`; `FLEET_DECISIONS_CONFIG` names another
  file), which is how 0015 and 0016 are posted on the first run. A record with no
  items is never delivered.
- **Closed** is `gh issue view` (`FLEET_GH`, cached in `status-decisions.json`; a
  closed issue for good, an open one for `FLEET_PR_TTL`). An item gh cannot read
  counts as open and adds an `errors[]` line.
- **Once.** The mark lives in the publisher's state, `decisions-delivered.json`
  (never the vault), with the outcome text kept verbatim. An unreadable mark file posts
  nothing (`delivered` is `null`) rather than risk a repeat.
- **Shape.** `delivered[]`, oldest first: `{id, title, date, delivered_epoch,
  brief_date, lines: [shipped, changed, still open], items: [{ref, title, url,
  closed_at}]}`. `changed` is the record's `summary`; `still open` is its optional
  `still_open:` line, else "nothing from this decision".
- **Brief.** `brief_date` is the one brief that carries the outcome: the first brief
  (`brief` `at`/`tz` in the config) after delivery that no other outcome holds, so a
  brief carries at most one outcome, three lines, and the 12-line cap holds.

## Queue runway (`queue_runway`)

One number pair for the owner: what the weekly quota still buys against the work
that is open, and when the queue clears. `queue_runway.py` (beside the script;
installed as `/usr/local/bin/lifekit-fleet-runway.py`; `FLEET_QUEUE_RUNWAY`
overrides) builds it every run, after `status_page`, and the publisher puts it in
the summary. The dashboard's fleet page reads it; the card is the dashboard's.

| Field | Meaning |
| --- | --- |
| `schema`, `computed_epoch` | `fleet-queue-runway.v1`, the publish time |
| `workable_queue` | **W**: the status page `records[]` that are `queued` or `in_flight`, of kind `ship` or `task`, with no `hold`, all on-host homes. A held record (a captain call, a date-gated `future` hold, the parked clip freeze, an outside wait) is the page's `held` state and never counts; `ops` (host steps), `captain`, `scout` and `trial` records are not queue work |
| `yield_per_percent` | **r**: merges per 1 percent of weekly quota over the last 7 days, `inputs.merges_7d / inputs.quota_used_percent_7d` |
| `capacity` | **C**: `inputs.weekly_percent_left × r`, the merges the quota still buys before the reset |
| `balance` | `C − W`: positive is quota to spare this week, negative is items carried into next week |
| `clear_by_epoch`, `clear_by_state` | The forecast time the queue empties (below), and `forecast`, `clear` (W is 0: `clear_by_epoch` is now), `not_within_horizon` (it does not empty within 8 weeks, or nothing merges: `clear_by_epoch` null) or `unknown` |
| `host_steps_waiting` | `queued` `ops` records with no `hold`: host steps waiting for hands. Published beside the runway and never in W, C or the forecast: they do not clear with quota |
| `inputs` | `merges_7d` (distinct home and task `task.merged` events in the last 7 days, every home's `state/fleet-ledger.jsonl`), `quota_used_percent_7d`, `weekly_percent_left`, `weekly_resets_at` and `quota_exhausted_at` (epoch), `merges_per_day` (`merges_7d / 7`), `intake_7d` and `intake_per_day` (`intake_7d / 7`) |
| `unknown` | `{<field>: <reason>}` for every field above that is null because an input was missing or unusable; `{}` when everything is known |

- **Quota inputs** are the publisher's own sanitised copies (above, "Quota history
  and snapshot"), as the previous run left them: at most a run old, and no account
  key is read. `weekly_percent_left` and `weekly_resets_at` are the snapshot's
  `seven_day` window; the snapshot is unusable when it is missing, over an hour old
  (the gauge refreshes every 5 minutes), has no `seven_day` window, or its reset has
  passed. `quota_used_percent_7d` sums, per account slot in `quota.jsonl`, each
  `seven_day.percent_used` sample's rise over the sample before it, and after a
  reset (the reading drops, or `resets_at` moves by over an hour) the new window's
  whole reading, from the last sample at or before 7 days ago; the history is
  unusable when it has no sample in the last 3 hours or none within 2 hours of 7
  days ago. 0 percent used leaves r unknown, never infinite.
- **Merges** are unknown when any home's ledger cannot be read: a partial sum would
  read as a slow week. An empty ledger is a real 0.
- **Intake** is the `ship` and `task` records with no `hold`, open or done, whose
  `created` date is today or one of the six UTC days before.
- **Clear-by.** From now, merges drain the queue at a pace while new items arrive
  at `intake_per_day`. This week the pace spends C by the quota tool's
  `projected_exhausted_at` when the snapshot's `limiting_window` is `seven_day` and
  it falls before the reset (`inputs.quota_exhausted_at`), else at
  `merges_per_day` until C is spent or the week resets; from exhaustion to the reset
  nothing merges and the queue only grows. Each later week buys `100 × r` merges at
  `merges_per_day`. The first moment the queue reaches 0 is `clear_by_epoch`; 8
  weeks without it is `not_within_horizon`.
- **Unknown, never zero.** A null field is named in `unknown` with its reason, and a
  field computed from it is null with the same reason. With no status page, or
  one reporting a home's backlog unreadable, W, the host steps, the intake and
  the forecast are unknown; with no usable quota or ledger,
  r, C, the balance and the forecast are. A helper that fails, overruns (30 s) or
  prints anything matching a credential pattern publishes `queue_runway: null`;
  the rest of the summary publishes as before.

## Daily fleet metrics (`OUT_DIR/metrics/daily.jsonl`)

Each home's `data/fleet-metrics/daily.jsonl` (schema `fleet-metrics-daily.v1`, one
row per date per home, appended by that home's capture job) is validated and
copied to `OUT_DIR/metrics/daily.jsonl`, world-readable, beside
`home-summary.json`. The dashboard reads this file, never the home.

- **Guards** match the reports': a regular file whose real path lies under the
  home's `data/`, at most 4 MiB, free of credential patterns; otherwise the home
  contributes nothing and the reason is logged.
- **Validation** per row: the schema tag, `date` as `YYYY-MM-DD`, `home` equal to
  the publishing home's id, `computed_at`, boolean `partial`/`backfilled`,
  non-negative integer counts, a non-negative `stall_task_hours`, `asks_new`
  (`t0`, `t1`, `t2`, `untiered`), `by_tier` (`runs`, `first_pass` per tier), and
  number-or-null gauges. A bad row is skipped and counted on stderr; it never
  stops the summary. Only the schema's fields are published; unknown ones are
  dropped.
- **One row per (date, home)**: the last valid row in file order wins, and it
  replaces a row already published for that date, so a rerun or a final row
  superseding a `partial` one never duplicates. Rows already published stay
  until a newer row for their date replaces them, so history survives the source
  being trimmed. The file is sorted by date, then home.
- **Atomic and quiet**: temp file plus rename, only when the content changed. A
  missing or wholly invalid source leaves the file as it was. A write failure is
  logged and fails the run (the summary is already published).

## Quota history and snapshot (`OUT_DIR/metrics/quota.jsonl`, `quota-snapshot.json`)

Both files are percentages, reset times and slot numbers only: no account key,
email, plan detail, source tool or error text ever leaves the host.

- **`quota.jsonl`**: each home's `data/fleet-metrics/quota.jsonl` (hourly
  `quota-axi` samples), under the daily metrics' guards (regular file under the
  home's `data/`, at most 4 MiB), reduced to
  `{ts, slot, five_hour, seven_day, fable_week}` where each window is
  `{percent_used, resets_at}` (`resets_at` an ISO time; both `null` for an
  unreadable sample). `slot` is stable: the account key's slot in
  `QUOTA_SLOT_MAP` (`"<key>=<slot> ..."`, host config) if pinned there, else the
  next free slot the first time the key is seen, kept in a private slot ledger
  (`quota-slots`, sha256 of the key to slot, mode 600) under the publisher's
  state directory (`FLEET_STATE_DIR`, else `STATE_DIRECTORY`, else
  `~/.local/state/lifekit-fleet-publisher`), never under `OUT_DIR`, and never
  reassigned; `null` for a row with no key, and a row whose key has no slot
  (characters outside `A-Za-z0-9._:-`) is skipped. A row with a non-integer `ts` or a percentage outside
  0-100 is skipped. One row per (`ts`, `slot`), the later winning, sorted by
  `ts`; rows already published stay when the source is trimmed. The file is
  rewritten only when its content changed. A source with a credential pattern
  is not published.
- **`quota-snapshot.json`**: the quota gauge's textfile
  (`QUOTA_PROM`, default `TEXTFILE_DIR/claude_quota.prom`) as
  `{schema: "fleet-quota-snapshot.v1", generated_epoch (the file's mtime), windows: {<window id>: {percent_remaining, burn_multiple, reserve_percent_points, resets_at (epoch)}}, runway_seconds, projected_exhausted_at (epoch), runway_status, limiting_window}`.
  The gauge's source is `quota-axi`'s one active account, so the snapshot has no
  slot. Absent when the gauge file is missing.
- A failed write is logged and fails the run; missing sources leave the files as
  they were. The dashboard backend's `backend/infra.json` needs entries for the
  two new files before it can serve them.

## Taken for you feed (`OUT_DIR/taken-for-you.json`)

The actions the fleet took under a standing ruling instead of asking the owner
(permission engine, `agent-behavior.md#P16`), one short line each, newest first,
for the dashboard's "Taken for you" feed. `taken_feed.py` (beside the script;
installed as `/usr/local/bin/lifekit-fleet-taken.py`; `FLEET_TAKEN` overrides)
builds it and the publisher writes it world-readable, atomically, beside
`home-summary.json`. Nothing is pushed or sent: the dashboard reads the file.

**Sources**, read-only, from `FLEET_POLICY_DIR` (default
`~/.local/state/fleet-policy` of the admin account the unit runs as):

| File | Fields read | Becomes |
| --- | --- | --- |
| `p16.jsonl` (permission engine audit log) | `ts`, `ruling`, `subject`, `outcome`; also `class`, `actor`, `home` | one item as written |
| `self-calls.jsonl` (calls the fleet answered itself) | `ts`, `question`, `home`; the ruling is the first `P<n>`, `Tier <n>` or `Q<n>` cited in `record` | `subject` = the question, `outcome` = `self-answered`, `ruling` = the one cited (else `self-answered`); `answer` and `record` are never published |

```json
{"schema": "fleet-taken-feed.v1", "generated_epoch": 1800000000,
 "sources": {"p16": {"read": true, "lines": 12, "skipped": 1},
             "self_calls": {"read": false, "lines": 0, "skipped": 0}},
 "items": [{"id": "p16-0123456789abcdef", "source": "p16", "ts": 1799999000,
            "ruling": "P8", "subject": "lifekit-dashboard#212", "outcome": "merged",
            "line": "merged lifekit-dashboard#212 (P8)",
            "class": "github.merge-green", "actor": "firstmate", "home_id": "fm-vps"}]}
```

- **`items`** merge both logs, newest `ts` first (ties by `id`), at most 200.
  `line` is `<outcome> <subject> (<ruling>)`. `ts` is epoch seconds, from a
  number or an ISO 8601 time in the log. `class`, `actor` and `home_id` are
  `null` when the log has no such field (self-calls carry no class or actor).
- **`id`** is stable: `p16-` or `self-calls-` plus the first 16 hex of the
  sha256 of the raw log line (with its occurrence number, so a line repeated
  verbatim stays two items). The dashboard keys a reverse action on it; it
  survives reruns and the tail moving, and changes only if the line does.
- **Text**: every string is one line (control characters become spaces);
  `subject` is cut at 160 characters with `…`, the other fields at 64. No free
  text beyond the subject line is published. An item matching a credential
  pattern is withheld and counted as skipped, and the whole file is checked
  again before it is written.
- **Skipped lines**: a line that is not a JSON object, is over 64 KiB, or lacks
  a parseable `ts` or a non-empty `subject`/`outcome`/`ruling` (self-calls:
  `question`) is skipped and counted in `sources.<name>.skipped`; `lines` is
  the non-blank lines read. Only the last 4 MiB of a log is read (a cut first
  line is dropped, not counted).
- **Missing sources**: a log that does not exist or is not a regular file shows
  `read: false`. When neither exists the file is not written and the previous
  one stays; an existing but empty log is `read: true` with no items.
- **Failure**: a helper that fails, overruns 20 s, or prints non-JSON is logged
  and fails the run; the summary is already published. A missing helper script
  is only logged, as for the status page. The dashboard backend's
  `backend/infra.json` needs an entry for the file before it can serve it.

## Screen changes feed (`OUT_DIR/screen-changes.json`)

The open pull requests, and those merged in the last 7 days, that add, change or
remove a screen-baseline image (`*-linux.png`), with the images, for the dashboard's "Screen changes" section.
The shape is the dashboard's contract (`docs/SCREEN-CHANGES.md` in
lifekit-dashboard): schema `fleet-screen-changes.v1`, `generated_epoch`, and
`items[]` of `id`, `home_id`, `repo`, `pr`, `title`, `url`, `state`
(`open|merged`), `ts`, `merged_epoch` (merged items only), `screens[]`
(`name`, `status` `changed|added|removed`, `before`, `after`). `screen_changes.py`
(beside the script; installed as `/usr/local/bin/lifekit-fleet-screens.py`;
`FLEET_SCREENS` overrides) writes the file and the images itself, world-readable
and atomically, the images first, beside `home-summary.json`. Nothing is pushed.

- **Source**: `gh` (`FLEET_GH`, read-only: `pr list` open and merged, and GET `compare` and
  `contents`) for the repos in `FLEET_SCREEN_REPOS` (space-separated
  `owner/name`; default `lifekit-hq/lifekit-dashboard`; empty turns the feed
  off). A repo outside that list is never read. Only paths matching
  `<name>-<project>-linux.png` are fetched, before at the PR's merge base and
  after at its head; an image must be a PNG of at most 4 MiB, else the screen is
  skipped (so is one missing the image its `status` needs).
- **Items**: one per PR with at least one such screen, at most 20, newest `ts`
  first (the head commit's time, else the PR's last activity). An open PR is
  `state: "open"`. A merged PR stays as `state: "merged"` with `merged_epoch`
  for 7 days after the merge (fleet PRs merge within minutes, so the owner
  would otherwise never see the change), its before and after images kept; past
  the window, or when closed unmerged, it drops out and its images are deleted.
  Merged PRs come from the last 50 merged per repo, reusing what was cached
  while the PR was open (a PR first seen already merged is compared at its
  listed base, which may yield no screens). At most 40
  screens per item. `id` is `<repo name>-<pr number>`; `home_id` is
  `FLEET_SCREEN_HOME`, else the first home's id. `title` is one line, cut at 160.
  A veto is not read back: the item stays until its window ends (the dashboard
  remembers the veto per device and hides the item on its side; the revert it
  asks for is an ordinary PR).
- **Images** are copied to `OUT_DIR/screen-changes/<id>/before-<name>.png` and
  `after-<name>.png`, named exactly as the feed lists them. The dashboard serves
  only what the feed lists.
- **Cache**: what was fetched per PR head commit is kept in
  `FLEET_STATE_DIR/screen-changes-cache.json`, so a run with no new push costs
  one `gh pr list` per repo. A run has a 40 s gh budget; a PR not reached is
  picked up on the next run.
- **Failure**: gh failing on the PR list, or a credential-looking item (withheld),
  never publishes a half feed: a failed run leaves the previous file and images
  and fails the unit. A missing helper script is only logged.

## Activity journal and retro board (`OUT_DIR/journal/`)

`activity_journal.py` (installed as `lifekit-fleet-journal.py`, `FLEET_JOURNAL` overrides) runs at the end of a publisher run, every `FLEET_JOURNAL_EVERY` seconds (see "Run cadence"). The store is `OUT_DIR/journal/activity.jsonl` (schema `fleet-activity-journal.v1`), on the box's disk under `/var/lib/lifekit-fleet`, never in the vault, so it outlives a publisher restart. The dashboard reads it from there.

- **One row per finished UTC day**, written once the day has been over for `FLEET_JOURNAL_DELAY` seconds (default 7200, after the day's fleet metrics exist). A date that already has a row is never written again, so a rerun adds nothing. After downtime the missing days since the last row are appended (at most 14); the very first run writes yesterday only.
- **Fields**, all counts or identifiers (no free text): `merged_prs_by_repo` (`{owner/name: n}` from the ledgers' `task.merged` PR URLs), `decisions_owner` (ledger `resolved` lines that carry a decision key), `decisions_taken_for_owner` (`{total, by_ruling}` from `taken-for-you.json`, which keeps the last 200 actions), `failed_tasks` (distinct ledger tasks with a `failed` status), `red_ci_runs` (failed `main` workflow runs through gh over `FLEET_JOURNAL_REPOS`, default the repos the ledger merged into in the prior 14 days), `stalled_task_hours` and `fleet_weighted_tokens` (the day's final non-partial fleet metrics row), `devclaw_sessions`, `openclaw_runs` and `openclaw_errors` (Prometheus `increase` over the day, `FLEET_PROM_URL`). The former `clip_stats` field is gone (issue 836): no clip stats feed was ever set up, so it only ever said `"unavailable"`. Rows written before then still carry it; the retro board ignores it, and `FLEET_CLIP_STATS`, if a unit still sets it, is not read.
- **A source that cannot be read** writes the string `"unavailable"` for its field (and a stderr line); the row is still appended. No key is ever missing. A field fed by several sources is `"unavailable"` unless every one was read: every home's ledger (the publisher passes all of them), and a final non-partial metrics row from every home (`--home ID` per home).
- **Retro board**: once 14 journal days exist after the last board (or after the first row), `OUT_DIR/journal/retro/<from>_<to>.json` and `.md` are written (`fleet-retro-board.v1`): `went_well`, `went_wrong`, `recurring_problems` (a problem on 3 or more of the 14 days: `failed-tasks`, `red-ci`, `stalled-work`, `openclaw-errors`, `unavailable:<field>`; a day counts as clean only when failed tasks, red CI, stalled hours and OpenClaw errors were all read and zero) and exactly three `proposed_changes`, each with its `basis` problem and day count, taken from the most frequent problems (padded with a keep-practice line only when fewer than three problems occurred).
- **Failure**: a missing helper is only logged; a write failure or a credential-looking output fails the run.
