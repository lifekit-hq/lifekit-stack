"""A deploy job's steps from its Deploy step on need no file of the VPS clone but the entry point.

Intent (the fix after a false red deploy): the steps a deploy job runs after its Deploy step
read only files the deployed commit has, so deploying an older commit CI passed on cannot fail
because the workflow text from main's newer commit expects a file that commit lacks.

A deploy workflow starts from CI's `workflow_run`, so GitHub runs it as the file stands on
main's newest commit, while the clone on the box is at the commit being deployed (DEPLOY_REF),
which can be older. Deploy run 51981871730 deployed f963bf9d; its Smoke check, from main's
newer 310415af, sourced scripts/lib/env-files.sh, which f963bf9d lacks, and the run ended red
after a complete deploy. The only file every deployable commit is sure to have is the entry
point the Deploy step names, which re-executes itself from the clone after its pull
(docs/runbook.md "Deploy steps and the deployed commit").

These tests read every workflow as the YAML GitHub reads, and run each job that uses the
clone the way the runner does (`bash -e {0}`), from its Deploy step to its last step, with
the clone replaced by a directory holding only a stand-in entry point. GitHub's own
scheduler, and each step's `if:`, are not exercised: every step after Deploy runs.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github/workflows"
CLONE = "/srv/lifekit-stack"
# Every `${{ }}` expression of a step (the commit, the project, the phase mode) reads as the
# commit run 51981871730 deployed; the stand-in entry point ignores its arguments and env.
DEPLOYED = "f963bf9d5c65a6c40b49d697cb00a569361a56af"


def clone_jobs():
    for path in sorted(WORKFLOWS.glob("*.yml")):
        doc = yaml.safe_load(path.read_text())
        for job_id, job in doc.get("jobs", {}).items():
            steps = job.get("steps", [])
            if any(CLONE in str(s.get("run", "")) for s in steps):
                yield pytest.param(steps, id=f"{path.name}:{job_id}")


JOBS = list(clone_jobs())


def test_every_deploy_workflow_job_is_among_the_jobs_run_below():
    # A rename or a moved step would otherwise leave the test below running on nothing.
    assert {p.id for p in JOBS} >= {
        "deploy.yml:deploy",
        "deploy-openclaw.yml:deploy",
        "deploy-project.yml:deploy",
    }


def with_fixtures(text: str) -> str:
    return re.sub(r"\$\{\{.*?\}\}", DEPLOYED, str(text))


@pytest.mark.parametrize("steps", JOBS)
def test_steps_from_deploy_on_run_on_a_clone_holding_only_the_entry_point(
    tmp_path, steps
):
    names = [s.get("name") for s in steps]
    assert (
        "Deploy" in names
    ), "a job that uses the clone deploys through a step named Deploy"
    at = names.index("Deploy")
    (entry,) = re.findall(r"\bbash (scripts/[\w./-]+\.sh)\b", steps[at]["run"])

    clone = tmp_path / "clone"
    (clone / entry).parent.mkdir(parents=True)
    ran = tmp_path / "entry-ran"
    (clone / entry).write_text(f'echo "entry point ran" > "{ran}"\n')
    work = tmp_path / "work"
    work.mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "GITHUB_ACTIONS": "true",
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "GITHUB_ENV": str(tmp_path / "env"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "RUNNER_TEMP": str(tmp_path),
    }

    for step in steps[at:]:
        if "uses" in step:
            assert CLONE not in str(
                step.get("with", "")
            ), f"step {step.get('name')!r} hands an action a path in the clone"
            continue
        script = tmp_path / "step.sh"
        script.write_text(with_fixtures(step["run"]).replace(CLONE, str(clone)))
        step_env = {k: with_fixtures(v) for k, v in step.get("env", {}).items()}
        result = subprocess.run(
            ["bash", "-e", str(script)],
            cwd=work,
            env={**env, **step_env},
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, (
            f"step {step.get('name')!r} needs more of the clone than {entry}, "
            "which a deploy of an older commit may not have (docs/runbook.md "
            f'"Deploy steps and the deployed commit"):\n{result.stderr}'
        )

    assert ran.read_text() == "entry point ran\n"
