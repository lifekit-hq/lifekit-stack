"""reconcile.py's cron_model_agents rule on a row an agent made in a conversation."""

from __future__ import annotations

from test_cron_reconcile import OWNER, Box, table


def test_a_row_kit_made_in_a_conversation_is_a_note_that_apply_never_edits(tmp_path):
    # Source: the bug where the one-shot follow-up row Kit made with its
    # automations tool in the owner's Telegram chat (no model, as the tool saves
    # it) failed the OpenClaw deploy's cron check, and where an operator edit of
    # its model would drop the chat's requester before the row's one run.
    box = Box(tmp_path, manifest="rules: {cron_model_agents: [kit]}\njobs: []\n")
    chat = f"agent:kit:telegram:direct:{OWNER}"
    box.add_raw(
        {
            "id": "x1",
            "name": "follow-up-reopen",
            "agentId": "kit",
            "owner": {"agentId": "kit", "sessionKey": chat, "accountId": "default"},
            "sessionKey": chat,
            "enabled": True,
            "deleteAfterRun": True,
            "schedule": {"kind": "at", "at": "2027-01-05T09:30:00.000Z"},
            "sessionTarget": f"session:{chat}",
            "payload": {
                "kind": "agentTurn",
                "message": "Reopen the follow-up entry.",
                "toolsAllow": ["*"],
            },
            "delivery": {
                "mode": "announce",
                "channel": "telegram",
                "to": f"telegram:{OWNER}",
                "accountId": "default",
            },
            "scheduledToolPolicy": {"version": 1, "mode": "account"},
        }
    )

    r = box.run("--check")
    state, detail = table(r)["follow-up-reopen (rule)"]
    assert r.returncode == 0, r.stdout + r.stderr
    assert state == "note" and "rule cron_model_agents" in detail, r.stdout
    assert OWNER not in r.stdout

    assert box.run("apply").returncode == 0
    assert box.writes() == []
    assert "model" not in box.jobs()["follow-up-reopen"]["payload"]
