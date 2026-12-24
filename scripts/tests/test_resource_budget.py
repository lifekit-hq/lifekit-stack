"""docs/resource-budget.md: its budgets table, its hand-kept totals, and the
Box dashboard panel that draws each budget as a threshold.

The doc's table is the one place a budget is written. The `Box at a glance`
dashboard's "Memory by group vs budget" panel turns each group's bar red at
that group's budget, so this file holds the panel's per-group thresholds to
the doc's rows, and the group names to the `lifekit:group_memory_bytes`
recording rule the panel reads. No network.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts/lib"))
BUDGET_DOC = REPO / "docs/resource-budget.md"
BOX = REPO / "compose/observability/grafana/provisioning/dashboards/lifekit/box.json"
PROM_RULES = REPO / "compose/observability/prometheus/rules.yml"
GIB = 1024**3
PANEL_TITLE = "Memory by group vs budget (30-minute average)"
# Series the recording rule holds with no budget row: the crew's own sessions
# and containers take what the budgets leave and never alert.
UNBUDGETED = {"crew sessions", "crew containers"}


def parse_budgets(text: str, heading: str = "The budgets") -> dict[str, float]:
    """Group name (lower case) -> budget in GiB, from the table under `## heading`.

    The `Sum` and `Total` rows are skipped: they are derived, not a group's
    budget (`test_the_doc_totals_match_the_rows_they_sum` checks them), and so
    are rows whose budget is the word `none` (the crew).
    """
    budgets: dict[str, float] = {}
    in_table = False
    for line in text.splitlines():
        if line.startswith("## "):
            in_table = line.strip() == f"## {heading}"
            continue
        if not in_table or not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 2:
            continue
        name = cells[0].strip("*").strip()
        try:
            value = float(cells[1].strip("*"))
        except ValueError:
            continue  # header, separator, prose
        if name.lower() in ("sum", "total"):
            continue
        budgets[name.lower()] = value
    return budgets


def doc_table_totals(text):
    """The budgets table's `Sum` and `Total` rows, every occurrence of each."""
    totals = {}
    in_table = False
    for line in text.splitlines():
        if line.startswith("## "):
            in_table = line.strip() == "## The budgets"
            continue
        if not in_table or not line.startswith("|"):
            continue
        cells = [
            c.strip().strip("*").strip() for c in line.strip().strip("|").split("|")
        ]
        if len(cells) < 2 or cells[0].lower() not in ("sum", "total"):
            continue
        # Every occurrence, not the last: assigning would let a stale duplicate
        # row sit above the right one unnoticed.
        totals.setdefault(cells[0].lower(), []).append(float(cells[1]))
    return totals


# The opening paragraph restates the sum and what is left of the RAM in prose,
# where no parser looks. Anchored on the sentence, so a reword has to re-confirm
# the numbers.
INTRO_SUM = re.compile(r"budgets sum to \*\*([\d.]+) GiB\*\*")
INTRO_CREW = re.compile(r"the other \*\*([\d.]+) GiB\*\* of the ([\d.]+)\s+GiB")


def budgets():
    return parse_budgets(BUDGET_DOC.read_text())


def budget_panel():
    d = json.loads(BOX.read_text())
    (panel,) = [p for p in d["panels"] if p.get("title") == PANEL_TITLE]
    return panel


def panel_thresholds():
    """Override display name -> its threshold steps."""
    out = {}
    for o in budget_panel()["fieldConfig"]["overrides"]:
        assert o["matcher"]["id"] == "byName"
        (prop,) = [p for p in o["properties"] if p["id"] == "thresholds"]
        out[o["matcher"]["options"]] = prop["value"]["steps"]
    return out


def recorded_group_names():
    """The `name` label of each `lifekit:group_memory_bytes` branch."""
    yaml = pytest.importorskip("yaml")
    rules = yaml.safe_load(PROM_RULES.read_text())
    (expr,) = [
        r["expr"]
        for g in rules["groups"]
        for r in g["rules"]
        if r.get("record") == "lifekit:group_memory_bytes"
    ]
    return set(re.findall(r'"name", "([^"]+)"', expr))


def test_real_doc_parses_every_group():
    b = budgets()
    assert b["openclaw"] == 3.5
    assert "sum" not in b and "total" not in b
    assert not UNBUDGETED & set(b)


def test_only_the_budgets_table_is_read():
    text = "## Other\n| a | 9 |\n## The budgets\n| Group | Budget |\n| --- | --- |\n| x | 2 |\n"
    assert parse_budgets(text) == {"x": 2.0}


def test_the_doc_totals_match_the_rows_they_sum():
    """`Sum` and the opening paragraph are hand-maintained.

    A new group is several edits (see the doc's "Changing a budget"), and the
    tests that tie its row to the dashboard and the recording rule all pass
    with the `Sum` row left stale - which is how the "budgets now total 17.95
    GiB" sentence went wrong before 2026-11-06. The crew's share of the RAM is
    what the sum leaves, so it is read from these numbers.
    """
    text = BUDGET_DOC.read_text()
    groups = round(sum(parse_budgets(text).values()), 2)

    stated = doc_table_totals(text)
    assert stated.get("sum") == [groups], (
        f"the `Sum` row(s) say {stated.get('sum')}; the group rows above it "
        f"add up to {groups} (one `Sum` row is expected)"
    )
    assert "total" not in stated, "no `Total` row: the crew holds the rest"

    # Everything before the table, so a second restatement further down the
    # prose is checked too - findall, not search.
    intro = text.split("## The budgets", 1)[0]
    sums = INTRO_SUM.findall(intro)
    crew = INTRO_CREW.findall(intro)
    assert sums and crew, (
        "no prose before the table states the sum and the crew's share in the "
        "form this test reads; re-anchor it on the reworded sentence rather "
        "than dropping the check"
    )
    assert [float(v) for v in sums] == [groups] * len(sums)
    ram = float(crew[0][1])
    assert [(float(c), float(r)) for c, r in crew] == [
        (round(ram - groups, 2), ram)
    ] * len(crew)


def test_every_budget_row_is_a_recorded_group():
    """A doc row with no recording-rule branch would have no bar to colour; a
    branch with no doc row and no place among the crew's would never be judged."""
    recorded = {n.lower() for n in recorded_group_names()}
    assert set(budgets()) == recorded - UNBUDGETED
    assert UNBUDGETED <= recorded


def test_box_dashboard_has_a_threshold_for_every_budget():
    """Each doc budget is its group's red threshold on the Box dashboard."""
    by_name = {n.lower(): n for n in recorded_group_names()}
    thresholds = panel_thresholds()
    expected = {by_name[n]: round(gib * GIB) for n, gib in budgets().items()}
    assert set(thresholds) == set(expected)
    for name, steps in thresholds.items():
        assert [s["color"] for s in steps] == ["green", "red"], name
        assert steps[0]["value"] is None, name
        assert steps[1]["value"] == expected[name], (
            f"{name}: threshold {steps[1]['value']} bytes, budget "
            f"{expected[name]} bytes (docs/resource-budget.md)"
        )


def test_budget_panel_reads_the_thirty_minute_group_average():
    # A budget is a 30-minute average (the doc's "What a budget is"), and the
    # override names match the series by the rule's `name` label.
    panel = budget_panel()
    assert panel["type"] == "bargauge"
    assert panel["fieldConfig"]["defaults"]["unit"] == "bytes"
    (target,) = panel["targets"]
    assert target["expr"] == "avg_over_time(lifekit:group_memory_bytes[30m])"
    assert target["legendFormat"] == "{{name}}"
    assert target["instant"] and not target["range"]


def test_the_generated_rules_are_current():
    """rules.yml is written by scripts/render-budget-rules.py from this doc and
    the project list, so a budget edited in one place cannot drift from it."""
    out = subprocess.run(
        [sys.executable, str(REPO / "scripts/render-budget-rules.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.returncode == 0, out.stderr


def test_the_budget_constants_in_the_rules_are_the_doc_budgets():
    yaml = pytest.importorskip("yaml")
    rules = yaml.safe_load(PROM_RULES.read_text())
    exprs = {r["record"]: r["expr"] for g in rules["groups"] for r in g["rules"]}
    for record, heading, label in (
        ("lifekit:group_memory_budget_bytes", "The budgets", "name"),
        ("lifekit:group_disk_budget_bytes", "Disk budgets", "group"),
    ):
        found = {
            name.lower(): int(value)
            for value, name in re.findall(
                rf'vector\((\d+)\), "{label}", "([^"]+)"', exprs[record]
            )
        }
        want = {
            n: round(gib * GIB)
            for n, gib in parse_budgets(BUDGET_DOC.read_text(), heading).items()
        }
        assert found == want, record


def test_every_disk_group_of_the_project_list_has_a_disk_budget():
    import deployed_projects

    disk = parse_budgets(BUDGET_DOC.read_text(), "Disk budgets")
    assert set(disk) == {p["disk_group"].lower() for p in deployed_projects.load()}
    assert disk["openclaw"] == 25 and disk["platform"] == 10
