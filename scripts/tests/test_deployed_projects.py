"""scripts/lib/deployed-projects.json, the one list of deployed projects.

Three readers hold their own copy of the project names and must not drift from
it: the stopped-container alert's regex, the runbook's production test and the
memory recording rule (whose own freshness test_resource_budget.py owns).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts/lib"))
import deployed_projects  # noqa: E402

ALERTS = REPO / "compose/observability/grafana/provisioning/alerting/rules.yml"
RUNBOOK = REPO / "docs/runbook.md"
# Named in the task that filed the list: these were missing from the stopped
# alert, and xui is gone from the box.
MISSED_BEFORE = {
    "finance-sentry",
    "basket",
    "backstage",
    "identity",
    "edge",
    "wger",
    "learn-mcp",
    "reminder-bot",
}


def stopped_alert_expr() -> str:
    doc = yaml.safe_load(ALERTS.read_text())
    (rule,) = [
        r
        for g in doc["groups"]
        for r in g["rules"]
        if r["uid"] == "container-stopped-or-vanished"
    ]
    return rule["data"][0]["model"]["expr"]


def test_the_list_holds_every_project_the_stopped_alert_missed_and_not_xui():
    names = set(deployed_projects.project_names())
    assert MISSED_BEFORE <= names
    assert {"compose", "openclaw", "dashboard"} <= names
    assert "xui" not in names


def test_a_project_is_listed_once(tmp_path):
    duplicated = tmp_path / "p.json"
    duplicated.write_text('{"projects": [{"project": "a"}, {"project": "a"}]}')
    with pytest.raises(ValueError, match="twice"):
        deployed_projects.load(duplicated)


def test_every_project_filter_of_the_stopped_alert_is_the_list():
    regexes = set(re.findall(r'project=~"([^"]+)"', stopped_alert_expr()))
    assert regexes == {deployed_projects.project_regex()}


def test_the_runbook_production_test_names_every_listed_project():
    (sentence,) = re.findall(
        r"compose project label is one of `([^`]+)`", RUNBOOK.read_text()
    )
    assert set(deployed_projects.project_names()) <= set(sentence.split())
    assert "xui" not in sentence.split()
