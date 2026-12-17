#!/usr/bin/env python3
"""Send each credential warning to the Infinitary Inbox, once a week while it holds.

The expiry warnings are Grafana rules of severity `warning`, which the
notification policy mutes on Telegram: this is how they reach anyone. The pass reads the same rules from the provisioning file
in this checkout, asks Prometheus which of them hold now (the rule's own query
and threshold, and its `for`), and sends one note per credential through
kit-relay's `expiry` sender, so the first mate can file the renewal. There is no
second copy of a threshold or a query here.

The request id names the rule, the credential and the ISO week, and the Inbox
records a request id once. So the pass keeps no state: it sends what holds every
hour, a repeat is a no-op, a send the Inbox missed goes on the next pass, and a
warning nobody acted on comes again the next week.

Runs hourly as the admin account, which owns the Infinitary app
(lifekit-expiry-inbox.timer). Stdlib plus PyYAML (Debian's python3-yaml).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
RULES = REPO / "compose/observability/grafana/provisioning/alerting/rules.yml"
RELAY = "/usr/local/libexec/kit-relay"
RELAY_TIMEOUT_S = 60
# kit-relay: the Inbox did not confirm (app closed, Inbox off, rate limit).
TRY_LATER = 75
OPERATORS = {"lt": "<", "gt": ">"}
UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
STEP_S = 600
MESSAGES = {
    "credential-expiring": "{name} ends in {value:.0f} days. Ask the owner to sign in again before then.",
    "setup-token-expiring": "{name} ends in {value:.0f} days. File its renewal: a new token, then the new date by pull request.",
    "credential-refresh-failing": "Google refused to refresh {name}. File the renewal: it needs the owner's consent again.",
    "credential-expiry-unknown": "{name} has given no end date or refresh verdict for 3 hours. File a check of its sign-in and of the exporter that reads it.",
}


def seconds(duration: str) -> int:
    parts = re.findall(r"(\d+)([smhd])", duration)
    return sum(int(n) * UNITS[u] for n, u in parts)


def warning_rules(provisioning: dict) -> list[tuple[str, str]]:
    """(uid, PromQL that returns the series the rule has alerted for)."""
    out = []
    for group in provisioning["groups"]:
        for rule in group["rules"]:
            if rule["uid"] not in MESSAGES:
                continue
            models = {d["refId"]: d["model"] for d in rule["data"]}
            evaluator = models["C"]["conditions"][0]["evaluator"]
            query = (
                f"({models['A']['expr']}) "
                f"{OPERATORS[evaluator['type']]} {evaluator['params'][0]}"
            )
            hold = seconds(rule.get("for", "0s"))
            if hold:
                # Present at every step of the window but one, so a single
                # missed scrape does not hold the note back another pass.
                query = (
                    f"({query}) and count_over_time(({query})[{hold}s:{STEP_S}s]) "
                    f">= {hold // STEP_S - 1}"
                )
            out.append((rule["uid"], query))
    missing = set(MESSAGES) - {uid for uid, _ in out}
    if missing:
        raise ValueError(f"rules not provisioned: {', '.join(sorted(missing))}")
    return out


def prometheus(base: str, query: str) -> list[dict]:
    url = f"{base}/api/v1/query?" + urllib.parse.urlencode({"query": query})
    with urllib.request.urlopen(url, timeout=15) as response:  # noqa: S310
        answer = json.load(response)
    if answer.get("status") != "success":
        raise ValueError("Prometheus did not answer the query")
    return answer["data"]["result"]


def credential_name(labels: dict) -> str:
    parts = [labels.get(k, "") for k in ("credential", "home", "slot")]
    return " ".join(p for p in parts if p)


def notes(base: str, rules, week: str) -> list[tuple[str, str]]:
    """(request id, body) for each credential a rule has alerted for."""
    out = []
    for uid, query in rules:
        for series in prometheus(base, query):
            name = credential_name(series["metric"])
            digest = hashlib.sha256(name.encode()).hexdigest()[:12]
            body = (
                MESSAGES[uid].format(name=name, value=float(series["value"][1]))
                + f"\nGrafana rule {uid}; lifekit-stack docs/secrets-runbook.md, "
                '"Credential expiry".\n'
            )
            out.append((f"exp-{uid}-{digest}-{week}", body))
    return out


def send(relay: str, rid: str, body: str) -> int:
    env = {
        "HOME": os.environ["HOME"],
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "SSH_ORIGINAL_COMMAND": f"note {rid}",
    }
    proc = subprocess.run(
        [relay, "expiry"],
        input=body.encode(),
        env=env,
        stdout=subprocess.DEVNULL,
        timeout=RELAY_TIMEOUT_S,
        check=False,
    )
    return proc.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--prometheus", default="http://127.0.0.1:9090")
    parser.add_argument("--relay", default=RELAY)
    parser.add_argument("--rules", type=Path, default=RULES)
    args = parser.parse_args(argv)
    rules = warning_rules(yaml.safe_load(args.rules.read_text()))
    year, week, _ = datetime.now(UTC).isocalendar()
    failed = False
    for rid, body in notes(args.prometheus, rules, f"{year}-W{week:02d}"):
        status = send(args.relay, rid, body)
        if status == 0:
            print(f"in the Inbox: {rid}")
        else:
            print(f"not sent ({status}): {rid}", file=sys.stderr)
            # A closed app is retried next hour; anything else fails the unit.
            failed = failed or status != TRY_LATER
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
