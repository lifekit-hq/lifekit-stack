"""The signed-in browser: the kit-browser service and its image recipe.

Intent (the task's goal, "Give Kit a browser on lifekit-vps that keeps the
owner's site sign-ins"): OpenClaw's own sandbox browser recipe, built at the
gateway's pinned tag, with four fixes, a relay change and the same hardening as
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


def test_the_stack_gives_chromium_time_to_exit_and_runs_headed_with_a_fixed_hostname():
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
    make("websockify", f'echo "websockify: started" >> {log}\nsleep 5\n')
    make(
        "x11vnc",
        f'if [[ "$1" == "-storepasswd" ]]; then echo "x11vnc: stored $2" >> {log}; : > "$3"; exit 0; fi\n'
        f'echo "x11vnc: args $*" >> {log}\n'
        f"trap 'echo \"x11vnc: TERM\" >> {log}; exit 0' TERM\nwhile true; do sleep 0.1; done\n",
    )
    make(
        "python3",
        f"trap 'echo \"relay: TERM\" >> {log}; exit 0' TERM\nwhile true; do sleep 0.1; done\n",
    )
    return bin_dir


def _start(
    tmp_path: Path, patched: bool, token: str = "t", vnc_password: str = ""
) -> subprocess.Popen:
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
        "OPENCLAW_BROWSER_VNC_PASSWORD": vnc_password,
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


def _run_and_stop(tmp_path: Path, patched: bool, vnc_password: str = "") -> list[str]:
    proc = _start(tmp_path, patched, vnc_password=vnc_password)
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


# ── the screen-sharing server and the Desktop panel's side of it ─────────────
# Intent: the captain's pick on LIS-792, "turn on the screen-sharing server in
# Kit's browser recipe, password-protected and reachable only on the browsers'
# private network", with no noVNC page, and the Desktop panel attached to it.


def test_the_patched_entrypoint_serves_the_screen_with_a_password_and_no_novnc_page(
    tmp_path,
):
    lines = _run_and_stop(tmp_path, patched=True, vnc_password="s3cr3tpw")

    args = next(x for x in lines if x.startswith("x11vnc: args"))
    assert "-rfbauth" in args and "-rfbport 5900" in args
    assert "-localhost" not in args  # the forwarder is another container
    assert "x11vnc: stored s3cr3tpw" in lines
    assert "x11vnc: TERM" in lines
    assert not any(x.startswith("websockify") for x in lines)


def test_the_patched_entrypoint_serves_no_screen_without_a_password(tmp_path):
    lines = _run_and_stop(tmp_path, patched=True)

    assert not any(x.startswith("x11vnc") for x in lines)


def test_the_stock_entrypoint_serves_the_screen_on_loopback_beside_a_novnc_page():
    stock = UPSTREAM.read_text()

    assert "websockify" in stock and "-localhost" in stock


def test_the_screen_port_is_exposed_to_the_browser_network_and_never_published():
    assert "5900" in KIT["expose"]
    assert "ports" not in KIT
    assert KIT["environment"]["OPENCLAW_BROWSER_VNC_PASSWORD"].startswith(
        "${KIT_BROWSER_VNC_PASSWORD"
    )
    assert KIT["environment"]["TZ"] == "Europe/Dublin"


def test_the_forwarder_binds_the_gateways_loopback_and_adds_no_network_or_port():
    fwd = SERVICES["services"]["kit-browser-screen"]
    port = PATCH["desktop"]["host"]["port"]

    assert fwd["network_mode"] == "service:openclaw-gateway"
    assert fwd["entrypoint"] == [
        "socat",
        f"TCP-LISTEN:{port},bind=127.0.0.1,fork,reuseaddr",
        f"TCP:kit-browser:{port}",
    ]
    assert "ports" not in fwd and "networks" not in fwd
    assert fwd["cap_drop"] == ["ALL"] and fwd["read_only"] is True
    assert "socat" in DOCKERFILE and "x11vnc" in DOCKERFILE


def test_the_desktop_panel_attaches_to_the_forwarded_port_with_the_password_file():
    host = PATCH["desktop"]["host"]
    gateway = SERVICES["services"]["openclaw-gateway"]

    assert host["enabled"] is True and host["port"] == 5900
    # The gateway keeps the image's own entrypoint; the password arrives as a
    # compose secret from the environment, never through a shell script.
    assert "entrypoint" not in gateway
    assert "KIT_BROWSER_VNC_PASSWORD" not in gateway.get("environment", {})
    assert gateway["secrets"] == [
        {
            "source": "kit-browser-vnc-password",
            "target": "kit-browser-vnc-password",
            "mode": "0400",
            "uid": "1000",
        }
    ]
    assert SERVICES["secrets"]["kit-browser-vnc-password"] == {
        "environment": "KIT_BROWSER_VNC_PASSWORD"
    }
    assert host["passwordFile"] == "/run/secrets/kit-browser-vnc-password"


# ── the relay, as the gateway calls it ───────────────────────────────────────


def _relay_source(patched: bool, tmp_path: Path) -> Path:
    text = _entrypoint(tmp_path, patched).read_text()
    body = text.split("python3 - <<'PY' &\n", 1)[1].split("\nPY\n", 1)[0]
    path = tmp_path / "relay.py"
    path.write_text(body)
    return path


def _free_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _get(port: int, host: str, auth: str | None) -> str:
    import socket

    request = f"GET /json/version HTTP/1.1\r\nHost: {host}\r\n"
    if auth:
        request += f"Authorization: {auth}\r\n"
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall((request + "Connection: close\r\n\r\n").encode())
        data = b""
        while chunk := s.recv(4096):
            data += chunk
    return data.decode().split("\r\n", 1)[0]


def _chromium_like_upstream(port: int):
    """Answers as Chromium's DevTools server does: 500 for a Host that is a name."""
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            host = self.headers.get("Host", "").rsplit(":", 1)[0]
            ok = host == "localhost" or re.fullmatch(r"[0-9.]+|\[[0-9a-f:]+\]", host)
            self.send_response(200 if ok else 500)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _relay_status(tmp_path: Path, patched: bool, host: str, auth: str | None) -> str:
    listen, upstream = _free_port(), _free_port()
    server = _chromium_like_upstream(upstream)
    relay = subprocess.Popen(
        ["python3", str(_relay_source(patched, tmp_path))],
        env={
            "OPENCLAW_BROWSER_CDP_PORT": str(listen),
            "OPENCLAW_BROWSER_CHROME_CDP_PORT": str(upstream),
            "OPENCLAW_BROWSER_CDP_AUTH_TOKEN": "secret",
            "PATH": "/usr/bin:/bin",
        },
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert relay.stdout.readline().startswith("[sandbox] CDP relay started")
        return _get(listen, host, auth)
    finally:
        relay.kill()
        server.shutdown()


BASIC = "Basic " + __import__("base64").b64encode(b"openclaw:secret").decode()


def test_the_relay_serves_the_gateways_call_by_name_with_the_token_as_basic_password(
    tmp_path,
):
    assert _relay_status(tmp_path, True, "kit-browser:9222", BASIC).endswith("200 OK")


def test_the_relay_serves_a_loopback_call_with_the_bearer_token(tmp_path):
    status = _relay_status(tmp_path, True, "127.0.0.1:9222", "Bearer secret")
    assert status.endswith("200 OK")


def test_the_relay_refuses_a_call_without_the_token(tmp_path):
    assert " 401 " in _relay_status(tmp_path, True, "kit-browser:9222", None)


def test_the_stock_relay_passes_the_named_host_on_and_chromium_refuses_it(tmp_path):
    assert " 500 " in _relay_status(tmp_path, False, "kit-browser:9222", BASIC)
