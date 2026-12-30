"""The signed-in browser: the kit-browser service and its image recipe.

Intent (the task's goal, "Give Kit a browser on lifekit-vps that keeps the
owner's site sign-ins"): OpenClaw's own sandbox browser recipe, built at the
gateway's pinned tag, with three fixes and the same hardening as
openclaw-browser. The fixtures are OpenClaw v2026.12.14's real
sandbox-browser-entrypoint.sh. The live proof (cookies surviving a recreate, a
turn on the profile) is the pull request's, not these tests'.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
DIR = REPO / "compose/openclaw/kit-browser"
UPSTREAM = (
    REPO / "scripts/tests/fixtures/openclaw-sandbox-browser-entrypoint-v2026.12.14.txt"
)
SERVICES = yaml.safe_load((REPO / "compose/openclaw/docker-compose.yml").read_text())
KIT = SERVICES["services"]["kit-browser"]
PUBLIC = SERVICES["services"]["openclaw-browser"]
DOCKERFILE = (DIR / "Dockerfile").read_text()
GATEWAY_DOCKERFILE = (REPO / "compose/openclaw-gateway/Dockerfile").read_text()
PATCH = json.loads((REPO / "compose/openclaw-gateway/platform.patch.json").read_text())


def test_the_recipe_is_fetched_at_the_tag_the_gateway_runs_and_held_to_its_checksum():
    gateway_tag = re.search(
        r"^FROM ghcr.io/openclaw/openclaw:(\S+)$", GATEWAY_DOCKERFILE, re.M
    )
    tag = re.search(r"^ARG OPENCLAW_TAG=(\S+)$", DOCKERFILE, re.M)
    pin = re.search(r"^ARG ENTRYPOINT_SHA256=([0-9a-f]{64})$", DOCKERFILE, re.M)

    assert gateway_tag and tag and pin
    assert tag.group(1) == "v" + gateway_tag.group(1)
    assert pin.group(1) == hashlib.sha256(UPSTREAM.read_bytes()).hexdigest()


def test_the_service_has_the_hardening_of_the_public_browser():
    assert KIT["cap_drop"] == ["ALL"]
    assert KIT["security_opt"] == PUBLIC["security_opt"]
    assert KIT["read_only"] is True
    assert KIT["deploy"]["resources"]["limits"] == {"memory": "1536m", "pids": 512}
    assert KIT["shm_size"] == "1g"
    assert KIT["networks"] == ["browser"]
    assert "ports" not in KIT


def test_the_profile_is_a_named_volume_under_a_private_tmpfs_home():
    assert KIT["volumes"] == ["kit-browser-profile:/tmp/openclaw-home/.chrome"]
    assert "kit-browser-profile" in SERVICES["volumes"]
    home = [t for t in KIT["tmpfs"] if t.startswith("/tmp/openclaw-home:")]
    assert len(home) == 1 and "mode=0700" in home[0]


def test_the_stack_names_what_makes_a_stop_safe_for_the_cookies():
    assert KIT["stop_grace_period"] == "30s"
    assert KIT["hostname"] == "kit-browser"
    assert KIT["environment"]["OPENCLAW_BROWSER_ENABLE_NOVNC"] == "0"
    assert KIT["environment"]["OPENCLAW_BROWSER_HEADLESS"] == "0"
    assert KIT["environment"]["OPENCLAW_BROWSER_CDP_PORT"] == "9222"


def test_the_relay_token_reaches_the_browser_and_the_profile_url_uses_it():
    assert KIT["environment"]["OPENCLAW_BROWSER_CDP_AUTH_TOKEN"].startswith(
        "${KIT_BROWSER_CDP_TOKEN"
    )
    profile = PATCH["browser"]["profiles"]["signed-in"]
    assert profile == {
        "cdpUrl": "http://openclaw:${KIT_BROWSER_CDP_TOKEN}@kit-browser:9222",
        "attachOnly": True,
    }


def test_the_public_browser_stays_the_default_profile():
    assert PATCH["browser"]["defaultProfile"] == "container"


def test_chromium_policy_blocks_saved_passwords_cards_addresses_sign_in_and_sync():
    assert json.loads((DIR / "policy.json").read_text()) == {
        "PasswordManagerEnabled": False,
        "AutofillCreditCardEnabled": False,
        "AutofillAddressEnabled": False,
        "BrowserSignin": 0,
        "SyncDisabled": True,
    }
    assert "/etc/chromium/policies/managed/" in DOCKERFILE


def test_the_off_box_backup_does_not_reach_the_profile():
    backup = (REPO / "scripts/offbox-backup/offbox_backup.py").read_text()
    assert "kit-browser" not in backup and "/var/lib/docker/volumes" not in backup


# ── the patched entrypoint, run against fake Chromium, Xvfb and relay ────────


def _entrypoint(tmp_path: Path, patched: bool) -> Path:
    script = tmp_path / "entrypoint.sh"
    shutil.copy(UPSTREAM, script)
    if patched:
        subprocess.run(
            ["patch", "--fuzz=0", "-p0", str(script), str(DIR / "entrypoint.patch")],
            check=True,
            capture_output=True,
        )
    text = script.read_text().replace(
        "export HOME=/tmp/openclaw-home", f"export HOME={tmp_path}/home"
    )
    script.write_text(text)
    return script


def _fakes(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "log"

    def make(name: str, body: str) -> None:
        f = bin_dir / name
        f.write_text("#!/usr/bin/env bash\n" + body)
        f.chmod(0o755)

    make(
        "chromium",
        f'echo "chromium: args $*" >> {log}\n'
        f'ls {tmp_path}/home/.chrome | grep -c Singleton | sed "s/^/chromium: locks /" >> {log}\n'
        f'trap \'echo "chromium: TERM" >> {log}; sleep 0.6; echo "chromium: exited" >> {log}; exit 0\' TERM\n'
        "while true; do sleep 0.1; done\n",
    )
    make(
        "Xvfb",
        f"trap 'echo \"Xvfb: TERM\" >> {log}; exit 0' TERM\nwhile true; do sleep 0.1; done\n",
    )
    make("curl", "exit 0\n")
    make(
        "python3",
        f"trap 'echo \"relay: TERM\" >> {log}; exit 0' TERM\nwhile true; do sleep 0.1; done\n",
    )
    return bin_dir


def _start(tmp_path: Path, patched: bool, token: str = "t") -> subprocess.Popen:
    script = _entrypoint(tmp_path, patched)
    bin_dir = _fakes(tmp_path)
    chrome = tmp_path / "home/.chrome"
    chrome.mkdir(parents=True)
    for lock in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        (chrome / lock).write_text("old-host-1234")
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "OPENCLAW_BROWSER_CDP_AUTH_TOKEN": token,
        "OPENCLAW_BROWSER_ENABLE_NOVNC": "0",
    }
    return subprocess.Popen(
        ["bash", str(script)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def _wait_for(path: Path, text: str, timeout: float = 10.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if path.exists() and text in path.read_text():
            return
        time.sleep(0.05)
    raise AssertionError(
        f"{text!r} never reached {path}: {path.read_text() if path.exists() else ''}"
    )


def _run_and_stop(tmp_path: Path, patched: bool) -> list[str]:
    proc = _start(tmp_path, patched)
    log = tmp_path / "log"
    _wait_for(log, "chromium: args")
    time.sleep(1.0)  # past the CDP probe and the relay start
    proc.send_signal(signal.SIGTERM)
    proc.wait(timeout=30)
    return log.read_text().splitlines()


def test_the_patched_entrypoint_drops_no_zygote_and_clears_stale_locks(tmp_path):
    lines = _run_and_stop(tmp_path, patched=True)

    args = next(x for x in lines if x.startswith("chromium: args"))
    assert "--no-zygote" not in args and "--no-sandbox" not in args
    assert "chromium: locks 0" in lines


def test_the_patched_entrypoint_stops_chromium_before_xvfb(tmp_path):
    lines = _run_and_stop(tmp_path, patched=True)

    assert lines.index("chromium: exited") < lines.index("Xvfb: TERM")
    assert lines.index("chromium: exited") < lines.index("relay: TERM")


def test_the_stock_entrypoint_shows_the_faults_the_patch_fixes(tmp_path):
    lines = _run_and_stop(tmp_path, patched=False)

    args = next(x for x in lines if x.startswith("chromium: args"))
    assert "--no-zygote" in args
    assert "chromium: locks 3" in lines
    assert lines.index("Xvfb: TERM") < lines.index("chromium: exited")


def test_the_patched_entrypoint_refuses_to_run_without_a_relay_token(tmp_path):
    proc = _start(tmp_path, patched=True, token="")
    out, _ = proc.communicate(timeout=30)

    assert proc.returncode == 1
    assert "CDP auth token unset" in out
