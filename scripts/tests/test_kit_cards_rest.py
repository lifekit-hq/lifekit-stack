"""The shape check of Kit's rich Markdown messages (skills/kit-cards/cardshape.py).

The Sunday review, goal check-in and evening journal left the card script for rich
messages (LIS-585, part kit-weekly-rich); the retired tap prefixes now answer nothing.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
CARD = REPO / "skills/kit-cards/card.py"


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


def test_a_tap_with_a_retired_prefix_exits_non_zero_with_one_line(ws):
    for prefix in ("sun", "chk", "jrn", "ai"):
        r = card(ws, "tap", f"callback_data: {prefix}:main:abcd")
        assert r.returncode == 1 and r.stderr.strip().count("\n") == 0, prefix


# Intent: the weekly messages are rich Markdown with their lists folded in
# <details> (LIS-585, part kit-weekly-rich); Telegram shows only the summary
# until the owner opens it, so the shape check counts the visible lines.
RICH_SUNDAY = "\n".join(
    [
        "**Sunday review · Sun 27 Dec**",
        "Gym: 1/3 sessions logged",
        "Food: 3/7 days logged, target 2300 kcal / 160 g protein",
        "Floors: 2 of 7 nights, last week 3",
        "Meals: breakfast 5, oats 2, rice 5, noodles 3",
        "<details><summary>Shopping list</summary>",
        "",
        *[f"- Chicken {i} kg, rice {i} kg" for i in range(1, 9)],
        "",
        "</details>",
    ]
)


def test_check_counts_a_folded_details_body_as_no_visible_lines(ws):
    r = card(ws, "check", "--text", RICH_SUNDAY)
    assert (r.returncode, r.stdout) == (0, "")


def test_check_still_refuses_eleven_visible_lines_beside_a_details_section(ws):
    text = RICH_SUNDAY + "\n" + "\n".join(f"Line {i}" for i in range(5))
    r = card(ws, "check", "--text", text)
    assert r.returncode == 1 and r.stdout.strip() == "11 lines, at most 10"


def test_check_reads_backslash_n_as_a_line_break(ws):
    r = card(ws, "check", "--text", "Let me check\\nGym: 1/3")
    assert r.returncode == 1 and r.stdout.strip() == "opens with working notes"
