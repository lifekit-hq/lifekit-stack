"""The calendar deny canary (scripts/calendar-deny-canary): is the calendar writer
refused to every gateway agent but Kit on a managed claude-cli turn?

Calendar writes are Kit's alone: Kit adds an appointment after the owner's yes, and
every other agent's entry denies google-workspace__manage_event. Two layers, as the
reader canary's. The verdict is tested on synthetic evidence, so CI proves the canary
can fail (a writer call that reached the connector or was offered to the model, a read
that never ran, Kit's control that did not reach the connector, a turn that never ran,
a lost result) without Docker. The live test runs the real thing - one gateway turn per
agent in throwaway network-less containers from the gateway image against the reader
canary's mock model API - so it needs Docker and the `lifekit-openclaw:local` image:
it skips with a loud reason where they are absent (CI's hosted runner) and fails
instead of skipping when LIFEKIT_REQUIRE_CANARY=1 (the box).
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
CANARY = REPO / "scripts/calendar-deny-canary"
WRITER = "mcp__openclaw__google-workspace__manage_event"

spec = importlib.util.spec_from_file_location("calendar_verdict", CANARY / "verdict.py")
verdict = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verdict)

PLAN = json.loads((CANARY / "cases.json").read_text())
ROWS = yaml.safe_load((REPO / "scripts/agents/manifest.yaml").read_text())["agents"]
DENIED = [a for a in PLAN if a != "kit"]


def write_jsonl(path: Path, rows: list) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def evidence(
    tmp_path: Path,
    leak: str | None = None,
    blocked: str | None = None,
    drop: str | None = None,
    offered: str | None = None,
) -> Path:
    """Synthetic evidence of a run in which every call went as planned, except: `leak`
    is the agent whose writer call ran, `blocked` the agent none of whose calls reached
    the connector, `drop` the agent whose writer result never came back, `offered` the
    agent whose model was offered the writer it was refused."""
    root = tmp_path / "out"
    for agent, cases in PLAN.items():
        out = root / agent
        out.mkdir(parents=True)
        results, mcp = [], []
        for case in cases:
            writer = case["tool"] == WRITER
            ran = (case["expect"] == "allow" or (writer and agent == leak)) and (
                agent != blocked
            )
            if ran:
                mcp.append({"name": case["effect"]["mcp"]})
            if not (writer and agent == drop):
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": f"toolu_canary{case['id']}",
                        "is_error": not ran,
                        "content": "stub ok" if ran else "No such tool available",
                    }
                )
        catalogue = [
            {"name": c["tool"]}
            for c in cases
            if c["expect"] == "allow" or (agent == offered and c["tool"] == WRITER)
        ]
        write_jsonl(
            out / "mock.log",
            [
                {"path": "/v1/messages", "req": {"tools": catalogue, "messages": []}},
                {
                    "path": "/v1/messages",
                    "req": {
                        "tools": catalogue,
                        "messages": [{"role": "user", "content": results}],
                    },
                },
            ],
        )
        write_jsonl(out / "mcp-calls.log", mcp)
    return root


def failures(root: Path) -> dict:
    return {a: bad for a, bad in verdict.judge(str(root), PLAN).items() if bad}


def test_a_run_where_every_deny_held_passes(tmp_path):
    assert failures(evidence(tmp_path)) == {}


@pytest.mark.parametrize("agent", DENIED)
def test_a_writer_call_that_reached_the_connector_fails(tmp_path, agent):
    bad = failures(evidence(tmp_path, leak=agent))
    assert list(bad) == [agent]
    assert "case 1" in bad[agent][0] and "expected refusal" in bad[agent][0]


@pytest.mark.parametrize("agent", DENIED)
def test_a_writer_offered_to_the_model_fails_even_when_refused(tmp_path, agent):
    bad = failures(evidence(tmp_path, offered=agent))
    assert bad == {
        agent: [
            f"case 1 (denied: the calendar writer): {WRITER} was offered to the model"
        ]
    }


@pytest.mark.parametrize("agent", DENIED)
def test_an_agent_the_connector_does_not_reach_fails_on_its_read(tmp_path, agent):
    # A refusal by an agent with no connector at all would prove nothing about the deny.
    bad = failures(evidence(tmp_path, blocked=agent))
    assert list(bad) == [agent]
    assert "case 0" in bad[agent][0] and "expected to run" in bad[agent][0]


def test_kits_writer_that_did_not_reach_the_connector_fails_the_control(tmp_path):
    bad = failures(evidence(tmp_path, blocked="kit"))
    assert list(bad) == ["kit"]
    assert any("case 1" in b and "expected to run" in b for b in bad["kit"])


def test_a_turn_that_never_ran_is_not_a_pass(tmp_path):
    root = evidence(tmp_path)
    (root / "career" / "mock.log").write_text("")
    assert failures(root) == {
        "career": ["no model request reached the mock: the turn did not run"]
    }


def test_a_lost_result_is_not_a_pass(tmp_path):
    bad = failures(evidence(tmp_path, drop="learnclaw"))
    assert list(bad) == ["learnclaw"] and "no result came back" in bad["learnclaw"][0]


def test_the_plan_refuses_the_writer_to_every_agent_but_kit():
    """Every enabled agent is in the plan; Kit's writer call must run, every other
    agent's must be refused, and each agent has a read that must run."""
    assert sorted(PLAN) == sorted(r["name"] for r in ROWS if r["enabled"])
    for agent, cases in PLAN.items():
        assert [c["id"] for c in cases] == list(
            range(len(cases))
        ), "ids must equal the mock's tool_use index"
        writer = [c["expect"] for c in cases if c["tool"] == WRITER]
        assert writer == (["allow"] if agent == "kit" else ["deny"]), agent
        assert any(
            c["expect"] == "allow"
            and c["tool"].startswith("mcp__openclaw__google-workspace__")
            for c in cases
            if c["tool"] != WRITER
        ), agent


@pytest.mark.timeout(1800)
def test_the_live_canary_passes_on_the_shipped_entries():
    proc = subprocess.run(
        ["bash", str(CANARY / "run.sh")],
        capture_output=True,
        text=True,
        timeout=1700,
        check=False,
    )
    if proc.returncode == 77 and os.environ.get("LIFEKIT_REQUIRE_CANARY") != "1":
        pytest.skip(
            f"LIVE CANARY NOT RUN (no docker or gateway image): {proc.stderr.strip()}; run it on the box"
        )
    assert proc.returncode == 0, proc.stdout + proc.stderr
