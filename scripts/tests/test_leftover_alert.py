"""The host-leftover-processes rule (rules.yml, group memory-budget) in promtool and
in the notification policies, through test_alert_rules.py's helpers. The ask: four
stray headless browsers held 2.2 GiB of swap in cron.service for 68 days with no
alert, and such a leftover must reach the owner once. It sits in its own file
because test_alert_rules.py is held at its line count (the standard's K3).
"""

from __future__ import annotations

import pytest
import yaml
from test_alert_rules import (
    POLICIES,
    RULES,
    deliveries,
    promtool_alerts,
    runbook_section,
)

# Leftover memory on lifekit-vps on 2026-12-27. cron.service with four stray
# browsers and their devtools helpers, as the gauge wrote it; what stays without
# them (the herdr server, its shell and cron itself, their RssAnon and VmSwap
# summed from /proc); and the two closed logins' herdr servers, as the gauge
# wrote them.
LEFTOVER = "host_leftover_memory_bytes"


@pytest.mark.parametrize(
    ("series", "fires"),
    [
        (
            [
                (LEFTOVER + '{place="cron",kind="ram"}', 191025152),
                (LEFTOVER + '{place="cron",kind="swap"}', 2334306304),
            ],
            True,
        ),
        (
            [
                (LEFTOVER + '{place="cron",kind="ram"}', 3182592),
                (LEFTOVER + '{place="cron",kind="swap"}', 16363520),
                (LEFTOVER + '{place="closed-login",kind="ram"}', 3661824),
                (LEFTOVER + '{place="closed-login",kind="swap"}', 19410944),
            ],
            False,
        ),
        ([], False),  # no leftover anywhere: the gauge writes no memory series
    ],
)
def test_leftover_processes_alert_fires_on_stray_browsers_not_a_kept_terminal(
    series, fires
):
    code, output = promtool_alerts("host-leftover-processes", series)
    if fires:
        assert code != 0 and "got:" in output, output
    else:
        assert code == 0, output


def test_leftover_processes_alert_tells_the_owner_once_with_its_runbook_line():
    rule = RULES["host-leftover-processes"]
    doc = yaml.safe_load(POLICIES.read_text().replace("__HEARTBEAT_ROUTES__", ""))
    (root,) = doc["policies"]
    (delivered,) = deliveries(root, {"alertname": rule["title"], **rule["labels"]}, {})
    assert (delivered["receiver"], delivered["mute"]) == ("telegram-lifekit", [])
    assert delivered["repeat_interval"] == "8760h"
    assert rule["noDataState"] == "OK"
    assert 'docs/runbook.md "Leftover host processes"' in " ".join(
        rule["annotations"]["description"].split()
    )
    runbook_section("Leftover host processes")
