"""The app-door-unanswered rule (rules.yml, group owner-captures) in promtool, with
its 2-minute hold, through test_alert_rules.py's decay_fires. It sits in its own
file because test_alert_rules.py is held at its line count (the standard's K3).
"""

from __future__ import annotations

import pytest
from test_alert_rules import decay_fires

# The Infinitary door's run of unanswered reads (lifekit-gauges.sh app-door, every 5
# minutes): its first read went out ten minutes into the series, so the reads at 10,
# 15 and 20 minutes went unanswered by 20m; `stale` is the scrape after an answer
# took the series away. The ask: page when the door has not answered for 10 minutes.
DOOR_UNANSWERED = "lifekit_app_door_unanswered_since_timestamp_seconds"


@pytest.mark.parametrize(
    ("values", "eval_time", "fires"),
    [
        ("600x40", "22m", False),  # over 10 minutes since 21m, held for 2
        ("600x40", "23m", True),  # three reads in a row unanswered, and still none
        ("600x21 stale", "23m", False),  # the 10-minute read answered a minute late
        ("600x21 stale", "40m", False),  # and it stays clear
        # An answer at 15m, then a new run from 25m: counted from 25m, not 10m.
        ("600x14 stale _x9 1500x20", "34m", False),
        ("600x14 stale _x9 1500x20", "38m", True),
    ],
)
def test_the_door_unanswered_for_10_minutes_pages(values, eval_time, fires):
    assert (
        decay_fires(
            "app-door-unanswered", [(DOOR_UNANSWERED, values)], eval_time, hold=True
        )
        is fires
    )
