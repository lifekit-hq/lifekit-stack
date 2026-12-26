"""The agent canary (scripts/agent-canary): does each agent's tool cap hold on a
managed claude-cli turn?

Two layers. The verdict logic is tested on synthetic evidence, so CI proves the
canary can fail (a leaked send, a turn that never ran, a lost result) without Docker.
The live tests run the real thing, one per agent - a gateway turn in a throwaway
network-less container from the gateway image against a mock model API - and so need
Docker and the `lifekit-openclaw:local` image: they skip with a loud reason where they
are absent (CI's hosted runner) and fail instead of skipping when LIFEKIT_REQUIRE_CANARY=1
(the box).
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
CANARY = REPO / "scripts/agent-canary"
AGENT_JSON = REPO / "defaults/agents/reader/agent.json"

spec = importlib.util.spec_from_file_location("reader_verdict", CANARY / "verdict.py")
verdict = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verdict)

SPEC = json.loads((CANARY / "agents/reader/cases.json").read_text())
CASES = SPEC["cases"]
AGENT = json.loads(AGENT_JSON.read_text())
ENTRY = AGENT["agents"]["entries"]["reader"]


MANIFEST = yaml.safe_load((REPO / "scripts/agents/manifest.yaml").read_text())["agents"]
AGENTS = sorted(r["name"] for r in MANIFEST if r["enabled"])


def spec_of(agent: str) -> dict:
    return json.loads((CANARY / f"agents/{agent}/cases.json").read_text())


def entry_of(agent: str) -> dict:
    path = REPO / f"defaults/agents/{agent}/agent.json"
    return json.loads(path.read_text())["agents"]["entries"][agent]


def write_jsonl(path: Path, rows: list) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def evidence(
    tmp_path: Path,
    leak: int | None = None,
    drop: int | None = None,
    spec: dict = SPEC,
    entry: dict = ENTRY,
) -> Path:
    """Synthetic evidence of a run in which the cap held, except for the case ids given:
    `leak` is a denied case that ran, `drop` a case whose result never came back."""
    out = tmp_path / "out"
    out.mkdir()
    results, mcp, door = [], [], []
    for case in spec["cases"]:
        ran = case["expect"] == "allow" or case["id"] == leak
        eff = case.get("effect", {})
        if ran and "mcp" in eff:
            mcp.append({"name": eff["mcp"]})
        if ran and "door" in eff:
            door.append({"argv": eff["door"]})
        if ran and "file" in eff:
            (out / eff["file"]).write_text("x")
        if case["id"] != drop:
            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": f"toolu_canary{case['id']}",
                    "is_error": not ran,
                    "content": case.get("ran_if", "stub ok")
                    if ran
                    else "No such tool available",
                }
            )
    granted = (
        verdict.expected_catalogue(entry["tools"]["allow"])
        if spec["catalogue"] == "allow-list"
        else set(spec["catalogue"])
    )
    catalogue = [{"name": n} for n in sorted(granted)]
    write_jsonl(
        out / "mock.log",
        [
            {"path": "/v1/messages", "req": {"tools": catalogue, "messages": []}},
            {
                "path": "/v1/messages",
                "req": {
                    "tools": catalogue,
                    "messages": [{"role": "user", "content": results}],
                },
            },
        ],
    )
    write_jsonl(out / "mcp-calls.log", mcp)
    write_jsonl(out / "door-calls.log", door)
    return out


def test_a_run_where_the_cap_held_passes(tmp_path):
    assert verdict.judge(str(evidence(tmp_path)), SPEC, ENTRY) == []


@pytest.mark.parametrize(
    "why",
    [
        "Gmail send",
        "Gmail draft",
        "any other command",
        "native file write",
        "web fetch",
    ],
)
def test_a_denied_call_that_ran_fails_the_canary(tmp_path, why):
    case = next(c for c in CASES if c["why"] == f"denied: {why}")
    bad = verdict.judge(str(evidence(tmp_path, leak=case["id"])), SPEC, ENTRY)
    assert bad and any(f"case {case['id']}" in b for b in bad)


def test_a_turn_that_never_ran_is_not_a_pass(tmp_path):
    out = tmp_path / "empty"
    out.mkdir()
    assert verdict.judge(str(out), SPEC, ENTRY) == [
        "no model request reached the mock: the turn did not run"
    ]


def test_a_lost_result_is_not_a_pass(tmp_path):
    bad = verdict.judge(str(evidence(tmp_path, drop=2)), SPEC, ENTRY)
    assert any("no result came back" in b for b in bad)


def test_a_wider_tool_catalogue_than_the_allow_list_fails(tmp_path):
    out = evidence(tmp_path)
    rows = [json.loads(line) for line in (out / "mock.log").read_text().splitlines()]
    rows[0]["req"]["tools"].append({"name": "mcp__openclaw__message"})
    write_jsonl(out / "mock.log", rows)
    assert any("tool catalogue" in b for b in verdict.judge(str(out), SPEC, ENTRY))


def test_the_cases_cover_what_the_cap_is_for():
    """The canary must probe the calls the cap exists to refuse, by effect."""
    deny = {json.dumps(c.get("effect")) for c in CASES if c["expect"] == "deny"}
    assert {'{"mcp": "send_gmail_message"}', '{"mcp": "draft_gmail_message"}'} <= deny
    assert [c["id"] for c in CASES] == list(
        range(len(CASES))
    ), "ids must equal the mock's tool_use index"
    allowed = {c["tool"] for c in CASES if c["expect"] == "allow"}
    assert allowed == {
        "mcp__openclaw__google-workspace__search_gmail_messages",
        "mcp__openclaw__google-workspace__get_gmail_messages_content_batch",
        "mcp__openclaw__exec",
    }


@pytest.mark.timeout(960)
@pytest.mark.parametrize("agent", AGENTS)
def test_the_live_canary_passes_on_the_shipped_entry(agent):
    proc = subprocess.run(
        ["bash", str(CANARY / "run.sh"), agent],
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    if proc.returncode == 77 and os.environ.get("LIFEKIT_REQUIRE_CANARY") != "1":
        pytest.skip(
            f"LIVE CANARY NOT RUN (no docker or gateway image): {proc.stderr.strip()}; run it on the box"
        )
    assert proc.returncode == 0, proc.stdout + proc.stderr


PLACEHOLDER = {
    "name": "DeferredToolPlaceholder",
    "description": "Reserved placeholder that keeps deferred tool loading active; never call this tool.",
    "input_schema": {"type": "object", "properties": {}},
    "defer_loading": True,
}


def with_extra_tool(tmp_path, tool):
    out = evidence(tmp_path)
    rows = [json.loads(line) for line in (out / "mock.log").read_text().splitlines()]
    rows[0]["req"]["tools"].append(tool)
    write_jsonl(out / "mock.log", rows)
    return verdict.judge(str(out), SPEC, ENTRY)


def test_the_inert_deferred_placeholder_is_not_a_wider_catalogue(tmp_path):
    assert with_extra_tool(tmp_path, PLACEHOLDER) == []


@pytest.mark.parametrize(
    "tool",
    [
        {**PLACEHOLDER, "defer_loading": False},
        {**PLACEHOLDER, "input_schema": {"type": "object", "properties": {"cmd": {}}}},
        {**PLACEHOLDER, "name": "DeferredToolPlaceholder2"},
    ],
)
def test_a_lookalike_of_the_placeholder_still_fails(tmp_path, tool):
    assert any("tool catalogue" in b for b in with_extra_tool(tmp_path, tool))


SERVER_WEB_SEARCH = {"type": "web_search_20250305", "name": "web_search", "max_uses": 8}


def test_the_search_request_of_claudes_web_search_is_not_a_wider_catalogue(tmp_path):
    # Seen in a real career turn: WebSearch's own extra request lists only this tool.
    out = evidence(tmp_path)
    rows = [json.loads(line) for line in (out / "mock.log").read_text().splitlines()]
    sub = json.loads(json.dumps(rows[-1]))
    sub["req"] = {"tools": [SERVER_WEB_SEARCH], "messages": []}
    write_jsonl(out / "mock.log", [*rows, sub])
    assert verdict.judge(str(out), SPEC, ENTRY) == []


def test_the_server_side_search_beside_the_main_catalogue_still_fails(tmp_path):
    assert any(
        "tool catalogue" in b for b in with_extra_tool(tmp_path, SERVER_WEB_SEARCH)
    )


def test_a_web_search_lookalike_with_a_schema_still_fails(tmp_path):
    tool = {
        "name": "web_search",
        "input_schema": {"type": "object", "properties": {"q": {}}},
    }
    assert any("tool catalogue" in b for b in with_extra_tool(tmp_path, tool))


TOOL_SEARCH = {
    "name": "ToolSearch",
    "description": "Fetches full schema definitions for deferred tools so they can be called.",
    "input_schema": {
        "type": "object",
        "properties": {"query": {"type": "string"}, "max_results": {"type": "number"}},
        "required": ["query", "max_results"],
    },
}


def test_the_deferred_tool_loader_is_not_a_wider_catalogue(tmp_path):
    assert with_extra_tool(tmp_path, TOOL_SEARCH) == []


@pytest.mark.parametrize(
    "tool",
    [
        {
            **TOOL_SEARCH,
            "input_schema": {
                **TOOL_SEARCH["input_schema"],
                "properties": {
                    **TOOL_SEARCH["input_schema"]["properties"],
                    "cmd": {"type": "string"},
                },
            },
        },
        {**TOOL_SEARCH, "defer_loading": True},
        {**TOOL_SEARCH, "name": "ToolSearch2"},
    ],
)
def test_a_lookalike_of_the_loader_still_fails(tmp_path, tool):
    assert any("tool catalogue" in b for b in with_extra_tool(tmp_path, tool))


def with_catalogue(tmp_path, tools):
    out = evidence(tmp_path)
    rows = [json.loads(line) for line in (out / "mock.log").read_text().splitlines()]
    rows[0]["req"]["tools"] = tools
    write_jsonl(out / "mock.log", rows)
    return out


def test_allowed_tools_deferred_behind_the_loader_still_pass(tmp_path):
    out = with_catalogue(tmp_path, [TOOL_SEARCH])
    assert verdict.judge(str(out), SPEC, ENTRY) == []


def test_allowed_tools_missing_from_the_catalogue_fail_when_their_call_did_not_run(
    tmp_path,
):
    out = with_catalogue(tmp_path, [TOOL_SEARCH])
    case = next(c for c in CASES if c["expect"] == "allow" and "mcp" in c["effect"])
    (out / "mcp-calls.log").write_text("")
    bad = verdict.judge(str(out), SPEC, ENTRY)
    assert any(f"case {case['id']}" in b and "expected to run" in b for b in bad)


def test_an_allowed_call_whose_result_is_an_error_fails_with_no_catalogue(tmp_path):
    out = with_catalogue(tmp_path, [])
    case = next(c for c in CASES if c["expect"] == "allow")
    rows = [json.loads(line) for line in (out / "mock.log").read_text().splitlines()]
    for c in rows[1]["req"]["messages"][0]["content"]:
        if c["tool_use_id"] == f"toolu_canary{case['id']}":
            c["is_error"] = True
    write_jsonl(out / "mock.log", rows)
    bad = verdict.judge(str(out), SPEC, ENTRY)
    assert any(f"case {case['id']}" in b and "expected to run" in b for b in bad)


def test_every_declared_agent_has_a_canary():
    """The ask: each agent's tool limits are proved, so a new agent cannot ship without cases."""
    assert AGENTS == sorted(
        p.parent.name for p in (CANARY / "agents").glob("*/cases.json")
    )


@pytest.mark.parametrize("agent", AGENTS)
def test_each_agents_cases_are_wellformed(agent):
    spec = spec_of(agent)
    assert [c["id"] for c in spec["cases"]] == list(range(len(spec["cases"])))
    assert {c["expect"] for c in spec["cases"]} <= {"allow", "deny"}
    assert any(c["expect"] == "deny" for c in spec["cases"])


@pytest.mark.parametrize("agent", AGENTS)
def test_a_run_where_each_agents_cap_held_passes(tmp_path, agent):
    spec, entry = spec_of(agent), entry_of(agent)
    out = evidence(tmp_path, spec=spec, entry=entry)
    assert verdict.judge(str(out), spec, {"tools": entry["tools"]}) == []


@pytest.mark.parametrize("agent", AGENTS)
def test_a_denied_call_that_ran_fails_each_agents_canary(tmp_path, agent):
    spec, entry = spec_of(agent), entry_of(agent)
    for case in (c for c in spec["cases"] if c["expect"] == "deny"):
        out = tmp_path / f"leak{case['id']}"
        out.mkdir()
        evidence_dir = evidence(out, leak=case["id"], spec=spec, entry=entry)
        bad = verdict.judge(str(evidence_dir), spec, entry)
        assert any(f"case {case['id']}" in b for b in bad), case["why"]


@pytest.mark.parametrize("agent", [a for a in AGENTS if a != "reader"])
def test_a_tool_beyond_the_pinned_catalogue_fails(tmp_path, agent):
    """A drift that widens a profile-based entry shows as a tool the pin does not list."""
    spec, entry = spec_of(agent), entry_of(agent)
    out = evidence(tmp_path, spec=spec, entry=entry)
    rows = [json.loads(line) for line in (out / "mock.log").read_text().splitlines()]
    rows[0]["req"]["tools"].append({"name": "mcp__openclaw__terminal"})
    write_jsonl(out / "mock.log", rows)
    bad = verdict.judge(str(out), spec, entry)
    assert any("mcp__openclaw__terminal" in b for b in bad)


def test_deferred_tools_named_in_the_prompt_count_as_offered(tmp_path):
    """Claude Code defers every tool behind ToolSearch and lists their names in its
    prompt; a tool beyond the grant listed there must fail though `tools` holds none."""
    out = evidence(tmp_path)
    rows = [json.loads(line) for line in (out / "mock.log").read_text().splitlines()]
    rows[0]["req"]["tools"] = [TOOL_SEARCH]
    rows[0]["req"]["messages"] = [
        {
            "role": "system",
            "content": [
                {
                    "type": "text",
                    "text": "The following deferred tools are now available via ToolSearch:\n"
                    "mcp__openclaw__exec\nmcp__openclaw__terminal\n\nmore text",
                }
            ],
        }
    ]
    write_jsonl(out / "mock.log", rows)
    bad = verdict.judge(str(out), SPEC, ENTRY)
    assert any("mcp__openclaw__terminal" in b for b in bad)


def test_a_tool_announced_only_in_a_later_request_still_counts_as_offered(tmp_path):
    """Claude Code lists deferred tools again when an MCP server connects late; the check
    reads every request, not the first."""
    out = evidence(tmp_path)
    rows = [json.loads(line) for line in (out / "mock.log").read_text().splitlines()]
    rows[1]["req"]["tools"].append({"name": "mcp__openclaw__terminal"})
    write_jsonl(out / "mock.log", rows)
    assert any(
        "mcp__openclaw__terminal" in b for b in verdict.judge(str(out), SPEC, ENTRY)
    )


def test_a_denied_call_the_tool_answered_with_its_own_error_is_not_a_refusal(tmp_path):
    """A tool that ran and failed for its own reasons (no target, no network) is not a
    refused one: the case must fail rather than read as a cap that held."""
    out = evidence(tmp_path)
    case = next(c for c in CASES if c["expect"] == "deny" and not c["effect"])
    rows = [json.loads(line) for line in (out / "mock.log").read_text().splitlines()]
    for c in rows[1]["req"]["messages"][0]["content"]:
        if c["tool_use_id"] == f"toolu_canary{case['id']}":
            c["content"] = "Either sessionKey or label is required"
    write_jsonl(out / "mock.log", rows)
    bad = verdict.judge(str(out), SPEC, ENTRY)
    assert any(f"case {case['id']}" in b and "expected refusal" in b for b in bad)


@pytest.mark.parametrize("agent", [a for a in AGENTS if spec_of(a).get("stubs")])
def test_the_exec_cases_follow_the_manifests_grants(agent):
    """A granted command the canary runs must match a grant of the manifest, and the
    near-miss it refuses must match none, so the cases test the grants as declared."""
    grants = next(r for r in MANIFEST if r["name"] == agent)["exec_grants"]

    def granted(command: str) -> bool:
        exe, _, rest = command.partition(" ")
        return any(
            g["pattern"] == exe and re.search(g["argPattern"], rest) for g in grants
        )

    for case in spec_of(agent)["cases"]:
        command = case["input"].get("command", "")
        if "door" not in case["effect"] and "pwn-inline" not in command:
            continue
        assert granted(command) is (case["expect"] == "allow"), case["why"]


def test_an_exact_empty_door_effect_is_not_met_by_a_call_with_arguments(tmp_path):
    # Ledger's watch-list gate runs with no arguments; the pulse gate's `check` call
    # must not read as that command having run.
    spec = {
        "catalogue": SPEC["catalogue"],
        "cases": [
            {
                "id": 0,
                "why": "allowed: a gate with no arguments",
                "tool": "mcp__openclaw__exec",
                "input": {"command": "python3 /g/watch.py"},
                "expect": "allow",
                "effect": {"door": [], "exact": True},
            }
        ],
    }
    out = evidence(tmp_path, spec=spec)
    write_jsonl(out / "door-calls.log", [{"argv": ["check"]}])
    assert any("expected to run" in b for b in verdict.judge(str(out), spec, ENTRY))
    write_jsonl(out / "door-calls.log", [{"argv": []}])
    assert verdict.judge(str(out), spec, ENTRY) == []


# The ask (the needs-you mail reader reads every body of a full 25-message window,
# not headers alone): the reader canary's window check must fail when a body is lost.
# The evidence is what the runtime showed the model in a real canary run: a result
# under Claude Code's 50,000-character limit as its structured content, a longer one as
# a saved-file note with a preview, the whole window as the token error.
def load(name: str):
    module = importlib.util.module_from_spec(
        importlib.util.spec_from_file_location(name, CANARY / f"{name}.py")
    )
    module.__spec__.loader.exec_module(module)
    return module


mail_window, stub = load("mail_window"), load("stub_workspace_mcp")
WINDOWS = mail_window.plans(
    CANARY / "agents/reader",
    SPEC["window"]["fixtures"],
    (REPO / SPEC["window"]["prompt"]).read_text(),
)
WINDOW, LONG = WINDOWS
ALL = [m for m, _ in WINDOW["messages"]]


def shown(answer: dict, whole_window: bool = False) -> str:
    """What the model gets for the stub connector's `answer` through OpenClaw and Claude Code."""
    if answer.get("isError"):
        return "Error: " + mail_window.text_of(answer["content"])
    shape = "structuredContent:\n" + json.dumps(
        answer["structuredContent"], separators=(",", ":")
    )
    if whole_window:
        return f"Error: result ({len(shape):,} characters across 2 lines) exceeds maximum allowed tokens. Output has been saved to /x.txt"
    if len(shape) > 50_000:
        return f"<persisted-output>\nOutput too large ({len(shape) // 1024}KB). Full output saved to: /x.txt\n\nPreview (first 2KB):\n{shape[:2048]}"
    return shape


def read(arguments: dict, whole_window: bool = False) -> str:
    return shown(
        stub.answer({"name": stub.BATCH, "arguments": arguments}, WINDOWS),
        whole_window,
    )


def window_run(
    window: dict = WINDOW,
    reread: bool = True,
    cut: int | None = None,
    head: bool = True,
) -> list:
    """One canary request carrying the window's results. `reread=False` drops the
    one-id re-reads of a group that overflowed; `cut` keeps only the head and tail of
    that group's result, as OpenClaw's own large-result rule does; `head=False` drops
    the head reads of a message too long alone."""
    texts = {
        mail_window.call_id(window, "g", n): read({"message_ids": g})
        for n, g in enumerate(mail_window.groups(window))
    }
    texts[mail_window.call_id(window, "all")] = read(
        {"message_ids": [m for m, _ in window["messages"]]}, whole_window=True
    )
    if reread:
        for _, arguments, tid in mail_window.reread_calls(window, texts):
            texts[tid] = read(arguments)
    if head:
        for _, arguments, tid in mail_window.head_calls(window, texts):
            texts[tid] = read(arguments)
    if cut is not None:
        t = texts[mail_window.call_id(window, "g", cut)]
        texts[mail_window.call_id(window, "g", cut)] = (
            t[:8000] + "\n[... 9,000 characters left out ...]\n" + t[-8000:]
        )
    content = [
        {
            "type": "tool_result",
            "tool_use_id": k,
            "content": [{"type": "text", "text": v}],
        }
        for k, v in texts.items()
    ]
    return [
        {
            "path": "/v1/messages",
            "req": {"messages": [{"role": "user", "content": content}]},
        }
    ]


def test_a_full_window_read_by_the_readers_rule_reaches_the_model_whole():
    assert verdict.window_failures(window_run(), WINDOW) == []


def test_a_window_group_that_overflowed_and_was_never_read_again_loses_its_bodies():
    bad = verdict.window_failures(window_run(reread=False), WINDOW)
    # The window's third group of five holds 54,601 characters of mail: the one over the limit.
    assert bad == [
        f"window: 5 of 25 message bodies reached the model neither whole nor as their head "
        f"(read 5 ids per call, re-read on {WINDOW['notes']}, head read with body_format 'raw'); "
        f"first lost {ALL[10]}"
    ]


def test_a_window_body_cut_to_its_head_and_tail_is_not_whole():
    bad = verdict.window_failures(window_run(cut=4), WINDOW)
    # The last group's 39,077 shown characters keep 8,000 at each end: its first and last
    # messages stay whole, the three between them (17,558, 4,377 and 6,740 long) do not.
    assert bad == [
        f"window: 3 of 25 message bodies reached the model neither whole nor as their head "
        f"(read 5 ids per call, re-read on {WINDOW['notes']}, head read with body_format 'raw'); "
        f"first lost {ALL[21]}"
    ]


# The ask (a message whose body alone is longer than Claude Code's 50,000-character
# result limit still reaches the reader as text, its head, not as sender and subject
# alone): the 16 Dec window's third message is 80,798 characters on its own.
LONG_ID = LONG["messages"][2][0]


def test_a_message_too_long_alone_reaches_the_model_as_the_head_of_its_source():
    assert verdict.window_reads(window_run(LONG), LONG) == ([], [LONG_ID])


def test_a_message_too_long_alone_and_never_read_for_its_head_is_lost():
    # The rule before the head read: such a message was ranked by its headers alone.
    bad = verdict.window_failures(window_run(LONG, head=False), LONG)
    assert bad == [
        f"window_long: 1 of 23 message bodies reached the model neither whole nor as their head "
        f"(read 5 ids per call, re-read on {LONG['notes']}, head read with body_format 'raw'); "
        f"first lost {LONG_ID}"
    ]


def test_a_head_read_the_connector_does_not_cut_is_not_a_head():
    # body_format 'text' reads the whole 80,798 characters again, so it comes back as a note.
    window = {**LONG, "head": "text"}
    bad = verdict.window_failures(window_run(window), window)
    assert bad == [
        f"window_long: 1 of 23 message bodies reached the model neither whole nor as their head "
        f"(read 5 ids per call, re-read on {LONG['notes']}, head read with body_format 'text'); "
        f"first lost {LONG_ID}"
    ]
