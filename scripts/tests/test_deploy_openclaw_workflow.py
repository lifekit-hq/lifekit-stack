"""The OpenClaw deploy workflow: when it starts, what it runs and what it shares.

Intent (the task that moved OpenClaw out of deploy.yml): "Its workflow runs after CI passes
on main on every merge [...] workflow_dispatch runs every phase. [...] It keeps today's
superseded-run skip and log masking, in its own concurrency group". The workflow files are
read as the YAML GitHub reads, and the `if:` and `env:` expressions are evaluated against
run scenarios; GitHub's own scheduler is not exercised.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

from test_runner_lanes import DEPLOY_LANE  # noqa: E402

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github/workflows"
OPENCLAW = yaml.safe_load((WORKFLOWS / "deploy-openclaw.yml").read_text())
PLATFORM = yaml.safe_load((WORKFLOWS / "deploy.yml").read_text())
JOB = OPENCLAW["jobs"]["deploy"]
CLONE = "/srv/lifekit-stack"


def step(doc, name):
    return next(s for s in doc["jobs"]["deploy"]["steps"] if s.get("name") == name)


def evaluate(expr, *, event_name="workflow_run", ref="refs/heads/main", **run):
    """Evaluate a `${{ ... }}` expression the way GitHub reads it, for one event."""
    expr = str(expr).strip().removeprefix("${{").removesuffix("}}").strip()
    py = re.sub(r"github\.event\.workflow_run\.(\w+)", r"run['\1']", expr)
    py = py.replace("github.event_name", "event_name").replace("github.ref", "ref")
    py = py.replace("&&", " and ").replace("||", " or ")
    scope = {
        "event_name": event_name,
        "ref": ref,
        "run": {"conclusion": None, "head_branch": None, "event": None, **run},
    }
    return eval(py, {"__builtins__": {}}, scope)  # noqa: S307 - trusted workflow text


def test_it_starts_from_a_completed_ci_run_on_main_or_a_dispatch():
    triggers = OPENCLAW.get("on", OPENCLAW.get(True))
    assert triggers["workflow_run"] == {
        "workflows": ["CI"],
        "types": ["completed"],
        "branches": ["main"],
    }
    assert "workflow_dispatch" in triggers


@pytest.mark.parametrize(
    ("scenario", "starts"),
    [
        (dict(conclusion="success", head_branch="main", event="push"), True),
        (
            dict(conclusion="success", head_branch="main", event="workflow_dispatch"),
            True,
        ),
        (dict(conclusion="failure", head_branch="main", event="push"), False),
        (dict(conclusion="cancelled", head_branch="main", event="push"), False),
        (dict(conclusion="success", head_branch="release", event="push"), False),
        (dict(conclusion="success", head_branch="main", event="schedule"), False),
        (dict(event_name="workflow_dispatch", ref="refs/heads/main"), True),
        (dict(event_name="workflow_dispatch", ref="refs/heads/topic"), False),
    ],
)
def test_the_job_starts_only_for_a_passed_ci_run_on_main_or_a_dispatch_on_main(
    scenario, starts
):
    assert bool(evaluate(JOB["if"], **scenario)) is starts


def test_the_checks_run_on_every_merge_so_nothing_is_decided_off_the_box():
    """The gate reads a ref in the VPS clone, so the one job runs there; there is no
    GitHub-hosted diff job that could skip the checks."""
    assert list(OPENCLAW["jobs"]) == ["deploy"]
    assert JOB["runs-on"] == DEPLOY_LANE
    assert "needs" not in JOB


@pytest.mark.parametrize(
    ("scenario", "mode"),
    [
        (dict(event="push"), "auto"),
        (dict(event="workflow_dispatch"), "always"),
        (dict(event_name="workflow_dispatch"), "always"),
    ],
)
def test_a_push_gates_the_phases_and_a_dispatch_runs_every_phase(scenario, mode):
    env = step(OPENCLAW, "Deploy")["env"]
    assert evaluate(env["LIFEKIT_DEPLOY_OPENCLAW"], **scenario) == mode


def test_it_deploys_the_commit_ci_passed_on_and_the_dispatched_main_otherwise():
    env = step(OPENCLAW, "Deploy")["env"]
    assert (
        env["DEPLOY_REF"] == "${{ github.event.workflow_run.head_sha || github.sha }}"
    )


def test_the_platform_workflow_no_longer_gates_openclaw():
    env = step(PLATFORM, "Deploy")["env"]
    assert "LIFEKIT_DEPLOY_OPENCLAW" not in env
    assert "deploy-openclaw" not in step(PLATFORM, "Deploy")["run"]


def test_it_has_a_concurrency_group_of_its_own_that_never_cancels_a_running_deploy():
    group = JOB["concurrency"]
    assert group == {"group": "deploy-openclaw", "cancel-in-progress": False}
    assert group["group"] != PLATFORM["jobs"]["deploy"]["concurrency"]["group"]


def test_a_run_with_a_newer_one_queued_behind_it_skips_the_deploy():
    skip = step(OPENCLAW, "Skip if superseded")
    assert "--workflow deploy-openclaw.yml" in skip["run"]
    assert step(OPENCLAW, "Deploy")["if"] == "steps.superseded.outputs.skip != 'true'"
    assert JOB["permissions"] == {"actions": "read", "contents": "read"}


# deploy-openclaw.yml's runs as GitHub listed them on 2026-12-28 while run 52398988656 deployed
# a commit already superseded: the newer run 52406650579 waited in the group as "pending", and
# the check, which counted "queued" runs alone, did not skip.
RUNS_WHILE_A_NEWER_ONE_WAITED = [
    {"databaseId": 52406650579, "status": "pending"},
    {"databaseId": 52404487973, "status": "completed"},
    {"databaseId": 52401543961, "status": "completed"},
    {"databaseId": 52398988656, "status": "in_progress"},
]

# Answers `gh run list` from that listing: --status filters the way the API does, and --jq
# runs through jq, as gh does.
GH_RUN_LIST = """#!/bin/sh
status=""; expr="."
while [ $# -gt 0 ]; do
  case "$1" in
    --status) status="$2"; shift 2 ;;
    --jq) expr="$2"; shift 2 ;;
    *) shift ;;
  esac
done
if [ -n "$status" ]; then
  jq -c --arg s "$status" '[.[] | select(.status == $s)]' "$GH_RUNS" | jq -r "$expr"
else
  jq -r "$expr" "$GH_RUNS"
fi
"""


@pytest.mark.parametrize(
    "workflow", ["deploy.yml", "deploy-openclaw.yml", "deploy-project.yml"]
)
@pytest.mark.parametrize(
    ("run_id", "skips"), [(52398988656, True), (52406650579, False)]
)
def test_a_run_skips_when_a_newer_one_waits_pending_in_its_group(
    tmp_path, workflow, run_id, skips
):
    doc = yaml.safe_load((WORKFLOWS / workflow).read_text())
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(GH_RUN_LIST)
    (bin_dir / "gh").chmod(0o755)
    runs = tmp_path / "runs.json"
    runs.write_text(json.dumps(RUNS_WHILE_A_NEWER_ONE_WAITED))
    output = tmp_path / "output"
    script = tmp_path / "step.sh"
    script.write_text(step(doc, "Skip if superseded")["run"])
    r = subprocess.run(
        ["bash", "-e", str(script)],
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "GH_RUNS": str(runs),
            "GITHUB_REPOSITORY": "lifekit-hq/lifekit-stack",
            "GITHUB_RUN_ID": str(run_id),
            "GITHUB_OUTPUT": str(output),
            "WORKFLOW": workflow,
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r.returncode == 0, r.stderr
    assert output.read_text() == f"skip={'true' if skips else 'false'}\n"


def test_the_log_mask_is_the_platform_deploys():
    mask = lambda doc: [  # noqa: E731
        line.strip().rstrip("\\").strip()
        for line in step(doc, "Deploy")["run"].splitlines()
        if "-e '" in line
    ]
    assert mask(OPENCLAW) == mask(PLATFORM)
    assert len(mask(OPENCLAW)) == 2


def test_the_deploy_step_runs_the_openclaw_script_masks_an_address_and_fails_with_it(
    tmp_path,
):
    clone = tmp_path / "clone"
    (clone / "scripts").mkdir(parents=True)
    (clone / "scripts/deploy-openclaw.sh").write_text(
        'echo "profile openai:jane.doe@mail.example.com on :direct:123456789"; exit 3\n'
    )
    run = step(OPENCLAW, "Deploy")["run"]
    assert run.count(CLONE) == 1
    script = tmp_path / "step.sh"
    script.write_text(run.replace(CLONE, str(clone)))
    r = subprocess.run(
        ["bash", "-e", str(script)],
        env=os.environ,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert "jane.doe" not in r.stdout and "123456789" not in r.stdout
    assert "profile openai:<email> on :direct:<id>" in r.stdout
    assert r.returncode == 3
