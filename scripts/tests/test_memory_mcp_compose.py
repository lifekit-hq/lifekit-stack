"""compose/memory-mcp/docker-compose.yml (MEMO-26): the chat apps' connector stays
off the host's ports, inside the platform contract, free of secret values, with
the vault read-only; its image carries the shared gate and the relay's ssh client.

Plain YAML, no Docker. The service's behaviour is compose/memory-mcp/tests.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

REPO = Path(__file__).resolve().parents[2]
SERVICE_DIR = REPO / "compose/memory-mcp"
COMPOSE = yaml.safe_load((SERVICE_DIR / "docker-compose.yml").read_text())
SVC = COMPOSE["services"]["memory-mcp"]

_spec = importlib.util.spec_from_file_location(
    "platform_contract", REPO / "scripts/platform-contract.py"
)
contract = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(contract)


def test_the_project_is_its_own_and_has_exactly_one_service():
    assert COMPOSE["name"] == "memory-mcp"
    assert list(COMPOSE["services"]) == ["memory-mcp"]


def test_the_service_passes_the_static_contract_check():
    assert contract.static_findings("memory-mcp", SVC) == []


def test_it_is_routed_through_the_edge_and_publishes_no_host_port():
    assert SVC["labels"]["lifekit.contract.ingress"] == "edge"
    assert "ports" not in SVC
    assert SVC["expose"] == ["8098"]
    assert set(SVC["networks"]) == {"default", "lifekit-shared"}


def test_it_is_locked_down_like_every_other_service():
    assert SVC["read_only"] is True
    uid, gid = (int(x) for x in SVC["user"].split(":"))
    assert uid != 0 and gid != 0
    assert SVC["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in SVC["security_opt"]


def test_the_token_comes_from_the_env_file_by_name_never_as_a_value():
    env = SVC["environment"]
    assert env["MEMORY_MCP_TOKEN"] == "${MEMORY_MCP_TOKEN:-}"
    for key, value in env.items():
        assert not re.search(r"[0-9a-f]{32}", str(value)), key


def test_the_vault_is_read_only_and_the_only_other_mount_is_the_relay_key_read_only():
    mounts = [m.rsplit(":", 2) for m in SVC["volumes"]]
    assert [(m[1], m[2]) for m in mounts] == [
        ("/vault", "ro"),
        ("/run/lifekit/mcp-relay", "ro"),
    ]


def test_the_edge_route_and_entrypoint_publish_memory_mcp_on_loopback():
    # Its public Funnel path's target is test_funnel.py's.
    route = (REPO / "compose/edge/traefik/memory-mcp.yml").read_text()
    assert "http://memory-mcp:8098" in route
    edge = (REPO / "compose/edge/docker-compose.yml").read_text()
    assert "--entrypoints.memory-mcp.address=:18897" in edge
    assert '"127.0.0.1:18897:18897"' in edge


def test_the_image_carries_the_shared_gate_the_server_and_an_ssh_client():
    dockerfile = (SERVICE_DIR / "Dockerfile").read_text()
    assert SVC["build"]["additional_contexts"] == {
        "gate": "../mcp-gate",
        "errors": "../errors-report",
    }
    assert "COPY --from=gate gate.py /app/gate.py" in dockerfile
    assert "COPY memory_server.py vault.py /app/" in dockerfile
    assert "openssh-client" in dockerfile
    assert (REPO / "compose/mcp-gate/gate.py").is_file()
    assert (SERVICE_DIR / "memory_server.py").is_file()
    assert (SERVICE_DIR / "vault.py").is_file()
