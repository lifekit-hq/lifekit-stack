"""Kit's needs-you digest and its Decide button (skills/kit-cards/digest.py, card.py digest).

Intent: the owner's ask to stop approving custom cards and use OpenClaw's own
(LIS-585, part kit-decisions-ask-user): the digest is a short list, one line per
open decision, with one `Decide (N)` button `ny:decide`; the tap starts Kit's chat
turn, which asks each decision with ask_user and records the answer. The mail-line
memory and the urgent check's not-sent-before memory stay (LIS-496). The ledger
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


def digest(ws, facts=FACTS, today=TODAY, hour=17):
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


def test_the_digest_is_one_line_per_open_decision_and_one_decide_button(ws):
    out = digest(ws)
    assert lines(out) == [
        "Sat 26 Dec · Needs you (7)",
        "1. Reply to Anna Kovac: Lease signing",
        "2. Add to your calendar: Dentist, 28 Dec 2026 10:30 Europe/Dublin?",
        "3. Renew the gym membership for 2027?",
        "4. Go on the lease-reminders issue?",
        "5. Which bank takes the holiday savings?",
        "6. Move the Sunday review to 19:00?",
        "+ 1 more",
        "FYI: 2 security notices about your accounts",
        "Mail: 6 new — 2 need you, 3 can wait, 1 noise",
    ]
    assert rows(out) == [[("Decide (7)", "ny:decide")]]


def test_the_decide_value_fits_a_callback_and_no_option_button_is_drawn(ws):
    out = digest(ws)
    values = [v for r in rows(out) for _, v in r]
    assert values == ["ny:decide"] and all(len(v.encode()) <= 62 for v in values)


def test_a_decision_listed_before_is_listed_again_however_old(ws):
    # The Decide turn asks every open decision, so none is parked or counted away.
    write_ledger(ws, [{**LEDGER[2], "opened": "2026-12-01"}])
    for _ in range(4):
        sent_digest(ws)
    assert "1. Renew the gym membership for 2027?" in lines(digest(ws))


def test_a_reply_line_names_sender_and_subject_only(ws):
    out = digest(ws)
    text = out["content"]
    assert "anna.kovac@example.com" not in text
    assert "Friday 10:00" not in text
    assert "msg=" not in text and "thread=" not in text


def test_the_evening_digest_on_an_empty_day_still_says_nothing_needs_you(ws):
    write_ledger(ws, [])
    out = digest(ws, facts={"date": "Sat 26 Dec", "mail": [], "checks": []})
    assert out["content"] == "Sat 26 Dec · Nothing needs you today."
    assert "presentation" not in out


def test_the_morning_digest_after_a_brief_sends_nothing_on_an_empty_day(ws):
    write_ledger(ws, [])
    build_brief(ws)
    card(ws, "sent", "422", "9001")
    out = digest(ws, facts={"date": "Sat 26 Dec", "mail": [], "checks": []}, hour=9)
    assert out == {"send": False}


# Intent: one morning message (the owner's Dec 26 pick on LIS-473); the captain chose
# "a second 09:00 list only when a decision opened after the brief" on LIS-589.
def test_the_morning_digest_after_a_brief_that_counted_every_open_decision_sends_nothing(
    ws,
):
    build_brief(ws)
    card(ws, "sent", "422", "9001")
    out = digest(
        ws,
        facts={"date": "Sat 26 Dec", "mail": ["Mail: 3 new"], "fyi": "FYI: x"},
        hour=9,
    )
    assert out == {"send": False}


def test_the_morning_digest_is_sent_when_a_decision_opened_after_the_brief(ws):
    build_brief(ws)
    card(ws, "sent", "422", "9001")
    ledger = json.loads((ws / "needs-you/open.json").read_text())
    ledger.append(
        {
            "id": "late-one",
            "ask": "Renew the passport?",
            "options": [{"label": "Renew"}, {"label": "Skip"}],
            "opened": "2026-12-26T09:00:00Z",
        }
    )
    write_ledger(ws, ledger)
    assert rows(digest(ws, hour=9)) == [[("Decide (8)", "ny:decide")]]


def test_check_lines_come_with_no_button(ws):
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
    assert rows(out) == [[("Decide (15)", "ny:decide")]]


# Intent: the morning brief is a rich message whose one Decisions (N) button opens
# the digest's option buttons as built (LIS-585, part kit-brief-rich); the 09:00
# digest no longer joins the brief, since the brief has no saved message to edit.


def test_the_decisions_button_sends_the_digest_card_with_every_decision_in_full(ws):
    out = tap(ws, "ny:open")
    assert out["send"] is True and "messageId" not in out
    assert lines(out)[0] == "Sat 26 Dec · Needs you (7)"
    assert ("1 Send", f"ny:{ANNA}:A") in [b for r in rows(out) for b in r]
    assert len(lines(out)) <= cardshape.MAX_LINES


def test_a_tap_on_the_sent_decisions_card_redraws_it_in_place(ws):
    tap(ws, "ny:open")
    assert card(ws, "sent", "422", "9100", "--card", "digest").returncode == 0
    after = tap(ws, "ny:vault-pr-go:B")
    assert after["messageId"] == "9100" and "Go on the lease" not in after["content"]


def test_the_decisions_button_with_nothing_open_answers_and_sends_nothing(ws):
    write_ledger(ws, [])
    assert tap(ws, "ny:open") == {
        "unchanged": True,
        "answer": "No decisions are waiting.",
    }


def test_before_noon_with_nothing_open_the_digest_sends_nothing(ws):
    write_ledger(ws, [])
    assert digest(ws, hour=9) == {"send": False}


def test_the_morning_digest_with_decisions_open_is_its_own_message(ws):
    out = digest(ws, hour=9)
    assert out["send"] is True and "joined" not in out


def squash(path):
    return " ".join((REPO / path).read_text().split())


def test_the_decide_turn_asks_one_single_select_question_per_decision_with_ask_user():
    skill = squash("skills/needs-you/SKILL.md")
    for part in (
        "### A tap: `callback_data: ny:decide`",
        "one single-select question",
        "2 to 4 `options`",
        "recommended one first and ` (Recommended)` after its label",
        "never an `Other` option",
        "`timeoutSeconds` 900",
        "Put the context in the question itself, never in a message before the call",
        "the proposed words word for word",
        "without the address of a reply and without the time zone of an event",
        "needs_you.py close --id <id> --answer",
        "skills/needs-you/needs_you.py list` (by this absolute path",
    ):
        assert part in skill, part


def test_a_skip_on_an_a2a_or_vault_entry_is_still_carried_back(ws):
    sent_digest(ws)
    out = tap(ws, "ny:vault-pr-go:B")
    assert out["act"] == {"id": "vault-pr-go", "answer": "Wait"}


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
        "Never choose for the owner, whatever OpenClaw's text after a missing answer says"
        in skill
    )
    persona = squash("defaults/agents/kit/workspace/AGENTS.md")
    assert "No answer or a timeout leaves it open" in persona
    assert "never decide for the owner" in persona


def test_a_mail_reply_send_still_waits_for_the_mail_gates_second_prompt():
    skill = squash("skills/needs-you/SKILL.md")
    assert (
        "A chosen `Send` on a `reply-` entry and `Add` on an `appt-` entry close nothing yet"
        in skill
    )
    assert "The `Send` answer of a Decide turn is not that answer" in skill


def test_the_digest_prompt_sends_only_the_decide_button_and_asks_nothing():
    prompt = squash("scripts/cron/messages/needs-you-digest.md")
    assert "Do not call ask_user" in prompt
    assert "one Decide (N) button (callback ny:decide)" in prompt
    for gone in ("Show all", '"joined": true', "action edit", "redraw", "ny:<entry>"):
        assert gone not in prompt


# --- Mail lines and the urgent check (LIS-496) ----------------------------------


def test_a_mail_line_shown_before_is_left_out_of_the_next_card(ws):
    write_ledger(ws, [LEDGER[2]])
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
    write_ledger(ws, [LEDGER[2]])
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


def test_a_picked_skip_closes_the_entry_while_a_missing_answer_leaves_it_open():
    # A mail or event the owner skipped must not return in every digest
    # (the Mail replies and Appointments sections close on Skip).
    skill = squash("skills/needs-you/SKILL.md")
    assert (
        "A chosen option labelled `Skip` is the owner's answer: run `close --id <id> --answer Skip`"
        in skill
    )
    assert "`Skip` (B): `close` it" in skill


def test_the_decide_question_names_no_address_so_the_mail_gate_waits_for_the_second_prompt():
    # The gate lets a send through after a Send answer to a question that names the
    # address (SCR-393); the Decide question must not, or the second prompt is moot.
    skill = squash("skills/needs-you/SKILL.md")
    assert "`Reply to <sender>: <subject>?`" in skill
    assert (
        "`Add to your calendar: <title>, <when>?` (`<title>, <when>, <place>?` when its ask names a place)"
        in skill
    )
