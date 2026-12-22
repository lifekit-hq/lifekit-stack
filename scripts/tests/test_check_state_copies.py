"""check-state-copies.sh: a hand-made copy in the gateway state folder fails the check.

OpenClaw's own files pass: its config ring, its models.json backup and its
migration originals. A folder the check cannot judge exits 2, never 1.
"""

import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "check-state-copies.sh"


def run_check(state: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(SCRIPT), str(state)], capture_output=True, text=True, check=False
    )


def touch(state: Path, *names: str) -> None:
    for name in names:
        path = state / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")


OPENCLAW_OWN = [
    "openclaw.json",
    "agents/kit/workspace/AGENTS.md",
    "agents/kit/workspace/SOUL.md",
    "openclaw.json.bak",
    "openclaw.json.bak.1",
    "openclaw.json.bak.4",
    "agents/kit/agent/models.json.bak-1782637339235",
    "agents/finance/agent/openclaw-agent.sqlite.auth-profile-migration-db4e9680.bak",
    "state/openclaw.sqlite.doctor-cron-1795604387123-8160f473.bak",
    "agents/career/agent/openclaw-agent.sqlite.pre-startup-migration-e082ee66.bak",
]


def test_openclaw_own_files_pass(tmp_path):
    touch(tmp_path, *OPENCLAW_OWN)

    result = run_check(tmp_path)

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "planted",
    [
        "agents/kit/workspace/AGENTS.md.bak-layers",
        "agents/finance/workspace/AGENTS.md.bak.2026-07-03",
        "agents/kit/sessions/sessions.json.bak.20260527",
        "agents/kit/agent/openclaw-agent.sqlite.bak-2026-10-31-cost-fixes-shm",
        "cron/jobs.json.bak",
        # Persona copies found beside live workspace files on the reference box.
        "agents/finance/workspace/AGENTS.md.pre-persona-install",
        "agents/kit/workspace/AGENTS.md.pre-learnclaw",
        "agents/kit/workspace/AGENTS.md.orig",
        "agents/learnclaw/workspace/SOUL.md.copy",
    ],
)
def test_planted_hand_made_copy_fails_and_is_named(tmp_path, planted):
    touch(tmp_path, *OPENCLAW_OWN, planted)

    result = run_check(tmp_path)

    assert result.returncode == 1
    assert str(tmp_path / planted) in result.stderr
    assert result.stderr.count(str(tmp_path)) == 1


def test_missing_folder_exits_2_not_1(tmp_path):
    result = run_check(tmp_path / "absent")

    assert result.returncode == 2
