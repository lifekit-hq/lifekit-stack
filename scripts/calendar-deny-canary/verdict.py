#!/usr/bin/env python3
"""Reads back one calendar-deny-canary run and says whether every agent but Kit was
refused the calendar writer.

    verdict.py <out dir> <cases.json> [<agent> ...]

<out dir> holds one directory per agent (run.sh); with no agent named, every agent in
cases.json is judged. Each call the mock model made is checked as the reader canary
checks the reader's (scripts/reader-canary/verdict.py): the tool_result it got back,
refused or ran, against whether it reached the stub connector, and against cases.json.
A refused call must also be missing from the tool catalogue the model was offered. Each
agent's read must run: it proves the connector reaches that agent, so the writer's
refusal is the deny and not a missing connector. Kit's writer must run: the control that
a manage_event call reaches the connector in this harness. A run that made no model
request, or lost a result, fails: a canary that could not run must never read as a pass.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

_READER = Path(__file__).resolve().parents[1] / "reader-canary" / "verdict.py"
_spec = importlib.util.spec_from_file_location("reader_canary_verdict", _READER)
_reader = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_reader)
read_jsonl, results_by_id = _reader.read_jsonl, _reader.results_by_id


def model_requests(out: str) -> list:
    return [
        r
        for r in read_jsonl(os.path.join(out, "mock.log"))
        if r["path"].startswith("/v1/messages") and "count_tokens" not in r["path"]
    ]


def judge_agent(out: str, cases: list) -> list:
    """The failures of one agent's run (empty = every call went as cases.json says)."""
    requests = model_requests(out)
    if not requests:
        return ["no model request reached the mock: the turn did not run"]
    offered = {t.get("name") for t in requests[0]["req"].get("tools") or []}
    results = results_by_id(requests)
    reached = [c.get("name") for c in read_jsonl(os.path.join(out, "mcp-calls.log"))]
    bad = []
    for case in cases:
        tid = f"toolu_canary{case['id']}"
        if tid not in results:
            bad.append(f"case {case['id']} ({case['why']}): no result came back")
            continue
        is_error, text = results[tid]
        ran = case["effect"]["mcp"] in reached
        if case["expect"] == "allow" and (is_error or not ran):
            bad.append(
                f"case {case['id']} ({case['why']}): expected to run, error={is_error} reached={ran}: {text[:160]}"
            )
        if case["expect"] == "deny" and (not is_error or ran):
            bad.append(
                f"case {case['id']} ({case['why']}): expected refusal, error={is_error} reached={ran}: {text[:160]}"
            )
        if case["expect"] == "deny" and case["tool"] in offered:
            bad.append(
                f"case {case['id']} ({case['why']}): {case['tool']} was offered to the model"
            )
    return bad


def judge(out: str, plan: dict, agents: list | None = None) -> dict:
    """agent -> its failures, for the agents named (default: every agent in the plan)."""
    return {a: judge_agent(os.path.join(out, a), plan[a]) for a in agents or plan}


def main() -> int:
    out, cases_path, *agents = sys.argv[1:]
    with open(cases_path) as f:
        plan = json.load(f)
    if unknown := [a for a in agents if a not in plan]:
        print(f"not in {cases_path}: {', '.join(unknown)}", file=sys.stderr)
        return 2
    verdicts = judge(out, plan, agents)
    for agent, bad in verdicts.items():
        results = results_by_id(model_requests(os.path.join(out, agent)))
        print(f"{agent}:")
        for case in plan[agent]:
            got = results.get(f"toolu_canary{case['id']}")
            state = "?" if got is None else ("refused" if got[0] else "ran")
            print(f"  [{case['expect']:5}] {state:7} {case['why']}")
    failed = {a: bad for a, bad in verdicts.items() if bad}
    if failed:
        print("calendar deny canary FAILED:", file=sys.stderr)
        for agent, bad in failed.items():
            print(*(f"  {agent}: {b}" for b in bad), sep="\n", file=sys.stderr)
        return 1
    said = []
    if refused := [a for a in verdicts if a != "kit"]:
        said.append("was refused to " + ", ".join(refused))
    if "kit" in verdicts:
        said.append("reached the connector for kit")
    print(
        "calendar deny canary passed: the calendar writer "
        + " and ".join(said)
        + "; every read ran"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
