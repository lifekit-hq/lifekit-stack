"""The vault-read rule of scripts/cron/reconcile.py and the steps that satisfy it
(LIS-260 evening note, the Sunday review's health targets)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from test_cron_reconcile import REPO, Box, evening_box, table

sys.path.insert(0, str(REPO / "scripts/cron"))
import reconcile  # noqa: E402


EVENING_STEP3_OLD = (
    "3. Priorities and rules: read /home/node/memory/system/goals.md and "
    "/home/node/memory/domains/career.md when it exists. These are the durable "
    "priorities; do not copy them into the note, only apply them."
)
EVENING_STEP3_NEW = (
    "3. Priorities and rules: read /home/node/memory/system/goals.md and "
    "/home/node/memory/domains/career.md (when it exists) with memory_get, the only "
    "tool that reaches them; call it again with from when a page comes back cut "
    "short. This job runs no command: never call exec, and use read only for files "
    "in the workspace. These are the durable priorities; do not copy them into the "
    "note, only apply them."
)


def evening_with_step3(step3: str) -> str:
    return f'Evening note.\n\nGather:\n2. Calendar: read it.\n{step3}\n4. Tasks.\n\nNote format: "## Plan" (blocks).'


def test_apply_turns_the_evening_note_step_three_into_a_memory_get_read(tmp_path):
    # LIS-260: Kit's read refuses the vault pages, so step 3 sent it to exec cat,
    # which a cron run cannot ask for.
    box = evening_box(tmp_path, evening_with_step3(EVENING_STEP3_OLD), agent="kit")
    r = box.run("--check")
    assert r.returncode == 1, r.stdout + r.stderr
    assert table(r)["evening-plan-note"][0] == "drift"
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    payload = box.jobs()["evening-plan-note"]["payload"]
    assert payload["message"] == evening_with_step3(EVENING_STEP3_NEW)


def test_an_evening_note_with_the_memory_get_step_agrees(tmp_path):
    box = evening_box(tmp_path, evening_with_step3(EVENING_STEP3_NEW), agent="kit")
    r = box.run("--check")
    assert r.returncode == 0, r.stdout + r.stderr


def test_the_vault_read_rule_covers_every_agent_whose_file_tools_stay_in_its_workspace():
    # The rule exists because read is confined to the workspace, so its agents are
    # exactly those whose tools file ships tools.fs.workspaceOnly true.
    rules = reconcile.load_manifest(REPO / "scripts/cron/manifest.yaml")["rules"]
    confined = []
    for f in (REPO / "defaults/agents").glob("*/agent.json"):
        entry = json.loads(f.read_text())["agents"]["entries"][f.parent.name]
        if ((entry.get("tools") or {}).get("fs") or {}).get("workspaceOnly") is True:
            confined.append(f.parent.name)
    assert sorted(rules["memory_path_agents"]) == sorted(confined)


def kit_memory_box(tmp_path: Path, message: str) -> Box:
    box = Box(
        tmp_path,
        manifest="rules: {memory_path_agents: [kit]}\njobs: []\n",
    )
    box.add_raw(
        {
            "id": "x1",
            "name": "probe",
            "agentId": "kit",
            "payload": {"kind": "agentTurn", "message": message},
        }
    )
    return box


@pytest.mark.parametrize(
    "line",
    [
        "Run `awk '/kcal/' /home/node/memory/domains/health.md`.",
        "Read /home/node/memory/domains/career.md with read.",
        "Run `sed 's/kcal/kJ/' /home/node/memory/domains/health.md`.",
        "Run `python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/gym.py week` and take targets from /home/node/memory/domains/health.md.",
    ],
)
def test_a_kit_row_naming_a_vault_path_without_memory_get_or_a_grant_is_drift(
    tmp_path, line
):
    r = kit_memory_box(tmp_path, f"Gather:\n{line}\n").run("--check")
    assert r.returncode == 1, r.stdout + r.stderr
    state, detail = table(r)["probe (rule)"]
    assert state == "drift"
    assert "line 2 names /home/node/memory/" in detail
    assert line not in detail


@pytest.mark.parametrize(
    "line",
    [
        "Read /home/node/memory/system/goals.md with memory_get.",
        'Run `grep "kcal target|protein target" /home/node/memory/domains/health.md`.',
        "Run `cat /home/node/memory/system/goals.md`.",
        "No vault path here.",
    ],
)
def test_a_kit_row_reaching_a_vault_path_by_memory_get_or_a_grant_agrees(
    tmp_path, line
):
    r = kit_memory_box(tmp_path, f"Gather:\n{line}\n").run("--check")
    assert r.returncode == 0, r.stdout + r.stderr


def test_the_sunday_review_gym_and_food_step_reads_the_health_page_with_memory_get(
    tmp_path,
):
    # The captain's answer to the LIS-263 review: tighten the class check and
    # point the Sunday review's targets at memory_get in the same change.
    step = reconcile.repo_text("scripts/cron/messages/sunday-review/gym-food-step.md")
    assert "memory_get" in step
    assert kit_memory_box(tmp_path, step).run("--check").returncode == 0
    old = "targets in the yaml block of /home/node/memory/domains/health.md). If"
    (tmp_path / "old").mkdir()
    assert kit_memory_box(tmp_path / "old", old).run("--check").returncode == 1


SUNDAY_OLD_STEP = (
    "1. Gym and food last 7 days: run `python3 /home/node/.openclaw/agents/kit/"
    "workspace/skills/workout-log/gym.py week`. Food line: targets in the "
    "```yaml health-declared block of /home/node/memory/domains/health.md). "
    "If 0 days logged, say so."
)


def test_apply_replaces_the_old_sunday_review_gym_and_food_step(tmp_path):
    repo = reconcile.load_manifest(REPO / "scripts/cron/manifest.yaml")
    job = next(j for j in repo["jobs"] if j["name"] == "sunday-review")
    job["turn"].pop("message_block")
    box = Box(tmp_path, manifest=json.dumps({"rules": repo["rules"], "jobs": [job]}))
    box.add_raw(
        {
            "id": "x1",
            "name": "sunday-review",
            "agentId": "kit",
            "payload": {
                "kind": "agentTurn",
                "message": f"Sunday review. One Telegram message, max 14 lines, no preamble, no closing line.\n\n{SUNDAY_OLD_STEP}\n2. Meal prep.\n",
                "model": reconcile.cron_model(),
            },
        }
    )
    assert box.run("--check").returncode == 1
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    step = reconcile.repo_text("scripts/cron/messages/sunday-review/gym-food-step.md")
    msg = box.jobs()["sunday-review"]["payload"]["message"]
    head = reconcile.repo_text("scripts/cron/messages/sunday-review/rich-head.md")
    assert msg == f"Sunday review. {head}\n\n{step}\n2. Meal prep.\n"
