"""The exec-single plugin's agent list against the agent manifest.

Intent: LIS-483. The plugin's rule applies to the agents that have exec_grants,
since only their scheduled runs hit OpenClaw's allowlist denial; a new agent
with grants must join the plugin's list in the same change. LIS-579: each exec
step the rule lists for a refused line is one the agent's grants cover.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
PLUGIN = REPO / "compose/openclaw-gateway/plugins/exec-single"
PATCH = json.loads((REPO / "compose/openclaw-gateway/platform.patch.json").read_text())

sys.path.insert(0, str(REPO / "scripts/cron"))
from memory_paths import command_granted, exec_grants  # noqa: E402


def manifest_agents_with_grants() -> set[str]:
    agents = yaml.safe_load((REPO / "scripts/agents/manifest.yaml").read_text())[
        "agents"
    ]
    return {a["name"] for a in agents if a.get("exec_grants")}


def test_plugin_list_is_the_agents_with_exec_grants():
    src = (PLUGIN / "rule.js").read_text()
    listed = set(
        re.findall(
            r'"([a-z]+)"', re.search(r"GRANTED_AGENTS = \[(.*?)\]", src).group(1)
        )
    )
    assert listed == manifest_agents_with_grants()


def test_platform_patch_allows_and_enables_it():
    plugins = PATCH["plugins"]
    assert "exec-single" in plugins["allow"]
    assert plugins["entries"]["exec-single"]["enabled"] is True


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_node_rule_tests_pass():
    done = subprocess.run(
        ["node", "--test"], cwd=PLUGIN, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stdout[-2000:]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_each_step_listed_for_the_27_dec_brief_passes_kits_grants():
    """On 27 Dec the refusal listed card.py by a path relative to the line's cd,
    and cat; OpenClaw denied both, so card.py deadlines never ran."""
    line = (PLUGIN / "fixtures/kit-today-brief-2026-12-27.txt").read_text().strip()
    done = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            "import { steps } from './rule.js';"
            " console.log(JSON.stringify(steps(process.argv[1])));",
            line,
        ],
        cwd=PLUGIN,
        capture_output=True,
        text=True,
        check=True,
    )
    listed = json.loads(done.stdout)
    grants = exec_grants("kit")
    execs = [s["exec"] for s in listed if "exec" in s]
    assert execs, listed
    assert [c for c in execs if not command_granted(c, grants)] == []
