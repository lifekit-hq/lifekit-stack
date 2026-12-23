"""scripts/standing-intents/ending.py: the Sunday review's list of intents that end soon.

Intent (LIS-158 part standing-intents): Denys reads one Sunday line of the
intents that end in the next 7 days and says "renew". The stores are built with
OpenClaw 2026.12.14's own standing_intents table.
"""

import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "standing-intents/ending.py"
DAY = 86_400_000
# Sunday 2026-12-20 10:00 Dublin (GMT) when the review runs.
NOW = int(datetime(2026, 12, 20, 10, tzinfo=timezone.utc).timestamp() * 1000)

# Copied from the gateway image's OPENCLAW_AGENT_SCHEMA_SQL (2026.12.14).
TABLE = """CREATE TABLE standing_intents (
  intent_key INTEGER PRIMARY KEY,
  id TEXT NOT NULL UNIQUE,
  description TEXT NOT NULL,
  trigger_keywords TEXT NOT NULL,
  trigger_embedding TEXT,
  channel_scope TEXT,
  sender_scope TEXT,
  creator_sender TEXT CHECK (creator_sender IS NULL OR length(trim(creator_sender)) > 0),
  status TEXT NOT NULL CHECK (status IN ('pending', 'armed', 'fired', 'done', 'cancelled', 'expired')),
  expires_at INTEGER NOT NULL,
  max_fires INTEGER NOT NULL CHECK (max_fires > 0),
  fire_count INTEGER NOT NULL DEFAULT 0 CHECK (fire_count >= 0),
  cooldown_seconds INTEGER NOT NULL DEFAULT 86400 CHECK (cooldown_seconds >= 0),
  last_fired_at INTEGER,
  created_at INTEGER NOT NULL,
  source_session_id TEXT
) STRICT"""


def store(tmp_path: Path, agent: str, rows: list[tuple[str, str, int]]) -> Path:
    path = tmp_path / "agents" / agent / "agent" / "openclaw-agent.sqlite"
    path.parent.mkdir(parents=True)
    db = sqlite3.connect(path)
    db.execute(TABLE)
    for i, (text, status, expires) in enumerate(rows):
        db.execute(
            "INSERT INTO standing_intents (id, description, trigger_keywords, status,"
            " expires_at, max_fires, created_at) VALUES (?, ?, '[\"x\"]', ?, ?, 3, ?)",
            (f"{agent}-{i}", text, status, expires, NOW - DAY),
        )
    db.commit()
    db.close()
    return path


def run(state: Path):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--now", str(NOW), "--state", str(state)],
        capture_output=True,
        text=True,
    )


def test_lists_live_intents_ending_within_seven_days_for_both_agents(tmp_path):
    store(
        tmp_path,
        "kit",
        [
            ("Remind me to check the rent transfer", "armed", NOW + 3 * DAY),
            ("Ask about the dentist", "fired", NOW + 6 * DAY),
            ("Ends in a month", "armed", NOW + 30 * DAY),
            ("Already cancelled", "cancelled", NOW + 2 * DAY),
            ("Already expired", "expired", NOW - DAY),
        ],
    )
    store(tmp_path, "finance", [("Raise the DRAM question", "armed", NOW + 1 * DAY)])
    r = run(tmp_path)
    assert r.returncode == 0, r.stderr
    assert r.stdout == (
        "Intents ending this week: Raise the DRAM question (Ledger, until Mon 21 Dec);"
        " Remind me to check the rent transfer (Kit, until Wed 23 Dec);"
        " Ask about the dentist (Kit, until Sat 26 Dec). Say 'renew' to keep one.\n"
    )


def test_prints_nothing_when_no_live_intent_ends_this_week(tmp_path):
    store(
        tmp_path,
        "kit",
        [("Far away", "armed", NOW + 40 * DAY), ("Done", "done", NOW + DAY)],
    )
    r = run(tmp_path)
    assert (r.returncode, r.stdout) == (0, "")


def test_a_store_it_cannot_read_fails_instead_of_saying_none(tmp_path):
    r = run(tmp_path)
    assert r.returncode == 1
    assert "cannot read the intents store" in r.stderr
    assert r.stdout == ""


def test_never_writes_to_the_store(tmp_path):
    kit = store(tmp_path, "kit", [("Soon", "armed", NOW + DAY)])
    before = kit.read_bytes()
    assert run(tmp_path).returncode == 0
    assert kit.read_bytes() == before
    assert not list(kit.parent.glob("*-journal")) and not list(kit.parent.glob("*-wal"))


def test_the_deploy_installs_it_in_kits_workspace_beside_the_watch_list(tmp_path):
    # The Sunday review runs it from Kit's workspace, where Kit's exec allowlist
    # names it (scripts/agents/manifest.yaml); watch.py must be in the gates folder.
    state = tmp_path / "config"
    (state / "agents/kit/workspace").mkdir(parents=True)
    r = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1" && watch_list_install',
            "-",
            str(SCRIPT.parents[1] / "lib/deploy-common.sh"),
        ],
        env={
            "PATH": "/usr/bin:/bin",
            "REPO_DIR": str(SCRIPT.parents[2]),
            "OPENCLAW_CONFIG_DIR": str(state),
        },
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr
    installed = state / "agents/kit/workspace/scripts/standing-intents-ending.py"
    assert installed.read_bytes() == SCRIPT.read_bytes()
    assert installed.stat().st_mode & 0o777 == 0o755
    assert (state / "gates/watch-list/watch.py").exists()


def test_kit_and_ledger_may_call_the_intent_tool_their_standing_intents_rule_names():
    # Their coding profile leaves out optional plugin tools: on 2026-12-21 Kit
    # could not create the dentist intent because `intent` was not in alsoAllow.
    defaults = SCRIPT.parents[2] / "defaults/agents"
    for name in ("kit", "finance"):
        tools = json.loads((defaults / name / "agent.json").read_text())["agents"][
            "entries"
        ][name]["tools"]
        assert tools["profile"] == "coding"
        assert "intent" in tools["alsoAllow"]
