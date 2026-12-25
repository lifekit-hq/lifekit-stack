"""A Dependabot update of a held image never auto-merges.

Intent: Dependabot proposes Docker Hub image bumps, with the images that migrate
their database on start (wger/server, powersync-service) excluded from
auto-merge, each under its own review. Python base updates are held the same
way, since each is a Python version jump that CI, on Python 3.12, does not test
and the deploy builds first. scripts/dependabot-hold.sh decides for the Hold job of
.github/workflows/dependabot-auto-merge.yml, which passes its answer to the
shared rule as auto-merge.

Its input is dependabot/fetch-metadata's updated-dependencies-json, in the shape
of lifekit-hq/.github's recorded fixtures (tests/standard/dependabot/*.json).
The versions are Docker Hub tags read on 2026-12-25: wger/server's last update,
2.6.0 to 2.7.0, and from the pins of that day to a newer tag, powersync-service
1.29.1 to 1.31.1, nginx 1.28.3-alpine to 1.29.3-alpine, loki 3.1.1 to 3.6.24,
node-exporter v1.8.2 to v1.13.1, and container-exporter's base python
3.12-alpine to 3.15-alpine, the tag dependabot-core 0.409.0 proposed that day.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/dependabot-hold.sh"


def _update(name, update_type, prev, new, directory, group=None):
    update = {
        "dependencyName": name,
        "dependencyType": "direct:production",
        "updateType": f"version-update:semver-{update_type}",
        "directory": directory,
        "packageEcosystem": "docker_compose",
        "targetBranch": "main",
        "prevVersion": prev,
        "newVersion": new,
    }
    if group:
        update["dependencyGroup"] = group
    return update


WGER = _update("wger/server", "minor", "2.6.0", "2.7.0", "/compose/wger")
POWERSYNC = _update(
    "journeyapps/powersync-service", "minor", "1.29.1", "1.31.1", "/compose/wger"
)
NGINX = _update(
    "nginx",
    "minor",
    "1.28.3-alpine",
    "1.29.3-alpine",
    "/compose/wger",
    "minor-and-patch",
)
PYTHON_BASE = {
    **_update(
        "python", "minor", "3.12-alpine", "3.15-alpine", "/compose/container-exporter"
    ),
    "packageEcosystem": "docker",
}
OBSERVABILITY = [
    _update("grafana/loki", "minor", "3.1.1", "3.6.24", "/compose", "minor-and-patch"),
    _update(
        "prom/node-exporter",
        "minor",
        "v1.8.2",
        "v1.13.1",
        "/compose",
        "minor-and-patch",
    ),
]


def _decide(updates, auto_merge):
    env = {
        "PATH": os.environ["PATH"],
        "UPDATES_JSON": updates if isinstance(updates, str) else json.dumps(updates),
        "AUTO_MERGE": auto_merge,
    }
    run = subprocess.run(
        ["bash", str(SCRIPT)], cwd=REPO, env=env, capture_output=True, text=True
    )
    outputs = dict(line.split("=", 1) for line in run.stdout.splitlines())
    return run.returncode, outputs


def test_a_wger_server_minor_is_held_after_the_drill_too():
    assert _decide([WGER], "true") == (
        0,
        {"held": "wger/server", "auto-merge": "false"},
    )


def test_a_powersync_minor_is_held_after_the_drill_too():
    assert _decide([POWERSYNC], "true") == (
        0,
        {"held": "journeyapps/powersync-service", "auto-merge": "false"},
    )


def test_a_python_base_minor_is_held_after_the_drill_too():
    assert _decide([PYTHON_BASE], "true") == (
        0,
        {"held": "python", "auto-merge": "false"},
    )


def test_a_group_that_carries_a_held_image_is_held_whole():
    assert _decide([NGINX, WGER], "true") == (
        0,
        {"held": "wger/server", "auto-merge": "false"},
    )


def test_a_routine_group_auto_merges_only_after_the_drill():
    assert _decide(OBSERVABILITY, "true") == (0, {"held": "", "auto-merge": "true"})
    assert _decide(OBSERVABILITY, "false") == (0, {"held": "", "auto-merge": "false"})


def test_an_empty_update_list_never_auto_merges():
    # A list that names no dependency cannot show the pull request is free of a held image.
    assert _decide([], "true") == (0, {"held": "", "auto-merge": "false"})


def test_a_malformed_update_list_stops_the_run():
    code, outputs = _decide('{"dependencyName": "wger/server"}', "true")
    assert code != 0
    assert outputs == {}
