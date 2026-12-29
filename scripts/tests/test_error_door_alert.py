"""The error door's silence alert: its rule is critical, fires 26 hours after the last note,
and pages nobody while no scrape target exists. Helpers come from test_alert_rules, which
owns the rule parsing and the promtool runner."""

from __future__ import annotations

import pytest
from test_alert_rules import RULES, promtool_alerts, threshold


NOTE_AGE = "error_door_last_note_sent_timestamp_seconds"
DOOR_TARGET = 'up{job="error-door"}'


def test_error_door_silence_rule_is_critical_and_fires_at_26_hours():
    rule = RULES["error-door-silent"]
    assert rule["labels"]["severity"] == "critical"
    assert threshold(rule) == ("gt", 26 * 3600)
    # Absence is decided in the expression (only while the scrape target exists), so a
    # project not yet set up is no data and pages nobody.
    assert rule["noDataState"] == "OK"


@pytest.mark.parametrize(
    ("series", "fires"),
    [
        # promtool's input series start at time 0 and the rule is evaluated at 5m,
        # so a timestamp of 0 is a last note 300 s ago and -93600 one 26 h 5 min ago.
        ([(DOOR_TARGET, 1), (NOTE_AGE, 0)], False),
        ([(DOOR_TARGET, 1), (NOTE_AGE, -93600 + 300)], False),
        ([(DOOR_TARGET, 1), (NOTE_AGE, -93600 - 301)], True),
        # The door is scraped but its gauge is gone (down for good): the alarm.
        ([(DOOR_TARGET, 0)], True),
        # No scrape target: deploy-project.sh has not brought the project up, so
        # nothing pages a tracker that is not set up yet.
        ([], False),
    ],
)
def test_error_door_silence_rule_fires_on_an_old_or_absent_last_note(series, fires):
    code, output = promtool_alerts("error-door-silent", series)
    if fires:
        assert code != 0 and "got:" in output, output
    else:
        assert code == 0, output
