"""The ledger-pulse gate (scripts/finance-pulse-gate): pulse_gate.py against a
fake finance-sentry MCP server, and gate.js against canned pulse_gate.py output."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fakeserver import serve, stop

GATE = Path(__file__).resolve().parents[2] / "scripts/finance-pulse-gate"
CHECKLIST = Path(__file__).resolve().parents[2] / "scripts/finance-pulse.md"
TOKEN = "t0k3n"
# 15:20 Europe/Dublin in November (UTC+0) - one of the two non-morning pulse runs.
AFTERNOON = "2026-11-17T15:20:00Z"
MORNING = "2026-11-17T09:20:00Z"
SUNDAY_MORNING = "2026-11-22T09:20:00Z"
NOW = datetime(2026, 11, 17, 15, 20, tzinfo=timezone.utc)


def ago(hours: float) -> str:
    return (NOW - timedelta(hours=hours)).isoformat().replace("+00:00", "Z")


class FakeMcp(BaseHTTPRequestHandler):
    events: list = []
    health: list = []
    report: list = []
    accounts: list = []
    sse = False
    calls: list = []
    sessions = 0
    # The methods or tools that never answer, until the test ends.
    stalled: set = set()
    release = threading.Event()
    # Set, every tools/call waits here for the other gate read before answering.
    together: threading.Barrier | None = None

    def log_message(self, *a):  # quiet
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            self.send_response(401)
            self.end_headers()
            return
        method = body.get("method")
        if "id" not in body:  # a notification
            self.send_response(202)
            self.end_headers()
            return
        name = body["params"]["name"] if method == "tools/call" else method
        if name in self.stalled:
            self.release.wait()
            return
        if method == "initialize":
            type(self).sessions += 1
            result = {"protocolVersion": "2025-03-26", "capabilities": {}}
        else:
            type(self).calls.append((name, body["params"]["arguments"]))
            if self.together is not None:
                try:
                    self.together.wait()
                except threading.BrokenBarrierError:
                    self.send_response(500)
                    self.end_headers()
                    return
            value = {
                "get_pending_companion_events": {
                    "events": self.events,
                    "mode": "scan",
                },
                "get_sync_health": self.health,
                "get_cashflow_report": self.report,
                "get_account_summary": self.accounts,
            }[name]
            result = {"content": [{"type": "text", "text": json.dumps(value)}]}
        payload = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result})
        if self.sse:
            out, ctype = f"event: message\ndata: {payload}\n\n", "text/event-stream"
        else:
            out, ctype = payload, "application/json"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.end_headers()
        self.wfile.write(out.encode())


@pytest.fixture
def mcp():
    FakeMcp.events, FakeMcp.health, FakeMcp.sse, FakeMcp.calls = [], [], False, []
    FakeMcp.report, FakeMcp.accounts = [], []
    FakeMcp.sessions, FakeMcp.stalled, FakeMcp.together = 0, set(), None
    FakeMcp.release = threading.Event()
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeMcp)
    serve(server)
    yield f"http://127.0.0.1:{server.server_port}/"
    FakeMcp.release.set()
    stop(server)


def check(url, now=AFTERNOON, token=TOKEN, command="check", budget=None):
    env = {
        **os.environ,
        "FINANCE_SENTRY_MCP_URL": url,
        "FINANCE_SENTRY_MCP_TOKEN": token,
        "PULSE_GATE_NOW": now,
    }
    if budget is not None:
        env["PULSE_GATE_READ_BUDGET"] = str(budget)
    r = subprocess.run(
        [sys.executable, "-I", str(GATE / "pulse_gate.py"), command],
        env=env,
        capture_output=True,
        text=True,
    )
    return r.returncode, r.stdout.strip()


def provider(name, hours, **extra):
    return {"provider": name, "lastSyncAt": ago(hours), "status": "ok", **extra}


def test_empty_case_does_not_wake(mcp):
    FakeMcp.health = [provider("Monobank", 2), provider("IBKR", 5)]
    assert check(mcp) == (0, "PULSE idle")
    assert (
        "get_pending_companion_events",
        {"includeHeldForDigest": True, "heldOverrideReason": "ledger-pulse gate check"},
    ) in FakeMcp.calls


def test_pending_events_wake(mcp):
    FakeMcp.events = [{"id": "e1", "kind": "NewsCluster"}]
    FakeMcp.health = [provider("Monobank", 2)]
    code, out = check(mcp)
    assert code == 0
    assert out.splitlines() == ["PULSE wake", "1 pending companion event(s)"]


def test_a_stale_provider_wakes_but_a_data_source_or_never_synced_does_not(mcp):
    FakeMcp.health = [
        provider("sec-edgar", 200, kind="data_source"),
        {"provider": "Revolut X", "lastSyncAt": None, "status": "never_synced"},
        provider("Binance", 25),
    ]
    code, out = check(mcp)
    assert code == 0
    assert out.splitlines() == ["PULSE wake", "provider sync older than 24h: Binance"]
    FakeMcp.health = [provider("Binance", 23)]
    assert check(mcp) == (0, "PULSE idle")


def test_morning_slot_wakes_without_asking_finance_sentry(mcp):
    for now in (MORNING, SUNDAY_MORNING):
        code, out = check(mcp, now=now)
        assert code == 0 and out.startswith("PULSE wake")
    assert FakeMcp.calls == []
    # 09:23 is past the gate's 09:22 cutoff.
    assert check(mcp, now="2026-11-17T09:23:00Z") == (0, "PULSE idle")


# Intent (the clock-branch rule, docs/runbook.md "The payload is stateless"): the
# checklist's weekly digest (step 6) and coverage-memo step (7) run on a slot the
# gate names in its wake reason, never on the model's reading of the clock. The
# words each step waits for are read from the checklist, so a rename on either
# side fails here.
def slot_words() -> dict[str, str]:
    found = re.findall(
        r"^(\d)\. Only when the gate wake reason holds '([^']+)'",
        CHECKLIST.read_text(),
        re.M,
    )
    return {"digest": dict(found)["6"], "coverage": dict(found)["7"]}


def named_slots(out: str) -> set[str]:
    head, *reasons = out.splitlines()
    assert head == "PULSE wake", out
    words = slot_words()
    return {s for s, w in words.items() for r in reasons if r.startswith(w)}


def test_the_wake_reason_names_the_slot_steps_6_and_7_run_on(mcp):
    FakeMcp.events = [{"id": "e1", "kind": "NewsCluster"}]
    assert named_slots(check(mcp, now=SUNDAY_MORNING)[1]) == {"digest", "coverage"}
    assert named_slots(check(mcp, now=MORNING)[1]) == {"coverage"}
    # Sunday's 15:20 and 21:20 runs wake on the pending event alone.
    for later in ("2026-11-22T15:20:00Z", "2026-11-22T21:20:00Z"):
        assert named_slots(check(mcp, now=later)[1]) == set()


def test_morning_cutoff_follows_dublin_summer_time(mcp):
    # 08:20Z in July is 09:20 in Dublin (UTC+1); 09:20Z is 10:20 there.
    assert check(mcp, now="2026-07-14T08:20:00Z")[1].startswith("PULSE wake")
    assert check(mcp, now="2026-07-14T09:20:00Z") == (0, "PULSE idle")


def month(period, outflow, essential, gap=False):
    return {
        "period": period,
        "inflow": 6000.0,
        "outflow": outflow,
        "net": 6000.0 - outflow,
        "transactionCount": 0,
        "coverageGap": gap,
        "essentialOutflow": essential,
        "otherOutflow": round(outflow - essential, 2),
    }


# Intent (the payday step's goal): the cash-buffer target is 3 months of
# essential outflow (the vault's finance page) from finance-sentry's cashflow
# report, and progress is the savings balance. A gap month is missing spend and
# the running month is unfinished.
REPORT = [
    month("2026-04", 3100.5, 1350.0),
    month("2026-05", 5100.25, 1480.4),
    month("2026-06", 4600.75, 1420.0),
    month("2026-07", 5200.0, 1510.25),
    month("2026-08", 900.0, 310.0, gap=True),
    month("2026-12", 1200.0, 820.0),
]
TARGET = (
    "Cash buffer: target about USD 4,441 (3 x median monthly essential outflow "
    "of May 2026, Jun 2026, Jul 2026; a floor, as finance-sentry counts only the "
    "recurring costs it has detected)."
)
CURRENT = {
    "accountId": "0b5e0c1a-7f3d-4c1e-9a55-3f2d8e6b1c47",
    "name": "Current Account",
    "provider": "truelayer",
    "currency": "EUR",
    "balance": 1840.12,
    "isCash": True,
    "accountType": "checking",
    "accountNumberLast4": "4821",
}
CRYPTO = {
    "accountId": "BTC",
    "name": "BTC",
    "provider": "binance",
    "currency": "USD",
    "balance": 950.0,
    "isCash": False,
    "accountType": None,
    "accountNumberLast4": None,
}


def savings(currency, balance):
    return {
        "accountId": "9d2f4b7e-1c8a-4e3b-b6d0-5a7c2e9f3b18",
        "name": "Savings Account",
        "provider": "truelayer",
        "currency": currency,
        "balance": balance,
        "isCash": True,
        "accountType": "savings",
        "accountNumberLast4": "5678",
    }


ACCOUNTS = [CURRENT, savings("USD", 2665.0), CRYPTO]
LINE = f"{TARGET} Progress: USD 2,665 in Savings Account ...5678, 60% of target."
# Thursday, the last day of December.
PAYDAY = "2026-12-31T09:20:00Z"


def test_payday_prints_the_line_from_the_cashflow_report(mcp):
    FakeMcp.report, FakeMcp.accounts = REPORT, ACCOUNTS
    assert check(mcp, now="2026-12-21T15:20:00Z", command="payday") == (0, LINE)
    assert sorted(FakeMcp.calls) == [
        ("get_account_summary", {}),
        ("get_cashflow_report", {"fromDate": "2025-12-20"}),
    ]


def test_a_savings_balance_in_another_currency_gets_no_share_of_the_target(mcp):
    FakeMcp.report = REPORT
    FakeMcp.accounts = [CURRENT, savings("EUR", 4200.0)]
    assert check(mcp, now=PAYDAY, command="payday") == (
        0,
        f"{TARGET} Progress: EUR 4,200 in Savings Account ...5678.",
    )


def test_too_few_complete_months_give_no_target(mcp):
    FakeMcp.report = [m for m in REPORT if m["period"] >= "2026-06"]
    FakeMcp.accounts = [CURRENT, CRYPTO]
    assert check(mcp, now=PAYDAY, command="payday") == (
        0,
        "Cash buffer: no target yet, 2 of 3 complete months of spend in "
        "finance-sentry. Progress: finance-sentry lists no savings account.",
    )


def test_the_morning_run_of_the_last_working_day_carries_the_line(mcp):
    FakeMcp.report, FakeMcp.accounts = REPORT, ACCOUNTS
    code, out = check(mcp, now=PAYDAY)
    assert code == 0
    assert out.splitlines()[2:] == [f"payday: {LINE}"]
    # October 2026 ends on a Saturday: Friday the 30th is payday.
    assert "payday: " in check(mcp, now="2026-10-30T09:20:00Z")[1]


def test_other_runs_neither_carry_the_line_nor_read_the_report(mcp):
    FakeMcp.report, FakeMcp.accounts = REPORT, ACCOUNTS
    for now in ("2026-12-30T09:20:00Z", "2026-10-31T09:20:00Z"):
        assert "payday" not in check(mcp, now=now)[1]
    # Payday's later runs stay as they were: the line goes out once.
    assert check(mcp, now="2026-12-31T15:20:00Z") == (0, "PULSE idle")
    called = [name for name, _ in FakeMcp.calls]
    assert "get_cashflow_report" not in called
    assert "get_account_summary" not in called


def test_an_unreadable_report_keeps_the_payday_morning_pulse(mcp):
    FakeMcp.report = {"status": "error"}
    code, out = check(mcp, now=PAYDAY)
    assert code == 0
    assert out.splitlines()[0] == "PULSE wake"
    assert out.splitlines()[2] == (
        "payday: Cash buffer: figure unavailable "
        "(get_cashflow_report answered in an unknown shape)."
    )
    assert check(mcp, now=PAYDAY, command="payday")[0] == 1


# Intent: the trigger ends inside its 30 s whatever finance-sentry's speed. In
# December 2026 three evening runs timed out while the gate still waited on
# finance-sentry (docs/runbook.md, "When a ledger-pulse run times out"). A read
# still unanswered when the budget runs out wakes the run, whose agent reads
# finance-sentry itself, and keeps every reason the gate could read.
@pytest.mark.parametrize(
    "stalled,want",
    [
        (
            {"get_sync_health"},
            [
                "PULSE wake",
                "1 pending companion event(s)",
                "finance-sentry did not answer within 1 s: get_sync_health",
            ],
        ),
        (
            {"initialize"},
            [
                "PULSE wake",
                "finance-sentry did not answer within 1 s: "
                "get_pending_companion_events, get_sync_health",
            ],
        ),
    ],
)
def test_a_read_past_the_budget_wakes_the_run_in_time(mcp, stalled, want):
    FakeMcp.events, FakeMcp.stalled = [{"id": "e1"}], stalled
    started = time.monotonic()
    code, out = check(mcp, budget=1)
    # Python's start and exit on a loaded runner; the old gate waited 20 s.
    assert time.monotonic() - started < 1 + 4
    assert (code, out.splitlines()) == (0, want)


def test_the_payday_figure_past_the_budget_keeps_the_morning_pulse(mcp):
    FakeMcp.report, FakeMcp.stalled = REPORT, {"get_account_summary"}
    started = time.monotonic()
    code, out = check(mcp, now=PAYDAY, budget=1)
    assert time.monotonic() - started < 1 + 4
    assert code == 0 and out.splitlines()[0] == "PULSE wake"
    assert out.splitlines()[2] == (
        "payday: Cash buffer: figure unavailable "
        "(finance-sentry did not answer within 1 s: get_account_summary)."
    )


# Three of December's timeouts spent their time in two finance-sentry sessions
# read one after the other: the reads now share one session and run at once, so
# the gate waits only for the slower one.
def test_the_two_reads_share_one_session_and_run_at_once(mcp):
    FakeMcp.together = threading.Barrier(2, timeout=3)
    assert check(mcp, budget=10) == (0, "PULSE idle")
    assert FakeMcp.sessions == 1


def test_sse_answers_are_read(mcp):
    FakeMcp.sse = True
    FakeMcp.events = [{"id": "e1"}]
    assert check(mcp)[1].startswith("PULSE wake")


def test_faults_are_reported_not_silenced(mcp):
    code, out = check(mcp, token="wrong")
    assert code == 1 and out == "PULSE fault: finance-sentry MCP answered HTTP 401"
    code, out = check("http://127.0.0.1:1/")
    assert code == 1 and out.startswith("PULSE fault: finance-sentry MCP unreachable")
    assert check(mcp, token="")[1] == "PULSE fault: FINANCE_SENTRY_MCP_TOKEN is not set"


GATE_RUNNER = r"""
const fs = require("fs");
const src = fs.readFileSync(process.argv[1], "utf8");
const answers = JSON.parse(process.argv[2]);
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const exec = async ({ command }) => {
  process.stderr.write(command + "\n");
  const a = answers[command];
  if (a && a.throw) throw new Error(a.throw);
  return { aggregated: a ?? "" };
};
new AsyncFunction("exec", src)(exec).then(
  (r) => process.stdout.write(JSON.stringify(r)),
  (e) => { process.stdout.write("THROW " + e.message); },
);
"""
CHECK_CMD = "python3 /home/node/.openclaw/gates/ledger-pulse/pulse_gate.py check"
WATCH_CMD = "python3 /home/node/.openclaw/gates/watch-list/watch.py"
WAKE = "PULSE wake\n2 pending companion event(s)\nprovider sync older than 24h: X\n"
REASON = (
    "Gate wake reason: 2 pending companion event(s); provider sync older than 24h: X"
)


def gate(answers: dict) -> tuple[object, list[str]]:
    r = subprocess.run(
        ["node", "-e", GATE_RUNNER, str(GATE / "gate.js"), json.dumps(answers)],
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(r.stdout) if r.stdout.startswith("{") else r.stdout
    return out, r.stderr.splitlines()


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize(
    "out,want,ran",
    [
        ("PULSE idle\n", {"fire": False}, [CHECK_CMD]),
        (WAKE, {"fire": True, "message": REASON}, [CHECK_CMD, WATCH_CMD]),
        ("PULSE wake\n", "THROW pulse_gate.py check: PULSE wake", [CHECK_CMD]),
        (
            "PULSE fault: boom\n",
            "THROW pulse_gate.py check: PULSE fault: boom",
            [CHECK_CMD],
        ),
        ("", "THROW pulse_gate.py check: no output", [CHECK_CMD]),
    ],
)
def test_gate_js_fires_only_on_a_wake_and_throws_on_anything_odd(out, want, ran):
    # Only a wake reads the watch list; here it lists nothing.
    assert gate({CHECK_CMD: out, WATCH_CMD: "WATCH none\n"}) == (want, ran)


# The watch list (docs/runbook.md, "The watch list: standing intents in scheduled
# runs"): a wake carries the owner's standing intents for the checklist's step 9,
# and a list the gate cannot read never blocks or fails the wake.
LISTED = (
    "WATCH list\n"
    "Watch list: standing intents the owner set. Check everything this run read.\n"
    '1. When "NVDA" comes up: Re-read the NVDA thesis before acting. (Ledger, until Sun 14 Feb)\n'
)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize(
    "watch,want",
    [
        ("WATCH none\n", REASON),
        (
            LISTED,
            REASON
            + "\n\nWatch list: standing intents the owner set. Check everything this run read.\n"
            '1. When "NVDA" comes up: Re-read the NVDA thesis before acting. (Ledger, until Sun 14 Feb)',
        ),
        (
            "WATCH fault: kit: database is locked\n",
            REASON + "\n\nWatch list unavailable: kit: database is locked",
        ),
        ("", REASON + "\n\nWatch list unavailable: no output"),
        (
            {"throw": "exec denied: allowlist miss"},
            REASON + "\n\nWatch list unavailable: exec denied: allowlist miss",
        ),
    ],
)
def test_a_wake_carries_the_watch_list_or_one_line_saying_why_not(watch, want):
    assert gate({CHECK_CMD: WAKE, WATCH_CMD: watch}) == (
        {"fire": True, "message": want},
        [CHECK_CMD, WATCH_CMD],
    )
