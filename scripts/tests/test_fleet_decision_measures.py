"""decision_measures.py: the fleet publisher's FLEET_MEASURES_CMD. A fake
`fleet-policy` stands in for the real one and answers `register --json` from
fixture documents (fleet-register.v1, as fleet-policy's docs/register.md
describes its `numbers`)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/fleet-publisher/decision_measures.py"

THIS_WEEK = {
    "schema": "fleet-register.v1",
    "week": "2026-W50",
    "items": [{"subject": "an item the page must never carry"}],
    "numbers": {
        "week": "2026-W50",
        "from": "2026-12-07",
        "to": "2026-12-13",
        "complete": False,
        "recorded": True,
        "reached_him": 7,
        "reached_him_by_actor": {"agent": 1, "intake-shape": 2, "lifekit-vps": 4},
        "reached_him_by_home": {"fm-vps": 7},
        "answered": 4,
        "picked_recommendation": 3,
        "answered_without_rec": 0,
        "recommendation_pick_rate": 0.75,
        "reversals": 1,
        "no_row": 6,
    },
}
LAST_WEEK = {
    "schema": "fleet-register.v1",
    "week": "2026-W49",
    "items": [],
    "numbers": {
        "week": "2026-W49",
        "from": "2026-11-30",
        "to": "2026-12-06",
        "complete": True,
        "recorded": True,
        "reached_him": 82,
        "reached_him_by_actor": {"agent": 11, "fleet-policy-cron": 71},
        "reached_him_by_home": {"firstmate": 12, "fm-vps": 70},
        "answered": 9,
        "picked_recommendation": 9,
        "recommendation_pick_rate": 1.0,
        "reversals": 0,
    },
}

# Prints FAKE_THIS for `--week current`, FAKE_LAST for no --week; logs argv.
FAKE_POLICY = """#!/usr/bin/env python3
import os, sys
with open(os.environ["POLICY_LOG"], "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
args = sys.argv[1:]
key = "FAKE_THIS" if "current" in args else "FAKE_LAST"
if os.environ.get(key + "_FAIL"):
    sys.exit(2)
sys.stdout.write(os.environ[key])
"""


def run(tmp_path, this=THIS_WEEK, last=LAST_WEEK, binary=None, **env):
    fake = tmp_path / "fleet-policy"
    fake.write_text(FAKE_POLICY)
    fake.chmod(0o755)
    log = tmp_path / "policy.log"
    log.unlink(missing_ok=True)
    result = subprocess.run(
        [sys.executable, "-I", str(SCRIPT)],
        env={
            "PATH": os.environ["PATH"],
            "FLEET_POLICY_BIN": str(binary or fake),
            "POLICY_LOG": str(log),
            "FAKE_THIS": json.dumps(this),
            "FAKE_LAST": json.dumps(last),
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    calls = log.read_text().splitlines() if log.exists() else []
    return result, calls


def measures(tmp_path, **kwargs):
    result, calls = run(tmp_path, **kwargs)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout), calls


def test_both_weeks_carry_the_measures_the_target_and_its_date(tmp_path):
    doc, _ = measures(tmp_path)
    assert doc["read"] is True and doc["reason"] is None
    assert doc["target"] == {
        "measure": "reached_him",
        "under_per_week": 10,
        "by": "2026-12-21",
        "decision": "0017",
    }
    assert doc["this_week"] == {
        "read": True,
        "reason": None,
        "week": "2026-W50",
        "from": "2026-12-07",
        "to": "2026-12-13",
        "complete": False,
        "recorded": True,
        "reached_him": 7,
        "reached_him_by_actor": {"agent": 1, "intake-shape": 2, "lifekit-vps": 4},
        "reached_him_by_home": {"fm-vps": 7},
        "answered": 4,
        "picked_recommendation": 3,
        "recommendation_pick_rate": 0.75,
        "reversals": 1,
    }
    last = doc["last_week"]
    assert (last["week"], last["complete"], last["reached_him"]) == (
        "2026-W49",
        True,
        82,
    )
    assert last["recommendation_pick_rate"] == 1.0 and last["reversals"] == 0


def test_it_reads_only_and_publishes_no_item(tmp_path):
    result, calls = run(tmp_path)
    # The running week and fleet-policy's default (the last completed one); no
    # `--out`, so fleet-policy writes nothing.
    assert sorted(calls) == ["register --json", "register --json --week current"]
    assert "never carry" not in result.stdout and "items" not in json.loads(
        result.stdout
    )


def test_a_missing_fleet_policy_is_read_false_never_zero(tmp_path):
    doc, _ = measures(tmp_path, binary=tmp_path / "nowhere")
    assert doc["read"] is False
    assert doc["reason"] == "unread: this_week, last_week"
    for name in ("this_week", "last_week"):
        week = doc[name]
        assert week["read"] is False
        assert week["reason"] == "fleet-policy register unreadable (FileNotFoundError)"
        assert "reached_him" not in week and "reversals" not in week
    assert doc["target"]["under_per_week"] == 10


def test_one_unreadable_week_does_not_hide_the_other(tmp_path):
    doc, _ = measures(tmp_path, FAKE_LAST_FAIL="1")
    assert doc["read"] is False and doc["reason"] == "unread: last_week"
    assert doc["this_week"]["read"] is True and doc["this_week"]["reached_him"] == 7
    assert doc["last_week"]["read"] is False
    assert "reached_him" not in doc["last_week"]


def test_output_that_is_not_a_register_is_read_false(tmp_path):
    for bad in ({}, [], {"schema": "other"}, {"schema": "fleet-register.v1"}):
        doc, _ = measures(tmp_path, last=bad)
        assert doc["last_week"] == {
            "read": False,
            "reason": "fleet-policy register output not understood",
        }
    result, _ = run(tmp_path, FAKE_LAST="not json")
    assert json.loads(result.stdout)["last_week"]["read"] is False


def test_an_unrecorded_week_keeps_its_counts_null(tmp_path):
    unrecorded = {
        "schema": "fleet-register.v1",
        "numbers": {
            "week": "2026-W48",
            "from": "2026-11-23",
            "to": "2026-11-29",
            "complete": True,
            "recorded": False,
            "reached_him": None,
            "reached_him_by_actor": {},
            "answered": None,
            "recommendation_pick_rate": None,
            "reversals": None,
        },
    }
    doc, _ = measures(tmp_path, last=unrecorded)
    week = doc["last_week"]
    assert week["read"] is True and week["recorded"] is False
    assert week["reached_him"] is None and week["reversals"] is None
    assert week["reached_him_by_actor"] is None
    assert week["recommendation_pick_rate"] is None
    assert doc["read"] is True


def test_a_count_that_is_not_a_count_is_null_not_zero(tmp_path):
    odd = json.loads(json.dumps(LAST_WEEK))
    odd["numbers"].update(
        reached_him="many", reversals=-1, recommendation_pick_rate=True, answered=2.5
    )
    odd["numbers"]["reached_him_by_actor"] = {"agent": "x", "ok": 3}
    week = measures(tmp_path, last=odd)[0]["last_week"]
    assert week["reached_him"] is None and week["reversals"] is None
    assert week["recommendation_pick_rate"] is None and week["answered"] is None
    assert week["reached_him_by_actor"] == {"ok": 3}


def test_arguments_are_refused(tmp_path):
    result = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--out", "x"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2 and result.stdout == ""
