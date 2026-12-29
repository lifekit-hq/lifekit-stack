"""compose/bugsink/docker-compose.yml: the error tracker and its door.

Intent (LIS-295's approved tracker-door part): a pinned arm64 Bugsink image with SQLite on
/srv, 512 MiB in all, bound to loopback and the docker network, browsers reaching only the
ingest paths through the edge and never a Funnel path, each secret named and never a value.
Plain YAML, no Docker; the door's behaviour is compose/bugsink/tests.
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

REPO = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((REPO / "compose/bugsink/docker-compose.yml").read_text())
BUGSINK = COMPOSE["services"]["bugsink"]
DOOR = COMPOSE["services"]["error-door"]

_spec = importlib.util.spec_from_file_location(
    "platform_contract", REPO / "scripts/platform-contract.py"
)
contract = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(contract)


def mib(service) -> int:
    limit = service["deploy"]["resources"]["limits"]["memory"]
    assert limit.endswith("m")
    return int(limit[:-1])


def test_the_project_is_its_own_and_holds_the_tracker_and_the_door():
    assert COMPOSE["name"] == "bugsink"
    assert list(COMPOSE["services"]) == ["bugsink", "error-door"]


def test_the_two_services_fit_the_half_gibibyte_group_the_budget_gives_it():
    assert mib(BUGSINK) + mib(DOOR) == 512
    budget = (REPO / "docs/resource-budget.md").read_text()
    assert re.search(r"^\| bugsink \| 0\.5 \|", budget, re.M)


def test_the_image_is_pinned_to_a_patch_release():
    assert re.fullmatch(r"bugsink/bugsink:\d+\.\d+\.\d+", BUGSINK["image"])


def test_the_tracker_publishes_loopback_only_and_the_door_publishes_nothing():
    assert BUGSINK["ports"] == ["127.0.0.1:18899:8000"]
    assert "ports" not in DOOR
    assert set(BUGSINK["networks"]) == {"default", "lifekit-shared"}
    # errors-hook joins the door to Grafana alone (service-level alerts' webhook).
    assert set(DOOR["networks"]) == {"default", "lifekit-shared", "errors-hook"}


def test_the_database_is_sqlite_on_the_srv_directory_and_the_spool_sits_inside_it():
    assert BUGSINK["environment"]["DATABASE_PATH"] == "/data/db.sqlite3"
    assert BUGSINK["volumes"] == ["${BUGSINK_DATA_DIR:-/srv/bugsink}:/data"]
    assert "${BUGSINK_DATA_DIR:-/srv/bugsink}/door-spool:/spool" in DOOR["volumes"]


def test_bugsink_may_alert_error_door_and_nobody_else():
    env = BUGSINK["environment"]
    assert env["ALERTS_WEBHOOK_OUTBOUND_MODE"] == "allowlist_only"
    assert env["ALERTS_WEBHOOK_ALLOW_LIST"] == "error-door"
    assert env["USER_REGISTRATION"] == "CB_NOBODY"
    assert env["PHONEHOME"] == "false"


def test_the_door_passes_the_static_contract_check_and_the_tracker_opts_out_as_upstream():
    assert contract.static_findings("bugsink", DOOR) == []
    assert BUGSINK["labels"]["lifekit.contract"] == "none"
    assert DOOR["labels"]["lifekit.contract.ingress"] == "internal"


def test_every_service_is_locked_down_and_runs_as_a_user_that_is_not_root():
    for service in (BUGSINK, DOOR):
        uid, gid = (int(x) for x in service["user"].split(":"))
        assert uid != 0 and gid != 0
        assert service["cap_drop"] == ["ALL"]
        assert "no-new-privileges:true" in service["security_opt"]
    assert DOOR["read_only"] is True


def test_secrets_come_from_the_env_file_by_name_never_as_a_value():
    for service in (BUGSINK, DOOR):
        for key, value in service["environment"].items():
            assert not re.search(r"[0-9a-f]{32}", str(value)), key
    assert BUGSINK["environment"]["SECRET_KEY"] == "${BUGSINK_SECRET_KEY:-}"
    assert BUGSINK["environment"]["CREATE_SUPERUSER"] == "${BUGSINK_CREATE_SUPERUSER:-}"
    assert DOOR["environment"]["ERRORS_CANARY_DSN"] == "${ERRORS_CANARY_DSN:-}"


def test_the_door_mounts_only_the_relay_key_read_only_beside_its_own_spool():
    keys = [v for v in DOOR["volumes"] if "errors-relay" in v]
    assert keys == [
        "${LIFEKIT_SECRETS_DIR:-/srv/lifekit-secrets}/errors-relay:/run/lifekit/errors-relay:ro"
    ]
    assert (
        DOOR["environment"]["ERRORS_SSH_CONFIG"]
        == "/run/lifekit/errors-relay/ssh_config"
    )


def test_the_deploy_list_names_the_project_its_group_its_data_and_its_files():
    listed = json.loads((REPO / "scripts/lib/deployed-projects.json").read_text())
    [project] = [p for p in listed["projects"] if p["project"] == "bugsink"]
    assert (project["memory_group"], project["disk_group"], project["srv_dirs"]) == (
        "bugsink",
        "bugsink",
        ["bugsink"],
    )
    deploy = listed["deploys"]["bugsink"]
    assert deploy["compose_file"] == "compose/bugsink/docker-compose.yml"
    assert "scripts/errors-relay" in deploy["files"]


def test_the_edge_passes_only_the_two_ingest_paths_on_a_loopback_entrypoint_and_no_funnel_path():
    route = yaml.safe_load((REPO / "compose/edge/traefik/errors.yml").read_text())[
        "http"
    ]
    router = route["routers"]["errors-ingest"]
    assert router["entryPoints"] == ["errors-ingest"]
    assert "sso" not in router.get("middlewares", [])
    rule = router["rule"]
    assert re.search(r"PathRegexp\(`\^/api/\[0-9\]\+/\(envelope\|store\)/\$`\)", rule)
    assert (
        "Method(`POST`)" in rule and "Method(`OPTIONS`)" in rule and "GET" not in rule
    )
    assert route["services"]["errors-ingest"]["loadBalancer"]["passHostHeader"] is False
    edge = yaml.safe_load((REPO / "compose/edge/docker-compose.yml").read_text())
    traefik = edge["services"]["traefik"]
    assert "--entrypoints.errors-ingest.address=:18898" in traefik["command"]
    assert [p for p in traefik["ports"] if "18898" in p] == ["127.0.0.1:18898:18898"]
    funnel = json.loads((REPO / "compose/edge/funnel.json").read_text())
    assert "18898" not in json.dumps(funnel)
