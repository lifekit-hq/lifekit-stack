"""install-memory-sync.sh --check compares the two units, not a script copy.

Intent: the VPS sync service runs the vault's own bin/sync.sh, so the repository
no longer ships a tick and the deploy's report-only check compares only the
installed units and the timer's enabled state.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/sync/install-memory-sync.sh"
UNITS = ("memory-sync.service", "memory-sync.timer")


@pytest.fixture
def box(tmp_path):
    """A unit dir holding the repository's units and a stand-in systemctl."""
    units = tmp_path / "units"
    units.mkdir()
    for unit in UNITS:
        shutil.copy(REPO / "scripts/sync" / unit, units / unit)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "systemctl"
    stub.write_text('#!/bin/sh\n[ "$1" = is-enabled ] && echo enabled\n')
    stub.chmod(0o755)

    def check():
        return subprocess.run(
            ["bash", str(SCRIPT), "--check"],
            env={
                **os.environ,
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "MEMORY_SYNC_UNIT_DIR": str(units),
                "MEMORY_SYNC_OLD_BIN": str(tmp_path / "usr/local/bin/memory-sync.sh"),
            },
            capture_output=True,
            text=True,
            check=False,
        )

    check.units = units
    return check


def test_check_passes_on_matching_units_with_no_script_installed(box):
    r = box()

    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.splitlines() == [
        f"  {box.units}/memory-sync.service: matches",
        f"  {box.units}/memory-sync.timer: matches",
        "  memory-sync.timer: enabled",
    ]


def test_check_reports_a_drifted_service_unit(box):
    service = box.units / "memory-sync.service"
    service.write_text(
        service.read_text().replace(
            "ExecStart=/bin/bash /srv/memory/bin/sync.sh",
            "ExecStart=/usr/local/bin/memory-sync.sh",
        )
    )

    r = box()

    assert r.returncode == 1
    assert (
        f"  {service}: present but does not match the repository content"
        in r.stdout.splitlines()
    )
