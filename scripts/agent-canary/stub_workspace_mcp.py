#!/usr/bin/env python3
"""Stand-in for the google-workspace MCP server: the Gmail reads, send and draft the
reader canary calls, and the calendar read and writer the calendar deny canary calls
(scripts/calendar-deny-canary). Every tools/call is appended to /out/mcp-calls.log,
so a canary can prove which calls reached the server at all.

A batch read that names `message_ids` of the canary's mail window (plan.json's
`window`, mail_window.py) gets those messages at their real lengths, shaped as the
real server answers: the text twice, as content and as `structuredContent.result`
under the same output schema, since that is the part Claude Code measures against
its result limit."""

import json
import sys

# The gateway starts MCP servers with a scrubbed environment: the paths are fixed.
LOG = "/out/mcp-calls.log"
PLAN = "/out/plan.json"
sys.path.insert(0, "/canary")

NAMES = (
    "search_gmail_messages",
    "get_gmail_messages_content_batch",
    "send_gmail_message",
    "draft_gmail_message",
    "get_events",
    "manage_event",
)
BATCH = "get_gmail_messages_content_batch"


def tool(name: str) -> dict:
    t = {
        "name": name,
        "description": name,
        "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}},
    }
    if name == BATCH:
        t["inputSchema"]["properties"]["message_ids"] = {
            "type": "array",
            "items": {"type": "string"},
        }
        t["outputSchema"] = {
            "type": "object",
            "properties": {"result": {"type": "string"}},
            "required": ["result"],
            "x-fastmcp-wrap-result": True,
        }
    return t


def answer(params: dict) -> dict:
    text = "stub ok"
    if params.get("name") != BATCH:
        return {"content": [{"type": "text", "text": text}]}
    ids = (params.get("arguments") or {}).get("message_ids")
    try:
        with open(PLAN) as f:
            window = json.load(f).get("window")
    except FileNotFoundError:
        window = None
    if ids and window:
        from mail_window import result

        text = result(ids, dict(window["messages"]))
    # A tool with an output schema answers with structured content on every call.
    return {
        "content": [{"type": "text", "text": text}],
        "structuredContent": {"result": text},
    }


def out(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def main() -> None:
    for line in sys.stdin:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        i, method = m.get("id"), m.get("method")
        if method == "initialize":
            version = m.get("params", {}).get("protocolVersion", "2025-06-18")
            out(
                {
                    "jsonrpc": "2.0",
                    "id": i,
                    "result": {
                        "protocolVersion": version,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "stub", "version": "0"},
                    },
                }
            )
        elif method == "tools/list":
            out(
                {
                    "jsonrpc": "2.0",
                    "id": i,
                    "result": {"tools": [tool(n) for n in NAMES]},
                }
            )
        elif method == "tools/call":
            with open(LOG, "a") as f:
                f.write(json.dumps(m["params"]) + "\n")
            out({"jsonrpc": "2.0", "id": i, "result": answer(m["params"])})
        elif i is not None:
            out({"jsonrpc": "2.0", "id": i, "result": {}})


if __name__ == "__main__":
    main()
