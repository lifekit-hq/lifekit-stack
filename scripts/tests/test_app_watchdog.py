"""The Infinitary keepalive, scripts/app-watchdog (docs/runbook.md "Infinitary keepalive").

Intent: the owner's ask that Infinitary's first mate on the box stay alive ("I need
infinitary firstmate on the vps to be alive"), after the hypervisor powered the box off
with the app's boot link off and the app stayed down until a person started it from
another computer. Each test names the decision it owns.

The watchdog runs as the timer and kit-relay run it, against stand-ins:
- systemctl answers `show` with readings systemd 257 gave on the reference box for a
  unit in each state (UNIT_* below), and enable, start and restart change the state
  as systemd does;
- infinitary answers `status --json` with the app's own reading (RUNNING, taken from
  the box), the stopped shape docs/run.md "Reading status" gives, or its exit 1;
- the door file is written by the real collector (lifekit-gauges.sh --only app-door),
  and the watchdog's own read of the door is test_app_door_gauge.py's launcher.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest
from test_app_door_gauge import COLLECTOR, FILE, SINCE
from test_app_door_gauge import FAKE_AXI as DOOR_AXI
from test_kit_relay import write_exec

REPO = Path(__file__).resolve().parents[2]
WATCHDOG = REPO / "scripts/app-watchdog/app_watchdog.py"
INSTALLER = REPO / "scripts/app-watchdog/install-app-watchdog.sh"
UNIT = "com.getinfinitary.infinitary.run.service"

# `systemctl --user show --timestamp=unix -p ...` on the reference box (systemd 257),
# in its own order; ActiveEnterTimestamp is set per test.
SHOW_ORDER = (
    "ExecMainCode ExecMainStatus LoadState ActiveState SubState UnitFileState"
    " ActiveEnterTimestamp"
).split()
UNIT_RUNNING = dict(
    ExecMainCode="0",
    ExecMainStatus="0",
    LoadState="loaded",
    ActiveState="active",
    SubState="running",
    UnitFileState="enabled",
)
UNIT_STOPPED = dict(ExecMainCode="0", ExecMainStatus="0", LoadState="loaded",
                    ActiveState="inactive", SubState="dead", UnitFileState="disabled",
                    ActiveEnterTimestamp="")  # fmt: skip
UNIT_EXITED_78 = dict(
    ExecMainCode="1",
    ExecMainStatus="78",
    LoadState="loaded",
    ActiveState="failed",
    SubState="failed",
    UnitFileState="enabled",
)
UNIT_RESTARTING = dict(ExecMainCode="1", ExecMainStatus="3", LoadState="loaded",
                       ActiveState="activating", SubState="auto-restart-queued",
                       UnitFileState="enabled")  # fmt: skip
UNIT_NOT_FOUND = dict(ExecMainCode="0", ExecMainStatus="0", LoadState="not-found",
                      ActiveState="inactive", SubState="dead", UnitFileState="",
                      ActiveEnterTimestamp="")  # fmt: skip

FAKE_SYSTEMCTL = r"""#!/usr/bin/env python3
import json, os, sys, time
here = os.environ["WATCHDOG_TEST"]
args = sys.argv[1:]
with open(f"{here}/systemctl.calls", "a") as f:
    f.write(json.dumps({"argv": args, "runtime": os.environ.get("XDG_RUNTIME_DIR")}) + "\n")
assert args[0] == "--user", args
units = json.load(open(f"{here}/units.json"))
verb, name = args[1], args[-1]
order = os.environ["SHOW_ORDER"].split()
missing = dict(zip(order, ["0", "0", "not-found", "inactive", "dead", "", ""]))
if verb == "show":
    unit = units.get(name, missing)
    print("\n".join(f"{k}={unit[k]}" for k in order))
    sys.exit(0)
if os.path.exists(f"{here}/refuse-{verb}"):
    print(f"Failed to {verb} {name}: Access denied", file=sys.stderr)
    sys.exit(1)
unit = units[name]
if verb == "enable":
    unit["UnitFileState"] = "enabled"
elif verb in ("start", "restart"):
    unit.update(ActiveState="active", SubState="running", ExecMainCode="0",
                ExecMainStatus="0", ActiveEnterTimestamp=f"@{int(time.time())}")
json.dump(units, open(f"{here}/units.json", "w"))
"""

# `infinitary status --json` on the reference box while the run unit ran (pipes elided).
RUNNING = {
    "schemaVersion": 1,
    "running": True,
    "run": {
        "progress": {"step": "connected", "since": "2026-12-29T09:31:38.052Z"},
        "pid": 317953,
        "startedAt": "2026-12-29T09:31:25.856Z",
        "agent": True,
        "recovers": True,
    },
    "lastStop": {
        "pid": 256959,
        "stoppedAt": "2026-12-26T09:45:34.818Z",
        "reason": "updated",
        "exitCode": 75,
    },
    "problems": [],
}
# docs/run.md "Reading status": no live command, the last stop kept; running is null
# while another process holds the lock, never stopped.
STOPPED = {**RUNNING, "running": False, "run": None}
HELD_ELSEWHERE = {**RUNNING, "running": None, "run": None}

FAKE_INFINITARY = r"""#!/bin/sh
cat "$WATCHDOG_TEST/status.json"
exit "$(cat "$WATCHDOG_TEST/status.exit")"
"""


class Host:
    def __init__(self, tmp: Path):
        self.dir = tmp
        self.bin = tmp / "bin"
        self.bin.mkdir()
        write_exec(self.bin / "systemctl", FAKE_SYSTEMCTL)
        self.infinitary = write_exec(tmp / "infinitary", FAKE_INFINITARY)
        self.axi = write_exec(tmp / "infinitary-axi", DOOR_AXI)
        self.door_dir = tmp / "textfile"
        self.door_dir.mkdir()
        self.app(STOPPED)
        self.door_answers("on")
        self.env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(tmp),
            "WATCHDOG_TEST": str(tmp),
            "SHOW_ORDER": " ".join(SHOW_ORDER),
            "INFINITARY": str(self.infinitary),
            "INFINITARY_AXI": str(self.axi),
            "APP_DOOR_FILE": str(self.door_dir / FILE),
            "AXI_MODE": str(tmp / "axi-mode"),
            "CALLS": str(tmp / "axi.calls"),
            "APP_DOOR_TIMEOUT": "2",
        }

    def unit(self, reading: dict, started_ago: int | None = None) -> None:
        unit = dict(reading)
        if started_ago is not None:
            unit["ActiveEnterTimestamp"] = f"@{int(time.time()) - started_ago}"
        (self.dir / "units.json").write_text(json.dumps({UNIT: unit}))

    def app(self, status: dict | None, exit_code: int = 0) -> None:
        (self.dir / "status.json").write_text(
            "" if status is None else json.dumps(status)
        )
        (self.dir / "status.exit").write_text(str(exit_code))

    def door_answers(self, mode: str) -> None:
        """What the watchdog's own read of the door gets (test_app_door_gauge's modes)."""
        (self.dir / "axi-mode").write_text(mode)

    def gauge(self, silent_for: int | None, read_ago: int = 0) -> None:
        """The collector's door file: answered, or unanswered since `silent_for` ago."""
        out = self.door_dir / FILE
        mode = "on"
        if silent_for is not None:
            # The collector keeps the first unanswered read's time from its last file.
            out.write_text(f"{SINCE} {int(time.time()) - silent_for}\n")
            mode = "closed"
        (self.dir / "gauge-mode").write_text(mode)
        proc = subprocess.run(
            ["bash", str(COLLECTOR), "--only", "app-door", str(self.door_dir)],
            env={"PATH": os.environ["PATH"], "HOME": str(self.dir),
                 "INFINITARY_AXI": str(self.axi), "AXI_MODE": str(self.dir / "gauge-mode"),
                 "CALLS": str(self.dir / "gauge.calls")},
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        assert proc.returncode == 0, proc.stderr
        if read_ago:
            t = time.time() - read_ago
            os.utime(out, (t, t))

    def run(self, verb: str, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["python3", "-I", str(WATCHDOG), verb],
            env={**self.env, **env},
            capture_output=True,
            text=True,
            check=False,
        )

    def steps(self) -> list[str]:
        path = self.dir / "systemctl.calls"
        calls = (
            [json.loads(x) for x in path.read_text().splitlines()]
            if path.exists()
            else []
        )
        return [c["argv"][1] for c in calls if c["argv"][1] != "show"]

    def door_reads(self) -> int:
        path = self.dir / "axi.calls"
        return len(path.read_text().splitlines()) if path.exists() else 0

    def state(self) -> dict:
        return json.loads((self.dir / "units.json").read_text())[UNIT]


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path)


def toon(out: str) -> dict[str, str]:
    """Top-level `key: value` lines of a TOON answer, values as printed."""
    return dict(
        ln.split(": ", 1) for ln in out.splitlines() if ": " in ln and ln[0] != " "
    )


# ─── the incident: back from a power-off with the boot link off ─────────────────


def test_a_stopped_app_with_its_boot_link_off_is_enabled_and_started(host):
    host.unit(UNIT_STOPPED)
    result = host.run("check")
    assert result.returncode == 0, result.stderr
    assert host.steps() == ["enable", "start"]
    assert host.state()["ActiveState"] == "active"
    assert host.state()["UnitFileState"] == "enabled"
    assert result.stdout == (
        f"app-watchdog: {UNIT}: the run unit was inactive;"
        " turned the boot link on, started it\n"
    )


def test_a_running_app_whose_door_answers_is_left_alone_and_quiet(host):
    host.unit(UNIT_RUNNING, started_ago=7200)
    host.gauge(silent_for=None)
    result = host.run("check")
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert host.steps() == []


def test_a_running_app_whose_boot_link_was_switched_off_gets_it_back(host):
    host.unit({**UNIT_RUNNING, "UnitFileState": "disabled"}, started_ago=7200)
    result = host.run("check")
    assert result.returncode == 0
    assert host.steps() == ["enable"]


def test_the_user_manager_is_reached_on_the_accounts_runtime_directory(host):
    host.unit(UNIT_STOPPED)
    host.run("check")
    calls = [
        json.loads(x) for x in (host.dir / "systemctl.calls").read_text().splitlines()
    ]
    assert {c["runtime"] for c in calls} == {f"/run/user/{os.getuid()}"}


# ─── what it never starts ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "status, code, why",
    [
        (
            RUNNING,
            0,
            "Infinitary runs outside its unit (pid 317953); not started beside it",
        ),
        (
            HELD_ELSEWHERE,
            0,
            "another Infinitary holds the data folder; not started beside it",
        ),
        (None, 1, "`infinitary status --json` did not answer; not started"),
    ],
    ids=["run-by-hand", "lock-held-elsewhere", "status-unreadable"],
)
def test_a_stopped_unit_is_not_started_beside_another_holder(host, status, code, why):
    host.unit(UNIT_STOPPED)
    host.app(status, code)
    result = host.run("check")
    assert result.returncode == 1
    assert host.steps() == ["enable"]
    assert result.stderr == f"app-watchdog: {UNIT}: {why}; turned the boot link on\n"


@pytest.mark.parametrize("code", ["78", "65"])
def test_an_exit_the_unit_never_restarts_is_not_started(host, code):
    host.unit({**UNIT_EXITED_78, "ExecMainStatus": code}, started_ago=60)
    result = host.run("check")
    assert result.returncode == 1
    assert host.steps() == []
    assert f"its last run exited {code}" in result.stderr


def test_a_unit_systemd_is_restarting_is_left_to_systemd(host):
    host.unit(UNIT_RESTARTING, started_ago=5)
    result = host.run("check")
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert host.steps() == []


def test_a_unit_the_app_took_away_is_left_gone(host):
    host.unit(UNIT_RUNNING, started_ago=60)
    result = host.run("check", APP_WATCHDOG_UNIT="lifekit-no-such-unit.service")
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert host.steps() == []


def test_a_start_systemd_refuses_fails_the_run(host):
    host.unit({**UNIT_STOPPED, "UnitFileState": "enabled"})
    (host.dir / "refuse-start").touch()
    result = host.run("check")
    assert result.returncode == 1
    assert result.stderr == (
        f"app-watchdog: systemctl --user start {UNIT} failed:"
        f" Failed to start {UNIT}: Access denied\n"
    )


# ─── a silent door: one silence, one restart ─────────────────────────────────


@pytest.mark.parametrize(
    "started_ago, silent_for, read_ago, restarts",
    [
        (7200, 660, 0, True),  # silent 11 minutes in a two-hour run
        (7200, 540, 0, False),  # silent 9 minutes: the alert has not fired yet
        (1500, 660, 0, False),  # a run 25 minutes old is not restarted
        # a 40-minute run still silent since before it began: one restart per silence
        (2400, 3000, 0, False),
        (7200, 1800, 960, False),  # the gauge's last read is 16 minutes old
    ],
    ids=[
        "silent-10min",
        "silent-9min",
        "young-run",
        "silence-before-run",
        "stale-read",
    ],
)
def test_the_timer_restarts_a_running_app_only_on_the_doors_evidence(
    host, started_ago, silent_for, read_ago, restarts
):
    host.unit(UNIT_RUNNING, started_ago=started_ago)
    host.gauge(silent_for=silent_for, read_ago=read_ago)
    result = host.run("check")
    assert result.returncode == 0, result.stderr
    assert host.steps() == (["restart"] if restarts else [])
    assert host.door_reads() == 0


@pytest.mark.parametrize(
    "started_ago, own_read, restarts",
    [
        (900, "closed", True),
        (900, "hangs", True),
        (900, "on", False),  # the door answers now: never restarted
        (900, "off", False),  # a refusal is an answer
        (240, "closed", False),  # a run 4 minutes old may still be starting
    ],
)
def test_an_asked_restart_needs_the_gauge_and_its_own_read_to_go_unanswered(
    host, started_ago, own_read, restarts
):
    host.unit(UNIT_RUNNING, started_ago=started_ago)
    host.gauge(silent_for=120)
    host.door_answers(own_read)
    result = host.run("restart")
    assert result.returncode == 0, result.stderr
    assert host.steps() == (["restart"] if restarts else [])
    assert result.stdout.splitlines()[1] == (
        "steps[1]: restart" if restarts else "steps[0]:"
    )


def test_an_asked_restart_of_an_answering_app_reads_the_door_and_restarts_nothing(host):
    host.unit(UNIT_RUNNING, started_ago=7200)
    host.gauge(silent_for=None)
    result = host.run("restart")
    assert result.returncode == 0
    assert host.steps() == []
    assert host.door_reads() == 0
    assert result.stdout.splitlines()[:3] == [
        "schema: lifekit-app-restart.v1",
        "steps[0]:",
        "reason: running",
    ]


# ─── what Kit reads: TOON ────────────────────────────────────────────────────


def test_status_reads_the_unit_the_app_and_the_door_and_changes_nothing(host):
    host.unit(UNIT_RUNNING, started_ago=600)
    host.app(RUNNING)
    host.gauge(silent_for=None)
    result = host.run("status")
    assert result.returncode == 0, result.stderr
    assert host.steps() == []
    out = toon(result.stdout)
    started = int(host.state()["ActiveEnterTimestamp"][1:])
    read_at = (host.door_dir / FILE).stat().st_mtime
    assert out == {
        "schema": "lifekit-app-status.v1",
        "unit": "active",
        "since": time.strftime('"%Y-%m-%dT%H:%M:%SZ"', time.gmtime(started)),
        "boot_start": "on",
        "last_exit": "null",
        "app": "connected",
        "last_stop": "updated",
        "door": "answers",
        "door_read": time.strftime('"%Y-%m-%dT%H:%M:%SZ"', time.gmtime(read_at)),
        "door_silent_since": "null",
    }


def test_status_of_a_stopped_app_with_a_silent_door(host):
    host.unit(UNIT_STOPPED)
    host.gauge(silent_for=700)
    out = toon(host.run("status").stdout)
    assert (out["unit"], out["boot_start"], out["since"], out["app"], out["door"]) == (
        "inactive", "off", "null", "stopped", "silent",
    )  # fmt: skip
    assert out["door_silent_since"].startswith('"20')


def test_an_asked_start_prints_its_steps_and_the_status_after(host):
    host.unit(UNIT_STOPPED)
    result = host.run("restart")
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[:4] == [
        "schema: lifekit-app-restart.v1",
        "steps[2]: enable,start",
        "reason: the run unit was inactive",
        "status:",
    ]
    assert "  unit: active" in lines
    assert "  boot_start: on" in lines


def test_an_asked_restart_that_may_start_nothing_exits_69_and_says_why(host):
    host.unit(UNIT_EXITED_78, started_ago=60)
    result = host.run("restart")
    assert result.returncode == 69
    assert result.stdout.splitlines()[1:3] == [
        "steps[0]:",
        "reason: its last run exited 78 (its settings file needs fixing); not started",
    ]


@pytest.mark.parametrize("argv", [[], ["start"], ["check", "now"]])
def test_anything_but_the_three_verbs_is_usage(host, argv):
    result = subprocess.run(
        ["python3", "-I", str(WATCHDOG), *argv],
        env=host.env, capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert result.returncode == 2
    assert host.steps() == []


# ─── the installer and its undo ──────────────────────────────────────────────


@pytest.fixture
def install(tmp_path):
    root, bindir, log = tmp_path / "root", tmp_path / "bin", tmp_path / "systemctl.log"
    bindir.mkdir()
    write_exec(bindir / "systemctl", f'#!/bin/sh\necho "$*" >> "{log}"\n')
    env = {"PATH": f"{bindir}:{os.environ['PATH']}", "INSTALL_ROOT": str(root),
           "ADMIN_USER": "alice"}  # fmt: skip

    def run(*args: str, **more: str) -> list[str]:
        log.write_text("")
        proc = subprocess.run(
            ["bash", str(INSTALLER), *args], env={**env, **more},
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        assert proc.returncode == 0, proc.stderr
        return log.read_text().splitlines()

    return run, root


def unit_keys(path: Path) -> dict[str, str]:
    return dict(
        ln.split("=", 1)
        for ln in path.read_text().splitlines()
        if "=" in ln and ln[0] != "#"
    )


def test_install_puts_roots_copy_and_a_sandboxed_timer_in_place(install):
    run, root = install
    calls = run()
    assert calls == ["daemon-reload", "enable --now lifekit-app-watchdog.timer"]
    copy = root / "usr/local/lib/lifekit/app_watchdog.py"
    assert copy.read_bytes() == WATCHDOG.read_bytes()
    assert os.access(copy, os.X_OK)
    service = unit_keys(root / "etc/systemd/system/lifekit-app-watchdog.service")
    assert service["User"] == "alice"
    assert (
        service["ExecStart"]
        == "/usr/bin/python3 -I /usr/local/lib/lifekit/app_watchdog.py check"
    )
    assert (service["ProtectSystem"], service["ProtectHome"], service["ReadWritePaths"]) == (
        "strict", "read-only", "/tmp",
    )  # fmt: skip
    timer = unit_keys(root / "etc/systemd/system/lifekit-app-watchdog.timer")
    assert (timer["OnBootSec"], timer["OnUnitActiveSec"]) == ("1min", "2min")
    assert (root / "var/lib/lifekit/installed/app-watchdog").is_file()


def test_remove_undoes_the_install_and_twice_is_fine(install):
    run, root = install
    run()
    for _ in range(2):
        calls = run("--remove")
        assert calls[0] == "disable --now lifekit-app-watchdog.timer"
        assert "daemon-reload" in calls
    leftovers = [p for p in root.rglob("*") if p.is_file()]
    assert leftovers == []


def test_install_refuses_an_admin_user_that_is_not_an_account_name(install, tmp_path):
    proc = subprocess.run(
        ["bash", str(INSTALLER)],
        env={"PATH": os.environ["PATH"], "INSTALL_ROOT": str(tmp_path / "r"),
             "ADMIN_USER": "a|b"},
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert proc.returncode == 1
    assert not (tmp_path / "r/etc/systemd/system/lifekit-app-watchdog.service").exists()
