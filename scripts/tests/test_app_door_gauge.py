"""The app-door section of scripts/host-gauge/lifekit-gauges.sh, run through the real
collector against a stand-in `infinitary-axi` that answers in the launcher's own
shapes: the Inbox's receipts page, its NO_CHANNEL texts when the app is closed or
its curl gets no answer, and a refusal.

Intent: on a busy box the Infinitary app kept running while its local door stopped
answering for over 11 hours (2026-12-24); every hand-off spooled and nothing paged
until intake-spool-stuck, 6 hours in. The door's answer time is now a gauge, and
a run of unanswered reads is dated from its first read, which the
app-door-unanswered rule (test_app_door_alert.py) pages on after 10 minutes.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest
from test_kit_relay import write_exec

REPO = Path(__file__).resolve().parents[2]
COLLECTOR = REPO / "scripts/host-gauge/lifekit-gauges.sh"
FILE = "lifekit_app_door.prom"
ANSWER = "lifekit_app_door_answer_seconds"
SINCE = "lifekit_app_door_unanswered_since_timestamp_seconds"

# The launcher's answers, word for word from Infinitary 0.8.20's
# resources/axi-bin/infinitary-axi (the person's branch): the app closed (no door
# files), its curl failing (here the 120-second limit passing with nothing back),
# and the door's own refusal while the Inbox is off. "on" is the receipts page
# the Inbox answers for a cursor past its end. AXI_MODE names the file holding
# which answer to give; each call's arguments go to the CALLS file.
FAKE_AXI = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "$CALLS"
case "$(cat "$AXI_MODE")" in
  on) echo '{"receipts":[],"cursor":2147483647,"more":false}' ;;
  closed)
    printf 'error: Infinitary is not open, so infinitary-axi cannot reach it\ncode: NO_CHANNEL\nhelp[1]: Open Infinitary, then run infinitary-axi again\n'
    exit 1 ;;
  no-answer)
    printf 'error: infinitary-axi could not reach Infinitary: curl: (28) Operation timed out after 120002 milliseconds with 0 bytes received\ncode: NO_CHANNEL\n'
    exit 1 ;;
  hangs) sleep 30 ;;
  off)
    printf 'error: infinitary-axi is off in Settings \xe2\x86\x92 Integrations.\ncode: REFUSED\nhelp[1]: Turn it on in Settings \xe2\x86\x92 Integrations\n'
    exit 1 ;;
esac
"""


@pytest.fixture
def door(tmp_path):
    out, mode_file, calls = tmp_path / "out", tmp_path / "axi-mode", tmp_path / "calls"
    out.mkdir()
    axi = write_exec(tmp_path / "infinitary-axi", FAKE_AXI)
    # The unit's environment, not this shell's: no INFINITARY_AXI_KEY, which a shell
    # the app starts for its agents carries and the section refuses.
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "INFINITARY_AXI": str(axi),
        "AXI_MODE": str(mode_file),
        "CALLS": str(calls),
    }

    def run(mode: str, expect: int = 0, **extra: str) -> subprocess.CompletedProcess:
        mode_file.write_text(mode)
        proc = subprocess.run(
            ["bash", str(COLLECTOR), "--only", "app-door", str(out)],
            env={**env, **extra},
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == expect, proc.stderr
        return proc

    def read() -> dict[str, float]:
        lines = (out / FILE).read_text().splitlines()
        return {
            name: float(value)
            for name, value in (ln.split() for ln in lines if not ln.startswith("#"))
        }

    return run, read, calls, out


def test_an_answer_is_timed_and_dates_nothing(door):
    run, read, calls, _ = door
    run("on")
    reading = read()
    assert set(reading) == {ANSWER}
    assert 0 < reading[ANSWER] < 15
    # One read that changes nothing: a receipts page past the end of the Inbox.
    assert calls.read_text() == "receipts --after 2147483647 --json\n"


@pytest.mark.parametrize(
    ("mode", "reason"),
    [
        ("closed", "Infinitary is not open"),
        ("no-answer", "Operation timed out after 120002 milliseconds"),
    ],
)
def test_no_channel_dates_the_first_unanswered_read(door, mode, reason):
    run, read, _, _ = door
    before = int(time.time())
    proc = run(mode)
    after = int(time.time())
    assert before <= read()[SINCE] <= after
    assert "lifekit-gauges: app-door: the door did not answer: error:" in proc.stderr
    assert reason in proc.stderr


def test_a_read_past_the_limit_is_unanswered_and_waited_the_limit(door):
    run, read, _, _ = door
    proc = run("hangs", APP_DOOR_TIMEOUT="1")
    assert "the door did not answer: no answer within 1s" in proc.stderr
    reading = read()
    assert SINCE in reading
    # Stopped at the 1-second limit, well before the 30-second answer.
    assert 1 <= reading[ANSWER] < 6


def test_unanswered_reads_in_a_row_keep_the_first_ones_date(door):
    run, read, _, _ = door
    run("closed")
    first = read()[SINCE]
    time.sleep(1.1)
    run("no-answer")
    assert read()[SINCE] == first


def test_an_answer_ends_the_run_of_unanswered_reads(door):
    run, read, _, _ = door
    run("closed")
    run("on")
    assert SINCE not in read()
    run("closed")
    time.sleep(1.1)
    second = read()[SINCE]
    run("on")
    run("closed")
    # A new run of unanswered reads is dated afresh, not from an earlier one.
    assert read()[SINCE] > second


def test_a_refusal_is_the_door_answering(door):
    run, read, _, _ = door
    run("off")
    assert SINCE not in read()


def test_a_shell_the_app_started_fails_the_section_and_keeps_the_file(door):
    run, _, calls, out = door
    run("closed")
    kept = (out / FILE).read_text()
    proc = run("on", expect=1, INFINITARY_AXI_KEY="a key the app set")
    assert "a shell the Infinitary app started cannot read its door" in proc.stderr
    assert (out / FILE).read_text() == kept
    assert calls.read_text().count("\n") == 1


def test_no_launcher_fails_the_section_and_writes_nothing(door, tmp_path):
    run, _, _, out = door
    proc = run("on", expect=1, INFINITARY_AXI=str(tmp_path / "missing"))
    assert "no infinitary-axi at" in proc.stderr
    assert not (out / FILE).exists()
