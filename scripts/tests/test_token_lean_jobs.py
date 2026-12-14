"""The script that keeps model turns out of kit's needs-you digest:
skills/secondmate-relay/needs-you-digest.mjs (the digest's precomputed reads),
and the digest's prompt in scripts/cron/messages/needs-you-digest.md.

relay.sh is a stub; nothing touches live data or the gateway.
"""

from __future__ import annotations

import datetime
import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DIGEST = REPO / "skills/secondmate-relay/needs-you-digest.mjs"
DIGEST_PROMPT = REPO / "scripts/cron/messages/needs-you-digest.md"


# --- needs-you-digest.mjs ---------------------------------------------------

pytestmark_node = pytest.mark.skipif(shutil.which("node") is None, reason="no node")


def fleet(**over):
    base = {
        "generated_epoch": int(time.time()),
        "counts": {"active_children": 2, "queued_open": 3, "decisions_open": 2},
        "decisions_open": [
            {
                "summary": "pick a thing",
                "reason": "A or B",
                "hold_bucket": "live",
                "board_url": "http://b/1",
            },
            {"summary": "later thing", "reason": "x", "hold_bucket": "dated"},
        ],
        "queued": [
            {"hold_bucket": "aged"},
            {"hold_kind": "waiting"},
            {"hold_bucket": "dated"},
            {"hold_bucket": "blocked"},
            {},
        ],
        "landed": [
            # The digest runs with TZ=UTC (run_digest), so "today" is the UTC day,
            # not the host's local day (they differ for hours around midnight).
            {
                "completion": {
                    "date": datetime.datetime.now(datetime.UTC).date().isoformat()
                }
            },
            {"completion": {"date": "2020-01-01"}},
        ],
    }
    base.update(over)
    return base


def run_digest(tmp_path, ledger, status, rc=0):
    relay = tmp_path / "relay.sh"
    if rc == 0:
        (tmp_path / "status.json").write_text(status)
        relay.write_text(f'#!/bin/sh\ncat "{tmp_path}/status.json"\n')
    else:
        relay.write_text("#!/bin/sh\necho 'curl: (7) refused' >&2\nexit 7\n")
    path = tmp_path / "open.json"
    if ledger is not None:
        path.write_text(ledger if isinstance(ledger, str) else json.dumps(ledger))
    return subprocess.run(
        ["node", str(DIGEST), str(path)],
        env={
            "PATH": "/usr/bin:/bin:" + str(Path(shutil.which("node")).parent),
            "NEEDS_YOU_RELAY": str(relay),
            "TZ": "UTC",
        },
        capture_output=True,
        text=True,
        check=False,
    )


@pytestmark_node
def test_digest_precomputes_ledger_and_fleet(tmp_path):
    ledger = [
        {"ask": "newer", "options": ["x", "y"], "opened": "2026-10-30"},
        {
            "ask": "older",
            "options": ["p", "q", "r"],
            "context": "http://c",
            "opened": "2026-10-01",
        },
    ]
    r = run_digest(tmp_path, ledger, json.dumps(fleet()))
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [
        "ledger: 2 open, oldest first",
        "- older | context: http://c | options: A) p B) q C) r",
        "- newer | options: A) x B) y",
        "fleet decisions: 1 live",
        "- pick a thing | reason: A or B | board: http://b/1",
        "later: 2 parked · 1 dated · 1 blocked",
        "fleet: 2 working · 3 queued · 1 landed today",
    ]


@pytestmark_node
def test_digest_flags_partial_view_and_unlisted_decisions(tmp_path):
    f = fleet(generated_epoch=int(time.time()) - 7200)
    f["counts"]["decisions_open"] = 5
    out = run_digest(tmp_path, [], json.dumps(f)).stdout
    assert "fleet: partial, last updated 2h ago" in out
    assert "not shown: 3" in out
    assert out.startswith("ledger: 0 open")


@pytestmark_node
def test_digest_reports_a_missing_ledger_a_bad_ledger_and_a_failed_status(tmp_path):
    out = run_digest(tmp_path, None, json.dumps(fleet())).stdout
    assert out.splitlines()[0] == "ledger: none"
    out = run_digest(tmp_path, '{"not": "array"}', json.dumps(fleet())).stdout
    assert out.splitlines()[0] == "needs-you digest failed: not a JSON array"
    r = run_digest(tmp_path, [], "", rc=7)
    assert r.returncode == 0
    assert "fleet status unavailable: curl: (7) refused" in r.stdout
    assert "fleet decisions" not in r.stdout


# --- the digest's declaration ------------------------------------------------


def test_the_digest_prompt_no_longer_gathers_the_ledger_by_hand():
    text = DIGEST_PROMPT.read_text()
    assert "Read needs-you/open.json" not in text
    assert "relay.sh status' and read the fleet JSON" not in text
