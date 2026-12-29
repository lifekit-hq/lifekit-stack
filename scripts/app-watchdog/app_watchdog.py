#!/usr/bin/env python3
"""app_watchdog.py - keep the Infinitary app running as the admin account.

    app_watchdog.py check     what lifekit-app-watchdog.timer runs every 2 minutes
    app_watchdog.py restart   the same, asked now (kit-relay's `app restart`); prints
                              lifekit-app-restart.v1
    app_watchdog.py status    prints lifekit-app-status.v1; changes nothing

status and restart answer an agent (Kit, through kit-relay), so they print TOON
(toonformat.dev), the agent-facing format the owner chose over JSON.

The app runs from its own user unit, which the app writes in the admin account's
~/.config/systemd/user (`infinitary start-at-boot`, or the window's start). systemd
starts it at boot only while the unit's boot link is on, and starts it again after
a failure but never after a clean stop. When the hypervisor powered the host off
with that link off, the app stayed down after the host came back until a person
started it from another computer. This script is the start that depends on no
link, no person and no other computer:

- a unit whose boot link is off gets it back (`systemctl --user enable`);
- a unit that is inactive or failed is started, except
  - after an exit the unit itself never restarts (65: the data folder refused,
    78: a settings file to fix), since a start meets the same refusal;
  - while anything else holds the data folder (a run started by hand, which
    `infinitary status --json` reads as running, or a holder it cannot name),
    since a second start would exit "already open" and the unit would start it
    again every 10 seconds;
- a unit that runs while its local door is silent is restarted:
  - by the timer once the app-door gauge has read the door as unanswered for
    DOOR_SILENCE (the app-door-unanswered alert's 10 minutes) in a run at least
    MIN_RUN_AGE old;
  - when asked, once the gauge has read one unanswered read in a run at least
    ASKED_MIN_RUN_AGE old and this script's own read of the door gets no answer
    either;
  in both cases only when the silence began within the current run, so one
  silence gets one restart and a restart that did not help is left to a person;
- a unit the app took away (its first mate moved, the folder was reset) is left
  gone, and a masked one is left alone; one systemd cannot load is said, not started.

It reads no secret and carries none. A restart ends the app's work in flight, every
crew session included, which is why an app that runs is restarted only on the door's
evidence. It leaves Infinitary Secrets as they were: they live in the account's
keyring, which runs on outside the app; only a reboot starts that keyring locked.
docs/runbook.md "Infinitary keepalive".

Exit: 0 when the app runs or was started, or nothing may start it by design (unit
gone or masked); 1 when systemd did not answer or refused a step, or (from
`check`) when it ought to run and nothing here may start it; 69 from `restart`
for that last case, which its line explains; 2 for usage. A `check` that exits 1
for two hours pages through host-timer-failed.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import signal
import subprocess
import sys
import time

UNIT = os.environ.get("APP_WATCHDOG_UNIT", "com.getinfinitary.infinitary.run.service")
INFINITARY = os.environ.get("INFINITARY", "/usr/bin/infinitary")
INFINITARY_AXI = os.environ.get("INFINITARY_AXI", "/usr/bin/infinitary-axi")
DOOR_FILE = os.environ.get(
    "APP_DOOR_FILE", "/var/lib/node_exporter/textfile/lifekit_app_door.prom"
)
SINCE_SERIES = "lifekit_app_door_unanswered_since_timestamp_seconds"
ANSWER_SERIES = "lifekit_app_door_answer_seconds"

DOOR_SILENCE = 600  # seconds; the app-door-unanswered rule's threshold
DOOR_FRESH = 900  # seconds; three of the gauge's 5-minute reads
MIN_RUN_AGE = 1800  # seconds; caps the timer at one restart per half hour
ASKED_MIN_RUN_AGE = 300  # seconds; a run starting takes about half a minute to answer
# seconds; kit-relay's AXI_TIMEOUT, and the gauge's own APP_DOOR_TIMEOUT default
DOOR_LIMIT = float(os.environ.get("APP_DOOR_TIMEOUT", "15"))
# The unit's RestartPreventExitStatus=: exits after which a start meets the same refusal.
KEEPS_STOPPED = {
    65: "the data folder was refused",
    78: "its settings file needs fixing",
}
QUIET_STATES = {"activating", "deactivating", "reloading", "refreshing"}
DONE = {
    "enable": "turned the boot link on",
    "start": "started it",
    "restart": "restarted it",
}


class Unanswered(Exception):
    """systemd could not be read or refused a step."""


def systemctl(*args: str, timeout: float) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    # A system unit running as the admin account has no session; its user manager
    # still answers on the account's runtime directory, which linger keeps.
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    try:
        return subprocess.run(
            ["systemctl", "--user", *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as e:
        raise Unanswered(
            f"systemctl --user {args[0]} did not answer in {timeout:.0f}s"
        ) from e


def last_line(run: subprocess.CompletedProcess) -> str:
    return (run.stderr.strip().splitlines() or [f"exit {run.returncode}"])[-1]


def unit_facts() -> dict:
    run = systemctl(
        "show",
        "--timestamp=unix",
        "-p", "LoadState",
        "-p", "UnitFileState",
        "-p", "ActiveState",
        "-p", "SubState",
        "-p", "ExecMainCode",
        "-p", "ExecMainStatus",
        "-p", "ActiveEnterTimestamp",
        UNIT,
        timeout=20,
    )  # fmt: skip
    if run.returncode != 0:
        raise Unanswered(
            f"the admin account's user manager did not answer: {last_line(run)}"
        )
    facts = dict(line.split("=", 1) for line in run.stdout.splitlines() if "=" in line)
    started = facts.get("ActiveEnterTimestamp", "")
    facts["started"] = int(started[1:]) if started[1:].isdigit() else None
    # ExecMainCode 1 is CLD_EXITED: only then is ExecMainStatus an exit status, not a signal.
    status = facts.get("ExecMainStatus", "")
    exited = facts.get("ExecMainCode") == "1" and status.isdigit()
    facts["exit"] = int(status) if exited else None
    return facts


def door_facts(now: float) -> dict | None:
    """The app-door gauge's last read (lifekit-gauges.sh), or None without one."""
    try:
        read_at = os.stat(DOOR_FILE).st_mtime
        with open(DOOR_FILE) as f:
            series = dict(
                line.split()[:2]
                for line in f
                if line.strip() and not line.startswith("#")
            )
        since = float(series[SINCE_SERIES]) if SINCE_SERIES in series else None
        answer = float(series[ANSWER_SERIES]) if ANSWER_SERIES in series else None
    except (OSError, ValueError):
        return None
    return {
        "read_at": read_at,
        "fresh": now - read_at <= DOOR_FRESH,
        "answer_seconds": answer,
        "unanswered_since": since,
    }


def door_answers() -> bool:
    """One read of the local door that changes nothing, as the gauge makes it: any
    answer counts, a refusal included; NO_CHANNEL and the limit passing do not."""
    try:
        # Its own process group: the launcher's curl outlives a launcher killed
        # alone and would hold the pipe for curl's own 120 seconds.
        run = subprocess.Popen(
            [INFINITARY_AXI, "receipts", "--after", "2147483647", "--json"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
    except OSError:
        return False
    try:
        out, _ = run.communicate(timeout=DOOR_LIMIT)
    except subprocess.TimeoutExpired:
        os.killpg(run.pid, signal.SIGKILL)
        run.communicate()
        return False
    return "code: NO_CHANNEL" not in out.splitlines()


def app_facts() -> dict | None:
    """`infinitary status --json`: reads no database or credential, opens no window."""
    try:
        run = subprocess.run(
            [INFINITARY, "status", "--json"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        return json.loads(run.stdout) if run.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


# TOON quotes a string that could read as another type or as structure.
BARE = re.compile(
    r"^(?!-)(?!(?:true|false|null)$)(?!-?\d+(?:\.\d+)?(?:e[+-]?\d+)?$)"
    r"(?!0\d)[^:\"\\\[\]{},\x00-\x1f]+$",
    re.I,
)


def toon_scalar(v) -> str:
    if v is None or isinstance(v, bool):
        return {None: "null", True: "true", False: "false"}[v]
    if isinstance(v, (int, float)):
        return str(v)
    v = str(v)
    if v == v.strip() and BARE.match(v):
        return v
    escaped = v.replace("\\", "\\\\").replace('"', '\\"')
    return (
        '"'
        + escaped.replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
        + '"'
    )


def toon(fields: dict, depth: int = 0) -> list[str]:
    """TOON lines for an object of scalars, primitive lists and nested objects."""
    pad, lines = "  " * depth, []
    for key, v in fields.items():
        if isinstance(v, dict):
            lines += [f"{pad}{key}:", *toon(v, depth + 1)]
        elif isinstance(v, list):
            items = ",".join(toon_scalar(x) for x in v)
            lines.append(f"{pad}{key}[{len(v)}]:" + (f" {items}" if v else ""))
        else:
            lines.append(f"{pad}{key}: {toon_scalar(v)}")
    return lines


def iso(t: float | None) -> str | None:
    if t is None:
        return None
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def silent_door(unit: dict, door: dict | None, now: float, asked: bool) -> str | None:
    """Why a unit that runs is restarted, or None while it is not."""
    if door is None or not door["fresh"] or door["unanswered_since"] is None:
        return None
    since, started = door["unanswered_since"], unit["started"]
    if started is None or since < started:
        return None
    if asked:
        if now - started < ASKED_MIN_RUN_AGE or door_answers():
            return None
    elif now - since < DOOR_SILENCE or now - started < MIN_RUN_AGE:
        return None
    return f"its door has not answered since {iso(since)}"


def decide(
    unit: dict, door: dict | None, now: float, asked: bool
) -> tuple[list[str], str, bool]:
    """(systemctl steps, why, whether it ought to run but nothing here may start it)."""
    load = unit.get("LoadState")
    if load == "not-found":
        return (
            [],
            "no run unit: the app took it away (its first mate moved or was reset)",
            False,
        )
    if load == "masked":
        return [], "the run unit is masked: a person keeps it stopped", False
    if load != "loaded":
        return (
            [],
            f"systemd cannot load the run unit (LoadState={load}); not started",
            True,
        )
    steps = [] if unit.get("UnitFileState") == "enabled" else ["enable"]
    state = unit.get("ActiveState")
    if state in QUIET_STATES:
        return steps, f"the run unit is {state}", False
    if state == "active":
        why = silent_door(unit, door, now, asked)
        if why:
            return steps + ["restart"], why, False
        return steps, "running", False
    if unit.get("exit") in KEEPS_STOPPED:
        code = unit["exit"]
        return (
            steps,
            f"its last run exited {code} ({KEEPS_STOPPED[code]}); not started",
            True,
        )
    app = app_facts()
    if app is None:
        return steps, "`infinitary status --json` did not answer; not started", True
    # running is true, false or null; null is another holder of the data folder
    # (a window, or a lock that names no holder), never a stopped app.
    if app.get("running") is True:
        pid = (app.get("run") or {}).get("pid")
        return (
            steps,
            f"Infinitary runs outside its unit (pid {pid}); not started beside it",
            True,
        )
    if app.get("running") is not False:
        return (
            steps,
            "another Infinitary holds the data folder; not started beside it",
            True,
        )
    return steps + ["start"], f"the run unit was {state}", False


def status(now: float) -> dict:
    """Facts for a reader: one name per state, the door's state worked out."""
    unit = unit_facts()
    door = door_facts(now)
    app = app_facts()
    load, active = unit.get("LoadState"), unit.get("ActiveState")
    if app is None or app.get("running") is None:
        step = "unknown"
    elif app.get("running") is False:
        step = "stopped"
    else:
        step = ((app.get("run") or {}).get("progress") or {}).get("step") or "running"
    if door is None or not door["fresh"]:
        door_state = "unread"
    else:
        door_state = "answers" if door["unanswered_since"] is None else "silent"
    return {
        "schema": "lifekit-app-status.v1",
        "unit": "gone" if load == "not-found" else active,
        "since": iso(unit["started"]) if active == "active" else None,
        "boot_start": {"not-found": "none", "masked": "masked"}.get(
            load, "on" if unit.get("UnitFileState") == "enabled" else "off"
        ),
        "last_exit": unit["exit"],
        "app": step,
        "last_stop": None if app is None else (app.get("lastStop") or {}).get("reason"),
        "door": door_state,
        "door_read": None if door is None else iso(door["read_at"]),
        "door_silent_since": None if door is None else iso(door["unanswered_since"]),
    }


def act(asked: bool) -> tuple[list[str], str, bool]:
    now = time.time()
    steps, why, stuck = decide(unit_facts(), door_facts(now), now, asked)
    for step in steps:
        run = systemctl(step, UNIT, timeout=90)
        if run.returncode != 0:
            raise Unanswered(f"systemctl --user {step} {UNIT} failed: {last_line(run)}")
    return steps, why, stuck


def main(argv: list[str]) -> int:
    verb = argv[1] if len(argv) == 2 else ""
    if verb not in ("check", "restart", "status"):
        print("usage: app_watchdog.py check | restart | status", file=sys.stderr)
        return 2
    try:
        if verb == "status":
            print("\n".join(toon(status(time.time()))))
            return 0
        steps, why, stuck = act(asked=verb == "restart")
        if verb == "restart":
            said = {"schema": "lifekit-app-restart.v1", "steps": steps, "reason": why}
            print("\n".join(toon({**said, "status": status(time.time())})))
            return 69 if stuck else 0
    except Unanswered as e:
        print(f"app-watchdog: {e}", file=sys.stderr)
        return 1
    # The journal gets a line only for a step taken or a run nothing here may start.
    if steps or stuck:
        said = ", ".join(DONE[s] for s in steps) or "did nothing"
        print(
            f"app-watchdog: {UNIT}: {why}; {said}",
            file=sys.stderr if stuck else sys.stdout,
        )
    return 1 if stuck else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
