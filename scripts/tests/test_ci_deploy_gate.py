"""The deploy workflow runs only for a passed CI run of a push or dispatch on main.

The live deploy used to be a job in ci.yml, so a red push ran a failed deploy
and main went weeks with no passing CI run (lifekit-stack deploy-in-CI audit,
SCR-412 fix 1). deploy.yml now starts from CI's `workflow_run` and its `if:`
alone decides whether the deploy job runs. This evaluates the real expression
against run scenarios, and checks ci.yml no longer deploys.
"""

from __future__ import annotations

from pathlib import Path
import re

import pytest

yaml = pytest.importorskip("yaml")

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github/workflows"
CI = yaml.safe_load((WORKFLOWS / "ci.yml").read_text())
DEPLOY = yaml.safe_load((WORKFLOWS / "deploy.yml").read_text())
# PyYAML reads the bare key `on` as True.
TRIGGER = DEPLOY.get("on", DEPLOY.get(True))
JOB = DEPLOY["jobs"]["deploy"]


def deploys(*, conclusion, branch, event):
    expr = str(JOB["if"]).strip().removeprefix("${{").removesuffix("}}").strip()
    py = re.sub(r"github\.event\.workflow_run\.(\w+)", r"run['\1']", expr)
    py = py.replace("&&", " and ").replace("||", " or ")
    return bool(
        eval(  # noqa: S307 - trusted workflow text
            py,
            {"__builtins__": {}},
            {"run": {"conclusion": conclusion, "head_branch": branch, "event": event}},
        )
    )


def test_deploy_starts_only_from_a_completed_ci_run_on_main():
    assert TRIGGER["workflow_run"] == {
        "workflows": [CI["name"]],
        "types": ["completed"],
        "branches": ["main"],
    }


def test_ci_no_longer_deploys():
    assert "deploy" not in CI["jobs"]
    assert not any(
        "deploy.sh" in str(step.get("run", ""))
        for job in CI["jobs"].values()
        for step in job.get("steps", [])
    )


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_deploys_after_ci_passed_on_main(event):
    assert deploys(conclusion="success", branch="main", event=event)


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "skipped", None])
def test_no_deploy_when_ci_did_not_pass(conclusion):
    assert not deploys(conclusion=conclusion, branch="main", event="push")


@pytest.mark.parametrize(
    ("branch", "event"),
    [
        ("main", "schedule"),
        ("main", "pull_request"),
        ("release-please--branches--main", "workflow_dispatch"),
    ],
)
def test_never_deploys_off_main_push_or_dispatch(branch, event):
    assert not deploys(conclusion="success", branch=branch, event=event)


def test_deploys_the_commit_ci_passed_on():
    step = next(s for s in JOB["steps"] if s.get("name") == "Deploy")
    assert step["env"]["DEPLOY_REF"] == "${{ github.event.workflow_run.head_sha }}"
