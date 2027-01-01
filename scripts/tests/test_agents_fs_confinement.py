"""Agents whose file tools stay in their workspace (tools.fs.workspaceOnly): every
agent without a tool cap. Kit, so its read cannot open gateway config (issue 1096);
Ledger, so it cannot rewrite the pulse gate scripts its exec grants run unasked;
learnclaw and career, whose agent canaries read /etc/passwd and wrote outside the
workspace before. The reader's allow-list cap grants no file tool. The fake gateway
and manifest rows are test_agents_reconcile's."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys

import pytest
import yaml
from test_agents_reconcile import (
    DEFS,
    MANIFEST,
    REPO,
    ROWS,
    SEND,
    Box,
    line,
    sends,
)

CONFINED = {"kit", "finance", "learnclaw", "career"}


def fs_only(box) -> dict:
    return {
        i: (e.get("tools") or {}).get("fs", {}).get("workspaceOnly")
        for i, e in box.get()["agents"]["entries"].items()
    }


def test_every_agent_but_the_readers_cap_ships_its_file_tools_confined():
    shipped = {
        n: json.loads((DEFS / n / "agent.json").read_text())["agents"]["entries"][n]
        for n in ROWS
    }
    for name, e in shipped.items():
        fs = (e.get("tools") or {}).get("fs")
        assert fs == ({"workspaceOnly": True} if name in CONFINED else None), name


@pytest.mark.parametrize("agent", sorted(CONFINED))
def test_a_live_entry_without_the_confinement_is_drift_and_apply_sets_it(
    tmp_path, agent
):
    box = Box(tmp_path)
    box.edit(lambda c: c["agents"]["entries"][agent]["tools"].pop("fs"))
    # the policy check reports it (policy.jsonc); reconcile --check itself no longer reads it
    box.findings(
        {
            "checkId": "policy/tools-fs-workspace-only-required",
            "message": f"agent '{agent}' does not require workspace-only filesystem tools.",
            "ocPath": f"oc://openclaw.config/agents/entries/{agent}/tools/fs/workspaceOnly",
        }
    )
    r = box.run("--check")
    assert r.returncode == 1
    assert "policy/tools-fs-workspace-only-required" in line(r.stdout, agent)
    box.findings()
    assert box.run("apply").returncode == 0
    assert fs_only(box) == {n: (True if n in CONFINED else None) for n in ROWS}
    assert sends(box) == SEND
    patches = [c for c in box.writes() if c[:2] == ["config", "patch"]]
    assert len(patches) == 1


def test_a_converged_confinement_writes_nothing(tmp_path):
    box = Box(tmp_path)
    assert box.run("apply").returncode == 0
    assert [c for c in box.writes() if c[:2] == ["config", "patch"]] == []


def scratch_repo(tmp_path):
    """The reconciler with the repo's manifest and tools files, in a copy whose
    tools files a test may change."""
    root = tmp_path / "repo"
    for rel in (
        "scripts/agents/reconcile.py",
        "scripts/agents/agent_to_agent.py",
        "scripts/agents/entries.py",
        "scripts/agents/manifest.yaml",
        "scripts/agents/policy.jsonc",
        "scripts/agent-canary/global-tools.json",
    ):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, root / rel)
    shutil.copytree(DEFS, root / "defaults/agents")
    return root


def listed(root) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(root / "scripts/agents/reconcile.py"), "--list"],
        capture_output=True,
        text=True,
    )


# The class rule: a profile offers read, write and edit, so an entry with no tool
# cap that does not confine them reaches files outside its workspace.
@pytest.mark.parametrize("agent", sorted(CONFINED))
def test_an_entry_without_a_cap_or_the_confinement_is_a_bad_manifest(tmp_path, agent):
    root = scratch_repo(tmp_path)
    tools = root / "defaults/agents" / agent / "agent.json"
    doc = json.loads(tools.read_text())
    doc["agents"]["entries"][agent]["tools"].pop("fs")
    tools.write_text(json.dumps(doc))
    r = listed(root)
    assert r.returncode == 2, r.stdout
    assert (
        f"{agent}: defaults/agents/{agent}/agent.json ships neither a tool cap "
        "(tools.allow) nor tools.fs.workspaceOnly true"
    ) in r.stderr


# An agent whose file tools reach outside its workspace may not be granted a file
# there: it could rewrite what then runs unasked (the pulse gate scripts). Only the
# reader's cap is unconfined; each grant names a file outside its workspace.
@pytest.mark.parametrize(
    "grant, path",
    [
        (
            {
                "pattern": "python3",
                "argPattern": r"^/home/node/\.openclaw/gates/watch-list/watch\.py$",
            },
            "/home/node/.openclaw/gates/watch-list/watch.py",
        ),
        (
            {"pattern": "/home/node/memory/bin/log.sh", "argPattern": "^.*$"},
            "/home/node/memory/bin/log.sh",
        ),
    ],
)
def test_a_grant_outside_an_unconfined_agents_workspace_is_a_bad_manifest(
    tmp_path, grant, path
):
    rows = yaml.safe_load(MANIFEST.read_text())["agents"]
    reader = next(r for r in rows if r["name"] == "reader")
    reader.pop("exec_allowlist")
    reader["exec_grants"] = [grant]
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(yaml.safe_dump({"agents": rows}))
    r = Box(tmp_path).run("--list", AGENTS_MANIFEST=str(manifest))
    assert r.returncode == 2, r.stdout
    assert f"reader: exec grants name {path}, outside the agent's workspace" in r.stderr
