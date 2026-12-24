"""The deploy recreates a service whose start-time config file changed
(recreate_on_config_change in scripts/lib/deploy-common.sh).

Docker Compose recreates a service only when its compose definition changes,
never when a bind-mounted file does, so a merged edit to SearXNG's settings sat
unread by the running container. A service names such files in its
`lifekit.config-files` label; the helper compares each file's modification
time with the container's start.

`docker` is a stub on PATH that answers `ps` and `inspect` from files the test
writes, a container removed since the listing with Docker 29.8.2's error line
and exit 1; the compose call is a shell function that logs and answers `config`
from a file the test writes. No test runs docker.

The last three tests hold the compose files to the rule in AGENTS.md: a repo file
a service mounts is either declared in that label or picked up while the
service runs. Loki and Tempo mounted their configs with neither, so merged
edits to them waited for a recreate by hand.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
LIB = REPO / "scripts/lib/deploy-common.sh"
COMPOSE_FILES = sorted(REPO.glob("compose/**/docker-compose.yml"))

# Docker's StartedAt carries nanoseconds, as the live SearXNG container's did.
STARTED_AT = "2026-12-20T13:58:33.446328013Z"
STARTED = datetime.fromisoformat("2026-12-20T13:58:33.446328+00:00").timestamp()

DOCKER_STUB = """#!/bin/sh
echo "docker $*" >> "$DOCKER_LOG"
case "$1" in
  ps) cat "$STATE/ps" 2>/dev/null ;;
  inspect) cat "$STATE/inspect"
    if [ -s "$STATE/removed" ]; then
      case "$*" in
        *--type*) sed 's/^/Error response from daemon: No such container: /' "$STATE/removed" >&2 ;;
        *) sed 's/^/error: no such object: /' "$STATE/removed" >&2 ;;
      esac
      exit 1
    fi ;;
esac
"""

HELPER = """
set -euo pipefail
REPO_DIR="$1"
source "$2"
fake_compose() {
  echo "compose $*" >> "$DOCKER_LOG"
  if [[ "$1" == config ]]; then cat "$STATE/config"; fi
}
recreate_on_config_change openclaw fake_compose
printf 'failures=%s\\n' "${#DEPLOY_FAILURES[@]}"
"""


def container(service, workdir, files):
    return {
        "Name": f"/openclaw-{service}-1",
        "State": {"Status": "running", "StartedAt": STARTED_AT},
        "Config": {
            "Labels": {
                "com.docker.compose.project": "openclaw",
                "com.docker.compose.service": service,
                "com.docker.compose.oneoff": "False",
                "com.docker.compose.project.working_dir": str(workdir),
                "lifekit.config-files": files,
            }
        },
    }


@pytest.fixture
def box(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(DOCKER_STUB)
    (bin_dir / "docker").chmod(0o755)
    state = tmp_path / "state"
    state.mkdir()
    workdir = tmp_path / "compose/openclaw"
    workdir.mkdir(parents=True)

    class Box:
        log = tmp_path / "docker.log"
        env = {
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "DOCKER_LOG": str(tmp_path / "docker.log"),
            "STATE": str(state),
        }

        def file(self, rel, seconds_after_start):
            path = workdir / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("engines: []\n")
            t = STARTED + seconds_after_start
            os.utime(path, (t, t))

        def containers(self, *cs, depends_on=None):
            (state / "ps").write_text("".join(f"c{i}\n" for i in range(len(cs))))
            (state / "inspect").write_text(json.dumps(list(cs)))
            # The shape `docker compose config --format json` prints: a service
            # without dependencies has no depends_on key.
            services = {
                c["Config"]["Labels"]["com.docker.compose.service"]: {} for c in cs
            }
            for name, deps in (depends_on or {}).items():
                services.setdefault(name, {})["depends_on"] = deps
            (state / "config").write_text(json.dumps({"services": services}))

        def removed(self, *ids):
            """Ids the listing names that are gone by the inspect."""
            with (state / "ps").open("a") as ps:
                ps.write("".join(f"{i}\n" for i in ids))
            (state / "removed").write_text("".join(f"{i}\n" for i in ids))

        def run(self):
            return subprocess.run(
                ["bash", "-c", HELPER, "helper", str(REPO), str(LIB)],
                env=self.env,
                capture_output=True,
                text=True,
                check=False,
            )

        def recreates(self):
            lines = self.log.read_text().splitlines() if self.log.exists() else []
            return [c for c in lines if c.startswith("compose up ")]

    b = Box()
    b.workdir = workdir
    return b


def test_a_config_file_written_after_the_start_recreates_only_its_service(box):
    # A deploy's git pull rewrote searxng's settings after the container started.
    box.file("searxng/settings.yml", 3600)
    box.file("other/conf.yml", -3600)
    box.containers(
        container("searxng", box.workdir, "searxng/settings.yml"),
        container("other", box.workdir, "other/conf.yml"),
    )

    r = box.run()

    assert r.returncode == 0, r.stderr
    assert "failures=0" in r.stdout
    assert box.recreates() == ["compose up -d --no-deps --force-recreate searxng"]


def test_a_container_removed_after_the_listing_fails_nothing(box):
    # Under pipefail, docker's exit 1 for a container that ended between the
    # listing and the inspect queued a deploy failure for the project.
    box.file("searxng/settings.yml", 3600)
    box.containers(container("searxng", box.workdir, "searxng/settings.yml"))
    box.removed("c9")

    r = box.run()

    assert r.returncode == 0, r.stderr
    assert "failures=0" in r.stdout
    assert box.recreates() == ["compose up -d --no-deps --force-recreate searxng"]


def test_a_container_started_after_its_config_was_written_is_left_alone(box):
    # `up -d` already recreated it this deploy, or nothing changed since.
    box.file("searxng/settings.yml", -1)
    box.containers(container("searxng", box.workdir, "searxng/settings.yml"))

    r = box.run()

    assert r.returncode == 0, r.stderr
    assert "failures=0" in r.stdout
    assert box.recreates() == []


def test_any_one_changed_file_of_several_recreates_the_service(box):
    box.file("a.yml", -60)
    box.file("b.yml", 60)
    box.containers(container("svc", box.workdir, "a.yml b.yml"))

    r = box.run()

    assert r.returncode == 0, r.stderr
    assert box.recreates() == ["compose up -d --no-deps --force-recreate svc"]


def test_a_label_naming_a_missing_file_fails_the_deploy_and_still_recreates_the_rest(
    box,
):
    box.file("searxng/settings.yml", 60)
    box.containers(
        container("searxng", box.workdir, "searxng/settings.yml"),
        container("typo", box.workdir, "searxng/setings.yml"),
    )

    r = box.run()

    assert r.returncode == 0, r.stderr
    assert "failures=1" in r.stdout
    assert "typo: " in r.stderr
    assert box.recreates() == ["compose up -d --no-deps --force-recreate searxng"]


def test_a_recreated_service_takes_its_restart_true_dependents_with_it(box):
    # wger's depends_on as `docker compose config --format json` printed it on
    # the reference box. nginx resolves `web` once at start; --no-deps keeps
    # Compose from restarting it, so a web recreated alone left nginx proxying
    # to the removed container. powersync resolves web per request.
    box.file("lifekit/lifekit_settings.py", 60)
    box.file("nginx.conf", -3600)
    box.containers(
        container("web", box.workdir, "lifekit/lifekit_settings.py"),
        container("nginx", box.workdir, "nginx.conf"),
        depends_on={
            "nginx": {
                "web": {
                    "condition": "service_healthy",
                    "restart": True,
                    "required": True,
                }
            },
            "powersync": {
                "db": {"condition": "service_healthy", "required": True},
                "web": {"condition": "service_healthy", "required": True},
            },
            "web": {
                "cache": {"condition": "service_healthy", "required": True},
                "db": {"condition": "service_healthy", "required": True},
            },
        },
    )

    r = box.run()

    assert r.returncode == 0, r.stderr
    assert "failures=0" in r.stdout
    assert box.recreates() == ["compose up -d --no-deps --force-recreate web nginx"]


def test_a_project_without_declared_files_asks_nothing_more_of_docker(box):
    box.containers()

    r = box.run()

    assert r.returncode == 0, r.stderr
    assert "failures=0" in r.stdout
    calls = box.log.read_text().splitlines()
    assert [c.split()[1] for c in calls] == ["ps"]


# Mounted repo paths a service reads again while it runs, so they need no
# lifekit.config-files entry. Keyed by compose folder and service; a path is
# relative to the compose folder, as in the volume, and covers the files under it.
RELOADED = {
    ("compose", "prometheus"): [
        # deploy.sh "Reload Prometheus' scrape config": SIGHUP re-reads
        # prometheus.yml and the rule files it names.
        "observability/prometheus",
    ],
    ("compose", "grafana"): [
        # deploy.sh reloads alerting and datasource provisioning through the
        # admin API.
        "observability/grafana/provisioning/alerting",
        "observability/grafana/provisioning/datasources",
        # The lifekit dashboards provider polls this folder (Grafana's default
        # updateIntervalSeconds, 10 s); the providers file itself is declared.
        "observability/grafana/provisioning/dashboards/lifekit",
    ],
    ("compose/edge", "traefik"): [
        # --providers.file.watch=true: traefik reloads its routes on change.
        "traefik",
    ],
    ("compose/openclaw", "openclaw-gateway"): [
        # A change to the gateway's SOPS file starts the OpenClaw deploy
        # (scripts/lib/openclaw-paths.sh), which runs `openclaw secrets reload`;
        # the folder's other files are not the gateway's.
        "../../secrets",
    ],
}


def compose_services(compose_file):
    return (yaml.safe_load(compose_file.read_text()) or {}).get("services") or {}


def declared_files(svc):
    labels = svc.get("labels") or {}
    if isinstance(labels, list):
        labels = dict(item.split("=", 1) for item in labels)
    return {
        os.path.normpath(rel)
        for rel in str(labels.get("lifekit.config-files", "")).split()
    }


def repo_mounts(svc):
    """Repo paths a service gets at create, relative to its compose folder."""
    mounted = set()
    for v in svc.get("volumes") or []:
        source = v.split(":", 1)[0] if isinstance(v, str) else v.get("source", "")
        if isinstance(v, dict) and v.get("type") != "bind":
            continue
        if source.startswith("."):
            mounted.add(os.path.normpath(source))
    # A seccomp profile is read by compose and inlined at create, not
    # mounted, but a change to it still needs the recreate.
    mounted |= {
        os.path.normpath(o.split(":", 1)[1])
        for o in svc.get("security_opt") or []
        if isinstance(o, str) and o.startswith("seccomp:.")
    }
    return mounted


def tracked_files(compose_dir, rel):
    """Files git tracks at or under rel, relative to compose_dir."""
    out = subprocess.run(
        ["git", "ls-files", "-z", "--", str((compose_dir / rel).resolve())],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return sorted(os.path.relpath(REPO / f, compose_dir) for f in out.split("\0") if f)


def under(path, prefix):
    return path == prefix or path.startswith(prefix + os.sep)


@pytest.mark.parametrize(
    "compose_file", COMPOSE_FILES, ids=lambda p: str(p.parent.name)
)
def test_every_declared_config_file_exists_and_is_mounted(compose_file):
    # A typo would only surface as a failed deploy; a file the service does not
    # use would recreate it for nothing.
    for name, svc in compose_services(compose_file).items():
        mounted = repo_mounts(svc)
        for rel in declared_files(svc):
            assert (compose_file.parent / rel).is_file(), f"{name}: {rel}"
            # A folder mount covers the files in it: the otel-collector mounts
            # its config folder, not the file.
            assert any(under(rel, m) for m in mounted), f"{name}: {rel} is not mounted"


@pytest.mark.parametrize(
    "compose_file", COMPOSE_FILES, ids=lambda p: str(p.parent.name)
)
def test_every_mounted_repo_file_is_declared_or_reloaded(compose_file):
    folder = str(compose_file.parent.relative_to(REPO))
    unread = []
    for name, svc in compose_services(compose_file).items():
        covered = declared_files(svc) | set(RELOADED.get((folder, name), []))
        for mount in sorted(repo_mounts(svc)):
            unread += [
                f"{folder} {name}: {rel}"
                for rel in tracked_files(compose_file.parent, mount)
                if not any(under(rel, c) for c in covered)
            ]
    assert not unread, (
        "mounted, but no lifekit.config-files label names it and RELOADED here "
        "has no reload for it, so a merged edit would wait for a recreate by "
        "hand:\n" + "\n".join(unread)
    )


@pytest.mark.parametrize("key", sorted(RELOADED), ids="/".join)
def test_every_reloaded_path_is_a_mounted_repo_path(key):
    # An entry left behind after its mount moved would exempt nothing, and one
    # for the wrong folder would hide the file it meant.
    folder, name = key
    compose_file = REPO / folder / "docker-compose.yml"
    svc = compose_services(compose_file).get(name)
    assert svc is not None, f"{folder} has no service {name}"
    mounted = repo_mounts(svc)
    for rel in RELOADED[key]:
        assert any(under(rel, m) for m in mounted), f"{name}: {rel} is not mounted"
        assert tracked_files(compose_file.parent, rel), f"{name}: no file under {rel}"
