#!/usr/bin/env python3
"""Disk use by owner, as a node-exporter textfile (host_gauge section `disk-owner`).

Prints two series families on stdout:

  disk_owner_bytes{owner}   where the disk went: docker-build-cache,
                            docker-images, docker-volumes, home:<account> for
                            each /home folder, srv (everything under /srv), tmp
  disk_group_bytes{group}   what each disk group of docs/resource-budget.md
                            holds: the named volumes its containers mount plus
                            the /srv folders scripts/lib/deployed-projects.json
                            gives it. The alert reads this against the group's
                            budget.

Volumes belong to the compose project of the containers that mount them, not to
the volume's own compose label: platform's volumes were created by an older
project and still carry its label. A volume no container mounts counts only
under docker-volumes.

Everything runs at idle I/O priority (`ionice -c3 nice -n19`; GAUGE_PRIORITY
overrides the prefix) because `du` over the home folders and `docker system df -v`
read most of the disk. Sizes use disk blocks (`du -B1`), not apparent size.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

# In the checkout the reader is ../lib; the root-owned install copies the script
# and the reader side by side (install-host-gauges.sh), so root never runs code
# from the checkout.
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "lib")]
import deployed_projects  # noqa: E402

PRIORITY = shlex.split(os.environ.get("GAUGE_PRIORITY", "ionice -c3 nice -n19"))
SRV = Path(os.environ.get("GAUGE_SRV", "/srv"))
HOME = Path(os.environ.get("GAUGE_HOME", "/home"))
TMP = Path(os.environ.get("GAUGE_TMP", "/tmp"))  # noqa: S108
# A home-folder `du` at idle priority took 17 minutes on the 2026-12-24 box while
# the crew worked; the unit's own limit (3h) covers three of these.
DU_TIMEOUT = int(os.environ.get("GAUGE_DU_TIMEOUT", "3000"))

# docker's own units are decimal (go-units HumanSize); the IEC spellings are
# accepted too so a CLI change does not turn a size into 0.
UNITS = {
    "b": 1, "kb": 1000, "mb": 1000**2, "gb": 1000**3, "tb": 1000**4,
    "kib": 1024, "mib": 1024**2, "gib": 1024**3, "tib": 1024**4,
}  # fmt: skip


def parse_size(text: str) -> int:
    """Docker's `438MB` / `8.29kB` / `0B` -> bytes. Raises on anything else."""
    m = re.fullmatch(r"\s*([\d.]+)\s*([A-Za-z]+)\s*", text)
    if not m or m[2].lower() not in UNITS:
        raise ValueError(f"not a docker size: {text!r}")
    return round(float(m[1]) * UNITS[m[2].lower()])


def run(cmd: list[str], timeout: int = DU_TIMEOUT) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            [*PRIORITY, *cmd],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        # No partial reading: a cut-short total would read as a drop in use.
        raise SystemExit(f"disk-by-owner: {cmd[0]} ran past {timeout}s") from None


def docker_summary(text: str) -> dict[str, int]:
    """`docker system df --format json` (one object per line) -> type -> bytes."""
    out = {}
    for line in text.splitlines():
        if line.strip():
            row = json.loads(line)
            out[row["Type"]] = parse_size(row["Size"])
    return out


def volume_sizes(text: str) -> dict[str, int]:
    """`docker system df -v --format json` -> volume name -> bytes."""
    return {v["Name"]: parse_size(v["Size"]) for v in json.loads(text)["Volumes"]}


def volume_projects(inspected: list[dict]) -> dict[str, set[str]]:
    """`docker inspect` of every container -> volume name -> compose projects."""
    out: dict[str, set[str]] = {}
    for c in inspected:
        project = (c.get("Config", {}).get("Labels") or {}).get(
            "com.docker.compose.project", ""
        )
        for mount in c.get("Mounts") or []:
            if mount.get("Type") == "volume" and mount.get("Name"):
                out.setdefault(mount["Name"], set()).add(project)
    return out


def du_lines(text: str) -> dict[str, int]:
    """`du -sB1` output -> path -> bytes."""
    out = {}
    for line in text.splitlines():
        size, _, path = line.partition("\t")
        if size.isdigit() and path:
            out[path] = int(size)
    return out


def group_bytes(
    projects: list[dict],
    volumes: dict[str, int],
    mounted_by: dict[str, set[str]],
    srv: dict[str, int],
) -> dict[str, int]:
    """Disk group -> bytes. A volume shared by two groups counts for the first
    in file order, so no byte is billed twice."""
    group_of = {p["project"]: p["disk_group"] for p in projects}
    order = [p["project"] for p in projects]
    totals = dict.fromkeys(group_of.values(), 0)
    for name, size in volumes.items():
        owners = [p for p in order if p in mounted_by.get(name, ())]
        if owners:
            totals[group_of[owners[0]]] += size
    for p in projects:
        for d in p.get("srv_dirs", []):
            totals[p["disk_group"]] += srv.get(str(SRV / d), 0)
    return totals


def render(owners: dict[str, int], groups: dict[str, int]) -> str:
    lines = [
        "# HELP disk_owner_bytes Disk bytes held by an owner (docker build cache, images, volumes, a home folder, /srv, /tmp).",
        "# TYPE disk_owner_bytes gauge",
    ]
    lines += [f'disk_owner_bytes{{owner="{o}"}} {b}' for o, b in owners.items()]
    lines += [
        "# HELP disk_group_bytes Disk bytes held by a disk group of docs/resource-budget.md.",
        "# TYPE disk_group_bytes gauge",
    ]
    lines += [f'disk_group_bytes{{group="{g}"}} {b}' for g, b in groups.items()]
    return "\n".join(lines) + "\n"


def must(proc: subprocess.CompletedProcess, what: str) -> str:
    if proc.returncode != 0:
        raise SystemExit(f"disk-by-owner: {what} failed: {proc.stderr.strip()[:300]}")
    return proc.stdout


def main() -> None:
    # du exits 1 for a folder it could not fully read but still prints its
    # total, so its output is used whatever the status; docker's is not.
    summary = docker_summary(
        must(run(["docker", "system", "df", "--format", "json"]), "docker system df")
    )
    volumes = volume_sizes(
        must(
            run(["docker", "system", "df", "-v", "--format", "json"]),
            "docker system df -v",
        )
    )
    ids = must(run(["docker", "ps", "-aq"]), "docker ps").split()
    inspected = (
        json.loads(must(run(["docker", "inspect", *ids]), "docker inspect"))
        if ids
        else []
    )
    srv_dirs = sorted(p for p in SRV.iterdir() if p.is_dir()) if SRV.is_dir() else []
    homes = sorted(p for p in HOME.iterdir() if p.is_dir()) if HOME.is_dir() else []
    srv = (
        du_lines(run(["du", "-sB1", "-x", *map(str, srv_dirs)]).stdout)
        if srv_dirs
        else {}
    )
    home = du_lines(run(["du", "-sB1", "-x", *map(str, homes)]).stdout) if homes else {}
    tmp = du_lines(run(["du", "-sB1", "-x", str(TMP)]).stdout)

    owners = {
        "docker-build-cache": summary.get("Build Cache", 0),
        "docker-images": summary.get("Images", 0),
        "docker-volumes": summary.get("Local Volumes", 0),
        **{f"home:{Path(p).name}": b for p, b in sorted(home.items())},
        "srv": sum(srv.values()),
        "tmp": tmp.get(str(TMP), 0),
    }
    groups = group_bytes(
        deployed_projects.load(), volumes, volume_projects(inspected), srv
    )
    sys.stdout.write(render(owners, groups))


if __name__ == "__main__":
    main()
