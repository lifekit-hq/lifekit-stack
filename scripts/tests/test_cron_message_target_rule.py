"""The message target rule of scripts/cron/reconcile.py (message_target): a live
cron prompt that asks the message tool for a send or an edit naming no target
is drift.

The bug it guards: on Dec 27, 2026, Kit's 08:30 brief and 09:00 needs-you digest
each failed their first message call with "Explicit message target required for
this run", since their prompts said to send with no `to` and to edit by chatId
alone. Only the model's retry with a target delivered them. The same words stood
in four more card prompts."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from test_cron_reconcile import REPO, Box, table

sys.path.insert(0, str(REPO / "scripts/cron"))
import prompt_rules  # noqa: E402

CARD = "/home/node/.openclaw/agents/kit/workspace/skills/kit-cards/card.py"
# Step 5 of the brief's CARD block, as the 08:30 run of Dec 27 read it.
BRIEF_SEND = (
    "5. Send it with the message tool: action send, channel telegram, no `to` (the"
    " run's own target), content = the printed content, presentation = the printed"
    " presentation as it is. The message tool's own send is the delivery, so no"
    f" announce follows. Then run 'python3 {CARD} sent <chatId> <messageId>' with"
    " the ids the send returned, so a tap redraws this card, and end your reply"
    " with exactly NO_REPLY."
)
# The digest's step (5) branches, as the 09:00 run of Dec 27 read them.
DIGEST_CALLS = (
    "with '\"joined\": true' (before noon the decisions join the morning brief's"
    " message, which the script has already worked out) call the message tool with"
    " action edit, channel telegram, chatId, messageId, content and presentation as"
    " printed (the whole presentation goes with an edit); otherwise call the message"
    " tool with action send, channel telegram, no to, content and presentation as"
    f" printed, then run 'python3 {CARD} sent <chatId> <messageId> --card digest'"
    " with the ids the send returned, so a tap redraws this card."
)


def check(tmp_path: Path, message: str):
    """The deploy's cron check over one live Kit row."""
    box = Box(tmp_path, manifest="rules: {message_target: true}\njobs: []\n")
    box.add_raw(
        {
            "id": "x1",
            "name": "probe",
            "agentId": "kit",
            "payload": {"kind": "agentTurn", "message": message},
        }
    )
    return box.run("--check")


def test_the_brief_card_send_with_no_target_is_drift(tmp_path):
    r = check(tmp_path, f"Today brief.\n{BRIEF_SEND}\n")
    assert r.returncode == 1, r.stdout + r.stderr
    state, detail = table(r)["probe (rule)"]
    assert state == "drift"
    assert detail.startswith("line 2 has a message send with no target,"), detail
    assert "rule message_target" in detail


def test_the_digest_join_edit_by_chat_id_and_its_send_are_both_drift(tmp_path):
    r = check(tmp_path, f"{DIGEST_CALLS}\n")
    assert r.returncode == 1, r.stdout + r.stderr
    state, detail = table(r)["probe (rule)"]
    assert state == "drift"
    assert detail.startswith(
        "line 1 has a message edit; line 1 has a message send with no target,"
    ), detail


def declared_texts() -> dict[str, str]:
    # A retired-*.md file holds words a row's message_patch forbids, never words a run reads.
    return {
        str(p.relative_to(REPO)): p.read_text()
        for p in sorted((REPO / "scripts/cron/messages").rglob("*.md"))
        if not p.name.startswith("retired-")
    }


# The prompts that send or edit a card with the message tool.
CARD_PROMPTS = [
    "scripts/cron/messages/ai-brief.md",
    "scripts/cron/messages/evening-journal.md",
    "scripts/cron/messages/goal-weekly-checkin-card-block.md",
    "scripts/cron/messages/needs-you-digest.md",
    "scripts/cron/messages/sunday-review-card-block.md",
    "scripts/cron/messages/today-brief/card-block.md",
]


@pytest.mark.parametrize("label", CARD_PROMPTS)
def test_each_card_prompt_names_the_target_of_its_send_and_edit(tmp_path, label):
    text = declared_texts()[label]
    assert prompt_rules.CALL_ACTION.search(text), f"{label} asks for no message call"
    r = check(tmp_path, text)
    assert r.returncode == 0, r.stdout + r.stderr


def test_no_other_declared_prompt_asks_for_an_untargeted_message_call():
    found = {
        label: bad
        for label, text in declared_texts().items()
        if label not in CARD_PROMPTS
        and (bad := prompt_rules.untargeted_message_calls(text))
    }
    assert found == {}


def test_a_finding_prints_no_prompt_text(tmp_path):
    # The check table is printed into the public deploy log.
    line = (
        "Send the dentist reminder for Friday with the message tool: action send,"
        " channel telegram, no to."
    )
    r = check(tmp_path, f"Steps:\n{line}\n")
    assert r.returncode == 1
    assert "dentist" not in (r.stdout + r.stderr).lower()
