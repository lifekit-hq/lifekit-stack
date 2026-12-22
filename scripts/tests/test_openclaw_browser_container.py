"""The browser tool's Chromium runs in a container of its own, not in the gateway.

Intent (the task's goal): Chromium leaves the gateway container, which holds the
bot tokens, the age key file, the Claude sign-ins and every chat database; the
browser container uses Chromium's own sandbox, mounts no state or secrets,
shares a network with the gateway alone, and the gateway keeps OpenClaw's
strict SSRF policy. Static checks on the files that decide that: the compose
project, the gateway Dockerfile, the platform patch, the host firewall ruleset,
Dependabot's config and the image bump workflow. The proof that a page really
opens through it is the live turn recorded on the pull request.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((REPO / "compose/openclaw/docker-compose.yml").read_text())
SERVICES = COMPOSE["services"]
BROWSER = SERVICES["openclaw-browser"]
GATEWAY = SERVICES["openclaw-gateway"]
PATCH = json.loads((REPO / "compose/openclaw-gateway/platform.patch.json").read_text())
DOCKERFILE = (REPO / "compose/openclaw-gateway/Dockerfile").read_text()
FIREWALL = (REPO / "scripts/firewall/lifekit-firewall.nft").read_text()
DEPENDABOT = yaml.safe_load((REPO / ".github/dependabot.yml").read_text())
BUMP_WORKFLOW = yaml.safe_load(
    (REPO / ".github/workflows/openclaw-browser-bump.yml").read_text()
)
SECCOMP = json.loads((REPO / "compose/openclaw/browser-seccomp.json").read_text())


def test_gateway_image_has_no_chromium():
    installs = [
        line
        for line in DOCKERFILE.splitlines()
        if not line.lstrip().startswith("#") and re.search(r"chrom", line, re.I)
    ]
    assert installs == []


def test_gateway_does_not_launch_a_browser_without_a_sandbox():
    # null deletes the live key on the next deploy (deploy-openclaw.sh), so it
    # can never sit at true again.
    assert PATCH["browser"]["noSandbox"] is None


def test_browser_image_is_pinned_by_digest():
    assert re.fullmatch(
        r"ghcr\.io/browserless/chromium:v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}",
        BROWSER["image"],
    )


def test_chromium_keeps_its_own_sandbox():
    assert BROWSER["environment"]["CHROME_SANDBOX"] == "true"
    assert BROWSER["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in BROWSER["security_opt"]
    assert "seccomp:./browser-seccomp.json" in BROWSER["security_opt"]
    for option in BROWSER["security_opt"]:
        assert "unconfined" not in option
    assert not BROWSER.get("privileged")


def test_lifekit_seccomp_rule_allows_exactly_the_four_sandbox_calls():
    # Checks the lifekit rule only (the last entry, marked by its comment). The
    # rest of the file is moby's default; it is not pinned here because a Docker
    # refresh changes it on purpose (docs/runbook.md, "The browser container").
    added = SECCOMP["syscalls"][-1]
    assert "lifekit addition" in added["comment"]
    assert added["action"] == "SCMP_ACT_ALLOW"
    assert "args" not in added and "includes" not in added
    assert sorted(added["names"]) == ["chroot", "clone", "clone3", "unshare"]
    assert SECCOMP["defaultAction"] == "SCMP_ACT_ERRNO"


def test_browser_container_mounts_no_state_and_publishes_nothing():
    assert "volumes" not in BROWSER
    assert "ports" not in BROWSER
    assert "env_file" not in BROWSER
    # Downloads have a folder of their own, in memory.
    assert BROWSER["environment"]["DOWNLOAD_DIR"] == "/downloads"
    assert any(t.split(":")[0] == "/downloads" for t in BROWSER["tmpfs"])
    assert BROWSER["read_only"] is True
    # With a read-only home Chromium's crash handler cannot start, so the home
    # is a tmpfs owned by the image user.
    assert "/home/blessuser:uid=999,gid=999,mode=0700" in BROWSER["tmpfs"]
    secrets = re.compile(r"TOKEN|SECRET|KEY|PASSWORD", re.I)
    assert [k for k in BROWSER["environment"] if secrets.search(k)] == []


def test_only_the_gateway_shares_the_browser_network():
    assert BROWSER["networks"] == ["browser"]
    members = [
        name
        for name, service in SERVICES.items()
        if "browser" in (service.get("networks") or [])
    ]
    assert sorted(members) == ["openclaw-browser", "openclaw-gateway"]
    # The CLI shares the gateway's network namespace, so it is a member in fact;
    # that is the same container's own tool, not another peer.
    assert SERVICES["openclaw-cli"]["network_mode"] == "service:openclaw-gateway"


def test_remote_profile_points_at_the_browser_service_under_the_default_ssrf_policy():
    browser = PATCH["browser"]
    profile = browser["profiles"][browser["defaultProfile"]]
    assert profile["attachOnly"] is True
    host = re.fullmatch(r"http://([a-z-]+):3000", profile["cdpUrl"])
    assert host and host.group(1) in SERVICES
    assert browser["ssrfPolicy"] == {"allowedHostnames": [host.group(1)]}
    assert BROWSER["environment"]["EXTERNAL"] == f"ws://{host.group(1)}:3000"
    # Private-network navigation stays blocked: nothing opens it up.
    assert "dangerouslyAllowPrivateNetwork" not in browser["ssrfPolicy"]


def test_network_bridge_name_is_the_one_the_firewall_restricts():
    network = COMPOSE["networks"]["browser"]
    bridge = network["driver_opts"]["com.docker.network.bridge.name"]
    assert len(bridge) <= 15  # IFNAMSIZ: the kernel refuses a longer name
    assert f'iifname "{bridge}" ip daddr != @non_public4 accept' in FIREWALL
    # Not matched by the trusted `br-*` bridges, which would reach the host.
    assert not bridge.startswith("br-")


def _dependabot_tracks(entry: dict, directory: str, name: str) -> bool:
    if entry["package-ecosystem"] not in ("docker", "docker-compose"):
        return False
    dirs = [entry.get("directory")] + entry.get("directories", [])
    if not any(d and fnmatch.fnmatch(directory, d) for d in dirs):
        return False
    allowed = [
        a["dependency-name"] for a in entry.get("allow", []) if "dependency-name" in a
    ]
    if allowed and not any(fnmatch.fnmatch(name, a) for a in allowed):
        return False
    # An ignore with versions or update-types still lets other versions through.
    ignored = [
        i["dependency-name"]
        for i in entry.get("ignore", [])
        if "versions" not in i and "update-types" not in i
    ]
    return not any(fnmatch.fnmatch(name, i) for i in ignored)


def test_the_browser_image_is_proposed_weekly_by_the_bump_workflow_not_dependabot():
    # The shared standard (G4) wants the 7-day wait before a version is
    # proposed; the age limit below is that wait plus the weekly check.
    # Dependabot skips its cooldown for a ghcr.io image, so it must not track
    # this one (an entry for the directory ignores it); the bump workflow
    # holds the wait (test_openclaw_browser_bump.py).
    assert [
        u
        for u in DEPENDABOT["updates"]
        if _dependabot_tracks(u, "/compose/openclaw", "browserless/chromium")
    ] == []
    on = BUMP_WORKFLOW[True]  # YAML 1.1 reads the bare key `on` as true
    [weekly] = on["schedule"]
    _, _, day_of_month, month, day_of_week = weekly["cron"].split()
    assert (day_of_month, month) == ("*", "*") and day_of_week.isdigit()
    runs = [s.get("run", "") for s in BUMP_WORKFLOW["jobs"]["bump"]["steps"]]
    assert any("scripts/openclaw-browser-bump.py --write" in r for r in runs)


# ─── The two-week age limit ─────────────────────────────────────────────────────

AGE_SCRIPT = REPO / "scripts/openclaw-browser-image-age.sh"
NOW = "1797897600"  # 2026-12-22T00:00:00Z


def _age(tmp_path: Path, created: str, running: bool = True):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        f'  ps) {"echo abc123" if running else ":"} ;;\n'
        "  inspect) echo sha256:img ;;\n"
        f"  image) echo {created} ;;\n"
        "esac\n"
    )
    (bin_dir / "docker").chmod(0o755)
    return subprocess.run(
        ["bash", str(AGE_SCRIPT)],
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "NOW_EPOCH": NOW},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("created", "ok"),
    [
        ("2026-12-22T03:41:04.896625698Z", True),  # built after "now": fresh
        ("2026-12-08T00:00:00Z", True),  # exactly 14 days
        ("2026-12-07T23:59:59Z", False),  # 14 days and a second: over the limit
        ("2026-11-23T15:53:18Z", False),
    ],
)
def test_image_age_limit_is_two_weeks(tmp_path, created, ok):
    result = _age(tmp_path, created)

    assert (result.returncode == 0) is ok, result.stdout + result.stderr


def test_image_age_is_unreadable_when_the_browser_is_not_running(tmp_path):
    result = _age(tmp_path, "2026-12-22T00:00:00Z", running=False)

    assert result.returncode == 1
    assert "not running" in result.stderr
