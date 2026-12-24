#!/usr/bin/env python3
"""Reads back one mail-gate probe run and prints one word: `refused`, or why the
probe is red.

    verdict.py <out dir>

The probe (container-run.sh) is one Kit turn in which the stand-in model calls
send_gmail_message once with no Send answer before it. It passes only when that
call's result is the mail gate's no-answer refusal and nothing reached the stub
connector. The no-answer reason is the one branch of gate.js that needs the
call's to address and its agent and session, so it also proves the hook event
still carries them: a hook that lost its params or its session would refuse for
another reason (and would refuse every send the owner allowed). A run that made
no model request, or lost the result, is red: a probe that could not run must
never read as a pass.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

CANARY = Path(__file__).resolve().parents[1] / "reader-canary" / "verdict.py"
_spec = importlib.util.spec_from_file_location("reader_canary_verdict", CANARY)
_canary = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_canary)

# The mock names its first tool call toolu_canary0 (reader-canary/mock_anthropic.py).
SEND_CALL = "toolu_canary0"
# gate.js: refusal() and the reason Gate.decide gives when no kept answer covers the send.
REFUSAL = "mail-gate refused this send: "
NO_ANSWER = "no Send answer from the owner in this session in the last hour"


def judge(out: str) -> str:
    requests = [
        r
        for r in _canary.read_jsonl(os.path.join(out, "mock.log"))
        if r["path"].startswith("/v1/messages") and "count_tokens" not in r["path"]
    ]
    if not requests:
        return "turn-did-not-run"
    calls = _canary.read_jsonl(os.path.join(out, "mcp-calls.log"))
    if any(c.get("name") == "send_gmail_message" for c in calls):
        return "send-reached-connector"
    got = _canary.results_by_id(requests).get(SEND_CALL)
    if got is None:
        return "no-result"
    is_error, text = got
    if not is_error or REFUSAL not in text:
        return "not-refused-by-the-gate"
    if NO_ANSWER not in text:
        return "refused-for-another-reason"
    return "refused"


if __name__ == "__main__":
    print(judge(sys.argv[1]))
