#!/usr/bin/env python3
"""Recreate running containers that predate the daemon's log opts, changing
nothing else about them.

dockerd applies daemon.json's log-opts (scripts/docker-builder-gc.sh) only when
a container is created, so a container created before the restart that applied
them keeps its old log config until something recreates it. deploy.sh recreates
this repository's own containers. A container of another project usually cannot
be recreated by hand from its compose files: they read the variables its own
deploy job sets, and without them compose refuses to start or, worse, starts the
service with blank values (lifekit-stack: seen with a database password). This
script recreates the container from its own saved settings instead, through the
Docker Engine API, so the only new input is the daemon's log defaults.

For each named container it:
  1. refuses anything it cannot put back: not running, started with --rm,
     sharing another container's network namespace (or shared by one), or an
     image tag that no longer points at the image the container runs;
  2. creates a clone under a temporary name (`<name>-logopts`) from the old
     container's Config, HostConfig, network aliases and volumes - anonymous
     volumes included, mounted by name so the data comes along - and checks
     that the clone differs from the old container only in the log keys the
     daemon added (the clone is removed and the old container untouched when
     anything else differs);
  3. stops the old container, renames it `<name>-predating-<id>`, gives the
     clone the name and starts it, then waits until it runs and, with a health
     check, reports healthy;
  4. removes the old container without its volumes, or, when the clone does
     not come up, removes the clone and starts the old container again under
     its own name.

The clone keeps every label, so compose still sees the service's container with
its own config hash and its next `up` behaves as before. With --dry-run it does
steps 1-2 and removes the clone.

Usage: docker-log-opts-recreate.py [--dry-run] [--health-timeout S] [--settle S] NAME...
Exit 0 when every container was recreated or already carried the log opts.

Env overrides (tests): DOCKER_HOST (unix:// only, default
unix:///var/run/docker.sock), DOCKER_DAEMON_JSON (default
/etc/docker/daemon.json, read for its log-opts keys).

Printed output names fields and containers, never values: a container's
environment holds secrets.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import socket
import sys
import time
import urllib.parse

DEFAULT_STOP_TIMEOUT = (
    30  # seconds; compose's default 10 s is short for a busy database
)


class Refused(Exception):
    pass


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self.socket_path = path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.socket_path)
        self.sock = sock


class Engine:
    def __init__(self, host: str):
        if not host.startswith("unix://"):
            raise SystemExit(f"DOCKER_HOST must be a unix:// socket, got {host!r}")
        self.path = host[len("unix://") :]

    def call(self, method, path, body=None, query=None, ok=(200, 201, 204), timeout=60):
        if query:
            path = f"{path}?{urllib.parse.urlencode(query)}"
        conn = UnixHTTPConnection(self.path, timeout)
        try:
            payload = None if body is None else json.dumps(body)
            headers = {"Content-Type": "application/json"} if payload else {}
            conn.request(method, path, body=payload, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
        finally:
            conn.close()
        if resp.status not in ok:
            try:
                message = json.loads(raw).get("message", "")
            except ValueError:
                message = raw.decode(errors="replace")[:200]
            raise Refused(
                f"{method} {path.split('?')[0]}: HTTP {resp.status} {message}"
            )
        return json.loads(raw) if raw.strip() else None

    def inspect(self, name):
        return self.call("GET", f"/containers/{urllib.parse.quote(name)}/json")

    def exists(self, name):
        try:
            self.inspect(name)
        except Refused:
            return False
        return True


def daemon_log_opts(path: str) -> dict:
    with open(path) as f:
        opts = json.load(f).get("log-opts") or {}
    if not opts:
        raise SystemExit(f"{path} has no log-opts: nothing for a recreate to add")
    return opts


def missing_keys(container: dict, opts: dict) -> list[str]:
    config = container["HostConfig"]["LogConfig"].get("Config") or {}
    return sorted(k for k in opts if k not in config)


def volume_mounts(container: dict) -> set:
    return {
        (m["Type"], m.get("Name") or m.get("Source"), m["Destination"], m.get("RW"))
        for m in container.get("Mounts") or []
    }


def clone_body(old: dict) -> dict:
    """The create request that rebuilds `old` from its own settings."""
    config = dict(old["Config"])
    # An unset hostname defaults to the container's short id; leave it unset so
    # the clone gets its own, as compose's recreate does.
    if config.get("Hostname") == old["Id"][:12]:
        config.pop("Hostname")
    host = dict(old["HostConfig"])
    mounts = list(host.get("Mounts") or [])
    # An anonymous volume (an image VOLUME nothing else covers) is in neither
    # Binds nor Mounts; without naming it here the clone would get a new, empty
    # one, and once the old container is gone the nightly volume prune would
    # delete the data.
    covered = {m["Target"] for m in mounts}
    covered |= {b.split(":")[1] for b in host.get("Binds") or [] if ":" in b}
    for m in old.get("Mounts") or []:
        if m["Type"] == "volume" and m["Destination"] not in covered:
            mounts.append(
                {
                    "Type": "volume",
                    "Source": m["Name"],
                    "Target": m["Destination"],
                    "ReadOnly": not m.get("RW", True),
                }
            )
    host["Mounts"] = mounts or None
    endpoints = {
        net: {
            k: ep.get(k)
            for k in ("Aliases", "IPAMConfig", "Links", "DriverOpts", "GwPriority")
            if ep.get(k) is not None
        }
        for net, ep in (old["NetworkSettings"].get("Networks") or {}).items()
    }
    return {
        **config,
        "HostConfig": host,
        "NetworkingConfig": {"EndpointsConfig": endpoints},
    }


def differences(old: dict, new: dict, opts: dict) -> list[str]:
    """Fields where the clone is not the old container plus the daemon's log keys."""
    out = []
    old_config = {k: v for k, v in old["Config"].items() if k != "Hostname"}
    new_config = {k: v for k, v in new["Config"].items() if k != "Hostname"}
    out += [
        f"Config.{k}"
        for k in sorted(old_config.keys() | new_config.keys())
        if old_config.get(k) != new_config.get(k)
    ]
    skip = {"LogConfig", "Mounts"}
    # Engine 29 stores a create request's unset OomKillDisable as false, where
    # containers created by the CLI or compose read null; both leave the OOM
    # killer on (and cgroup v2 cannot turn it off at all).
    oh = {
        **old["HostConfig"],
        "OomKillDisable": bool(old["HostConfig"].get("OomKillDisable")),
    }
    nh = {
        **new["HostConfig"],
        "OomKillDisable": bool(new["HostConfig"].get("OomKillDisable")),
    }
    out += [
        f"HostConfig.{k}"
        for k in sorted((oh.keys() | nh.keys()) - skip)
        if oh.get(k) != nh.get(k)
    ]
    ol, nl = oh["LogConfig"], nh["LogConfig"]
    if ol.get("Type") != nl.get("Type"):
        out.append("HostConfig.LogConfig.Type")
    want = {**{k: opts[k] for k in missing_keys(old, opts)}, **(ol.get("Config") or {})}
    if (nl.get("Config") or {}) != want:
        out.append("HostConfig.LogConfig.Config")
    if volume_mounts(old) != volume_mounts(new):
        out.append("Mounts")
    if old["Image"] != new["Image"]:
        out.append("Image")
    on = old["NetworkSettings"].get("Networks") or {}
    nn = new["NetworkSettings"].get("Networks") or {}
    if on.keys() != nn.keys():
        out.append("NetworkSettings.Networks")
    out += [
        f"NetworkSettings.Networks.{n}.Aliases"
        for n in sorted(on.keys() & nn.keys())
        if sorted(on[n].get("Aliases") or []) != sorted(nn[n].get("Aliases") or [])
    ]
    return out


def preflight(engine: Engine, old: dict, opts: dict) -> list[str]:
    """The log keys a recreate adds; [] when the container already carries them."""
    name = old["Name"].lstrip("/")
    log = old["HostConfig"]["LogConfig"]
    if log.get("Type") != "json-file":
        raise Refused(
            f"{name}: log driver {log.get('Type')}, not json-file; the daemon's log opts do not apply"
        )
    missing = missing_keys(old, opts)
    if not missing:
        return []
    if not old["State"].get("Running"):
        raise Refused(f"{name}: not running")
    if old["HostConfig"].get("AutoRemove"):
        raise Refused(
            f"{name}: started with --rm, so stopping it removes it and it cannot be put back"
        )
    if old["HostConfig"].get("NetworkMode", "").startswith("container:"):
        raise Refused(f"{name}: shares another container's network namespace")
    for other in engine.call("GET", "/containers/json", query={"all": "1"}) or []:
        if other.get("HostConfig", {}).get("NetworkMode") in (
            f"container:{old['Id']}",
            f"container:{name}",
        ):
            raise Refused(
                f"{name}: {other['Names'][0].lstrip('/')} shares its network namespace"
            )
    image = engine.call(
        "GET",
        f"/images/{urllib.parse.quote(old['Config']['Image'], safe='/:@')}/json",
        ok=(200, 404),
    )
    if not image or image.get("Id") != old["Image"]:
        raise Refused(
            f"{name}: image {old['Config']['Image']} no longer points at the image it runs"
        )
    return missing


def wait_up(engine: Engine, cid: str, timeout: float, settle: float) -> str:
    """'' once the container is healthy, or without a health check has run for
    `settle` seconds; otherwise why not."""
    start = time.monotonic()
    while True:
        state = engine.inspect(cid)["State"]
        health = (state.get("Health") or {}).get("Status")
        if not state.get("Running"):
            return f"exited ({state.get('ExitCode')})"
        if health == "healthy" or (
            health is None and time.monotonic() - start >= settle
        ):
            return ""
        if health == "unhealthy":
            return "unhealthy"
        if time.monotonic() - start >= timeout:
            return f"not healthy after {timeout:.0f}s ({health})"
        time.sleep(1)


def recreate(
    engine: Engine,
    name: str,
    opts: dict,
    dry_run: bool,
    health_timeout: float,
    settle: float,
) -> str:
    old = engine.inspect(name)
    name = old["Name"].lstrip("/")
    missing = preflight(engine, old, opts)
    if not missing:
        return f"{name}: already carries the log opts, left as is"
    temp = f"{name}-logopts"
    parked = f"{name}-predating-{old['Id'][:12]}"
    for taken in (temp, parked):
        if engine.exists(taken):
            raise Refused(
                f"{name}: a container named {taken} already exists (an earlier run?)"
            )
    new_id = engine.call(
        "POST", "/containers/create", clone_body(old), query={"name": temp}
    )["Id"]
    diff = differences(old, engine.inspect(new_id), opts)
    if diff or dry_run:
        engine.call("DELETE", f"/containers/{new_id}", query={"v": "0", "force": "1"})
        if diff:
            raise Refused(
                f"{name}: a clone would differ in {', '.join(diff)}; old container left as is"
            )
        return f"{name}: would add log keys {', '.join(missing)} (dry run, clone checked and removed)"

    stop_t = old["Config"].get("StopTimeout") or DEFAULT_STOP_TIMEOUT
    stop_q = {"t": stop_t}
    try:
        engine.call(
            "POST",
            f"/containers/{old['Id']}/stop",
            query=stop_q,
            ok=(204, 304),
            timeout=stop_t + 60,
        )
        engine.call("POST", f"/containers/{old['Id']}/rename", query={"name": parked})
        engine.call("POST", f"/containers/{new_id}/rename", query={"name": name})
        engine.call("POST", f"/containers/{new_id}/start", ok=(204, 304))
        why = wait_up(engine, new_id, health_timeout, settle)
    except (Refused, OSError) as e:
        why = str(e)
    if not why:
        engine.call("DELETE", f"/containers/{old['Id']}", query={"v": "0"})
        return f"{name}: recreated with log keys {', '.join(missing)} added; nothing else changed"

    # Roll back: the old container comes back under its own name on its own
    # volumes. Each step is best effort, since the failure may have struck
    # between any two of the steps above.
    steps = [
        ("POST", f"/containers/{new_id}/stop", stop_q, (204, 304)),
        (
            "POST",
            f"/containers/{new_id}/rename",
            {"name": f"{name}-logopts-failed"},
            (200, 204),
        ),
        ("POST", f"/containers/{old['Id']}/rename", {"name": name}, (200, 204)),
        ("POST", f"/containers/{old['Id']}/start", None, (204, 304)),
    ]
    for method, path, query, ok in steps:
        try:
            engine.call(method, path, query=query, ok=ok, timeout=stop_t + 60)
        except (Refused, OSError):
            pass
    back = wait_up(engine, old["Id"], health_timeout, settle)
    if not back:
        engine.call("DELETE", f"/containers/{new_id}", query={"v": "0", "force": "1"})
    state = (
        "running again"
        if not back
        else f"NOT back up ({back}); the clone is kept for inspection"
    )
    raise Refused(
        f"{name}: the recreated container did not come up ({why}); rolled back, old container {state}"
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("names", nargs="+", metavar="NAME")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--health-timeout", type=float, default=180)
    parser.add_argument(
        "--settle",
        type=float,
        default=5,
        help="seconds a container without a health check must stay up",
    )
    args = parser.parse_args(argv)
    engine = Engine(os.environ.get("DOCKER_HOST") or "unix:///var/run/docker.sock")
    opts = daemon_log_opts(
        os.environ.get("DOCKER_DAEMON_JSON", "/etc/docker/daemon.json")
    )
    failed = 0
    for name in args.names:
        try:
            print(
                recreate(
                    engine, name, opts, args.dry_run, args.health_timeout, args.settle
                ),
                flush=True,
            )
        except Refused as e:
            print(f"✗ {e}", file=sys.stderr, flush=True)
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
