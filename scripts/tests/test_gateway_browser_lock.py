"""A gateway start leaves no stale browser profile lock (issue 1035).

Runs the compose entrypoint under /bin/sh against a throwaway state dir, with
the CLIs it would install faked so nothing is fetched.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
COMPOSE = REPO / "compose/openclaw/docker-compose.yml"
LOCKS = ["SingletonLock", "SingletonCookie", "SingletonSocket"]


def test_gateway_start_clears_stale_browser_locks(tmp_path: Path) -> None:
    gateway = yaml.safe_load(COMPOSE.read_text())["services"]["openclaw-gateway"]
    shell, flag, script, argv0 = gateway["entrypoint"]
    script = script.replace("$$", "$")  # compose's escape for a literal $

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for cli in (
        "claude",
        "clawhub",
        "summarize",
        "nutrition-claw",
        "life-state",
        "npm",
    ):
        (bin_dir / cli).write_text("#!/bin/sh\n")
        (bin_dir / cli).chmod(0o755)

    state = tmp_path / "state"
    profiles = [state / "browser" / name / "user-data" for name in ("openclaw", "work")]
    for profile in profiles:
        profile.mkdir(parents=True)
        for lock in LOCKS:
            # Chromium's locks are dangling symlinks: "<hostname>-<pid>".
            (profile / lock).symlink_to("0123456789ab-211")
        (profile / "Local State").write_text("{}")

    env = os.environ | {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "OPENCLAW_STATE_DIR": str(state),
    }
    # Its own session, so that anything the entrypoint leaves behind dies with it.
    proc = subprocess.Popen(
        [shell, flag, script, argv0, "true"],
        env=env,
        stdout=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        assert proc.wait(timeout=30) == 0
    finally:
        with contextlib.suppress(ProcessLookupError):  # nothing left behind
            os.killpg(proc.pid, signal.SIGKILL)

    for profile in profiles:
        assert sorted(p.name for p in profile.iterdir()) == ["Local State"]
