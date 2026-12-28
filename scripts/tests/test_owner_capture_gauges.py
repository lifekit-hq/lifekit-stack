"""The unrouted and intake-spool sections of scripts/host-gauge/lifekit-gauges.sh,
run against the real writers of what they read: the daily unrouted check's state
file as scripts/unrouted/unrouted.py writes it, and the intake door's spool as its
own file() fills it and its spool.mjs counts it.

Intent: once the fleet publisher's stalled list stopped, the unrouted check's
26-hour dead-man and the intake spool's 6-hour age raise a Grafana alert again,
so a stuck owner capture is not silent. A source the gauge cannot read keeps the
previous file and is never written as empty. The rules' own thresholds and their
route to Telegram are in test_alert_rules.py.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import test_intake_door
from test_intake_door import item as intake_item
from test_intake_door import needs_node, spool_dir, step
from test_kit_relay import write_exec

# pytest finds a fixture by its name in the module: the intake door's relay, so
# the spool tests spool through the door's own file().
relay = test_intake_door.relay

REPO = Path(__file__).resolve().parents[2]
COLLECTOR = REPO / "scripts/host-gauge/lifekit-gauges.sh"
UNROUTED = REPO / "scripts/unrouted/unrouted.py"
PLUGIN = REPO / "compose/openclaw-gateway/plugins/intake-door"

# The ran_at a real run of the check recorded after it processed 2026-12-19.
RAN_AT = 1797737623

# docker as the production gateway answers it. ps: the one labelled gateway
# container (scripts/lib/openclaw-gateway.sh). exec: the gateway's
# /home/node/.openclaw is the host's /srv/openclaw/config (openclaw compose
# mount), where ensure-intake-door.sh installs the plugin, so the CLI path maps to
# the repo's plugin directory and runs there under node.
FAKE_DOCKER = r"""#!/usr/bin/env bash
case "$1" in
  ps)
    case "$DOCKER_TEST_MODE" in
      down) echo "Cannot connect to the Docker daemon at unix:///var/run/docker.sock." >&2; exit 1 ;;
      stopped) exit 0 ;;
    esac
    echo 09e4c10841ca ;;
  exec)
    [[ "$2" == 09e4c10841ca && "$3" == node ]] || { echo "unexpected exec: $*" >&2; exit 2; }
    cli="${4/#\/home\/node\/.openclaw\/extensions\/intake-door/$PLUGIN_DIR}"
    [[ "$DOCKER_TEST_MODE" == no-plugin ]] && cli="${4/#\/home\/node\/.openclaw\/extensions/$PLUGIN_DIR/missing}"
    # A door whose count answer moved on to a schema this gauge does not know.
    [[ "$DOCKER_TEST_MODE" == next-schema ]] && {
      echo '{"schema":"intake-spool-count.v2","pending":1,"oldest_epoch":1797710400}'; exit 0; }
    shift 3
    exec node "$cli" "${@:2}" ;;
esac
"""


@pytest.fixture
def gauge(tmp_path):
    bindir, out = tmp_path / "gauge-bin", tmp_path / "gauge-out"
    bindir.mkdir()
    out.mkdir()
    write_exec(bindir / "docker", FAKE_DOCKER)
    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "PLUGIN_DIR": str(PLUGIN),
        "UNROUTED_STATE": str(tmp_path / "unrouted"),
        "INTAKE_DOOR_SPOOL": str(tmp_path / "spool"),
    }

    def run(section, expect=0, **extra):
        proc = subprocess.run(
            ["bash", str(COLLECTOR), "--only", section, str(out)],
            env={**env, **extra},
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == expect, proc.stderr
        return proc

    return run, out, tmp_path


def series(path: Path) -> list[str]:
    return [ln for ln in path.read_text().splitlines() if ln and not ln.startswith("#")]


def check_ran(state: Path, now: int, last_day: str = "2026-12-19") -> None:
    """The check's own run on a day it has already processed: it reads no chat and
    records the run's time as ran_at and, as it exits 0, ok_at."""
    state.mkdir()
    (state / "unrouted.json").write_text(
        f'{{"schema": "lifekit-unrouted.v1", "last_day": "{last_day}"}}\n'
    )
    proc = subprocess.run(
        [sys.executable, str(UNROUTED), "--state", str(state), "--now", str(now)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_the_unrouted_gauge_is_the_last_run_the_check_recorded(gauge):
    run, out, tmp = gauge
    check_ran(tmp / "unrouted", RAN_AT)
    run("unrouted")
    assert series(out / "lifekit_unrouted.prom") == [
        "lifekit_unrouted_last_run_timestamp_seconds 1797737623"
    ]


def test_a_run_that_exits_1_leaves_the_gauge_at_the_last_clean_run(gauge):
    # Intent (a failed host check pages): a check timer whose run fails pages
    # like one that never ran, so a failed run must not move the time
    # unrouted-check-stale ages.
    # The failing run is the box's of 2026-12-28: "extraction failed (model
    # exit 1)" on a day with the owner's conversations.
    run, out, tmp = gauge
    clean = 1795568400  # 2026-11-25T01:00:00Z: 2026-11-24 is already checked
    check_ran(tmp / "unrouted", clean, last_day="2026-11-24")
    failed = subprocess.run(
        [
            sys.executable, str(UNROUTED), "--state", str(tmp / "unrouted"),
            "--chats", str(REPO / "scripts/tests/fixtures/unrouted/chats.jsonl"),
            "--now", str(clean + 86400),
        ],
        env={**os.environ, "UNROUTED_MODEL_CMD": "false", "UNROUTED_AXI": "false",
             "UNROUTED_DOOR_CMD": "false"},
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert failed.returncode == 1 and "extraction failed" in failed.stderr
    run("unrouted")
    assert series(out / "lifekit_unrouted.prom") == [
        "lifekit_unrouted_last_run_timestamp_seconds 1795568400"
    ]


def test_a_check_that_never_ran_counts_from_its_installed_state_directory(gauge):
    run, out, tmp = gauge
    (tmp / "unrouted").mkdir()  # what install-unrouted.sh leaves before a first run
    os.utime(tmp / "unrouted", (1797600000, 1797600000))
    run("unrouted")
    assert series(out / "lifekit_unrouted.prom") == [
        "lifekit_unrouted_installed_timestamp_seconds 1797600000"
    ]


def test_a_box_without_the_check_writes_no_unrouted_series(gauge):
    run, out, _ = gauge
    run("unrouted")
    assert series(out / "lifekit_unrouted.prom") == []


def test_a_torn_state_file_keeps_the_last_good_run(gauge):
    run, out, tmp = gauge
    check_ran(tmp / "unrouted", RAN_AT)
    run("unrouted")
    before = (out / "lifekit_unrouted.prom").read_text()
    state = tmp / "unrouted/unrouted.json"
    text = state.read_text()
    state.write_text(text[: len(text) // 2])
    proc = run("unrouted", expect=1)
    assert "unrouted:" in proc.stderr
    assert (out / "lifekit_unrouted.prom").read_text() == before


@needs_node
def test_the_spool_gauge_is_when_the_oldest_waiting_hand_off_was_spooled(gauge, relay):
    run, out, _ = gauge
    for now, fp in (
        ("2026-12-20T01:00:00Z", "late"),
        ("2026-12-19T20:00:00Z", "early"),
    ):
        got = step(relay, "file", ssh_mode="unreachable", now=now,
                   params=intake_item("lifekit-stack", fp=fp), agent="kit")  # fmt: skip
        assert got["spooled"] is True
    run("intake-spool", INTAKE_DOOR_SPOOL=str(spool_dir(relay)))
    # 2026-12-19T20:00:00Z, the earlier of the two hand-offs.
    assert series(out / "lifekit_intake_spool.prom") == [
        "lifekit_intake_spool_oldest_timestamp_seconds 1797710400"
    ]


@needs_node
def test_an_empty_spool_writes_no_spool_series(gauge):
    run, out, _ = gauge
    run("intake-spool")
    assert series(out / "lifekit_intake_spool.prom") == []


@needs_node
@pytest.mark.parametrize(
    ("mode", "says"),
    [
        ("down", "docker ps failed"),
        ("stopped", "no running openclaw-gateway container"),
        ("no-plugin", "spool.mjs count failed"),
        ("next-schema", "not an intake spool count"),
    ],
)
def test_a_spool_that_cannot_be_read_keeps_the_previous_file(gauge, relay, mode, says):
    run, out, _ = gauge
    spool = {"INTAKE_DOOR_SPOOL": str(spool_dir(relay))}
    step(relay, "file", ssh_mode="unreachable", now="2026-12-19T20:00:00Z",
         params=intake_item("lifekit-stack"), agent="kit")  # fmt: skip
    run("intake-spool", **spool)
    before = (out / "lifekit_intake_spool.prom").read_text()
    assert "lifekit_intake_spool_oldest_timestamp_seconds 1797710400" in before
    proc = run("intake-spool", expect=1, DOCKER_TEST_MODE=mode, **spool)
    assert says in proc.stderr
    assert (out / "lifekit_intake_spool.prom").read_text() == before
