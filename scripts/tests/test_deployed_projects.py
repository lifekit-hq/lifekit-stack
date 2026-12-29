"""scripts/lib/deployed-projects.json, the one list of deployed projects.

Three readers hold their own copy of the project names and must not drift from
it: the paging container alerts' declared-service matchers, the runbook's
production test and the memory recording rule (whose own freshness
test_resource_budget.py owns).
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts/lib"))
import deployed_projects  # noqa: E402

ALERTING = REPO / "compose/observability/grafana/provisioning/alerting"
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


def paging_container_selectors() -> dict[str, list[str]]:
    """Rule uid -> the label selector after each docker_container_* name in its
    queries, for every rule the Telegram policy pages (severity critical)."""
    out = {}
    for path in sorted(ALERTING.glob("rules*.yml")):
        for group in yaml.safe_load(path.read_text())["groups"]:
            for rule in group["rules"]:
                if rule["labels"].get("severity") != "critical":
                    continue
                exprs = [d["model"].get("expr", "") for d in rule["data"]]
                found = [
                    m[1]
                    for e in exprs
                    for m in re.finditer(r"\bdocker_container_\w+(\{[^}]*\})?", e)
                ]
                if found:
                    out[rule["uid"]] = found
    return out


def test_every_paging_container_rule_selects_declared_services_only():
    # Intent (SCR-589 audit): 68 of 71 critical container pages in a week came
    # from crew scratch and test containers; every paging rule reading
    # docker_container_* uses the one declared-service filter.
    selectors = paging_container_selectors()
    assert {
        "container-exited-abnormally",
        "container-stopped-or-vanished",
        "container-restarting",
        "container-restarting-slow",
        "container-unhealthy",
        "container-oom-killed",
    } <= set(selectors)
    want = "{" + deployed_projects.declared_service_selector() + "}"
    for uid, found in selectors.items():
        assert found == [want] * len(found), uid


def test_the_declared_service_selector_is_listed_compose_services_not_on_demand():
    projects = [
        {"project": "wger"},
        {"project": "openclaw", "on_demand_services": ["openclaw-cli"]},
    ]
    assert deployed_projects.declared_service_selector(projects) == (
        'project=~"wger|openclaw", oneoff="false", service!~"openclaw-cli"'
    )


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
DEPLOYED_ON_THEIR_OWN = ["wger", "learn-mcp", "memory-mcp", "reminder-bot", "bugsink"]


def test_every_project_deployed_on_its_own_has_a_deploy_entry():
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


def test_every_library_the_deploy_scripts_source_is_a_deploy_common_file():
    """A change to a sourced library must redeploy every deployed project; the list is
    what the workflows diff against."""
    sourced = set()
    for script in ("scripts/lib/deploy-common.sh", "scripts/deploy-project.sh"):
        for line in (REPO / script).read_text().splitlines():
            m = re.match(r'source .*/([\w.-]+\.sh)"$', line)
            if m:
                sourced.add(
                    next((REPO / "scripts/lib").glob(m.group(1)))
                    .relative_to(REPO)
                    .as_posix()
                )
    assert "scripts/lib/docker-inspect-listed.sh" in sourced
    listed = json.loads((REPO / "scripts/lib/deployed-projects.json").read_text())
    assert sourced <= set(listed["deploy_common_files"])
