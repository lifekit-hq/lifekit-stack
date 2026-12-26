"""The CodeQL gate fails a change that adds a CodeQL alert of medium or higher, and passes the rest.

Intent (LIHG-84, the captain's words): "lifekit-stack's merge queue is not gated by the rule;
closing that needs a required queue check plus merge_group in each CodeQL workflow", and the goal
it set: a required queue check "that fails on a new CodeQL security alert of medium or higher, so
a queued merge cannot land one".

Fixtures are alert objects in the shape the code scanning REST API returns, with the rule ids,
paths and severities of main's open alerts. The API is injected as a function that answers the
requests the gate makes, so these tests check what the gate asks for and decides, not GitHub.
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))
import codeql_gate  # noqa: E402

REPO_NAME = "lifekit-hq/lifekit-stack"
QUEUE_REF = "refs/heads/gh-readonly-queue/main/pr-1350-5b9d093a"
MERGE_SHA = "9c0ffee0123456789abcdef0123456789abcdef0"
CATEGORIES = [
    "/language:actions",
    "/language:javascript-typescript",
    "/language:python",
]


def alert(number, rule, severity, path, state="open"):
    return {
        "number": number,
        "state": state,
        "html_url": f"https://github.com/{REPO_NAME}/security/code-scanning/{number}",
        "rule": {"id": rule, "security_severity_level": severity, "severity": "error"},
        "most_recent_instance": {
            "ref": QUEUE_REF,
            "location": {"path": path, "start_line": 12},
        },
    }


class Api:
    """Answers the gate's requests: analyses per poll, alerts per ref in pages of the API's size."""

    def __init__(self, analyses_per_poll, alerts_by_ref):
        self.analyses_per_poll = list(analyses_per_poll)
        self.alerts_by_ref = alerts_by_ref
        self.calls = []

    def __call__(self, path, **params):
        self.calls.append((path, params))
        if path.endswith("/code-scanning/analyses"):
            rows = (
                self.analyses_per_poll.pop(0)
                if len(self.analyses_per_poll) > 1
                else self.analyses_per_poll[0]
            )
            return [
                {"category": category, "commit_sha": MERGE_SHA} for category in rows
            ]
        pages = self.alerts_by_ref[params["ref"]]
        page = params["page"]
        return pages[page - 1] if page <= len(pages) else []


def recording_sleep(log):
    return lambda seconds: log.append(seconds)


def test_new_high_alert_from_the_change_is_gated():
    head = [alert(7, "py/command-line-injection", "high", "scripts/probe.py")]
    assert [a["number"] for a in codeql_gate.new_alerts(head, [])] == [7]


@pytest.mark.parametrize("severity", ["medium", "high", "critical"])
def test_medium_or_higher_is_gated(severity):
    head = [alert(9, "py/path-injection", severity, "scripts/probe.py")]
    assert [a["number"] for a in codeql_gate.new_alerts(head, [])] == [9]


@pytest.mark.parametrize("severity", ["low", None])
def test_below_medium_is_not_gated(severity):
    head = [alert(9, "py/unused-local-variable", severity, "scripts/probe.py")]
    assert codeql_gate.new_alerts(head, []) == []


def test_alert_already_open_on_main_is_not_new():
    main = [
        alert(
            3,
            "py/clear-text-logging-sensitive-data",
            "high",
            "scripts/identity/logto_core.py",
        )
    ]
    head = [
        alert(
            3,
            "py/clear-text-logging-sensitive-data",
            "high",
            "scripts/identity/logto_core.py",
        )
    ]
    assert codeql_gate.new_alerts(head, main) == []


def test_second_alert_of_a_rule_already_open_in_a_file_is_new():
    main = [
        alert(
            3,
            "py/clear-text-logging-sensitive-data",
            "high",
            "scripts/identity/logto_core.py",
        )
    ]
    head = [
        alert(
            3,
            "py/clear-text-logging-sensitive-data",
            "high",
            "scripts/identity/logto_core.py",
        ),
        alert(
            14,
            "py/clear-text-logging-sensitive-data",
            "high",
            "scripts/identity/logto_core.py",
        ),
    ]
    assert [a["number"] for a in codeql_gate.new_alerts(head, main)] == [14]


def test_alert_closed_on_main_does_not_hide_a_new_one():
    main = [
        alert(
            5,
            "js/incomplete-sanitization",
            "high",
            "compose/notify-relay/x.js",
            state="fixed",
        )
    ]
    head = [
        alert(21, "js/incomplete-sanitization", "high", "compose/notify-relay/x.js")
    ]
    assert [a["number"] for a in codeql_gate.new_alerts(head, main)] == [21]


def test_alert_fixed_by_the_change_is_not_gated():
    main = [alert(5, "js/incomplete-sanitization", "high", "compose/notify-relay/x.js")]
    head = [
        alert(
            5,
            "js/incomplete-sanitization",
            "high",
            "compose/notify-relay/x.js",
            state="fixed",
        )
    ]
    assert codeql_gate.new_alerts(head, main) == []


def test_run_passes_when_the_queue_group_adds_no_alert_over_main():
    main = [
        alert(
            4,
            "py/clear-text-logging-sensitive-data",
            "high",
            "scripts/offbox-backup/offbox_backup.py",
        )
    ]
    api = Api(
        [CATEGORIES],
        {
            QUEUE_REF: [[main[0]]],
            codeql_gate.BASE_REF: [[main[0]]],
        },
    )
    reported = []
    passed = codeql_gate.run(
        api,
        REPO_NAME,
        QUEUE_REF,
        MERGE_SHA,
        sleep=lambda s: None,
        report=reported.append,
    )
    assert passed is True
    assert reported == []


def test_run_fails_and_names_the_new_alert_in_a_queue_group():
    added = alert(30, "py/command-line-injection", "high", "scripts/probe.py")
    api = Api([CATEGORIES], {QUEUE_REF: [[added]], codeql_gate.BASE_REF: [[]]})
    reported = []
    passed = codeql_gate.run(
        api,
        REPO_NAME,
        QUEUE_REF,
        MERGE_SHA,
        sleep=lambda s: None,
        report=reported.append,
    )
    assert passed is False
    assert reported == [
        f"new high alert py/command-line-injection in scripts/probe.py: https://github.com/{REPO_NAME}/security/code-scanning/30"
    ]


def test_run_asks_for_the_queue_ref_and_compares_with_main():
    api = Api([CATEGORIES], {QUEUE_REF: [[]], codeql_gate.BASE_REF: [[]]})
    codeql_gate.run(api, REPO_NAME, QUEUE_REF, MERGE_SHA, sleep=lambda s: None)
    alert_refs = [
        params["ref"]
        for path, params in api.calls
        if path.endswith("/code-scanning/alerts")
    ]
    assert alert_refs == [QUEUE_REF, codeql_gate.BASE_REF]


def test_open_alerts_reads_every_page():
    first_page = [
        alert(n, "py/path-injection", "high", "scripts/a.py") for n in range(1, 101)
    ]
    second_page = [alert(101, "py/path-injection", "high", "scripts/a.py")]
    api = Api([CATEGORIES], {QUEUE_REF: [first_page, second_page]})
    assert len(codeql_gate.open_alerts(api, REPO_NAME, QUEUE_REF)) == 101


def test_waits_while_codeql_is_still_processing_the_commit():
    sleeps = []
    api = Api(
        [CATEGORIES[:2], CATEGORIES[:2], CATEGORIES],
        {QUEUE_REF: [[]], codeql_gate.BASE_REF: [[]]},
    )
    codeql_gate.wait_for_analyses(
        api, REPO_NAME, QUEUE_REF, MERGE_SHA, recording_sleep(sleeps)
    )
    assert sleeps == [
        codeql_gate.ANALYSIS_WAIT_SECONDS,
        codeql_gate.ANALYSIS_WAIT_SECONDS,
    ]


def test_fails_closed_when_an_analysis_never_arrives():
    sleeps = []
    api = Api([CATEGORIES[:2]], {QUEUE_REF: [[]], codeql_gate.BASE_REF: [[]]})
    with pytest.raises(codeql_gate.GateError, match="did not finish"):
        codeql_gate.wait_for_analyses(
            api, REPO_NAME, QUEUE_REF, MERGE_SHA, recording_sleep(sleeps)
        )
    assert len(sleeps) == codeql_gate.ANALYSIS_ATTEMPTS - 1
