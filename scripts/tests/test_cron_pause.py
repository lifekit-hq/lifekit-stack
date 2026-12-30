"""The paused_until field of scripts/cron/manifest.yaml (the learning rows' holiday pause)."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts/cron"))
import reconcile  # noqa: E402


@pytest.mark.parametrize(
    "today, enabled",
    [
        ("2026-12-30", False),  # paused now
        ("2027-01-03", False),  # the end date itself is still paused
        ("2027-01-04", True),  # the first home day after: wanted enabled again
    ],
)
def test_the_repo_pauses_the_two_learning_rows_through_3_jan_2027(today, enabled):
    jobs = {
        j["name"]: j
        for j in reconcile.load_manifest(
            REPO / "scripts/cron/manifest.yaml", today=date.fromisoformat(today)
        )["jobs"]
    }
    for name in ("learnclaw-morning", "leetcode-daily"):
        assert jobs[name]["enabled"] is enabled, name


def test_a_paused_row_must_declare_enabled_true(tmp_path):
    path = tmp_path / "manifest.yaml"
    path.write_text(
        "jobs:\n  - {name: a, agent: kit, enabled: false, paused_until: 2027-01-03}\n"
    )
    with pytest.raises(reconcile.BadManifest, match="enabled: true"):
        reconcile.load_manifest(path, today=date(2026, 12, 30))
