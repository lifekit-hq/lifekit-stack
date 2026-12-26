"""Fails a pull request or a merge queue group that adds a CodeQL alert of medium or higher.

GitHub's code scanning rule does not apply to merge queue groups (docs/runbook.md "CodeQL alerts
gate"), so a queued merge could land an alert the rule would have stopped on a pull request. This
job is the required check that covers both: a pull request and a queue group run it on the commit
they would merge, and it compares that commit's open alerts with main's.

An alert is new when main has no open alert of the same rule in the same file, one for one: an
alert already open on main never blocks a change, and a second alert of one rule in a file does.
An alert that moves to another line within its file still matches the one on main.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter

API = "https://api.github.com"
BASE_REF = "refs/heads/main"
GATED = frozenset({"medium", "high", "critical"})
# One analysis per CodeQL matrix leg in .github/workflows/codeql.yml.
CATEGORIES = (
    "/language:actions",
    "/language:javascript-typescript",
    "/language:python",
)
PAGE_SIZE = 100
# GitHub processes an uploaded SARIF asynchronously, so the alerts of a commit can lag its analyze
# job by a while. Two minutes of polling is far above the usual lag; a longer wait is an error.
ANALYSIS_ATTEMPTS = 8
ANALYSIS_WAIT_SECONDS = 15


class GateError(Exception):
    """The gate cannot decide, so the check fails rather than passing unchecked."""


def gated(alert):
    return (
        alert.get("state") == "open"
        and alert["rule"].get("security_severity_level") in GATED
    )


def alert_key(alert):
    location = (alert.get("most_recent_instance") or {}).get("location") or {}
    return alert["rule"]["id"], location.get("path", "")


def new_alerts(head, base):
    """The gated alerts of `head` that `base` does not already have, one base alert matching one."""
    on_base = Counter(alert_key(alert) for alert in base if gated(alert))
    added = []
    for alert in head:
        if not gated(alert):
            continue
        key = alert_key(alert)
        if on_base[key]:
            on_base[key] -= 1
        else:
            added.append(alert)
    return added


def analyses_ready(get, repo, ref, sha):
    rows = get(
        f"/repos/{repo}/code-scanning/analyses", ref=ref, sha=sha, per_page=PAGE_SIZE
    )
    return set(CATEGORIES) <= {row["category"] for row in rows}


def wait_for_analyses(get, repo, ref, sha, sleep=time.sleep):
    for attempt in range(ANALYSIS_ATTEMPTS):
        if analyses_ready(get, repo, ref, sha):
            return
        if attempt < ANALYSIS_ATTEMPTS - 1:
            sleep(ANALYSIS_WAIT_SECONDS)
    raise GateError(
        f"CodeQL did not finish all of {', '.join(CATEGORIES)} for {sha[:12]} within "
        f"{ANALYSIS_ATTEMPTS * ANALYSIS_WAIT_SECONDS} seconds"
    )


def open_alerts(get, repo, ref):
    alerts, page = [], 1
    while True:
        batch = get(
            f"/repos/{repo}/code-scanning/alerts",
            ref=ref,
            state="open",
            per_page=PAGE_SIZE,
            page=page,
        )
        alerts.extend(batch)
        if len(batch) < PAGE_SIZE:
            return alerts
        page += 1


def run(get, repo, ref, sha, sleep=time.sleep, report=print):
    """Returns True when the commit adds no gated alert over main."""
    wait_for_analyses(get, repo, ref, sha, sleep)
    added = new_alerts(open_alerts(get, repo, ref), open_alerts(get, repo, BASE_REF))
    for alert in added:
        instance = alert.get("most_recent_instance") or {}
        location = (instance.get("location") or {}).get("path", "")
        report(
            f"new {alert['rule']['security_severity_level']} alert {alert['rule']['id']} "
            f"in {location}: {alert.get('html_url', '')}"
        )
    return not added


def github_get(token):
    def get(path, **params):
        url = f"{API}{path}?{urllib.parse.urlencode(params)}"
        request = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response)

    return get


def main():
    try:
        passed = run(
            github_get(os.environ["GH_TOKEN"]),
            os.environ["REPO"],
            os.environ["GITHUB_REF"],
            os.environ["GITHUB_SHA"],
        )
    except GateError as error:
        print(f"::error::{error}")
        return 1
    if not passed:
        print(
            "::error::this change adds CodeQL alerts of medium or higher; see the alerts above"
        )
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
