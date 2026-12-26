"""Main's merge queue runs every required check on the commit it would merge.

Intent (the task that runs the required checks on main's merge queue): "A pull request can no
longer merge into lifekit-stack main when its combination with main fails a required check
such as Standard's K3 file limit, so no later pull request turns red for a file it did not
touch." On 2026-12-25
pull request 1327 passed Standard with scripts/tests/test_scout_fetch.py under 1000 lines,
then merged after another merge had grown the same file, and main stood at 1008 lines: K3
failed on every pull request opened after it.

The queue (docs/runbook.md "Merge queue") builds main as it is plus the queued pull requests
and merges them only once the required checks pass on that commit, which GitHub runs with a
merge_group event. A required check whose job does not start there either never reports, so
the queue drops every pull request when its wait runs out, or reports skipped, which GitHub
counts as passed, so the combination merges unchecked. These tests read the workflows as the
YAML GitHub reads and evaluate each job's `if:` for a merge group run; GitHub's queue itself
is not exercised, and a shared workflow's own jobs, which live in lifekit-hq/.github, are not
read. Of those, Standard's title job (C1) skips on a merge group by its own `if:`, as meant:
merging leaves the pull request's title unchanged.
"""

from __future__ import annotations

import pytest

from test_runner_lanes import DOCS, evaluate, triggers

# The status checks main's ruleset ("main protection") requires, by the names GitHub reports, the
# CodeQL alerts gate included: its ruleset step runs once its first pull request reports it
# (docs/runbook.md "CodeQL alerts gate"). Renaming a job renames its check, so the same change
# updates the ruleset (AGENTS.md Gotchas) and this list.
REQUIRED = (
    "Pre-commit (gitleaks, yamllint, shellcheck, hadolint, ruff)",
    "Gitleaks full-history scan / secrets-scan",
    "Tests (container-exporter, quota-share, ops-report, platform-contract)",
    "Tests (notify-relay)",
    "Tests (guard hook)",
    "Standard (REPO-STANDARD v4) / standard items",
    "Standard (REPO-STANDARD v4) / pull request title (C1)",
    "CodeQL alerts (new medium or higher)",
)
SHARED = "lifekit-hq/.github/.github/workflows/"


def reporters(check: str) -> list[tuple[str, str]]:
    """(workflow file, job id) of each job whose run reports `check`. A call of a shared
    workflow reports each of its jobs as "<caller job name> / <its job name>"."""
    found = []
    for workflow, doc in DOCS.items():
        for job_id, job in (doc.get("jobs") or {}).items():
            name = job.get("name", job_id)
            shared = str(job.get("uses", "")).startswith(SHARED)
            if check == name or (shared and check.startswith(f"{name} / ")):
                found.append((workflow, job_id))
    return found


def starts(workflow: str, job_id: str, event: str) -> bool:
    """Whether the job runs on `event`: its `if:` holds and, unless that `if:` calls
    always(), every job it needs runs too, since a skipped need skips it."""
    job = DOCS[workflow]["jobs"][job_id]
    condition = str(job.get("if", "true"))
    if condition != "true" and not evaluate(condition, event):
        return False
    if "always()" in condition:
        return True
    needs = job.get("needs", [])
    return all(
        starts(workflow, need, event)
        for need in ([needs] if isinstance(needs, str) else needs)
    )


@pytest.mark.parametrize("check", REQUIRED)
def test_every_required_check_runs_on_the_merge_queue_commit(check):
    found = reporters(check)
    assert (
        len(found) == 1
    ), f"{check!r} is reported by {found}; main's ruleset needs one job"
    workflow, job_id = found[0]
    assert (
        "merge_group" in triggers(DOCS[workflow])
    ), f"{workflow} does not run on merge_group, so the merge queue never gets {check!r}"
    assert starts(workflow, job_id, "merge_group"), (
        f"{workflow} job {job_id} does not run on a merge group, so {check!r} would pass "
        "there unchecked or never report"
    )
