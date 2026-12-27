"""Kit's other cards (skills/kit-cards/cardkinds.py): the Sunday review, goal check-in,
evening journal and AI brief.

Intent: the owner's ask that Kit's messages be "short and sharp, bullets" with the
details behind buttons (LIS-473, part kit-cards-rest): at most 10 lines in a fixed
order, no working notes, and the Sunday shopping list behind a Shopping list button.
The facts are invented but shaped like Kit's real ones (a Sunday review with a gym
line, a food line, a per-day line and a shopping list of one line per two or three
items); the AI brief topics follow LIS-410's rules (at most 8 items under at most 4
topics, each with its own link, a Proposal line only when the item suggests a step).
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

CHAT = "123456789"
SHOPPING = [
    "Per day: about 2000 kcal and 170 g protein",
    "Chicken 2 kg, rice 1 kg, buckwheat 1 kg",
    "Noodles 700 g, sausage 800 g, sauce 90 g",
    "Peppers and onions 1 kg, salad 1.3 kg",
    "Cheese 300 g, bread 400 g, avocado 250 g",
    "Whey 270 g, oats 120 g, milk 400 ml",
]
SUNDAY = {
    "date": "Sun 27 Dec",
    "gym": "Gym: 1/3 sessions logged",
    "food": "Food: 3/7 days logged, target 2300 kcal / 160 g protein",
    "floors": "Floors: 2 of 7 nights, last week 3",
    "body": "Energy 3.4, sleep ok 4 of 5, mood steady",
    "meals": "Meals: breakfast 5, oats 2, rice 5, noodles 3",
    "week": "Thu 31 Dec: card payment due; trial ends",
    "intents": "Ending soon: reading streak, Thu",
    "shopping": SHOPPING,
    "journal": ["Mon: slept badly, still read 20 min", "Wed: no entry"],
    "experiments": ["Phone out of the bedroom: day 5 of 7"],
}
CHECKIN = {
    "date": "Sun 27 Dec",
    "goal": "90-day goal: a signed offer by 17 Feb",
    "days_left": "52 days left to 2027-02-17",
    "last_week": "Last week: 6 solved",
    "ask": "This week: 4 solved by hand",
    "history": ["Dec 20: 6", "Dec 13: 3", "Dec 6: 5"],
}
JOURNAL = {
    "date": "Sat 26 Dec",
    "prompt": ["What did you do today that counted?", "One line is enough."],
}


def topic(name, n):
    return {
        "name": name,
        "items": [
            {
                "text": f"{name} item {i}: what it is and why it matters to us",
                "link": f"https://example.com/{name[:3].lower()}/{i}",
                **({"proposal": "Try it on one skill"} if i == 0 else {}),
            }
            for i in range(n)
        ],
    }


AIBRIEF = {
    "date": "Mon 28 Dec",
    "topics": [
        topic("New from the labs", 3),
        topic("Agent practice", 3),
        topic("Tools we run", 1),
        topic("Web practice", 1),
    ],
}


@pytest.fixture
def ws(tmp_path):
    (tmp_path / "state").mkdir()
    return tmp_path


def card(ws, *args):
    return subprocess.run(
        [sys.executable, str(CARD), *args],
        capture_output=True,
        text=True,
        env={**os.environ, "KIT_WORKSPACE": str(ws)},
    )


def build(ws, kind, facts):
    r = card(ws, "build", kind, "--json", json.dumps(facts))
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def sent(ws, kind, message_id="77"):
    assert card(ws, "sent", CHAT, message_id, "--kind", kind).returncode == 0


def tap(ws, value):
    r = card(ws, "tap", value)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def values(c):
    return [
        b["action"]["value"]
        for blk in c.get("presentation", {}).get("blocks", [])
        for b in blk["buttons"]
    ]


def labels(c):
    return [
        b["label"]
        for blk in c.get("presentation", {}).get("blocks", [])
        for b in blk["buttons"]
    ]


def lines(c):
    return c["content"].splitlines()


def test_sunday_card_is_in_fixed_order_and_keeps_the_shopping_list_behind_a_button(ws):
    c = build(ws, "sunday", SUNDAY)
    assert lines(c) == [
        "Sunday review · Sun 27 Dec",
        SUNDAY["gym"],
        SUNDAY["food"],
        SUNDAY["floors"],
        SUNDAY["body"],
        SUNDAY["meals"],
        SUNDAY["week"],
        SUNDAY["intents"],
    ]
    assert labels(c) == ["🛒 Shopping list", "📓 Journal", "🧪 Experiments"]
    assert "Chicken breast" not in c["content"]


def test_a_tap_on_shopping_list_redraws_the_message_with_the_list_and_back(ws):
    c = build(ws, "sunday", SUNDAY)
    sent(ws, "sunday")
    out = tap(ws, "callback_data: " + values(c)[0])
    assert (out["action"], out["target"], out["chatId"], out["messageId"]) == (
        "edit",
        CHAT,
        CHAT,
        "77",
    )
    assert lines(out) == ["Sunday review · Sun 27 Dec", "Shopping list", *SHOPPING]
    assert labels(out) == ["Back"]
    back = tap(ws, "callback_data: " + values(out)[0])
    assert back["content"] == c["content"]


def test_a_card_with_no_journal_or_experiments_draws_no_button_for_them(ws):
    facts = {k: v for k, v in SUNDAY.items() if k not in ("journal", "experiments")}
    assert labels(build(ws, "sunday", facts)) == ["🛒 Shopping list"]


def tap_all(ws, kind, facts):
    """Build, send and press every button reachable from the card, breadth first;
    returns each card seen."""
    seen = [build(ws, kind, facts)]
    sent(ws, kind)
    todo, done = list(values(seen[0])), set()
    while todo:
        v = todo.pop(0)
        if v in done:
            continue
        done.add(v)
        out = tap(ws, "callback_data: " + v)
        seen.append(out)
        todo += values(out)
    return seen


def test_every_kind_stays_within_ten_lines_and_the_button_limits_on_every_view(ws):
    long_text = "x" * 300
    for kind, facts in (
        (
            "sunday",
            {
                **SUNDAY,
                **{
                    k: long_text
                    for k in (
                        "gym",
                        "food",
                        "floors",
                        "body",
                        "meals",
                        "week",
                        "intents",
                    )
                },
                "shopping": SHOPPING * 3,
            },
        ),
        ("checkin", {**CHECKIN, "history": ["Dec 6: 5"] * 30}),
        ("journal", {**JOURNAL, "prompt": [long_text] * 8}),
        ("aibrief", {"date": "Mon 28 Dec", "topics": [topic("Agent practice", 8)]}),
    ):
        for c in tap_all(ws, kind, facts):
            assert len(lines(c)) <= cardshape.MAX_LINES, kind
            assert cardshape.presentation_faults(c.get("presentation")) == [], kind
            assert cardshape.message_faults(c["content"]) == [], kind


def test_a_fault_word_in_a_detail_refuses_at_build_not_on_the_tap(ws):
    facts = {**SUNDAY, "shopping": ["Shopping list not available: mealprep.js denied"]}
    r = card(ws, "build", "sunday", "--json", json.dumps(facts))
    assert r.returncode == 2 and "fault line" in r.stderr
    assert not (ws / "state/card-sunday.json").exists()


def test_a_card_breaking_the_shape_is_refused_with_its_fault(ws):
    r = card(
        ws,
        "build",
        "checkin",
        "--json",
        json.dumps({**CHECKIN, "ask": "Watch list unavailable: exec denied"}),
    )
    assert r.returncode == 2 and "fault line" in r.stderr


def test_the_checkin_card_keeps_past_weeks_behind_a_button(ws):
    c = build(ws, "checkin", CHECKIN)
    assert lines(c) == [
        "Goal check-in · Sun 27 Dec",
        CHECKIN["goal"],
        CHECKIN["days_left"],
        CHECKIN["last_week"],
        CHECKIN["ask"],
    ]
    sent(ws, "checkin")
    out = tap(ws, "callback_data: " + values(c)[0])
    assert lines(out) == [
        "Goal check-in · Sun 27 Dec",
        "Past weeks",
        *CHECKIN["history"],
    ]


def test_the_journal_card_is_the_prompt_and_skip_closes_it_without_buttons(ws):
    c = build(ws, "journal", JOURNAL)
    assert lines(c) == ["Evening journal · Sat 26 Dec", *JOURNAL["prompt"]]
    assert labels(c) == ["Skip tonight"]
    sent(ws, "journal")
    out = tap(ws, "callback_data: " + values(c)[0])
    assert lines(out) == ["Evening journal · Sat 26 Dec", "Skipped tonight."]
    assert "presentation" not in out


def test_the_ai_brief_has_one_line_and_one_button_per_topic_and_links_behind_them(ws):
    c = build(ws, "aibrief", AIBRIEF)
    assert len(lines(c)) == 5
    assert lines(c)[0] == "AI brief · Mon 28 Dec"
    assert lines(c)[1].startswith("New from the labs (3): New from the labs item 0")
    assert "https://" not in c["content"]
    assert labels(c) == [
        "New from the… (3)",
        "Agent practice (3)",
        "Tools we run (1)",
        "Web practice (1)",
    ]
    sent(ws, "aibrief")
    out = tap(ws, "callback_data: " + values(c)[0])
    assert "https://example.com/new/0" in out["content"]
    assert "  Proposal: Try it on one skill" in lines(out)
    assert len(lines(out)) <= cardshape.MAX_LINES


def test_a_topic_with_more_items_than_fit_pages_without_splitting_an_item(ws):
    facts = {"date": "Mon 28 Dec", "topics": [topic("Agent practice", 6)]}
    c = build(ws, "aibrief", facts)
    sent(ws, "aibrief")
    first = tap(ws, "callback_data: " + values(c)[0])
    assert labels(first) == ["Back", "Next ›"]
    second = tap(ws, "callback_data: " + values(first)[1])
    assert labels(second) == ["‹ Prev", "Back"]
    shown = first["content"] + second["content"]
    for i in range(6):
        assert f"https://example.com/age/{i}" in shown
    for page in (first, second):
        for i in range(6):
            text = f"item {i}:"
            if text in page["content"]:
                assert f"https://example.com/age/{i}" in page["content"]


def test_a_tap_on_an_older_card_of_the_same_kind_is_stale_and_changes_nothing(ws):
    old = build(ws, "sunday", SUNDAY)
    build(ws, "sunday", {**SUNDAY, "gym": "Gym: 3/3 sessions logged in wger"})
    sent(ws, "sunday", "78")
    out = tap(ws, "callback_data: " + values(old)[0])
    assert out["stale"] is True and "action" not in out


def test_callback_values_stay_within_62_bytes_for_every_kind(ws):
    for kind, facts in (
        ("sunday", SUNDAY),
        ("checkin", CHECKIN),
        ("journal", JOURNAL),
        ("aibrief", AIBRIEF),
    ):
        for v in values(build(ws, kind, facts)):
            assert len(v.encode()) <= cardshape.MAX_CALLBACK_BYTES


def test_an_unknown_tap_exits_non_zero_with_one_line(ws):
    build(ws, "sunday", SUNDAY)
    sent(ws, "sunday")
    r = card(
        ws,
        "tap",
        "callback_data: sun:v:bogus.0:"
        + json.loads(Path(ws / "state/card-sunday.json").read_text())["tok"],
    )
    assert r.returncode == 0 and json.loads(r.stdout)["unchanged"] is True
    r = card(
        ws,
        "tap",
        "callback_data: sun:zap:x:"
        + json.loads(Path(ws / "state/card-sunday.json").read_text())["tok"],
    )
    assert r.returncode == 1 and r.stderr.strip()


def test_fault_note_names_its_card_for_the_crew(ws):
    r = card(ws, "fault", "lens.py", "no output", "--label", "Sunday review")
    assert r.returncode == 0
    assert (
        ws / "secondmate-relay/body.txt"
    ).read_text() == "Sunday review: lens.py failed: no output\n"


def test_a_saved_card_that_now_carries_a_fault_word_answers_one_line_not_a_traceback(
    ws,
):
    c = build(ws, "sunday", SUNDAY)
    sent(ws, "sunday")
    path = ws / "state/card-sunday.json"
    state = json.loads(path.read_text())
    state["facts"]["shopping"] = ["List unavailable"]
    path.write_text(json.dumps(state))
    r = card(ws, "tap", "callback_data: " + values(c)[0])
    assert r.returncode == 1 and "Traceback" not in r.stderr
    assert r.stderr.strip().count("\n") == 0
