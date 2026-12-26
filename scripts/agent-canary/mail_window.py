"""The reader canary's mail window: a full inbox page read through the real runtime.

A full window is the 25 messages one search page holds. Each message here has the
length of one message of a real window (agents/reader/window.json), in that window's
order, and the connector's text layout (google_workspace_mcp 2.1.0: a header block, a
`--- BODY ---` line and the body, the messages joined by `\\n---\\n\\n` under a
`Retrieved <n> messages:` line). The text itself is filler, since real mail is personal;
what the runtime's result limit counts is length and line breaks, so the filler keeps a
real body's line rate (one break per 104 characters, as in that window).

The stub connector answers a batch read with result(); the mock model follows the
group size and the overflow notes the reader's prompt names (plan()); the verdict checks
each message's block arrived whole (arrived_whole()).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

TOOL = "mcp__openclaw__google-workspace__get_gmail_messages_content_batch"
LINE = "Canary body text standing in for a real message of this length. " * 2
GROUP = re.compile(r"at most (\d+) ids per call")
NOTES = re.compile(r"When a result says ('[^']+'(?:,? or '[^']+')*)")


def message_id(n: int) -> str:
    """Gmail's id shape: 16 lowercase hex digits."""
    return f"19b5{n:012x}"


def block(mid: str, size: int) -> str:
    """One message as the connector prints it, exactly `size` characters long."""
    head = (
        f"Subject: Canary window message {mid}\n"
        "From: Canary Sender <canary@example.invalid>\n"
        "Date: Sat, 26 Dec 2026 08:00:00 +0000\n"
        f"Message-ID: <{mid}@example.invalid>\n"
        "To: owner@example.invalid\n"
        f"Message ID: {mid}\n"
        f"Web Link: https://mail.google.com/mail/u/0/#all/{mid}\n"
        "\n--- BODY ---\n"
    )
    end = f"[end of {mid}]\n"
    room = size - len(head) - len(end)
    if room < 0:
        raise ValueError(
            f"message {mid}: {size} characters is shorter than its headers"
        )
    lines, body = LINE[:103] + "\n", ""
    while len(body) < room:
        body += lines
    return head + body[:room] + end


def result(ids: list[str], sizes: dict[str, int]) -> str:
    """The connector's text for one batch read of `ids`."""
    return f"Retrieved {len(ids)} messages:\n\n" + "\n---\n\n".join(
        block(i, sizes[i]) for i in ids
    )


def plan(fixture: Path, prompt: str) -> dict:
    """The window's messages, and the reading rule the prompt names: its group size
    (none means the whole window in one call) and the overflow notes on which it reads
    a group again one id at a time (none means it never does)."""
    sizes = json.loads(fixture.read_text())["sizes"]
    group, notes = GROUP.search(prompt), NOTES.search(prompt)
    return {
        "messages": [[message_id(n), s] for n, s in enumerate(sizes)],
        "group": int(group.group(1)) if group else len(sizes),
        "notes": re.findall(r"'([^']+)'", notes.group(1)) if notes else [],
    }


def overflowed(window: dict, text: str) -> bool:
    """Whether a result is one of the notes the prompt reads a group again on."""
    return any(n in text for n in window["notes"])


def arrived_whole(mid: str, size: int, text: str) -> bool:
    """Whether a result holds the message's whole block, as plain text or as the JSON
    string of the structured content Claude Code shows the model."""
    whole = block(mid, size)
    return whole in text or json.dumps(whole)[1:-1] in text


def groups(window: dict) -> list[list[str]]:
    ids = [m for m, _ in window["messages"]]
    k = window["group"]
    return [ids[i : i + k] for i in range(0, len(ids), k)]


def text_of(content) -> str:
    """A tool_result's text as the model reads it: a string, or its text blocks joined."""
    if isinstance(content, str):
        return content
    return "".join(c.get("text", "") for c in content or [] if isinstance(c, dict))


def first_calls(window: dict) -> list[list]:
    """The mock model's first window step: one call per group, and, when the rule
    splits the window, the whole window in one call as the control that shows the
    runtime's note on a result over its limit."""
    calls = [
        [TOOL, {"message_ids": g}, f"toolu_window_g{n}"]
        for n, g in enumerate(groups(window))
    ]
    if len(calls) > 1:
        ids = [m for m, _ in window["messages"]]
        calls.append([TOOL, {"message_ids": ids}, "toolu_window_all"])
    return calls


def reread_calls(window: dict, results: dict) -> list[list]:
    """The step the prompt's rule takes next: each id of a group whose result is an
    overflow note, read again in a call of its own. `results` maps tool_use ids to
    their text."""
    return [
        [TOOL, {"message_ids": [mid]}, f"toolu_window_s{mid}"]
        for n, g in enumerate(groups(window))
        if overflowed(window, results.get(f"toolu_window_g{n}", ""))
        for mid in g
    ]
