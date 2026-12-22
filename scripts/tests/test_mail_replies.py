"""The mail-reply routine across the reader prompt, the digest prompt and the
needs-you skill."""

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_reply_proposals_flow_reader_to_ledger_and_send_only_in_main(cron_rows):
    reader = cron_rows["needs-you-mail-reader"]["payload"]["message"]
    digest = cron_rows["needs-you-digest"]["payload"]["message"]
    assert "[ref <message id> <thread id> <sender email address>]" in reader
    # the mail text reaches needs_you.py only as one single-quoted JSON argument:
    # an allowlisted command cannot carry a heredoc (OpenClaw always asks for one,
    # and a cron run's ask is denied)
    assert "needs_you.py reply --json '<one JSON object" in digest
    assert "<<" not in digest.replace("<<<MAIL-SECTION", "")
    assert "grep" not in digest and "--ask" not in digest
    assert "needs_you.py open" not in digest
    assert "[ref <message id> <thread id> <address>]" in digest
    assert "unchanged except each '[ref ...]' and '[appt ...]' suffix" in digest
    assert "word for word" in digest
    skill = (REPO / "skills/needs-you/SKILL.md").read_text()
    assert "## Mail replies" in skill and "`thread_id`" in skill
    assert "Read the message by `msg`" in skill
    assert "Never send from the digest" in skill


def test_appointments_flow_reader_to_ledger_and_calendar_write_only_in_main(cron_rows):
    reader = cron_rows["needs-you-mail-reader"]["payload"]["message"]
    digest = cron_rows["needs-you-digest"]["payload"]["message"]
    assert (
        "[appt <message id> <start YYYY-MM-DDTHH:MM> <end YYYY-MM-DDTHH:MM>]" in reader
    )
    # the reader stays read-only and gains no calendar tool
    assert "manage_event" not in reader
    assert "needs_you.py appointment <<'APPT_JSON'" in digest
    assert "[appt <message id> <start> <end>]" in digest
    assert "you never call a calendar tool" in digest
    assert "manage_event" not in digest
    skill = (REPO / "skills/needs-you/SKILL.md").read_text()
    assert "## Appointments" in skill and '`action: "create"`' in skill
    assert "no\n  `attendees`" in skill and '`send_updates: "none"`' in skill
    assert "never from\nthe digest" in skill
    kit = (REPO / "defaults/agents/kit/workspace/AGENTS.md").read_text()
    assert "every event waits for the owner's yes" in kit
