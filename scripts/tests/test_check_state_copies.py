"""check-state-copies.sh: a hand-made copy in the gateway state folder fails the check.

Intent: LIS-184 review finding 1 (the deploy must fail on a hand-made copy in the
state folder) and finding 2 (OpenClaw's own config ring is not a hand-made copy).
"""

import subprocess
from pathlib import Path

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


def test_openclaw_own_config_ring_and_migration_originals_pass(tmp_path):
    touch(
        tmp_path,
        "openclaw.json",
        "openclaw.json.bak",
        "openclaw.json.bak.1",
        "openclaw.json.bak.4",
        "agents/finance/agent/openclaw-agent.sqlite.auth-profile-migration-db4e9680.bak",
        "state/openclaw.sqlite.doctor-cron-1795604387123.bak",
        "agents/career/agent/openclaw-agent.sqlite.pre-startup-migration-e082ee66.bak",
    )

    result = run_check(tmp_path)

    assert result.returncode == 0, result.stderr


def test_planted_hand_made_copy_fails_and_is_named(tmp_path):
    planted = "agents/kit/workspace/AGENTS.md.bak-layers"
    touch(tmp_path, "openclaw.json", "openclaw.json.bak.1", planted)

    result = run_check(tmp_path)

    assert result.returncode == 1
    assert str(tmp_path / planted) in result.stderr


def test_hand_made_sqlite_copy_with_sidecar_fails(tmp_path):
    touch(tmp_path, "agents/kit/agent/openclaw-agent.sqlite.bak-2026-10-31-cost-fixes-shm")

    result = run_check(tmp_path)

    assert result.returncode == 1
