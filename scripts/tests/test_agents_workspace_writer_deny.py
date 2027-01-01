"""The Workspace connector's two write tools are Kit's alone (docs/openclaw-agent-design.md):
Kit adds an appointment after the owner's yes and sends mail through the mail gate, and no
other agent's entry holds the calendar writer, google-workspace__manage_event, or Gmail
send, google-workspace__send_gmail_message, since Ledger's, career's and learnclaw's work
sends no mail. Each denies both, except the reader, whose allow-list cap grants neither
(scripts/calendar-deny-canary and each agent's scripts/agent-canary cases prove it on a
real turn). apply adds a shipped deny a live entry lacks and never removes one, and leaves
the reader's cap to the operator. The fake gateway and manifest rows are
test_agents_reconcile's."""

from __future__ import annotations

import json
from fnmatch import fnmatch

import pytest
from test_agents_reconcile import DEFS, ROWS, SEND, Box, line, sends

WRITER = "google-workspace__manage_event"
GMAIL_SEND = "google-workspace__send_gmail_message"
WRITERS = [WRITER, GMAIL_SEND]


def deny(entry: dict) -> list:
    return (entry.get("tools") or {}).get("deny") or []


def live_deny(box) -> dict:
    return {n: deny(e) for n, e in box.get()["agents"]["entries"].items()}


def shipped(name: str) -> dict:
    return json.loads((DEFS / name / "agent.json").read_text())["agents"]["entries"][
        name
    ]


DENIED = ["career", "finance", "learnclaw"]


@pytest.mark.parametrize("writer", WRITERS)
def test_no_agent_but_kit_holds_a_workspace_writer(writer):
    for name in ROWS:
        tools = shipped(name).get("tools") or {}
        if name == "kit":
            assert writer not in deny(shipped(name))
        elif "allow" in tools:
            assert not [a for a in tools["allow"] if fnmatch(writer, a)], name
        else:
            assert writer in deny(shipped(name)), name
    assert sorted(n for n in ROWS if "allow" not in shipped(n)["tools"]) == sorted(
        ["kit", *DENIED]
    )


@pytest.mark.parametrize("agent", DENIED)
def test_a_live_entry_without_the_deny_is_drift_and_apply_adds_it(tmp_path, agent):
    box = Box(tmp_path)
    box.edit(lambda c: c["agents"]["entries"][agent]["tools"].pop("deny"))
    # the policy check reports it (policy.jsonc); reconcile --check itself no longer reads it
    box.findings(
        {
            "checkId": "policy/tools-required-deny-missing",
            "message": f"agent '{agent}' does not deny required tool.",
            "ocPath": f"oc://openclaw.config/agents/entries/{agent}/tools/deny",
        }
    )
    r = box.run("--check")
    assert r.returncode == 1
    assert "policy/tools-required-deny-missing" in line(r.stdout, agent)
    box.findings()
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    assert {n: all(w in d for w in WRITERS) for n, d in live_deny(box).items()} == {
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
    assert "tools.deny ['browser'], which the tools file does not ship" in line(
        box.run("--check").stdout, "career"
    )
