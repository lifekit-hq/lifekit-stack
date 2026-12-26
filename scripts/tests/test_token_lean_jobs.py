"""The script that keeps model turns out of kit's needs-you digest:
skills/secondmate-relay/needs-you-digest.mjs (the digest's precomputed reads),
and the prompt the reconciler gives the digest row.

Nothing touches live data or the gateway: the ledger is a scratch file.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DIGEST = REPO / "skills/secondmate-relay/needs-you-digest.mjs"


# --- needs-you-digest.mjs ---------------------------------------------------

pytestmark_node = pytest.mark.skipif(shutil.which("node") is None, reason="no node")


def run_digest(tmp_path, ledger):
    path = tmp_path / "open.json"
    if ledger is not None:
        path.write_text(ledger if isinstance(ledger, str) else json.dumps(ledger))
    return subprocess.run(
        ["node", str(DIGEST), str(path)],
        env={
            "PATH": "/usr/bin:/bin:" + str(Path(shutil.which("node")).parent),
            "TZ": "UTC",
        },
        capture_output=True,
        text=True,
        check=False,
    )


@pytestmark_node
def test_digest_lists_the_open_ledger_oldest_first_with_lettered_options(tmp_path):
    ledger = [
        {"ask": "newer", "options": ["x", "y"], "opened": "2026-10-30"},
        {
            "ask": "older",
            "options": ["p", "q", "r"],
            "context": "http://c",
            "opened": "2026-10-01",
        },
    ]
    r = run_digest(tmp_path, ledger)
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [
        "ledger: 2 open, oldest first",
        "- older | context: http://c | options: A) p B) q C) r",
        "- newer | options: A) x B) y",
    ]


@pytestmark_node
def test_digest_reports_a_missing_ledger_and_a_bad_ledger(tmp_path):
    out = run_digest(tmp_path, None).stdout
    assert out.splitlines() == ["ledger: none"]
    r = run_digest(tmp_path, '{"not": "array"}')
    assert r.returncode == 0
    assert r.stdout.splitlines() == ["needs-you digest failed: not a JSON array"]


# --- the digest's declaration ------------------------------------------------


def test_the_digest_prompt_no_longer_gathers_the_ledger_by_hand(cron_rows):
    text = cron_rows["needs-you-digest"]["payload"]["message"]
    assert "Read needs-you/open.json" not in text


def test_the_digest_prompt_names_no_fleet_source(cron_rows):
    text = cron_rows["needs-you-digest"]["payload"]["message"]
    assert "fleet" not in text.lower()
    assert "relay.sh status" not in text


@pytestmark_node
def test_digest_hides_a_reply_entrys_mail_ids_only(tmp_path):
    # The ids after 'ref:' serve the send in kit's main session only; the
    # owner's digest message must never carry them.
    ledger = [
        {
            "id": "reply-18f3a0b1c2d3e4f5",
            "ask": "Reply to Ana - Lease? Proposed reply: Yes, Friday works.",
            "options": ["Send", "Skip"],
            "context": "ref: msg=18f3a0b1c2d3e4f5 thread=18f39 to=ana@example.com",
            "opened": "2026-12-21",
        },
        {
            "id": "other",
            "ask": "other",
            "options": ["x", "y"],
            "context": "see http://c ref: 1",
            "opened": "2026-12-22",
        },
    ]
    r = run_digest(tmp_path, ledger)
    assert r.stdout.splitlines() == [
        "ledger: 2 open, oldest first",
        "- Reply to Ana - Lease? Proposed reply: Yes, Friday works. | options: A) Send B) Skip",
        "- other | context: see http://c ref: 1 | options: A) x B) y",
    ]


@pytestmark_node
def test_digest_hides_an_appointment_entrys_mail_ids_only(tmp_path):
    ledger = [
        {
            "id": "appt-18f3a0b1c2d3e4f5",
            "ask": "Add to your calendar: Dentist, Mon 28 Dec 2026 10:30-11:30 Europe/Dublin?",
            "options": ["Add", "Skip"],
            "context": "ref: msg=18f3a0b1c2d3e4f5 start=2026-12-28T10:30 end=2026-12-28T11:30 tz=Europe/Dublin",
            "opened": "2026-12-21",
        },
    ]
    r = run_digest(tmp_path, ledger)
    assert r.stdout.splitlines() == [
        "ledger: 1 open, oldest first",
        "- Add to your calendar: Dentist, Mon 28 Dec 2026 10:30-11:30 Europe/Dublin? | options: A) Add B) Skip",
    ]
