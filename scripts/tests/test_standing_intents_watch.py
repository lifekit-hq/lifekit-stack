"""scripts/standing-intents/watch.py: the watch list of standing intents.

Intent: the scheduled runs that read mail, the calendar and finance events (Kit's
today brief, the needs-you digest, Ledger's pulse) check what they read against
the owner's live standing intents, because OpenClaw matches an intent only on a
chat turn (docs/runbook.md, "The watch list: standing intents in scheduled runs").

Each agent store here is built from OpenClaw's own table definition
(fixtures/openclaw-standing-intents.sql), in WAL mode like the gateway's stores,
with rows shaped the way the `intent` tool writes them (keywords as a JSON array,
times in epoch milliseconds).
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
WATCH = REPO / "scripts/standing-intents/watch.py"
SCHEMA = (
    Path(__file__).resolve().parent / "fixtures/openclaw-standing-intents.sql"
).read_text()

spec = importlib.util.spec_from_file_location("watch", WATCH)
watch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)

NOW_MS = 1797930000000  # 2026-12-22 09:00 UTC
DAY_MS = 86_400_000


def store(state: Path, agent: str, rows: list[dict], table: bool = True) -> Path:
    path = state / "agents" / agent / "agent" / "openclaw-agent.sqlite"
    path.parent.mkdir(parents=True)
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    if table:
        db.executescript(SCHEMA)
    for n, row in enumerate(rows, 1):
        db.execute(
            "INSERT INTO standing_intents (id, description, trigger_keywords, status,"
            " expires_at, max_fires, fire_count, last_fired_at, created_at)"
            " VALUES (?, ?, ?, ?, ?, 3, ?, ?, ?)",
            (
                f"{agent}-{n}",
                row["description"],
                json.dumps(row["keywords"]),
                row.get("status", "armed"),
                row["expires_at"],
                row.get("fire_count", 0),
                row.get("last_fired_at"),
                NOW_MS - 10 * DAY_MS,
            ),
        )
    db.commit()
    db.close()
    return path


def run(state: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(WATCH)],
        env={"OPENCLAW_STATE_DIR": str(state), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_the_list_holds_every_agents_live_intents_soonest_end_first(tmp_path):
    store(
        tmp_path,
        "kit",
        [
            {
                "description": "Remind me to check the rent transfer went out.",
                "keywords": ["rent", "landlord deposit"],
                "expires_at": 1805529600000,  # 2027-03-20 08:00 UTC
            },
            {
                "description": "Ask the dentist about the invoice.",
                "keywords": ["dentist"],
                "status": "fired",
                "fire_count": 1,
                "last_fired_at": NOW_MS - DAY_MS,
                "expires_at": 1800007200000,  # 2027-01-15 10:00 UTC
            },
            {
                "description": "Book the car service.",
                "keywords": ["car service"],
                "status": "done",
                "expires_at": 1805529600000,
            },
            {
                "description": "Bring up the gym membership.",
                "keywords": ["gym"],
                "status": "cancelled",
                "expires_at": 1805529600000,
            },
            {
                "description": "Tell me about the flight refund.",
                "keywords": ["refund"],
                "expires_at": 1796126400000,  # 2026-12-01: past its end date
            },
        ],
    )
    store(
        tmp_path,
        "finance",
        [
            {
                "description": "Re-read the NVDA thesis before acting.",
                "keywords": ["NVDA"],
                "status": "pending",
                "expires_at": 1802597400000,  # 2027-02-14 09:30 UTC
            },
            {
                "description": "Old payday note.",
                "keywords": ["payday"],
                "status": "expired",
                "expires_at": 1796126400000,
            },
        ],
    )
    store(tmp_path, "reader", [])

    text = watch.render(watch.live_intents(tmp_path, NOW_MS))

    assert text.splitlines() == [
        "WATCH list",
        watch.HEADER,
        '1. When "dentist" comes up: Ask the dentist about the invoice. (Kit, until Fri 15 Jan)',
        '2. When "NVDA" comes up: Re-read the NVDA thesis before acting. (Ledger, until Sun 14 Feb)',
        '3. When "rent" or "landlord deposit" comes up: Remind me to check the rent'
        " transfer went out. (Kit, until Sat 20 Mar)",
    ]


def test_more_than_twenty_live_intents_list_the_twenty_ending_soonest(tmp_path):
    store(
        tmp_path,
        "kit",
        [
            {
                "description": f"Reminder {n}.",
                "keywords": [f"topic{n}"],
                "expires_at": NOW_MS + n * DAY_MS,
            }
            for n in range(1, 24)
        ],
    )
    lines = watch.render(watch.live_intents(tmp_path, NOW_MS)).splitlines()
    items = [ln for ln in lines if ln[:1].isdigit()]
    assert len(items) == 20
    assert items[0].startswith('1. When "topic1" comes up: Reminder 1.')
    assert items[-1].startswith('20. When "topic20" comes up: Reminder 20.')
    assert lines[-1] == "+3 more, ending later, not listed"


def test_a_live_intent_is_listed_and_reading_it_spends_no_fire(tmp_path):
    path = store(
        tmp_path,
        "kit",
        [
            {
                "description": "Ask the dentist about the invoice.",
                "keywords": ["dentist"],
                "expires_at": int(time.time() * 1000) + 30 * DAY_MS,
            }
        ],
    )
    before = path.read_bytes()

    r = run(tmp_path)

    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert lines[0] == "WATCH list"
    assert lines[2].startswith(
        '1. When "dentist" comes up: Ask the dentist about the invoice. (Kit, until '
    )
    assert path.read_bytes() == before
    db = sqlite3.connect(path)
    assert db.execute(
        "SELECT status, fire_count, last_fired_at FROM standing_intents"
    ).fetchall() == [("armed", 0, None)]


def test_no_live_intent_prints_watch_none(tmp_path):
    store(
        tmp_path,
        "kit",
        [
            {
                "description": "Book the car service.",
                "keywords": ["car service"],
                "status": "done",
                "expires_at": int(time.time() * 1000) + DAY_MS,
            }
        ],
    )
    store(tmp_path, "finance", [])
    r = run(tmp_path)
    assert (r.returncode, r.stdout) == (0, "WATCH none\n")


def test_a_gateway_write_in_progress_does_not_block_the_list(tmp_path):
    path = store(
        tmp_path,
        "kit",
        [
            {
                "description": "Ask the dentist about the invoice.",
                "keywords": ["dentist"],
                "expires_at": int(time.time() * 1000) + DAY_MS,
            }
        ],
    )
    writer = sqlite3.connect(path, isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("UPDATE standing_intents SET description = 'uncommitted'")
    try:
        r = run(tmp_path)
    finally:
        writer.execute("ROLLBACK")
        writer.close()
    assert r.returncode == 0, r.stdout
    assert "Ask the dentist about the invoice." in r.stdout
    assert "uncommitted" not in r.stdout


@pytest.mark.parametrize(
    ("layout", "fault"),
    [
        ("no agents", "WATCH fault: no agents directory in {state}"),
        ("no table", "WATCH fault: no agent store has a standing_intents table"),
        ("not a database", "WATCH fault: kit: file is not a database"),
    ],
)
def test_a_store_it_cannot_read_is_a_fault_never_an_empty_list(tmp_path, layout, fault):
    if layout == "no table":
        store(tmp_path, "kit", [], table=False)
        store(tmp_path, "finance", [], table=False)
    elif layout == "not a database":
        path = tmp_path / "agents/kit/agent/openclaw-agent.sqlite"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"\x00" * 4096)
    r = run(tmp_path)
    assert (r.returncode, r.stdout) == (1, fault.format(state=tmp_path) + "\n")


def test_the_deploy_installs_it_where_the_scheduled_runs_run_it(tmp_path):
    # The gateway cannot see the repo, so every deploy copies the script
    # (watch_list_install in scripts/lib/deploy-common.sh) to the one path its
    # three callers run, once the state dir holds agents.
    state = tmp_path / "config"

    def install():
        return subprocess.run(
            [
                "bash",
                "-c",
                'source "$1" && watch_list_install',
                "-",
                str(REPO / "scripts/lib/deploy-common.sh"),
            ],
            env={
                "PATH": "/usr/bin:/bin",
                "REPO_DIR": str(REPO),
                "OPENCLAW_CONFIG_DIR": str(state),
            },
            capture_output=True,
            text=True,
            check=False,
        )

    r = install()
    assert r.returncode == 0, r.stderr
    assert not state.exists()
    (state / "agents/kit/agent").mkdir(parents=True)
    r = install()
    assert r.returncode == 0, r.stderr
    installed = state / "gates/watch-list/watch.py"
    assert installed.read_bytes() == WATCH.read_bytes()
    assert installed.stat().st_mode & 0o777 == 0o755
    command = "python3 /home/node/.openclaw/gates/watch-list/watch.py"
    # The needs-you digest runs its own copy through the Lobster workflow
    # (test_needs_you.py holds that copy's install).
    for caller in (
        "scripts/cron/messages/today-brief/watch-block.md",
        "scripts/finance-pulse-gate/gate.js",
    ):
        assert command in (REPO / caller).read_text(), caller
