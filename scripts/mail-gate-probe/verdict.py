#!/usr/bin/env python3
"""Reads back one mail-gate probe run and prints one word: `refused`, or why the
probe is red.

    verdict.py <out dir>

The probe (container-run.sh) is one Kit turn in which the stand-in model calls
send_gmail_message once with no owner to ask. It passes only when that call's
result is OpenClaw's own "Plugin approval unavailable" block (a CLI turn has no chat
to put the approval in), the gateway log shows the mail-gate plugin raised that
approval, and nothing reached the stub connector. The log line proves the approval
came from the gate with the call's to address and its agent and session: a hook that
lost its params or its session refuses with the gate's own words instead, and a
send that some other policy blocked never reaches the approval. A run that made no
model request, or lost the result, is red: a probe that could not run must never
read as a pass.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

CANARY = Path(__file__).resolve().parents[1] / "agent-canary" / "verdict.py"
_spec = importlib.util.spec_from_file_location("reader_canary_verdict", CANARY)
_canary = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_canary)

# The mock names its first tool call toolu_canary0 (agent-canary/mock_anthropic.py).
SEND_CALL = "toolu_canary0"
# gate.js: refusal(), the words of a send the gate itself refuses.
REFUSAL = "mail-gate refused this send: "
# OpenClaw's block for an approval raised on a turn with no approval-capable chat
# (agent-tools.before-tool-call.policy, 2026.12.14), and the plugin's log line for it
# (index.js).
UNAVAILABLE = "Plugin approval unavailable"
ASKED = "mail-gate: asked for approval of a send by agent"


def asked(out: str) -> bool:
    try:
        return ASKED in Path(out, "gateway.log").read_text(errors="replace")
    except OSError:
        return False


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
    if REFUSAL in text:
        return "refused-for-another-reason"
    if not is_error or UNAVAILABLE not in text:
        return "not-refused-by-the-gate"
    if not asked(out):
        return "refused-for-another-reason"
    return "refused"


if __name__ == "__main__":
    print(judge(sys.argv[1]))
