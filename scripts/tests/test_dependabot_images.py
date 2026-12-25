"""Dependabot proposes the Docker Hub images of the compose projects and Dockerfile bases.

Intent: Dependabot proposes Docker Hub image bumps for compose and the
Dockerfile bases, with ghcr.io, quay.io, OpenClaw's base and the images that
migrate their database (wger/server, powersync-service) excluded from
auto-merge, each under its own review. Python base updates are held the same way,
since each is a Python version jump that CI does not test. Dependabot holds its
7-day wait only for Docker Hub, so an image anywhere else is not tracked at all (the defect fixed in
the browser image's bump workflow). The images are read from every compose file
and Dockerfile in the repository, the files Dependabot's docker-compose and
docker updaters read, with the image grammar of dependabot-core's file parsers.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

from dependabot_config import covers, groups_taking, tracks

REPO = Path(__file__).resolve().parents[2]
DEPENDABOT = yaml.safe_load((REPO / ".github/dependabot.yml").read_text())
DOCKER_ENTRIES = [
    u
    for u in DEPENDABOT["updates"]
    if u["package-ecosystem"] in ("docker", "docker-compose")
]
HELD = [
    line.strip()
    for line in (REPO / ".github/dependabot-hold.txt").read_text().splitlines()
    if line.strip() and not line.lstrip().startswith("#")
]

# dependabot-core's docker_compose FileFetcher::FILENAME_REGEX, matched anywhere in the name.
COMPOSE_NAME = re.compile(r"(docker-)?compose(-\w+)?(\.[\w-]+)?\.ya?ml", re.I)
# dependabot-core's SharedFileParser REGISTRY, IMAGE and TAG.
IMAGE_SPEC = re.compile(
    r"^(?:(?P<registry>[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+(?::\d+)?)/)?"
    r"(?P<image>[a-z\d]+(?:(?:[._]|__|-*)[a-z\d]+)*(?:/[a-z\d]+(?:(?:[._]|__|-*)[a-z\d]+)*)*)"
    r"(?::(?P<tag>\w[\w.-]{0,127}))?"
)
# A tag Dependabot can compare holds a version; `local` and `latest` hold none.
VERSIONED = re.compile(r"^v?\d")
OPENCLAW_GATEWAY = "/compose/openclaw-gateway"


def _images():
    """(ecosystem, directory, registry, name, tag, file) for every image reference."""
    files = subprocess.run(
        ["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    found = []
    for rel in files:
        path = Path(rel)
        directory = "/" + str(path.parent) if str(path.parent) != "." else "/"
        if path.name.startswith("Dockerfile"):
            refs = [
                m.group(1)
                for m in re.finditer(
                    r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)",
                    (REPO / rel).read_text(),
                    re.M | re.I,
                )
            ]
            ecosystem = "docker"
        elif COMPOSE_NAME.search(path.name) and "/fixtures/" not in rel:
            services = (yaml.safe_load((REPO / rel).read_text()) or {}).get(
                "services"
            ) or {}
            refs = [
                s["image"] for s in services.values() if isinstance(s.get("image"), str)
            ]
            ecosystem = "docker-compose"
        else:
            continue
        for ref in refs:
            m = IMAGE_SPEC.match(ref)
            if not m:
                continue
            registry = m["registry"]
            if registry == "docker.io":
                registry = None
            found.append((ecosystem, directory, registry, m["image"], m["tag"], rel))
    return found


IMAGES = _images()


def _watching(ecosystem, directory, name):
    return [
        u
        for u in DOCKER_ENTRIES
        if u["package-ecosystem"] == ecosystem and tracks(u, directory, name)
    ]


def test_every_docker_hub_image_is_proposed_after_the_7_day_wait():
    hub = [i for i in IMAGES if i[2] is None and i[4] and VERSIONED.match(i[4])]
    # One image of each kind the reading must find: a compose service, a held image and a
    # Dockerfile base.
    assert {"grafana/grafana", "wger/server", "python"} <= {i[3] for i in hub}
    unwatched = [i for i in hub if not _watching(i[0], i[1], i[3])]
    assert unwatched == []
    no_wait = [
        i
        for i in hub
        for u in _watching(i[0], i[1], i[3])
        if (u.get("cooldown") or {}).get("default-days", 0) < 7
    ]
    assert no_wait == []


def test_no_image_outside_docker_hub_is_proposed():
    elsewhere = [i for i in IMAGES if i[2] is not None]
    assert {i[2] for i in elsewhere} >= {"ghcr.io", "quay.io"}
    watched = [i for i in elsewhere if _watching(i[0], i[1], i[3])]
    assert watched == []


def test_openclaw_base_keeps_its_own_release_rule():
    [base] = [i for i in IMAGES if i[1] == OPENCLAW_GATEWAY and i[0] == "docker"]
    assert base[3] == "openclaw/openclaw"
    # Whatever registry it moves to, no docker entry may cover the gateway's directory.
    assert [
        u
        for u in DOCKER_ENTRIES
        if u["package-ecosystem"] == "docker" and covers(u, OPENCLAW_GATEWAY)
    ] == []


@pytest.mark.parametrize("name", HELD)
def test_each_held_image_is_watched_and_comes_as_its_own_pull_request(name):
    refs = [i for i in IMAGES if i[3] == name and i[2] is None]
    assert refs, f"{name} is held but no compose file or Dockerfile uses it"
    for ecosystem, directory, *_ in refs:
        entries = _watching(ecosystem, directory, name)
        assert entries
        assert [g for u in entries for g in groups_taking(u, name)] == []


def test_a_zero_major_image_is_not_grouped_with_routine_updates():
    # REPO-STANDARD G4: a 0.x minor counts as a major, and a major stays its own pull
    # request; in a group it would hold every routine update beside it.
    zero = [i for i in IMAGES if i[2] is None and i[4] and re.match(r"^v?0\.", i[4])]
    assert zero
    grouped = [
        (i[3], g)
        for i in zero
        for u in _watching(i[0], i[1], i[3])
        for g in groups_taking(u, i[3])
    ]
    assert grouped == []
