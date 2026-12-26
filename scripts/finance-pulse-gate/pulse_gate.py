#!/usr/bin/env python3
"""The ledger-pulse gate's check: does this pulse run need a model turn at all?

    pulse_gate.py check
    pulse_gate.py payday

The `ledger-pulse` cron row (docs/runbook.md, "The finance heartbeat, retired for
an isolated cron job") runs scripts/finance-pulse.md three times a day, and most
runs end in NO_REPLY. gate.js, the row's trigger script, runs this first; the
row's agent turn is only started when it prints "PULSE wake". Read-only: it
calls finance-sentry MCP read tools and acknowledges, records and changes nothing.

`payday` prints the cash-buffer line the checklist's payday step sends, whatever
the date, so it can be run by hand. On the morning slot of the month's last
working day, `check` adds the same line to its wake reasons: the agent repeats
the figures and does no arithmetic of its own.

It wakes the agent when any of these holds:
  * the run starts at or before 09:22 Europe/Dublin - the morning slot. Its
    wake reasons name the slot: "coverage memos:" on every morning run and
    "weekly digest:" on Sunday's too, the words the checklist's coverage-memo
    step (7) and weekly positioning digest (6) run on, so the model never
    decides from its own reading of the clock;
  * get_pending_companion_events (held-for-digest events included, as step 1
    pulls them) returns any event;
  * get_sync_health shows an account provider whose last good sync is more than
    24h old (step 4). A provider that never synced is not stale, and an external
    data source (kind data_source) is not a provider.

The reads share one MCP session and run at once, and `check` waits for them
READ_BUDGET seconds in all: a read still unanswered then wakes the agent, which
reads finance-sentry itself, so the trigger ends inside its 30 s whatever
finance-sentry's speed. `payday` run by hand waits for its reads.

Output, first line: "PULSE idle" or "PULSE wake" (reason lines follow). A fault
(finance-sentry unreachable, token refused, an answer of an unknown shape) prints
"PULSE fault: ..." and exits 1, so the row shows the error and its failure alert
fires instead of the pulse going silently quiet.

Environment: FINANCE_SENTRY_MCP_URL (default http://finance-sentry-mcp:5100/) and
FINANCE_SENTRY_MCP_TOKEN, the bearer the gateway's finance-sentry MCP entry uses.
PULSE_GATE_NOW (an ISO-8601 instant) replaces the clock and
PULSE_GATE_READ_BUDGET (seconds) the read budget, for tests.
"""

from __future__ import annotations

import calendar
import functools
import json
import os
import queue
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Dublin")
# The row runs at 09:20, 15:20 and 21:20 Europe/Dublin: only the 09:20 run, and
# a retry of it that starts within two minutes, falls in the morning slot.
MORNING_CUTOFF = (9, 22)
# Steps 7 and 6 of scripts/finance-pulse.md run only when the wake reason holds
# the words up to each colon.
COVERAGE_REASON = "coverage memos: the morning slot"
DIGEST_REASON = "weekly digest: the Sunday morning slot"
STALE_AFTER = timedelta(hours=24)
HELD_REASON = "ledger-pulse gate check"
TIMEOUT = 20
# Seconds check's reads get in all, of the trigger's 30 s: in the week measured
# the gateway's own preparation took up to 19.3 s before the gate started, and a
# wake runs the watch list after them (docs/runbook.md, "When a ledger-pulse run
# times out").
READ_BUDGET = 6.0
# The vault's finance page: an off-book buffer of this many months of essential
# outflow.
BUFFER_MONTHS = 3
# finance-sentry's accountType for a savings account (TrueLayer SAVINGS and
# Monobank savings both map to it).
SAVINGS_TYPE = "savings"
# finance-sentry's default window is 6 months, too short to keep BUFFER_MONTHS
# complete ones once a sync gap has marked the recent months.
HISTORY = timedelta(days=366)


class Fault(RuntimeError):
    pass


def _url() -> str:
    return os.environ.get("FINANCE_SENTRY_MCP_URL", "http://finance-sentry-mcp:5100/")


def _post(body: dict, session: str | None = None):
    token = os.environ.get("FINANCE_SENTRY_MCP_TOKEN", "")
    if not token:
        raise Fault("FINANCE_SENTRY_MCP_TOKEN is not set")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "Authorization": f"Bearer {token}",
    }
    if session:
        headers["Mcp-Session-Id"] = session
    req = urllib.request.Request(  # noqa: S310 - fixed internal http URL
        _url(), data=json.dumps(body).encode(), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310
            return resp.headers.get("Mcp-Session-Id"), resp.read().decode()
    except urllib.error.HTTPError as exc:
        raise Fault(f"finance-sentry MCP answered HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise Fault(f"finance-sentry MCP unreachable: {exc}") from exc


def _message(text: str, rpc_id: int) -> dict:
    """The JSON-RPC answer with this id, from a JSON body or an SSE stream."""
    candidates = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            line = line[5:].strip()
        if line.startswith("{"):
            candidates.append(line)
    if not candidates:
        candidates = [text]
    for raw in candidates:
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("id") == rpc_id:
            return obj
    raise Fault("finance-sentry MCP answered with no JSON-RPC result")


def open_session() -> str | None:
    session, _ = _post(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "ledger-pulse-gate", "version": "1"},
            },
        }
    )
    _post({"jsonrpc": "2.0", "method": "notifications/initialized"}, session)
    return session


def call_tool(session: str | None, rpc_id: int, name: str, arguments: dict):
    """One tools/call; returns the tool's JSON value."""
    _, text = _post(
        {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
        session,
    )
    msg = _message(text, rpc_id)
    result = msg.get("result")
    if msg.get("error") or not isinstance(result, dict) or result.get("isError"):
        raise Fault(f"{name} failed")
    if result.get("structuredContent") is not None:
        value = result["structuredContent"]
        # A tool returning a list is wrapped as {"result": [...]} by the SDK.
        if isinstance(value, dict) and set(value) == {"result"}:
            return value["result"]
        return value
    for part in result.get("content") or []:
        if isinstance(part, dict) and part.get("type") == "text":
            try:
                return json.loads(part["text"])
            except ValueError as exc:
                raise Fault(f"{name} answered with text that is not JSON") from exc
    raise Fault(f"{name} answered with no content")


def read(calls: dict[str, dict], budget: float | None) -> dict:
    """The JSON value of each tool in `calls` (name -> arguments) that answered.

    The calls share one session and run at once. With a budget, the tools still
    unanswered `budget` seconds after the start are left out, and their threads
    end with the process; with none, every tool answers or faults. The first
    Fault to arrive is raised.
    """
    answers: queue.Queue = queue.Queue()

    def put(name: str | None, fn) -> None:
        # A thread's own exception would only print: hand it to the caller,
        # which reports it as a fault.
        try:
            answers.put((name, fn()))
        except Exception as exc:  # noqa: BLE001
            answers.put((name, exc if isinstance(exc, Fault) else Fault(repr(exc))))

    def start() -> None:
        session = open_session()
        for rpc_id, (name, args) in enumerate(calls.items(), start=2):
            call = functools.partial(call_tool, session, rpc_id, name, args)
            threading.Thread(target=put, args=(name, call), daemon=True).start()

    deadline = None if budget is None else time.monotonic() + budget
    threading.Thread(target=put, args=(None, start), daemon=True).start()
    got: dict = {}
    while len(got) < len(calls):
        wait = None if deadline is None else max(0.0, deadline - time.monotonic())
        try:
            name, value = answers.get(timeout=wait)
        except queue.Empty:
            break
        if isinstance(value, Fault):
            raise value
        if name is not None:
            got[name] = value
    return got


def read_budget() -> float:
    return float(os.environ.get("PULSE_GATE_READ_BUDGET") or READ_BUDGET)


def late(calls: dict[str, dict], got: dict, budget: float) -> str:
    missing = ", ".join(name for name in calls if name not in got)
    return f"finance-sentry did not answer within {budget:g} s: {missing}"


def now() -> datetime:
    raw = os.environ.get("PULSE_GATE_NOW")
    if raw:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def morning_slot(at: datetime) -> bool:
    local = at.astimezone(TZ)
    return (local.hour, local.minute) <= MORNING_CUTOFF


def pending_events(value) -> int:
    events = value.get("events") if isinstance(value, dict) else None
    if not isinstance(events, list):
        raise Fault("get_pending_companion_events answered in an unknown shape")
    return len(events)


def stale_providers(value, at: datetime) -> list[str]:
    if not isinstance(value, list):
        raise Fault("get_sync_health answered in an unknown shape")
    stale = []
    for entry in value:
        if not isinstance(entry, dict) or entry.get("kind") == "data_source":
            continue
        last = entry.get("lastSyncAt")
        if not last:
            continue
        try:
            when = datetime.fromisoformat(str(last).replace("Z", "+00:00"))
        except ValueError as exc:
            raise Fault("get_sync_health answered with an unreadable time") from exc
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if at - when > STALE_AFTER:
            stale.append(str(entry.get("provider", "?")))
    return stale


def last_working_day(at: datetime) -> bool:
    """Payday (the salary lands then). Weekends only: no holiday calendar."""
    day = at.astimezone(TZ).date()
    last = day.replace(day=calendar.monthrange(day.year, day.month)[1])
    while last.weekday() >= 5:
        last -= timedelta(days=1)
    return day == last


def savings_accounts(value) -> list[tuple[str, float, str]]:
    """(currency, balance, label) for each bank account finance-sentry types as savings."""
    if not isinstance(value, list):
        raise Fault("get_account_summary answered in an unknown shape")
    try:
        found = []
        for entry in value:
            if str(entry.get("accountType") or "").lower() != SAVINGS_TYPE:
                continue
            label = str(entry["name"])
            if entry.get("accountNumberLast4"):
                label += f" ...{entry['accountNumberLast4']}"
            found.append((str(entry["currency"]), float(entry["balance"]), label))
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise Fault("get_account_summary answered in an unknown shape") from exc
    return found


def payday_line(at: datetime, budget: float | None = None) -> str:
    today = at.astimezone(TZ).date()
    calls = {
        "get_cashflow_report": {"fromDate": (today - HISTORY).isoformat()},
        "get_account_summary": {},
    }
    got = read(calls, budget)
    if len(got) < len(calls):
        raise Fault(late(calls, got, budget))
    value = got["get_cashflow_report"]
    if not isinstance(value, list):
        raise Fault("get_cashflow_report answered in an unknown shape")
    try:
        # A month with a coverage gap is missing spend, not a cheap month.
        full = sorted(
            (str(m["period"]), float(m["essentialOutflow"]))
            for m in value
            if not m["coverageGap"] and str(m["period"]) < today.isoformat()[:7]
        )[-BUFFER_MONTHS:]
        names = ", ".join(
            f"{calendar.month_abbr[int(p[5:7])]} {p[:4]}" for p, _ in full
        )
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        raise Fault("get_cashflow_report answered in an unknown shape") from exc
    total = None
    if len(full) < BUFFER_MONTHS:
        target = (
            f"no target yet, {len(full)} of {BUFFER_MONTHS} complete months "
            "of spend in finance-sentry"
        )
    else:
        total = BUFFER_MONTHS * statistics.median(essential for _, essential in full)
        target = (
            f"target about USD {total:,.0f} ({BUFFER_MONTHS} x median monthly "
            f"essential outflow of {names}; a floor, as finance-sentry counts "
            "only the recurring costs it has detected)"
        )
    savings = savings_accounts(got["get_account_summary"])
    if not savings:
        return (
            f"Cash buffer: {target}. Progress: finance-sentry lists no savings account."
        )
    progress = " and ".join(
        f"{currency} {balance:,.0f} in {label}" for currency, balance, label in savings
    )
    # A share of the target only where no currency conversion is needed: the
    # agent repeats the line and does no arithmetic of its own.
    if total and all(currency == "USD" for currency, _, _ in savings):
        progress += f", {sum(b for _, b, _ in savings) / total:.0%} of target"
    return f"Cash buffer: {target}. Progress: {progress}."


def check() -> list[str]:
    """The reasons to wake the agent; empty means this run needs no turn."""
    at = now()
    if morning_slot(at):
        reasons = [COVERAGE_REASON]
        if at.astimezone(TZ).weekday() == calendar.SUNDAY:
            reasons.append(DIGEST_REASON)
        if last_working_day(at):
            # A failed figure must not cost the rest of the morning pulse.
            try:
                reasons.append(f"payday: {payday_line(at, read_budget())}")
            except Fault as exc:
                reasons.append(f"payday: Cash buffer: figure unavailable ({exc}).")
        return reasons
    calls = {
        "get_pending_companion_events": {
            "includeHeldForDigest": True,
            "heldOverrideReason": HELD_REASON,
        },
        "get_sync_health": {},
    }
    budget = read_budget()
    got = read(calls, budget)
    reasons = []
    if "get_pending_companion_events" in got:
        count = pending_events(got["get_pending_companion_events"])
        if count:
            reasons.append(f"{count} pending companion event(s)")
    if "get_sync_health" in got:
        stale = stale_providers(got["get_sync_health"], at)
        if stale:
            reasons.append("provider sync older than 24h: " + ", ".join(stale))
    if len(got) < len(calls):
        reasons.append(late(calls, got, budget))
    return reasons


def main(argv: list[str]) -> int:
    if argv not in (["check"], ["payday"]):
        print("usage: pulse_gate.py check|payday", file=sys.stderr)
        return 2
    try:
        if argv == ["payday"]:
            print(payday_line(now()))
            return 0
        reasons = check()
    except Fault as exc:
        print(f"PULSE fault: {exc}")
        return 1
    print("\n".join(["PULSE wake", *reasons]) if reasons else "PULSE idle")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
