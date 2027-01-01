"""scripts/agents/policy.jsonc, the tool posture OpenClaw's Policy plugin checks, holds
to each agent's defaults/agents/<id>/agent.json and to the platform patch that
enables the plugin (scripts/agents/reconcile.py reads its findings on every deploy).
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
POLICY = REPO / "scripts/agents/policy.jsonc"
DEFS = REPO / "defaults/agents"
PATCH = json.loads((REPO / "compose/openclaw-gateway/platform.patch.json").read_text())
MANIFEST = yaml.safe_load((REPO / "scripts/agents/manifest.yaml").read_text())

sys.path.insert(0, str(REPO / "scripts/agents"))
# loaded under its own name: scripts/cron has a reconcile module too
reconcile = importlib.util.module_from_spec(
    importlib.util.spec_from_file_location(
        "agents_reconcile", REPO / "scripts/agents/reconcile.py"
    )
)
sys.modules[reconcile.__spec__.name] = reconcile
reconcile.__spec__.loader.exec_module(reconcile)
from test_agents_reconcile import Box, line  # noqa: E402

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


# --- the tool posture, which openclaw policy checks (scripts/agents/policy.jsonc) ---


def finding(check_id: str, agent: str | None, message: str = "x") -> dict:
    where = f"agents/entries/{agent}/tools" if agent else "tools"
    return {
        "checkId": check_id,
        "severity": "error",
        "message": message,
        "ocPath": f"oc://openclaw.config/{where}",
    }


@pytest.mark.parametrize(
    "mutate, check_id",
    [
        (
            lambda e: e["tools"]["deny"].remove("google-workspace__send_*"),
            "policy/tools-required-deny-missing",
        ),
        (
            lambda e: e["tools"]["exec"].update(mode="full"),
            "policy/tools-exec-security-unapproved",
        ),
    ],
)
def test_a_policy_finding_on_the_reader_is_drift_and_gets_no_command(
    tmp_path, mutate, check_id
):
    box = Box(tmp_path)
    box.edit(lambda c: mutate(c["agents"]["entries"]["reader"]))
    box.findings(finding(check_id, "reader"))
    r = box.run("--check", "reader")
    assert r.returncode == 1 and check_id in line(r.stdout, "reader")
    assert box.run("apply", "--no-check").returncode == 4
    assert not [c for c in box.writes() if c[:2] == ["approvals", "allowlist"]]


def test_a_finding_with_no_agent_is_the_policy_rows_drift(tmp_path):
    box = Box(tmp_path)
    box.findings(finding("policy/policy-jsonc-invalid", None, "bad policy.jsonc"))
    r = box.run("--check")
    assert r.returncode == 1
    assert "policy/policy-jsonc-invalid: bad policy.jsonc" in line(r.stdout, "policy")
    assert (
        line(r.stdout, "kit").split()[1] == "ok"
    )  # the agents' rows are not the policy's


def test_a_policy_check_that_does_not_answer_is_exit_3(tmp_path):
    box = Box(tmp_path)
    r = box.run("--check", FAKE_POLICY_DOWN="1")
    assert r.returncode == 3, r.stdout + r.stderr
    assert "no policy check answer" in r.stderr


def test_a_missing_or_stale_policy_file_is_drift_and_apply_installs_it(tmp_path):
    box = Box(tmp_path)
    (box.state / "policy.jsonc").unlink()
    r = box.run("--check")
    assert r.returncode == 1 and "policy.jsonc missing" in line(r.stdout, "policy")
    assert box.run("apply", "--no-check").returncode == 0
    assert (box.state / "policy.jsonc").read_bytes() == POLICY.read_bytes()
    assert box.run("--check").returncode == 0
    (box.state / "policy.jsonc").write_text("{}")
    r = box.run("--check")
    assert r.returncode == 1 and "differs from scripts/agents/policy.jsonc" in line(
        r.stdout, "policy"
    )


def test_a_deny_the_tools_file_does_not_ship_is_drift(tmp_path):
    box = Box(tmp_path)
    box.edit(lambda c: c["agents"]["entries"]["reader"]["tools"]["deny"].append("exec"))
    r = box.run("--check", "reader")
    assert r.returncode == 1
    assert "tools.deny ['exec'], which the tools file does not ship" in line(
        r.stdout, "reader"
    )
    assert box.run("apply", "--no-check").returncode == 4
