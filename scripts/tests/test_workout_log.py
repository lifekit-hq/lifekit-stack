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
