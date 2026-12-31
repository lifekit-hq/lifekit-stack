"""The morning brief's goal step (skills/lens-replies/goal_step.py, scripts/tracker-copy).

Intent: the owner's 31 Dec words, "I don't do anything towards this goal ... I just want somehow
our system to be proactive" (LIS-813's approved plan, part goal-step). A script, never the model,
picks the day's one step: Mon, Wed, Fri the problem leetcode-daily sends at 17:30; Tue, Thu the
oldest drafted, unsent application; Sat the next undone System Design Primer design; Sun none.

The days are the real ones of the first week of 2027 (4 Jan is a Monday). The LeetCode step is the
real daily.py over a learning page shaped as test_leetcode_daily's; the tracker copy is
tracker-copy.py's own output over a tracker laid out as career-ops writes it.
"""

# ruff: noqa: F401, F811 - the shared fixtures are imported, then named as arguments
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_leetcode_daily import DAILY, daily, vault

REPO = Path(__file__).resolve().parents[2]
STEP = REPO / "skills/lens-replies/goal_step.py"
COPY = REPO / "scripts/tracker-copy/tracker-copy.py"
MON, TUE, WED, THU, FRI, SAT, SUN = (f"2027-01-{d:02d}" for d in range(4, 11))

TRACKER = """# Applications Tracker

| # | Date | Company | Role | Score | Status | PDF | Report | Notes | URL |
|---|------|---------|------|-------|--------|-----|--------|-------|-----|
| 1 | 2026-11-05 | Stripe | Full-Stack Software Engineer, Communication Tools | 3.8/5 | Evaluated | ✅ | [001](../reports/001.md) | Consider; CV+cover prepared, nothing sent | [stripe.com](https://stripe.com) |
| 2 | 2026-11-05 | OpenAI | Software Engineer, Privacy Engineering | 3.5/5 | Discarded | ✅ | [002](../reports/002.md) | DROPPED BY OWNER | [ashby](https://x) |
| 3 | 2026-11-27 | SS&C Technologies | Software Engineer, Automation | 4.0/5 | Evaluated | ✅ | [003](../reports/003.md) | Apply; internal posting, deadline 2026-12-01; nothing sent |  |
| 5 | 2026-12-26 | MongoDB | Software Engineer 3, Search Developer | N/A | Evaluated | ❌ | — | imported; ready to send: CV and letter drafted (CAK-12) | [mongodb.com](https://m) |
| 6 | 2026-12-26 | Fin | Senior Product Engineer | N/A | Evaluated | ❌ | — | imported; ready to send: CV and letter drafted (CAK-12) | [greenhouse](https://g) |
| 7 | 2026-12-26 | Okta | Senior Engineer, Core Service Interfaces (Auth0) | N/A | Evaluated | ❌ | — | imported; ready to send: CV and letter drafted (CAK-12) | [okta.com](https://o) |
"""


@pytest.fixture
def state(tmp_path):
    root = tmp_path / "career"
    (root / "data").mkdir(parents=True)
    (root / "data/applications.md").write_text(TRACKER)
    out = tmp_path / "state"
    out.mkdir()
    return root, out


def copy(root: Path, out: Path, stamp: str | None = "2027-01-04T07:20:00Z") -> None:
    r = subprocess.run(
        [sys.executable, str(COPY), str(root), str(out / "career-tracker.json")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0, r.stderr
    if stamp:
        p = out / "career-tracker.json"
        d = json.loads(p.read_text())
        d["copied_at"] = stamp
        p.write_text(json.dumps(d))


def pick(vault, out: Path, day: str) -> dict:
    r = subprocess.run(
        [sys.executable, str(STEP), "pick", "--date", day],
        env={
            **os.environ,
            "GOAL_STEP_STATE": str(out),
            "GOAL_STEP_DAILY": str(DAILY),
            "LEARNING_VAULT": str(vault),
            "LEARNING_TODAY": day,
            "LEETCODE_TODAY": day,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_monday_wednesday_friday_name_the_problem_daily_py_would_send(vault, state):
    root, out = state
    first = daily(vault, "next", day=MON).stdout.splitlines()
    assert first[0] == "SEND"
    step = pick(vault, out, MON)
    assert step["kind"] == "leetcode"
    assert step["line"] == (
        f"**Step:** solve [{first[1]}]({first[2]}) by hand, sent again at 17:30 · reply solved"
    )
    assert "pattern" not in step["line"].lower()
    # Looking records nothing: the same problem is still the next one, and 17:30 still sends it.
    assert pick(vault, out, WED)["line"] == step["line"]
    assert (
        daily(vault, "next", "--record", day=MON).stdout.splitlines()[1:] == first[1:]
    )
    assert pick(vault, out, FRI)["kind"] == "leetcode"


def test_sunday_has_no_step(vault, state):
    assert pick(vault, state[1], SUN) == {
        "kind": "none",
        "line": None,
        "why": "Sunday has no step",
    }


def test_tuesday_names_mongodb_first_then_the_next_draft_after_it_is_sent(vault, state):
    root, out = state
    copy(root, out)
    step = pick(vault, out, TUE)
    assert (step["kind"], step["company"]) == ("application", "MongoDB")
    assert step["line"] == (
        "**Step:** send the MongoDB application, Software Engineer 3, Search Developer: "
        "CV and letter ready · reply send"
    )
    # A missed step repeats on the next application day.
    copy(root, out, stamp="2027-01-07T07:20:00Z")
    assert pick(vault, out, THU)["line"] == step["line"]
    (root / "data/applications.md").write_text(
        TRACKER.replace(
            "| MongoDB | Software Engineer 3, Search Developer | N/A | Evaluated",
            "| MongoDB | Software Engineer 3, Search Developer | N/A | Applied",
        )
    )
    copy(root, out, stamp="2027-01-07T07:30:00Z")
    assert pick(vault, out, THU)["company"] == "Fin"


def test_a_referral_skips_a_company_whose_deadline_has_passed(vault, state):
    # SS&C scores 4.0 but its deadline (2026-12-01, in its Notes) has passed, so the next scored
    # row, Stripe at 3.8, is the referral.
    root, out = state
    (root / "data/applications.md").write_text(
        TRACKER.replace("ready to send", "drafted")
    )
    copy(root, out)
    rows = json.loads((out / "career-tracker.json").read_text())["rows"]
    assert [r["deadline"] for r in rows if r["company"] == "SS&C Technologies"] == [
        "2026-12-01"
    ]
    step = pick(vault, out, TUE)
    assert (step["kind"], step["company"]) == ("referral", "Stripe")
    assert step["line"].startswith("**Step:** ask someone for a referral at Stripe (")


def test_a_deadline_on_the_step_day_is_still_open(vault, state):
    # A deadline is the last day a posting is open: on that day the company is still eligible.
    root, out = state
    (root / "data/applications.md").write_text(
        TRACKER.replace("ready to send", "drafted").replace(
            "deadline 2026-12-01", "deadline 2027-01-05"
        )
    )
    copy(root, out)
    step = pick(vault, out, TUE)
    assert (step["kind"], step["company"]) == ("referral", "SS&C Technologies")


def test_a_missing_or_old_tracker_copy_names_no_application(vault, state):
    root, out = state
    assert pick(vault, out, TUE)["line"] is None
    copy(root, out, stamp="2027-01-01T07:20:00Z")
    old = pick(vault, out, TUE)
    assert old["line"] is None and "over 36 hours old" in old["why"]


def test_the_copy_keeps_company_and_role_only(state):
    root, out = state
    copy(root, out)
    text = (out / "career-tracker.json").read_text()
    for private in ("CV and letter", "stripe.com", "001.md", "Consider"):
        assert private not in text


def test_saturday_walks_the_primers_eight_designs_from_pastebin(vault, state):
    root, out = state
    step = pick(vault, out, SAT)
    assert step["kind"] == "design"
    assert step["line"].startswith("**Step:** design Pastebin.com (or Bit.ly) (")
    assert (
        "CC BY 4.0" in step["line"]
        and "solutions/system_design/pastebin/README.md" in step["line"]
    )
    for expected in (
        "twitter",
        "web_crawler",
        "mint",
        "social_graph",
        "query_cache",
        "sales_rank",
        "scaling_aws",
    ):
        r = subprocess.run(
            [sys.executable, str(STEP), "done-design"],
            env={**os.environ, "GOAL_STEP_STATE": str(out)},
            capture_output=True,
            text=True,
        )
        assert r.returncode == 0, r.stderr
        assert expected in pick(vault, out, SAT)["line"]
    subprocess.run(
        [sys.executable, str(STEP), "done-design"],
        env={**os.environ, "GOAL_STEP_STATE": str(out)},
        check=True,
    )
    assert pick(vault, out, SAT)["why"] == "all eight designs are done"
