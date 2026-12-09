"""The workout-log skill's install (docs/runbook.md, "Kit's workout log").

The skill is a row of scripts/skills/manifest.yaml (issue 912), installed by
scripts/skills/reconcile.py against a fake gateway, so nothing here touches live
data or the gateway.
"""

from __future__ import annotations

import os
from pathlib import Path

import skill_install

REPO = Path(__file__).resolve().parents[2]
SKILL = REPO / "skills/workout-log"


def test_the_declared_skill_installs_and_converges(tmp_path):
    workspace = tmp_path / "config/agents/kit/workspace"
    workspace.mkdir(parents=True)
    for _ in range(2):
        r = skill_install.install(tmp_path, "workout-log", tmp_path / "config")
        assert r.returncode == 0, r.stderr
    assert "in place" in r.stdout
    dest = workspace / "skills/workout-log"
    for f in ("SKILL.md", "wger.py"):
        assert (dest / f).read_bytes() == (SKILL / f).read_bytes()
    assert os.access(dest / "wger.py", os.X_OK)


def test_the_install_skips_an_agent_without_a_workspace(tmp_path):
    (tmp_path / "config").mkdir()
    r = skill_install.install(tmp_path, "workout-log", tmp_path / "config")
    assert r.returncode == 0
    assert "skip, no workspace for agent kit" in r.stdout


def test_the_skill_and_the_gateway_no_longer_carry_workout_claw():
    """wger is the one workout record (issue 848): nothing calls, bakes or mounts the old CLI."""
    skill = (SKILL / "SKILL.md").read_text()
    assert "workout-claw" not in skill
    assert '"bins"' not in skill  # nothing to find on PATH: the skill is wger.py alone
    assert "wger.py log-write" in skill and "wger.py logs" in skill
    assert "workout-claw" not in (SKILL / "wger.py").read_text()
    gateway = REPO / "compose/openclaw-gateway"
    assert "workout-claw" not in (gateway / "package.json").read_text()
    assert "workout-claw" not in (gateway / "Dockerfile").read_text()
    assert (
        "workout-claw" not in (REPO / "compose/openclaw/docker-compose.yml").read_text()
    )
    kit = (REPO / "defaults/agents/kit/workspace/AGENTS.md").read_text()
    assert "workout-claw" not in kit
    goals = (REPO / "scripts/fleet-publisher/fleet-goals.json").read_text()
    assert "workout-claw" not in goals
