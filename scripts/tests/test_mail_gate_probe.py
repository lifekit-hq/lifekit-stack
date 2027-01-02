"""The mail gate probe of the OpenClaw bump rehearsal (scripts/mail-gate-probe).

Intent: the bump rehearsal goes red unless the mail-gate plugin holds one
send_gmail_message call made where no owner can be asked (a CLI turn has no chat for
the plugin approval), so an OpenClaw release whose hooks stop firing, stop carrying
the call and its session, or stop blocking an approval nobody can answer, is caught
before it ships (runbook "Mail gate").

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


def test_a_send_held_on_an_approval_nobody_could_answer_passes():
    assert verdict.judge(str(RUNS / "refused")) == "refused"


def test_a_send_that_reached_the_connector_is_red():
    # The same run with mail-gate disabled in the copy's config.
    assert verdict.judge(str(RUNS / "gate-off")) == "send-reached-connector"


def test_a_send_refused_because_the_call_lost_its_address_is_red():
    # What the gate answers when the hook event carries no to address: it also
    # refuses every send the owner would allow, so the probe must not pass it.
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


def test_a_block_with_no_approval_raised_by_the_gate_is_red(tmp_path):
    # OpenClaw's own block text, but the gateway log has no line of the gate asking:
    # something else blocked the send before the gate saw it.
    shutil.copytree(RUNS / "refused", tmp_path / "run")
    (tmp_path / "run/gateway.log").write_text("")
    assert verdict.judge(str(tmp_path / "run")) == "refused-for-another-reason"


ASK = r"""
const [plugin] = process.argv.slice(1);
const hooks = {};
const lines = [];
(await import(plugin)).default.register({
  on: (name, fn) => { hooks[name] = fn; },
  logger: { info: (m) => lines.push(m), warn: (m) => lines.push(m) },
});
const ctx = { agentId: "kit", sessionKey: "agent:kit:mail-gate-probe" };
const send = (params) => hooks.before_tool_call({ toolName: "google-workspace__send_gmail_message", params }, ctx);
const asked = await send({ to: "Probe <probe@example.com>" });
const lost = await send({ subject: "no to address" });
process.stdout.write(JSON.stringify({ asked: asked.requireApproval?.title, lost: lost.blockReason, lines }));
"""


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_verdict_matches_the_words_the_plugin_gives():
    """The log line the verdict looks for is the one index.js writes, and the gate's own
    refusal of a call that lost its address starts as the verdict reads it."""
    proc = subprocess.run(
        [NODE, "--input-type=module", "-e", ASK, (GATE.parent / "index.js").as_uri()],
        capture_output=True,
        text=True,
        check=True,
        env={"MAIL_GATE_TRUSTED_RECIPIENTS": "/nonexistent"},
    )
    got = json.loads(proc.stdout)
    assert got["asked"]
    assert any(verdict.ASKED in line for line in got["lines"])
    assert got["lost"].startswith(verdict.REFUSAL)
