"""A cron payload never leaves a time-of-day branch to the model.

Intent (the owner's rule to fix a problem's class where it is enforced): the needs-you
mail reader's prompt asked for 16 hours of mail before 12:00 Europe/Dublin and 8 after,
and the model took the evening's branch on 15 of 47 runs at 08:45 (1 November to
26 December 2026). A value that hangs on the run's slot is worked out in code, the row's
trigger script, which appends it to the prompt (docs/runbook.md, "The payload is
stateless", and "The mail reader's inbox query" for the worked example).

A lint over the declared payload text, the same set test_cron_payloads_stateless.py
reads: it fails on a condition on a clock time (before, after, until or past a time of
day). BRANCHES_LEFT is exact: a payload written before this rule keeps its count there,
so a new branch fails and so does one moved into code until its count goes.
"""

from __future__ import annotations

import re

import pytest
from test_cron_payloads_stateless import declared_payloads

CLOCK_BRANCH = re.compile(
    r"\b(?:before|after|until|past)\s+(?:\d{1,2}:\d{2}|\d{1,2}\s*[ap]m\b)", re.I
)
# The finance pulse's steps 6 and 7 run only "at or before 09:22", read from session_status.
BRANCHES_LEFT = {"scripts/finance-pulse.md": 2}


def branches(text: str) -> list[str]:
    return [m.group(0) for m in CLOCK_BRANCH.finditer(re.sub(r"\s+", " ", text))]


@pytest.mark.parametrize("label", sorted(declared_payloads()))
def test_payload_leaves_no_time_of_day_branch_to_the_model(label):
    found = branches(declared_payloads()[label])
    assert len(found) == BRANCHES_LEFT.get(label, 0), (
        f"{label}: the model reads the clock unreliably, so a choice that hangs on the"
        " run's time of day comes from the row's trigger script, which appends it"
        f" (docs/runbook.md, 'The payload is stateless'): {found}"
    )


def test_every_payload_left_to_the_model_is_still_declared():
    assert set(BRANCHES_LEFT) <= set(declared_payloads())


@pytest.mark.parametrize(
    "phrase",
    [
        "Call search_gmail_messages with query 'in:inbox newer_than:16h' before"
        " 12:00 Europe/Dublin or 'in:inbox newer_than:8h' after",
        "Only on the run that starts at or before 09:22 Europe/Dublin",
        "After 6pm, send the evening summary instead.",
        "until 07:30, reply NO_REPLY",
    ],
)
def test_the_check_catches_a_time_of_day_branch(phrase):
    assert branches(phrase), phrase


@pytest.mark.parametrize(
    "phrase",
    [
        "Call search_gmail_messages with the query that the line 'Inbox query for"
        " this run:' below gives, copied exactly",
        "an end the mail does not give is one hour after the start",
        "its runAtMs is less than 60 minutes before now",
        "the memo job writes once a day at 01:40 UTC",
        "when it overlaps gym 15:00-17:00",
    ],
)
def test_the_check_leaves_times_that_are_not_a_branch_alone(phrase):
    assert not branches(phrase), phrase
