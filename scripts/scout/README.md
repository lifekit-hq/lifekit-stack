# scout

Fetch step of the timed scouting pipeline. A daily host timer runs the Debian
[`feed2exec`](https://gitlab.com/anarcat/feed2exec) package over the feed list
of each vault lens page, keeps only items not seen before and writes them to a
candidates file. It sends no Inbox note for items: Kit's Monday AI brief and the weekly
Freshness rule read the candidate files themselves ("Copy for Kit" below). A run
whose new candidates hold a launch also sends one Telegram message to the owner
through notify-relay ("Launch message" below). Its
only Inbox notes are alerts to the Infinitary Inbox, through
`/usr/local/libexec/kit-relay` as the keyless local sender `scout` (note ids
start `scout-`), the way `scripts/credential-expiry/expiry_inbox.py` sends as
`expiry`: a lens skipped as broken, a feed that has given no new item for 14
days, a failed copy of the candidates and a launch message notify-relay did not take. A normal run sends no note.

## Files

| File | Job |
| --- | --- |
| `scout-fetch.sh` | the run: lens pages -> feed2exec -> candidates file -> the 14-day copy; alerts through kit-relay |
| `scout_echo.py` | feed2exec output plugin: the echo plugin's line plus the item's feed, date, feed summary and first category |
| `scout_launch.py` | the launch message: finds lab launches and labs' agent repositories trending on GitHub in the last 3 days of candidates, posts one envelope to notify-relay, keeps the sent links; `dry-run` prints the envelope |
| `scout_order.py` | which feeds are new (to catch up), and each lens's order and cap |
| `lifekit-scout.service` / `.timer` | oneshot unit, daily 05:30 Europe/London, `Persistent=true` |
| `install-scout.sh` | `apt-get install feed2exec`, installs the fetch unit and timer, writes `SCOUT_LENS_DIR` to `/etc/lifekit/scout.env` when set and drops the retired `FM_INBOX_*` and judge entries and units. **Does not enable the timer.** |

## Lens pages

Read live from `SCOUT_LENS_DIR` (default `/srv/memory/system/scout`), one
`<lens>.md` per interest. A page is a lens when its frontmatter has
`scout: on`; `off`, a missing key or a page without frontmatter is ignored. The
first fenced `ini` block under `## Sources` is feed2exec's own configuration,
passed to it untouched. The script refuses (skips and reports) a block that:

- has no feed `url`;
- sets `output` to anything but `feed2exec.plugins.echo` (the `exec` plugin
  would put feed text on a command line);
- uses an `args` placeholder other than `{item.link}` / `{item.title}` (an
  absent field such as `{item.published}` crashes the whole feed2exec run);
- has `args` that do not start with a literal source tag.

A page whose frontmatter is not closed, or whose feed2exec run exits non-zero,
is skipped the same way. A skipped lens is reported **once** to the Inbox, on the
transition (`state/broken/<lens>` is the marker; it is removed when the lens
runs clean, so a later breakage is reported again). Other lenses still run. Each
later run that still skips the lens rewrites the marker without a new alert: its
first line is that run's reason, its last `reported <day>, last tried <day>`.

## State

`SCOUT_STATE_DIR` (default `~/.local/state/lifekit-scout`):

- `db/<lens>.sqlite` - feed2exec's seen-items database, one per lens, plus a
  `scout_seeded` table of the feeds a first-sighting catch-up recorded and a
  `scout_urls` table of the url each feed was caught up from (deleting the file
  resets all three);
- `candidates/<date>.txt` - new items of that UTC day, `lens<TAB>` plus the
  echo-plugin line with its `summary=` and `category=` fields as printed (shell-quoted: split with a quoting-aware parser,
  never `eval`). Each lens's lines are appended as soon as its feed2exec call
  returns, failed call included, because feed2exec has already marked them seen;
- `candidates/<date>.overflow` - items past the lens cap (below), same format:
  seen, kept for the record, not copied;
- `feeds/<lens>.tsv` - one row per feed of the lens: feed, the day it was added
  to the lens, the last day it gave a new item, the day its quiet alert was sent,
  the url those days count for (`Quiet feeds` below);
- `launches-sent.txt` - the link of every launch already sent (or, on the first run
  after the deploy, already in the files then), one per line;
- `broken/<lens>` - the reason a lens is currently skipped (and reported), as of
  the last run, then `reported <day>, last tried <day>`;
- `copy-failed` - present while the last copy to the shared directory failed
  (and was reported).

## Copy for Kit and the Freshness rule

Every normal run copies the `candidates/<date>.txt` files of the last 14
days to `SCOUT_SHARE_DIR` (default `/var/lib/lifekit/state/scout-candidates`,
which the OpenClaw gateway mounts read-only into Kit's workspace) and removes
older copies. Kit's `ai-brief`
cron row (Monday 08:30, declared in `scripts/cron/manifest.yaml`, prompt
`scripts/cron/messages/ai-brief.md`) and the weekly Freshness rule read the last 7 of them. The deploy
creates the directory (`scripts/deploy-openclaw.sh`), because the scout user
cannot; until it exists the run prints a warning and goes on. A copy that fails makes the run exit 1 and sends one alert, `scout-copy-failed-<date>`,
until a copy works again.

## Order and cap

The normal fetch runs with the lens's `feed2exec.plugins.echo` swapped for
`scout_echo`, which prints the same line plus the item's feed and date
(feed2exec's normalized `updated_parsed`, always present). The candidate line
then ends with two optional quoted fields read with `item.get`, so a feed without
them never crashes a run: `summary=<text>` (the item's own feed summary, HTML
tags dropped, entities decoded, control characters removed, at most 200
characters, cut with `…`) and `category=<name>` (the first category). A line is
`lens TAB source-tag link 'title' ['summary=...'] [category=...]`; the source tag
stays the first word, so `scout_order.py` and the Freshness rule read it as before. A lens's lines are
then written grouped by feed in config order, **each feed newest first**,
whatever order the feed itself lists them in. At most 60 lines per lens and day go to the candidates file, shared fairly: a feed with fewer items than its share keeps
them all and the larger feeds split the rest, so a big feed never crowds out a
small one. A later same-day run gets what is left of the cap.

## Launch message

After the fetch and the copy, `scout_launch.py send` looks at the candidates files of the run's
UTC day and the two days before it (the retry window). A **launch** is a candidate line with:

- source tag `web:openai-news` and category `Product` or `Release` (the feed's first category);
- source tag `web:openai-news`, `web:claude-articles`, `web:google-deepmind` or `web:google-ai`
  and a title starting `Introducing` or `Meet`; or
- source tag `gh:trending` (a repository on GitHub's trending page that day) whose owner is one
  of `LAB_ORGS` in `scout_launch.py`, the GitHub organizations of the labs the scout contract's
  lab rule names (`system/ideas-scout.md` in the vault), and whose title or feed summary names
  agents, agentic work, computer use, MCP, LLMs, coding or skills. A lab repository about
  something else (a simulation or optimization library) is not one; it and every other trending
  line still reach the Monday brief, which judges them by the lens pages.

A source tag the lens pages do not carry yet sends nothing. Launches whose link is not
in `launches-sent.txt` go out as **one** envelope (`docs/message-format.md`: level `info`,
source `scout`, subject `launches`) through `compose/notify-relay` to the owner's Telegram:

- headline: `new from the labs: <title>` or `<N> new from the labs: <title>; <title>` (more
  than 10 are counted as `and N more`); "from the labs", because a trending repository may be
  years old;
- body: one bullet per launch, `• <title>: <feed summary>`, at most 150 characters (the title
  alone when the feed gave no summary); a trending repository's title is followed by
  `, trending on GitHub`;
- links: the first 3 launches' links.

No model turn runs: the message is built from the candidate lines. A run with no new launch
sends nothing. The links are written to `launches-sent.txt` only after the relay accepted the
message, so a relay that is down (or a docker daemon that is not reachable) leaves them unsent and
the next run offers them again, up to two days later; the failure prints a warning, sends one
Inbox alert per failure streak (`scout-launch-failed-<date>`, marker `launch-failed`, cleared by
any run whose send exits 0, even one with nothing left to send) and never changes the run's exit code. The envelope is POSTed from inside the notify-relay container with
`docker exec`, the transport of `scripts/ledger-persona/drift-alert.py` (`DOCKER` overrides the
binary), so the scout user must be able to use docker. The first run after the deploy records
the launches already in the files as sent without a message, so only a launch fetched from then on
reaches the owner.

Dry run, which prints the envelope for given files and sends and records nothing:

```bash
python3 scripts/scout/scout_launch.py dry-run /var/lib/lifekit/state/scout-candidates/2026-12-15.txt
```

## Use

```bash
scripts/scout/scout-fetch.sh             # the timer's run
scripts/scout/scout-fetch.sh --catchup   # record current feed contents as seen; sends nothing
```

`SCOUT_RELAY` overrides the relay path (tests).

A feed not yet in the lens's database at its url (a new lens, a source just
added to one, or a section whose url changed while its name stayed) is caught
up automatically before the normal fetch: its back catalogue is recorded as
seen and the first offered items are the ones published after that.
feed2exec's own seen items are keyed by section name only, so the url a feed
was caught up from is kept beside them in `scout_urls`; a database from
before that has its feeds taken as seen at the url they have on the first run,
without a catch-up. The catch-up fetches each new feed itself and hands
feed2exec a local copy only when the answer is an HTTP 2xx that parses as a
feed; such a feed is recorded as seen even when it was empty, so its first
item is offered, not caught up. A 429, 500, 502, 503 or 504 answer, a server
asking to be tried later, is asked again in the same run after 10 and then 60
seconds (`SCOUT_SEED_RETRY_WAITS`); no other failure is, a timeout least of all,
since each try may take 60 of the run's 600 seconds. An error page (404, or 429
or 5xx on every try), an HTML page or a network error is not a feed: that
source is left out of the normal fetch, the lens is reported broken naming it,
and the next run tries its catch-up again. `--catchup` records every feed of
every lens as seen by hand.

To offer cut or overflow lines again (operator, once), append them to that
day's `candidates/<date>.txt`, at most 60 per lens; the next run copies it.

## Quiet feeds

A feed that fails to answer or returns nothing is not a failed run, so each run
keeps every feed's last new-item day in `feeds/<lens>.tsv`. A feed of a
`scout: on` lens with no new item for 14 days, counted from the later of its
added day and its last new item, is reported once to the Inbox; a new item
clears the marker, so a later quiet streak is reported again. A feed added less
than 14 days ago is never reported. A section whose url changes while its name
stays counts as added on the day of the change, with no new item and no alert
sent yet, so the new feed gets the full 14 days. A row from before the url was
kept takes the section's current url without a reset. A lens that ran before this state existed
takes its feeds' days from the candidates files (a feed's added and last-new day is the latest file with a line tagged by its
section name; a feed with none is added that day), so a feed that was already dead is reported on the first run after the deploy
once its last tagged line is 14 days old. A feed that is both quiet and failing is reported
under both alerts.

## Alerts

| Request id | When | Text |
| --- | --- | --- |
| `scout-broken-<lens>-<date>` | a lens turns broken (once per breakage) | `scout: lens '<lens>' skipped, <reason>` |
| `scout-quiet-<lens>-<feed>-<date>` | a feed of a lens with `scout: on` gave no new item for 14 days (once per quiet streak) | `scout: feed '<feed>' of lens '<lens>' has given no new item for 14 days (last new item: <date>)` |
| `scout-launch-failed-<date>` | the launch message was not accepted by notify-relay (once per failure streak) | `scout: the launch message could not be sent to notify-relay; ...` |
| `scout-copy-failed-<date>` | the copy to the shared directory fails (once per failure streak) | `scout: the candidates could not be copied ...` |

The relay answers 75 when the app is closed or the rate limit is hit; the marker
is then not written and the next run sends the alert again. The relay keeps a
request id once, so a retry the same day is a no-op.

## Install (operator, not enabled)

```bash
sudo bash /srv/lifekit-stack/scripts/scout/install-scout.sh
# later, after the measured firing:  sudo systemctl enable --now lifekit-scout.timer
```

Undo: `apt-get remove feed2exec`, remove `/etc/systemd/system/lifekit-scout*`
and `/etc/lifekit/scout.env`, delete the state directory.

## Tests

`scripts/tests/test_scout_fetch.py` runs the script against a stub `feed2exec`,
a stub `kit-relay` and a stub `docker` standing in for notify-relay (the launch message's
tests are in `scripts/tests/test_scout_launch.py` and the quiet-feed alert's in
`scripts/tests/test_scout_quiet.py`, both on the same stubs), and checks the timer with `systemd-analyze calendar`
and the installed units with `systemd-analyze verify`.
