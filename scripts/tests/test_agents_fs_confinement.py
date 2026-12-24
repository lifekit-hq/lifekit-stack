"""Agents whose file tools stay in their workspace (tools.fs.workspaceOnly): Kit, so
its read cannot open gateway config (issue 1096), and Ledger, so it cannot rewrite
the pulse gate scripts its exec grants run unasked. The fake gateway and manifest
rows are test_agents_reconcile's."""

from __future__ import annotations

import json

import pytest
from test_agents_reconcile import DEFS, ROWS, SEND, Box, line, manifest_with, sends

CONFINED = {"kit", "finance"}


def fs_only(box) -> dict:
    return {
        i: (e.get("tools") or {}).get("fs", {}).get("workspaceOnly")
        for i, e in box.get()["agents"]["entries"].items()
    }


def test_kits_and_ledgers_file_tools_are_confined_to_their_workspaces():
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
    r = box.run("--check")
    assert r.returncode == 1
    assert "tools.fs.workspaceOnly=null, shipped true" in line(r.stdout, agent)
    assert box.run("apply").returncode == 0
    assert fs_only(box) == {n: (True if n in CONFINED else None) for n in ROWS}
    assert sends(box) == SEND
    patches = [c for c in box.writes() if c[:2] == ["config", "patch"]]
    assert len(patches) == 1


def test_a_converged_confinement_writes_nothing(tmp_path):
    box = Box(tmp_path)
    assert box.run("apply").returncode == 0
    assert [c for c in box.writes() if c[:2] == ["config", "patch"]] == []


# An agent whose file tools reach outside its workspace may not be granted a file
# there: it could rewrite what then runs unasked (the pulse gate scripts). learnclaw
# is unconfined; each grant names a file outside its workspace.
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
    grants = ROWS["learnclaw"]["exec_grants"] + [grant]
    manifest = manifest_with(tmp_path, learnclaw={"exec_grants": grants})
    r = Box(tmp_path).run("--list", AGENTS_MANIFEST=str(manifest))
    assert r.returncode == 2, r.stdout
    assert (
        f"learnclaw: exec grants name {path}, outside the agent's workspace" in r.stderr
    )
