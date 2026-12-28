"""The own_account rule of scripts/cron/reconcile.py (scripts/cron/route_rules.py).

The bug: ledger-pulse, Ledger's row, announces on Ledger's account `finance`,
but its failure alert of 2026-12-28 (a trigger timeout) went out on Kit's
account `default`, the account every declared failure alert named. It
reached the owner from Kit's bot, and the gateway logged "Conversation context
skipped: the destination belongs to a different agent". The rows below are
live rows as `openclaw cron list --all --json` printed them that day, with the
owner chat swapped for the test's, and the bindings are the live gateway's.
"""

from __future__ import annotations

import pytest

from test_cron_reconcile import OWNER, Box

RULES_ONLY = """
rules: {delivery_channels: [telegram], own_account: true}
jobs: []
"""

LEDGER_PULSE = {
    "id": "2a583393-621d-461c-8ba4-3a52222bb701",
    "name": "ledger-pulse",
    "agentId": "finance",
    "enabled": True,
    "delivery": {
        "mode": "announce",
        "channel": "telegram",
        "to": OWNER,
        "accountId": "finance",
        "bestEffort": True,
    },
    "failureAlert": {
        "after": 1,
        "channel": "telegram",
        "to": OWNER,
        "mode": "announce",
        "accountId": "default",
    },
    "payload": {"kind": "agentTurn", "message": "Pulse."},
}
# Its alert names no account, so OpenClaw sends it from Ledger's own bot.
LEDGER_OPPORTUNITY = {
    "id": "b0c1d2e3-0000-4000-8000-000000000001",
    "name": "ledger-opportunity",
    "agentId": "finance",
    "enabled": True,
    "delivery": {
        "mode": "announce",
        "channel": "telegram",
        "to": OWNER,
        "accountId": "finance",
        "bestEffort": True,
    },
    "failureAlert": {"channel": "telegram", "to": OWNER},
    "payload": {"kind": "agentTurn", "message": "Opportunities."},
}
# A Ledger row whose announce names no account, as a scratch gateway on the
# production image stored it; that gateway sent the announce from Ledger's bot.
LEDGER_NO_ACCOUNT = {
    "id": "0fbabeeb-0718-4911-acbc-df44c1e70105",
    "name": "announce-no-account",
    "agentId": "finance",
    "enabled": True,
    "delivery": {"mode": "announce", "channel": "telegram", "to": OWNER},
    "payload": {
        "kind": "command",
        "argv": ["sh", "-c", "echo announce with no account"],
    },
}
# The reader has no bot of its own: its alert can only go out on Kit's.
DOC_DOOR = {
    "id": "b0c1d2e3-0000-4000-8000-000000000002",
    "name": "doc-door",
    "agentId": "reader",
    "enabled": True,
    "delivery": {"mode": "none", "channel": "last"},
    "failureAlert": {
        "after": 1,
        "channel": "telegram",
        "to": OWNER,
        "mode": "announce",
        "accountId": "default",
    },
    "payload": {"kind": "agentTurn", "message": "Documents."},
}


def rule_lines(stdout: str) -> list[str]:
    return [line for line in stdout.splitlines() if "(rule own_account)" in line]


def test_a_failure_alert_on_kits_bot_for_ledgers_row_is_drift(tmp_path):
    box = Box(tmp_path, RULES_ONLY)
    box.add_raw(LEDGER_PULSE)
    r = box.run("--check")
    assert r.returncode == 1, r.stdout + r.stderr
    assert rule_lines(r.stdout) == [
        "ledger-pulse (rule)                drift  failure alert goes out on telegram"
        " account 'default', kit's bot: want 'finance', finance's own (rule own_account)"
    ]


@pytest.mark.parametrize(
    "row", [LEDGER_OPPORTUNITY, LEDGER_NO_ACCOUNT, DOC_DOOR], ids=lambda r: r["name"]
)
def test_a_row_sending_from_its_own_or_the_only_bot_agrees(tmp_path, row):
    box = Box(tmp_path, RULES_ONLY)
    box.add_raw(row)
    r = box.run("--check")
    assert r.returncode == 0, r.stdout + r.stderr
    assert rule_lines(r.stdout) == []


def test_the_repo_manifest_sends_ledgers_and_learnclaws_alerts_from_their_bots(
    tmp_path,
):
    box = Box(tmp_path, manifest=None)
    box.add_raw(LEDGER_PULSE)
    r = box.run("apply")
    assert rule_lines(r.stdout) == [], r.stdout + r.stderr
    jobs = box.jobs()
    assert jobs["ledger-pulse"]["failureAlert"]["accountId"] == "finance"
    for name in ("learnclaw-morning", "leetcode-daily"):
        assert jobs[name]["failureAlert"]["accountId"] == "reading"


def test_a_check_that_cannot_read_the_bindings_exits_3(tmp_path):
    box = Box(tmp_path, RULES_ONLY)
    (box.state / "openclaw.json").unlink()
    r = box.run("--check")
    assert r.returncode == 3
    assert "no channel bindings" in r.stderr
