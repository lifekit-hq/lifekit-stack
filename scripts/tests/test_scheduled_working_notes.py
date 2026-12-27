"""Working notes in scheduled runs (docs/runbook.md, "Working notes in scheduled
runs"): the intake-door plugin's message_sending hook drops the lines a cron
run's message opens with that narrate the run.

Intent: the owner's "This sucks" to Kit's evening journal of 27 Dec, which
opened with "The draft passed the check with no faults, so I'm sending it as the
final reply."; the fix is for every agent's scheduled runs, not that one line.
The lines are the real December openers of fixtures/scheduled-working-notes.json,
replayed through the plugin as the gateway calls it.
"""

# ruff: noqa: F401, F811 - the shared fixture is imported, then named as an argument
from __future__ import annotations

import json

from test_intake_door import CHAT, REPO, needs_node, relay, step

NOTES = json.loads(
    (REPO / "scripts/tests/fixtures/scheduled-working-notes.json").read_text()
)
JOURNAL = NOTES["evening_journal"]
# A finance run's session key of the same shape; the rule is every agent's.
LEDGER = "agent:finance:cron:2a583393-1111-4222-8333-944455556666:run:7752b2ba-2222-4333-8444-955566667777"


def sent(relay, *messages):
    got = step(
        relay,
        "replay",
        agent="kit",
        session=JOURNAL["session_key"],
        calls=[],
        messages=[{"session": s, "content": c} for s, c in messages],
    )
    return got["sent"]


@needs_node
def test_the_27_dec_evening_journal_goes_out_without_its_working_line(relay):
    (out,) = sent(relay, (JOURNAL["session_key"], JOURNAL["delivered"]))
    assert out == {
        "content": "\n".join(
            [
                "**Evening journal · Sun 27 Dec**",
                "Journal: what happened today, and how did it feel? One sentence each.",
                "Floors hit today: interview, learning, body, fleet?",
                'Reply "j: ..." and "floors: i l b f" with the lanes you hit'
                " - I’ll keep both in today’s note.",
            ]
        )
    }
    # Nothing is filed: a working note is the run's wording, not a fault.
    assert relay.events() == []


@needs_node
def test_each_december_working_note_is_dropped_before_its_answer(relay):
    answer = "**Evening journal · Sun 27 Dec**\nFloors: fleet y"
    notes = [n["line"] for n in NOTES["working_notes"]]
    out = sent(relay, *[(LEDGER, f"{line}\n\n{answer}") for line in notes])
    assert out == [{"content": answer}] * len(notes)


@needs_node
def test_two_working_lines_in_a_row_both_go(relay):
    first, second = (n["line"] for n in NOTES["working_notes"][:2])
    (out,) = sent(relay, (LEDGER, f"{first}\n{second}\n\nToday, Tue 22 Dec"))
    assert out == {"content": "Today, Tue 22 Dec"}


@needs_node
def test_a_message_that_opens_with_its_answer_goes_out_as_written(relay):
    lines = [a["line"] for a in NOTES["answers"]]
    out = sent(relay, *[(LEDGER, f"{line}\nSecond line.") for line in lines])
    assert out == [None] * len(lines)


@needs_node
def test_a_working_line_inside_the_answer_stays(relay):
    note = NOTES["working_notes"][0]["line"]
    (out,) = sent(relay, (LEDGER, f"Today, Tue 22 Dec\n{note}"))
    assert out is None


@needs_node
def test_a_message_of_working_notes_alone_still_goes_out(relay):
    note = NOTES["working_notes"][2]["line"]
    (out,) = sent(relay, (LEDGER, note))
    assert out is None


@needs_node
def test_the_owners_own_chat_keeps_its_words(relay):
    (out,) = sent(relay, (CHAT, JOURNAL["delivered"]))
    assert out is None
