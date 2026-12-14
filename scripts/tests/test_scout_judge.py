"""The scout judge job (scripts/scout/scout-judge.sh, lifekit-stack#794).

What this file pins: every announced candidates day with no judged record is
judged by the timer job itself, not by a note a busy mate may read; each day is
taken by one claim in the job queue (the real jobq.py, a private JOBQ_DIR), so a
held day is skipped and a judged day is never judged twice; a catch-up run writes
one `judged.tsv` line per day judged, each dated that day; a day that fails keeps
its claim and is tried once more after the lease, a second failure closes it
failed and leaves it unjudged, which the fleet publisher's own rule then shows
stalled; a day outside the window, never announced, or already judged by a row or
a digest is left alone; the default judge hands the brief and the day's paths to
a headless Claude Code run; the installer lays the judge units down without
enabling them. The judge, fm-inbox.sh and claude are stubs.
"""

from __future__ import annotations

import configparser
import importlib.util
import contextlib
import json
import os
import sqlite3
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DIR = REPO / "scripts/scout"
JUDGE = DIR / "scout-judge.sh"
RUN = DIR / "judge-run.sh"
INSTALLER = DIR / "install-scout.sh"
TIMER = DIR / "lifekit-scout-judge.timer"
JOBQ = REPO / "skills/job-queue/jobq.py"

_SPEC = importlib.util.spec_from_file_location(
    "fleet_status", REPO / "scripts/fleet-publisher/fleet_status.py"
)
fleet_status = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(fleet_status)

TODAY = "2026-12-03"

# The judge under test: writes the files the real one does, or fails as told by
# $STATE_DIR/mode (ok | fail | empty | slow); logs each call.
FAKE_JUDGE = r"""#!/usr/bin/env bash
day="$1"; cands="$2"; work="$3"
echo "$day $cands $work" >> "$STATE_DIR/judge-calls"
mode=ok
[[ -f "$STATE_DIR/mode" ]] && mode="$(cat "$STATE_DIR/mode")"
case "$mode" in
  fail) echo "boom: model unavailable" >&2; exit 3 ;;
  slow) sleep 30 ;;
  empty) exit 0 ;;
esac
mkdir -p "$work/reports"
printf '01\tharness\tgh:a\trepo\t--check\t%s/reports/01-a.md\taccept\tscout-verdict\t-\twhy\n' "$work" > "$work/manifest.tsv"
printf '02\tharness\tgh:b\tlink\t-\t%s/reports/02-b.md\tdrop\tscout-verdict\t-\twhy\n' "$work" >> "$work/manifest.tsv"
printf 'harness.received: %s\n' "$(wc -l < "$cands")" > "$work/counts.txt"
: > "$work/videos.txt"
"""

FAKE_INBOX = r"""#!/usr/bin/env bash
echo "$*" >> "$STATE_DIR/inbox-calls"
"""


class Box:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.state = tmp / "scout-state"
        self.cand = self.state / "candidates"
        self.home = tmp / "fm"
        self.record = self.home / "data/scout"
        self.jobq_dir = tmp / "jobq"
        self.cand.mkdir(parents=True)
        self.record.mkdir(parents=True)
        self.calls = tmp / "judge-calls"
        self.control = tmp
        for name, body in (("judge", FAKE_JUDGE), ("fm-inbox.sh", FAKE_INBOX)):
            p = tmp / name
            p.write_text(body)
            p.chmod(0o755)

    def announce(self, *days: str, lines: int = 3, sent: bool = True) -> None:
        for day in days:
            (self.cand / f"{day}.txt").write_text("harness\tgh:a x y\n" * lines)
            if sent:
                (self.cand / f"{day}.sent").touch()

    def judged(self, day: str, via: str = "row") -> None:
        if via == "row":
            with (self.record / "judged.tsv").open("a") as fh:
                fh.write(f"{day}\tgh:a\taccept\n")
        else:
            (self.record / "digest").mkdir(exist_ok=True)
            (self.record / "digest" / f"{day}.md").write_text("# digest\n")

    def mode(self, mode: str) -> None:
        (self.tmp / "mode").write_text(mode)

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        e = {
            **os.environ,
            "STATE_DIR": str(self.tmp),
            "SCOUT_STATE_DIR": str(self.state),
            "SCOUT_JUDGE_HOME": str(self.home),
            "SCOUT_JOBQ": f"python3 {JOBQ}",
            "JOBQ_DIR": str(self.jobq_dir),
            "SCOUT_JUDGE_CMD": str(self.tmp / "judge"),
            "FM_INBOX_BIN": str(self.tmp / "fm-inbox.sh"),
            "FM_INBOX_HOME": str(self.home),
            "SCOUT_DATE": TODAY,
            **env,
        }
        return subprocess.run(
            ["bash", str(JUDGE), *args], env=e, capture_output=True, text=True
        )

    def judge_calls(self) -> list[str]:
        return (
            [ln.split()[0] for ln in self.calls.read_text().splitlines()]
            if self.calls.exists()
            else []
        )

    def rows(self) -> list[list[str]]:
        f = self.record / "judged.tsv"
        return (
            [ln.split("\t") for ln in f.read_text().splitlines()] if f.exists() else []
        )

    def expire_lease(self, day: str) -> None:
        """Age the day's claim past the lease (jobq's shortest lease is a minute)."""
        jid = f"scout-judge-{day}"
        with contextlib.closing(sqlite3.connect(self.jobq_dir / "jobq.db")) as db, db:
            (raw,) = db.execute("SELECT job FROM items WHERE id = ?", (jid,)).fetchone()
            job = json.loads(raw)
            job["claimed_at"] -= 3600
            db.execute("UPDATE items SET job = ? WHERE id = ?", (json.dumps(job), jid))

    def item(self, day: str) -> dict:
        out = subprocess.run(
            ["python3", str(JOBQ), "status", f"scout-judge-{day}"],
            env={**os.environ, "JOBQ_DIR": str(self.jobq_dir)},
            capture_output=True,
            text=True,
        ).stdout
        return json.loads(out)


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


def test_an_announced_unjudged_day_is_judged_and_claimed(box):
    box.announce("2026-12-03")
    r = box.run()
    assert r.returncode == 0, r.stderr
    assert box.judge_calls() == ["2026-12-03"]
    assert box.rows() == [["2026-12-03", "scout-judge", "judged 2"]]
    assert (box.record / "work/2026-12-03/manifest.tsv").is_file()
    assert box.item("2026-12-03")["state"] == "completed"
    # The picks are handed to firstmate to file, once, with a stable request id.
    note = (box.tmp / "inbox-calls").read_text()
    assert "--request-id scout-judged-2026-12-03" in note and "2 picks" in note


def test_a_judged_day_is_never_judged_twice(box):
    box.announce("2026-12-03")
    assert box.run().returncode == 0
    assert box.run().returncode == 0
    assert box.judge_calls() == ["2026-12-03"]
    assert len(box.rows()) == 1


def test_a_catch_up_run_writes_one_line_per_day_judged(box):
    box.announce("2026-11-30", "2026-12-01", "2026-12-03")
    assert box.run().returncode == 0
    assert box.judge_calls() == ["2026-11-30", "2026-12-01", "2026-12-03"]
    assert [(r[0], r[1]) for r in box.rows()] == [
        ("2026-11-30", "scout-judge"),
        ("2026-12-01", "scout-judge"),
        ("2026-12-03", "scout-judge"),
    ]
    for day in ("2026-11-30", "2026-12-01", "2026-12-03"):
        assert (box.record / f"work/{day}").is_dir()
        assert box.item(day)["state"] == "completed"


def test_days_already_judged_unannounced_or_out_of_the_window_are_left_alone(box):
    box.announce("2026-12-03", "2026-12-02", "2026-12-01", "2026-11-20")
    box.announce("2026-11-30", sent=False)  # fetched, not announced: the fetch's
    box.judged("2026-12-02")  # a row
    box.judged("2026-12-01", via="digest")  # a digest alone
    assert box.run().returncode == 0
    assert box.judge_calls() == ["2026-12-03"]  # 11-20 is past the 7-day window
    assert box.run("--bad").returncode == 2


def test_a_held_claim_skips_the_day(box):
    box.announce("2026-12-03")
    env = {**os.environ, "JOBQ_DIR": str(box.jobq_dir)}
    for cmd in (
        ["enqueue", "scout", "judge-2026-12-03", "--origin", "x", "--owner", "firstmate",
         "--class", "ops", "--acceptance", "a"],
        ["claim", "scout-judge-2026-12-03"],
    ):  # fmt: skip
        subprocess.run(
            ["python3", str(JOBQ), *cmd], env=env, check=True, capture_output=True
        )
    r = box.run()
    assert r.returncode == 0 and "held" in r.stderr
    assert box.judge_calls() == [] and box.rows() == []


def test_a_failed_day_is_retried_once_after_the_lease_then_given_up(box):
    box.announce("2026-12-03")
    box.mode("fail")
    r = box.run()
    assert r.returncode == 1 and "retrying" in r.stderr
    assert box.rows() == [] and box.judge_calls() == ["2026-12-03"]
    assert box.item("2026-12-03")["state"] == "working"
    # The claim's lease still holds: the next firing leaves the day alone.
    assert box.run().returncode == 0
    assert box.judge_calls() == ["2026-12-03"]
    # Past the lease the one retry runs; it fails too and the item is closed.
    box.expire_lease("2026-12-03")
    r = box.run()
    assert r.returncode == 1 and "failed twice" in r.stderr
    assert box.judge_calls() == ["2026-12-03"] * 2
    assert box.item("2026-12-03")["state"] == "failed"
    # Given up: no further judge, still no row; the publisher's rule shows it.
    assert box.run().returncode == 0
    assert box.judge_calls() == ["2026-12-03"] * 2 and box.rows() == []


def test_a_retry_that_succeeds_writes_the_day(box):
    box.announce("2026-12-03")
    box.mode("fail")
    assert box.run().returncode == 1
    box.mode("ok")
    box.expire_lease("2026-12-03")
    assert box.run().returncode == 0
    assert box.rows() == [["2026-12-03", "scout-judge", "judged 2"]]
    assert box.item("2026-12-03")["state"] == "completed"


def test_a_given_up_day_can_be_rerun_by_hand(box):
    box.announce("2026-12-03")
    box.mode("fail")
    box.run()
    box.expire_lease("2026-12-03")
    box.run()
    assert box.item("2026-12-03")["state"] == "failed"
    box.mode("ok")
    assert box.run("2026-12-03").returncode == 0
    assert box.rows() == [["2026-12-03", "scout-judge", "judged 2"]]
    assert box.item("2026-12-03")["state"] == "completed"


def test_one_failed_day_does_not_stop_the_others(box):
    box.announce("2026-12-01", "2026-12-03")
    # The first day's judge fails, the second succeeds.
    judge = box.tmp / "judge"
    judge.write_text(
        FAKE_JUDGE.replace(
            "mode=ok",
            'mode=ok; [[ "$day" == 2026-12-01 ]] && mode=fail',
        )
    )
    r = box.run()
    assert r.returncode == 1
    assert [row[0] for row in box.rows()] == ["2026-12-03"]
    assert box.item("2026-12-01")["state"] == "working"


def test_a_judge_that_leaves_no_files_or_hangs_is_a_failed_day(box):
    box.announce("2026-12-03")
    box.mode("empty")
    r = box.run()
    assert r.returncode == 1 and "no manifest.tsv" in r.stderr and box.rows() == []
    box.mode("slow")
    box.expire_lease("2026-12-03")
    r = box.run("2026-12-03", SCOUT_JUDGE_TIMEOUT="1")
    assert r.returncode == 1 and "timed out" in r.stderr and box.rows() == []


def test_a_day_with_nothing_worth_judging_still_gets_its_line(box):
    box.announce("2026-12-03")
    (box.tmp / "judge").write_text(
        FAKE_JUDGE.split("mkdir -p")[0]
        + 'mkdir -p "$work"; : > "$work/manifest.tsv"; echo "harness.judged: 0" > "$work/counts.txt"\n'
    )
    assert box.run().returncode == 0
    assert box.rows() == [["2026-12-03", "scout-judge", "judged 0"]]
    assert not (box.tmp / "inbox-calls").exists()  # nothing to file


def test_the_publishers_stalled_rule_clears_once_the_job_has_judged(box):
    box.announce("2026-12-02", "2026-12-03")
    for day in ("2026-12-02", "2026-12-03"):
        os.utime(box.cand / f"{day}.sent", (0, 0))  # announced long ago
    (box.record / "judged.tsv").touch()
    cfg = {"scout": {"idle_hours": 96, "judge_hours": 24}}
    env = {"FLEET_SCOUT_STATE": str(box.state), "FLEET_SCOUT_JUDGE": str(box.home)}
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        now = time.time()
        rows, _ = fleet_status.scout_judge_stalls(cfg, int(now))
        assert [r["id"] for r in rows] == ["2026-12-02", "2026-12-03"]
        assert box.run(SCOUT_JUDGE_DAYS="100000").returncode == 0
        rows, source = fleet_status.scout_judge_stalls(cfg, int(now))
        assert rows == [] and source["open"] == 0
    finally:
        for k, v in old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


def test_without_a_gateway_no_claim_is_made_and_the_run_fails(box, tmp_path):
    box.announce("2026-12-03")
    docker = tmp_path / "docker"
    docker.write_text("#!/usr/bin/env bash\nexit 0\n")  # docker ps: no container
    docker.chmod(0o755)
    r = box.run(SCOUT_JOBQ="", DOCKER=str(docker))
    assert r.returncode == 1 and "gateway is not running" in r.stderr
    assert box.judge_calls() == []


def test_needs_a_judging_home_and_a_day_shaped_argument(box):
    r = box.run(SCOUT_JUDGE_HOME="", FM_INBOX_HOME="")
    assert r.returncode == 2 and "SCOUT_JUDGE_HOME" in r.stderr
    assert box.run("tomorrow").returncode == 2


# --- the default judge ---------------------------------------------------------


def test_the_default_judge_hands_the_brief_and_the_days_paths_to_claude(tmp_path):
    home = tmp_path / "fm"
    brief = home / ".agents/skills/scout-pipeline/judge-brief.md"
    brief.parent.mkdir(parents=True)
    brief.write_text("# Judge brief\n")
    cands = tmp_path / "candidates/2026-12-03.txt"
    cands.parent.mkdir()
    cands.write_text("harness\tgh:a x y\n")
    claude = tmp_path / "claude"
    claude.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "$OUT"\n')
    claude.chmod(0o755)
    out = tmp_path / "argv"
    work = tmp_path / "work/2026-12-03"
    env = {
        **os.environ,
        "SCOUT_JUDGE_HOME": str(home),
        "SCOUT_CLAUDE": str(claude),
        "SCOUT_LENS_DIR": str(tmp_path / "vault/system/scout"),
        "OUT": str(out),
    }
    r = subprocess.run(
        ["bash", str(RUN), "2026-12-03", str(cands), str(work)],
        env=env,
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr
    argv = out.read_text().splitlines()
    text = "\n".join(argv)
    assert argv[0] == "-p"
    assert str(brief) in text and f"candidates path: {cands}" in text
    assert f"work dir: {work}" in text and "date: 2026-12-03" in text
    # Headless, bounded: no MCP, no project settings, no saved session.
    assert "--strict-mcp-config" in argv and "--no-session-persistence" in argv
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert argv[argv.index("--model") + 1] == "claude-sonnet-5-5"
    # Untrusted feed text in, so no shell or process execution for the run.
    start = argv.index("--allowed-tools") + 1
    tools = []
    for arg in argv[start:]:
        if arg.startswith("--"):
            break
        tools.append(arg)
    assert set(tools) == {
        "Read",
        "Write",
        "Edit",
        "Glob",
        "Grep",
        "WebFetch",
        "WebSearch",
    }
    assert work.is_dir()
    # No brief, no run.
    brief.unlink()
    r = subprocess.run(
        ["bash", str(RUN), "2026-12-03", str(cands), str(work)],
        env=env,
        capture_output=True,
        text=True,
    )
    assert r.returncode == 2 and "no judge brief" in r.stderr


# --- the timer and the installer -----------------------------------------------


@pytest.mark.skipif(
    shutil.which("systemd-analyze") is None, reason="needs systemd-analyze"
)
def test_timer_fires_at_forty_past_every_hour_london_time():
    timer = configparser.ConfigParser(strict=False, interpolation=None)
    timer.optionxform = str
    timer.read(TIMER)
    spec = timer["Timer"]["OnCalendar"]
    assert timer["Timer"]["Persistent"] == "true"
    out = subprocess.run(
        [
            "systemd-analyze",
            "calendar",
            "--iterations=3",
            "--base-time=2026-11-16 05:00:00 UTC",
            spec,
        ],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "TZ": "UTC"},
    ).stdout
    # The first firing is ten minutes after the 05:30 fetch, then hourly.
    assert re.findall(r"(?:Next elapse|Iteration #\d+): \w+ (\S+ \S+) UTC", out) == [
        "2026-11-16 05:40:00",
        "2026-11-16 06:40:00",
        "2026-11-16 07:40:00",
    ]


def test_installer_lays_down_the_judge_units_without_enabling_them(tmp_path):
    root = tmp_path / "root"
    calls = tmp_path / "calls"
    for name in ("apt-get", "systemctl"):
        p = tmp_path / name
        p.write_text(f'#!/usr/bin/env bash\necho "{name} $*" >> "{calls}"\n')
        p.chmod(0o755)
    r = subprocess.run(
        ["bash", str(INSTALLER)],
        env={
            **os.environ,
            "INSTALL_ROOT": str(root),
            "APT_GET": str(tmp_path / "apt-get"),
            "SYSTEMCTL": str(tmp_path / "systemctl"),
            "FM_INBOX_BIN": "/opt/fm/fm-inbox.sh",
            "FM_INBOX_HOME": "/home/x/fm",
            "SCOUT_USER": "scoutuser",
            "CLAUDE_BIN": "/home/x/.local/bin/claude",
        },
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr
    assert "enable" not in calls.read_text()
    unit = (root / "etc/systemd/system/lifekit-scout-judge.service").read_text()
    assert "__" not in unit and "User=scoutuser" in unit
    assert "SCOUT_CLAUDE=/home/x/.local/bin/claude" in unit
    assert "/home/x/fm/data/scout" in unit and "ProtectSystem=strict" in unit
    assert "scripts/scout/scout-judge.sh" in unit
    assert "-/home/x/fm/state" in unit
    assert (root / "home/x/fm/data/scout").is_dir()
    assert (root / "etc/systemd/system/lifekit-scout-judge.timer").is_file()
    if shutil.which("systemd-analyze"):
        v = subprocess.run(
            [
                "systemd-analyze",
                "verify",
                str(root / "etc/systemd/system/lifekit-scout-judge.service"),
                str(root / "etc/systemd/system/lifekit-scout-judge.timer"),
            ],
            capture_output=True,
            text=True,
        )
        ours = [
            ln
            for ln in (v.stdout + v.stderr).splitlines()
            if "lifekit-scout-judge" in ln
        ]
        assert v.returncode == 0 and ours == [], v.stdout + v.stderr


def test_installer_without_claude_code_skips_only_the_judge_units(tmp_path):
    root = tmp_path / "root"
    for name in ("apt-get", "systemctl", "su"):
        p = tmp_path / name
        p.write_text("#!/usr/bin/env bash\nexit 0\n")
        p.chmod(0o755)
    r = subprocess.run(
        ["bash", str(INSTALLER)],
        env={
            **os.environ,
            "INSTALL_ROOT": str(root),
            "APT_GET": str(tmp_path / "apt-get"),
            "SYSTEMCTL": str(tmp_path / "systemctl"),
            "SU": str(tmp_path / "su"),
            "FM_INBOX_BIN": "/opt/fm/fm-inbox.sh",
            "FM_INBOX_HOME": "/home/x/fm",
            "CLAUDE_BIN": "",
        },
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr
    assert "Claude Code not found" in r.stderr
    assert (root / "etc/systemd/system/lifekit-scout.service").is_file()
    assert not (root / "etc/systemd/system/lifekit-scout-judge.service").exists()
