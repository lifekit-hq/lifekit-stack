"""The one production gateway, or a refusal (issue 716): scripts/lib/openclaw-gateway.sh,
run from shell and from Python (scripts/lib/openclaw_gateway.py) in every case.

A fake docker holds a list of containers with their labels and applies `ps`
label filters the way docker does (every filter must match), so a second
container carrying the gateway's compose labels is a real second match.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

REPO = Path(__file__).resolve().parents[2]
LIB = REPO / "scripts/lib/openclaw-gateway.sh"
sys.path.insert(0, str(REPO / "scripts/lib"))
import openclaw_gateway  # noqa: E402

PROD_DIR = "/srv/lifekit-stack/compose/openclaw"

# `ps [-q] [--filter label=k=v]... [--format '{{.Names}}']` over $STATE_DIR/containers.json;
# `ps` fails when $STATE_DIR/_broken exists; every other call is logged and fails.
FAKE = r"""#!/usr/bin/env python3
import json, os, sys
state = os.environ["STATE_DIR"]
args = sys.argv[1:]
with open(os.path.join(state, "_calls"), "a") as f:
    f.write(" ".join(args) + "\n")
if not args or args[0] != "ps" or os.path.exists(os.path.join(state, "_broken")):
    sys.exit(1)
want, names, i = [], False, 1
while i < len(args):
    if args[i] == "--filter":
        k, _, v = args[i + 1].removeprefix("label=").partition("=")
        want.append((k, v))
        i += 2
    elif args[i] == "--format":
        names = args[i + 1] == "{{.Names}}"
        i += 2
    else:
        i += 1
for c in json.load(open(os.path.join(state, "containers.json"))):
    if all(c["labels"].get(k) == v for k, v in want):
        print(c["name"] if names else c["id"])
"""


def labels(working_dir=PROD_DIR, oneoff="False"):
    return {
        "com.docker.compose.project": "openclaw",
        "com.docker.compose.service": "openclaw-gateway",
        "com.docker.compose.oneoff": oneoff,
        "com.docker.compose.project.working_dir": working_dir,
    }


PROD = {"id": "0b94095bce4c", "name": "openclaw-openclaw-gateway-1", "labels": labels()}
# A throwaway gateway cloned with every label of the production one.
TWIN = {"id": "7f1e2d3c4b5a", "name": "jq711-gw", "labels": labels()}
# A `docker run lifekit-openclaw:local` canary: it carries only the compose labels
# stamped on the image, as `docker image inspect` read them on the reference VPS,
# and `docker ps` lists it before the older gateway.
CANARY = {
    "id": "c4a9e1f07d2b",
    "name": "eager_turing",
    "labels": {
        "com.docker.compose.project": "openclaw",
        "com.docker.compose.service": "openclaw-gateway",
        "com.docker.compose.version": "5.5.1",
    },
}


@pytest.fixture
def docker(tmp_path):
    state, bin_dir = tmp_path / "state", tmp_path / "bin"
    state.mkdir()
    bin_dir.mkdir()
    fake = bin_dir / "docker"
    fake.write_text(FAKE)
    fake.chmod(0o755)

    class Docker:
        def __init__(self):
            self.state = state
            self.env = dict(os.environ)
            self.env |= {
                "PATH": f"{bin_dir}:{self.env['PATH']}",
                "STATE_DIR": str(state),
            }
            self.env.pop("DOCKER", None)
            self.env.pop("OPENCLAW_GATEWAY_WORKDIR", None)
            self.containers([])

        def containers(self, items):
            (state / "containers.json").write_text(json.dumps(items))

        def calls(self):
            p = state / "_calls"
            return p.read_text().splitlines() if p.exists() else []

        def run(self, argv):
            return subprocess.run(
                argv, env=self.env, capture_output=True, text=True, check=False
            )

        def resolve(self):
            return self.run(
                [
                    "bash",
                    "-c",
                    f'set -euo pipefail; source "{LIB}"; openclaw_gateway_id',
                ]
            )

        def resolve_python(self):
            """openclaw_gateway.gateway_id() in this environment, as the shell's
            exit code, stdout and stderr, so one assertion fits both."""
            with mock.patch.dict(os.environ, self.env, clear=True):
                try:
                    gid = openclaw_gateway.gateway_id()
                except openclaw_gateway.GatewayLookupError as err:
                    return SimpleNamespace(returncode=1, stdout="", stderr=f"{err}\n")
            return SimpleNamespace(
                returncode=0, stdout=f"{gid}\n" if gid else "", stderr=""
            )

    return Docker()


@pytest.fixture(params=["shell", "python"])
def resolve(request, docker):
    return docker.resolve if request.param == "shell" else docker.resolve_python


def test_the_one_production_gateway_is_printed(docker, resolve):
    docker.containers([PROD])
    p = resolve()
    assert (p.returncode, p.stdout) == (0, "0b94095bce4c\n"), p.stderr


def test_no_gateway_prints_nothing_and_succeeds(docker, resolve):
    p = resolve()
    assert (p.returncode, p.stdout) == (0, ""), p.stderr


@pytest.mark.parametrize(
    "other",
    [
        {
            "id": "aaa111",
            "name": "rehearsal-gw",
            "labels": labels("/tmp/rehearsal/compose/openclaw"),
        },
        {
            "id": "bbb222",
            "name": "openclaw-openclaw-gateway-run-1",
            "labels": labels(oneoff="True"),
        },
        CANARY,
    ],
    ids=["other-working-dir", "compose-run-oneoff", "docker-run-canary"],
)
def test_a_labelled_container_that_is_not_production_is_ignored(docker, resolve, other):
    docker.containers([other, PROD])
    p = resolve()
    assert (p.returncode, p.stdout) == (0, "0b94095bce4c\n"), p.stderr


def test_two_matching_containers_are_refused_naming_both(docker, resolve):
    docker.containers([TWIN, PROD])
    p = resolve()
    assert p.returncode == 1
    assert p.stdout == ""
    assert "refusing to act: 2 running containers match" in p.stderr
    assert "jq711-gw" in p.stderr and "openclaw-openclaw-gateway-1" in p.stderr


def test_docker_ps_failure_is_an_error_not_no_gateway(docker, resolve):
    (docker.state / "_broken").write_text("")
    p = resolve()
    assert p.returncode == 1
    assert "docker ps failed" in p.stderr


def test_lenient_mode_reads_docker_down_as_no_gateway_but_still_refuses_two(docker):
    lenient = [
        "bash",
        "-c",
        f'set -euo pipefail; source "{LIB}"; openclaw_gateway_id_lenient',
    ]
    (docker.state / "_broken").write_text("")
    p = docker.run(lenient)
    assert (p.returncode, p.stdout, p.stderr) == (0, "", "")
    (docker.state / "_broken").unlink()
    docker.containers([TWIN, PROD])
    p = docker.run(lenient)
    assert p.returncode == 1
    assert "refusing to act" in p.stderr


# Every host script that acts on the gateway, with the argv that reaches its
# gateway lookup. Each must stop on two matches before touching either container.
GATEWAY_SCRIPTS = [
    ["scripts/ledger-drift/lifekit-ledger-drift.sh"],
    ["scripts/capability-gauge/lifekit-capability-gauge.sh"],
    ["scripts/openclaw-auth/auth-mode.sh", "status"],
    ["scripts/check-agent-declarations.sh"],
    ["scripts/check-skill-declarations.sh"],
    ["scripts/ensure-agents.sh"],
    ["scripts/ensure-ai-brief.sh"],
    ["scripts/ensure-doc-door.sh"],
    ["scripts/ensure-finance-pulse.sh"],
    ["scripts/ensure-goal-checkin-solved.sh"],
    ["scripts/ensure-intake-door.sh"],
    ["scripts/ensure-kit-cron-models.sh"],
    ["scripts/ensure-learnclaw-morning.sh"],
    ["scripts/ensure-leetcode-daily.sh"],
    ["scripts/ensure-mail-gate.sh"],
    ["scripts/ensure-mail-gate.sh", "--check"],
    ["scripts/ensure-exec-single.sh"],
    ["scripts/ensure-exec-single.sh", "--check"],
    ["scripts/ensure-lobster-gate.sh"],
    ["scripts/ensure-lobster-gate.sh", "--check"],
    ["scripts/ensure-cron-model-pin.sh"],
    ["scripts/ensure-cron-model-pin.sh", "--check"],
    ["scripts/ensure-skills.sh"],
    ["scripts/ensure-video-drop-door.sh"],
    ["scripts/upgrade-smoke/openclaw.sh"],
]


@pytest.fixture
def host(docker, tmp_path):
    """A throwaway host for the scripts' pre-gateway steps: agent workspaces, an
    owner chat id and the doc-door skill, so each one
    reaches its gateway lookup without the network. Nothing here touches /srv or a real container."""
    config = tmp_path / "config"
    for agent in ("kit", "learnclaw", "reader"):
        (config / "agents" / agent / "workspace").mkdir(parents=True)
    # ensure-doc-door.sh wants the declared skill in place before its lookup.
    door = config / "agents/kit/workspace/skills/doc-door/door.py"
    door.parent.mkdir(parents=True)
    door.write_text("")
    env_file = tmp_path / "stack.env"
    env_file.write_text("LIFEKIT_TELEGRAM_CHAT=12345\n")
    bin_dir = Path(docker.env["PATH"].split(":", 1)[0])
    for name, body in (("curl", "exit 22"),):
        stub = bin_dir / name
        stub.write_text(f"#!/bin/sh\n{body}\n")
        stub.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    docker.env |= {
        "HOME": str(home),
        "OPENCLAW_CONFIG_DIR": str(config),
        "ENV_FILE": str(env_file),
        "DOC_DOOR_AGENT": "kit",
        "LIFEKIT_INSTALLED_DIR": str(tmp_path / "installed"),
        "SCOUT_SHARE_DIR": str(tmp_path / "scout-candidates"),
    }
    (tmp_path / "scout-candidates").mkdir()
    return docker


@pytest.mark.parametrize("argv", GATEWAY_SCRIPTS, ids=lambda a: Path(a[0]).name)
def test_every_gateway_script_stops_before_any_exec_when_two_gateways_match(host, argv):
    """The 2026-11-27 incident: ledger-drift ran against the throwaway twin."""
    host.containers([TWIN, PROD])
    p = host.run(["bash", str(REPO / argv[0]), *argv[1:]])
    assert p.returncode != 0, p.stdout + p.stderr
    assert "refusing to act: 2 running containers match" in p.stderr, (
        p.stdout + p.stderr
    )
    assert not [c for c in host.calls() if not c.startswith("ps")]


def test_the_skill_install_writes_nothing_when_two_gateways_match(host):
    host.containers([TWIN, PROD])
    p = host.run(["bash", str(REPO / "scripts/ensure-skills.sh")])
    assert p.returncode != 0
    skills = Path(host.env["OPENCLAW_CONFIG_DIR"]) / "agents/kit/workspace/skills"
    assert sorted(x.name for x in skills.iterdir()) == ["doc-door"]
    assert not (Path(host.env["OPENCLAW_CONFIG_DIR"]) / "skills").exists()


def test_the_agents_install_writes_nothing_when_two_gateways_match(host):
    host.containers([TWIN, PROD])
    p = host.run(["bash", str(REPO / "scripts/ensure-agents.sh")])
    assert p.returncode != 0
    agents = Path(host.env["OPENCLAW_CONFIG_DIR"]) / "agents"
    for a in ("learnclaw", "reader"):
        assert list((agents / a / "workspace").iterdir()) == []


def _load(path):
    name = "gw_" + Path(path).stem
    spec = importlib.util.spec_from_file_location(name, REPO / path)
    mod = importlib.util.module_from_spec(spec)
    # dataclasses read their own module from sys.modules while it executes.
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# Every Python host script that acts on the gateway, through the function that
# finds it and execs into it. Each returns what the script surfaced (its error,
# warning or stderr); the fake docker fails every exec, which ends each run there.
def _spend_guard(tmp_path):
    guard = _load("scripts/openclaw-auth/spend_guard.py")
    args = SimpleNamespace(state_dir=str(tmp_path / "spend"), docker="docker")
    try:
        guard.collect(args, {"since_ms": 0}, {}, 0)
    except guard.InputError as err:
        return str(err)
    return ""


def _stderr_of(path, call):
    mod = _load(path)
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        call(mod, datetime.now(timezone.utc))
    return err.getvalue()


def _quota_share(tmp_path):
    mod = _load("scripts/quota-share/quota_share.py")
    with mock.patch.object(mod, "GATEWAY_PROJECTS_DIR", tmp_path / "absent"):
        _, warning = mod.gateway_sessions(datetime.now(timezone.utc))
    return warning or ""


def _unrouted(_tmp_path):
    mod = _load("scripts/unrouted/unrouted.py")
    try:
        mod.chats_from_gateway(0, 86400)
    except OSError as err:
        return str(err)
    return ""


PYTHON_GATEWAY_SCRIPTS = {
    "spend_guard.py": _spend_guard,
    "jobs.py": lambda _: _stderr_of(
        "scripts/ops-report/jobs.py", lambda m, cut: m.oc_rows(cut, {})
    ),
    "consumers.py": lambda _: _stderr_of(
        "scripts/ops-report/consumers.py", lambda m, cut: m.openclaw(cut)
    ),
    "quota_share.py": _quota_share,
    "unrouted.py": _unrouted,
}


@pytest.mark.parametrize(
    "script", PYTHON_GATEWAY_SCRIPTS.values(), ids=PYTHON_GATEWAY_SCRIPTS.keys()
)
def test_every_python_gateway_script_execs_into_the_gateway_not_a_canary(
    docker, tmp_path, script
):
    """A lookup on the project and service labels alone took the first id, and
    `docker ps` lists the newest container first: the canary."""
    docker.containers([CANARY, PROD])
    with mock.patch.dict(os.environ, docker.env, clear=True):
        script(tmp_path)
    execs = [c.split() for c in docker.calls() if c.startswith("exec")]
    assert execs, docker.calls()
    assert all(PROD["id"] in c and CANARY["id"] not in c for c in execs), execs


@pytest.mark.parametrize(
    "script", PYTHON_GATEWAY_SCRIPTS.values(), ids=PYTHON_GATEWAY_SCRIPTS.keys()
)
def test_every_python_gateway_script_stops_before_any_exec_when_two_gateways_match(
    docker, tmp_path, script
):
    docker.containers([TWIN, PROD])
    with mock.patch.dict(os.environ, docker.env, clear=True):
        surfaced = script(tmp_path)
    assert "refusing to act: 2 running containers match" in surfaced
    assert not [c for c in docker.calls() if not c.startswith("ps")]
