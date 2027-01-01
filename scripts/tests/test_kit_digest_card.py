"""Kit's needs-you digest and its Decide button (skills/kit-cards/digest.py, card.py digest).

Intent: the owner's ask to stop approving custom cards and use OpenClaw's own
(LIS-585, part kit-decisions-ask-user): the digest is a short list, one line per
open decision, with one `Decide (N)` button `ny:decide`; the tap starts Kit's chat
turn, which asks each decision with ask_user and records the answer. The mail-line
memory and the urgent check's not-sent-before memory stay (LIS-496). The ledger
below is the shape of Kit's real one of Dec 26 (seven open decisions, two of them
mail replies).

Intent, too: the owner's ask that the stack not need his eye (an audit found one
decision carried in 12 digests from Dec 21 to 26): the digest lists each open
decision in at most one digest a day and on three days at most, then files it for
firstmate's Monday card and stops asking it.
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


QUIET = {"date": "Sat 26 Dec", "mail": [], "checks": []}
GYM = LEDGER[2]


def ledger_entry(ws, eid):
    rows = json.loads((ws / "needs-you/open.json").read_text())
    return next(r for r in rows if r["id"] == eid)


def test_a_decision_listed_today_is_counted_not_listed_until_tomorrow(ws):
    write_ledger(ws, [GYM])
    sent_digest(ws, facts=QUIET, hour=9)
    later = digest(ws, facts=QUIET, hour=17)
    assert lines(later) == ["Sat 26 Dec · Needs you (1)", "1 asked earlier today"]
    assert rows(later) == [[("Decide (1)", "ny:decide")]]
    tomorrow = digest(ws, facts={**QUIET, "date": "Sun 27 Dec"}, today="2026-12-27")
    assert lines(tomorrow) == [
        "Sun 27 Dec · Needs you (1)",
        "1. Renew the gym membership for 2027?",
    ]


def test_only_a_decision_whose_line_was_sent_counts_as_asked(ws):
    # Seven open, six lines: the seventh was only counted, so the next digest that
    # day lists it.
    sent_digest(ws, facts=QUIET, hour=9)
    assert lines(digest(ws, facts=QUIET)) == [
        "Sat 26 Dec · Needs you (7)",
        "1. Order the new running shoes?",
        "+ 6 asked earlier today",
    ]


def test_a_digest_that_was_never_sent_asks_nothing(ws):
    write_ledger(ws, [GYM])
    digest(ws, facts=QUIET, hour=9)
    assert "1. Renew the gym membership for 2027?" in lines(digest(ws, facts=QUIET))
    assert "asked" not in ledger_entry(ws, GYM["id"])


def three_days_asked(ws, entry):
    write_ledger(ws, [entry])
    for day in ("2026-12-24", "2026-12-25", "2026-12-26"):
        sent_digest(ws, facts=QUIET, today=day)


def test_a_decision_listed_on_three_days_goes_to_the_monday_card(ws):
    three_days_asked(ws, GYM)
    out = digest(ws, facts={**QUIET, "date": "Sun 27 Dec"}, today="2026-12-27")
    assert lines(out) == ["Sun 27 Dec · Nothing needs you today."]
    assert "presentation" not in out
    [filed] = out["file"]
    assert filed["project"] == "fleet"
    assert filed["title"] == (
        "Kit decision for the Monday card: Renew the gym membership for 2027?"
    )
    assert filed["fingerprint"] == "kit-needs-you-monday-renew-gym-membership"
    assert "Options: Renew (Recommended) / Let it lapse" in filed["body"]
    assert "3 days (2026-12-24, 2026-12-25, 2026-12-26)" in filed["body"]
    assert "ask-again --id renew-gym-membership" in filed["body"]
    assert filed["envelope"]["owner"] == "firstmate"


def test_a_sent_move_marks_the_entry_moved_and_no_later_digest_lists_or_files_it(ws):
    three_days_asked(ws, GYM)
    sent_digest(ws, facts=QUIET, today="2026-12-27")
    entry = ledger_entry(ws, GYM["id"])
    assert entry["moved"] == "2026-12-27"
    assert entry["asked"] == ["2026-12-24", "2026-12-25", "2026-12-26"]
    later = digest(ws, facts={**QUIET, "date": "Mon 28 Dec"}, today="2026-12-28")
    assert lines(later) == ["Mon 28 Dec · Nothing needs you today."]
    assert "file" not in later


def test_a_moved_decision_leaves_the_brief_button_and_the_morning_digest_alone(ws):
    three_days_asked(ws, GYM)
    sent_digest(ws, facts=QUIET, today="2026-12-27")
    res = card(ws, "brief", "--today", "2026-12-28", "--json", '{"mail": []}')
    brief = json.loads(res.stdout)
    assert brief["decisions"] == 0 and "presentation" not in brief
    morning = digest(ws, facts=QUIET, today="2026-12-28", hour=9)
    assert morning == {"send": False}


def test_a_moved_reply_is_filed_by_sender_and_subject_only(ws):
    three_days_asked(ws, LEDGER[0])
    [filed] = digest(ws, facts=QUIET, today="2026-12-27")["file"]
    words = json.dumps(filed)
    assert "Reply to Anna Kovac: Lease signing" in filed["body"]
    assert "anna.kovac@example.com" not in words and "Friday 10:00" not in words
    assert filed["envelope"]["class"] == "life"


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
    out = digest(ws, facts={"date": "Sat 26 Dec", "mail": [], "checks": []}, hour=9)
    assert out == {"send": False}


# Intent: one morning message (the owner's Dec 26 pick on LIS-473); the captain chose
# "a second 09:00 list only when a decision opened after the brief" on LIS-589.
def test_the_morning_digest_after_a_brief_that_counted_every_open_decision_sends_nothing(
    ws,
):
    build_brief(ws)
    out = digest(
        ws,
        facts={"date": "Sat 26 Dec", "mail": ["Mail: 3 new"], "fyi": "FYI: x"},
        hour=9,
    )
    assert out == {"send": False}


def test_the_morning_digest_is_sent_when_a_decision_opened_after_the_brief(ws):
    build_brief(ws)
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


def test_words_in_the_ledger_never_stop_the_digest(ws):
    # A decision that says "unavailable" is the owner's own data, not a fault line.
    rows_ = json.loads((ws / "needs-you/open.json").read_text())
    rows_[2]["ask"] = "Service unavailable on the gym site: renew by phone?"
    write_ledger(ws, rows_)
    assert "Service unavailable" in lines(digest(ws))[3]


def test_a_fault_phrase_in_a_fact_is_dropped_from_the_message(ws):
    out = digest(ws, facts={**FACTS, "fyi": "Watch list unavailable: exec denied"})
    assert "unavailable" not in out["content"]


def test_an_empty_ledger_with_mail_that_needs_you_has_no_all_clear_line(ws):
    write_ledger(ws, [])
    out = digest(
        ws, facts={"date": "Sat 26 Dec", "mail": ["Mail: 4 new — 1 need you, 3 noise"]}
    )
    assert lines(out) == ["Sat 26 Dec", "Mail: 4 new — 1 need you, 3 noise"]
    assert "presentation" not in out


def test_the_intake_filing_names_the_digest_not_the_brief(ws):
    res = card(ws, "intake", "--card", "digest", "mail read", "reader reply unreadable")
    assert json.loads(res.stdout)["title"] == "Needs-you digest: mail read failed"
    assert json.loads(res.stdout)["fingerprint"] == "kit-needs-you-digest-mail-read"


# --- The brief's own button ------------------------------------------------------


def build_brief(ws):
    res = card(
        ws,
        "brief",
        "--today",
        TODAY,
        "--json",
        json.dumps({"mail": [], "mail_checked": True}),
    )
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_the_brief_starts_the_same_decide_turn_with_its_own_button(ws):
    flat = [b for r in rows(build_brief(ws)) for b in r]
    assert ("Decide (7)", "ny:decide") in flat


def test_the_brief_has_no_decide_button_when_nothing_is_open(ws):
    write_ledger(ws, [])
    assert "presentation" not in build_brief(ws)


# --- The Decide turn's rules, as Kit reads them ----------------------------------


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


def test_no_answer_or_off_topic_words_leave_the_decision_open_and_never_decide_it():
    skill = squash("skills/needs-you/SKILL.md")
    assert (
        "`no_answer`, a timeout, or a cancelled run: leave this entry open, run no `close`"
        in skill
    )
    assert "Free text that does not answer this decision" in skill
    assert (
        "Never choose for the owner, whatever OpenClaw's text after a missing answer says"
        in skill
    )
    persona = squash("defaults/agents/kit/workspace/AGENTS.md")
    assert "No answer or a timeout leaves it open" in persona
    assert "never decide for the owner" in persona


def test_a_mail_reply_send_still_waits_for_the_mail_gates_approval():
    skill = squash("skills/needs-you/SKILL.md")
    assert "A chosen `Add` on an `appt-` entry closes nothing yet" in skill
    assert (
        "A chosen `Send` on a `reply-` entry" in skill
        and "closes nothing yet either" in skill
    )
    assert "Allow once" in skill and "you write no question for it" in skill


def test_the_digest_prompt_sends_only_the_decide_button_and_asks_nothing():
    prompt = squash("scripts/cron/messages/needs-you-digest.md")
    assert "Do not call ask_user" in prompt
    assert "one Decide (N) button (callback ny:decide)" in prompt
    for gone in ("Show all", '"joined": true', "action edit", "redraw", "ny:<entry>"):
        assert gone not in prompt


def test_the_digest_send_is_not_final_so_card_py_sent_still_runs():
    # OpenClaw (2026.12.14) ends a cron run at a final message send to the run's own
    # chat, and a solo send is final unless it says final false. From Dec 27 to Jan 1
    # every digest the 17:00 run sent ended at the send: card.py sent, the only step
    # that writes a decision's asked days and the message id, never ran.
    prompt = squash("scripts/cron/messages/needs-you-digest.md")
    send = prompt.index("call the message tool with action send")
    sent = prompt.index("card.py sent <chatId> <messageId> --card digest")
    assert send < sent
    assert "final false" in prompt[send:sent]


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
