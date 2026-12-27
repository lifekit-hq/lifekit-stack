"""The mail-reply routine across the reader prompt, the digest prompt and the
needs-you skill."""

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_reply_proposals_flow_reader_to_ledger_and_send_only_in_main(cron_rows):
    reader = cron_rows["needs-you-mail-reader"]["payload"]["message"]
    digest = cron_rows["needs-you-digest"]["payload"]["message"]
    assert "[ref <message id> <thread id> <sender email address>]" in reader
    # the model writes objects for the workflow's input step and runs no ledger
    # command: the mail text reaches needs_you.py only on its standard input,
    # from the workflow file
    assert "needs_you.py" not in digest
    assert "needs-you-digest.lobster" in digest and "responseJson" in digest
    assert "<<" not in digest.replace("<<<MAIL-SECTION", "")
    assert "grep" not in digest and "--ask" not in digest
    assert "[ref <message id> <thread id> <address>]" in digest
    assert "leave out each '[ref ...]', '[appt ...]' and '[quiet ...]' suffix" in digest
    skill = (REPO / "skills/needs-you/SKILL.md").read_text()
    # the digest lists only the sender and subject; the proposed words reach the
    # owner whole, before the Decide turn's question
    assert "the proposed words word for word" in " ".join(skill.split())
    assert "## Mail replies" in skill and "`thread_id`" in skill
    assert "Read the message by `msg`" in skill
    assert "Never send from the digest" in skill


def test_appointments_flow_reader_to_ledger_and_calendar_write_only_in_main(cron_rows):
    reader = cron_rows["needs-you-mail-reader"]["payload"]["message"]
    digest = cron_rows["needs-you-digest"]["payload"]["message"]
    assert (
        "[appt <message id> <start YYYY-MM-DDTHH:MM> <end YYYY-MM-DDTHH:MM>]" in reader
    )
    # neither run can write the calendar: the reader has its two Gmail reads,
    # the digest no Workspace tool at all
    assert cron_rows["needs-you-mail-reader"]["payload"]["toolsAllow"] == [
        "google-workspace__search_gmail_messages",
        "google-workspace__get_gmail_messages_content_batch",
    ]
    assert not any(
        t.startswith("google-workspace")
        for t in cron_rows["needs-you-digest"]["payload"]["toolsAllow"]
    )
    assert "appointments:" in digest and "message_id, title" in digest
    assert "[appt <message id> <start> <end>]" in digest
    assert "you never call a calendar tool" in digest
    skill = " ".join((REPO / "skills/needs-you/SKILL.md").read_text().split())
    assert "## Appointments" in skill and '`action: "create"`' in skill
    assert "no `attendees`" in skill and '`send_updates: "none"`' in skill
    assert "never from the digest" in skill
    # the gate refuses a create with no Add answer to an ask naming title and time
    assert "first one `ask_user` with options `Add` and `Skip`" in skill
    kit = (REPO / "defaults/agents/kit/workspace/AGENTS.md").read_text()
    assert (
        "an event waits for the owner's yes (their ask; for mail, its digest entry)"
        in kit
    )
    assert "Never update, delete or RSVP: the owner does those in Calendar." in kit
    assert "deleting an event" not in kit and "an event change with guests" not in kit
    # no other line exempts scheduling from the owner's yes
    assert "Scheduling and agreed work are done" not in kit
    assert "own calendar (an event or reminder for them alone) is reversible" not in kit


# The owner's ruling (LIS-496, mail-sense): no reply entry to an automated
# sender, and their own sign-ins are never a question.
def test_reader_ranks_by_sender_and_only_reply_lines_carry_a_ref(cron_rows):
    reader = cron_rows["needs-you-mail-reader"]["payload"]["message"]
    for tier in (
        "a person writing to the owner",
        "an organisation the owner deals with",
        "an automated notice",
        "bulk",
    ):
        assert tier in reader
    assert (
        reader.index("a person writing")
        < reader.index("an automated notice")
        < reader.index("(4) bulk")
    )
    for kind in ("'reply'", "'act at <where>'", "'decide'"):
        assert kind in reader
    assert "only a reply line ends with the suffix ' [ref " in reader
    assert "contains noreply" in reader and "mailer-daemon" in reader
    assert "no who-matters list" not in reader


def test_security_notices_become_one_fyi_line_or_a_check_yourself_line(cron_rows):
    reader = cron_rows["needs-you-mail-reader"]["payload"]["message"]
    digest = cron_rows["needs-you-digest"]["payload"]["message"]
    assert "'Security: <service> — <what happened" in reader
    assert "withdrawal address" in reader and "2FA" in reader
    assert "'FYI: <k> security notices about your accounts" in digest
    assert "'Check <service> yourself — <what and where>'" in digest
    assert "no option and no reply line" in digest
    assert "marked sensitive is never routine" in digest
    # both lines reach the card as facts; the card script prints them, once each
    assert "fyi (the 'FYI: ...' line of step (4))" in digest
    assert (
        "checks (each 'Check <service> yourself — ...' line of step (4), never an option)"
        in digest
    )
    # the owner's usual places are read from the vault, never written in the repo
    assert "Usual places:" in digest
    assert "memory_get" in cron_rows["needs-you-digest"]["payload"]["toolsAllow"]


# The owner's ask (LIS-496, follow-ups): nudge threads they started that went
# quiet for 7 days, at most 3, through the same reply entry and mail gate.
def test_reader_lists_quiet_sent_threads_with_two_read_tools_only(cron_rows):
    reader = cron_rows["needs-you-mail-reader"]["payload"]["message"]
    assert "'in:sent older_than:7d newer_than:30d'" in reader
    assert "'in:sent newer_than:7d'" in reader
    assert "archived mail included" in reader
    assert "every address the message went to" in reader
    assert "the newest candidate of its thread" in reader
    assert "7 or more days old" in reader and "at most 3 quiet threads" in reader
    assert "[quiet <sent message id> <thread id> <recipient email address>]" in reader
    assert "'Answered: <thread id>" in reader
    # an automated or own address is never nudged
    assert "never to an automated address" in reader
    assert cron_rows["needs-you-mail-reader"]["payload"]["toolsAllow"] == [
        "google-workspace__search_gmail_messages",
        "google-workspace__get_gmail_messages_content_batch",
    ]


def test_digest_opens_a_reply_entry_per_quiet_line_and_closes_answered_ones(cron_rows):
    digest = cron_rows["needs-you-digest"]["payload"]["message"]
    assert "'[quiet <sent message id> <thread id> <address>]'" in digest
    assert "followup true and proposed" in digest
    assert (
        "answered: when the mail section has an 'Answered: <thread id>, ...' line"
        in digest
    )
    assert (
        "closes each open follow-up of those threads as answered, before it opens"
        in digest
    )
    assert "never invents a fact, a date or a commitment" in digest
    assert "'[quiet ...]' suffix" in digest
    assert "gmail_" not in digest.lower()


# LIS-473 part digest-card review: a mail that became a decision shows once.
def test_the_digest_mail_fact_leaves_out_lines_that_are_decisions_already(cron_rows):
    digest = cron_rows["needs-you-digest"]["payload"]["message"]
    assert (
        "a line ending in a '[ref ...]', '[appt ...]' or '[quiet ...]' suffix is left out"
        in digest
    )
    assert "each 'Security:', 'Quiet:' and 'Answered:' line" in digest
    # the reader's own failure line is a failed source for the crew, not a card line
    assert "a single line starting 'mail unavailable:'" in digest


# LIS-473 part digest-card review: the reader at 08:15 and 16:15 leaves the digest
# room for the cron stagger and a wait in Kit's main session.
def test_the_digest_reads_a_mail_run_up_to_90_minutes_old(cron_rows):
    digest = cron_rows["needs-you-digest"]["payload"]["message"]
    assert "its runAtMs is 90 minutes or more before now" in digest
    assert "60 minutes" not in digest
