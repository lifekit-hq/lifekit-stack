"""The public Funnel comes from compose/edge/funnel.json, applied whole.

Intent: adding one public path must never drop another or turn off the 443
Funnel. A hand-run `tailscale serve --set-path` that published /memory-mcp did
both on the reference host (443 went tailnet-only and /learn-mcp vanished), and
the old allowlist check stayed green through it. The deploy's check must turn
any such difference red.

scripts/funnel/install-funnel.sh runs here against a fake tailscaled LocalAPI on
a unix socket. It answers the two calls the applier makes the way tailscaled
1.104.5 does (ipn/localapi/serve.go): GET serve-config returns the config and
its ETag, and POST serve-config with a stale If-Match is a 412. The starting
config is the reference host's own (fixtures/funnel/, tailnet name replaced).
"""

from __future__ import annotations

import copy
import hashlib
import http.server
import json
import os
import re
import shutil
import socketserver
import subprocess
import tempfile
from pathlib import Path

import pytest

from fakeserver import serve, stop

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/funnel/install-funnel.sh"
DECLARATION = REPO / "compose/edge/funnel.json"
LIVE = json.loads(
    (Path(__file__).parent / "fixtures/funnel/serve-config-2026-12-25.json").read_text()
)
NAME = "box.example.ts.net"
KEY = f"{NAME}:443"
LEARN = {"/learn-mcp": {"Proxy": "http://127.0.0.1:18896/mcp"}}
MEMORY = {"/memory-mcp": {"Proxy": "http://127.0.0.1:18897/mcp"}}


def etag(cfg) -> str:
    return hashlib.sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()


class FakeTailscaled(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, path: Path, cfg: dict):
        self.cfg = copy.deepcopy(cfg)
        self.posts: list[dict] = []  # every accepted write
        self.refused = 0  # writes refused for a stale If-Match
        self.before_write = None  # a concurrent change, made once before the next write
        super().__init__(str(path), Handler)


class Handler(http.server.BaseHTTPRequestHandler):
    server: FakeTailscaled

    def log_message(self, *_):
        pass

    def _send(self, status, body=b"", headers=()):
        self.send_response(status)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers["Host"] != "local-tailscaled.sock":
            return self._send(403, b"invalid localapi request")
        if self.path == "/localapi/v0/serve-config":
            body = json.dumps(self.server.cfg).encode()
            return self._send(200, body, [("Etag", etag(self.server.cfg))])
        if self.path == "/localapi/v0/status?peers=false":
            return self._send(
                200, json.dumps({"Self": {"DNSName": NAME + "."}}).encode()
            )
        self._send(404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.server.before_write:
            self.server.before_write(self.server.cfg)
            self.server.before_write = None
        match = self.headers.get("If-Match", "")
        if match and match != etag(self.server.cfg):
            self.server.refused += 1
            return self._send(412, b"etag mismatch")
        self.server.cfg = body
        self.server.posts.append(body)
        self._send(200)


@pytest.fixture
def sock(tmp_path):
    # A unix socket path must fit in 108 bytes; a deep TMPDIR makes tmp_path longer.
    short = len(str(tmp_path)) < 80
    d = tmp_path if short else Path(tempfile.mkdtemp(prefix="ts-", dir="/tmp"))
    yield d / "tailscaled.sock"
    if not short:
        shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def tailscaled(sock):
    started = []

    def _start(cfg):
        server = serve(FakeTailscaled(sock, cfg))
        started.append(server)
        return server

    yield _start
    for s in started:
        stop(s)


@pytest.fixture
def run(tmp_path, sock):
    def _run(*args, declaration=None):
        env = {
            **os.environ,
            "TAILSCALED_SOCKET": str(sock),
            "INSTALL_ROOT": str(tmp_path / "root"),
            "LIFEKIT_INSTALLED_DIR": str(tmp_path / "installed"),
            "FUNNEL_BACKUP_DIR": str(tmp_path / "backups"),
        }
        if declaration is not None:
            path = tmp_path / "declaration.json"
            path.write_text(
                declaration if isinstance(declaration, str) else json.dumps(declaration)
            )
            env["FUNNEL_DECLARATION"] = str(path)
        return subprocess.run(
            ["bash", str(SCRIPT), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    return _run


def with_443(handlers: dict, funnel: bool = True) -> dict:
    cfg = copy.deepcopy(LIVE)
    cfg["Web"][KEY] = {"Handlers": copy.deepcopy(handlers)}
    if funnel:
        cfg["AllowFunnel"] = {KEY: True}
    else:
        cfg.pop("AllowFunnel", None)
    return cfg


def others(cfg: dict) -> dict:
    """Everything in a serve config except the 443 listener and the Funnel flags."""
    rest = copy.deepcopy(cfg)
    rest.pop("AllowFunnel", None)
    rest["TCP"].pop("443", None)
    rest["Web"].pop(KEY, None)
    return rest


# The reference host just after the hand-run publish: 443 tailnet-only, the
# old root and /memory-mcp served, /learn-mcp gone.
INCIDENT = with_443({"/": {"Proxy": "http://localhost:3200"}, **MEMORY}, funnel=False)


def test_each_declared_path_reaches_its_own_loopback_edge_entrypoint():
    # The two public connectors; a target off its edge entrypoint would publish
    # a path to nothing, or to another service.
    yaml = pytest.importorskip("yaml")
    compose = yaml.safe_load((REPO / "compose/edge/docker-compose.yml").read_text())
    traefik = compose["services"]["traefik"]
    declared = json.loads(DECLARATION.read_text())["funnel"]
    assert sorted(declared) == ["443"]
    assert sorted(declared["443"]) == ["/learn-mcp", "/memory-mcp"]
    for path, target in declared["443"].items():
        port = re.fullmatch(r"http://127\.0\.0\.1:(\d+)/mcp", target).group(1)
        assert f"--entrypoints.{path[1:]}.address=:{port}" in traefik["command"]
        assert f"127.0.0.1:{port}:{port}" in traefik["ports"]


def test_apply_restores_the_dropped_path_and_funnel_in_one_write(
    tailscaled, run, tmp_path
):
    ts = tailscaled(INCIDENT)
    r = run()
    assert r.returncode == 0, r.stderr
    assert len(ts.posts) == 1
    assert ts.cfg["AllowFunnel"] == {KEY: True}
    assert ts.cfg["TCP"]["443"] == {"HTTPS": True}
    assert ts.cfg["Web"][KEY] == {"Handlers": {**LEARN, **MEMORY}}
    assert others(ts.cfg) == others(INCIDENT)
    assert "public paths :443/learn-mcp, :443/memory-mcp" in r.stdout
    assert "  + :443/learn-mcp -> http://127.0.0.1:18896/mcp" in r.stdout
    assert json.loads((tmp_path / "installed/funnel").read_text())["commit"]


def test_adding_a_declared_path_keeps_every_other_path_and_funnel_on(
    tailscaled, run, tmp_path
):
    ts = tailscaled(LIVE)
    declared = json.loads(DECLARATION.read_text())
    declared["funnel"]["443"]["/example"] = "http://127.0.0.1:18898/mcp"
    r = run(declaration=declared)
    assert r.returncode == 0, r.stderr
    assert len(ts.posts) == 1
    assert ts.cfg["AllowFunnel"] == {KEY: True}
    assert ts.cfg["Web"][KEY] == {
        "Handlers": {
            **LEARN,
            **MEMORY,
            "/example": {"Proxy": "http://127.0.0.1:18898/mcp"},
        }
    }
    assert others(ts.cfg) == others(LIVE)
    # An edited copy (the runbook's pause at once) never marks the checkout's
    # declaration as applied.
    assert not (tmp_path / "installed/funnel").exists()
    assert "funnel is not stamped" in r.stdout


def test_apply_makes_undeclared_funnel_private_and_keeps_the_port_served(
    tailscaled, run
):
    # `tailscale funnel --bg 443` once put 443 / -> http://127.0.0.1:443 on the
    # public edge; Funnel on a tailnet-only port is the other way to leak.
    cfg = with_443({"/": {"Proxy": "http://127.0.0.1:443"}, **LEARN, **MEMORY})
    cfg["AllowFunnel"][f"{NAME}:18790"] = True
    ts = tailscaled(cfg)
    r = run()
    assert r.returncode == 0, r.stderr
    assert ts.cfg["AllowFunnel"] == {KEY: True}
    assert ts.cfg["Web"][KEY] == {"Handlers": {**LEARN, **MEMORY}}
    assert ts.cfg["Web"][f"{NAME}:18790"] == LIVE["Web"][f"{NAME}:18790"]
    assert "  - :443/ -> http://127.0.0.1:443 (no longer public)" in r.stdout
    assert "  - :18790/ -> http://127.0.0.1:18890 (no longer public)" in r.stdout


def test_apply_writes_nothing_when_the_live_funnel_is_already_declared(
    tailscaled, run, tmp_path
):
    ts = tailscaled(LIVE)
    r = run()
    assert r.returncode == 0, r.stderr
    assert ts.posts == []
    assert "already as declared; nothing written" in r.stdout
    assert not (tmp_path / "backups").exists()
    assert (tmp_path / "installed/funnel").is_file()


def test_apply_reads_again_when_the_config_changes_before_its_write(tailscaled, run):
    ts = tailscaled(INCIDENT)

    def someone_adds_a_tailnet_port(cfg):
        cfg["TCP"]["8000"] = {"HTTPS": True}
        cfg["Web"][f"{NAME}:8000"] = {
            "Handlers": {"/": {"Proxy": "http://127.0.0.1:8000"}}
        }

    ts.before_write = someone_adds_a_tailnet_port
    r = run()
    assert r.returncode == 0, r.stderr
    assert ts.refused == 1 and len(ts.posts) == 1
    assert ts.cfg["Web"][f"{NAME}:8000"] == {
        "Handlers": {"/": {"Proxy": "http://127.0.0.1:8000"}}
    }
    assert ts.cfg["Web"][KEY] == {"Handlers": {**LEARN, **MEMORY}}
    assert ts.cfg["AllowFunnel"] == {KEY: True}


def test_restore_puts_back_the_config_saved_before_the_apply(tailscaled, run, tmp_path):
    ts = tailscaled(INCIDENT)
    assert run().returncode == 0
    (saved,) = (tmp_path / "backups").iterdir()
    assert saved.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "backups").stat().st_mode & 0o777 == 0o700
    r = run("--restore", str(saved))
    assert r.returncode == 0, r.stderr
    assert ts.cfg == INCIDENT


@pytest.mark.parametrize(
    "declaration",
    [
        "{not json",
        {"funnel": {"443": {"/learn-mcp": "http://203.0.113.7:18896/mcp"}}},
        {"funnel": {"3000": {"/": "http://127.0.0.1:3000"}}},
        {"funnel": {"443": {}}},
    ],
)
def test_a_declaration_it_cannot_use_changes_nothing(
    tailscaled, run, tmp_path, declaration
):
    ts = tailscaled(INCIDENT)
    r = run(declaration=declaration)
    assert r.returncode == 2
    assert "nothing applied" in r.stderr
    assert ts.posts == [] and ts.cfg == INCIDENT
    assert not (tmp_path / "installed/funnel").exists()


def test_check_passes_when_the_live_funnel_is_the_declaration(tailscaled, run):
    tailscaled(LIVE)
    r = run("--check")
    assert r.returncode == 0, r.stdout
    assert (
        "  tailscale funnel: public paths :443/learn-mcp, :443/memory-mcp\n" in r.stdout
    )
    assert "as declared in compose/edge/funnel.json" in r.stdout


def test_check_is_red_on_the_incident_and_names_the_apply(tailscaled, run):
    tailscaled(INCIDENT)
    r = run("--check")
    assert r.returncode == 1
    assert (
        "  tailscale funnel :443: declared public, but Funnel is off (tailnet only)\n"
        in r.stdout
    )
    assert "  tailscale funnel :443/learn-mcp: declared, but not served\n" in r.stdout
    assert "public paths none" in r.stdout
    assert (
        "apply it with: sudo bash /srv/lifekit-stack/scripts/funnel/install-funnel.sh"
        in r.stdout
    )


@pytest.mark.parametrize(
    ("handlers", "port", "shown"),
    [
        (
            {**LEARN, **MEMORY, "/other": {"Proxy": "http://127.0.0.1:9999"}},
            "443",
            ":443/other -> http://127.0.0.1:9999: PUBLIC and not declared",
        ),
        (
            {**LEARN, **MEMORY, "/": {"Proxy": "http://localhost:3200"}},
            "443",
            ":443/ -> http://localhost:3200: PUBLIC and not declared",
        ),
        (
            {**LEARN, "/memory-mcp": {"Proxy": "http://127.0.0.1:18896/mcp"}},
            "443",
            ":443/memory-mcp -> http://127.0.0.1:18896/mcp: PUBLIC, but declared -> http://127.0.0.1:18897/mcp",
        ),
        (
            {"/learn-mcp": {"Proxy": "http://127.0.0.1:8099/mcp"}, **MEMORY},
            "443",
            ":443/learn-mcp -> http://127.0.0.1:8099/mcp: PUBLIC, but declared -> http://127.0.0.1:18896/mcp",
        ),
        (
            {**LEARN, **MEMORY},
            "8443",
            ":8443/learn-mcp -> http://127.0.0.1:18896/mcp: PUBLIC and not declared",
        ),
        (
            {"/": {"Proxy": "http://localhost:3200"}},
            "10000",
            ":10000/ -> http://localhost:3200: PUBLIC and not declared",
        ),
    ],
)
def test_check_is_red_on_anything_public_that_is_not_declared(
    tailscaled, run, handlers, port, shown
):
    cfg = copy.deepcopy(LIVE)
    key = f"{NAME}:{port}"
    cfg["TCP"][port] = {"HTTPS": True}
    cfg["Web"][key] = {"Handlers": handlers}
    cfg["AllowFunnel"][key] = True
    tailscaled(cfg)
    r = run("--check")
    assert r.returncode == 1
    assert f"  tailscale funnel {shown}\n" in r.stdout


def test_check_cannot_read_tailscaled_and_says_so(run):
    r = run("--check")
    assert r.returncode == 2
    assert "tailscaled at " in r.stderr


def test_print_shows_the_write_and_changes_nothing(tailscaled, run):
    ts = tailscaled(INCIDENT)
    r = run("--print")
    assert r.returncode == 0, r.stderr
    assert ts.posts == [] and ts.cfg == INCIDENT
    assert "  + :443/learn-mcp -> http://127.0.0.1:18896/mcp" in r.stdout
    assert "  tailnet-only ports kept as they were: 12" in r.stdout
