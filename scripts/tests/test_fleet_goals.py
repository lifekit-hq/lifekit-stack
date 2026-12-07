"""fleet_status.py goal_outcomes: per ranked goal of the goals page, what landed
in the last 7 days in the owner's terms. A fake `gh` answers the PR and issue
reads; the ledgers, clip events, finance rows and jobs are fixtures."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DIR = REPO / "scripts/fleet-publisher"
NOW = 1_800_000_000
DAY = 86400
SINCE = NOW - 7 * DAY

_SPEC = importlib.util.spec_from_file_location("fleet_status", DIR / "fleet_status.py")
fleet_status = importlib.util.module_from_spec(_SPEC)
sys.modules["fleet_status_goals"] = fleet_status
_SPEC.loader.exec_module(fleet_status)

PAGE = """# Goals

## Current priority: interview prep, then finance

- **Finance.** Money questions answered.

## 1. A tidy box

## 2. Shipping side projects
"""

MAP = {
    "page": "system/goals.md",
    "days": 7,
    "machine": ["fleet-repo"],
    # Deliberately not in page order: rank comes from the page.
    "goals": [
        {
            "goal": "Side projects",
            "anchor": "## 2. Shipping side projects",
            "repos": ["shop"],
            "stores": ["clip-queue"],
            "classes": ["life"],
        },
        {
            "goal": "Interview prep",
            "anchor": "## Current priority: interview prep",
            "repos": ["drills"],
            "stores": [],
            "classes": [],
        },
        {
            "goal": "Finance",
            "anchor": "- **Finance.**",
            "repos": ["money"],
            "stores": ["finance-db"],
            "classes": ["finance"],
        },
        {"goal": "Tidy box", "anchor": "## 1. A tidy box"},
    ],
}

# The fake gh: `pr view <url> --json ...` answers PRS[url], `issue view <n> -R
# <slug> --json body` answers ISSUES["<slug>#<n>"]; each call is logged.
FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
with open(os.environ["GH_LOG"], "a") as f:
    f.write(json.dumps(argv) + "\\n")
data = json.load(open(os.environ["GH_DATA"]))
if argv[:2] == ["pr", "view"]:
    print(json.dumps(data["prs"][argv[2]]))
elif argv[:2] == ["issue", "view"]:
    print(json.dumps({"body": data["issues"][argv[4] + "#" + argv[2]]}))
else:
    sys.exit(2)
"""


def pull(repo, n, owner="o"):
    return f"https://github.com/{owner}/{repo}/pull/{n}"


def closes(*refs):
    return [
        {"number": n, "repository": {"name": repo, "owner": {"login": "o"}}}
        for repo, n in refs
    ]


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A vault with the goals page, the goal map, one home, and a fake gh."""
    vault = tmp_path / "vault"
    (vault / "system").mkdir(parents=True)
    (vault / "system/goals.md").write_text(PAGE)
    cfg = tmp_path / "goals.json"
    cfg.write_text(json.dumps(MAP))
    monkeypatch.setenv("FLEET_GOALS_CONFIG", str(cfg))
    home = tmp_path / "home"
    (home / "state").mkdir(parents=True)
    gh = tmp_path / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    monkeypatch.setenv("FLEET_GH", str(gh))
    monkeypatch.setenv("GH_LOG", str(tmp_path / "gh.log"))
    monkeypatch.setenv("GH_DATA", str(tmp_path / "gh.json"))

    class World:
        root = tmp_path

        def ledger(self, *events):
            (home / "state/fleet-ledger.jsonl").write_text(
                "".join(json.dumps(e) + "\n" for e in events) + "not json\n"
            )

        def github(self, prs=None, issues=None):
            (tmp_path / "gh.json").write_text(
                json.dumps({"prs": prs or {}, "issues": issues or {}})
            )

        def gh_calls(self):
            log = tmp_path / "gh.log"
            return (
                [json.loads(x) for x in log.read_text().splitlines()]
                if log.exists()
                else []
            )

        def run(self, sources=None, cache=None, pattern=None, deadline=None):
            errors: list[str] = []
            src = {
                "clip": None,
                "finance": None,
                "finance_source": {"read": True, "reason": None},
                "jobq": None,
                "jobq_source": {"read": True, "reason": None},
                **(sources or {}),
            }
            out, got = fleet_status.goal_outcomes(
                fleet_status.goals_config(errors),
                vault,
                [("home", str(home))],
                src,
                {} if cache is None else cache,
                NOW,
                fleet_status.time.monotonic() + 60 if deadline is None else deadline,
                pattern,
                errors,
            )
            return out, got, errors

    w = World()
    w.ledger()
    w.github()
    return w


def by_goal(out):
    return {g["goal"]: g for g in out}


def test_every_goal_is_listed_in_page_rank_with_zero_when_nothing_landed(world):
    out, sources, errors = world.run()
    assert [g["goal"] for g in out] == [
        "Interview prep",
        "Finance",
        "Tidy box",
        "Side projects",
    ]
    for g in out:
        assert g == {
            "goal": g["goal"],
            "outcomes": [],
            "landed_count": 0,
            "since": SINCE,
        }
    assert sources["pr"] == {"read": True, "reason": None}
    assert sources["clip"] == {"read": False, "reason": "no clip events.jsonl"}
    assert errors == []


def test_a_goal_the_page_dropped_is_left_out_and_an_unmapped_heading_named(world):
    page = world.root / "vault/system/goals.md"
    page.write_text(
        PAGE.replace("## 1. A tidy box", "## 1. A different box")
        + "\n## 3. Something new\n"
    )
    out, _, errors = world.run()
    assert [g["goal"] for g in out] == ["Interview prep", "Finance", "Side projects"]
    assert "goal 'Tidy box' is not on the goals page: left out" in errors
    assert "goals page heading '## 1. A different box' has no goal map entry" in errors
    assert "goals page heading '## 3. Something new' has no goal map entry" in errors


def test_an_unreadable_goals_page_keeps_the_map_order(world):
    (world.root / "vault/system/goals.md").unlink()
    out, sources, errors = world.run()
    assert [g["goal"] for g in out] == [g["goal"] for g in MAP["goals"]]
    assert errors == []
    assert sources["page"]["read"] is False


@pytest.mark.parametrize(
    "change",
    [
        lambda m: m.update(goals=[]),
        lambda m: m["goals"][0].update(repos=["fleet-repo"]),  # a machine repo
        lambda m: m["goals"][1].update(repos=["shop"]),  # one repo, two goals
        lambda m: m["goals"][2].update(stores=["clip-queue"]),
        lambda m: m.update(days=0),
        lambda m: m["goals"][3].pop("anchor"),
    ],
)
def test_a_bad_goal_map_publishes_no_goal_outcomes(world, change):
    bad = json.loads(json.dumps(MAP))
    change(bad)
    (world.root / "goals.json").write_text(json.dumps(bad))
    out, sources, errors = world.run()
    assert (out, sources) == (None, None)
    assert errors == ["goal map goals.json unreadable: goal_outcomes not published"]


def test_the_shipped_goal_map_is_valid_and_maps_no_machine_repo(monkeypatch):
    monkeypatch.delenv("FLEET_GOALS_CONFIG", raising=False)
    errors: list[str] = []
    cfg = fleet_status.goals_config(errors)
    assert errors == [] and cfg is not None
    assert {"lifekit-stack", "fleet-policy", "memory", "firstmate"} <= set(
        cfg["machine"]
    )
    assert cfg["days"] == 7


def test_a_merged_pr_counts_by_its_issues_done_when(world):
    done = pull("drills", 1)
    world.ledger(
        {"ts": NOW - DAY, "event": "task.merged", "task": "a", "pr": done},
        # Closes two issues; the first without a Done when is passed over.
        {
            "ts": NOW - 2 * DAY,
            "event": "task.merged",
            "task": "b",
            "pr": pull("money", 2),
        },
        # An issue without a Done when is no outcome.
        {"ts": NOW - DAY, "event": "task.merged", "task": "c", "pr": pull("drills", 3)},
        # The machine's own repo and an unmapped repo are never looked up.
        {
            "ts": NOW - DAY,
            "event": "task.merged",
            "task": "d",
            "pr": pull("fleet-repo", 4),
        },
        {
            "ts": NOW - DAY,
            "event": "task.merged",
            "task": "e",
            "pr": pull("elsewhere", 5),
        },
        # Older than the window.
        {"ts": SINCE - 1, "event": "task.merged", "task": "f", "pr": pull("drills", 6)},
        {"ts": NOW - DAY, "event": "task.status", "task": "g", "pr": pull("drills", 7)},
    )
    merged = "2027-01-14T08:00:00Z"
    world.github(
        prs={
            done: {
                "mergedAt": merged,
                "closingIssuesReferences": closes(("drills", 10)),
            },
            pull("money", 2): {
                "mergedAt": merged,
                "closingIssuesReferences": closes(("money", 20), ("money", 21)),
            },
            pull("drills", 3): {
                "mergedAt": merged,
                "closingIssuesReferences": closes(("drills", 30)),
            },
        },
        issues={
            "o/drills#10": "Why.\n\n**Done when:** two mock interviews are booked.\n",
            "o/money#20": "No criteria here.",
            "o/money#21": "## Done when\n\n- The budget sheet balances.\n- [x] Rent is paid.\n\n## Notes\n- not this",
            "o/drills#30": "Acceptance: something else.",
        },
    )
    cache: dict = {}
    out, sources, errors = world.run(cache=cache)
    goals = by_goal(out)
    at = fleet_status.parse_time(merged)
    assert goals["Interview prep"]["outcomes"] == [
        {"text": "two mock interviews are booked.", "kind": "pr", "ref": done, "at": at}
    ]
    assert goals["Finance"]["outcomes"] == [
        {
            "text": "The budget sheet balances.; Rent is paid.",
            "kind": "pr",
            "ref": pull("money", 2),
            "at": at,
        }
    ]
    assert goals["Interview prep"]["landed_count"] == 1
    assert goals["Side projects"]["landed_count"] == 0
    assert sources["pr"] == {"read": True, "reason": None} and errors == []
    looked_up = {c[2] for c in world.gh_calls() if c[:2] == ["pr", "view"]}
    assert looked_up == {done, pull("money", 2), pull("drills", 3)}
    # A merged PR is answered from the cache from then on.
    before = len(world.gh_calls())
    again, _, _ = world.run(cache=cache)
    assert again == out and len(world.gh_calls()) == before


def test_without_gh_the_pr_source_says_so(world, monkeypatch):
    monkeypatch.setenv("FLEET_GH", "")
    world.ledger(
        {"ts": NOW - DAY, "event": "task.merged", "task": "a", "pr": pull("shop", 1)}
    )
    out, sources, errors = world.run()
    assert by_goal(out)["Side projects"]["landed_count"] == 0
    assert sources["pr"] == {"read": False, "reason": "FLEET_GH is empty"}
    assert errors == []


def test_a_failing_gh_is_an_error_line_and_an_unread_source(world):
    world.ledger(
        {"ts": NOW - DAY, "event": "task.merged", "task": "a", "pr": pull("shop", 1)}
    )
    out, sources, errors = world.run()  # gh has no answer for the PR: it fails
    assert by_goal(out)["Side projects"]["landed_count"] == 0
    assert sources["pr"] == {"read": False, "reason": "1 PR(s) unread"}
    assert errors == ["1 goal PR(s) unread: gh failed or ran out of time"]


def test_no_goal_pr_is_read_once_the_run_deadline_has_passed(world):
    world.ledger(
        {"ts": NOW - DAY, "event": "task.merged", "task": "a", "pr": pull("shop", 1)}
    )
    world.github(
        prs={
            pull("shop", 1): {
                "mergedAt": "2027-01-14T08:00:00Z",
                "closingIssuesReferences": closes(("shop", 10)),
            }
        },
        issues={"o/shop#10": "Done when: the shop opens."},
    )
    late = fleet_status.time.monotonic()
    out, sources, errors = world.run(deadline=late)
    assert world.gh_calls() == []
    assert by_goal(out)["Side projects"]["landed_count"] == 0
    assert sources["pr"] == {"read": False, "reason": "1 PR(s) unread"}
    assert errors == ["1 goal PR(s) unread: gh failed or ran out of time"]
    out, sources, errors = world.run()
    assert by_goal(out)["Side projects"]["landed_count"] == 1
    assert errors == []


def test_cached_prs_from_before_the_window_are_dropped(world):
    fresh = {"merged_at": NOW - DAY, "issue": None, "done_when": None, "as_of": NOW}
    cache = {
        pull("shop", 1): {**fresh, "merged_at": SINCE - 1},
        pull("shop", 2): fresh,
        pull("shop", 3): {**fresh, "merged_at": None, "as_of": SINCE - 1},
        pull("shop", 4): {**fresh, "merged_at": None, "as_of": NOW},
    }
    world.run(cache=cache)
    assert set(cache) == {pull("shop", 2), pull("shop", 4)}


def test_an_outcome_holding_a_credential_is_withheld_and_not_counted(world):
    world.ledger(
        {"ts": NOW - DAY, "event": "task.merged", "task": "a", "pr": pull("money", 1)}
    )
    world.github(
        prs={
            pull("money", 1): {
                "mergedAt": "2027-01-14T08:00:00Z",
                "closingIssuesReferences": closes(("money", 10)),
            }
        },
        issues={"o/money#10": "Done when: gitleaks rejects tskey-abc123 in a diff."},
    )
    finance = [
        {
            "kind": "decision",
            "id": "thesis-revision/r1",
            "title": "CBRS: thesis promote confirmed",
            "since": NOW - DAY,
        }
    ]
    out, _, errors = world.run(
        {"finance": finance}, pattern=fleet_status.re.compile(r"tskey-[A-Za-z0-9]+")
    )
    fin = by_goal(out)["Finance"]
    assert fin["landed_count"] == 1
    assert [o["text"] for o in fin["outcomes"]] == ["CBRS: thesis promote confirmed"]
    assert "tskey-" not in json.dumps(out)
    assert errors == [
        "1 goal outcome(s) withheld: they look like they hold a credential"
    ]


def test_clips_finance_decisions_and_finished_jobs_are_outcomes(world):
    def iso(t):
        return fleet_status.dt.datetime.fromtimestamp(
            t, fleet_status.dt.UTC
        ).isoformat()

    clip = [
        {
            "at": iso(NOW - 3600),
            "channel": "cosmos",
            "kind": "published",
            "clip": "c1",
            "url": "https://youtu.be/x",
            "privacy": "private",
            "publish_at": iso(NOW + DAY),
        },
        {
            "at": iso(NOW - 5400),
            "channel": "mind",
            "kind": "published",
            "clip": "c5",
            "privacy": "private",
        },
        {
            "at": iso(NOW - 7200),
            "channel": "mind",
            "kind": "published",
            "clip": "c2",
            "privacy": "public",
        },
        {"at": iso(NOW - 60), "channel": "cosmos", "kind": "judged", "clip": "c3"},
        {"at": iso(SINCE - 60), "channel": "cosmos", "kind": "published", "clip": "c4"},
    ]
    finance = [
        {
            "kind": "decision",
            "id": "thesis-revision/r1",
            "title": "CBRS: thesis promote confirmed",
            "since": NOW - DAY,
        },
        {
            "kind": "decision",
            "id": "recommendation/r0",
            "title": "old",
            "since": SINCE - 1,
        },
        {"kind": "alert", "id": "a1", "title": "an open item", "since": NOW},
    ]

    def job(ref, **f):
        return {"id": f"jobq:{ref}", "store": "jobq", "ref": ref, **f}

    jobs = {
        "jobs": [
            job(
                "j1",
                stage="done",
                state="completed",
                **{"class": "finance"},
                acceptance="Taxes filed",
                finished_at=NOW - 600,
            ),
            job(
                "j2",
                stage="done",
                state="completed",
                **{"class": "life"},
                acceptance=None,
                finished_at=NOW - 600,
            ),
            job(
                "j3",
                stage="done",
                state="failed",
                **{"class": "life"},
                acceptance="Gave up",
                finished_at=NOW - 600,
            ),
            job("j4", stage="running", **{"class": "life"}, acceptance="Not yet"),
        ]
    }
    out, sources, errors = world.run({"clip": clip, "finance": finance, "jobq": jobs})
    goals = by_goal(out)
    side = goals["Side projects"]
    assert side["landed_count"] == 3
    assert side["outcomes"] == [
        {
            "text": f"cosmos clip published, public {iso(NOW + DAY)[:10]}",
            "kind": "clip",
            "ref": "https://youtu.be/x",
            "at": NOW - 3600,
        },
        {
            "text": "mind clip published, private",
            "kind": "clip",
            "ref": "c5",
            "at": NOW - 5400,
        },
        {"text": "mind clip published", "kind": "clip", "ref": "c2", "at": NOW - 7200},
    ]
    fin = goals["Finance"]
    assert fin["landed_count"] == 2
    kinds = [(o["kind"], o["text"]) for o in fin["outcomes"]]
    assert kinds == [
        ("item", "Taxes filed"),
        ("finance", "CBRS: thesis promote confirmed"),
    ]
    assert fin["outcomes"][0]["ref"] == "j1"
    assert sources["clip"] == {"read": True, "reason": None}
    assert errors == []


def test_landed_count_counts_beyond_the_shown_outcomes(world):
    def iso(t):
        return fleet_status.dt.datetime.fromtimestamp(
            t, fleet_status.dt.UTC
        ).isoformat()

    clip = [
        {
            "at": iso(NOW - i * 60),
            "channel": "cosmos",
            "kind": "published",
            "clip": f"c{i}",
        }
        for i in range(1, fleet_status.GOAL_SHOWN + 6)
    ]
    out, _, _ = world.run({"clip": clip})
    side = by_goal(out)["Side projects"]
    assert side["landed_count"] == fleet_status.GOAL_SHOWN + 5
    assert len(side["outcomes"]) == fleet_status.GOAL_SHOWN
    assert side["outcomes"][0]["ref"] == "c1"  # newest first


@pytest.mark.parametrize(
    ("body", "want"),
    [
        ("Done when: it ships.", "it ships."),
        ("**Done when:**\n- a\n- b\n\nAfter.", "a; b"),
        ("### Done when\n\n1. one\n2) two\n---\n- no", "one; two"),
        ("> Done when the tests pass", "the tests pass"),
        ("Done when:\nThe page renders.\nmore", "The page renders."),
        ("Nothing to see.", None),
        ("Done when:\n\n## Next", None),
        (None, None),
    ],
)
def test_done_when_is_read_as_one_line(body, want):
    assert fleet_status.done_when(body) == want
