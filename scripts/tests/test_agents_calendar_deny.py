"""Calendar writes are Kit's alone: Kit adds an appointment after the owner's yes, and
no other agent's entry holds the calendar writer, google-workspace__manage_event. Each
denies it, except the reader, whose allow-list cap does not grant it
(scripts/calendar-deny-canary proves both on a real turn). apply adds a shipped deny a
live entry lacks and never removes one, and leaves the reader's cap to the operator.
The fake gateway and manifest rows are test_agents_reconcile's."""

from __future__ import annotations

import json
from fnmatch import fnmatch

import pytest
from test_agents_reconcile import DEFS, ROWS, SEND, Box, line, sends

WRITER = "google-workspace__manage_event"


def deny(entry: dict) -> list:
    return (entry.get("tools") or {}).get("deny") or []


def live_deny(box) -> dict:
    return {n: deny(e) for n, e in box.get()["agents"]["entries"].items()}


def shipped(name: str) -> dict:
    return json.loads((DEFS / name / "agent.json").read_text())["agents"]["entries"][
        name
    ]


DENIED = ["career", "finance", "learnclaw"]


def test_no_agent_but_kit_holds_the_calendar_writer():
    for name in ROWS:
        tools = shipped(name).get("tools") or {}
        if name == "kit":
            assert WRITER not in deny(shipped(name))
        elif "allow" in tools:
            assert not [a for a in tools["allow"] if fnmatch(WRITER, a)], name
        else:
            assert WRITER in deny(shipped(name)), name
    assert sorted(n for n in ROWS if "allow" not in shipped(n)["tools"]) == sorted(
        ["kit", *DENIED]
    )


@pytest.mark.parametrize("agent", DENIED)
def test_a_live_entry_without_the_deny_is_drift_and_apply_adds_it(tmp_path, agent):
    box = Box(tmp_path)
    box.edit(lambda c: c["agents"]["entries"][agent]["tools"].pop("deny"))
    r = box.run("--check")
    assert r.returncode == 1
    want = json.dumps(deny(shipped(agent)))
    assert f"tools.deny=null, shipped {want}" in line(r.stdout, agent)
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    assert {n: WRITER in d for n, d in live_deny(box).items()} == {
        n: n in DENIED for n in ROWS
    }
    assert sends(box) == SEND
    patches = [c for c in box.writes() if c[:2] == ["config", "patch"]]
    assert len(patches) == 1


def test_a_deny_live_holds_beyond_the_shipped_ones_stays_and_is_drift(tmp_path):
    box = Box(tmp_path)
    box.edit(
        lambda c: c["agents"]["entries"]["career"]["tools"].update(deny=["browser"])
    )
    assert box.run("apply").returncode == 1
    assert live_deny(box)["career"] == ["browser", *deny(shipped("career"))]
    assert "tools.deny=" in line(box.run("--check").stdout, "career")
