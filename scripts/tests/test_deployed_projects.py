"""scripts/lib/deployed-projects.json, the one list of deployed projects.

Three readers hold their own copy of the project names and must not drift from
it: the stopped-container alert's regex, the runbook's production test and the
memory recording rule (whose own freshness test_resource_budget.py owns).
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts/lib"))
import deployed_projects  # noqa: E402

ALERTS = REPO / "compose/observability/grafana/provisioning/alerting/rules.yml"
RUNBOOK = REPO / "docs/runbook.md"
# Named in the task that filed the list: these were missing from the stopped
# alert, and xui is gone from the box.
MISSED_BEFORE = {
    "finance-sentry",
    "basket",
    "backstage",
    "identity",
    "edge",
    "wger",
    "learn-mcp",
    "reminder-bot",
}


def stopped_alert_expr() -> str:
    doc = yaml.safe_load(ALERTS.read_text())
    (rule,) = [
        r
        for g in doc["groups"]
        for r in g["rules"]
        if r["uid"] == "container-stopped-or-vanished"
    ]
    return rule["data"][0]["model"]["expr"]


def test_the_list_holds_every_project_the_stopped_alert_missed_and_not_xui():
    names = set(deployed_projects.project_names())
    assert MISSED_BEFORE <= names
    assert {"compose", "openclaw", "dashboard"} <= names
    assert "xui" not in names


def test_a_project_is_listed_once(tmp_path):
    duplicated = tmp_path / "p.json"
    duplicated.write_text('{"projects": [{"project": "a"}, {"project": "a"}]}')
    with pytest.raises(ValueError, match="twice"):
        deployed_projects.load(duplicated)


def test_every_project_filter_of_the_stopped_alert_is_the_list():
    regexes = set(re.findall(r'project=~"([^"]+)"', stopped_alert_expr()))
    assert regexes == {deployed_projects.project_regex()}


def test_the_runbook_production_test_names_every_listed_project():
    (sentence,) = re.findall(
        r"compose project label is one of `([^`]+)`", RUNBOOK.read_text()
    )
    assert set(deployed_projects.project_names()) <= set(sentence.split())
    assert "xui" not in sentence.split()


# The project deploys (scripts/deploy-project.sh) read the same file's "deploys".
# Intent: "Each project's compose file and file list come from LIS-304's
# deployed-project list; learn-mcp's list includes skills/learning-record and
# compose/mcp-gate, memory-mcp's the shared gate."
DEPLOYED_ON_THEIR_OWN = ["wger", "learn-mcp", "memory-mcp", "reminder-bot"]


def test_the_four_projects_each_have_a_deploy_entry():
    assert list(deployed_projects.deploys()) == DEPLOYED_ON_THEIR_OWN


@pytest.mark.parametrize("project", DEPLOYED_ON_THEIR_OWN)
def test_a_deploy_entry_names_a_compose_file_and_files_that_exist(project):
    entry = deployed_projects.deploys()[project]
    assert (REPO / entry["compose_file"]).is_file()
    for path in deployed_projects.deploy_files(project):
        assert (REPO / path).exists(), path
    assert (REPO / ".github/workflows" / entry["workflow"]).is_file()


@pytest.mark.parametrize("project", DEPLOYED_ON_THEIR_OWN)
def test_the_compose_file_of_the_list_is_the_one_the_helpers_default_to(project):
    helper = (REPO / "scripts/lib/deploy-common.sh").read_text()
    var = project.upper().replace("-", "_") + "_COMPOSE_FILE"
    (default,) = re.findall(rf'^{var}="\$\{{REPO_DIR\}}/([^"]+)"', helper, re.M)
    assert default == deployed_projects.deploys()[project]["compose_file"]


def test_the_gate_and_the_learning_record_are_in_the_files_that_use_them():
    files = {p: deployed_projects.deploy_files(p) for p in DEPLOYED_ON_THEIR_OWN}
    assert {"skills/learning-record", "compose/mcp-gate"} <= set(files["learn-mcp"])
    assert "compose/mcp-gate" in files["memory-mcp"]
    assert "scripts/reminder-bot" in files["reminder-bot"]
    assert "compose/mcp-gate" not in files["wger"]


def test_a_project_without_a_deploy_entry_is_refused_by_the_command_line():
    r = subprocess.run(
        [
            sys.executable,
            str(REPO / "scripts/lib/deployed_projects.py"),
            "files",
            "nope",
        ],
        capture_output=True,
        text=True,
    )
    assert r.returncode != 0
    assert "no entry under deploys" in r.stderr


def test_the_readme_names_every_separately_deployed_project(tmp_path):
    """check-doc-drift.sh, run on a copy whose README forgets one of them."""
    for rel in (
        "scripts/check-doc-drift.sh",
        "scripts/lib/deployed_projects.py",
        "scripts/lib/deployed-projects.json",
        "compose/docker-compose.yml",
        "README.md",
    ):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, tmp_path / rel)
    run = lambda: subprocess.run(  # noqa: E731
        ["bash", str(tmp_path / "scripts/check-doc-drift.sh")],
        capture_output=True,
        text=True,
    )
    assert run().returncode == 0
    readme = tmp_path / "README.md"
    readme.write_text(readme.read_text().replace("`memory-mcp`", "memory-mcp"))
    r = run()
    assert r.returncode == 1
    assert "`memory-mcp`" in r.stderr
