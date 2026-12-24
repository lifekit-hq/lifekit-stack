"""scripts/host-gauge/disk-by-owner.py against a fake docker and a folder tree.

Intent (the budget-alerts task): a daily disk-by-owner gauge for Docker cache,
images and volumes, home folders, /srv and /tmp, plus each budget group's own
share, read at idle priority.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/host-gauge/disk-by-owner.py"
sys.path.insert(0, str(REPO / "scripts/host-gauge"))
sys.path.insert(0, str(REPO / "scripts/lib"))

import importlib.util  # noqa: E402

_SPEC = importlib.util.spec_from_file_location("disk_by_owner", SCRIPT)
gauge = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(gauge)

# `docker system df --format json`: one object per line, sizes in docker's units.
SUMMARY = "\n".join(
    json.dumps(row)
    for row in (
        {"Type": "Images", "Size": "55.96GB"},
        {"Type": "Containers", "Size": "106.9MB"},
        {"Type": "Local Volumes", "Size": "17.81GB"},
        {"Type": "Build Cache", "Size": "37.38GB"},
    )
)
VOLUMES = {
    "Volumes": [
        # platform's volume still carries the finance-sentry project's old label.
        {"Name": "docker_loki_data", "Size": "1.2GB"},
        {"Name": "wger_media", "Size": "1.5GB"},
        {"Name": "identity_db", "Size": "300MB"},
        {"Name": "edge_certs", "Size": "10MB"},
        {"Name": "orphaned", "Size": "4GB"},
    ]
}


def container(project: str, *volumes: str) -> dict:
    return {
        "Config": {"Labels": {"com.docker.compose.project": project}},
        "Mounts": [{"Type": "volume", "Name": v} for v in volumes]
        + [{"Type": "bind", "Name": "", "Source": "/srv/x"}],
    }


INSPECT = [
    container("compose", "docker_loki_data"),
    container("wger", "wger_media"),
    container("identity", "identity_db"),
    container("edge", "edge_certs"),
]


def test_docker_sizes_are_decimal_bytes():
    assert gauge.parse_size("438MB") == 438_000_000
    assert gauge.parse_size("8.29kB") == 8290
    assert gauge.parse_size("0B") == 0
    assert gauge.parse_size("1.5GiB") == 1_610_612_736
    with pytest.raises(ValueError):
        gauge.parse_size("about 3 GB")


def test_a_volume_belongs_to_the_project_whose_containers_mount_it():
    groups = gauge.group_bytes(
        gauge.deployed_projects.load(),
        gauge.volume_sizes(json.dumps(VOLUMES)),
        gauge.volume_projects(INSPECT),
        {},
    )
    assert groups["platform"] == 1_200_000_000
    assert groups["wger"] == 1_500_000_000
    # identity and edge share one budget: their volumes add up.
    assert groups["identity and edge"] == 310_000_000
    # A volume nobody mounts is in no group.
    assert sum(groups.values()) == 3_010_000_000


def test_srv_folders_count_for_the_group_the_list_gives_them():
    groups = gauge.group_bytes(
        gauge.deployed_projects.load(),
        {},
        {},
        {"/srv/openclaw": 7, "/srv/openclaw-config": 3, "/srv/memory": 100},
    )
    assert groups["openclaw"] == 10
    assert groups["platform"] == 0


@pytest.fixture
def box(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    docker = bindir / "docker"
    docker.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "${FAKE_DOCKER_FAIL:-}" == 1 ]]; then echo "daemon down" >&2; exit 1; fi\n'
        'case "$*" in\n'
        '  "system df --format json") cat "$FAKE_DIR/summary" ;;\n'
        '  "system df -v --format json") cat "$FAKE_DIR/volumes" ;;\n'
        '  "ps -aq") echo c1 ;;\n'
        '  "inspect c1") cat "$FAKE_DIR/inspect" ;;\n'
        "esac\n"
    )
    docker.chmod(0o755)
    fake = tmp_path / "fake"
    fake.mkdir()
    (fake / "summary").write_text(SUMMARY)
    (fake / "volumes").write_text(json.dumps(VOLUMES))
    (fake / "inspect").write_text(json.dumps(INSPECT))
    home, srv, tmp = tmp_path / "home", tmp_path / "srv", tmp_path / "tmp"
    for d in (home / "alice", home / "bob", srv / "openclaw", srv / "memory", tmp):
        d.mkdir(parents=True)
    (home / "alice/big").write_bytes(b"x" * 2_097_152)
    (srv / "openclaw/data").write_bytes(b"x" * 1_048_576)
    (srv / "memory/notes").write_bytes(b"x" * 524_288)
    (tmp / "scratch").write_bytes(b"x" * 262_144)

    def run(script=SCRIPT, **extra):
        return subprocess.run(
            [sys.executable, str(script)],
            env={
                **os.environ,
                "PATH": f"{bindir}:{os.environ['PATH']}",
                "FAKE_DIR": str(fake),
                "GAUGE_PRIORITY": "",
                "GAUGE_HOME": str(home),
                "GAUGE_SRV": str(srv),
                "GAUGE_TMP": str(tmp),
                **extra,
            },
            capture_output=True,
            text=True,
            check=False,
        )

    return run


def values(text: str, family: str) -> dict[str, int]:
    out = {}
    for line in text.splitlines():
        if line.startswith(family + "{"):
            label = line.split('"')[1]
            out[label] = int(line.rsplit(" ", 1)[1])
    return out


def test_the_gauge_reports_docker_homes_srv_and_tmp(box):
    proc = box()
    assert proc.returncode == 0, proc.stderr
    owners = values(proc.stdout, "disk_owner_bytes")
    assert owners["docker-images"] == 55_960_000_000
    assert owners["docker-volumes"] == 17_810_000_000
    assert owners["docker-build-cache"] == 37_380_000_000
    assert set(owners) == {
        "docker-build-cache",
        "docker-images",
        "docker-volumes",
        "home:alice",
        "home:bob",
        "srv",
        "tmp",
    }
    # Disk blocks, not apparent size: at least the data, within a few blocks of it.
    assert 2_097_152 <= owners["home:alice"] < 2_097_152 + 65_536
    assert 1_572_864 <= owners["srv"] < 1_572_864 + 131_072
    assert 262_144 <= owners["tmp"] < 262_144 + 65_536
    groups = values(proc.stdout, "disk_group_bytes")
    assert groups["wger"] == 1_500_000_000
    assert 1_048_576 <= groups["openclaw"] < 1_048_576 + 65_536
    assert set(groups) == {p["disk_group"] for p in gauge.deployed_projects.load()}


def test_a_docker_failure_writes_no_series(box):
    proc = box(FAKE_DOCKER_FAIL="1")
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert "daemon down" in proc.stderr


def test_the_installed_copy_runs_from_one_folder(box, tmp_path):
    # install-host-gauges.sh puts the reader and the project list side by side
    # for root; the checkout's ../lib layout is not there.
    flat = tmp_path / "flat"
    flat.mkdir()
    for src in (
        SCRIPT,
        REPO / "scripts/lib/deployed_projects.py",
        REPO / "scripts/lib/deployed-projects.json",
    ):
        (flat / src.name).write_bytes(src.read_bytes())
    proc = box(script=flat / "disk-by-owner.py")
    assert proc.returncode == 0, proc.stderr
    assert values(proc.stdout, "disk_group_bytes")["wger"] == 1_500_000_000
