"""reconcile.py apply --since: the deploy applies only the rows a merge changed.

Source: the LIS-365 answer, "Have the deploy apply the routine rows a merge changed".
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from test_cron_reconcile import REPO, Box, table
# Source: the LIS-365 answer, "Have the deploy apply the routine rows a merge changed".

SINCE_MANIFEST = """
rules: {}
jobs:
  - name: lens
    agent: kit
    enabled: true
    schedule: {cron: "30 21 * * *", tz: Europe/Dublin}
    session: isolated
    turn:
      message: {file: scripts/cron/messages/lens.md}
      model: "{{cron_model}}"
    delivery: none
  - name: pulse
    agent: kit
    enabled: true
    schedule: {every: 2m}
    session: isolated
    turn: {message: Look around.}
    delivery: none
  - name: brief
    agent: kit
    enabled: true
    schedule: {every: 4h}
    session: isolated
    turn: {message: Brief the owner.}
    delivery: none
  - name: ledger-pulse
    agent: finance
    enabled: true
    schedule: {every: 30m}
    session: isolated
    turn: {message: {file: scripts/cron/messages/ledger-pulse.md}}
    delivery: none
"""


def git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def since_box(tmp_path):
    repo = tmp_path / "repo"
    (repo / "scripts/cron/messages").mkdir(parents=True)
    (repo / "scripts/cron/manifest.yaml").write_text(SINCE_MANIFEST)
    (repo / "scripts/cron/messages/lens.md").write_text("Follow the lens page.\n")
    (repo / "scripts/cron/messages/ledger-pulse.md").write_text(
        "Periodic check-in for the finance agent.\n\n{{file:scripts/finance-pulse.md}}\n"
    )
    (repo / "scripts/finance-pulse.md").write_text(
        "1. Budget: compare this month's spend with the plan.\n"
    )
    shutil.copytree(REPO / "scripts/lib", repo / "scripts/lib")
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    (tmp_path / "box").mkdir()
    box = Box(tmp_path / "box", manifest=None)
    box.env["CRON_REPO"] = str(repo)
    box.env["CRON_MODEL_PATCH"] = str(
        REPO / "compose/openclaw-gateway/platform.patch.json"
    )
    box.env["CRON_MANIFEST"] = str(repo / "scripts/cron/manifest.yaml")
    box.converged()
    return box, repo


def test_apply_since_edits_only_the_rows_a_merge_changed(since_box):
    box, repo = since_box
    base = git(repo, "rev-parse", "HEAD")
    # lens changes through a file it reads, pulse through its own declaration;
    # brief is untouched by the merge.
    (repo / "scripts/cron/messages/lens.md").write_text("Follow the new lens page.\n")
    manifest = repo / "scripts/cron/manifest.yaml"
    manifest.write_text(SINCE_MANIFEST.replace("every: 2m", "every: 3m"))
    git(repo, "commit", "-q", "-am", "merge")

    r = box.run("apply", "--since", base)

    assert "rows changed since" in r.stdout and "lens, pulse" in r.stdout
    edited = {w[5] for w in box.writes() if w[4] == "edit"}
    jobs = box.jobs()
    assert edited == {jobs["lens"]["id"], jobs["pulse"]["id"]}


def test_apply_since_edits_a_row_when_only_a_file_its_message_file_includes_changed(
    since_box,
):
    # Source: the bug where a merge that changed only the finance checklist, which
    # ledger-pulse's message file pulls in with {{file:...}}, applied no row.
    box, repo = since_box
    base = git(repo, "rev-parse", "HEAD")
    (repo / "scripts/finance-pulse.md").write_text(
        "1. Budget: compare this month's spend with the plan, at 09:22.\n"
    )
    git(repo, "commit", "-q", "-am", "merge")

    r = box.run("apply", "--since", base)

    assert "rows changed since" in r.stdout and ": ledger-pulse\n" in r.stdout
    edited = {w[5] for w in box.writes() if w[4] == "edit"}
    pulse = box.jobs()["ledger-pulse"]
    assert edited == {pulse["id"]}
    assert "with the plan, at 09:22." in pulse["payload"]["message"]
    assert r.returncode == 0, r.stdout + r.stderr


def test_apply_since_leaves_a_hand_edited_row_the_merge_did_not_touch(since_box):
    box, repo = since_box
    base = git(repo, "rev-parse", "HEAD")
    box.edit("brief", enabled=False)
    manifest = repo / "scripts/cron/manifest.yaml"
    manifest.write_text(SINCE_MANIFEST.replace("every: 2m", "every: 3m"))
    git(repo, "commit", "-q", "-am", "merge")

    r = box.run("apply", "--since", base)

    assert box.jobs()["brief"]["enabled"] is False
    assert not any(w[4] in ("enable", "disable") for w in box.writes())
    assert "brief" in table(r) and table(r)["brief"][0] == "drift"
    assert r.returncode == 1


def test_apply_since_with_an_unknown_commit_names_the_failure(since_box):
    box, _ = since_box
    r = box.run("apply", "--since", "0" * 40)
    assert r.returncode == 1
    assert "apply stopped" in r.stderr


def test_apply_since_disables_a_row_a_merge_paused_with_paused_until(since_box):
    # Source: the OpenClaw deploy that failed when apply --since met the first
    # paused_until row: json could not encode the date YAML reads it as.
    box, repo = since_box
    base = git(repo, "rev-parse", "HEAD")
    manifest = repo / "scripts/cron/manifest.yaml"
    # A pause far ahead, so the row is wanted disabled whenever the test runs.
    manifest.write_text(
        SINCE_MANIFEST.replace(
            "schedule: {every: 2m}",
            "paused_until: 2099-01-03\n    schedule: {every: 2m}",
        )
    )
    git(repo, "commit", "-q", "-am", "merge")

    r = box.run("apply", "--since", base)

    assert r.returncode == 0, r.stdout + r.stderr
    assert box.jobs()["pulse"]["enabled"] is False
