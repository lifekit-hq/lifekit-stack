"""Behaviour of scripts/docker-log-opts-recreate.py: recreating a running
container that predates the daemon's log opts from its own settings.

The Docker Engine is a fake on a UNIX socket that keeps containers and images
in memory and, like dockerd, merges the daemon's log opts into a new
container's log config key by key and gives an image VOLUME that no mount
covers a fresh anonymous volume. No test talks to a real daemon.
"""

from __future__ import annotations

import json
import os
import shutil
import socketserver
import subprocess
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/docker-log-opts-recreate.py"

LOG_OPTS = {"tag": "{{.Name}}", "max-size": "50m", "max-file": "3"}
SECRET = "s3cret-value-never-printed"


class FakeEngine:
    def __init__(self):
        self.containers: dict[str, dict] = {}
        self.images = {"postgres:17": "sha256:pg", "app:1": "sha256:app"}
        self.image_volumes = {"sha256:pg": ["/var/lib/postgresql/data"]}
        self.calls: list[str] = []
        self.clone_health = "healthy"
        self.drop_label_on_create = False

    def find(self, ref):
        for c in self.containers.values():
            if c["Name"] == f"/{ref}":
                return c
        return self.containers.get(ref)

    def seed(self, name, image="postgres:17", log=None, binds=None, anon=None, **host):
        cid = uuid.uuid4().hex + uuid.uuid4().hex
        mounts = [
            {
                "Type": "volume",
                "Name": b.split(":")[0],
                "Destination": b.split(":")[1],
                "RW": True,
            }
            for b in binds or []
        ]
        mounts += [
            {"Type": "volume", "Name": v, "Destination": d, "RW": True}
            for d, v in (anon or {}).items()
        ]
        covered = {m["Destination"] for m in mounts}
        mounts += [
            {"Type": "volume", "Name": uuid.uuid4().hex, "Destination": d, "RW": True}
            for d in self.image_volumes.get(self.images[image], [])
            if d not in covered
        ]
        self.containers[cid] = {
            "Id": cid,
            "Name": f"/{name}",
            "Image": self.images[image],
            "Config": {
                "Hostname": cid[:12],
                "Image": image,
                "Env": [f"POSTGRES_PASSWORD={SECRET}"],
                "Labels": {
                    "com.docker.compose.project": "proj",
                    "com.docker.compose.service": name,
                },
                "Healthcheck": {"Test": ["CMD", "true"]},
            },
            "HostConfig": {
                "LogConfig": {"Type": "json-file", "Config": log or {}},
                "Binds": binds,
                "Mounts": None,
                "NetworkMode": "proj_default",
                "RestartPolicy": {"Name": "unless-stopped"},
                "OomKillDisable": None,
                **host,
            },
            "Mounts": mounts,
            "NetworkSettings": {
                "Networks": {
                    "proj_default": {"Aliases": [name, "db"], "IPAddress": "172.18.0.2"}
                }
            },
            "State": {"Running": True, "Health": {"Status": "healthy"}},
        }
        return cid

    def create(self, name, body):
        host = body.pop("HostConfig")
        endpoints = body.pop("NetworkingConfig")["EndpointsConfig"]
        cid = uuid.uuid4().hex + uuid.uuid4().hex
        log = host["LogConfig"]
        if log.get("Type") == "json-file":
            log["Config"] = {**LOG_OPTS, **(log.get("Config") or {})}
        host["OomKillDisable"] = bool(host.get("OomKillDisable"))
        if self.drop_label_on_create:
            body["Labels"] = {}
        mounts = [
            {
                "Type": "volume",
                "Name": b.split(":")[0],
                "Destination": b.split(":")[1],
                "RW": True,
            }
            for b in host.get("Binds") or []
        ]
        mounts += [
            {
                "Type": m["Type"],
                "Name": m["Source"],
                "Destination": m["Target"],
                "RW": not m.get("ReadOnly"),
            }
            for m in host.get("Mounts") or []
        ]
        image = self.images[body["Image"]]
        covered = {m["Destination"] for m in mounts}
        mounts += [
            {"Type": "volume", "Name": uuid.uuid4().hex, "Destination": d, "RW": True}
            for d in self.image_volumes.get(image, [])
            if d not in covered
        ]
        self.containers[cid] = {
            "Id": cid,
            "Name": f"/{name}",
            "Image": image,
            "Config": {"Hostname": cid[:12], **body},
            "HostConfig": host,
            "Mounts": mounts,
            "NetworkSettings": {
                "Networks": {
                    n: {"Aliases": ep.get("Aliases")} for n, ep in endpoints.items()
                }
            },
            "State": {"Running": False, "Clone": True},
        }
        return cid

    def handle(self, method, path, query, body):
        self.calls.append(f"{method} {path} {json.dumps(query, sort_keys=True)}")
        parts = path.strip("/").split("/")
        if parts[0] == "images":
            ref = unquote("/".join(parts[1:-1]))
            return (
                (200, {"Id": self.images[ref]})
                if ref in self.images
                else (404, {"message": "no such image"})
            )
        if path == "/containers/json":
            return 200, [
                {
                    "Id": c["Id"],
                    "Names": [c["Name"]],
                    "HostConfig": {"NetworkMode": c["HostConfig"]["NetworkMode"]},
                }
                for c in self.containers.values()
            ]
        if path == "/containers/create":
            name = query["name"][0]
            if self.find(name):
                return 409, {"message": "name in use"}
            return 201, {"Id": self.create(name, body)}
        c = self.find(unquote(parts[1]))
        if c is None:
            return 404, {"message": "no such container"}
        action = parts[2] if len(parts) > 2 else ""
        if method == "GET":
            return 200, c
        if method == "DELETE":
            del self.containers[c["Id"]]
            return 204, None
        if action == "stop":
            was = c["State"]["Running"]
            c["State"]["Running"] = False
            return (204 if was else 304), None
        if action == "start":
            c["State"]["Running"] = True
            if c["Config"].get("Healthcheck"):
                health = self.clone_health if c["State"].get("Clone") else "healthy"
                c["State"]["Health"] = {"Status": health}
            return 204, None
        if action == "rename":
            new = query["name"][0]
            if self.find(new):
                return 409, {"message": "name in use"}
            c["Name"] = f"/{new}"
            return 204, None
        return 404, {"message": f"unhandled {method} {path}"}


@pytest.fixture
def engine():
    fake = FakeEngine()

    class Handler(BaseHTTPRequestHandler):
        def _serve(self):
            url = urlparse(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            status, payload = fake.handle(
                self.command, url.path, parse_qs(url.query), body
            )
            raw = b"" if payload is None else json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_GET = do_POST = do_DELETE = _serve

        def log_message(self, *args):
            pass

    # A UNIX socket path must stay under ~108 bytes, which pytest's tmp_path
    # can exceed.
    sock_dir = tempfile.mkdtemp(prefix="dlo-")
    sock = os.path.join(sock_dir, "docker.sock")
    server = socketserver.ThreadingUnixStreamServer(sock, Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    daemon_json = Path(sock_dir) / "daemon.json"
    daemon_json.write_text(json.dumps({"log-opts": LOG_OPTS}))

    def run(*args):
        return subprocess.run(
            ["python3", str(SCRIPT), "--settle", "0", "--health-timeout", "3", *args],
            env={
                **os.environ,
                "DOCKER_HOST": f"unix://{sock}",
                "DOCKER_DAEMON_JSON": str(daemon_json),
            },
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    fake.run = run
    yield fake
    server.shutdown()
    server.server_close()
    shutil.rmtree(sock_dir, ignore_errors=True)


def by_name(engine, name):
    return engine.find(name)


def test_recreates_with_the_daemon_log_keys_and_nothing_else(engine):
    old_id = engine.seed(
        "db",
        binds=["pgdata:/var/lib/postgresql/data:rw"],
        log={"max-size": "10m", "max-file": "3"},
    )
    old = json.loads(json.dumps(engine.containers[old_id]))

    result = engine.run("db")

    assert result.returncode == 0, result.stderr
    assert "db: recreated with log keys tag added" in result.stdout
    new = by_name(engine, "db")
    assert new["Id"] != old_id and old_id not in engine.containers
    # The project's own log choices stay; the daemon adds only what is missing.
    assert new["HostConfig"]["LogConfig"]["Config"] == {
        "max-size": "10m",
        "max-file": "3",
        "tag": "{{.Name}}",
    }
    for key in ("Env", "Labels", "Image", "Healthcheck"):
        assert new["Config"][key] == old["Config"][key]
    assert new["Mounts"] == old["Mounts"]
    assert new["NetworkSettings"]["Networks"]["proj_default"]["Aliases"] == ["db", "db"]
    assert new["State"]["Running"]
    assert len(engine.containers) == 1
    # Volumes are never removed with a container.
    assert not [c for c in engine.calls if c.startswith("DELETE") and '"v": ["1"]' in c]
    assert SECRET not in result.stdout + result.stderr


def test_an_anonymous_volume_comes_along_by_name(engine):
    # postgres:17 declares VOLUME /var/lib/postgresql/data; this container got
    # an anonymous one, which a clone must mount instead of making a new one.
    engine.seed("scratch", anon={"/var/lib/postgresql/data": "anon-volume-1"})

    result = engine.run("scratch")

    assert result.returncode == 0, result.stderr
    mounts = by_name(engine, "scratch")["Mounts"]
    assert [(m["Name"], m["Destination"]) for m in mounts] == [
        ("anon-volume-1", "/var/lib/postgresql/data")
    ]


def test_leaves_a_container_that_already_carries_the_opts(engine):
    old_id = engine.seed("db", log=dict(LOG_OPTS))

    result = engine.run("db")

    assert result.returncode == 0
    assert "already carries the log opts" in result.stdout
    assert old_id in engine.containers
    assert not [c for c in engine.calls if c.startswith("POST")]


@pytest.mark.parametrize(
    "setup, message",
    [
        (
            lambda e, cid: e.images.update({"postgres:17": "sha256:newer"}),
            "no longer points at the image it runs",
        ),
        (
            lambda e, cid: e.containers[cid]["HostConfig"].update(AutoRemove=True),
            "started with --rm",
        ),
        (
            lambda e, cid: e.containers[cid]["State"].update(Running=False),
            "not running",
        ),
        (
            lambda e, cid: e.seed("sidecar", NetworkMode=f"container:{cid}"),
            "sidecar shares its network namespace",
        ),
    ],
    ids=["moved-tag", "auto-remove", "stopped", "shared-netns"],
)
def test_refuses_what_it_could_not_put_back(engine, setup, message):
    old_id = engine.seed("db")
    setup(engine, old_id)

    result = engine.run("db")

    assert result.returncode == 1
    assert message in result.stderr
    assert old_id in engine.containers
    assert not [c for c in engine.calls if c.startswith("POST")]


def test_a_clone_that_differs_is_removed_before_anything_stops(engine):
    old_id = engine.seed("db")
    engine.drop_label_on_create = True

    result = engine.run("db")

    assert result.returncode == 1
    assert "a clone would differ in Config.Labels" in result.stderr
    assert list(engine.containers) == [old_id]
    assert engine.containers[old_id]["State"]["Running"]
    assert not [c for c in engine.calls if "/stop" in c]


def test_rolls_back_when_the_clone_does_not_come_up_healthy(engine):
    old_id = engine.seed("db")
    engine.clone_health = "unhealthy"

    result = engine.run("db")

    assert result.returncode == 1
    assert "rolled back, old container running again" in result.stderr
    assert list(engine.containers) == [old_id]
    assert by_name(engine, "db")["Id"] == old_id
    assert engine.containers[old_id]["State"]["Running"]


def test_dry_run_checks_a_clone_and_stops_nothing(engine):
    old_id = engine.seed("db")

    result = engine.run("--dry-run", "db")

    assert result.returncode == 0, result.stderr
    assert "would add log keys max-file, max-size, tag" in result.stdout
    assert list(engine.containers) == [old_id]
    assert not [c for c in engine.calls if "/stop" in c]
