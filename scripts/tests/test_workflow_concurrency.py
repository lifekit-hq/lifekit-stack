"""No two workflows share a concurrency group.

GitHub keeps one running and one pending run per concurrency group, and when
another run queues it cancels the pending one, whatever cancel-in-progress
says. The OpenClaw bump rehearsal shared deploy.yml's `deploy-vps` group, so a
pull request's rehearsal (run 51740474454) cancelled main's pending Deploy run
51739410984 ("Canceling since a higher priority waiting request for deploy-vps
exists"), no later Deploy replaced it, and main stayed undeployed with nothing
red. deploy.yml's superseded-run skip also assumes only Deploy runs queue in its
group. Scripts that must not overlap a deploy take the host lock instead
(scripts/lib/deploy-lock.sh, test_deploy_lock.py).

Groups are compared as written, with `${{ github.workflow }}` read as the
file's own workflow name, which is what GitHub puts there. A group built from
any other expression is compared by its text, so one that only evaluates to
another workflow's group at run time is not caught.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github/workflows"


def concurrency_groups(path: Path) -> list[str]:
    """The workflow-level and job-level concurrency groups `path` declares."""
    doc = yaml.safe_load(path.read_text())
    # A workflow with no `name:` is named by its path.
    name = doc.get("name") or f".github/workflows/{path.name}"
    blocks = [doc.get("concurrency")]
    blocks += [job.get("concurrency") for job in (doc.get("jobs") or {}).values()]
    groups = []
    for block in blocks:
        # `concurrency: <group>` is the short form of `concurrency: {group: <group>}`.
        group = block.get("group") if isinstance(block, dict) else block
        if group is not None:
            groups.append(
                str(group)
                .replace("${{ github.workflow }}", name)
                .replace("${{github.workflow}}", name)
            )
    return groups


def test_no_two_workflows_share_a_concurrency_group():
    files = sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])
    owners: dict[str, set[str]] = defaultdict(set)
    for path in files:
        for group in concurrency_groups(path):
            owners[group].add(path.name)
    shared = {group: sorted(names) for group, names in owners.items() if len(names) > 1}
    assert shared == {}, (
        "a run queuing in another workflow's concurrency group cancels that "
        f"workflow's pending run; give each its own group: {shared}"
    )
