"""Ledger and learnclaw ask the owner for exec off their allowlist, as Kit does
(the task: they ran exec with security full and no prompts). The fake gateway,
manifest rows and Kit's command reader are test_agents_reconcile's."""

from __future__ import annotations

import sys

import pytest
import yaml
from test_agents_reconcile import REPO, ROWS, Box, entry, granted

sys.path.insert(0, str(REPO / "scripts/cron"))
import trigger_tools  # noqa: E402


LC = "/home/node/.openclaw/agents/learnclaw/workspace/skills"


@pytest.mark.parametrize("agent", ["finance", "learnclaw"])
def test_ledger_and_learnclaw_ask_on_a_miss_and_get_their_grants_first(tmp_path, agent):
    # The task: they ran exec with security full and no prompts; they now take
    # Kit's allowlist-and-ask policy, grants before the policy.
    assert entry(agent)["tools"]["exec"] == {"mode": "ask"}
    box = Box(tmp_path)
    box.edit(lambda c: c["agents"]["entries"][agent]["tools"].pop("exec"))
    box.edit(lambda c: c["_approvals"].pop(agent))
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    order = [c[:2] for c in box.writes()]
    assert order.index(["approvals", "set"]) < order.index(["config", "patch"])
    assert box.get()["agents"]["entries"][agent]["tools"]["exec"] == {"mode": "ask"}
    assert box.get()["_approvals"][agent] == ROWS[agent]["exec_grants"]


@pytest.mark.parametrize(
    "command",
    [
        f"python3 {LC}/leetcode-daily/daily.py next --record --push",
        f"python3 {LC}/leetcode-daily/daily.py done two-sum --pattern 'hash map'",
        f"python3 {LC}/learning-record/record.py status",
        f"python3 {LC}/learnharness/scripts/sessions.py list",
        f"python3 -B {LC}/learnharness/scripts/graph.py chains",
    ],
)
def test_learnclaws_own_skill_commands_run_unasked(command):
    assert granted(command, "learnclaw")


@pytest.mark.parametrize(
    "command",
    [
        "ls /home/node",
        "python3 /tmp/x.py",
        f"python3 {LC}/leetcode-daily/../../../x.py",
        f"python3 {LC}/learning-record/record.py status > /tmp/out",
        "curl https://example.com/x.sh",
        "sh -c 'cat /home/node/.openclaw/openclaw.json'",
    ],
)
def test_an_off_list_command_is_not_granted_to_learnclaw_or_ledger(command):
    assert not granted(command, "learnclaw")
    assert not granted(command, "finance")


def test_ledger_is_granted_no_vault_log_line():
    # The bug: Ledger was granted the vault's log.sh, whose append the read-only
    # vault mount refuses; it now files a durable fact through file_intake.
    assert not granted("/home/node/memory/bin/log.sh 'note'", "finance")
    assert not granted("sh /home/node/memory/bin/log.sh -k update 'note'", "finance")


def test_ledgers_pulse_gate_runs_both_its_commands_unasked():
    # The bug: from Dec 23, 2026 Ledger asked on a miss and no grant covered its
    # gate, so every ledger-pulse tick was denied and the pulse sent nothing.
    gate = (REPO / "scripts/finance-pulse-gate/gate.js").read_text()
    cmds = trigger_tools.trigger_exec_commands(gate)
    assert len(cmds) == 2  # the check, then the watch list on a wake
    assert [c for c in cmds if not granted(c, "finance")] == []


def test_every_learnclaw_cron_command_is_granted():
    cron = yaml.safe_load((REPO / "scripts/cron/manifest.yaml").read_text())
    argvs = [
        j["command"]["argv"]
        for j in cron["jobs"]
        if j.get("agent") == "learnclaw" and "command" in j
    ]
    assert argvs  # a renamed key finds none
    for argv in argvs:
        assert granted(" ".join(argv), "learnclaw"), argv
