"""The needs-you mail reader's inbox query comes from its trigger, not the model.

Intent (the bug this fixes): the reader's 08:45 run searches 'in:inbox
newer_than:16h' and its 16:45 run 'in:inbox newer_than:8h', so the morning digest
covers the night's mail. The prompt used to leave that choice to the model, which
searched 8 hours on 15 of 47 runs at 08:45 (1 November to 26 December 2026). The
row's trigger, scripts/mail-reader-gate/query.js, now appends the query on every
run and the prompt has the model copy it (docs/runbook.md, "The mail reader's
inbox query").

OpenClaw runs trigger scripts in QuickJS, which has no Intl and keeps local time at
UTC. Here the script runs in node with Intl removed and a local time zone that is
not UTC, so a script that leaned on either fails.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import test_cron_reconcile as rc

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/mail-reader-gate/query.js"
DUBLIN = ZoneInfo("Europe/Dublin")
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="no node")

# Runs the script as OpenClaw does, the body of an async function, once per instant.
RUNNER = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8");
const instants = JSON.parse(process.argv[2]);
delete globalThis.Intl;
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
(async () => {
  const out = [];
  for (const at of instants) {
    Date.now = () => at;
    out.push(await new AsyncFunction(src)());
  }
  process.stdout.write(JSON.stringify(out));
})();
"""


def run_at(*instants: datetime) -> list[dict]:
    r = subprocess.run(
        [
            "node",
            "-e",
            RUNNER,
            str(SCRIPT),
            json.dumps([int(i.timestamp() * 1000) for i in instants]),
        ],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "TZ": "Pacific/Auckland"},
    )
    return json.loads(r.stdout)


def dublin(*args: int) -> datetime:
    return datetime(*args, tzinfo=DUBLIN)


def load_door():
    spec = importlib.util.spec_from_file_location(
        "door_window", REPO / "skills/doc-door/door.py"
    )
    door = importlib.util.module_from_spec(spec)
    sys.modules["door_window"] = door
    spec.loader.exec_module(door)
    return door


@needs_node
@pytest.mark.parametrize(
    "slot,query",
    [
        # The row's two runs (cron 45 8,16, Europe/Dublin) in winter time (UTC)...
        (dublin(2026, 12, 28, 8, 45), "in:inbox newer_than:16h"),
        (dublin(2026, 12, 28, 16, 45), "in:inbox newer_than:8h"),
        # ...and in summer time (UTC+1), when 08:45 in Dublin is 07:45 UTC.
        (dublin(2027, 7, 5, 8, 45), "in:inbox newer_than:16h"),
        (dublin(2027, 7, 5, 16, 45), "in:inbox newer_than:8h"),
    ],
)
def test_the_morning_run_gets_16_hours_and_the_evening_run_8(slot, query):
    assert run_at(slot) == [
        {"fire": True, "message": f"Inbox query for this run: '{query}'"}
    ]


@needs_node
def test_the_query_turns_at_noon_in_dublin_through_both_clock_changes():
    # Every 15 minutes over the days around 2027's two clock changes (28 March and
    # 31 October, at 01:00 UTC) and a winter and a summer day; Python's tz database
    # says what hour it is in Dublin.
    days = [(2027, 1, 14), (2027, 3, 27), (2027, 3, 28), (2027, 3, 29)]
    days += [(2027, 7, 5), (2027, 10, 30), (2027, 10, 31), (2027, 11, 1)]
    instants = [
        datetime(*d, tzinfo=timezone.utc) + timedelta(minutes=15 * k)
        for d in days
        for k in range(96)
    ]
    got = [r["message"] for r in run_at(*instants)]
    want = [
        f"Inbox query for this run: 'in:inbox newer_than:"
        f"{16 if i.astimezone(DUBLIN).hour < 12 else 8}h'"
        for i in instants
    ]
    wrong = [(i.isoformat(), g) for i, g, w in zip(instants, got, want) if g != w]
    assert not wrong, wrong[:5]


@needs_node
def test_the_mail_gate_door_py_searches_the_same_window():
    # door.py mail-check, the gate written for this row (mail.js), searches the
    # reader's window: it must be the one the trigger hands the reader.
    door = load_door()
    instants = [
        datetime(2027, m, 1, tzinfo=timezone.utc) + timedelta(hours=h)
        for m in (1, 3, 4, 10, 11)
        for h in range(0, 24 * 31, 1)
    ]
    got = [r["message"] for r in run_at(*instants)]
    want = [
        f"Inbox query for this run: '{door.mail_window_query(i)}'" for i in instants
    ]
    assert got == want


@needs_node
def test_the_row_runs_the_trigger_and_its_prompt_copies_the_line_it_writes(tmp_path):
    box = rc.Box(tmp_path, manifest=None)
    box.run("apply")
    row = box.jobs()["needs-you-mail-reader"]
    installed = box.state / "gates/needs-you-mail-reader/query.js"
    assert installed.read_text() == SCRIPT.read_text()
    assert row["trigger"]["script"] == SCRIPT.read_text()
    (line,) = run_at(dublin(2026, 12, 28, 8, 45))
    label = line["message"].split(" '", 1)[0]
    assert (
        f"the line '{label}' below gives, copied exactly" in row["payload"]["message"]
    )
