# alert-inbox

Pulls firing Grafana alerts into an agent's inbox on transitions only, without
a new listener, a Grafana contact-point change, or Grafana admin credentials.

> **Retiring (lifekit-stack#827).** Grafana now sends every alert to the ops
> door by webhook, and the door writes one `alert` item per fingerprint into
> the fleet store (`docs/runbook.md` "Ops door"). So the poller no longer notes
> a rule starting to fire or resolving: the same alert would arrive twice. It
> still tracks state and still notes a Prometheus or Loki outage, which Grafana
> cannot report about itself; `--rule-notes` turns the per-rule notes back on.
> The poller, its timer and the alert half of the fm-inbox are removed in a
> follow-up issue; read the rest of this page as what it did until then.

## Why pull, not push

A 2026-09-29 read-only monitoring check found every Grafana alert routes to
exactly one Telegram chat on the owner's phone, so nothing reaches an agent.
(Since then `policies.yml.tmpl` pages the phone for `severity: critical` only;
this poller still sees every rule, since it never reads the policy tree.)
Grafana's HTTP API needs admin credentials this account cannot read and must
not use. Prometheus's query API (`http://127.0.0.1:9090`, loopback-bound,
unauthenticated) already scrapes Grafana's own alerting metrics, but those
are counts only — `grafana_alerting_alerts{state=...}` has no rule name
(confirmed live, 2026-09-29). So `poll_alerts.py` evaluates the provisioned
rules' own PromQL directly against Prometheus, reading the expression and
threshold from `compose/observability/grafana/provisioning/alerting/rules.yml`
rather than hand-copying thresholds into a second place they can drift from
it. Every current rule (checked 2026-09-29) uses the same shape — one raw
PromQL query, `reduce(last, dropNN)`, a single `lt`/`gt` threshold — and a
rule that uses anything wider (multi-step math, classic conditions) is
skipped with a stderr warning rather than silently misjudged.

`rules-agent-mail.yml` holds the one rule that reads logs. It has the same
shape with a LogQL metric query on the `loki` datasource, and Loki's loopback
query API (`http://127.0.0.1:3100/loki/api/v1/query`, the published
`LOKI_PORT`) answers an instant query in the same vector form, so
`poll_alerts.py` evaluates it the same way and posts the same notes.

`for:` (the rule's own pending duration before Grafana would actually fire)
is approximated as wall-clock elapsed since this poller first saw the
condition true, using its own state file. That is coarser than Grafana's
continuous evaluation — it is quantized to how often this script runs — but
it reuses each rule's own `for:` value instead of inventing a new one.

## What it does

Each run:

1. Reads `rules.yml` and `rules-agent-mail.yml`, evaluates every rule's query
   as an instant query: PromQL against Prometheus, LogQL against Loki.
2. Advances a small per-series state machine (`normal` -> `pending` ->
   `alerting` -> `normal`) kept in a JSON file under
   `~/.local/state/lifekit-alert-inbox/state.json` (`--state-file` to
   override).
3. With `--rule-notes` only (off by default, see the note at the top), calls
   `fm-inbox.sh note` exactly once per transition: a rule starting to
   fire ("alert firing: ..."), or the same rule resolving ("alert
   resolved: ..."). A resolved note is sent for every severity except
   `warning`; a warning's firing note is its only note. An already-firing rule
   is silent on every subsequent poll — no repeat notifications.
4. If Prometheus or Loki cannot be reached, that is its own transition per
   backend ("cannot reach ..." / "... is reachable again"), so an outage is
   reported once, not every poll. The other backend's rules are still
   evaluated, and the unreachable backend's rules keep their state — an
   outage never reads as a resolve.
5. Drops state entries for rule uids that are no longer in the provisioning
   files, so a retired rule that was "alerting" does not linger forever.

Out of scope, by design: Grafana contact points or notification policies,
any new network listener or service, `/etc`, the RAM reaction automation,
and the external heartbeat (`docs/runbook.md` "External heartbeat
(dead-man)") — all unrelated to this pull.

## Run it

```bash
python3 scripts/alert-inbox/poll_alerts.py --dry-run   # prints instead of notifying
python3 scripts/alert-inbox/poll_alerts.py \
  --fm-inbox-bin /path/to/fm-inbox.sh \
  --fm-home /path/to/target/home
```

`--fm-inbox-bin` (or `FM_INBOX_BIN`) and `--fm-home` (or `FM_INBOX_HOME`) have
no default in this repo — nothing here hard-codes a path outside it. The
install step below is where an operator supplies both.

Flags: `--rules-file` (repeatable; default: this repo's `rules.yml` and
`rules-agent-mail.yml`), `--prometheus-url` (default: `http://127.0.0.1:9090`),
`--loki-url` (default: `http://127.0.0.1:3100`, or `ALERT_INBOX_LOKI_URL`),
`--state-file`.

## Install (systemd timer)

`bootstrap-vps.sh` installs it; on a live box run the installer alone as root:

```bash
sudo FM_INBOX_BIN=/path/to/fm-inbox.sh FM_INBOX_HOME=/path/to/target/home \
  bash scripts/alert-inbox/install-alert-inbox.sh
```

It writes the two variables to `/etc/lifekit/alert-inbox.env`, installs
`alert-inbox.service` + `alert-inbox.timer` (every 5 minutes) running as
`ALERT_INBOX_USER` (default `ADMIN_USER`, then `denys`), and skips with a
message if neither the variables nor an existing env file are present. Logs
are in the journal (`journalctl -u alert-inbox`).

## Tests

```bash
.venv/bin/python -m pytest scripts/tests/test_poll_alerts.py
```

Pure-logic tests only (duration parsing, rule parsing against the real
`rules.yml` and `rules-agent-mail.yml`, threshold evaluation, the state
machine, retired-rule cleanup, and end-to-end `poll()` runs against stubbed
Prometheus and Loki backends and a stubbed `fm-inbox.sh`) — no test touches a
live backend or sends a real notification.

What the receiving agent may do about each rule is in `docs/runbook.md`
"Alert remedies".
