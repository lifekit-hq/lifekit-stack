"""The four project deploy workflows and the script that decides whether one deploys.

Intent (the task that split wger, learn-mcp, memory-mcp and reminder-bot out of deploy.yml):
"One reusable workflow, called by four thin workflows: after CI passes on main, a
GitHub-hosted job diffs the project's files against its own workflow's last green run; only
when they changed does the lifekit-vps runner deploy it; workflow_dispatch always deploys.
Each workflow keeps today's superseded-run skip and log masking, in its own concurrency
group." The diff is run against a scratch git history with a stand-in `gh`; the workflow
files are read as the YAML GitHub reads. GitHub's own scheduler is not exercised.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

from test_deploy_openclaw import commit, git, stub  # noqa: E402
from test_runner_lanes import DEPLOY_LANE  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO / ".github/workflows"
LISTED = json.loads((REPO / "scripts/lib/deployed-projects.json").read_text())
PROJECTS = ["wger", "learn-mcp", "memory-mcp", "bugsink", "reminder-bot"]
REUSABLE = yaml.safe_load((WORKFLOWS / "deploy-project.yml").read_text())
PLATFORM = yaml.safe_load((WORKFLOWS / "deploy.yml").read_text())


def triggers(doc):
    # PyYAML reads the bare key `on` as True.
    return doc.get("on", doc.get(True))


def sed_script(doc, job, step_name):
    step = next(s for s in doc["jobs"][job]["steps"] if s.get("name") == step_name)
    return step["run"]


@pytest.mark.parametrize("project", PROJECTS)
def test_each_project_has_a_thin_workflow_of_its_own_calling_the_reusable_one(project):
    name = f"deploy-{project}.yml"
    doc = yaml.safe_load((WORKFLOWS / name).read_text())
    assert triggers(doc)["workflow_run"] == {
        "workflows": ["CI"],
        "types": ["completed"],
        "branches": ["main"],
    }
    assert "workflow_dispatch" in triggers(doc)
    (job,) = doc["jobs"].values()
    assert job["uses"] == "./.github/workflows/deploy-project.yml"
    assert job["with"] == {"project": project, "workflow": name}
    assert LISTED["deploys"][project]["workflow"] == name
    # The cancel of a superseded run is the only write the token needs.
    assert job["permissions"] == {"actions": "write", "contents": "read"}
    assert f".github/workflows/{name}" in LISTED["deploys"][project]["files"]


def test_the_four_workflows_share_no_concurrency_group_and_none_with_the_platform():
    group = REUSABLE["jobs"]["deploy"]["concurrency"]
    assert group["cancel-in-progress"] is False
    template = group["group"]
    assert "${{ inputs.project }}" in template
    groups = {template.replace("${{ inputs.project }}", p) for p in PROJECTS}
    assert len(groups) == len(PROJECTS)
    assert PLATFORM["jobs"]["deploy"]["concurrency"]["group"] not in groups


def test_the_diff_runs_on_a_github_hosted_runner_and_only_the_deploy_on_the_vps():
    assert REUSABLE["jobs"]["changes"]["runs-on"] == "ubuntu-latest"
    assert REUSABLE["jobs"]["deploy"]["runs-on"] == DEPLOY_LANE
    assert REUSABLE["jobs"]["deploy"]["needs"] == "changes"
    assert REUSABLE["jobs"]["deploy"]["if"] == "needs.changes.outputs.deploy == 'true'"


def gate(**event):
    """Evaluate the `changes` job's `if:` for one event, as GitHub would."""
    expr = str(REUSABLE["jobs"]["changes"]["if"]).strip()
    expr = expr.removeprefix("${{").removesuffix("}}").strip()
    py = re.sub(r"github\.event\.workflow_run\.(\w+)", r"run['\1']", expr)
    py = py.replace("github.event_name", "event_name").replace("github.ref", "ref")
    py = py.replace("&&", " and ").replace("||", " or ")
    run = {
        "conclusion": None,
        "head_branch": None,
        "event": None,
        **event.pop("run", {}),
    }
    scope = {
        "event_name": "workflow_run",
        "ref": "refs/heads/main",
        "run": run,
        **event,
    }
    return bool(eval(py, {"__builtins__": {}}, scope))  # noqa: S307 - trusted workflow text


@pytest.mark.parametrize(
    ("event", "deploys"),
    [
        (
            {"run": {"conclusion": "success", "head_branch": "main", "event": "push"}},
            True,
        ),
        (
            {
                "run": {
                    "conclusion": "success",
                    "head_branch": "main",
                    "event": "workflow_dispatch",
                }
            },
            True,
        ),
        (
            {"run": {"conclusion": "failure", "head_branch": "main", "event": "push"}},
            False,
        ),
        (
            {
                "run": {
                    "conclusion": "success",
                    "head_branch": "release",
                    "event": "push",
                }
            },
            False,
        ),
        (
            {
                "run": {
                    "conclusion": "success",
                    "head_branch": "main",
                    "event": "schedule",
                }
            },
            False,
        ),
        ({"event_name": "workflow_dispatch", "ref": "refs/heads/main"}, True),
        ({"event_name": "workflow_dispatch", "ref": "refs/heads/topic"}, False),
    ],
)
def test_it_starts_only_for_a_passed_ci_run_on_main_or_a_dispatch_on_main(
    event, deploys
):
    assert gate(**event) is deploys


def test_the_log_mask_is_the_platform_deploys():
    mask = lambda doc, job, step: [  # noqa: E731
        line.strip().rstrip("\\").strip()
        for line in sed_script(doc, job, step).splitlines()
        if "-e '" in line
    ]
    assert mask(REUSABLE, "deploy", "Deploy") == mask(PLATFORM, "deploy", "Deploy")
    assert len(mask(REUSABLE, "deploy", "Deploy")) == 2


def test_the_deploy_step_masks_an_address_and_fails_when_the_deploy_fails(tmp_path):
    clone = tmp_path / "clone"
    (clone / "scripts").mkdir(parents=True)
    (clone / "scripts/deploy-project.sh").write_text(
        'echo "profile openai:jane.doe@mail.example.com for $1"; exit 3\n'
    )
    script = tmp_path / "step.sh"
    run = sed_script(REUSABLE, "deploy", "Deploy")
    assert run.count("/srv/lifekit-stack") == 1
    script.write_text(run.replace("/srv/lifekit-stack", str(clone)))
    r = subprocess.run(
        ["bash", "-e", str(script)],
        env={**os.environ, "PROJECT": "wger"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert "jane.doe" not in r.stdout
    assert "profile openai:<email> for wger" in r.stdout
    assert r.returncode == 3


def test_a_superseded_run_is_cancelled_so_the_next_diff_still_sees_its_change():
    deploy = REUSABLE["jobs"]["deploy"]
    assert deploy["outputs"]["superseded"] == "${{ steps.superseded.outputs.skip }}"
    step = next(s for s in deploy["steps"] if s.get("name") == "Deploy")
    assert step["if"] == "steps.superseded.outputs.skip != 'true'"
    cancel = REUSABLE["jobs"]["superseded"]
    assert cancel["needs"] == "deploy"
    assert cancel["if"] == "needs.deploy.outputs.superseded == 'true'"
    assert cancel["permissions"] == {"actions": "write"}
    assert "gh run cancel" in cancel["steps"][0]["run"]


# ── the diff ────────────────────────────────────────────────────────────────

DECIDER = REPO / "scripts/deploy-project-changed.sh"


@pytest.fixture
def history(tmp_path):
    repo = tmp_path / "repo"
    (repo / "scripts/lib").mkdir(parents=True)
    shutil.copy(DECIDER, repo / "scripts/deploy-project-changed.sh")
    for name in ("deployed_projects.py", "deployed-projects.json"):
        shutil.copy(REPO / "scripts/lib" / name, repo / "scripts/lib" / name)
    git(repo, "init", "-q", "-b", "main")
    commit(repo, "README.md")
    return repo


def decide(
    repo,
    project,
    *,
    green=None,
    mode="auto",
    head=None,
    tmp=None,
    title=None,
    run_head=None,
):
    """Run the decider with a `gh` whose last green run deployed `green`.

    Like GitHub, the stand-in answers `displayTitle` with the run's title (the
    caller's run-name, ending in the commit it deployed) and `headSha` with
    `run_head`: the main tip when the run was triggered, newer than `green`
    whenever a merge landed while CI ran.
    """
    tmp = tmp or repo.parent
    bin_dir = tmp / "bin"
    if title is None and green is not None:
        title = f"Deploy {project} {green}" if green else ""
    run_head = run_head or green or ""
    stub(
        bin_dir / "gh",
        '#!/bin/sh\ncase "$*" in\n'
        f'  *displayTitle*) echo "{title or ""}" ;;\n'
        f'  *headSha*) echo "{run_head}" ;;\n'
        "esac\n",
    )
    out = tmp / "github-output"
    out.write_text("")
    r = subprocess.run(
        ["bash", str(repo / "scripts/deploy-project-changed.sh")],
        cwd=repo,
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "PROJECT": project,
            "WORKFLOW": f"deploy-{project}.yml",
            "HEAD_SHA": head or git(repo, "rev-parse", "HEAD"),
            "MODE": mode,
            "GITHUB_OUTPUT": str(out),
            "GITHUB_REPOSITORY": "o/r",
        },
        capture_output=True,
        text=True,
        check=True,
    )
    values = dict(line.split("=", 1) for line in out.read_text().splitlines())
    return values["deploy"], values["reason"], r.stdout


@pytest.mark.parametrize(
    ("touched", "project", "deploys"),
    [
        ("compose/wger/docker-compose.yml", "wger", "true"),
        ("compose/wger/docker-compose.yml", "learn-mcp", "false"),
        ("compose/learn-mcp/server.py", "wger", "false"),
        ("skills/learning-record/record.py", "learn-mcp", "true"),
        ("compose/mcp-gate/gate.py", "learn-mcp", "true"),
        ("compose/mcp-gate/gate.py", "memory-mcp", "true"),
        ("compose/mcp-gate/gate.py", "reminder-bot", "false"),
        ("scripts/reminder-bot/PIN", "reminder-bot", "true"),
        ("scripts/reminder-bot/PIN", "wger", "false"),
        ("scripts/check-wger-powersync.py", "wger", "true"),
        ("scripts/health/manifest.yaml", "wger", "true"),
        ("scripts/deploy-project.sh", "memory-mcp", "true"),
        ("scripts/lib/deploy-common.sh", "reminder-bot", "true"),
        ("docs/runbook.md", "wger", "false"),
        ("scripts/deploy.sh", "wger", "false"),
        ("compose/openclaw/docker-compose.yml", "learn-mcp", "false"),
    ],
)
def test_a_project_deploys_only_when_one_of_its_files_changed_since_its_last_green_run(
    history, touched, project, deploys
):
    green = git(history, "rev-parse", "HEAD")
    commit(history, "docs/unrelated.md")
    commit(history, touched)
    verdict, reason, _ = decide(history, project, green=green)
    assert verdict == deploys, reason


def test_a_change_before_the_last_green_run_is_not_deployed_again(history):
    commit(history, "compose/wger/docker-compose.yml")
    green = commit(history, "docs/unrelated.md")
    commit(history, "docs/another.md")
    assert decide(history, "wger", green=green)[0] == "false"


def test_a_change_from_a_run_that_never_went_green_is_still_inside_the_next_diff(
    history,
):
    """A failed or superseded run is not the last green one, so its change counts."""
    green = git(history, "rev-parse", "HEAD")
    commit(history, "compose/wger/docker-compose.yml")  # its run failed
    commit(history, "docs/unrelated.md")  # the next run, nothing of wger's changed
    assert decide(history, "wger", green=green)[0] == "true"


def test_a_dispatch_always_deploys(history):
    green = git(history, "rev-parse", "HEAD")
    assert decide(history, "wger", green=green, mode="always")[0] == "true"


def test_with_no_green_run_yet_it_deploys(history):
    assert decide(history, "wger", green="")[0] == "true"


def test_a_last_green_commit_that_is_not_an_ancestor_deploys(history):
    green = git(history, "rev-parse", "HEAD")
    git(history, "checkout", "-q", "-b", "other", "HEAD~0")
    git(history, "reset", "-q", "--hard", "HEAD")
    sibling = commit(history, "docs/other.md")
    git(history, "checkout", "-q", "main")
    commit(history, "docs/main.md")
    assert decide(history, "wger", green=sibling)[0] == "true"
    assert green  # the common base exists; only the sibling is not an ancestor


def test_a_green_commit_missing_from_the_checkout_deploys(history):
    assert decide(history, "wger", green="0" * 40)[0] == "true"


def test_the_base_is_the_commit_a_run_deployed_not_the_tip_it_was_triggered_at(history):
    """A run triggered by CI records main's tip (headSha), newer than what it deployed."""
    deployed = git(history, "rev-parse", "HEAD")
    commit(history, "compose/wger/docker-compose.yml")  # merged while CI ran
    tip = commit(history, "docs/unrelated.md")  # main's tip when that run started
    assert decide(history, "wger", green=deployed, run_head=tip)[0] == "true"


def test_a_last_green_run_whose_title_names_no_commit_deploys(history):
    tip = git(history, "rev-parse", "HEAD")
    verdict, reason, _ = decide(history, "wger", title="Deploy wger", run_head=tip)
    assert verdict == "true"
    assert "no deployed commit" in reason


@pytest.mark.parametrize("project", PROJECTS)
def test_each_caller_titles_its_run_with_the_commit_it_deploys(project):
    """The decider reads the deployed commit from this title."""
    run_name = yaml.safe_load((WORKFLOWS / f"deploy-{project}.yml").read_text())[
        "run-name"
    ]
    assert run_name.startswith(f"Deploy {project} ")
    assert run_name.endswith("${{ github.event.workflow_run.head_sha || github.sha }}")
