"""The agent-calendar Loki rule: it pages on every manage_event action (calendar:full cannot be create-only)."""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from test_alert_rules import MAIL_RULE, threshold

REPO = Path(__file__).resolve().parents[2]

CAL_DOC = yaml.safe_load(
    (
        REPO
        / "compose/observability/grafana/provisioning/alerting/rules-agent-calendar.yml"
    ).read_text()
)
CAL_RULE = CAL_DOC["groups"][0]["rules"][0]


def cal_pattern() -> re.Pattern[str]:
    (query,) = [d for d in CAL_RULE["data"] if d["datasourceUid"] == "loki"]
    (raw,) = re.findall(r'\|~ "((?:[^"\\]|\\.)*)"', query["model"]["expr"])
    return re.compile(raw.replace("\\\\", "\\"))


def test_agent_calendar_rule_is_the_agent_mail_shape_and_pages():
    assert CAL_RULE["uid"] == "agent-calendar-write"
    # Critical, so it reaches the phone like a send: create-only is not enforced.
    assert CAL_RULE["labels"] == MAIL_RULE["labels"]
    for key in ("noDataState", "execErrState", "for", "condition"):
        assert CAL_RULE[key] == MAIL_RULE[key]
    assert threshold(CAL_RULE) == threshold(MAIL_RULE)
    assert "{{" not in CAL_RULE["annotations"]["summary"]
    actions = r"\{\{.*?\}\}"
    assert re.findall(actions, CAL_RULE["annotations"]["description"]) == re.findall(
        actions, MAIL_RULE["annotations"]["description"]
    )
    (query,) = [d for d in CAL_RULE["data"] if d["datasourceUid"] == "loki"]
    assert query["model"]["instant"] is True
    (win,) = re.findall(r"\[(\d+)m\]\)\)$", query["model"]["expr"])
    assert int(win) >= int(CAL_DOC["groups"][0]["interval"][:-1])


def test_agent_calendar_pattern_matches_every_manage_event_action_and_no_read():
    # Lines as the pinned 2.1.0 image logs them (gcalendar/calendar_tools.py):
    # manage_event itself logs nothing, each action logs under its own name.
    pat = cal_pattern()
    for line in (
        "[create_event] Invoked. Email: 'someone@example.invalid', summary_len=14",
        "[CALENDAR] \x1b[32m[create_event] Invoked. Email: 'someone@example.invalid', summary_len=14\x1b[0m",
        "[modify_event] Invoked. Email: 'someone@example.invalid', Event ID: abc123",
        "[delete_event] Invoked. Email: 'someone@example.invalid', Event ID: abc123",
        "[rsvp_event] RSVP for event abc123 set to 'accepted' for someone@example.invalid.",
    ):
        assert pat.search(line), line
    for line in (
        "[list_calendars] Invoked. Email: 'someone@example.invalid'",
        "[get_events] Retrieving single event with ID: abc123",
        "Successfully retrieved 3 events for someone@example.invalid.",
        "[REGISTRY] Block list: disabling tool 'manage_focus_time'",
        'level=info msg="executing query" query="{service_name=~\\".+\\"} |~ \\"\\\\[(create_event|modify_event|delete_event)\\\\] Invoked\\\\. Email: \\""',
    ):
        assert not pat.search(line), line
