"""Kit's morning brief facts (skills/kit-cards/card.py brief) and the message shape check.

Intent: the owner's ask for fewer home-made cards and more of OpenClaw's own features
(LIS-585, part kit-brief-rich). The brief is one rich message; the script keeps only
what the model cannot do by words: the deadline filter and LIS-500's rule that an item
shows once, then only when it changed or is due within 2 days. The days below are the
facts of Kit's real briefs of Sat 26 and Sun 27 Dec 2026 (a payment due, a lapsed
overdue bill, a mail needing an action, a dated obligation in the next week).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
CARD = REPO / "skills/kit-cards/card.py"
sys.path.insert(0, str(REPO / "skills/kit-cards"))
import cardshape  # noqa: E402

DAY1, DAY2 = "2026-12-26", "2026-12-27"
MAIL = "m-18f3a0b1c2d3e4f5"
LEASE = {"id": MAIL, "text": "Landlord: sign the lease"}
DEADLINES = {
    "items": [
        {"id": "rent", "what": "Rent", "due": "2026-12-26", "source": "gmail"},
        {
            "id": "revolut-cc-2026-12",
            "what": "Revolut card payment",
            "due": "2026-12-31",
        },
        {
            "id": "paysera-tariff-change",
            "what": "Paysera tariff change",
            "due": "2027-01-12",
        },
        {"id": "old-bill", "what": "Old bill", "due": "2026-12-20"},
    ]
}


@pytest.fixture
def ws(tmp_path):
    (tmp_path / "state").mkdir()
    (tmp_path / "state/deadlines.json").write_text(json.dumps(DEADLINES))
    return tmp_path


def card(ws, *args):
    return subprocess.run(
        [sys.executable, str(CARD), *args],
        capture_output=True,
        text=True,
        env={**os.environ, "KIT_WORKSPACE": str(ws)},
    )


def brief(ws, today, mail=(LEASE,), mail_checked=True):
    res = card(
        ws,
        "brief",
        "--today",
        today,
        "--json",
        json.dumps({"mail": list(mail), "mail_checked": mail_checked}),
    )
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def texts(items):
    return [i["text"] for i in items]


def test_the_first_morning_lists_overdue_then_today_then_mail_and_the_next_week(ws):
    out = brief(ws, DAY1)
    assert out["date"] == "Sat 26 Dec"
    assert texts(out["do"]) == ["Old bill", "Rent", "Landlord: sign the lease"]
    assert [i.get("overdue") for i in out["do"][:2]] == [True, False]
    assert [(n["text"], n["when"]) for n in out["next"]] == [
        ("Revolut card payment", "Thu 31 Dec")
    ]
    assert out["held"] == [] and out["decisions"] == 0 and "presentation" not in out


def test_the_next_morning_holds_back_what_it_showed_unchanged_and_not_due_soon(ws):
    brief(ws, DAY1)
    out = brief(ws, DAY2)
    # The overdue bill and rent stay: a due or overdue item always shows.
    assert texts(out["do"]) == ["Old bill", "Rent"]
    assert out["next"] == []
    assert out["held"] == [
        {"text": "Landlord: sign the lease", "due": None, "since": "Sat 26 Dec"},
        {"text": "Revolut card payment", "due": "2026-12-31", "since": "Sat 26 Dec"},
    ]


def test_an_item_shows_again_when_its_due_date_moved(ws):
    brief(ws, DAY1)
    moved = json.loads((ws / "state/deadlines.json").read_text())
    moved["items"][1]["due"] = "2026-12-30"
    (ws / "state/deadlines.json").write_text(json.dumps(moved))
    assert texts(brief(ws, DAY2)["next"]) == ["Revolut card payment"]


def test_a_deadline_inside_two_days_shows_again(ws):
    brief(ws, DAY1)
    assert texts(brief(ws, "2026-12-29")["next"]) == ["Revolut card payment"]


def test_do_keeps_the_best_three_and_the_rest_stay_new_for_the_next_brief(ws):
    mail = [{"id": f"m-{n}", "text": f"Mail {n}"} for n in range(3)]
    first = brief(ws, DAY1, mail=mail)
    assert texts(first["do"]) == ["Old bill", "Rent", "Mail 0"]
    assert "Mail 1" in texts(brief(ws, DAY2, mail=mail)["do"])


def test_a_gmail_failure_takes_one_of_the_three_do_lines(ws):
    failed = brief(ws, DAY1, mail=[LEASE], mail_checked=False)
    assert texts(failed["do"]) == ["Old bill", "Rent"]


def test_a_gmail_failure_does_not_count_as_a_mail_seen_done(ws):
    brief(ws, DAY1)
    brief(ws, DAY2, mail=[], mail_checked=False)
    # The mail was not read on the failed day, so the record still holds it as shown.
    assert LEASE["text"] in [h["text"] for h in brief(ws, "2026-12-28")["held"]]


def test_a_mail_a_later_brief_no_longer_carries_leaves_the_record(ws):
    brief(ws, DAY1)
    brief(ws, DAY2, mail=[])
    assert LEASE["text"] in texts(brief(ws, "2026-12-28")["do"])


def test_a_ticked_or_snoozed_item_is_left_out_and_old_ticks_are_dropped(ws):
    # The owner's "done <item>" and "snooze <item>" are Kit's own edits of this file.
    (ws / "state/brief-ticked.json").write_text(
        json.dumps(
            {
                "ticked": {"rent@2026-12-26": "2026-12-26", "ancient@x": "2026-01-01"},
                "snoozed": {
                    "old-bill@2026-12-20": "2026-12-27",
                    f"{MAIL}": "2026-12-20",
                },
            }
        )
    )
    out = brief(ws, DAY1)
    assert texts(out["do"]) == ["Landlord: sign the lease"]
    kept = json.loads((ws / "state/brief-ticked.json").read_text())
    assert kept == {
        "ticked": {"rent@2026-12-26": "2026-12-26"},
        "snoozed": {"old-bill@2026-12-20": "2026-12-27"},
    }


def test_a_ticked_mail_does_not_come_back_the_next_morning(ws):
    (ws / "state/brief-ticked.json").write_text(
        json.dumps({"ticked": {MAIL: DAY1}, "snoozed": {}})
    )
    assert LEASE["text"] not in texts(brief(ws, DAY2)["do"])


def test_the_brief_leaves_the_items_it_printed_for_the_owners_done_and_snooze(ws):
    out = brief(ws, DAY1)
    saved = json.loads((ws / "state/brief-do.json").read_text())
    assert saved == {"date": DAY1, "items": out["do"]}
    assert saved["items"][2]["id"] == MAIL


def test_open_decisions_come_with_the_one_decisions_button(ws):
    (ws / "needs-you").mkdir()
    (ws / "needs-you/open.json").write_text(
        json.dumps(
            [
                {
                    "id": "renew-gym-membership",
                    "ask": "Renew the gym membership for 2027?",
                    "options": ["Renew", "Let it lapse"],
                    "opened": "2026-12-24",
                },
                {
                    "id": "vault-pr-go",
                    "ask": "Go on the lease-reminders issue?",
                    "options": ["Go", "Wait"],
                    "opened": "2026-12-25",
                },
            ]
        )
    )
    out = brief(ws, DAY1)
    assert out["decisions"] == 2
    assert out["presentation"] == {
        "blocks": [
            {
                "type": "buttons",
                "buttons": [
                    {
                        "label": "Decisions (2)",
                        "action": {"type": "callback", "value": "ny:open"},
                    }
                ],
            }
        ]
    }


def test_the_brief_no_longer_answers_the_retired_card_commands(ws):
    for cmd in (["build", "brief", "--json", "{}"], ["tap", "brief:done:rent"]):
        assert card(ws, *cmd).returncode != 0


def test_a_failed_source_becomes_the_arguments_of_one_intake_filing(ws):
    res = card(ws, "intake", "gym plan", "gym.py exited 1")
    assert json.loads(res.stdout) == {
        "project": "fleet",
        "title": "Today brief: gym plan failed",
        "body": "Today brief run, gym plan: gym.py exited 1",
        "fingerprint": "kit-today-brief-gym-plan",
    }


def test_the_shape_check_flags_long_messages_and_working_notes():
    digest = "Let me check the ledger first.\n" + "\n".join(
        f"line {i}" for i in range(11)
    )
    assert cardshape.message_faults(digest) == [
        "12 lines, at most 10",
        "opens with working notes",
    ]
    assert cardshape.message_faults("Sat 26 Dec · rest day\nDo\n• Rent") == []
    assert cardshape.message_faults("I'll file it as ev-1a2b3c4d5e6f.") == []
    assert cardshape.card_faults("Do\n• mail not checked") == []
    presentation = {
        "blocks": [
            {
                "type": "buttons",
                "buttons": [
                    {
                        "label": "a",
                        "action": {"type": "callback", "value": "ny:" + "x" * 60},
                    }
                ]
                * 4,
            }
        ]
    }
    assert len(cardshape.presentation_faults(presentation)) == 5


# Intent: the brief's draft is one Markdown message whose Day plan, Workout and Held back
# fold in <details> (LIS-585, part kit-brief-rich), so only the head, Do, Next 7 days,
# Calendar and Watch lines count toward the 10 visible lines.
RICH_BRIEF = "\n".join(
    [
        "**Sun 27 Dec · rest day**",
        "Floor: one small commit that still counts.",
        "**Do**",
        "1. Old bill (overdue)",
        "2. Rent (overdue)",
        "**Next 7 days**",
        "- Thu 31 · Revolut card payment",
        "**Calendar:** 10:00 Dentist",
        "<details><summary>Held back</summary>",
        "",
        "- Landlord: sign the lease (first shown Sat 26 Dec)",
        "",
        "</details>",
    ]
)


def test_check_counts_the_brief_draft_by_its_visible_lines_only(ws):
    assert card(ws, "check", "--text", RICH_BRIEF).stdout == ""
    over = RICH_BRIEF + "\n" + "\n".join(f"Line {i}" for i in range(2))
    r = card(ws, "check", "--text", over)
    assert r.returncode == 1 and r.stdout.strip() == "11 lines, at most 10"
