"""The workout-log skill's ensure script (docs/runbook.md, "Kit's workout log").

docker is replaced by a stub that reports no running gateway, so nothing here
touches live data or the gateway.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SKILL = REPO / "skills/workout-log"
ENSURE = REPO / "scripts/ensure-workout-log.sh"


def _stub(bindir: Path, name: str, body: str) -> None:
    path = bindir / name
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)


def test_ensure_installs_the_skill_and_converges(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    _stub(bindir, "docker", "exit 0")  # no running gateway
    workspace = tmp_path / "config/agents/kit/workspace"
    workspace.mkdir(parents=True)
    env = {
        "PATH": f"{bindir}:/usr/bin:/bin",
        "OPENCLAW_CONFIG_DIR": str(tmp_path / "config"),
    }
    for _ in range(2):
        r = subprocess.run(
            ["bash", str(ENSURE)], env=env, capture_output=True, text=True, check=False
        )
        assert r.returncode == 0, r.stderr
        assert "not checked" in r.stdout
    dest = workspace / "skills/workout-log"
    for f in ("SKILL.md", "wger.py"):
        assert (dest / f).read_bytes() == (SKILL / f).read_bytes()
    assert os.access(dest / "wger.py", os.X_OK)


def test_ensure_refuses_an_agent_without_a_workspace(tmp_path):
    env = {"PATH": "/usr/bin:/bin", "OPENCLAW_CONFIG_DIR": str(tmp_path)}
    r = subprocess.run(
        ["bash", str(ENSURE)], env=env, capture_output=True, text=True, check=False
    )
    assert r.returncode == 1
    assert "no workspace" in r.stderr
