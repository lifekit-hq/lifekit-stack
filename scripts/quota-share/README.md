# quota-share

Divides quota-axi's account-wide "percent used" across the consumers of the
shared Claude Max account (captain, crew, OpenClaw), using
evidence that already exists — Claude Code's own session logs — with no new
instrumentation.

Background: `guard-45-agent-registry-quota/report.md` Part B (the scout that
proposed this tool) — lives in the firstmate operator home, not this repo.

## Run it

```bash
python3 scripts/quota-share/quota_share.py            # table
python3 scripts/quota-share/quota_share.py --json      # machine-readable
```

Runs on the VPS as the `lifekit` (or `denys`) account. Needs `quota-axi` on
`PATH` unless `QUOTA_AXI_REPORT` names a `quota-axi --full --json` reading, which the host
gauge passes after its hourly read on the gateway's setup token (SCR-225); reads the OpenClaw gateway's session logs directly if the account can
(`/home/lifekit/.claude/projects`), else falls back to `docker exec` into
the gateway container of the `openclaw` compose project (found by
`scripts/lib/openclaw_gateway.py`; with more than one match it warns and reads none). Any of those being unavailable
degrades that one consumer's numbers (a `warnings` entry says so; `--json` keeps
config-mismatch `notes` separate, the table prints both as `note:` lines on stderr,
and the hourly share gauge keeps its previous file while `warnings` is non-empty) —
it never crashes the whole report.

In each session-log folder it reads two kinds of file below `projects/`, and
counts both under the session's consumer, each request once:

- every `.jsonl`: the session transcripts and the ones a session's subagents
  write below it (`<project>/<session>/subagents/agent-*.jsonl`);
- the model calls Claude Code records outside any transcript
  (`<project>/<session>/subagents/model-calls/*.record`; the oldest seen came
  from Claude Code 2.1.339). A compaction call is recorded there with its usage; its model
  is in the call's `sent` record. Over a week of crew usage in December 2026,
  compaction was about 1.5% of crew's weighted units.

It leaves out the web-search and web-fetch calls that the same records list:
their records carry no usage. Only native telemetry counts them, about 0.1% of
crew's weighted units over that week.

Both kinds are Claude Code's own undocumented files, not the Infinitary app's
(sessions started from the `claude` command write model-calls records too), so
a Claude Code update can change either.

It prints percentages and, with `--json`, each measured consumer's weighted
7-day units (`weightedUnits`, the sum the shares divide): no raw token counts,
no credentials.

Exit code: 1 when any non-residual consumer's imputed used % is over its
configured `share` while the account's 7-day pace is `ahead`; 0 otherwise;
2 if `quota-axi` itself could not be read. **This is a report signal only —
nothing here disables a cron, holds an agent, or otherwise enforces
anything.**

## Config: `quota-shares.json`

One entry per consumer: a `share` (% of the account, captain's call — see
below) and `match` globs that identify that consumer's sessions.

- a plain glob matches this host's own `~/.claude/projects` session `cwd`
  (`~` expands to the running user's home), e.g. `"~/.treehouse/*"`.
- `lifekit:<glob>` matches a `cwd` from the OpenClaw gateway's session logs.
- `metric:<name>` adds a Prometheus counter's 7-day increase for a consumer
  that has no Claude Code session logs of its own. None is configured today.
- exactly one consumer may set `"match": "residual"` — normally the
  captain, whose PC-side usage this host cannot see at all. Its `imputed
  used %` always prints `not measured` and it can never trip the exit code.

The `share` numbers currently in the file are the placeholders from the
report's Part B proposal (captain 35 / firstmate 30 / devclaw 20 / openclaw
15; the devclaw consumer was removed 2026-12-17, and firstmate's entry, share
30 included, was removed 2026-12-23: its sessions are no longer attributed to
any consumer, and the notes line counts their units).
Per the captain's intent (2026-09-16): run this as a report only for a
week before setting real numbers — this tool enforces nothing regardless of
what `share` says, so changing the numbers only changes what the table and
exit code call "over".

## Crew agreement (runbook step 5)

`crew_agreement.py` checks that crew's native usage (the Prometheus series
with `consumer=crew`) agrees with the crew's session logs, day by day, within 2%.
Its transcript side is every request `quota_share.py`'s crew figure counts
under `~/.claude-infinitary-*/projects`, read through that script's own file
set and parser: the transcripts, subagent transcripts and model-calls records
above. Native counts compaction calls too; leaving them out would put native
above the transcripts by each day's compaction share (about 1.5% that week),
which hides up to that much native loss. Run it as the admin account on the
VPS, once the window has ended:

```bash
cd /srv/lifekit-stack
python3 scripts/quota-share/crew_agreement.py --start 2026-12-17T00:00:00Z --days 7
```

It exits 0 only when every day is within 2%. It refuses a window that has not
ended, and exits 2 when Prometheus or the transcripts cannot be read.

## Tests

`tests/test_quota_share.py` covers the pure logic (usage weighting, JSONL
dedup, consumer matching, share math) and which files each source reads, on
temporary folders, with no external calls: the gateway's container fallback runs
its `find` on the folder in place of `docker exec`. Run with the
project's pytest command (see the repo root `AGENTS.md`), or directly:

```bash
python3 -m pytest -q scripts/quota-share/tests
```
