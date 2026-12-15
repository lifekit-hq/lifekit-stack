"""ensure-ai-brief.sh declares Kit's Monday 08:30 AI brief (issue 1077).

`docker` is test_learnclaw_morning's stub: it applies the script's `cron add` and
`cron edit` flags to a state file, so the row asserted here is what the script
wrote. The manifest entry is the oracle: reconcile.py --check compares the live
row with it on every deploy.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import yaml

import test_learnclaw_morning as lm

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/ensure-ai-brief.sh"
MESSAGE = REPO / "scripts/cron/messages/ai-brief.md"


def fake_box(tmp_path, jobs, env_extra=None):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"jobs": jobs}))
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    (tmp_path / "scout-candidates").mkdir(exist_ok=True)
    docker = bindir / "docker"
    docker.write_text(lm.FAKE_DOCKER)
    docker.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "FAKE_STATE": str(state),
        "ENV_FILE": str(tmp_path / "absent.env"),
        "AI_BRIEF_CHAT": "424242",
        "SCOUT_SHARE_DIR": str(tmp_path / "scout-candidates"),
        "LIFEKIT_INSTALLED_DIR": str(tmp_path / "installed"),
        **(env_extra or {}),
    }
    return state, env


def run_script(env, *args):
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def declared():
    manifest = yaml.safe_load((REPO / "scripts/cron/manifest.yaml").read_text())
    (job,) = [j for j in manifest["jobs"] if j["name"] == "ai-brief"]
    return job


def test_the_row_is_the_one_the_manifest_declares(tmp_path):
    state, env = fake_box(tmp_path, [])
    r = run_script(env)
    assert r.returncode == 0, r.stderr
    (job,) = json.loads(state.read_text())["jobs"]
    want, turn = declared(), declared()["turn"]
    assert job["agentId"] == want["agent"] == "kit"
    assert job["description"] == want["description"]
    assert job["schedule"] == {"expr": "30 8 * * 1", "tz": "Europe/Dublin"}
    assert job["schedule"]["expr"] == want["schedule"]["cron"]
    assert job["sessionTarget"] == want["session"]
    p = job["payload"]
    assert p["message"] == MESSAGE.read_text().rstrip("\n")
    assert p["model"] == "anthropic/claude-sonnet-5-5"
    assert p["toolsAllow"] == turn["tools"]
    assert job["delivery"] == {
        "mode": "announce",
        "channel": "telegram",
        "accountId": "default",
        "to": "424242",
    }
    calls = [
        json.loads(ln) for ln in (tmp_path / "calls.jsonl").read_text().splitlines()
    ]
    (add,) = [c for c in calls if c[:2] == ["cron", "add"]]
    (edit,) = [c for c in calls if c[:2] == ["cron", "edit"]]
    assert "--light-context" in add and "--light-context" in edit
    assert edit[edit.index("--failure-alert-after") + 1] == "1"
    assert edit[edit.index("--failure-alert-to") + 1] == "424242"


def test_the_brief_reads_the_directory_the_fetch_copies_into(tmp_path):
    """The fetch's host directory is the one mounted where the emitted prompt reads."""
    state, env = fake_box(tmp_path, [])
    assert run_script(env).returncode == 0
    (job,) = json.loads(state.read_text())["jobs"]
    (read_dir,) = set(
        re.findall(r"(/\S+)/<YYYY-MM-DD>\.txt", job["payload"]["message"])
    )
    compose = yaml.safe_load((REPO / "compose/openclaw/docker-compose.yml").read_text())
    mounts = {}
    for entry in compose["services"]["openclaw-gateway"]["volumes"]:
        spec = re.sub(r"\$\{\w+:-([^}]*)\}", r"\1", entry)
        source, target, *mode = spec.split(":")
        mounts[target] = (source, mode)
    assert mounts[read_dir] == ("/var/lib/lifekit/state/scout-candidates", ["ro"])


def test_without_the_shared_directory_nothing_is_installed_or_stamped(tmp_path):
    state, env = fake_box(tmp_path, [])
    Path(env["SCOUT_SHARE_DIR"]).rmdir()
    r = run_script(env)
    assert r.returncode != 0 and env["SCOUT_SHARE_DIR"] in r.stderr
    assert json.loads(state.read_text())["jobs"] == []
    assert not Path(env["LIFEKIT_INSTALLED_DIR"]).exists()


def test_the_row_holds_read_only_and_no_web_fetch():
    """Kit's read can open gateway config (issue 1094): no tool may send it out."""
    assert declared()["turn"]["tools"] == ["read"]


def test_a_live_row_with_web_fetch_is_converged_to_read_only_and_enabled(tmp_path):
    old = {
        "id": "ab1",
        "name": "ai-brief",
        "agentId": "kit",
        "enabled": False,
        "payload": {
            "kind": "agentTurn",
            "message": "old",
            "toolsAllow": ["read", "web_fetch"],
        },
    }
    state, env = fake_box(tmp_path, [old])
    r = run_script(env)
    assert r.returncode == 0, r.stderr
    (job,) = json.loads(state.read_text())["jobs"]
    assert job["payload"]["toolsAllow"] == ["read"]
    assert job["enabled"] is True  # the manifest declares enabled: true


def gateway_mounts(service):
    compose = yaml.safe_load((REPO / "compose/openclaw/docker-compose.yml").read_text())
    out = {}
    for entry in compose["services"][service]["volumes"]:
        spec = re.sub(r"\$\{\w+:-([^}]*)\}", r"\1", entry)
        source, target, *mode = spec.split(":")
        out[target] = (source, mode)
    return out


WORKSPACE = "/home/node/.openclaw/agents/kit/workspace"
PAGES = {
    f"{WORKSPACE}/vault-pages/career.md": "/srv/memory/domains/career.md",
    f"{WORKSPACE}/vault-pages/goals.md": "/srv/memory/system/goals.md",
    f"{WORKSPACE}/vault-pages/CORE.md": "/srv/memory/CORE.md",
    f"{WORKSPACE}/vault-pages/health.md": "/srv/memory/domains/health.md",
    f"{WORKSPACE}/vault-pages/decision-matrix.md": "/srv/memory/system/decision-matrix.md",
}
PERSONA = [
    *(REPO / "defaults/agents/kit/workspace").glob("*.md"),
    REPO / "skills/needs-you/SKILL.md",
]


def test_the_vault_pages_are_read_only_file_mounts_in_kits_workspace_and_nothing_else():
    """Issue 1096: Kit's file tools stay in its workspace, so the pages are mounted in."""
    gateway = gateway_mounts("openclaw-gateway")
    for target, source in PAGES.items():
        assert gateway[target] == (source, ["ro"])
        assert target.endswith(".md") and source.endswith(".md")  # files, no directory
    vault_pages = [t for t in gateway if t.startswith(f"{WORKSPACE}/vault-pages")]
    assert sorted(vault_pages) == sorted(PAGES)
    # Only the gateway carries them; no other service of the project got them.
    compose = yaml.safe_load((REPO / "compose/openclaw/docker-compose.yml").read_text())
    for name in compose["services"]:
        if name != "openclaw-gateway":
            assert not [t for t in gateway_mounts(name) if "vault-pages" in t], name


def test_kits_file_tools_are_confined_and_no_other_agent_is():
    for agent_json in (REPO / "defaults/agents").glob("*/agent.json"):
        entries = json.loads(agent_json.read_text())["agents"]["entries"]
        fs = [(e.get("tools") or {}).get("fs") for e in entries.values()]
        want = [{"workspaceOnly": True}] if agent_json.parent.name == "kit" else [None]
        assert fs == want, agent_json


def test_every_vault_file_kits_persona_names_is_a_mounted_page_in_its_workspace():
    """A confined Kit can read only its workspace: the persona names no vault file
    outside it, and each in-workspace page it names is one of the mounts."""
    named = set()
    for path in PERSONA:
        text = path.read_text()
        assert not re.search(r"~/memory/[\w-]+\.md|~/memory/\w+/", text), path
        named |= set(re.findall(r"vault-pages/[\w-]+\.md", text))
    assert named == {
        "vault-pages/CORE.md",
        "vault-pages/health.md",
        "vault-pages/decision-matrix.md",
    }
    assert {f"{WORKSPACE}/{n}" for n in named} <= set(PAGES)


def test_every_mounted_page_has_a_data_flow_row_for_its_workspace_copy():
    allow = yaml.safe_load(
        (REPO / "scripts/lint/data-flow-allowlist.yaml").read_text()
    )["rows"]
    rows = {r["path"] for r in allow if r.get("store") == "vault" and "path" in r}
    for target in PAGES:
        host = target.replace("/home/node/.openclaw", "/srv/openclaw/config")
        assert host in rows
