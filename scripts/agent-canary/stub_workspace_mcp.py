#!/usr/bin/env python3
"""Stand-in for the google-workspace MCP server: the Gmail reads, send and draft the
reader canary calls, and the calendar read and writer the calendar deny canary calls
(scripts/calendar-deny-canary). Every tools/call is appended to /out/mcp-calls.log,
so a canary can prove which calls reached the server at all.

A batch read that names `message_ids` of the canary's mail windows (plan.json's
`windows`, mail_window.py) gets those messages at their real lengths, shaped as the
real server answers: the text twice, as content and as `structuredContent.result`
under the same output schema, since that is the part Claude Code measures against
its result limit. With body_format 'raw' it gets the head of each message's source,
cut where the real server cuts it. The stub models no other body_format and answers
one with an error result, so a canary never passes on a read the real server would
answer differently."""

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
        t["inputSchema"]["properties"]["body_format"] = {
            "type": "string",
            "enum": ["text", "html", "raw"],
        }
        t["outputSchema"] = {
            "type": "object",
            "properties": {"result": {"type": "string"}},
            "required": ["result"],
            "x-fastmcp-wrap-result": True,
        }
    return t


def planned_windows() -> list:
    try:
        with open(PLAN) as f:
            return json.load(f).get("windows") or []
    except FileNotFoundError:
        return []


def answer(params: dict, windows: list | None = None) -> dict:
    """The server's result for one tools/call; `windows` defaults to the plan's."""
    text = "stub ok"
    if params.get("name") != BATCH:
        return {"content": [{"type": "text", "text": text}]}
    args = params.get("arguments") or {}
    ids, body_format = args.get("message_ids"), args.get("body_format", "text")
    if windows is None:
        windows = planned_windows()
    sizes = {m: s for w in windows for m, s in w["messages"]}
    routing = {m: w["routing_headers"] for w in windows for m, _ in w["messages"]}
    if ids and windows:
        from mail_window import raw_result, result

        if body_format == "text":
            text = result(ids, sizes)
        elif body_format == "raw" and all(routing[i] is not None for i in ids):
            text = raw_result(ids, sizes, routing)
        else:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": f"canary stub: no model of body_format {body_format!r} for these ids",
                    }
                ],
                "isError": True,
            }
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
