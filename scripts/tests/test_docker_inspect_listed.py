"""scripts/lib/docker-inspect-listed.sh: inspect the containers a listing named.

Every script that lists containers with `docker ps` and then inspects the ids
used to fail when one of them was removed in between (the deploy's contract
check went red on 2026-12-24; the ready gauge, the builder GC check, the
data-flow lint and the deploy's config-file recreate had the same call). The
helper skips exactly that case and keeps every other docker error.

FAKE_DOCKER answers `inspect` the way Docker 29.8.2 did on the box: the
containers it still has on stdout and, per id it no longer has, one stderr line
worded by `--type`, then exit 1; an unreachable daemon prints `[]` and the
connect error twice.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
LIB = REPO / "scripts/lib/docker-inspect-listed.sh"

FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, sys
state = os.environ["STATE_DIR"]
args = sys.argv[1:]
assert args[0] == "inspect", args
if os.path.exists(os.path.join(state, "daemon_gone")):
    print("[]")
    sys.stderr.write(2 * (
        "failed to connect to the docker API at unix:///var/run/docker.sock; check if"
        " the path is correct and if the daemon is running: dial unix"
        " /var/run/docker.sock: connect: no such file or directory\n"))
    sys.exit(1)
running = json.load(open(os.path.join(state, "running.json")))
removed = json.load(open(os.path.join(state, "removed.json")))
print(json.dumps([c for c in running if c["Id"][:12] in args], indent=4))
missing = [i for i in args[1:] if i in removed]
for i in missing:
    if "--type" in args:
        sys.stderr.write(f"Error response from daemon: No such container: {i}\n")
    else:
        sys.stderr.write(f"error: no such object: {i}\n")
sys.exit(1 if missing else 0)
"""

NOTIFY_RELAY = {
    "Id": "5d2318866758b0b9a6c1e0f4d1f2a3b4c5d6e7f8091a2b3c4d5e6f708192a3b4",
    "Name": "/compose-notify-relay-1",
    "State": {"Status": "running", "Running": True},
}
REMOVED = "30d12e1bdc19"  # a test container that ended after `docker ps` listed it


@pytest.fixture
def docker(tmp_path):
    fake = tmp_path / "docker"
    fake.write_text(FAKE_DOCKER)
    fake.chmod(0o755)
    (tmp_path / "running.json").write_text(json.dumps([NOTIFY_RELAY]))
    (tmp_path / "removed.json").write_text(json.dumps([REMOVED]))

    def inspect(*ids):
        return subprocess.run(
            ["bash", str(LIB), *ids],
            env={**os.environ, "DOCKER": str(fake), "STATE_DIR": str(tmp_path)},
            capture_output=True,
            text=True,
            check=False,
        )

    inspect.state = tmp_path
    return inspect


def test_a_container_removed_after_the_listing_is_skipped(docker):
    res = docker(REMOVED, NOTIFY_RELAY["Id"][:12])
    assert res.returncode == 0, res.stderr
    assert [c["Name"] for c in json.loads(res.stdout)] == ["/compose-notify-relay-1"]
    assert res.stderr.count(REMOVED) == 1


def test_every_listed_container_removed_reads_as_none(docker):
    res = docker(REMOVED)
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout) == []


def test_any_other_docker_error_still_fails_with_its_message(docker):
    (docker.state / "daemon_gone").touch()
    res = docker(NOTIFY_RELAY["Id"][:12])
    assert res.returncode == 1
    assert "failed to connect to the docker API" in res.stderr
