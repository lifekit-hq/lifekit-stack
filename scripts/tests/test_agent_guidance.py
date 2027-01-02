"""The shared persona blocks through OpenClaw's Agent Guidance plugin.

Intent: the dev-problems, a2a-envelope and receipts blocks reach every agent with a
door through the plugin, and the owner's profile reaches every agent through
`sharedUserDir`, instead of one copy per workspace. The installer runs for real
against scratch folders and a stand-in docker; the shipped config is read as it is.
What the prompts really carry is the probe's (scripts/guidance-probe/run.sh).
"""

from __future__ import annotations

import fnmatch
import json
import os
import subprocess
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/ensure-agent-guidance.sh"
SHARED = REPO / "defaults/agents/shared"
PATCH = json.loads((REPO / "compose/openclaw-gateway/platform.patch.json").read_text())
ENTRY = PATCH["plugins"]["entries"]["agent-guidance"]
FILES = ("dev-problems.md", "a2a-envelope.md", "receipts.md")
COMPOSE = yaml.safe_load((REPO / "compose/openclaw/docker-compose.yml").read_text())


def run(tmp_path, *args, gateway="gw1", enabled=True, reload_exit=0):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    docker = bindir / "docker"
    docker.write_text(
        '#!/bin/sh\necho "$*" >> "$DOCKER_LOG"\n'
        'case "$1" in ps) [ -n "$GATEWAY" ] && echo "$GATEWAY" ;; esac\n'
        'case "$*" in *" reload "*) exit "${RELOAD_EXIT:-0}" ;; esac\nexit 0\n'
    )
    docker.chmod(0o755)
    config = tmp_path / "config"
    config.mkdir(exist_ok=True)
    plugins = {
        "allow": ["agent-guidance"],
        "entries": {"agent-guidance": {"enabled": enabled}},
    }
    (config / "openclaw.json").write_text(json.dumps({"plugins": plugins}))
    (tmp_path / "docker.log").touch()
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        env={
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "GATEWAY": gateway,
            "RELOAD_EXIT": str(reload_exit),
            "DOCKER_LOG": str(tmp_path / "docker.log"),
            "OPENCLAW_CONFIG_DIR": str(config),
            "OPENCLAW_GUIDANCE_DIR": str(tmp_path / "guidance"),
            "LIFEKIT_INSTALLED_DIR": str(tmp_path / "installed"),
        },
        capture_output=True,
        text=True,
    )


def docker_log(tmp_path):
    return (tmp_path / "docker.log").read_text()


def test_the_three_blocks_are_installed_without_their_marker_lines(tmp_path):
    r = run(tmp_path)
    assert r.returncode == 0, r.stderr
    folder = tmp_path / "guidance"
    assert sorted(p.name for p in folder.iterdir()) == sorted(FILES)
    for name in FILES:
        text = (folder / name).read_text()
        assert "lifekit:" not in text and text.startswith("## ")
        assert oct((folder / name).stat().st_mode & 0o777) == "0o644"
        source = (SHARED / name).read_text().splitlines()
        assert text.splitlines() == [ln for ln in source if not ln.startswith("<!--")]


def test_a_second_run_changes_and_reloads_nothing(tmp_path):
    run(tmp_path)
    (tmp_path / "docker.log").write_text("")
    r = run(tmp_path)
    assert r.returncode == 0, r.stderr
    assert "wrote" not in r.stdout
    assert "reload" not in docker_log(tmp_path)


def test_a_changed_file_is_put_right_and_the_running_plugin_reloads(tmp_path):
    run(tmp_path)
    (tmp_path / "guidance/receipts.md").write_text("edited by hand\n")
    (tmp_path / "docker.log").write_text("")
    r = run(tmp_path)
    assert r.returncode == 0, r.stderr
    assert "wrote" in r.stdout and "receipts.md" in r.stdout
    assert "Owner asks" in (tmp_path / "guidance/receipts.md").read_text()
    assert "exec gw1 openclaw plugins reload agent-guidance" in docker_log(tmp_path)


def test_a_reload_that_fails_fails_the_install(tmp_path):
    run(tmp_path)
    (tmp_path / "guidance/receipts.md").write_text("edited by hand\n")
    r = run(tmp_path, reload_exit=1)
    assert r.returncode != 0
    assert "reloaded agent-guidance" not in r.stdout


def test_no_reload_before_the_patch_enables_the_plugin_or_without_a_gateway(tmp_path):
    r = run(tmp_path, enabled=False)
    assert r.returncode == 0, r.stderr
    assert "not enabled in the live config yet" in r.stdout
    assert "reload" not in docker_log(tmp_path)
    other = tmp_path / "second"
    other.mkdir()
    r = run(other, gateway="")
    assert r.returncode == 0, r.stderr
    assert "no running openclaw-gateway container" in r.stdout


def test_the_check_fails_while_the_plugin_is_not_loaded(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    docker = bindir / "docker"
    docker.write_text(
        '#!/bin/sh\ncase "$1" in ps) echo gw1 ;; exec) echo \'{"plugins": []}\' ;; esac\n'
    )
    docker.chmod(0o755)
    r = subprocess.run(
        ["bash", str(SCRIPT), "--check"],
        env={**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
    )
    assert r.returncode == 1
    assert "agent guidance: agent-guidance is not installed in the gateway" in r.stderr


def test_the_envelope_block_carries_the_fields_and_the_ack():
    text = (SHARED / "a2a-envelope.md").read_text()
    for field in (
        '"a2a":1',
        '"thread"',
        '"from"',
        '"to"',
        '"type"',
        '"turn"',
        '"reply_expected"',
        '"deadline"',
        '"origin"',
        '"owner"',
        '"class"',
        '"fingerprint"',
        '"acceptance"',
        '"body"',
    ):
        assert field in text, field
    assert "`type: ack`" in text
    assert "before any work or reply" in text
    assert "`submitted` or `rejected`" in text
    assert "where the item now lives" in text
    assert "no second item" in text and "`state: working`" in text
    assert "never re-send" in text
    assert "Envelope and receipt at every door" in text


def test_the_receipts_block_states_the_rule_and_its_doors():
    text = (SHARED / "receipts.md").read_text()
    assert "receipt in the intake store in the turn it is said" in text
    for field in ("origin", "owner", "class", "fingerprint", "acceptance", "thread"):
        assert f"`{field}`" in text, field
    assert "decision 0016 envelope" in text
    assert "shows the owner the receipt id" in text
    assert 'Never "save it for later"' in text
    assert "Reversible work needs no second go from the owner" in text
    point4 = next(ln for ln in text.splitlines() if ln.startswith("4. Reversible work"))
    assert "decision 0017 row M2" in point4 and "decision 0017 row H1" in point4
    assert point4.index("row M2") < point4.index("cannot be undone")
    assert point4.index("cannot be undone") < point4.index("row H1")
    assert "`file_intake`" in text and "intake projects" in text
    assert "agent-to-agent envelope to Kit" in text
    assert "write the failure itself to the intake store" in text
    assert "Never hand the item back to the owner" in text


def test_the_shipped_plugin_entry_is_enabled_for_the_agents_with_a_door():
    assert "agent-guidance" in PATCH["plugins"]["allow"]
    assert ENTRY["enabled"] is True
    # The plugin's native before_prompt_build hook needs both permissions.
    assert ENTRY["hooks"] == {
        "allowConversationAccess": True,
        "allowPromptModification": True,
    }
    config = ENTRY["config"]
    assert config["directory"] == "/home/node/agent-guidance"
    assert config["append"] == list(FILES) and "prepend" not in config
    # Its limits: 1 to 8 files of at most 16 KiB each, 64 KiB together.
    sizes = [len((SHARED / n).read_bytes()) for n in FILES]
    assert 1 <= len(sizes) <= 8 and max(sizes) <= 16 * 1024 and sum(sizes) <= 64 * 1024
    # Exactly the agents whose definition leaves a door open get the blocks.
    doorless = set()
    for path in (REPO / "defaults/agents").glob("*/agent.json"):
        ((agent, entry),) = json.loads(path.read_text())["agents"]["entries"].items()
        tools = entry.get("tools") or {}
        denied = any(
            fnmatch.fnmatchcase("devclaw__file_intake", p)
            for p in tools.get("deny") or []
        )
        if (tools.get("agentToAgent") or {}).get("send") == [] and denied:
            doorless.add(agent)
    every = {p.parent.name for p in (REPO / "defaults/agents").glob("*/agent.json")}
    assert doorless == {"reader"}
    assert set(config["agents"]) == every - doorless


def test_every_agent_reads_the_shared_user_md_the_gateway_mounts():
    mounts = {}
    for service in ("openclaw-gateway", "openclaw-cli"):
        volumes = COMPOSE["services"][service]["volumes"]
        mounts[service] = {
            v.split("}:", 1)[1]
            for v in volumes
            if "/home/node/agent-guidance" in v or "/home/node/openclaw-user" in v
        }
        assert mounts[service] == {
            "/home/node/agent-guidance:ro",
            "/home/node/openclaw-user:ro",
        }, service
    for path in (REPO / "defaults/agents").glob("*/agent.json"):
        ((agent, entry),) = json.loads(path.read_text())["agents"]["entries"].items()
        assert entry["sharedUserDir"] == "/home/node/openclaw-user", agent


def probe_verdict(tmp_path, prompts):
    """The probe's verdict over canned model requests: {marker: prompt text}."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "guidance_verdict", REPO / "scripts/guidance-probe/verdict.py"
    )
    verdict = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verdict)
    blocks = {
        "dev-problems": "BLOCK-A",
        "a2a-envelope": "BLOCK-B",
        "receipts": "BLOCK-C",
    }
    plan = {
        "files": {f"{n}.md": n for n in blocks},
        "blocks": blocks,
        "agents": [
            {"id": "kit", "blocks": [f"{n}.md" for n in blocks], "shared_user": False}
        ],
    }
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    (tmp_path / "mock.log").write_text(
        "".join(
            json.dumps({"req": {"system": p, "messages": [{"content": m}]}}) + "\n"
            for m, p in prompts.items()
        )
    )
    return verdict.judge(tmp_path)


def test_the_probe_names_each_block_a_prompt_misses(tmp_path):
    full = "BLOCK-A BLOCK-B BLOCK-C"
    lines = probe_verdict(
        tmp_path, {"probe-turn:kit go": full, "probe-cron:kit go": "BLOCK-A BLOCK-C"}
    )
    assert [ln for ln in lines if ln.startswith("MISS")] == [
        "MISS a2a-envelope kit cron (wanted 1, found 0)"
    ]


def test_the_probe_is_red_for_a_turn_that_made_no_request_or_a_block_said_twice(
    tmp_path,
):
    lines = probe_verdict(
        tmp_path, {"probe-turn:kit go": "BLOCK-A BLOCK-B BLOCK-C BLOCK-C"}
    )
    assert "MISS receipts kit turn (wanted 1, found 2)" in lines
    assert "MISS no-request kit cron" in lines
