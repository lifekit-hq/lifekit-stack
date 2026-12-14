"""Behaviour of scripts/ready-gauge/lifekit-ready-gauge.sh against fake docker and curl."""

from __future__ import annotations

import configparser
import json
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
GAUGE = REPO / "scripts/ready-gauge"
SCRIPT = GAUGE / "lifekit-ready-gauge.sh"

# Fake docker: `ps -aq --filter label=lifekit.contract.ready` lists the ids in
# STATE_DIR/containers.json whose labels carry the key; `inspect <id>...` prints
# those containers. STATE_DIR/_broken fails every call like a dead daemon.
FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, sys
state = os.environ["STATE_DIR"]
if os.path.exists(os.path.join(state, "_broken")):
    sys.exit("Cannot connect to the Docker daemon")
containers = json.load(open(os.path.join(state, "containers.json")))
args = sys.argv[1:]
if args[:2] == ["ps", "-aq"]:
    assert args[2:] == ["--filter", "label=lifekit.contract.ready"], args
    for c in containers:
        if "lifekit.contract.ready" in c["Config"]["Labels"]:
            print(c["Id"])
elif args[0] == "inspect":
    print(json.dumps([c for c in containers if c["Id"] in args[1:]]))
else:
    sys.exit(f"unexpected docker {args}")
"""

# Fake curl: answers the URL (last argument) from STATE_DIR/answers.json as
# "<code> <content type>"; an unknown URL is a refused connection (000, exit 7).
FAKE_CURL = r"""#!/usr/bin/env python3
import json, os, sys
state = os.environ["STATE_DIR"]
with open(os.path.join(state, "_calls"), "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\n")
answers = json.load(open(os.path.join(state, "answers.json")))
url = sys.argv[-1]
if url not in answers:
    sys.stdout.write("000 ")
    sys.exit(7)
sys.stdout.write(answers[url])
"""


def container(cid, project, service, *, running=True, ip="172.18.0.5", **labels):
    base = {
        "com.docker.compose.project": project,
        "com.docker.compose.service": service,
        "com.docker.compose.project.working_dir": f"/srv/lifekit-stack/{project}",
        "com.docker.compose.oneoff": "False",
    }
    return {
        "Id": cid,
        "Config": {"Labels": {**base, **labels}},
        "State": {"Running": running},
        "NetworkSettings": {"Networks": {"n": {"IPAddress": ip if running else ""}}},
    }


def notify_relay(running=True, cid="a1"):
    return container(
        cid,
        "compose",
        "notify-relay",
        running=running,
        **{"lifekit.contract.ready": "/ready", "lifekit.contract.port": "8090"},
    )


RELAY_READY = "http://172.18.0.5:8090/ready"


@pytest.fixture
def box(tmp_path):
    state, out = tmp_path / "state", tmp_path / "out"
    state.mkdir()
    out.mkdir()
    for name, body in (("docker", FAKE_DOCKER), ("curl", FAKE_CURL)):
        fake = tmp_path / name
        fake.write_text(body)
        fake.chmod(0o755)

    def run(containers, answers=None, expect=0):
        (state / "containers.json").write_text(json.dumps(containers))
        (state / "answers.json").write_text(json.dumps(answers or {}))
        proc = subprocess.run(
            ["bash", str(SCRIPT), str(out)],
            env={
                **os.environ,
                "STATE_DIR": str(state),
                "DOCKER": str(tmp_path / "docker"),
                "CURL": str(tmp_path / "curl"),
            },
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == expect, proc.stderr
        return proc

    def gauges():
        rows = {}
        for line in (out / "lifekit_ready.prom").read_text().splitlines():
            if line and not line.startswith("#"):
                series, value = line.rsplit(" ", 1)
                rows[series] = value
        return rows

    def calls():
        path = state / "_calls"
        return path.read_text().splitlines() if path.exists() else []

    return run, gauges, calls, state, out


RELAY = 'lifekit_ready{project="compose",service="notify-relay"}'


def test_ready_answer_reads_1(box):
    run, gauges, calls, *_ = box
    run([notify_relay()], {RELAY_READY: "200 application/json"})
    assert gauges() == {RELAY: "1"}
    (call,) = calls()
    assert call.endswith(RELAY_READY) and "--max-time 4" in call


@pytest.mark.parametrize(
    "answer",
    [
        "503 application/json",  # up, not ready (seen 2026-11-28)
        "200 text/html; charset=utf-8",  # a login page is not readiness
        None,  # nothing answered
    ],
)
def test_not_ready_answer_reads_0(box, answer):
    run, gauges, *_ = box
    run([notify_relay()], {RELAY_READY: answer} if answer else {})
    assert gauges() == {RELAY: "0"}


def test_stopped_container_reads_0_without_a_probe(box):
    run, gauges, calls, *_ = box
    run([notify_relay(running=False)], {RELAY_READY: "200 application/json"})
    assert gauges() == {RELAY: "0"}
    assert calls() == []


def test_skips_edge_paths_one_offs_and_non_compose_containers(box):
    run, gauges, calls, *_ = box
    edge = container(
        "b1",
        "openclaw",
        "openclaw-gateway",
        **{
            "lifekit.contract.ready": "/readyz",
            "lifekit.contract.port": "18789",
            "lifekit.contract.ready.via": "edge",
        },
    )
    oneoff = notify_relay(cid="c1")
    oneoff["Config"]["Labels"]["com.docker.compose.oneoff"] = "True"
    loose = notify_relay(cid="d1")
    del loose["Config"]["Labels"]["com.docker.compose.project.working_dir"]
    run([edge, oneoff, loose])
    assert gauges() == {}
    assert calls() == []


def test_one_ready_replica_makes_the_service_ready(box):
    run, gauges, *_ = box
    other = notify_relay(cid="a2")
    other["NetworkSettings"]["Networks"]["n"]["IPAddress"] = "172.18.0.6"
    run(
        [notify_relay(), other, container("e1", "compose", "grafana")],
        {"http://172.18.0.6:8090/ready": "204 "},
    )
    # grafana without the ready label is not declared, so not listed.
    assert gauges() == {RELAY: "1"}


def test_no_declared_service_writes_an_empty_gauge(box):
    run, gauges, *_ = box
    run([])
    assert gauges() == {}


def test_docker_failure_keeps_the_previous_file(box):
    run, gauges, _, state, out = box
    run([notify_relay()], {RELAY_READY: "200 application/json"})
    (state / "_broken").write_text("")
    proc = run([notify_relay()], expect=1)
    assert "docker ps failed" in proc.stderr
    assert gauges() == {RELAY: "1"}
    assert [p.name for p in out.iterdir()] == ["lifekit_ready.prom"]


def unit(name: str) -> configparser.ConfigParser:
    """A systemd unit file as systemd reads it: sections of key=value."""
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    parser.read_string((GAUGE / name).read_text())
    return parser


def test_units_run_the_installed_script_every_5_minutes_as_the_admin():
    service = unit("lifekit-ready-gauge.service")["Service"]
    # install-host-gauges.sh substitutes the admin account for the placeholder.
    assert service["User"] == "__ADMIN_USER__"
    assert service["Type"] == "oneshot"
    assert service["ExecStart"].split() == [
        "/usr/local/bin/lifekit-ready-gauge.sh",
        "/var/lib/node_exporter/textfile",
    ]
    assert service["ReadWritePaths"] == "/var/lib/node_exporter/textfile"
    timer = unit("lifekit-ready-gauge.timer")
    # textfile-collector-stale allows 900 s, so the cadence stays well inside it.
    assert timer["Timer"]["OnUnitActiveSec"] == "5min"
    assert timer["Install"]["WantedBy"] == "timers.target"
    assert os.access(SCRIPT, os.X_OK)


def test_notify_relay_declares_the_ready_path_the_probe_reads():
    # The probe reads labels, so the label must be on the service it is for.
    yaml = pytest.importorskip("yaml")
    compose = (REPO / "compose/docker-compose.yml").read_text()
    services = yaml.safe_load(compose)["services"]
    labels = services["notify-relay"]["labels"]
    labels = (
        labels if isinstance(labels, dict) else dict(x.split("=", 1) for x in labels)
    )
    assert labels["lifekit.contract.ready"] == "/ready"
    assert labels["lifekit.contract.port"] == "8090"
