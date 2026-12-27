"""The exec-single plugin's agent list against the agent manifest.

Intent: LIS-483. The plugin's rule applies to the agents that have exec_grants,
since only their scheduled runs hit OpenClaw's allowlist denial; a new agent
with grants must join the plugin's list in the same change. LIS-579: each exec
step the rule lists for a refused line is one the agent's grants cover. LIS-594:
for Kit, a cat, head or tail of its workspace, the vault or /app/docs is listed
as an exec step, which its read-only grants must run, since its read tool
refuses a vault path. LIS-596: OpenClaw runs no ~ unasked, so a step listed
for a ~/memory path (the 27 Dec goal check-in's grep) writes it in full, and
Kit's grants must run it.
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


def rule(script: str, *args: str):
    """The JSON a node script prints, run in the plugin folder with args as process.argv."""
    done = subprocess.run(
        ["node", "--input-type=module", "-e", script, *args],
        cwd=PLUGIN,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(done.stdout)


def listed_steps(line: str, agent: str) -> list[dict]:
    return rule(
        "import { steps } from './rule.js';"
        " console.log(JSON.stringify(steps(process.argv[1], undefined, process.argv[2])));",
        line,
        agent,
    )


def kit_scheduled_lines() -> list:
    """Lines Kit sent in scheduled runs: the 27 Dec today-brief and
    sunday-review, and the vault reads, each under its dated comment."""
    sunday = json.loads(
        (REPO / "scripts/tests/fixtures/kit-sunday-review-2026-12-27.json").read_text()
    )
    lines = [
        pytest.param(
            (PLUGIN / "fixtures/kit-today-brief-2026-12-27.txt").read_text().strip(),
            id="2026-12-27 today-brief",
        ),
        pytest.param(sunday["calls"][0]["command"], id="2026-12-27 sunday-review"),
    ]
    label = ""
    for ln in (PLUGIN / "fixtures/kit-vault-reads.txt").read_text().splitlines():
        if ln.startswith("# 2026-"):
            label = ln[2:]
        elif ln and not ln.startswith("#"):
            lines.append(pytest.param(ln, id=label))
    return lines


needs_node = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed"
)


@needs_node
@pytest.mark.parametrize("line", kit_scheduled_lines())
def test_each_step_listed_for_a_kit_scheduled_line_runs_on_its_grants(line):
    """On 27 Dec the refusal listed card.py by a path relative to the line's cd,
    and cat; OpenClaw denied both, so card.py deadlines never ran. A vault read
    listed as a read step is refused by Kit's read tool, so every step of these
    lines must be an exec call Kit's grants cover."""
    listed = listed_steps(line, "kit")
    assert listed
    grants = exec_grants("kit")
    assert [s for s in listed if not command_granted(s.get("exec", ""), grants)] == []


@needs_node
def test_each_read_form_the_rule_lists_runs_on_the_agents_grants():
    """Every folder in READ_ROOTS, with each option form the rule keeps and one
    it drops, lists an exec step the agent's exec_grants run."""
    roots = rule(
        "import { READ_ROOTS } from './rule.js'; console.log(JSON.stringify(READ_ROOTS));"
    )
    assert roots
    for agent, folders in roots.items():
        grants = exec_grants(agent)
        for folder in folders:
            parts = [
                f"cat {folder}/a.md {folder}",
                f"cat -n {folder}/a.md",
                f"head -n 40 {folder}/a.md",
                f"head -c 100 {folder}/a.md",
                f"head -60 {folder}/a.md",
                f"tail -n +5 {folder}/a.md",
                f"tail -n40 {folder}/a.md",
                f"tail -f {folder}/a.md",
            ]
            for part in parts:
                (step,) = listed_steps(f"{part}; echo ---", agent)
                assert command_granted(step["exec"], grants), (agent, part, step)
