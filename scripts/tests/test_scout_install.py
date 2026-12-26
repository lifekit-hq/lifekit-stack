"""The scout's systemd timer and installer (scripts/scout).

What this file pins: the timer fires daily at 05:30 London time and is
persistent; the installer installs feed2exec and puts down the unit and timer,
which `systemd-analyze verify` accepts, without enabling the timer; it drops the
retired firstmate settings and judge units, writes only the lens directory to
scout.env, and needs root outside a test root. apt-get and systemctl are stubs.
"""

from __future__ import annotations

import configparser
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DIR = REPO / "scripts/scout"
INSTALLER = DIR / "install-scout.sh"
TIMER = DIR / "lifekit-scout.timer"


@pytest.mark.skipif(
    shutil.which("systemd-analyze") is None, reason="needs systemd-analyze"
)
def test_timer_fires_daily_at_0530_london_time():
    timer = configparser.ConfigParser(strict=False, interpolation=None)
    timer.optionxform = str
    timer.read(TIMER)
    spec = timer["Timer"]["OnCalendar"]
    assert timer["Timer"]["Persistent"] == "true"

    def elapses(base: str) -> list[str]:
        out = subprocess.run(
            [
                "systemd-analyze",
                "calendar",
                "--iterations=3",
                f"--base-time={base}",
                spec,
            ],
            capture_output=True,
            text=True,
            check=True,
            # TZ=UTC pins the output shape: with a non-UTC host zone systemd adds an
            # "(in UTC)" line, with a UTC host it does not.
            env={**os.environ, "TZ": "UTC"},
        ).stdout
        return re.findall(r"(?:Next elapse|Iteration #\d+): \w+ (\S+ \S+) UTC", out)

    # 05:30 in London is 05:30 UTC in winter and 04:30 UTC under BST, every day
    assert elapses("2026-11-16 00:00:00 UTC") == [
        "2026-11-16 05:30:00",
        "2026-11-17 05:30:00",
        "2026-11-18 05:30:00",
    ]
    assert elapses("2026-07-01 00:00:00 UTC") == [
        "2026-07-01 04:30:00",
        "2026-07-02 04:30:00",
        "2026-07-03 04:30:00",
    ]


def test_installer_installs_feed2exec_and_units_but_does_not_enable(tmp_path):
    root = tmp_path / "root"
    calls = tmp_path / "calls"
    for name in ("apt-get", "systemctl"):
        p = tmp_path / name
        p.write_text(f'#!/usr/bin/env bash\necho "{name} $*" >> "{calls}"\n')
        p.chmod(0o755)
    r = subprocess.run(
        ["bash", str(INSTALLER)],
        env={
            **os.environ,
            "INSTALL_ROOT": str(root),
            "APT_GET": str(tmp_path / "apt-get"),
            "SYSTEMCTL": str(tmp_path / "systemctl"),
            "SCOUT_USER": "scoutuser",
        },
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr
    log = calls.read_text()
    assert "apt-get install -y feed2exec" in log
    assert "systemctl daemon-reload" in log
    assert "enable" not in log and "start" not in log
    unit = (root / "etc/systemd/system/lifekit-scout.service").read_text()
    assert "User=scoutuser" in unit and "__" not in unit
    assert (root / "etc/systemd/system/lifekit-scout.timer").is_file()
    if shutil.which("systemd-analyze"):
        v = subprocess.run(
            [
                "systemd-analyze",
                "verify",
                str(root / "etc/systemd/system/lifekit-scout.service"),
                str(root / "etc/systemd/system/lifekit-scout.timer"),
            ],
            capture_output=True,
            text=True,
        )
        # verify also lints the host's own units; only our units are ours to fix
        ours = [
            ln for ln in (v.stdout + v.stderr).splitlines() if "lifekit-scout" in ln
        ]
        assert v.returncode == 0 and ours == [], v.stdout + v.stderr
    assert "FM_INBOX" not in unit and "firstmate" not in unit


def install(tmp_path, *, lens_dir=None):
    root = tmp_path / "root"
    for name in ("apt-get", "systemctl"):
        p = tmp_path / name
        p.write_text("#!/usr/bin/env bash\n")
        p.chmod(0o755)
    env = {
        **os.environ,
        "INSTALL_ROOT": str(root),
        "APT_GET": str(tmp_path / "apt-get"),
        "SYSTEMCTL": str(tmp_path / "systemctl"),
    }
    if lens_dir:
        env["SCOUT_LENS_DIR"] = lens_dir
    r = subprocess.run(
        ["bash", str(INSTALLER)], env=env, capture_output=True, text=True
    )
    assert r.returncode == 0, r.stderr
    return root


def test_installer_drops_the_retired_firstmate_settings_and_judge_units(tmp_path):
    root = tmp_path / "root"
    (root / "etc/lifekit").mkdir(parents=True)
    (root / "etc/systemd/system").mkdir(parents=True)
    # what the host holds before this change
    (root / "etc/lifekit/scout.env").write_text(
        "FM_INBOX_BIN=/home/denys/fm-vps/bin/fm-inbox.sh\n"
        "FM_INBOX_HOME=/home/denys/fm-vps\n"
        "SCOUT_LENS_DIR=/srv/memory/system/scout\n"
        "SCOUT_JUDGE_HOME=/home/denys/fm-vps\n"
    )
    for name in ("lifekit-scout-judge.service", "lifekit-scout-judge.timer"):
        (root / "etc/systemd/system" / name).write_text("[Unit]\n")
    install(tmp_path)
    assert (root / "etc/lifekit/scout.env").read_text() == (
        "SCOUT_LENS_DIR=/srv/memory/system/scout\n"
    )
    assert sorted(p.name for p in (root / "etc/systemd/system").iterdir()) == [
        "lifekit-scout.service",
        "lifekit-scout.timer",
    ]


def test_installer_writes_the_lens_dir_only(tmp_path):
    root = install(tmp_path, lens_dir="/srv/memory/system/scout")
    assert (root / "etc/lifekit/scout.env").read_text() == (
        "SCOUT_LENS_DIR=/srv/memory/system/scout\n"
    )


def test_installer_needs_root_outside_a_test_root():
    r = subprocess.run(
        ["bash", str(INSTALLER)],
        env={k: v for k, v in os.environ.items() if k != "INSTALL_ROOT"},
        capture_output=True,
        text=True,
    )
    if os.geteuid() != 0:
        assert r.returncode == 1 and "root" in r.stderr
