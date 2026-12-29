"""scripts/crew-limits: which containers the limiter holds down, and its installer.

Intent (the crew-limits task): every container no deployed project owns runs
below the services - CPU weight 20, at most 4 processors, 3 GiB of memory and
1 GiB of swap, keeping any lower limit the container already sets - and the
service installs, reports with --check and uninstalls without touching the
daemon.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DIR = REPO / "scripts/crew-limits"
INSTALLER = DIR / "install-crew-limits.sh"
LIST = REPO / "scripts/lib/deployed-projects.json"

_SPEC = importlib.util.spec_from_file_location("crew_limits", DIR / "crew_limits.py")
crew = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(crew)

GIB = 1024**3
PROJECTS = crew.load_projects(LIST)


def container(*, labels=None, name="c", **host) -> dict:
    """A `docker inspect` object as dockerd reports an unlimited container."""
    base = {
        "CpuShares": 0,
        "NanoCpus": 0,
        "CpuQuota": 0,
        "CpuPeriod": 0,
        "Memory": 0,
        "MemorySwap": 0,
    }
    return {
        "Name": f"/{name}",
        "Config": {"Labels": labels or {}},
        "HostConfig": {**base, **host},
    }


# ── which containers are crew ────────────────────────────────────────────────


def test_a_deployed_project_service_is_not_crew():
    labels = {
        "com.docker.compose.project": "finance-sentry",
        "com.docker.compose.oneoff": "False",
    }
    assert not crew.is_crew(container(labels=labels), PROJECTS)


def test_a_one_off_run_of_a_deployed_project_is_crew():
    labels = {
        "com.docker.compose.project": "openclaw",
        "com.docker.compose.oneoff": "True",
    }
    assert crew.is_crew(container(labels=labels), PROJECTS)


def test_a_docker_run_of_a_compose_built_image_is_crew():
    # Intent (crew limits draw the paging alerts' declared-service line): a
    # scratch gateway is a `docker run` of lifekit-openclaw:local, which carries
    # the image's compose labels, as read on lifekit-vps, and no oneoff label.
    labels = {
        "com.docker.compose.project": "openclaw",
        "com.docker.compose.service": "openclaw-gateway",
        "com.docker.compose.version": "5.5.1",
    }
    assert crew.is_crew(container(labels=labels), PROJECTS)


def test_an_unlabelled_container_and_an_unlisted_project_are_crew():
    assert crew.is_crew(container(), PROJECTS)
    assert crew.is_crew(
        container(labels={"com.docker.compose.project": "fis44-proof"}), PROJECTS
    )


# ── what a crew container is brought to ──────────────────────────────────────


def test_an_unlimited_container_gets_every_limit():
    assert crew.plan(container()) == [
        ["--cpu-shares", "126"],
        ["--cpus", "4"],
        ["--memory", str(3 * GIB), "--memory-swap", str(4 * GIB)],
    ]


def test_a_lower_limit_is_kept_and_a_higher_one_is_cut():
    info = container(
        CpuShares=50, NanoCpus=2 * 10**9, Memory=512 * 1024**2, MemorySwap=1024**3
    )
    assert crew.plan(info) == []
    info = container(
        CpuShares=1024, NanoCpus=16 * 10**9, Memory=8 * GIB, MemorySwap=16 * GIB
    )
    assert crew.plan(info) == [
        ["--cpu-shares", "126"],
        ["--cpus", "4"],
        ["--memory", str(3 * GIB), "--memory-swap", str(4 * GIB)],
    ]


def test_a_container_with_no_swap_gets_no_swap():
    info = container(
        Memory=512 * 1024**2,
        MemorySwap=512 * 1024**2,
        CpuShares=100,
        NanoCpus=4 * 10**9,
    )
    assert crew.plan(info) == []


def test_unlimited_swap_under_a_memory_limit_is_cut_to_one_gib():
    info = container(Memory=2 * GIB, MemorySwap=-1, CpuShares=100, NanoCpus=4 * 10**9)
    assert crew.plan(info) == [
        ["--memory", str(2 * GIB), "--memory-swap", str(3 * GIB)]
    ]


@pytest.mark.parametrize(
    ("host", "cut"),
    [
        # both set, over 4 periods
        ({"CpuQuota": 800_000, "CpuPeriod": 100_000}, ["--cpu-quota", "400000"]),
        # `docker run --cpu-quota 800000`: the period reads 0, the kernel's 100 ms applies
        ({"CpuQuota": 800_000}, ["--cpu-quota", "400000"]),
        # `docker run --cpu-period 50000`: no quota yet, so none is as good as 4 periods
        ({"CpuPeriod": 50_000}, ["--cpu-quota", "200000"]),
        ({"CpuQuota": 200_000, "CpuPeriod": 100_000}, None),
        ({"CpuQuota": 200_000}, None),
    ],
)
def test_a_cpu_quota_or_period_container_is_cut_by_quota_never_with_cpus(host, cut):
    calls = crew.plan(container(CpuShares=100, Memory=GIB, MemorySwap=2 * GIB, **host))
    assert calls == ([cut] if cut else [])


def test_a_refused_processor_cap_does_not_drop_the_weight():
    # the weight is its own call, so dockerd refusing --cpus cannot take it along
    calls = crew.plan(container(CpuQuota=800_000))
    assert ["--cpu-shares", "126"] in calls
    assert all("--cpus" not in call for call in calls)


def test_a_running_container_over_the_memory_cap_keeps_its_memory_limit():
    # Writing a limit below usage makes the kernel kill the container.
    calls = crew.plan(container(), usage=4 * GIB)
    assert calls and all("--memory" not in call for call in calls)


# ── the deployed-project list ────────────────────────────────────────────────


def test_the_list_is_read_through_the_budget_part_reader():
    assert {"compose", "openclaw", "finance-sentry", "learn-mcp"} <= PROJECTS


def test_a_compose_project_the_list_lacks_is_deployed_and_never_crew(tmp_path):
    """Intent (crew-limits): a project deployed on its own, such as memory-mcp
    was before the list named it, is never limited as crew because the list lags."""
    lib = tmp_path / "scripts" / "lib"
    lib.mkdir(parents=True)
    (lib / "deployed_projects.py").write_text(
        (REPO / "scripts/lib/deployed_projects.py").read_text()
    )
    (lib / "deployed-projects.json").write_text(
        json.dumps({"projects": [{"project": "compose"}]})
    )
    compose = tmp_path / "compose" / "memory-mcp"
    compose.mkdir(parents=True)
    (compose / "docker-compose.yml").write_text("name: memory-mcp\nservices: {}\n")
    projects = crew.load_projects(lib / "deployed-projects.json")
    assert projects == {"compose", "memory-mcp"}
    labels = {
        "com.docker.compose.project": "memory-mcp",
        "com.docker.compose.oneoff": "False",
    }
    assert not crew.is_crew(container(labels=labels), projects)


def test_an_empty_list_is_refused(tmp_path):
    empty = tmp_path / "deployed-projects.json"
    empty.write_text('{"projects": []}')
    (tmp_path / "deployed_projects.py").write_text(
        (REPO / "scripts/lib/deployed_projects.py").read_text()
    )
    with pytest.raises(ValueError, match="no deployed projects"):
        crew.load_projects(empty)


# ── against a fake docker ────────────────────────────────────────────────────


@pytest.fixture
def fake_docker(tmp_path):
    """A docker on PATH that serves `inspect` from files and logs every `update`."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    state = tmp_path / "containers"
    state.mkdir()
    log = tmp_path / "calls.log"
    (bin_dir / "docker").write_text(
        "#!/bin/sh\n"
        f'case "$1" in\n'
        f'  inspect) [ -f "{state}/$2.json" ] && cat "{state}/$2.json" || exit 1 ;;\n'
        f'  update) echo "$@" >> "{log}"; [ -z "$DOCKER_REFUSE" ] || {{ echo refused >&2; exit 1; }} ;;\n'
        f'  ps) if [ -n "$LIST_ONLY" ]; then echo "$LIST_ONLY"; else ls "{state}" | sed s/.json//; fi ;;\n'
        f'  events) cat "{state}/.events" 2>/dev/null ;;\n'
        f'  stats) echo "100MiB / 15.6GiB" ;;\n'
        "esac\n"
    )
    (bin_dir / "docker").chmod(0o755)

    class Fake:
        path = f"{bin_dir}:{os.environ['PATH']}"

        @staticmethod
        def add(name, info):
            (state / f"{name}.json").write_text(json.dumps([info]))

        @staticmethod
        def start_event(name):
            with (state / ".events").open("a") as events:
                events.write(f"{name}\n")

        @staticmethod
        def updates():
            return log.read_text().splitlines() if log.exists() else []

    return Fake


def run_limiter(fake, *args, **env):
    return subprocess.run(
        ["python3", str(DIR / "crew_limits.py"), *args, "--list", str(LIST)],
        env={**os.environ, "PATH": fake.path, **env},
        capture_output=True,
        text=True,
        check=False,
    )


def test_sweep_limits_crew_and_leaves_a_service_alone(fake_docker):
    fake_docker.add("crew", container())
    fake_docker.add(
        "svc",
        container(
            labels={
                "com.docker.compose.project": "wger",
                "com.docker.compose.oneoff": "False",
            }
        ),
    )
    result = run_limiter(fake_docker, "sweep")
    assert result.returncode == 0, result.stderr
    assert fake_docker.updates() == [
        "update --cpu-shares 126 crew",
        "update --cpus 4 crew",
        f"update --memory {3 * GIB} --memory-swap {4 * GIB} crew",
    ]


def test_a_container_that_starts_during_the_sweep_is_limited(fake_docker):
    # `ps` lists only the container the sweep sees; "late" started after the
    # events subscription, so only the event stream names it.
    fake_docker.add("early", container(name="early"))
    fake_docker.start_event("early")
    fake_docker.add("late", container(name="late"))
    fake_docker.start_event("late")
    result = run_limiter(fake_docker, "watch", LIST_ONLY="early")
    assert result.returncode == 1  # the stream ended, which systemd restarts
    limited = {u.rsplit(" ", 1)[1] for u in fake_docker.updates()}
    assert limited == {"early", "late"}


def test_watch_subscribes_to_events_before_it_reads_any_container(monkeypatch):
    """A container that starts during the sweep is named by the stream only if
    the subscription is already open when the sweep begins."""
    calls = []

    class Stream:
        stdout = iter(())

        def wait(self):
            return 0

        def terminate(self):
            calls.append("terminate")

    def popen(argv, **_):
        calls.append(argv[1])
        return Stream()

    def docker(*args):
        calls.append(args[0])
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(crew.subprocess, "Popen", popen)
    monkeypatch.setattr(crew, "docker", docker)
    crew.watch(LIST)
    assert calls == ["events", "ps", "terminate"]


def test_a_container_already_within_the_limits_gets_no_update_from_sweep_or_stream(
    fake_docker,
):
    fake_docker.add(
        "early",
        container(
            name="early",
            CpuShares=126,
            NanoCpus=4 * 10**9,
            Memory=3 * GIB,
            MemorySwap=4 * GIB,
        ),
    )
    fake_docker.start_event("early")
    run_limiter(fake_docker, "watch")
    assert fake_docker.updates() == []


def test_a_refused_update_fails_the_sweep_and_still_tries_every_other_limit(
    fake_docker,
):
    fake_docker.add("crew", container())
    result = run_limiter(fake_docker, "sweep", DOCKER_REFUSE="1")
    assert result.returncode == 1
    assert "refused" in result.stdout
    assert len(fake_docker.updates()) == 3


def test_an_unreadable_list_limits_nothing(fake_docker, tmp_path):
    fake_docker.add("crew", container())
    result = subprocess.run(
        [
            "python3",
            str(DIR / "crew_limits.py"),
            "sweep",
            "--list",
            str(tmp_path / "missing.json"),
        ],
        env={**os.environ, "PATH": fake_docker.path},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert fake_docker.updates() == []
    assert "not limiting" in result.stdout


def test_audit_lists_a_crew_container_over_the_limits(fake_docker):
    fake_docker.add(
        "limited",
        container(
            name="limited",
            CpuShares=126,
            NanoCpus=4 * 10**9,
            Memory=3 * GIB,
            MemorySwap=4 * GIB,
        ),
    )
    assert run_limiter(fake_docker, "audit").returncode == 0
    fake_docker.add("loose", container(name="loose"))
    result = run_limiter(fake_docker, "audit")
    assert result.returncode == 1
    assert "loose: not within the crew limits" in result.stdout
    assert "limited:" not in result.stdout


# ── the installer, against temp paths and a stub systemctl ───────────────────


@pytest.fixture
def host(tmp_path, fake_docker):
    bin_dir = Path(fake_docker.path.split(":")[0])
    state = tmp_path / "state"
    state.mkdir()
    (bin_dir / "systemctl").write_text(
        "#!/bin/sh\n"
        f'echo "systemctl $*" >> "{tmp_path}/systemctl.log"\n'
        f'case "$1" in\n'
        f'  is-enabled) cat "{state}/enabled" 2>/dev/null || echo disabled ;;\n'
        f'  is-active) cat "{state}/active" 2>/dev/null || echo inactive ;;\n'
        f'  enable) echo enabled > "{state}/enabled" ;;\n'
        f'  start|restart) echo active > "{state}/active" ;;\n'
        f'  disable) rm -f "{state}/enabled" "{state}/active" ;;\n'
        "esac\n"
    )
    (bin_dir / "systemctl").chmod(0o755)
    env = {
        **os.environ,
        "PATH": fake_docker.path,
        "CREW_LIMITS_UNIT_DIR": str(tmp_path / "units"),
        "CREW_LIMITS_BIN": str(tmp_path / "lib" / "crew_limits.py"),
        "LIFEKIT_INSTALLED_DIR": str(tmp_path / "installed"),
    }

    def run(*args):
        return subprocess.run(
            ["bash", str(INSTALLER), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    run.tmp = tmp_path
    run.stamp = tmp_path / "installed" / "crew-limits"
    run.units = tmp_path / "units"
    run.bin = tmp_path / "lib" / "crew_limits.py"
    run.calls = lambda: (tmp_path / "systemctl.log").read_text().splitlines()
    return run


def test_install_writes_the_copy_and_a_unit_that_reads_the_checkout_list(host):
    result = host()
    assert result.returncode == 0, result.stderr
    assert host.bin.read_bytes() == (DIR / "crew_limits.py").read_bytes()
    assert os.access(host.bin, os.X_OK)
    unit = (host.units / "lifekit-crew-limits.service").read_text()
    assert f"ExecStart=/usr/bin/python3 -B {host.bin} watch --list {LIST}" in unit
    assert "Restart=always" in unit
    assert "systemctl restart lifekit-crew-limits.service" in host.calls()


def test_install_stamps_the_component_and_check_and_uninstall_do_not(host):
    host("--check")
    assert not host.stamp.exists()
    assert host().returncode == 0
    assert '"commit"' in host.stamp.read_text()
    host("--check")
    host("--uninstall")
    assert not host.stamp.exists()


def test_a_second_install_changes_nothing_and_restarts_nothing(host):
    host()
    before = len(host.calls())
    again = host()
    assert again.returncode == 0
    assert host.calls()[before:] == [
        "systemctl enable lifekit-crew-limits.service",
        "systemctl start lifekit-crew-limits.service",
    ]


def test_check_passes_after_install_and_names_what_drifted(host):
    host()
    assert host("--check").returncode == 0
    host.bin.write_text("# edited by hand\n")
    result = host("--check")
    assert result.returncode == 1
    assert "does not match the repository content" in result.stdout


def test_check_fails_when_a_running_crew_container_is_unlimited(host, fake_docker):
    host()
    fake_docker.add("loose", container(name="loose"))
    result = host("--check")
    assert result.returncode == 1
    assert "loose: not within the crew limits" in result.stdout


def test_check_fails_before_install_and_when_the_service_is_stopped(host):
    result = host("--check")
    assert result.returncode == 1
    assert "absent" in result.stdout
    host()
    (host.tmp / "state" / "active").write_text("failed")
    assert host("--check").returncode == 1


def test_report_prints_one_red_line_when_unconverged_and_still_exits_zero(host):
    result = host("--report")
    assert result.returncode == 0
    assert "crew container limits (host fact, report-only)" in result.stdout
    assert "✗ crew container limits: the box has not converged" in result.stderr
    host()
    converged = host("--report")
    assert converged.returncode == 0
    assert "has not converged" not in converged.stderr


def test_uninstall_removes_the_unit_and_the_copy_and_twice_is_fine(host):
    host()
    assert host("--uninstall").returncode == 0
    assert not (host.units / "lifekit-crew-limits.service").exists()
    assert not host.bin.exists()
    assert host("--uninstall").returncode == 0
    assert host("--check").returncode == 1
