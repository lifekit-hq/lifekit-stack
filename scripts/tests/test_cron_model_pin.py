"""The cron-model-pin plugin against the cron check and the platform patch.

Intent: LIS-641 ("Pin the cron model on rows Kit makes in a chat"). A row Kit makes
with its automations tool and no model is saved on the cron model, so the plugin
pins the rows of the agents the cron check's cron_model_agents rule holds to that
model (scripts/cron/manifest.yaml): an agent added to the rule joins the plugin's
list in the same change. The deploy enables it through platform.patch.json, and
its node tests (pin.test.mjs) say what it does to each add.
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
PLUGIN = REPO / "compose/openclaw-gateway/plugins/cron-model-pin"
PATCH = json.loads((REPO / "compose/openclaw-gateway/platform.patch.json").read_text())


def test_plugin_list_is_the_cron_model_rule_agents():
    src = (PLUGIN / "pin.js").read_text()
    listed = re.findall(
        r'"([a-z]+)"', re.search(r"PINNED_AGENTS = \[(.*?)\]", src).group(1)
    )
    rules = yaml.safe_load((REPO / "scripts/cron/manifest.yaml").read_text())["rules"]
    assert listed == rules["cron_model_agents"]


def test_platform_patch_allows_and_enables_it():
    plugins = PATCH["plugins"]
    assert "cron-model-pin" in plugins["allow"]
    assert plugins["entries"]["cron-model-pin"]["enabled"] is True


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_node_pin_tests_pass():
    done = subprocess.run(
        ["node", "--test"], cwd=PLUGIN, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stdout[-2000:]
