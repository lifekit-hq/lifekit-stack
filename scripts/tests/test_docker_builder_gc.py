"""Behaviour of scripts/docker-builder-gc.sh's log opts and address pools, and
the deploy's one-time recreate of containers that predate the log opts
(recreate_predating_log_opts in scripts/lib/deploy-common.sh).

`docker` is a stub on PATH that answers from files the test writes: running
container ids, their `docker inspect` JSON, ids removed since the listing
(answered with Docker 29.8.2's error line and exit 1), and the log config a
container created now would get. Its `docker info` reports the address pools in the
daemon.json it was pointed at, the way dockerd reports them once restarted on
that file, unless the test writes the pools a daemon still runs with. No test
runs a real docker command; daemon.json is a temp path (DOCKER_DAEMON_JSON).
"""

from __future__ import annotations

import ipaddress
import json
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/docker-builder-gc.sh"
LIB = REPO / "scripts/lib/deploy-common.sh"

LOG_OPTS = {"tag": "{{.Name}}", "max-size": "50m", "max-file": "3"}

BUILDX = """Name:   default
Driver: docker
GC Policy rule#0:
        All:            false
        Max Used Space: 2GiB
GC Policy rule#1:
        All:            true
        Reserved Space: 50GiB
        Max Used Space: 50GiB
"""

DOCKER_STUB = """#!/bin/sh
echo "docker $*" >> "$DOCKER_LOG"
case "$1" in
  info)
    case "$*" in
      *DefaultAddressPools*)
        if [ -f "$STATE/pools" ]; then cat "$STATE/pools"
        else jq -c '[."default-address-pools"[]? | {Base: .base, Size: .size}] | if . == [] then null else . end' "$DOCKER_DAEMON_JSON"
        fi ;;
      *) echo "${LIVE_RESTORE:-true}" ;;
    esac ;;
  buildx) [ -z "$BUILDX_FAIL" ] || { echo "buildx: boom" >&2; exit 1; }; cat "$STATE/buildx" ;;
  ps) cat "$STATE/ps" 2>/dev/null ;;
  create) [ -z "$CREATE_FAIL" ] || { echo "create: boom" >&2; exit 1; }; echo probe1 ;;
  rm) ;;
  inspect)
    case "$*" in
      *"{{.Image}}"*) echo sha256:img ;;
      *"{{json .HostConfig.LogConfig}}"*) cat "$STATE/probe" ;;
      *) cat "$STATE/inspect"
        if [ -s "$STATE/removed" ]; then
          case "$*" in
            *--type*) sed 's/^/Error response from daemon: No such container: /' "$STATE/removed" >&2 ;;
            *) sed 's/^/error: no such object: /' "$STATE/removed" >&2 ;;
          esac
          exit 1
        fi ;;
    esac ;;
esac
"""


def container(name, service=None, project="proj", log_type="json-file", opts=None):
    labels = {"com.docker.compose.project": project}
    if service:
        labels["com.docker.compose.service"] = service
    return {
        "Name": f"/{name}",
        "Config": {"Labels": labels},
        "HostConfig": {"LogConfig": {"Type": log_type, "Config": opts}},
    }


@pytest.fixture
def box(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(DOCKER_STUB)
    (bin_dir / "docker").chmod(0o755)
    state = tmp_path / "state"
    state.mkdir()
    (state / "buildx").write_text(BUILDX)
    daemon_json = tmp_path / "etc/docker/daemon.json"

    class Box:
        log = tmp_path / "docker.log"
        env = {
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "DOCKER_LOG": str(tmp_path / "docker.log"),
            "STATE": str(state),
            "DOCKER_DAEMON_JSON": str(daemon_json),
        }

        def containers(self, *cs):
            (state / "ps").write_text("".join(f"c{i}\n" for i in range(len(cs))))
            (state / "inspect").write_text(json.dumps(list(cs)))

        def removed(self, *ids):
            """Ids the listing names that are gone by the inspect."""
            with (state / "ps").open("a") as ps:
                ps.write("".join(f"{i}\n" for i in ids))
            (state / "removed").write_text("".join(f"{i}\n" for i in ids))

        def probe(self, opts):
            (state / "probe").write_text(
                json.dumps({"Type": "json-file", "Config": opts})
            )

        def run(self, *args, **extra):
            return subprocess.run(
                ["bash", str(SCRIPT), *args],
                env={**self.env, **extra},
                capture_output=True,
                text=True,
                check=False,
            )

        def calls(self):
            return self.log.read_text().splitlines() if self.log.exists() else []

    b = Box()
    b.daemon_json = daemon_json
    return b


def test_apply_merges_log_opts_next_to_builder_gc_and_keeps_other_keys(box):
    box.daemon_json.parent.mkdir(parents=True)
    box.daemon_json.write_text(
        json.dumps({"dns": ["1.1.1.1"], "log-opts": {"compress": "true"}})
    )

    result = box.run()

    assert result.returncode == 0, result.stderr
    written = json.loads(box.daemon_json.read_text())
    assert written["log-opts"] == {"compress": "true", **LOG_OPTS}
    assert written["dns"] == ["1.1.1.1"]
    assert written["live-restore"] is True
    assert written["builder"]["gc"]["defaultMaxUsedSpace"] == "50GB"

    again = box.run()
    assert again.returncode == 0
    assert "already configured" in again.stdout


# Docker's built-in pools: 172.17.0.0/16 to 172.31.0.0/16 as one /16 each and
# 192.168.0.0/16 in /20s - 31 networks, all lifekit-vps had on 2026-12-16 when
# a new network failed with "all predefined address pools have been fully
# subnetted".
DOCKER_DEFAULT_RANGES = [ipaddress.ip_network(f"172.{i}.0.0/16") for i in range(17, 32)]
DOCKER_DEFAULT_RANGES.append(ipaddress.ip_network("192.168.0.0/16"))


def test_apply_writes_pools_over_dockers_default_ranges_in_24s(box):
    box.daemon_json.parent.mkdir(parents=True)
    box.daemon_json.write_text(json.dumps({"dns": ["1.1.1.1"]}))

    result = box.run()

    assert result.returncode == 0, result.stderr
    pools = json.loads(box.daemon_json.read_text())["default-address-pools"]
    bases = [ipaddress.ip_network(p["base"]) for p in pools]
    # Same addresses as Docker's defaults, so whatever trusts container
    # addresses by range keeps matching; only the network size changes.
    assert list(ipaddress.collapse_addresses(bases)) == list(
        ipaddress.collapse_addresses(DOCKER_DEFAULT_RANGES)
    )
    assert {p["size"] for p in pools} == {24}
    assert sum(2 ** (24 - b.prefixlen) for b in bases) == 4096


def test_check_fails_while_the_running_daemon_predates_the_pools(box):
    box.run()
    box.containers(container("a", opts=LOG_OPTS))
    (Path(box.env["STATE"]) / "pools").write_text("null\n")

    result = box.run("--check")

    assert result.returncode == 1
    assert "live daemon: default address pools = null" in result.stdout


def test_check_passes_when_file_daemon_and_every_container_match(box):
    box.run()
    box.containers(
        container("a", opts=LOG_OPTS),
        # A compose service's own max-size still carries the opts.
        container("b", opts={**LOG_OPTS, "max-size": "10m"}),
        # Another log driver never gets them and is not a gap.
        container("c", log_type="journald", opts={}),
    )

    result = box.run("--check")

    assert result.returncode == 0, result.stdout
    assert "every running json-file container carries the log opts" in result.stdout


def test_check_names_containers_created_before_the_log_opts(box):
    box.run()
    box.containers(
        container("devclaw-devclaw-mcp-1", opts={"max-size": "50m", "max-file": "3"}),
        container("old-1", opts=None),
        container("new-1", opts=LOG_OPTS),
    )

    result = box.run("--check")

    assert result.returncode == 1
    assert "2 running json-file container(s) without the log opts" in result.stdout
    assert "devclaw-devclaw-mcp-1 old-1" in result.stdout
    assert "new-1" not in result.stdout


def test_check_reads_the_rest_when_a_listed_container_was_removed(box):
    # A container that ended between --check's docker ps and docker inspect
    # made it print "could not read their log opts" for the whole box.
    box.run()
    box.containers(container("old-1", opts=None), container("new-1", opts=LOG_OPTS))
    box.removed("c9")

    result = box.run("--check")

    assert result.returncode == 1
    assert "1 running json-file container(s) without the log opts" in result.stdout
    assert "(created before them): old-1" in result.stdout


def test_check_fails_on_a_daemon_json_without_the_log_opts(box):
    box.daemon_json.parent.mkdir(parents=True)
    box.run()
    written = json.loads(box.daemon_json.read_text())
    del written["log-opts"]
    box.daemon_json.write_text(json.dumps(written))
    box.containers(container("a", opts=LOG_OPTS))

    result = box.run("--check")

    assert result.returncode == 1
    assert "log-opts is not the repository value" in result.stdout


def test_check_stale_containers_are_definite_even_when_buildx_is_unreadable(box):
    box.run()
    box.containers(container("a", opts=LOG_OPTS))
    assert box.run("--check", BUILDX_FAIL="1").returncode == 2

    box.containers(container("old-1", opts=None))
    assert box.run("--check", BUILDX_FAIL="1").returncode == 1


@pytest.mark.parametrize(
    ("probe_opts", "code"),
    [(LOG_OPTS, 0), ({"max-size": "50m", "max-file": "3"}, 1), (None, 1)],
)
def test_log_opts_live_asks_a_throwaway_container_and_removes_it(box, probe_opts, code):
    box.containers(container("a", opts=None))
    box.probe(probe_opts)

    assert box.run("--log-opts-live").returncode == code
    calls = box.calls()
    assert "docker create --network none --entrypoint true sha256:img" in calls
    assert "docker rm -f -v probe1" in calls
    assert not any(c.startswith("docker start") for c in calls)


def test_log_opts_live_is_undetermined_without_a_probe(box):
    box.containers()
    assert box.run("--log-opts-live").returncode == 2
    box.containers(container("a", opts=None))
    assert box.run("--log-opts-live", CREATE_FAIL="1").returncode == 2


# --- deploy-common.sh: recreate_predating_log_opts ---------------------------

HELPER = """
set -euo pipefail
REPO_DIR="$1"
source "$2"
fake_compose() { echo "compose $*" >> "$DOCKER_LOG"; }
recreate_predating_log_opts proj fake_compose
recreate_predating_log_opts other fake_compose
recreate_predating_log_opts proj fake_compose traefik
printf 'failures=%s\\n' "${#DEPLOY_FAILURES[@]}"
"""


def run_helper(box):
    return subprocess.run(
        ["bash", "-c", HELPER, "helper", str(REPO), str(LIB)],
        env=box.env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_deploy_recreates_only_services_without_the_tag_once_the_daemon_applies_it(
    box,
):
    box.containers(
        container("proj-web-1", "web", opts=None),
        container("proj-db-1", "db", opts={"max-size": "50m"}),
        container("proj-ok-1", "ok", opts=LOG_OPTS),
        container("proj-j-1", "j", log_type="journald", opts={}),
    )
    box.probe(LOG_OPTS)

    result = run_helper(box)

    assert result.returncode == 0, result.stderr
    assert "failures=0" in result.stdout
    calls = box.calls()
    recreates = [c for c in calls if c.startswith("compose ")]
    # The stub answers every project with the same containers, so each call
    # sees the same gaps; the service filter limits the third.
    assert recreates[0] == "compose up -d --no-deps --force-recreate db web"
    assert len(recreates) == 2
    # The live daemon is asked once per deploy, not once per project.
    assert sum(c.startswith("docker create") for c in calls) == 1


def test_deploy_does_not_recreate_before_the_daemon_applies_the_opts(box):
    box.containers(container("proj-web-1", "web", opts=None))
    box.probe({"max-size": "50m", "max-file": "3"})

    result = run_helper(box)

    assert result.returncode == 0, result.stderr
    assert not any(c.startswith("compose ") for c in box.calls())
    assert "the running daemon does not apply them yet" in result.stderr
    assert sum(c.startswith("docker create") for c in box.calls()) == 1


def test_deploy_is_a_no_op_once_every_container_carries_the_tag(box):
    box.containers(container("proj-web-1", "web", opts=LOG_OPTS))

    result = run_helper(box)

    assert result.returncode == 0, result.stderr
    calls = box.calls()
    assert not any(c.startswith(("compose ", "docker create")) for c in calls)
