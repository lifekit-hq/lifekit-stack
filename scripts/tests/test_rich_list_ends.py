"""List ends in rich Telegram messages (docs/runbook.md, "List ends in rich
messages"): the intake-door plugin's message_sending hook puts a blank line
before a line written flush left right after a list item, on every message a
Telegram account with rich messages on sends.

Intent: the owner's report that the 28 Dec morning brief and AI brief looked
broken in Telegram: the Next 7 days heading and the Day plan section's tags
reached the chat inside the last Do item, as text. OpenClaw reads such a line as more of
the item (CommonMark's lazy continuation line). The brief is the shape of
fixtures/kit-morning-brief-2026-12-28.json, replayed through the plugin as the
gateway calls it.
"""

# ruff: noqa: F401, F811 - the shared fixture is imported, then named as an argument
from __future__ import annotations

import json
import sys

from test_intake_door import CHAT, PATCH, REPO, needs_node, relay, step

sys.path.insert(0, str(REPO / "skills/kit-cards"))
import cardshape  # noqa: E402

BRIEF = json.loads(
    (REPO / "scripts/tests/fixtures/kit-morning-brief-2026-12-28.json").read_text()
)
LINES = BRIEF["message"]
MESSAGE = "\n".join(LINES)
LIVE = {"channels": {"telegram": PATCH["channels"]["telegram"]}}
KIT_ACCOUNT = "default"


def sent(relay, *messages, config=LIVE, account=KIT_ACCOUNT, channel="telegram"):
    got = step(
        relay,
        "replay",
        agent="kit",
        session=BRIEF["session_key"],
        calls=[],
        config=config,
        messages=[
            {"session": s, "content": c, "account": account, "channel": channel}
            for s, c in messages
        ],
    )
    return got["sent"]


@needs_node
def test_the_morning_brief_ends_its_do_list_before_next_7_days(relay):
    (out,) = sent(relay, (BRIEF["session_key"], MESSAGE))
    assert out == {"content": "\n".join(LINES[:4] + [""] + LINES[4:])}
    # The blank line is no visible line, so the brief keeps its count.
    assert cardshape.text_lines(out["content"]) == cardshape.text_lines(MESSAGE)


@needs_node
def test_a_brief_past_the_cap_is_folded_and_still_ends_its_do_list(relay):
    # Two more Do items take it to 11 visible lines; the fold keeps nine.
    longer = LINES[:4] + [
        "2. Reply to the landlord about the lease renewal",
        "3. Book the dentist check-up",
    ]
    longer += LINES[4:]
    (out,) = sent(relay, (BRIEF["session_key"], "\n".join(longer)))
    assert out == {
        "content": "\n".join(
            longer[:6]
            + [""]
            + longer[6:9]
            + [
                "",
                "<details><summary>More</summary>",
                "",
                "Day plan",
                "- 09:30 Brief",
                "- 10:00 Interview practice",
                "- 13:00 Lunch",
                "- 15:00 Gym",
                "Workout",
                "- Bench press 4x6",
                "- Seated row 3x10",
                "",
                "</details>",
            ]
        )
    }


@needs_node
def test_a_section_written_right_after_a_list_starts_its_own_block(relay):
    # A brief with no Next 7 days or Calendar line: its Day plan opener follows
    # the last Do item, and its closer the section's own last item.
    message = "\n".join(
        [
            "**Tue 29 Dec · rest day**",
            "**Do**",
            "1. Pay the card bill (overdue)",
            "<details><summary>Held back</summary>",
            "- Renew the passport (Fri 15 Jan), first shown 21 Dec",
            "</details>",
        ]
    )
    (out,) = sent(relay, (CHAT, message))
    assert out == {
        "content": "\n".join(
            [
                "**Tue 29 Dec · rest day**",
                "**Do**",
                "1. Pay the card bill (overdue)",
                "",
                "<details><summary>Held back</summary>",
                "- Renew the passport (Fri 15 Jan), first shown 21 Dec",
                "",
                "</details>",
            ]
        )
    }


@needs_node
def test_the_ai_brief_goes_out_as_written(relay):
    # Its shape (scripts/cron/messages/ai-brief.md, rich messages on): inside a
    # section OpenClaw draws a list as plain lines, so a link under its item
    # keeps its line with no blank line added.
    message = "\n".join(
        [
            "AI brief, Mon 28 Dec",
            "",
            "<details><summary>New from the labs (2)</summary>",
            "",
            "- A lab model that reads whole repositories, worth a canary run",
            "https://example.com/labs/model",
            "  Proposal: run the agent canary on it once",
            "- A hosted memory tool with an export, worth comparing with the vault",
            "https://example.com/labs/memory",
            "",
            "</details>",
            "",
            "<details><summary>Tools we run (1)</summary>",
            "",
            "- The CLI gains session hooks the guard could use",
            "https://example.com/tools/hooks",
            "",
            "</details>",
        ]
    )
    assert sent(relay, (BRIEF["session_key"], message)) == [None]


@needs_node
def test_a_list_in_a_code_block_is_left_alone(relay):
    reply = "\n".join(["The row runs:", "```", "- 09:30 brief", "send", "```"])
    assert sent(relay, (CHAT, reply)) == [None]


@needs_node
def test_every_agent_on_a_rich_account_and_no_other_account_gets_list_ends(relay):
    # Every job's failure alert goes out through Kit's account
    # (scripts/cron/manifest.yaml, failure_alert), the reader's doc-door too.
    reader = "agent:reader:cron:4a0e3c25-5555-4666-8777-a88899990000:run:9d7f2b16-6666-4777-8888-b99900001111"
    (out,) = sent(relay, (reader, MESSAGE))
    assert out == {"content": "\n".join(LINES[:4] + [""] + LINES[4:])}
    # With rich messages off, OpenClaw sends Telegram HTML, which keeps each
    # line where it is written.
    off = {"channels": {"telegram": {"accounts": {"default": {"richMessages": False}}}}}
    plain = sent(relay, (CHAT, MESSAGE), config=off)
    ledger = "agent:finance:telegram:direct:123456789"
    own_account = sent(relay, (ledger, MESSAGE), account="finance")
    other_channel = sent(relay, (CHAT, MESSAGE), channel="webchat")
    assert plain == [None] and own_account == [None] and other_channel == [None]
