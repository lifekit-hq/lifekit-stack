"""Kit's needs-you digest as a card (skills/kit-cards/digest.py, card.py digest).

Intent: the owner's ask that Kit's digest stop copying working notes into Telegram
and arrive short, with buttons (LIS-473, part digest-card): one line per open
decision, its options as ny:<entry>:<letter> buttons of at most 62 bytes, new
decisions in full and earlier ones counted behind Show all, a mail reply's text
kept word for word, and a Send tap asking a second native prompt that names the
address before anything sends (the owner's pick, mail_yes = telegram). The ledger
below is the shape of Kit's real one of Dec 26 (seven open decisions, two of them
mail replies).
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
FACTS = {
    "date": "Sat 26 Dec",
    "mail": ["Mail: 6 new — 2 need you, 3 can wait, 1 noise"],
    "fyi": "FYI: 2 security notices about your accounts",
    "checks": [],
}
ANNA = "reply-18f3a0b1c2d3e4f5"
LEDGER = [
    {
        "id": ANNA,
        "ask": "Reply to Anna Kovac <anna.kovac@example.com> — Lease signing? Proposed reply: Hi Anna, // Friday 10:00 works for me. // Thanks",
        "options": ["Send", "Skip"],
        "opened": "2026-12-23",
        "context": "ref: msg=18f3a0b1c2d3e4f5 thread=18f3a0b1c2d3e4f0 to=anna.kovac@example.com",
    },
    {
        "id": "appt-18f3a0b1c2d3e4aa",
        "ask": "Add to your calendar: Dentist, 28 Dec 2026 10:30 Europe/Dublin?",
        "options": ["Add", "Skip"],
        "opened": "2026-12-23",
        "context": "ref: msg=18f3a0b1c2d3e4aa start=2026-12-28T10:30 end=2026-12-28T11:30 tz=Europe/Dublin",
    },
    {
        "id": "renew-gym-membership",
        "ask": "Renew the gym membership for 2027?",
        "options": ["Renew (Recommended)", "Let it lapse"],
        "opened": "2026-12-24",
    },
    {
        "id": "vault-pr-go",
        "ask": "Go on the lease-reminders issue?",
        "options": ["Go", "Wait"],
        "opened": "2026-12-25",
    },
    {
        "id": "pick-a-bank-for-the-transfer-of-the-holiday-savings-2027",
        "ask": "Which bank takes the holiday savings?",
        "options": ["Revolut", "Paysera", "Keep it where it is"],
        "opened": "2026-12-25",
    },
    {
        "id": "ask-six",
        "ask": "Move the Sunday review to 19:00?",
        "options": ["Yes", "No"],
        "opened": "2026-12-26",
    },
    {
        "id": "ask-seven",
        "ask": "Order the new running shoes?",
        "options": ["Order", "Not now"],
        "opened": "2026-12-26",
    },
]


@pytest.fixture
def ws(tmp_path):
    (tmp_path / "state").mkdir()
    (tmp_path / "needs-you").mkdir()
    write_ledger(tmp_path, LEDGER)
    return tmp_path


def write_ledger(ws, rows):
    (ws / "needs-you/open.json").write_text(json.dumps(rows))


def card(ws, *args):
    return subprocess.run(
        [sys.executable, str(CARD), *args],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "KIT_WORKSPACE": str(ws),
            "NEEDS_YOU_DIR": str(ws / "needs-you"),
        },
    )


def digest(ws, facts=FACTS, hour=17, today=TODAY):
    res = card(
        ws, "digest", "--today", today, "--hour", str(hour), "--json", json.dumps(facts)
    )
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def tap(ws, value):
    res = card(ws, "tap", value, "--today", TODAY)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def rows(out):
    return [
        [(b["label"], b["action"]["value"]) for b in blk["buttons"]]
        for blk in out["presentation"]["blocks"]
    ]


def lines(out):
    return out["content"].splitlines()


def sent_digest(ws, **kw):
    out = digest(ws, **kw)
    assert card(ws, "sent", "422", "9100", "--card", "digest").returncode == 0
    return out


def test_the_digest_is_one_short_card_of_new_decisions_with_the_rest_counted(ws):
    out = digest(ws)
    assert lines(out) == [
        "Sat 26 Dec · Needs you (7)",
        "1. Reply to Anna Kovac: Lease signing",
        "2. Add to your calendar: Dentist, 28 Dec 2026 10:30 Europe/Dublin?",
        "3. Renew the gym membership for 2027?",
        "4. Go on the lease-reminders issue?",
        "+ 3 earlier decisions",
        "FYI: 2 security notices about your accounts",
        "Mail: 6 new — 2 need you, 3 can wait, 1 noise",
    ]
    assert cardshape.card_faults(out["content"]) == []
    assert cardshape.presentation_faults(out["presentation"]) == []
    labels = rows(out)
    assert labels[0] == [
        ("1 Send", f"ny:{ANNA}:A"),
        ("1 Skip", f"ny:{ANNA}:B"),
        ("1 📄 Text", f"ny:{ANNA}:t"),
    ]
    assert labels[2] == [
        ("3 Renew", "ny:renew-gym-membership:A"),
        ("3 Let it lapse", "ny:renew-gym-membership:B"),
    ]
    assert labels[-1] == [("Show all (7)", "ny:all")]


def test_a_decision_shown_before_is_counted_not_repeated(ws):
    sent_digest(ws)
    out = digest(ws)
    assert lines(out)[:4] == [
        "Sat 26 Dec · Needs you (7)",
        "5. Which bank takes the holiday savings?",
        "6. Move the Sunday review to 19:00?",
        "7. Order the new running shoes?",
    ]
    assert "+ 4 earlier decisions" in lines(out)
    assert [r for r in rows(out)[-1]] == [("Show all (7)", "ny:all")]


def test_every_callback_fits_62_bytes_even_for_a_long_entry_id(ws):
    sent_digest(ws)
    out = digest(ws)
    long_row = next(r for r in rows(out) if r[0][0].startswith("5 "))
    assert long_row[2][1].startswith("ny:h") and len(long_row[2][1]) <= 62
    assert [b[0] for b in long_row] == ["5 Revolut", "5 Paysera", "5 Keep it where…"]


def test_show_all_lists_every_decision_and_back_returns(ws):
    sent_digest(ws)
    shown = tap(ws, "ny:all")
    assert (shown["target"], shown["chatId"], shown["messageId"]) == (
        "422",
        "422",
        "9100",
    )
    assert lines(shown)[0] == "Sat 26 Dec · All decisions (7)"
    assert len(lines(shown)) == 8
    back = tap(ws, "ny:back")
    assert lines(back)[0] == "Sat 26 Dec · Needs you (7)"


def test_a_replys_text_is_kept_word_for_word_on_its_own_view(ws):
    sent_digest(ws)
    view = tap(ws, f"ny:{ANNA}:t")
    assert lines(view) == [
        "1. Reply to Anna Kovac <anna.kovac@example.com>",
        "Re: Lease signing",
        "> Hi Anna,",
        "> Friday 10:00 works for me.",
        "> Thanks",
    ]
    assert [b[0] for b in rows(view)[0]] == ["1 Send", "1 Skip"]


def test_the_digest_card_never_prints_the_mail_ids_in_the_ledger_context(ws):
    out = digest(ws)
    assert "msg=" not in out["content"] and "thread=" not in out["content"]


def test_skip_closes_the_entry_and_redraws_without_it(ws):
    sent_digest(ws)
    out = tap(ws, "ny:renew-gym-membership:B")
    assert out["answer"].startswith("Let it lapse: Renew the gym")
    assert "act" in out and out["act"] == {
        "id": "renew-gym-membership",
        "answer": "Let it lapse",
    }
    assert "Renew the gym" not in out["content"]
    left = [e["id"] for e in json.loads((ws / "needs-you/open.json").read_text())]
    assert "renew-gym-membership" not in left and len(left) == 6
    closed = (ws / "needs-you/closed.jsonl").read_text()
    assert '"answer": "Let it lapse"' in closed


def test_a_skip_on_a_mail_reply_needs_no_follow_up_act(ws):
    sent_digest(ws)
    out = tap(ws, f"ny:{ANNA}:B")
    assert "act" not in out
    assert not any(
        e["id"] == ANNA for e in json.loads((ws / "needs-you/open.json").read_text())
    )


def test_a_send_tap_asks_the_second_prompt_naming_the_address_and_closes_nothing(ws):
    sent_digest(ws)
    out = tap(ws, f"ny:{ANNA}:A")
    ask = out["ask"]
    assert ask["options"] == ["Send", "Skip"]
    assert "anna.kovac@example.com" in ask["question"]
    assert "Friday 10:00 works for me." in ask["question"]
    assert f"(call {ANNA})" in ask["question"]
    assert any(
        e["id"] == ANNA for e in json.loads((ws / "needs-you/open.json").read_text())
    )
    assert "content" not in out


def test_an_appointment_add_tap_asks_the_second_prompt_with_title_and_time(ws):
    sent_digest(ws)
    out = tap(ws, "ny:appt-18f3a0b1c2d3e4aa:A")
    assert out["ask"]["options"] == ["Add", "Skip"]
    assert "Dentist, 28 Dec 2026 10:30 Europe/Dublin" in out["ask"]["question"]


def test_a_tap_on_a_closed_decision_redraws_the_card_and_says_so(ws):
    sent_digest(ws)
    tap(ws, "ny:vault-pr-go:A")
    again = tap(ws, "ny:vault-pr-go:A")
    assert again["answer"] == "That decision is already closed."
    assert "Go on the lease-reminders" not in again["content"]


def test_a_tap_with_no_such_option_or_an_old_card_changes_nothing(ws):
    sent_digest(ws)
    res = card(ws, "tap", "ny:vault-pr-go:D", "--today", TODAY)
    assert res.returncode == 1 and "no option D" in res.stderr
    old = card(ws, "tap", "ny:all", "--today", "2026-12-27")
    assert json.loads(old.stdout)["stale"] is True
    assert len(json.loads((ws / "needs-you/open.json").read_text())) == 7


def test_an_empty_ledger_is_one_line_with_no_buttons(ws):
    write_ledger(ws, [])
    out = digest(ws, facts={"date": "Sat 26 Dec", "mail": [], "checks": []})
    assert out["content"] == "Sat 26 Dec · Nothing needs you today."
    assert "presentation" not in out


def test_check_lines_come_with_no_option(ws):
    write_ledger(ws, [])
    out = digest(
        ws,
        facts={
            "date": "Sat 26 Dec",
            "checks": ["Check IBKR yourself — new login from Berlin"],
        },
    )
    assert "Check IBKR yourself" in out["content"] and "presentation" not in out


def test_a_big_ledger_never_runs_past_ten_lines(ws):
    many = [
        {
            "id": f"d-{i}",
            "ask": f"Decision {i}?",
            "options": ["Yes", "No"],
            "opened": f"2026-12-{10 + i:02d}",
        }
        for i in range(15)
    ]
    write_ledger(ws, many)
    out = digest(
        ws, facts={**FACTS, "checks": ["Check A yourself — x", "Check B yourself — y"]}
    )
    assert len(lines(out)) <= cardshape.MAX_LINES
    sent_digest(ws)
    assert len(lines(tap(ws, "ny:all"))) <= cardshape.MAX_LINES


BRIEF = {
    "date": "Sat 26 Dec",
    "gym": None,
    "floor": "Floor: 20 minutes on the book",
    "calendar": [{"time": "10:00", "what": "Dentist"}],
    "do": [{"id": "rent", "text": "Rent due today", "due": "2026-12-26"}],
    "next": [],
    "watch": [],
    "plan": ["09:00 deep work"],
    "gym_lines": ["Squat 5x5"],
    "mail_checked": True,
}


def send_brief(ws):
    res = card(ws, "build", "brief", "--today", TODAY, "--json", json.dumps(BRIEF))
    assert res.returncode == 0, res.stderr
    card(ws, "sent", "422", "9001")


def test_before_noon_the_decisions_join_the_brief_message_behind_one_button(ws):
    send_brief(ws)
    out = digest(ws, hour=9)
    # The 09:00 digest's edit of Dec 27 was refused for naming its chat only as chatId.
    assert (out["joined"], out["action"], out["target"], out["messageId"]) == (
        True,
        "edit",
        "422",
        "9001",
    )
    assert ("📥 Needs you (7)", "brief:ny") in [b for r in rows(out) for b in r]
    assert len(lines(out)) <= cardshape.MAX_LINES


def test_the_brief_button_opens_the_decisions_and_a_tap_there_redraws_the_brief_message(
    ws,
):
    send_brief(ws)
    digest(ws, hour=9)
    view = tap(ws, "brief:ny")
    assert (
        view["messageId"] == "9001" and lines(view)[0] == "Sat 26 Dec · Needs you (7)"
    )
    assert ("Back", "brief:back") in [b for r in rows(view) for b in r]
    after = tap(ws, "ny:vault-pr-go:B")
    assert after["messageId"] == "9001" and "Go on the lease" not in after["content"]
    back = tap(ws, "brief:back")
    assert lines(back)[0] == "Sat 26 Dec · rest day"


def test_closing_the_last_decision_returns_the_brief_message_to_the_brief(ws):
    write_ledger(ws, LEDGER[3:4])
    send_brief(ws)
    digest(ws, hour=9)
    tap(ws, "brief:ny")
    done = tap(ws, "ny:vault-pr-go:B")
    assert lines(done)[0] == "Sat 26 Dec · rest day"
    assert not any("Needs you" in b[0] for r in rows(done) for b in r)


def test_before_noon_with_nothing_open_the_brief_stays_as_sent(ws):
    write_ledger(ws, [])
    send_brief(ws)
    assert digest(ws, hour=9) == {"send": False}


def test_the_afternoon_digest_is_its_own_message_even_after_a_brief(ws):
    send_brief(ws)
    out = digest(ws, hour=17)
    assert out["send"] is True and "joined" not in out


def test_words_in_the_ledger_never_stop_the_digest(ws):
    # A decision or reply that says "unavailable" is the owner's own data, not a fault line.
    rows_ = json.loads((ws / "needs-you/open.json").read_text())
    rows_[2]["ask"] = "Service unavailable on the gym site: renew by phone?"
    rows_[0]["ask"] = rows_[0]["ask"].replace(
        "Friday 10:00", "unavailable on Friday, Monday"
    )
    write_ledger(ws, rows_)
    sent_digest(ws)
    assert "Service unavailable" in lines(tap(ws, "ny:all"))[3]
    assert "unavailable on Friday" in tap(ws, f"ny:{ANNA}:t")["content"]


def test_a_fault_phrase_in_a_fact_is_dropped_from_the_card(ws):
    out = digest(ws, facts={**FACTS, "fyi": "Watch list unavailable: exec denied"})
    assert "unavailable" not in out["content"]


def test_a_skip_on_an_a2a_or_vault_entry_is_still_carried_back(ws):
    sent_digest(ws)
    out = tap(ws, "ny:vault-pr-go:B")
    assert out["act"] == {"id": "vault-pr-go", "answer": "Wait"}


def test_a_redraw_that_cannot_be_built_still_returns_the_closed_answer_and_act(ws):
    sent_digest(ws)
    state = json.loads((ws / "state/ny-card.json").read_text())
    state["host"] = "brief"  # the brief's own card was never saved
    (ws / "state/ny-card.json").write_text(json.dumps(state))
    out = tap(ws, "ny:vault-pr-go:A")
    assert out["redrawn"] is False
    assert out["act"] == {"id": "vault-pr-go", "answer": "Go"}
    assert not any(
        e["id"] == "vault-pr-go"
        for e in json.loads((ws / "needs-you/open.json").read_text())
    )


def test_an_empty_ledger_with_mail_that_needs_you_has_no_all_clear_line(ws):
    write_ledger(ws, [])
    out = digest(
        ws, facts={"date": "Sat 26 Dec", "mail": ["Mail: 4 new — 1 need you, 3 noise"]}
    )
    assert lines(out) == ["Sat 26 Dec", "Mail: 4 new — 1 need you, 3 noise"]


def test_the_intake_filing_names_the_digest_not_the_brief(ws):
    res = card(ws, "intake", "--card", "digest", "mail read", "reader reply unreadable")
    assert json.loads(res.stdout)["title"] == "Needs-you digest: mail read failed"
    assert json.loads(res.stdout)["fingerprint"] == "kit-needs-you-digest-mail-read"


def test_the_needs_you_skill_tells_kit_what_to_do_with_an_undrawable_card():
    # card.py tap prints {"redrawn": false, answer, act} when the card cannot be
    # redrawn; the skill must not read it as an edit with no target.
    skill = " ".join((REPO / "skills/needs-you/SKILL.md").read_text().split())
    assert (
        '`"redrawn": false`: the entry is closed but the card could not be redrawn, so make no edit'
        in skill
    )


# --- Show each item once (LIS-496, part fresh-list) -------------------------
# Intent: the same open decisions were asked twice a day (the DRAM decision sat in
# all 6 digest runs read). An open decision asked on 3 cards and a week old moves
# out of the twice-daily list into one Monday line, and the digest never decides it.

DRAM = {
    "id": "dram-buy-or-wait",
    "ask": "Buy the DRAM position now or wait for the dip?",
    "options": ["Wait (Recommended)", "Buy"],
    "opened": "2026-12-10",
}
SHOES = {
    "id": "ask-seven",
    "ask": "Order the new running shoes?",
    "options": ["Order", "Not now"],
    "opened": "2026-12-26",
}


def test_a_decision_asked_three_times_for_a_week_waits_in_one_monday_line(ws):
    write_ledger(ws, [DRAM, SHOES])
    for day in ("2026-12-25", "2026-12-26", "2026-12-27"):
        sent_digest(ws, today=day)
    monday = digest(ws, today="2026-12-28")
    assert lines(monday) == [
        "Sat 26 Dec · Needs you (1)",
        "+ 1 earlier decision",
        "1 decision waiting over a week",
        "FYI: 2 security notices about your accounts",
        "Mail: 6 new — 2 need you, 3 can wait, 1 noise",
    ]
    assert "DRAM" not in monday["content"]
    assert rows(monday)[-1] == [("Show all (2)", "ny:all")]
    assert card(ws, "sent", "422", "9101", "--card", "digest").returncode == 0
    assert "waiting over a week" not in digest(ws, today="2026-12-28")["content"]
    assert "waiting over a week" not in digest(ws, today="2026-12-29")["content"]
    assert [e["id"] for e in json.loads((ws / "needs-you/open.json").read_text())] == [
        "dram-buy-or-wait",
        "ask-seven",
    ]


def test_a_young_decision_is_never_parked_however_often_it_is_listed(ws):
    write_ledger(ws, [SHOES])
    for day in ("2026-12-26", "2026-12-27", "2026-12-28", "2026-12-29"):
        sent_digest(ws, today=day)
    assert "+ 1 earlier decision" in lines(digest(ws, today="2026-12-30"))
    assert "waiting over a week" not in digest(ws, today="2026-12-30")["content"]


def test_a_decision_whose_words_changed_is_printed_in_full_again(ws):
    write_ledger(ws, [SHOES])
    sent_digest(ws)
    assert "Order the new running shoes" not in digest(ws)["content"]
    write_ledger(ws, [{**SHOES, "ask": "Order the new running shoes in size 43?"}])
    assert "1. Order the new running shoes in size 43?" in lines(digest(ws))


def test_a_closed_decision_leaves_the_record_so_a_reopened_one_is_new(ws):
    write_ledger(ws, [SHOES])
    sent_digest(ws)
    write_ledger(ws, [])
    sent_digest(ws)
    write_ledger(ws, [SHOES])
    assert "1. Order the new running shoes?" in lines(digest(ws))


def test_a_mail_line_shown_before_is_left_out_of_the_next_card(ws):
    facts = {
        **FACTS,
        "mail": [
            "Mail: 3 new — 1 need you, 2 can wait, 0 noise",
            "Revolut — Card payment due: pay by Dec 31 — act at the Revolut app",
        ],
    }
    first = sent_digest(ws, facts=facts)
    assert "Revolut — Card payment due" in first["content"]
    reworded = {
        **facts,
        "mail": [
            facts["mail"][0],
            "Revolut — Card payment due: due on Dec 31 — act at Revolut",
        ],
    }
    second = digest(ws, facts=reworded)
    assert "Card payment due" not in second["content"]
    assert "Mail: 3 new" in second["content"]


# --- Urgent check (LIS-496, part urgent-check) -------------------------------
# Intent: the owner's mail check every 3 hours interrupts only for same-day mail,
# and nothing already shown (by an earlier check or the digest) is sent again.

URGENT = [
    "Anna Kovac — Viewing moved: the viewing is today at 15:00, reply by 13:00 — waiting for an answer",
    "Ryanair — Flight FR123 delayed: departs 18:40 today instead of 16:10 — change today",
]


def urgent(ws, lines, *extra):
    res = card(
        ws, "urgent", "--today", TODAY, "--json", json.dumps({"lines": lines}), *extra
    )
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_urgent_lines_are_sent_once_and_the_next_check_with_the_same_lines_sends_nothing(
    ws,
):
    first = urgent(ws, URGENT, "--record")
    assert first == {"send": True, "content": "\n".join(URGENT)}
    assert urgent(ws, URGENT) == {"send": False, "content": ""}


def test_urgent_lines_are_not_recorded_until_the_message_has_gone(ws):
    urgent(ws, URGENT)
    assert urgent(ws, URGENT)["send"] is True


def test_a_reworded_urgent_line_of_the_same_mail_is_not_sent_again(ws):
    urgent(ws, URGENT, "--record")
    reworded = [URGENT[0].replace("reply by 13:00", "answer before 13:00"), URGENT[1]]
    assert urgent(ws, reworded)["send"] is False


def test_a_mail_line_the_digest_showed_is_not_sent_as_urgent(ws):
    facts = {
        **FACTS,
        "mail": ["Mail: 1 new — 1 needs you, 0 can wait, 0 noise", URGENT[0]],
    }
    sent_digest(ws, facts=facts)
    assert urgent(ws, URGENT) == {"send": True, "content": URGENT[1]}


def test_at_most_three_urgent_lines_go_in_one_message(ws):
    many = [
        f"Person {i} — Question {i}: needs an answer today — waiting for an answer"
        for i in range(5)
    ]
    out = urgent(ws, many, "--record")
    assert out["content"].splitlines() == many[:3]
    assert urgent(ws, many)["content"].splitlines() == many[3:5]
