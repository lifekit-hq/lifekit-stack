"""Kit's Telegram cards (skills/kit-cards/card.py, cardshape.py).

Intent: the owner's ask that Kit's 08:30 brief arrive "short and sharp, bullets"
as one card with buttons (LIS-473, part morning-card): at most 10 lines in a fixed
order, empty parts left out, no fault lines, at most 3 buttons a row with callback
values of at most 62 bytes, and a tap redraws the same card. The day below is the
shape of Kit's real brief of Dec 26 (a Saturday: no gym split, a payment due, a
mail needing an action, a dated obligation in the next week).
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

TODAY = "2026-12-26"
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
BRIEF = {
    "date": "Sat 26 Dec",
    "gym": None,
    "floor": "Floor: 20 minutes on the book",
    "calendar": [{"time": "10:00", "what": "Dentist"}],
    "do": [
        {"id": "rent", "text": "Rent due today"},
        {"id": "m-18f3a0b1", "text": "Landlord: sign the lease"},
    ],
    "next": [{"text": "Revolut card payment", "due": "2026-12-31"}],
    "watch": [],
    "plan": ["09:00 deep work", "13:00 call"],
    "gym_lines": ["Squat 5x5"],
    "mail_checked": True,
    "prs": 30,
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


def build(ws, brief=BRIEF):
    res = card(ws, "build", "brief", "--today", TODAY, "--json", json.dumps(brief))
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def buttons(out):
    return [
        [(b["label"], b["action"]["value"]) for b in blk["buttons"]]
        for blk in out["presentation"]["blocks"]
    ]


def test_the_brief_card_keeps_the_order_the_caps_and_the_row_limits(ws):
    out = build(ws)
    assert out["content"].splitlines() == [
        "Sat 26 Dec · rest day",
        "Floor: 20 minutes on the book",
        "Calendar",
        "• 10:00 Dentist",
        "Do",
        "• Rent due today",
        "• Landlord: sign the lease",
        "Next 7 days",
        "• Revolut card payment (Thu 31 Dec)",
    ]
    assert buttons(out) == [
        [("Done: Rent due today", "brief:done:rent"), ("Snooze", "brief:snooze:rent")],
        [
            ("Done: Landlord: sign…", "brief:done:m-18f3a0b1"),
            ("Snooze", "brief:snooze:m-18f3a0b1"),
        ],
        [("Workout", "brief:gym"), ("Plan", "brief:plan")],
    ]


def test_a_busy_day_squeezes_to_ten_lines_and_never_over(ws):
    busy = {
        **BRIEF,
        "gym": "Push A",
        "calendar": [{"time": f"{9 + i}:00", "what": f"Meeting {i}"} for i in range(3)],
        "do": [{"id": f"d{i}", "text": f"Item {i}"} for i in range(5)],
        "next": [{"text": f"Later {i}", "due": "2026-12-30"} for i in range(5)],
        "watch": ["Acme: price drop"],
        "mail_checked": False,
    }
    lines = build(ws, busy)["content"].splitlines()
    assert len(lines) <= 10
    assert lines[0] == "Sat 26 Dec · Push A" and "• mail not checked" in lines
    assert (
        sum(1 for ln in lines if ln.startswith("• Item")) == 2
    )  # 3 do cap, mail line takes one
    assert lines[-2:] == ["Watch", "• Acme: price drop"]


def test_empty_parts_and_fault_lines_never_reach_the_card(ws):
    quiet = {
        **BRIEF,
        "calendar": [],
        "next": [],
        "do": [{"id": "x", "text": "Pay rent"}],
    }
    assert build(ws, quiet)["content"].splitlines() == [
        "Sat 26 Dec · rest day",
        "Floor: 20 minutes on the book",
        "Do",
        "• Pay rent",
    ]
    bad = {**BRIEF, "do": [{"id": "x", "text": "Watch list unavailable: exec denied"}]}
    res = card(ws, "build", "brief", "--today", TODAY, "--json", json.dumps(bad))
    assert res.returncode == 2 and "fault line" in res.stderr


def test_the_owners_picks_default_to_buttons_and_no_pr_count(ws):
    assert json.loads(card(ws, "settings").stdout) == {
        "plan_blocks": "button",
        "pr_count": "off",
    }
    assert "PRs" not in build(ws)["content"]


def test_a_long_or_odd_id_still_gives_a_callback_within_62_bytes(ws):
    odd = {
        **BRIEF,
        "do": [
            {
                "id": "Revolut: card payment due 2026-12-31 (min EUR 0, remaining 2555)",
                "text": "Pay",
            }
        ],
    }
    for row in buttons(build(ws, odd))[:1]:
        for _, value in row:
            assert len(value.encode()) <= 62 and value.startswith("brief:")


def test_done_removes_the_item_for_good_and_the_card_redraws_with_the_next(ws):
    more = {
        **BRIEF,
        "do": BRIEF["do"]
        + [
            {"id": "m-second", "text": "Bank: confirm"},
            {"id": "m-third", "text": "Doc: reply"},
        ],
    }
    build(ws, more)
    card(ws, "sent", "422", "9001")
    res = card(ws, "tap", "callback_data: brief:done:rent", "--today", TODAY)
    out = json.loads(res.stdout)
    assert (out["chatId"], out["messageId"], out["action"]) == ("422", "9001", "edit")
    assert out["answer"] == "Done: Rent due today"
    assert "Rent" not in out["message"] and "• Doc: reply" in out["message"]
    assert [
        i["id"] for i in json.loads((ws / "state/deadlines.json").read_text())["items"]
    ] == ["revolut-cc-2026-12", "paysera-tariff-change", "old-bill"]
    # a later run of the brief never shows it again
    tomorrow = json.loads(card(ws, "deadlines", "--today", TODAY).stdout)
    assert "rent" not in [d["id"] for d in tomorrow["do"]]
    assert "rent" not in build(ws)["content"].lower().split("do")[1]


def test_snooze_hides_until_tomorrow_then_returns(ws):
    build(ws)
    card(ws, "sent", "422", "9001")
    card(ws, "tap", "brief:snooze:rent", "--today", TODAY)

    def ids(day):
        got = json.loads(card(ws, "deadlines", "--today", day).stdout)["do"]
        return [d["id"] for d in got]

    assert "rent" not in ids(TODAY)
    # tomorrow it is overdue and shown again
    assert "rent" in ids("2026-12-27")


def test_gym_and_plan_taps_redraw_a_detail_view_and_back_returns(ws):
    build(ws)
    card(ws, "sent", "422", "9001")
    gym = json.loads(card(ws, "tap", "brief:gym", "--today", TODAY).stdout)
    assert gym["message"].splitlines() == [
        "Sat 26 Dec · rest day",
        "Workout",
        "• Squat 5x5",
    ]
    assert (
        gym["presentation"]["blocks"][0]["buttons"][0]["action"]["value"]
        == "brief:back"
    )
    plan = json.loads(card(ws, "tap", "brief:plan", "--today", TODAY).stdout)
    assert plan["message"].splitlines()[1:] == [
        "Plan",
        "• 09:00 deep work",
        "• 13:00 call",
    ]
    back = json.loads(card(ws, "tap", "brief:back", "--today", TODAY).stdout)
    assert back["message"] == build(ws)["content"] or back["message"].startswith(
        "Sat 26 Dec · rest day\nFloor"
    )


def test_a_tap_on_yesterdays_card_or_an_unsent_card_changes_nothing(ws):
    build(ws)
    unsent = card(ws, "tap", "brief:done:rent", "--today", TODAY)
    assert unsent.returncode == 1 and "no sent card" in unsent.stderr
    card(ws, "sent", "422", "9001")
    old = json.loads(card(ws, "tap", "brief:done:rent", "--today", "2026-12-27").stdout)
    assert old == {"stale": True, "answer": "That card is from an earlier day."}
    assert len(json.loads((ws / "state/deadlines.json").read_text())["items"]) == 4


def test_the_shape_check_flags_long_messages_and_working_notes():
    digest = "Let me check the ledger first.\n" + "\n".join(
        f"line {i}" for i in range(11)
    )
    assert cardshape.message_faults(digest) == [
        "12 lines, at most 10",
        "opens with working notes",
    ]
    assert cardshape.message_faults("Sat 26 Dec · rest day\nDo\n• Rent") == []
    assert cardshape.card_faults("Do\n• mail not checked") == []
    presentation = {
        "blocks": [
            {
                "type": "buttons",
                "buttons": [
                    {
                        "label": "a",
                        "action": {"type": "callback", "value": "brief:" + "x" * 60},
                    }
                ]
                * 4,
            }
        ]
    }
    assert len(cardshape.presentation_faults(presentation)) == 5
