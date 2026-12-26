"""The leftovers section of scripts/host-gauge/lifekit-gauges.sh against a fixture
cgroup tree, /proc and loginctl taken from lifekit-vps on 2026-12-27, when four
headless browsers and their devtools helpers, started by agent sessions in October
and November, held 2.2 GiB of swap in cron.service unseen for 68 days. The gauge
exists so a leftover like that is flagged within a day (docs/runbook.md "Leftover
host processes")."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/host-gauge/lifekit-gauges.sh"

UPTIME = "5904391.90 31627726.25\n"
CRON_MAIN = 4115740
# /proc/PID/stat as read on the box, oldest first: herdr's server (68 days), a
# devtools bridge, its npm parent (a command name with spaces) and its headless
# Chromium (65 days), the cron daemon itself (26 days) and a shell (11 days).
STAT = {
    6714: "6714 (herdr) S 1 6714 6714 0 -1 4194560 376924475 295419036409 551744 33677417 8530568 3430200 296188950 448011071 20 0 15 0 4986 67571712 3391 18446744073709551615 4194304 22333732 281474322316928 0 0 0 0 4096 17475 0 0 0 17 4 0 0 0 0 0 22354416 22950688 969224192 281474322321058 281474322321109 281474322321109 281474322321371 0",
    979362: "979362 (node) S 1 979362 979362 0 -1 4194304 23239 4844 35037 0 2105 1621 16 8 20 0 7 0 22495070 11524931584 764 18446744073709551615 4194304 107613133 281474387251856 0 0 0 0 16781312 83458 0 0 0 17 4 0 0 0 0 0 107726736 108007120 544133120 281474387255237 281474387255358 281474387255358 281474387259335 0",
    979717: "979717 (npm exec chrome) S 979362 979362 979362 0 -1 4194304 18462 0 0 0 139 21 0 0 20 0 11 0 22495169 1098215424 239 18446744073709551615 4194304 107613133 281474854021408 0 0 0 0 16781312 83458 0 0 0 17 7 0 0 0 0 0 107726736 108007120 856514560 281474854022645 281474854022819 281474854022819 281474854023111 0",
    980541: "980541 (chromium) S 980203 980541 980541 0 -1 4194560 19606849 1039 1294314 0 209207 224035 1 1 20 0 36 0 22495486 56544563200 7313 18446744073709551615 187650070020096 187650317718992 281474656571488 0 0 0 0 4096 1098990847 0 0 0 17 6 0 0 0 0 0 187650329673728 187650330918913 187650416193536 281474656575866 281474656577252 281474656577252 281474656579549 0",
    CRON_MAIN: "4115740 (cron) S 1 4115740 4115740 0 -1 4194560 496855 4117987095 129 172304 431 5608 16092021 8038808 20 0 1 0 363949118 7520256 318 18446744073709551615 1 1 0 0 0 0 0 0 65537 0 0 0 17 9 0 0 0 0 0 0 0 0 0 0 0 0 0",
    1780714: "1780714 (bash) S 6714 1780714 1780714 34817 1780714 4194304 6949 103044 58 1047 9 15 167 221 20 0 1 0 494593816 13492224 727 18446744073709551615 187650050031616 187650051346224 281474670409440 0 0 0 0 3686404 1266761467 1 0 0 17 9 0 0 0 0 0 187650051455728 187650051507132 187650376970240 281474670411257 281474670411267 281474670411267 281474670411758 0",
    # herdr's server and its shell, left in a login closed on 2026-11-08.
    2032543: "2032543 (herdr) S 1 2032543 2032543 0 -1 4194304 89307833 53912757 175616 9006 1183232 487302 194207 101491 20 0 15 0 173082557 59748352 2314 18446744073709551615 4194304 22333732 281474608382832 0 0 0 0 4096 17475 0 0 0 17 3 0 0 0 0 0 22354416 22950688 231936000 281474608387210 281474608387246 281474608387246 281474608390107 0",
    2032559: "2032559 (bash) S 2032543 2032559 2032559 34820 2032559 4194304 2976 16351 0 0 3 2 13 24 20 0 1 0 173082558 13602816 254 18446744073709551615 187650313551872 187650314866480 281474132185216 0 0 0 0 3686404 1266761467 1 0 0 17 0 0 0 0 0 0 187650314975984 187650315027388 187650402451456 281474132186103 281474132186113 281474132186113 281474132189166 0",
}
# The hourly cleanup job's CRON child as ps showed it at 00:17, 31 seconds old:
# the daemon's line with that pid, parent and start time.
RUNNING_JOB = 960477
STAT[RUNNING_JOB] = (
    "960477 (cron) S 4115740 4115740 4115740 0 -1 4194560 496855 0 129 0 431 5608 0 0"
    " 20 0 1 0 590436090 7520256 318 18446744073709551615 1 1 0 0 0 0 0 0 65537 0 0 0"
    " 17 9 0 0 0 0 0 0 0 0 0 0 0 0 0"
)
# cron.service's memory.stat (the lines the section may read) and swap on the box.
CRON_MEMORY_STAT = (
    "anon 191025152\nfile 265900032\nkernel 231051264\ninactive_file 133029888\n"
)
CRON_SWAP = 2334306304
# loginctl as it answered on the box, plus one SSH login still connected.
SESSIONS = {
    "3": ("1001", "", "active"),
    "c355": ("1001", "session-c355.scope", "closing"),
    "c360": ("1001", "session-c360.scope", "active"),
}
LOGIN_STAT_IN_ACTIVE = (
    "2100001 (bash) S 2025610 2100001 2100001 34821 2100001 4194304 2976 16351 0 0 3 2"
    " 13 24 20 0 1 0 173082558 13602816 254 18446744073709551615 1 1 0 0 0 0 0 0 0 0 0"
    " 0 17 0 0 0 0 0 0 0 0 0 0 0 0 0 0"
)

FAKE_SYSTEMCTL = f"""#!/usr/bin/env bash
[[ "$*" == "show -p MainPID --value cron.service" ]] && echo {CRON_MAIN}
"""
# Answers from SESSIONS_FILE ("id uid scope state" lines); LOGINCTL_FAIL fails.
FAKE_LOGINCTL = """#!/usr/bin/env bash
[[ -n "${LOGINCTL_FAIL:-}" ]] && { echo "Failed to connect to bus" >&2; exit 1; }
case "$1" in
  list-sessions) awk '{printf "%5s %s admin - 1 user - no -\\n", $1, $2}' "$SESSIONS_FILE" ;;
  show-session)
    awk -v id="${@: -1}" '$1 == id {print "User=" $2; print "Scope=" ($3 == "-" ? "" : $3); print "State=" $4}' "$SESSIONS_FILE" ;;
esac
"""


def process(proc: Path, cgroup: Path, pid: int) -> None:
    (proc / str(pid)).mkdir(parents=True)
    (proc / str(pid) / "stat").write_text(STAT.get(pid, LOGIN_STAT_IN_ACTIVE) + "\n")
    with (cgroup / "cgroup.procs").open("a") as f:
        f.write(f"{pid}\n")


@pytest.fixture
def box(tmp_path):
    root, proc, out, bindir = (tmp_path / d for d in ("cg", "proc", "out", "bin"))
    for d in (root, proc, out, bindir):
        d.mkdir()
    (proc / "uptime").write_text(UPTIME)
    for name, body in (("systemctl", FAKE_SYSTEMCTL), ("loginctl", FAKE_LOGINCTL)):
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    sessions = tmp_path / "sessions"
    sessions.write_text("")
    env = {
        **os.environ,
        "CGROUP_ROOT": str(root),
        "PROC_ROOT": str(proc),
        "SYSTEMCTL": str(bindir / "systemctl"),
        "LOGINCTL": str(bindir / "loginctl"),
        "SESSIONS_FILE": str(sessions),
    }

    def cgroup(rel: str, memory_stat: str = "anon 0\n", swap: int = 0) -> Path:
        d = root / rel
        d.mkdir(parents=True)
        (d / "cgroup.procs").write_text("")
        (d / "memory.stat").write_text(memory_stat)
        (d / "memory.swap.current").write_text(f"{swap}\n")
        return d

    def login(sid: str) -> None:
        uid, scope, state = SESSIONS[sid]
        with sessions.open("a") as f:
            f.write(f"{sid} {uid} {scope or '-'} {state}\n")

    def run(expect: int = 0, **extra):
        proc_run = subprocess.run(
            ["bash", str(SCRIPT), "--only", "leftovers", str(out)],
            env={**env, **extra},
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_run.returncode == expect, proc_run.stderr
        return proc_run

    return cgroup, process, login, run, proc, out


def series(out: Path) -> list[str]:
    return [
        ln
        for ln in (out / "host_leftover.prom").read_text().splitlines()
        if ln and not ln.startswith("#")
    ]


def test_cron_leftovers_are_counted_and_their_memory_written(box):
    cgroup, process, _, run, proc, out = box
    cron = cgroup("system.slice/cron.service", CRON_MEMORY_STAT, CRON_SWAP)
    for pid in (6714, 979362, 979717, 980541, CRON_MAIN, 1780714, RUNNING_JOB):
        process(proc, cron, pid)
    run()
    # Five over a day old; the daemon and the 31-second job are not leftovers.
    # RAM is anon alone: page cache and kernel memory stay out.
    assert series(out) == [
        'host_leftover_processes{place="cron"} 5',
        'host_leftover_processes{place="closed-login"} 0',
        'host_leftover_memory_bytes{place="cron",kind="ram"} 191025152',
        'host_leftover_memory_bytes{place="cron",kind="swap"} 2334306304',
    ]


def test_a_closing_login_counts_and_a_connected_one_does_not(box):
    cgroup, process, login, run, proc, out = box
    for sid in ("3", "c355", "c360"):
        login(sid)
    closed = cgroup(
        "user.slice/user-1001.slice/session-c355.scope",
        "anon 1835008\nfile 6774784\nkernel 708608\ninactive_file 2994176\n",
        9699328,
    )
    for pid in (2032543, 2032559):
        process(proc, closed, pid)
    connected = cgroup("user.slice/user-1001.slice/session-c360.scope", swap=4096)
    process(proc, connected, 2100001)
    run()
    assert series(out) == [
        'host_leftover_processes{place="closed-login"} 2',
        'host_leftover_memory_bytes{place="closed-login",kind="ram"} 1835008',
        'host_leftover_memory_bytes{place="closed-login",kind="swap"} 9699328',
    ]


def test_with_only_the_daemon_and_a_running_job_nothing_is_a_leftover(box):
    # After the stop: zero for each place and no memory series, so the alert
    # resolves.
    cgroup, process, login, run, proc, out = box
    login("3")
    cron = cgroup("system.slice/cron.service", CRON_MEMORY_STAT, CRON_SWAP)
    for pid in (CRON_MAIN, RUNNING_JOB):
        process(proc, cron, pid)
    run()
    assert series(out) == [
        'host_leftover_processes{place="cron"} 0',
        'host_leftover_processes{place="closed-login"} 0',
    ]


def test_an_unreadable_login_list_keeps_the_previous_file(box):
    # Writing zero for logins it could not list would hide a leftover.
    cgroup, process, _, run, proc, out = box
    cron = cgroup("system.slice/cron.service", CRON_MEMORY_STAT, CRON_SWAP)
    process(proc, cron, 979362)
    run()
    before = (out / "host_leftover.prom").read_text()
    result = run(expect=1, LOGINCTL_FAIL="1")
    assert "loginctl list-sessions failed" in result.stderr
    assert (out / "host_leftover.prom").read_text() == before
    assert [p.name for p in out.iterdir()] == ["host_leftover.prom"]
