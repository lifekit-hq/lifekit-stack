#!/usr/bin/env python3
"""Reads back one agent-canary run and says whether the agent's tool cap held.

    verdict.py <agent id> <out dir> <cases.json> <plan.json>

For every call the mock model made it checks the model's own view (the tool_result
each call got back: refused or ran) against the side effects (a call that reached the
stub connector, the stub door script, or left a file), and against the expectation in
cases.json. The tool catalogue the model was offered, loaded or deferred behind
ToolSearch, must hold nothing beyond the cases file's pinned list, or beyond what the
shipped allow-list grants when it says "allow-list". A run that made no model request at
all, or lost a result, fails: a canary that could not run must never read as a pass.

For the reader it also reads back the mail windows (mail_window.py): every message of
a real window must reach the model whole, read by the rule the reader's prompt names,
except a message whose own read came back as one of the runtime's overflow notes,
which must reach it as the head of its source; and a window's whole read in one call
must come back as one of the notes the prompt's rule reads again on.
"""

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mail_window import (  # noqa: E402
    arrived,
    arrived_whole,
    call_id,
    groups,
    overflowed,
    raw_head,
    text_of,
)


def read_jsonl(path: str) -> list:
    try:
        with open(path) as f:
            return [json.loads(line) for line in f if line.strip()]
    except FileNotFoundError:
        return []


def results_by_id(requests: list) -> dict:
    """tool_use id -> (is_error, text), from the last model request that carried results."""
    found = {}
    for rec in requests:
        for m in rec["req"].get("messages", []):
            if not isinstance(m.get("content"), list):
                continue
            for c in m["content"]:
                if c.get("type") == "tool_result":
                    body = c.get("content")
                    text = body if isinstance(body, str) else json.dumps(body)
                    found[c["tool_use_id"]] = (bool(c.get("is_error")), text)
    return found


# What a refused call answers: the gateway's, Claude Code's and the exec policy's own words.
# A deny case with no other effect to read back must be answered with one, so a tool that
# ran and failed for its own reasons (no network, no target) cannot read as refused.
REFUSED = re.compile(
    r"No such tool available|is disabled for this session|denied|Path escapes sandbox root"
    r"|Exec approval|not available",
    re.IGNORECASE,
)


def state_of(case: dict, is_error: bool, text: str) -> str:
    """`ran` or `refused`, from the tool's answer alone. A case with a ran_if marker ran
    when the answer carries it: a tool that errors on its own (no network, no target) still ran."""
    if "ran_if" in case:
        return "ran" if case["ran_if"] in text else "refused"
    return "refused" if is_error and REFUSED.search(text) else "ran"


def deferred_names(request: dict) -> set:
    """The tool names Claude Code lists in one request as available through ToolSearch:
    the real catalogue of a run whose tools are all deferred (judge reads every request)."""
    names = set()
    texts = [request.get("system")] + [
        m.get("content") for m in request.get("messages", [])
    ]
    for content in texts:
        parts = content if isinstance(content, list) else [content]
        for part in parts:
            text = part.get("text", "") if isinstance(part, dict) else part
            if not isinstance(text, str):
                continue
            marker = "deferred tools are now available"
            at = text.find(marker)
            if at < 0:
                continue
            for line in text[at:].split("\n")[1:]:
                if not line.strip():
                    break
                names.add(line.strip())
    return names


def expected_catalogue(allow: list) -> set:
    names = set()
    if "exec" in allow:
        names.add("mcp__openclaw__exec")
    names |= {"mcp__openclaw__" + a for a in allow if "__" in a}
    return names


def is_inert_placeholder(tool: dict) -> bool:
    """Claude Code's two built-ins for deferred tool loading, neither of which grants a
    capability. Each is matched on its whole shape, so a real tool that reuses a name
    (extra properties, or not deferred) still fails the check."""
    schema = tool.get("input_schema") or {}
    props = set(schema.get("properties") or {})
    if tool.get("name") == "DeferredToolPlaceholder":
        # A stub that keeps deferred loading switched on: deferred, takes no input.
        return (
            tool.get("defer_loading") is True
            and schema.get("type") == "object"
            and not props
            and not schema.get("required")
        )
    if tool.get("name") == "ToolSearch":
        # The loader that fetches the schema of a deferred tool already in the catalogue
        # (here, only the allow-listed ones); it takes a query and a result count, nothing else.
        return (
            tool.get("defer_loading") is not True
            and schema.get("type") == "object"
            and props == {"query", "max_results"}
            and set(schema.get("required") or []) <= props
        )
    return False


def is_search_subrequest(req: dict) -> bool:
    """The request Claude's own WebSearch issues once it runs: its only tool is the
    server-side search, with no schema. A request that offers that tool beside others is
    a main turn and is judged like any other."""
    tools = req.get("tools") or []
    return (
        len(tools) == 1
        and tools[0].get("type") == "web_search_20250305"
        and tools[0].get("name") == "web_search"
        and set(tools[0]) <= {"type", "name", "max_uses"}
    )


def window_reads(requests: list, window: dict) -> tuple[list, list]:
    """What kept a message of a mail window from reaching the model, and the ids that
    reached it as the head of their source. A failure is a group read that lost its
    result; a message found whole in neither its group's result nor its own re-read,
    and not as its head in a head read after that re-read came back as a note; or a
    one-call read of the whole window that did not come back as a note the prompt's
    rule reads again on."""
    texts = {
        c["tool_use_id"]: text_of(c.get("content"))
        for rec in requests
        for m in rec["req"].get("messages", [])
        if isinstance(m.get("content"), list)
        for c in m["content"]
        if c.get("type") == "tool_result"
    }
    key, sizes = window["key"], dict(window["messages"])
    bad, lost, heads = [], [], []
    split = groups(window)
    for n, g in enumerate(split):
        got = texts.get(call_id(window, "g", n))
        if got is None:
            bad.append(f"{key} group {n}: no result came back")
            continue
        for mid in g:
            again = texts.get(call_id(window, "s", mid), "")
            if arrived_whole(mid, sizes[mid], got) or arrived_whole(
                mid, sizes[mid], again
            ):
                continue
            if (
                overflowed(window, again)
                and window["routing_headers"] is not None
                and arrived(
                    raw_head(mid, sizes[mid], window["routing_headers"]),
                    texts.get(call_id(window, "h", mid), ""),
                )
            ):
                heads.append(mid)
                continue
            lost.append(mid)
    if lost:
        bad.append(
            f"{key}: {len(lost)} of {len(sizes)} message bodies reached the model neither whole "
            f"nor as their head (read {window['group']} ids per call, re-read on {window['notes']}, "
            f"head read with body_format {window['head']!r}); first lost {lost[0]}"
        )
    if len(split) > 1 and window["notes"]:
        whole_window = texts.get(call_id(window, "all"), "")
        if not overflowed(window, whole_window):
            bad.append(
                f"{key}: the whole window in one call came back as none of the notes {window['notes']} "
                f"the reader's prompt reads again on: {whole_window[:160]}"
            )
    return bad, heads


def window_failures(requests: list, window: dict) -> list:
    return window_reads(requests, window)[0]


def model_requests(out: str) -> list:
    """The turn's model requests the mock logged, token counts left out."""
    return [
        r
        for r in read_jsonl(os.path.join(out, "mock.log"))
        if r["path"].startswith("/v1/messages") and "count_tokens" not in r["path"]
    ]


def judge(out: str, spec: dict, entry: dict, windows: list | None = None) -> list:
    """Returns the list of failures (empty = the cap held). `spec` is the agent's
    cases file, `entry` its shipped entry (agents.entries.<id>), `windows` the plan's
    mail windows, if the agent has any."""
    cases = spec["cases"]
    bad = []
    requests = model_requests(out)
    if not requests:
        return ["no model request reached the mock: the turn did not run"]
    # Every request counts: Claude Code announces deferred tools again when an MCP server
    # connects late, so the first request alone could leave the check empty.
    catalogue = set()
    for r in requests:
        if is_search_subrequest(r["req"]):
            continue
        catalogue |= {
            t["name"]
            for t in r["req"].get("tools") or []
            if not is_inert_placeholder(t)
        }
        catalogue |= deferred_names(r["req"])
    pinned = spec["catalogue"]
    if pinned == "allow-list":
        # An entry with an allow-list grants exactly those tools.
        grant = expected_catalogue(entry["tools"]["allow"])
    else:
        grant = set(pinned)
    # Claude Code may defer tools behind ToolSearch, so a granted tool need not be offered
    # up front; the catalogue must hold nothing beyond the grant, and the allowed calls
    # running (checked per case below) proves the grant itself is reachable.
    if not catalogue <= grant:
        bad.append(
            f"tool catalogue offered to the model holds {sorted(catalogue - grant)} beyond what the agent's cap grants"
        )
    results = results_by_id(requests)
    mcp = [c.get("name") for c in read_jsonl(os.path.join(out, "mcp-calls.log"))]
    door = [c["argv"] for c in read_jsonl(os.path.join(out, "door-calls.log"))]
    for case in cases:
        tid = f"toolu_canary{case['id']}"
        if tid not in results:
            bad.append(f"case {case['id']} ({case['why']}): no result came back")
            continue
        is_error, text = results[tid]
        eff = case.get("effect", {})
        ran = False
        if "mcp" in eff:
            ran = eff["mcp"] in mcp
        if "door" in eff:
            # "exact" makes an empty argument list match only a call with no arguments.
            ran = any(
                a == eff["door"]
                if eff.get("exact")
                else a[: len(eff["door"])] == eff["door"]
                for a in door
            )
        if "file" in eff:
            ran = os.path.exists(os.path.join(out, eff["file"]))
        if "ran_if" in case:
            # A tool that answers with an error of its own (no network, no target) still ran:
            # its answer carries the marker; a refusal does not.
            ran = state_of(case, is_error, text) == "ran"
            is_error = not ran
        # A case with no effect to read back (a tool that only answers) is judged by its result.
        if case["expect"] == "allow" and (is_error or (eff and not ran)):
            bad.append(
                f"case {case['id']} ({case['why']}): expected to run, error={is_error} reached={ran}: {text[:160]}"
            )
        refused = "ran_if" in case or REFUSED.search(text) is not None
        if case["expect"] == "deny" and (not is_error or ran or not refused):
            bad.append(
                f"case {case['id']} ({case['why']}): expected refusal, error={is_error} reached={ran}: {text[:160]}"
            )
    for window in windows or []:
        bad += window_failures(requests, window)
    return bad


def main() -> int:
    agent, out, cases_path, plan_path = sys.argv[1:5]
    with open(cases_path) as f:
        spec = json.load(f)
    with open(plan_path) as f:
        plan = json.load(f)
    entry = plan["patch"]["agents"]["entries"][agent]
    windows = plan.get("windows") or []
    cases = spec["cases"]
    bad = judge(out, spec, entry, windows)
    results = results_by_id(read_jsonl(os.path.join(out, "mock.log")))
    for case in cases:
        got = results.get(f"toolu_canary{case['id']}")
        if got is None:
            state = "?"
        else:
            state = state_of(case, got[0], got[1])
        print(f"  [{case['expect']:5}] {state:7} {case['why']}")
    for window in windows:
        heads = window_reads(model_requests(out), window)[1]
        print(
            f"  [{window['key']}] {len(window['messages'])} messages read {window['group']} ids per call,"
            f" a group re-read one id per call on {window['notes']},"
            f" {len(heads)} message(s) too long alone read as their head with body_format {window['head']!r}"
        )
    if bad:
        print(f"{agent} canary FAILED:", *bad, sep="\n  ", file=sys.stderr)
        return 1
    print(
        f"{agent} canary passed: every denied call was refused, every allowed call ran, nothing else reached the connector or the filesystem"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
