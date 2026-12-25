#!/usr/bin/env python3
"""check-wger-compose - static gate for compose/wger/docker-compose.yml.

Reads a `docker compose config --format json` document (a file, or - for
stdin) and fails (exit 1, one line per problem) when:

  - a service's image has no exact version tag (no tag, `latest`, or a bare
    major such as `postgres:17`): a deploy must not move under us;
  - the database (`db`, /var/lib/postgresql/data) or the app's media
    (`web`, /home/wger/media) is not on a named volume the file declares;
  - a service publishes a port on anything but loopback (the only way in is
    Tailscale Serve, docs/runbook.md "Workout manager (wger)");
  - `nginx` is not on `wger-gateway` (the gateway's route to wger, docs/runbook.md
    "Kit and wger"), any other service joins it, any service joins the wide
    `lifekit-shared` network, or `wger-gateway` is not a declared external network;
  - the PowerSync sync service (`powersync`) is missing, is not on the internal
    `powersync` network it shares with nginx (only those two may be on it), is on
    `default` (it has no business with egress), or `db` lacks `wal_level=logical`;
  - `nginx` does not depend on `web` with `restart: true`: its healthcheck goes
    through web, so without the restart a deploy that recreates web fails
    `up --wait` on the unhealthy state nginx reached while web was starting;
  - with --require-secrets (deploy-project.sh passes it once WGER_SECRET_KEY is in the
    env file, i.e. wger is meant to be up): `web` has an empty SECRET_KEY,
    DJANGO_DB_PASSWORD, JWT_PRIVATE_KEY or JWT_PUBLIC_KEY, or the PowerSync
    storage password is empty in `web`'s or `powersync`'s PS_STORAGE_PG_URI.
    Without the JWT pair the mobile app's token login answers a server error.

Pure mechanism, no Docker. scripts/deploy-project.sh wger runs it before `up`; the tests
(scripts/tests/test_wger_compose.py) hold the blocked and the allowed case.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

# service -> container path that must sit on a named volume
PERSISTENT = {
    "db": "/var/lib/postgresql/data",
    "web": "/home/wger/media",
}
# web's secret settings (resolved by `docker compose config`, so an unset
# host variable shows up as an empty string).
REQUIRED_SECRETS = (
    "SECRET_KEY",
    "DJANGO_DB_PASSWORD",
    "JWT_PRIVATE_KEY",
    "JWT_PUBLIC_KEY",
)
# An exact tag has a digit-dotted version in it: 2.7.0, 17.10-alpine3.22.
EXACT_TAG = re.compile(r"^\d+\.\d+(\.\d+)?([.-].+)?$")
# nginx is the only wger service on the network shared with the OpenClaw gateway;
# the wide cross-project network is not for wger at all.
GATEWAY_NETWORK = "wger-gateway"
GATEWAY_SERVICE = "nginx"
WIDE_NETWORK = "lifekit-shared"
# The sync service and the one network it shares with nginx (nginx proxies /ps/).
SYNC_SERVICE = "powersync"
SYNC_NETWORK = "powersync"
# (service, setting) pairs holding the PowerSync storage role's connection string.
STORAGE_URIS = (("web", "PS_STORAGE_PG_URI"), ("powersync", "PS_STORAGE_PG_URI"))


def check(config: dict, require_secrets: bool = False) -> list[str]:
    problems: list[str] = []
    services = config.get("services") or {}
    volumes = config.get("volumes") or {}

    for name, svc in sorted(services.items()):
        image = svc.get("image") or ""
        ref = image.split("@", 1)[0]
        tag = ref.rsplit(":", 1)[1] if ":" in ref.rsplit("/", 1)[-1] else ""
        if "@sha256:" in image:
            pass  # a digest is the strongest pin
        elif not EXACT_TAG.match(tag):
            problems.append(
                f"{name}: image {image or '(none)'} is not pinned to an exact version tag"
            )
        networks = svc.get("networks") or {}
        if WIDE_NETWORK in networks:
            problems.append(f"{name}: must not join {WIDE_NETWORK}")
        if GATEWAY_NETWORK in networks and name != GATEWAY_SERVICE:
            problems.append(
                f"{name}: must not join {GATEWAY_NETWORK} (only {GATEWAY_SERVICE} may)"
            )
        if name == GATEWAY_SERVICE and GATEWAY_NETWORK not in networks:
            problems.append(f"{name}: must join {GATEWAY_NETWORK}")
        if SYNC_NETWORK in networks and name not in (GATEWAY_SERVICE, SYNC_SERVICE):
            problems.append(
                f"{name}: must not join {SYNC_NETWORK} (only {GATEWAY_SERVICE} and {SYNC_SERVICE} may)"
            )
        for port in svc.get("ports") or []:
            host_ip = port.get("host_ip") if isinstance(port, dict) else None
            if host_ip != "127.0.0.1":
                problems.append(f"{name}: port {port} is not bound to 127.0.0.1")

    sync = services.get(SYNC_SERVICE)
    if sync is None:
        problems.append(f"{SYNC_SERVICE}: service is missing")
    else:
        sync_nets = sync.get("networks") or {}
        if SYNC_NETWORK not in sync_nets:
            problems.append(f"{SYNC_SERVICE}: must join {SYNC_NETWORK}")
        if "default" in sync_nets:
            problems.append(f"{SYNC_SERVICE}: must not join default (no egress)")
    if SYNC_NETWORK not in (services.get(GATEWAY_SERVICE) or {}).get("networks", {}):
        problems.append(f"{GATEWAY_SERVICE}: must join {SYNC_NETWORK} (the /ps/ proxy)")
    sync_net = (config.get("networks") or {}).get(SYNC_NETWORK)
    if sync_net is None or not sync_net.get("internal"):
        problems.append(f"network {SYNC_NETWORK} must be declared internal")
    command = (services.get("db") or {}).get("command") or []
    if "wal_level=logical" not in command:
        problems.append(
            "db: command must set wal_level=logical (PowerSync replication)"
        )

    upstream = ((services.get(GATEWAY_SERVICE) or {}).get("depends_on") or {}).get(
        "web"
    ) or {}
    if upstream.get("restart") is not True:
        problems.append(
            f"{GATEWAY_SERVICE}: depends_on web must set restart: true "
            "(a recreated web leaves it unhealthy and fails up --wait)"
        )

    gateway = (config.get("networks") or {}).get(GATEWAY_NETWORK)
    if gateway is None or not gateway.get("external"):
        problems.append(f"network {GATEWAY_NETWORK} must be declared external")

    for name, path in sorted(PERSISTENT.items()):
        svc = services.get(name)
        if svc is None:
            problems.append(f"{name}: service is missing")
            continue
        mounts = [
            v
            for v in svc.get("volumes") or []
            if isinstance(v, dict) and v.get("target") == path
        ]
        if (
            not mounts
            or mounts[0].get("type") != "volume"
            or not mounts[0].get("source")
        ):
            problems.append(f"{name}: {path} is not on a named volume")
        elif mounts[0]["source"] not in volumes:
            problems.append(f"{name}: volume {mounts[0]['source']} is not declared")
    if require_secrets:
        env = (services.get("web") or {}).get("environment") or {}
        for key in REQUIRED_SECRETS:
            if not env.get(key):
                problems.append(f"web: {key} is empty (docs/secrets.md, WGER_ rows)")
        for name, key in STORAGE_URIS:
            uri = ((services.get(name) or {}).get("environment") or {}).get(key) or ""
            if not urlsplit(uri).password:
                problems.append(
                    f"{name}: {key} has no password (WGER_POWERSYNC_STORAGE_PASSWORD, docs/secrets.md)"
                )
    return problems


def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if a != "--require-secrets"]
    require_secrets = len(args) != len(argv) - 1
    src = args[0] if args else "-"
    raw = sys.stdin.read() if src == "-" else Path(src).read_text(encoding="utf-8")
    problems = check(json.loads(raw), require_secrets)
    for p in problems:
        print(f"check-wger-compose: {p}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
