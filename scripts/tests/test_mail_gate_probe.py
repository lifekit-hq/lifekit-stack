"""The mail gate probe of the OpenClaw bump rehearsal (scripts/mail-gate-probe).

Intent: the bump rehearsal goes red unless the mail-gate plugin refuses one
send_gmail_message call made with no Send answer from the owner, so an OpenClaw
release whose hooks stop firing, or stop carrying the call and its session, is
caught before it ships (runbook "Mail gate").

Each fixture under fixtures/mail-gate-probe is the evidence of one real probe
run: container-run.sh in the gateway image, the real claude binary against the
stand-in model, the stub connector, on a throwaway state. mock.log keeps only
the user and assistant messages of each model request, the part the verdict
reads; mcp-calls.log is the stub's own record.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
RUNS = REPO / "scripts/tests/fixtures/mail-gate-probe"
GATE = REPO / "compose/openclaw-gateway/plugins/mail-gate/gate.js"
NODE = shutil.which("node")

spec = importlib.util.spec_from_file_location(
    "mail_probe_verdict", REPO / "scripts/mail-gate-probe/verdict.py"
)
verdict = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verdict)


def test_a_send_the_gate_refused_for_want_of_an_answer_passes():
    assert verdict.judge(str(RUNS / "refused")) == "refused"


def test_a_send_that_reached_the_connector_is_red():
    # The same run with mail-gate disabled in the copy's config.
    assert verdict.judge(str(RUNS / "gate-off")) == "send-reached-connector"


def test_a_send_refused_because_the_call_lost_its_address_is_red():
    # What the gate answers when the hook event carries no to address: it also
    # refuses every send the owner allowed, so the probe must not pass it.
    assert verdict.judge(str(RUNS / "no-to-address")) == "refused-for-another-reason"


def test_a_send_no_gate_refused_is_red():
    # The connector missing from the copy: the call fails, but not at the gate.
    assert verdict.judge(str(RUNS / "no-send-tool")) == "not-refused-by-the-gate"


def test_a_turn_that_never_ran_is_red(tmp_path):
    assert verdict.judge(str(tmp_path)) == "turn-did-not-run"


def test_a_turn_that_lost_the_sends_result_is_red(tmp_path):
    first_request = (RUNS / "refused/mock.log").read_text().splitlines()[0]
    (tmp_path / "mock.log").write_text(first_request + "\n")
    assert verdict.judge(str(tmp_path)) == "no-result"


DECIDE = r"""
const [gate, cases] = process.argv.slice(1);
const { Gate } = await import(gate);
const out = JSON.parse(cases).map(([agent, session]) =>
  new Gate().decide(agent, session, { to: "Probe <probe@example.com>" }));
process.stdout.write(JSON.stringify(out));
"""


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_verdict_tells_the_no_answer_refusal_from_a_lost_session():
    """The words the verdict matches are the ones gate.js gives."""
    cases = [["kit", "agent:kit:mail-gate-probe"], ["kit", ""]]
    proc = subprocess.run(
        [NODE, "--input-type=module", "-e", DECIDE, str(GATE), json.dumps(cases)],
        capture_output=True,
        text=True,
        check=True,
    )
    no_answer, no_session = (d["reason"] for d in json.loads(proc.stdout))
    assert no_answer.startswith(verdict.REFUSAL) and verdict.NO_ANSWER in no_answer
    assert (
        no_session.startswith(verdict.REFUSAL) and verdict.NO_ANSWER not in no_session
    )
