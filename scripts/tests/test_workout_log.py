"""The workout-log skill's install (docs/runbook.md, "Kit's workout log").

The skill is a row of scripts/skills/manifest.yaml (issue 912), installed by
scripts/skills/reconcile.py against a fake gateway, so nothing here touches live
data or the gateway.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import skill_install
import yaml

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


def test_no_service_binds_the_retired_workout_claw_state_dir():
    """wger is the one workout record (issue 848): the gateway and CLI containers mount no workout store."""
    compose = yaml.safe_load(
        (REPO / "compose/openclaw/docker-compose.yml").read_text()
    )
    for name in ("openclaw-gateway", "openclaw-cli"):
        targets = [
            re.sub(r"\$\{[^}]*\}", "", v).split(":")[1]
            if isinstance(v, str)
            else v["target"]
            for v in compose["services"][name]["volumes"]
        ]
        assert "/home/node/.workout-claw" not in targets, name
