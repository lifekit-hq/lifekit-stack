"""Main's deploys run on a runner that pull request jobs cannot fill.

Intent (the task that gave main's deploys a runner of their own): "A merge to main reaches
its deploy within about its GitHub-hosted CI time, even when pull request jobs fill the one
self-hosted runner." On 2026-12-25 main CI's one self-hosted job, the gateway decrypt check,
queued 136 minutes (run 51804692412) and Deploy jobs queued up to 42 minutes, while the one
runner took pull request jobs that had queued after them: GitHub hands self-hosted jobs out
in no set order and has no priority.

lifekit-vps runs two runners for this repository (docs/runbook.md "Runner lanes"). The
shared one carries `self-hosted` and `lifekit-deploy`; the deploy runner carries only
`lifekit-deploy`. A job asking for `self-hosted` can therefore never take the deploy runner,
and a job asking for `lifekit-deploy` takes whichever of the two is free. The runners'
labels are host state, set by the runbook's commands. These tests read the workflows as
the YAML GitHub reads and evaluate each job's `runs-on:` and `if:` for an event; GitHub's
own scheduler is not exercised.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github/workflows"
DEPLOY_LANE = "lifekit-deploy"
# A merge group is pull request work too: main's merge queue starts one for the pull requests
# it is about to merge (docs/runbook.md "Merge queue"), and none of them deploys.
PULL_REQUEST_EVENTS = {"pull_request", "pull_request_target", "merge_group"}
# The events whose CI run on main starts the deploys (deploy.yml's `if:`).
DEPLOYING_CI_EVENTS = ("push", "workflow_dispatch")
HOSTED_PREFIXES = ("ubuntu-", "windows-", "macos-")


def load() -> dict[str, dict]:
    return {
        p.name: yaml.safe_load(p.read_text())
        for p in sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])
    }


DOCS = load()


def triggers(doc: dict) -> set[str]:
    # PyYAML reads the bare key `on` as True.
    on = doc.get("on", doc.get(True))
    if isinstance(on, str):
        return {on}
    return set(on)


def evaluate(expr: str, event: str):
    """One GitHub expression, for a run of `event`.

    Only the forms these workflows use: `github.event_name`, `always()`, a job output,
    quoted strings, ==, !=, && and ||. A job output reads empty: `if:` is evaluated only
    for push, dispatch and merge group runs, where CI's `changes` job, which sets them, is
    skipped. Any other form fails to evaluate, so a new one fails these tests loudly instead
    of being read wrong.
    """
    py = expr.strip().removeprefix("${{").removesuffix("}}").strip()
    py = py.replace("github.event_name", repr(event))
    py = re.sub(r"needs\.[\w-]+\.outputs\.[\w-]+", "''", py)
    py = py.replace("always()", "True").replace("&&", " and ").replace("||", " or ")
    return eval(py, {"__builtins__": {}}, {})  # noqa: S307 - trusted workflow text


def labels(job: dict, event: str) -> set[str]:
    runs_on = job["runs-on"]
    if isinstance(runs_on, str) and runs_on.strip().startswith("${{"):
        runs_on = evaluate(runs_on, event)
    if isinstance(runs_on, dict):
        runs_on = runs_on["labels"]
    return {runs_on} if isinstance(runs_on, str) else set(runs_on)


def self_hosted(found: set[str]) -> bool:
    return not any(label.startswith(HOSTED_PREFIXES) for label in found)


def jobs(name: str, event: str):
    """(workflow file, job id, job) for each job a run of `name` has on `event`, a call of
    a reusable workflow in this repository read as that workflow's own jobs."""
    for job_id, job in (DOCS[name].get("jobs") or {}).items():
        uses = job.get("uses", "")
        if uses.startswith("./.github/workflows/"):
            yield from jobs(uses.removeprefix("./.github/workflows/"), event)
        elif "runs-on" in job:
            yield name, job_id, job


def starts(job: dict, event: str) -> bool:
    return "if" not in job or bool(evaluate(str(job["if"]), event))


def test_no_job_a_pull_request_starts_can_take_the_deploy_runner():
    """The class of the 2026-12-25 queue: a job a pull request starts asks for a label the
    deploy runner carries, so pull requests can fill it again."""
    seen = set()
    for name, doc in DOCS.items():
        for event in triggers(doc) & PULL_REQUEST_EVENTS:
            for workflow, job_id, job in jobs(name, event):
                seen.add((event, workflow, job_id))
                assert DEPLOY_LANE not in labels(job, event), (
                    f"{workflow} job {job_id} asks for {DEPLOY_LANE} on {event}: "
                    "pull request jobs must use the shared runner (self-hosted)"
                )
    assert {
        ("pull_request", "ci.yml", "secrets-gateway-decrypt"),
        ("pull_request", "ci.yml", "agent-canary"),
        ("pull_request", "ci.yml", "data-flow"),
        ("pull_request", "openclaw-rehearsal.yml", "rehearse"),
        ("merge_group", "ci.yml", "secrets-gateway-decrypt"),
    } <= seen


def test_every_self_hosted_job_a_main_deploy_waits_on_takes_the_deploy_runner():
    """CI's self-hosted jobs on a run that deploys, and every self-hosted job of the
    workflows CI's completion starts, ask for the deploy runner and nothing else, so no
    pull request job ahead of them in the queue can hold them."""
    ci = DOCS["ci.yml"]["name"]
    waited_on = [
        (event, job)
        for event in DEPLOYING_CI_EVENTS
        for job in jobs("ci.yml", event)
        if starts(job[2], event)
    ]
    for name, doc in DOCS.items():
        on = doc.get("on", doc.get(True))
        if isinstance(on, dict) and ci in (
            (on.get("workflow_run") or {}).get("workflows") or []
        ):
            waited_on += [
                (event, job) for event in triggers(doc) for job in jobs(name, event)
            ]
    checked = set()
    for event, (workflow, job_id, job) in waited_on:
        found = labels(job, event)
        if self_hosted(found):
            checked.add((workflow, job_id))
            assert found == {DEPLOY_LANE}, (
                f"{workflow} job {job_id} asks for {sorted(found)} on {event}; a job main's "
                f"deploy waits on must ask for {DEPLOY_LANE} only"
            )
    assert {
        ("ci.yml", "secrets-gateway-decrypt"),
        ("deploy.yml", "deploy"),
        ("deploy-openclaw.yml", "deploy"),
        ("deploy-project.yml", "deploy"),
    } <= checked
