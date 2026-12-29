#!/usr/bin/env python3
"""Hold every container no deployed project owns below the services.

On lifekit-vps the crew's builds, tests, rehearsals, testcontainers and
one-off compose runs share the box with the services and, by default, run at
the same CPU weight (100) with no memory limit. This daemon limits each such
container the moment it starts: CPU weight 20 (the gateway has 532, other
services 100), at most 4 processors, 3 GiB of memory and 1 GiB of swap, keeping
any lower limit the container already sets.

A container is a service, and left alone, when it carries a compose project
label that is deployed - named in scripts/lib/deployed-projects.json or by
`name:` in a compose/*/docker-compose.yml of the checkout (a project deployed
before the list names it, as memory-mcp was, is deployed that way) - and
compose created it as that project's service (`com.docker.compose.oneoff=False`).
Everything else is crew: a `docker compose run` one-off (oneoff True), and a
`docker run` of an image compose built, which inherits the image's project and
service labels but has no oneoff label. The paging container alerts and the
memory budget rules draw the same line.

Modes:
  watch    sweep the running containers, then `docker update` each container
           that starts; exits non-zero when the events stream ends, so systemd restarts it
  sweep    apply the limits to the running containers once
  audit    read-only: list the running crew containers that exceed a limit;
           exit 1 when there is one

The project list is read on every decision, so a project added to it is
protected without restarting the service. A list that cannot be read or is
empty limits nothing: reading it wrong would put the services at 20 CPU weight.
"""

from __future__ import annotations

import argparse
import json
import re
import signal
import subprocess
import sys
from pathlib import Path

GIB = 1024**3
# cgroup v2 weight 20, measured on runc 1.3 / Docker 29.8 (docker run --cpu-shares
# 126 reads cpu.weight 20); the conversion from shares is runc's, so
# scripts/crew-limits/prove.sh asserts the weight itself, not this number.
CPU_SHARES = 126
NANO_CPUS = 4 * 10**9
MEMORY = 3 * GIB
DEFAULT_CPU_PERIOD = 100_000  # the kernel's CFS period in microseconds
SWAP = 1 * GIB

PROJECT_LABEL = "com.docker.compose.project"
ONEOFF_LABEL = "com.docker.compose.oneoff"
DEFAULT_LIST = Path(__file__).resolve().parents[1] / "lib" / "deployed-projects.json"


def _compose_names(compose_dir: Path) -> set[str]:
    names: set[str] = set()
    for file in compose_dir.glob("*/docker-compose.yml"):
        m = re.search(r"^name:\s*(\S+)", file.read_text(), re.MULTILINE)
        if m:
            names.add(m.group(1).strip("\"'"))
    return names


def load_projects(path: Path) -> set[str]:
    """The compose projects deployed on the box.

    The budget part's list, through its one reader, plus the `name:` of every
    compose file in the checkout beside it: a project deployed before the list
    names it (memory-mcp was one) is in a compose file and not in the list, and
    must never be limited as crew because the list lags it.
    """
    sys.path.insert(0, str(path.parent))
    try:
        import deployed_projects
    finally:
        sys.path.pop(0)
    # project_names() reads the checkout's list when handed an empty one, so take the names here.
    names = {p["project"] for p in deployed_projects.load(path)}
    if not names:
        raise ValueError(f"{path}: no deployed projects listed")
    return names | _compose_names(path.parents[2] / "compose")


def is_crew(info: dict, projects: set[str]) -> bool:
    """Crew unless compose created it as a service of a deployed project.

    Compose stamps its project and service labels on every image it builds, so
    a `docker run` of such an image (a scratch gateway) carries a deployed
    project's label too. Only compose's own oneoff label, "False" on a
    service's container and absent on a `docker run`, tells the two apart.
    """
    labels = (info.get("Config") or {}).get("Labels") or {}
    return not (
        labels.get(PROJECT_LABEL) in projects and labels.get(ONEOFF_LABEL) == "False"
    )


def plan(info: dict, *, usage: int | None = None) -> list[list[str]]:
    """The `docker update` calls that bring a crew container to the limits.

    Three calls at most, each its own so one refused change leaves the others
    in place: the CPU weight, the processor cap and the memory with its swap.
    `usage` is the container's memory in bytes when it is already running:
    lowering a limit below it makes the kernel kill the container, so the
    memory call is left out then.
    """
    host = info.get("HostConfig") or {}
    calls: list[list[str]] = []
    shares = host.get("CpuShares") or 0
    if not 0 < shares <= CPU_SHARES:
        calls.append(["--cpu-shares", str(CPU_SHARES)])

    quota, period = host.get("CpuQuota") or 0, host.get("CpuPeriod") or 0
    nano = host.get("NanoCpus") or 0
    if quota > 0 or period > 0:
        # --cpus conflicts with a quota or period the container already set.
        # A quota set alone reads period 0, and the kernel's 100 ms applies; a
        # period set alone keeps its own period and has no quota yet.
        period = period or DEFAULT_CPU_PERIOD
        if not 0 < quota <= 4 * period:
            calls.append(["--cpu-quota", str(4 * period)])
    elif not 0 < nano <= NANO_CPUS:
        calls.append(["--cpus", "4"])

    mem = host.get("Memory") or 0
    swap_total = host.get("MemorySwap") or 0
    want_mem = mem if 0 < mem <= MEMORY else MEMORY
    # Swap is the room above memory. Docker reads a swap limit it was never
    # given as twice the memory limit; -1, or no memory limit, means all the swap.
    if mem > 0 and swap_total > 0:
        extra = swap_total - mem
    elif mem > 0 and swap_total == 0:
        extra = mem
    else:
        extra = SWAP
    want_swap = want_mem + min(SWAP, extra)
    if (want_mem, want_swap) != (mem, swap_total) and (
        usage is None or usage < want_mem
    ):
        calls.append(["--memory", str(want_mem), "--memory-swap", str(want_swap)])
    return calls


def docker(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, check=False
    )


def inspect(container: str) -> dict | None:
    out = docker("inspect", container)
    if out.returncode != 0:
        return None  # removed between the event and the read
    return json.loads(out.stdout)[0]


_UNITS = {
    "b": 1,
    "kib": 1024,
    "mib": 1024**2,
    "gib": 1024**3,
    "kb": 1000,
    "mb": 1000**2,
    "gb": 1000**3,
}


def usage_bytes(container: str) -> int | None:
    out = docker("stats", "--no-stream", "--format", "{{.MemUsage}}", container)
    m = re.match(r"\s*([\d.]+)\s*([A-Za-z]+)\s*/", out.stdout)
    if out.returncode != 0 or not m or m.group(2).lower() not in _UNITS:
        return None
    return int(float(m.group(1)) * _UNITS[m.group(2).lower()])


def apply(container: str, list_path: Path, *, running: bool) -> bool:
    """Limit one container when it is crew. False when an update was refused."""
    try:
        projects = load_projects(list_path)
    except Exception as err:  # noqa: BLE001 - any unreadable list must stop the limiting
        print(f"crew-limits: not limiting {container}: {err}", flush=True)
        return False
    info = inspect(container)
    if info is None or not is_crew(info, projects):
        return True
    usage = usage_bytes(container) if running else None
    if running and usage is None:
        usage = MEMORY  # unknown: leave the memory limit as it is
    ok = True
    name = info["Name"].lstrip("/")
    for args in plan(info, usage=usage):
        res = docker("update", *args, container)
        ok &= res.returncode == 0
        shown = " ".join(args)
        verdict = (
            "limited" if res.returncode == 0 else f"refused ({res.stderr.strip()})"
        )
        print(f"crew-limits: {name}: docker update {shown}: {verdict}", flush=True)
    return ok


def running_containers() -> list[str]:
    return docker("ps", "--quiet", "--no-trunc").stdout.split()


def sweep(list_path: Path) -> bool:
    ok = True
    for container in running_containers():
        ok &= apply(container, list_path, running=True)
    return ok


def audit(list_path: Path) -> int:
    projects = load_projects(list_path)
    over = 0
    for container in running_containers():
        info = inspect(container)
        if info is None or not is_crew(info, projects):
            continue
        calls = plan(info)
        if calls:
            over += 1
            print(
                f"  {info['Name'].lstrip('/')}: not within the crew limits ({' '.join(a for call in calls for a in call)})"
            )
    return 1 if over else 0


def watch(list_path: Path) -> int:
    # Subscribe before the sweep: the sweep reads each container's memory and
    # takes a second or more per container, and a container that starts
    # meanwhile would otherwise be missed for its whole life. Events wait in
    # the pipe; a container seen by both needs no second update.
    events = subprocess.Popen(
        [
            "docker",
            "events",
            "--filter",
            "type=container",
            "--filter",
            "event=start",
            "--format",
            "{{.Actor.ID}}",
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert events.stdout is not None
    try:
        sweep(list_path)
        for line in events.stdout:
            if line.strip():
                apply(line.strip(), list_path, running=False)
        return (
            events.wait() or 1
        )  # the stream ending is a failure for systemd to restart
    finally:
        events.terminate()  # the child holds the caller's pipes open if it outlives us


def main(argv: list[str] | None = None) -> int:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mode", choices=["watch", "sweep", "audit"])
    parser.add_argument(
        "--list", type=Path, default=DEFAULT_LIST, help="the deployed-project list"
    )
    args = parser.parse_args(argv)
    if args.mode == "sweep":
        return 0 if sweep(args.list) else 1
    if args.mode == "audit":
        try:
            return audit(args.list)
        except Exception as err:  # noqa: BLE001
            print(f"crew-limits: cannot audit: {err}", file=sys.stderr)
            return 2
    return watch(args.list)


if __name__ == "__main__":
    sys.exit(main())
