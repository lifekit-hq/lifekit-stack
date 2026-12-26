"""The exec-single plugin's agent list against the agent manifest.

Intent: LIS-483. The plugin's rule applies to the agents that have exec_grants,
since only their scheduled runs hit OpenClaw's allowlist denial; a new agent
with grants must join the plugin's list in the same change.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
PLUGIN = REPO / "compose/openclaw-gateway/plugins/exec-single"
PATCH = json.loads((REPO / "compose/openclaw-gateway/platform.patch.json").read_text())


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
