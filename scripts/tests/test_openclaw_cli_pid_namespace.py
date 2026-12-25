"""A container that shares the gateway's network and state also shares its PID namespace.

Intent (a deploy defect, 2026-12-25): the deploy's post-up `openclaw channels
status`, run in an openclaw-cli container, took the running gateway's state lock
and the gateway restarted mid-deploy ("owner lock was removed or replaced"), so
the checks after it ran against a restarting gateway. Joining the gateway's
network gives a container the gateway's hostname, and OpenClaw takes a state
lock written under its own container hostname from another PID namespace for
the same container's before a restart, whose owner is gone, so a command taking
state ownership reclaims it. In the gateway's PID namespace the holder is a
live process and the command backs off. OpenClaw's own compose shares both
namespaces since 2026.12.1 (its docs, install/docker/compose-operations).

Runs the real consumer (`docker compose config`) with every profile enabled, so
the on-demand cli is covered.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

OPENCLAW = Path(__file__).resolve().parents[2] / "compose" / "openclaw"
STATE_TARGET = "/home/node/.openclaw"

pytestmark = pytest.mark.skipif(
    shutil.which("docker") is None, reason="docker compose unavailable"
)


def resolved_services() -> dict[str, dict]:
    proc = subprocess.run(
        ["docker", "compose", "--profile", "*", "config", "--format", "json"],
        cwd=OPENCLAW,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        pytest.fail(f"docker compose config failed: {proc.stderr.strip()[:500]}")
    return json.loads(proc.stdout)["services"]


def state_source(service: dict) -> str | None:
    for mount in service.get("volumes") or []:
        if mount.get("target") == STATE_TARGET:
            return mount.get("source")
    return None


def test_gateway_state_sharers_join_its_pid_namespace() -> None:
    services = resolved_services()
    gateway_state = state_source(services["openclaw-gateway"])
    assert gateway_state, "the gateway mounts no state directory"
    sharers = {
        name: svc
        for name, svc in services.items()
        if svc.get("network_mode") == "service:openclaw-gateway"
        and state_source(svc) == gateway_state
    }
    assert "openclaw-cli" in sharers
    wrong = {
        name: svc.get("pid")
        for name, svc in sharers.items()
        if svc.get("pid") != "service:openclaw-gateway"
    }
    assert not wrong, (
        "services in the gateway's network namespace with its state but their own "
        f"PID namespace: {wrong} - add pid: service:openclaw-gateway"
    )
