"""The two OpenClaw audit alerts in rules.yml, run through the rules' own queries.

Intent: the deep audit showed 4 critical findings on 2026-12-21 and nothing noticed,
and a plaintext secret outside docs/secrets-runbook.md's "Gate" must be as loud. The
alerts read the hourly gauge (scripts/openclaw-audit-gauge.py).
"""

from __future__ import annotations

import pytest
from test_alert_rules import RULES, decay_fires, runbook_section

SERIES = {
    "openclaw-audit-critical": "lifekit_openclaw_audit_critical_count",
    "openclaw-audit-plaintext": "lifekit_openclaw_audit_secrets_unaccepted_count",
}


@pytest.mark.parametrize("uid", SERIES)
def test_each_audit_alert_pages_and_names_its_runbook_line(uid):
    rule = RULES[uid]
    assert rule["labels"] == {"severity": "critical"}
    assert rule["noDataState"] == "OK"
    assert (
        'docs/runbook.md "OpenClaw audit gauge"' in rule["annotations"]["description"]
    )
    assert f"`{uid}`" in runbook_section("OpenClaw audit gauge")


@pytest.mark.parametrize("uid", SERIES)
@pytest.mark.parametrize(
    ("values", "fires"),
    [("0x500", False), ("1x500", True), ("0x200 1x300", True), ("4x500", True)],
)
def test_an_audit_finding_nobody_accepted_pages(uid, values, fires):
    assert decay_fires(uid, [(SERIES[uid], values)], "6h") is fires
