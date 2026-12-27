"""Kit's Telegram cards (skills/kit-cards/card.py, cardshape.py).

Intent: the owner's ask that Kit's 08:30 brief arrive "short and sharp, bullets"
as one card with buttons (LIS-473, part morning-card): at most 10 lines in a fixed
order, empty parts left out, no fault lines, at most 3 buttons a row with callback
values of at most 62 bytes, and a tap redraws the same card. The day below is the
shape of Kit's real brief of Dec 26 (a Saturday: no gym split, a payment due, a
mail needing an action, a dated obligation in the next week). The approved plan's
buttons: a tick per Do item, "Tomorrow" for today's or overdue ones, Workout on gym
days, Day plan; a ticked mail does not come back the next morning.
"""

from __future__ import annotations

import importlib.util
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
MAIL = "m-18f3a0b1c2d3e4f5"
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
        {"id": "rent", "text": "Rent due today", "due": "2026-12-26"},
        {"id": MAIL, "text": "Landlord: sign the lease"},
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


def build(ws, brief=BRIEF, today=TODAY):
    res = card(ws, "build", "brief", "--today", today, "--json", json.dumps(brief))
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def buttons(out):
    return [
        [(b["label"], b["action"]["value"]) for b in blk["buttons"]]
        for blk in out["presentation"]["blocks"]
    ]


def sent(ws):
    card(ws, "sent", "422", "9001")


def tap(ws, value, today=TODAY):
    res = card(ws, "tap", value, "--today", today)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_the_brief_card_keeps_the_order_the_caps_and_the_planned_buttons(ws):
    out = build(ws)
    assert out["content"].splitlines() == [
        "Sat 26 Dec · rest day",
        "Floor: 20 minutes on the book",
        "Calendar",
        "• 10:00 Dentist",
        "Do",
        "1. Rent due today",
        "2. Landlord: sign the lease",
        "Next 7 days",
        "• Revolut card payment (Thu 31 Dec)",
    ]
    assert buttons(out) == [
        [("✓ 1", "brief:done:rent"), ("✓ 2", f"brief:done:{MAIL}")],
        [("⏰ Tomorrow", "brief:snooze:rent")],
        [("🗓 Day plan", "brief:plan")],
    ]


def test_workout_shows_on_a_gym_day_only(ws):
    assert ("🏋 Workout", "brief:gym") not in buttons(build(ws))[-1]
    gym_day = build(ws, {**BRIEF, "gym": "Push A"})
    assert buttons(gym_day)[-1] == [
        ("🏋 Workout", "brief:gym"),
        ("🗓 Day plan", "brief:plan"),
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
    out = build(ws, busy)
    lines = out["content"].splitlines()
    assert len(lines) <= 10
    assert lines[0] == "Sat 26 Dec · Push A" and "• mail not checked" in lines
    assert (
        sum(1 for ln in lines if ln[:2] in ("1.", "2.", "3.")) == 2
    )  # mail line takes one of 3
    assert lines[-2:] == ["Watch", "• Acme: price drop"]
    assert buttons(out)[0] == [("✓ 1", "brief:done:d0"), ("✓ 2", "brief:done:d1")]


def test_three_do_items_pack_three_ticks_in_one_row(ws):
    three = {**BRIEF, "do": [{"id": f"m-{i}", "text": f"Mail {i}"} for i in range(4)]}
    assert [len(r) for r in buttons(build(ws, three))][0] == 3


def test_empty_parts_never_reach_the_card_and_fault_phrases_are_refused(ws):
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
        "1. Pay rent",
    ]
    bad = {**BRIEF, "watch": ["Watch list unavailable: exec denied"]}
    res = card(ws, "build", "brief", "--today", TODAY, "--json", json.dumps(bad))
    assert res.returncode == 2 and "fault line" in res.stderr


def test_a_real_mail_about_a_failure_stays_on_the_card(ws):
    bank = {
        **BRIEF,
        "do": [{"id": "m-bank", "text": "Bank: payment failed, update your card"}],
    }
    assert "1. Bank: payment failed, update your card" in build(ws, bank)["content"]


def test_the_owners_picks_default_to_buttons_and_no_pr_count(ws):
    spec = importlib.util.spec_from_file_location("kit_card", CARD)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.HERE = ws  # no settings.json there: the defaults
    assert mod.settings() == {"plan_blocks": "button", "pr_count": "off"}
    (ws / "settings.json").write_text(
        '{"morning_card": {"plan_blocks": "sideways", "pr_count": 3}}'
    )
    assert mod.settings() == {"plan_blocks": "button", "pr_count": "off"}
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
    first_row = buttons(build(ws, odd))[0]
    for _, value in first_row:
        assert len(value.encode()) <= 62 and value.startswith("brief:done:h")


def test_a_gmail_id_fits_whole_so_two_mails_seconds_apart_stay_apart(ws):
    two = {
        **BRIEF,
        "do": [
            {"id": "m-18f3a0b1c2d3e4f5", "text": "Mail one"},
            {"id": "m-18f3a0b1c2d3e4f6", "text": "Mail two"},
        ],
    }
    out = build(ws, two)
    assert [v for _, v in buttons(out)[0]] == [
        "brief:done:m-18f3a0b1c2d3e4f5",
        "brief:done:m-18f3a0b1c2d3e4f6",
    ]
    sent(ws)
    redrawn = tap(ws, "brief:done:m-18f3a0b1c2d3e4f5")
    assert "Mail two" in redrawn["content"] and "Mail one" not in redrawn["content"]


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
    sent(ws)
    out = tap(ws, "callback_data: brief:done:rent")
    # target: a cron run's message tool refuses an edit without one (Dec 27, 2026).
    assert (out["target"], out["chatId"], out["messageId"], out["action"]) == (
        "422",
        "422",
        "9001",
        "edit",
    )
    assert out["answer"] == "Done: Rent due today"
    assert "Rent" not in out["content"] and "Doc: reply" in out["content"]
    assert [
        i["id"] for i in json.loads((ws / "state/deadlines.json").read_text())["items"]
    ] == ["revolut-cc-2026-12", "paysera-tariff-change", "old-bill"]
    assert "rent" not in [
        d["id"]
        for d in json.loads(card(ws, "deadlines", "--today", TODAY).stdout)["do"]
    ]
    assert "Rent" not in build(ws, more)["content"]


def test_a_ticked_mail_does_not_come_back_the_next_morning(ws):
    build(ws)
    sent(ws)
    tap(ws, f"brief:done:{MAIL}")
    assert "Landlord" not in build(ws, today="2026-12-27")["content"]


def test_a_recurring_deadline_ticked_this_month_returns_next_month(ws):
    (ws / "state/deadlines.json").write_text(
        json.dumps({"items": [{"id": "rent", "what": "Rent", "due": "2026-12-26"}]})
    )
    build(ws)
    sent(ws)
    tap(ws, "brief:done:rent")
    (ws / "state/deadlines.json").write_text(
        json.dumps({"items": [{"id": "rent", "what": "Rent", "due": "2027-01-26"}]})
    )
    jan = json.loads(card(ws, "deadlines", "--today", "2027-01-26").stdout)
    assert [d["id"] for d in jan["do"]] == ["rent"]


def test_old_ticks_are_dropped_after_ninety_days(ws):
    build(ws)
    sent(ws)
    tap(ws, "brief:done:rent")
    build(ws, today="2027-03-30")
    sent(ws)
    tap(ws, f"brief:done:{MAIL}", today="2027-03-30")
    kept = json.loads((ws / "state/brief-ticked.json").read_text())["ticked"]
    assert list(kept) == [f"{MAIL}"]


def test_snooze_hides_until_tomorrow_then_returns(ws):
    build(ws)
    sent(ws)
    tap(ws, "brief:snooze:rent")

    def ids(day):
        got = json.loads(card(ws, "deadlines", "--today", day).stdout)["do"]
        return [d["id"] for d in got]

    assert "rent" not in ids(TODAY)
    assert "rent" in ids("2026-12-27")


def test_gym_and_plan_taps_redraw_a_detail_view_and_back_returns(ws):
    main = build(ws, {**BRIEF, "gym": "Push A"})["content"]
    sent(ws)
    gym = tap(ws, "brief:gym")
    assert gym["content"].splitlines() == [
        "Sat 26 Dec · Push A",
        "Workout",
        "• Squat 5x5",
    ]
    assert (
        gym["presentation"]["blocks"][0]["buttons"][0]["action"]["value"]
        == "brief:back"
    )
    plan = tap(ws, "brief:plan")
    assert plan["content"].splitlines()[1:] == [
        "Plan",
        "• 09:00 deep work",
        "• 13:00 call",
    ]
    assert tap(ws, "brief:back")["content"] == main


def test_a_tap_on_yesterdays_card_or_an_unsent_card_changes_nothing(ws):
    build(ws)
    unsent = card(ws, "tap", "brief:done:rent", "--today", TODAY)
    assert unsent.returncode == 1 and "no sent card" in unsent.stderr
    sent(ws)
    assert tap(ws, "brief:done:rent", today="2026-12-27") == {
        "stale": True,
        "answer": "That card is from an earlier day.",
    }
    assert len(json.loads((ws / "state/deadlines.json").read_text())["items"]) == 4


def test_a_failed_source_becomes_the_arguments_of_one_intake_filing(ws):
    # Intent: a run's tool failure never reaches the owner; it is filed with
    # file_intake (the dev-problems rule) and its line is left out.
    res = card(ws, "intake", "watch list", "exec denied")
    assert res.returncode == 0
    assert json.loads(res.stdout) == {
        "project": "fleet",
        "title": "Today brief: watch list failed",
        "body": "Today brief run, watch list: exec denied",
        "fingerprint": "kit-today-brief-watch-list",
    }
    assert not (ws / "secondmate-relay").exists()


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
                        "action": {"type": "callback", "value": "brief:" + "x" * 60},
                    }
                ]
                * 4,
            }
        ]
    }
    assert len(cardshape.presentation_faults(presentation)) == 5


@pytest.mark.parametrize("due", ["Sat 26 Dec", None])
def test_done_clears_the_deadline_when_the_card_facts_word_its_due_differently(ws, due):
    # The tick and the removal key on the file's own entry, not on the due string
    # Kit wrote, or the deadline returns the next morning.
    fact = {"id": "rent", "text": "Rent due today"}
    if due:
        fact["due"] = due
    build(ws, {**BRIEF, "do": [fact]})
    sent(ws)
    out = tap(ws, "brief:done:rent")
    assert "Rent due today" not in out["content"]
    assert "rent" not in [
        i["id"] for i in json.loads((ws / "state/deadlines.json").read_text())["items"]
    ]
    assert "rent" not in [
        d["id"]
        for d in json.loads(card(ws, "deadlines", "--today", "2026-12-27").stdout)["do"]
    ]
    # The next sent brief no longer carries the rent: it is done, and the record
    # forgets it, so the same deadline a month later is new again.
    build(ws, {**BRIEF, "do": []}, today="2026-12-27")
    sent(ws)
    january = build(ws, {**BRIEF, "do": [fact]}, today="2027-01-26")
    assert "Rent due today" in january["content"]


@pytest.mark.parametrize(
    ("verb", "empty", "answer"),
    [
        ("gym", {"gym_lines": []}, "No workout on this card."),
        ("plan", {"plan": []}, "No day plan on this card."),
    ],
)
def test_a_gym_or_plan_tap_with_nothing_to_show_is_answered_not_refused(
    ws, verb, empty, answer
):
    # A tap whose view the card does not draw (a rest day has no Workout button)
    # is answered and changes nothing, so Kit has no failure to report.
    build(ws, {**BRIEF, **empty})
    sent(ws)
    res = card(ws, "tap", f"brief:{verb}", "--today", TODAY)
    assert (res.returncode, json.loads(res.stdout)) == (
        0,
        {"unchanged": True, "answer": answer},
    )


# --- Show each item once (LIS-496, part fresh-list) -------------------------
# Intent: "Make them say what changed since the last message": the App Store
# review notice sat on 5 of 8 morning briefs (Dec 22-26). An item shows once in
# full, again only when it changed, its date is within 2 days, or the owner asks;
# an item a later brief no longer carries (a mail closed it) leaves the record.

APP_STORE = "m-18f3a0b1c2d3e4aa"
REVIEW = {"id": APP_STORE, "text": "App Store: review finished, nothing to do"}


def day(ws, brief, today):
    out = build(ws, brief, today=today)
    sent(ws)
    return out


def test_an_unchanged_mail_shows_once_and_the_earlier_button_lists_it(ws):
    brief = {**BRIEF, "do": [REVIEW], "next": []}
    assert "App Store: review finished" in day(ws, brief, "2026-12-22")["content"]
    second = day(ws, brief, "2026-12-23")
    assert "App Store" not in second["content"]
    assert ("Earlier (1)", "brief:earlier") in buttons(second)[-1]
    asked = tap(ws, "brief:earlier", today="2026-12-23")
    assert (
        "• App Store: review finished, nothing to do, first shown Tue 22 Dec"
        in asked["content"].splitlines()
    )
    assert tap(ws, "brief:back", today="2026-12-23")["content"] == second["content"]


def test_a_mail_a_later_brief_no_longer_carries_leaves_the_record(ws):
    brief = {**BRIEF, "do": [REVIEW], "next": []}
    day(ws, brief, "2026-12-22")
    day(ws, {**brief, "do": []}, "2026-12-23")
    assert "App Store" in day(ws, brief, "2026-12-24")["content"]


def test_a_gmail_failure_does_not_count_as_a_mail_seen_done(ws):
    brief = {**BRIEF, "do": [REVIEW], "next": []}
    day(ws, brief, "2026-12-22")
    day(ws, {**brief, "do": [], "mail_checked": False}, "2026-12-23")
    assert "App Store" not in day(ws, brief, "2026-12-24")["content"]


def test_a_deadline_shows_again_when_it_changed_or_is_within_two_days(ws):
    brief = {
        **BRIEF,
        "do": [],
        "next": [{"text": "Paysera tariff change", "due": "2027-01-12"}],
    }
    assert "Paysera tariff change" in day(ws, brief, "2026-12-26")["content"]
    assert "Paysera" not in day(ws, brief, "2026-12-27")["content"]
    moved = {
        **BRIEF,
        "do": [],
        "next": [{"text": "Paysera tariff change", "due": "2027-01-11"}],
    }
    assert (
        "Paysera tariff change (Mon 11 Jan)" in day(ws, moved, "2026-12-28")["content"]
    )
    assert "Paysera tariff change" in day(ws, moved, "2027-01-09")["content"]


def test_an_item_never_sent_is_still_new(ws):
    brief = {**BRIEF, "do": [REVIEW], "next": []}
    build(ws, brief, today="2026-12-22")
    assert "App Store" in build(ws, brief, today="2026-12-23")["content"]
