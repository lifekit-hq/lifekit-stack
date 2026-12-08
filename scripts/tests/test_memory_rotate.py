"""Behaviour of scripts/rotate/memory-rotate.sh against a temp agents dir.

logrotate is stubbed out (LOGROTATE) so the run never touches the host's real
logs; the trajectory delete runs for real.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/rotate/memory-rotate.sh"
DAY = 86400


def trajectory_find_line() -> str:
    lines = [
        ln.strip()
        for ln in SCRIPT.read_text().splitlines()
        if ln.strip().startswith("find ")
    ]
    assert len(lines) == 1, lines
    return lines[0]


def run(tmp_path: Path, agents: Path) -> subprocess.CompletedProcess:
    log = tmp_path / "logrotate.args"
    stub = tmp_path / "logrotate"
    stub.write_text(f'#!/bin/sh\necho "$@" > {log}\n')
    stub.chmod(0o755)
    env = {
        **os.environ,
        "ROTATE_STATE": str(tmp_path / "rotation"),
        "OPENCLAW_AGENTS": str(agents),
        "ROTATE_DIR": str(tmp_path / "conf"),
        "LOGROTATE": str(stub),
    }
    return subprocess.run(
        ["bash", str(SCRIPT)], env=env, capture_output=True, text=True, check=False
    )


def aged(path: Path, days: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}\n")
    then = time.time() - days * DAY
    os.utime(path, (then, then))
    return path


def test_the_one_find_line_deletes_trajectory_files_after_60_days():
    line = trajectory_find_line()
    assert re.search(r"-name '\*\.trajectory\.jsonl\*'", line), line
    assert re.search(r"-mtime \+60\b", line), line
    assert line.endswith("-delete"), line
    assert "*/sessions/*" in line, line


def test_old_trajectories_go_and_everything_else_stays(tmp_path):
    agents = tmp_path / "agents"
    sessions = agents / "kit/sessions"
    old = aged(sessions / "a.trajectory.jsonl", 90)
    old_gz = aged(sessions / "b.trajectory.jsonl.gz", 90)
    recent = aged(sessions / "c.trajectory.jsonl", 59)
    transcript = aged(sessions / "a.jsonl", 300)
    pointer = aged(sessions / "a.trajectory-path.json", 300)
    elsewhere = aged(agents / "kit/workspace/d.trajectory.jsonl", 90)

    result = run(tmp_path, agents)

    assert result.returncode == 0, result.stderr
    assert not old.exists() and not old_gz.exists()
    assert recent.exists() and transcript.exists() and pointer.exists()
    assert elsewhere.exists()
    args = (tmp_path / "logrotate.args").read_text().split()
    assert args == [
        "--state",
        f"{tmp_path}/rotation/logrotate.state",
        f"{tmp_path}/conf/logrotate-memory.conf",
    ]


def test_a_missing_agents_dir_is_not_an_error(tmp_path):
    result = run(tmp_path, tmp_path / "no-agents")
    assert result.returncode == 0, result.stderr
