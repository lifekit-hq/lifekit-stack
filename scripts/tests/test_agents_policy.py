"""scripts/agents/policy.jsonc, the tool posture OpenClaw's Policy plugin checks, holds
to each agent's defaults/agents/<id>/agent.json and to the platform patch that
enables the plugin (scripts/agents/reconcile.py reads its findings on every deploy).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
POLICY = REPO / "scripts/agents/policy.jsonc"
DEFS = REPO / "defaults/agents"
PATCH = json.loads((REPO / "compose/openclaw-gateway/platform.patch.json").read_text())
MANIFEST = yaml.safe_load((REPO / "scripts/agents/manifest.yaml").read_text())

sys.path.insert(0, str(REPO / "scripts/agents"))
import reconcile  # noqa: E402

# The exec mode a tools file ships, as the policy reads it: tools.exec.mode ask is
# security allowlist with ask on-miss; allowlist is security allowlist with ask off.
EXEC = {"ask": (["allowlist"], ["on-miss"]), "allowlist": (["allowlist"], ["off"])}


def policy() -> dict:
    """The file as JSON: its full-line // comments and trailing commas removed."""
    text = "\n".join(
        ln for ln in POLICY.read_text().splitlines() if not ln.lstrip().startswith("//")
    )
    return json.loads(re.sub(r",(\s*[}\]])", r"\1", text))


def shipped(name: str) -> dict:
    entry = json.loads((DEFS / name / "agent.json").read_text())["agents"]["entries"]
    return entry[name]["tools"]


SCOPES = policy()["scopes"]


def test_a_scope_for_each_agent_that_ships_a_tools_file_and_no_other():
    have = sorted(
        a
        for a in (r["name"] for r in MANIFEST["agents"])
        if (DEFS / a / "agent.json").exists()
    )
    assert sorted(SCOPES) == have
    for name, scope in SCOPES.items():
        assert scope["agentIds"] == [name]


def test_each_scope_holds_the_agent_to_what_its_tools_file_ships():
    for name, scope in SCOPES.items():
        tools, want = scope["tools"], {}
        ship = shipped(name)
        if "profile" in ship:
            want["profiles"] = {"allow": [ship["profile"]]}
        if "alsoAllow" in ship:
            want["alsoAllow"] = {"expected": ship["alsoAllow"]}
        if "deny" in ship:
            want["denyTools"] = ship["deny"]
        if ship.get("fs", {}).get("workspaceOnly") is True:
            want["fs"] = {"requireWorkspaceOnly": True}
        if "exec" in ship:
            security, ask = EXEC[ship["exec"]["mode"]]
            want["exec"] = {"allowSecurity": security, "requireAsk": ask}
        assert tools == want, name


def test_the_policy_checks_what_reconcile_leaves_to_it():
    # reconcile keeps only the keys the policy does not check (residual_entry): the
    # ones the policy covers must be listed there too, so nothing is checked twice.
    covered = {"profile", "alsoAllow", "fs", "exec", "deny"}
    assert covered <= reconcile.POLICY_KEYS


def test_the_platform_patch_allows_the_plugin_and_points_it_at_the_installed_file():
    assert "policy" in PATCH["plugins"]["allow"]
    config = PATCH["plugins"]["entries"]["policy"]
    assert config["enabled"] is True and config["config"]["enabled"] is True
    assert Path(config["config"]["path"]).name == reconcile.POLICY_HOST
    assert (
        config["config"]["path"]
        == f"{reconcile.CONTAINER_STATE}/{reconcile.POLICY_HOST}"
    )
