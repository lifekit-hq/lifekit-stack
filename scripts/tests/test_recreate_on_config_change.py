"""The deploy recreates a service whose start-time config file changed
(recreate_on_config_change in scripts/lib/deploy-common.sh).

Docker Compose recreates a service only when its compose definition changes,
never when a bind-mounted file does, so a merged edit to SearXNG's settings sat
unread by the running container. A service names such files in its
`lifekit.config-files` label; the helper compares each file's modification
time with the container's start.

`docker` is a stub on PATH that answers `ps` and `inspect` from files the test
writes; the compose call is a shell function that logs. No test runs docker.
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
  inspect) cat "$STATE/inspect" ;;
esac
"""

HELPER = """
set -euo pipefail
REPO_DIR="$1"
source "$2"
fake_compose() { echo "compose $*" >> "$DOCKER_LOG"; }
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

        def containers(self, *cs):
            (state / "ps").write_text("".join(f"c{i}\n" for i in range(len(cs))))
            (state / "inspect").write_text(json.dumps(list(cs)))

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
            return [c for c in lines if c.startswith("compose ")]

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


def test_a_project_without_declared_files_asks_nothing_more_of_docker(box):
    box.containers()

    r = box.run()

    assert r.returncode == 0, r.stderr
    assert "failures=0" in r.stdout
    calls = box.log.read_text().splitlines()
    assert [c.split()[1] for c in calls] == ["ps"]


@pytest.mark.parametrize(
    "compose_file", COMPOSE_FILES, ids=lambda p: str(p.parent.name)
)
def test_every_declared_config_file_exists_and_is_mounted(compose_file):
    # A typo would only surface as a failed deploy; a file the service does not
    # use would recreate it for nothing.
    services = (yaml.safe_load(compose_file.read_text()) or {}).get("services") or {}
    for name, svc in services.items():
        labels = svc.get("labels") or {}
        if isinstance(labels, list):
            labels = dict(item.split("=", 1) for item in labels)
        mounted = {
            os.path.normpath(v.split(":", 1)[0])
            for v in svc.get("volumes") or []
            if isinstance(v, str) and v.startswith(".")
        }
        # A seccomp profile is read by compose and inlined at create, not
        # mounted, but a change to it still needs the recreate.
        mounted |= {
            os.path.normpath(o.split(":", 1)[1])
            for o in svc.get("security_opt") or []
            if isinstance(o, str) and o.startswith("seccomp:.")
        }
        for rel in str(labels.get("lifekit.config-files", "")).split():
            assert (compose_file.parent / rel).is_file(), f"{name}: {rel}"
            # A folder mount covers the files in it: the otel-collector mounts
            # its config folder, not the file.
            path = os.path.normpath(rel)
            assert any(
                path == m or path.startswith(m + os.sep) for m in mounted
            ), f"{name}: {rel} is not mounted"
