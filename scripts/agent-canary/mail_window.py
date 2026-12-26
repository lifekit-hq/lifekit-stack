"""The reader canary's mail windows: real inbox pages read through the real runtime.

A window is the messages one search page held (at most 25). Each message here has the
length of one message of a real window (agents/reader/window*.json), in that window's
order, and the connector's text layout (google_workspace_mcp 2.1.0: a header block, a
`--- BODY ---` line and the body, the messages joined by `\\n---\\n\\n` under a
`Retrieved <n> messages:` line). The text itself is filler, since real mail is personal;
what the runtime's result limit counts is length and line breaks, so the filler keeps a
real body's line rate (one break per 104 characters, as in that window).

A message longer than the runtime's limit on its own cannot arrive whole however it is
grouped. For it the reader's prompt names a head read (`body_format 'raw'`), which the
connector cuts at RAW_CUT characters of the message's source (raw_head()): the source's
routing headers, as long as the fixture's `routing_headers`, then the start of its
quoted-printable text part.

The stub connector answers a batch read with result() or raw_result(); the mock model
follows the group size, the overflow notes and the head read the reader's prompt names
(plan()); the verdict checks each message's block, or a long message's head, arrived
whole (arrived_whole(), arrived()).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

TOOL = "mcp__openclaw__google-workspace__get_gmail_messages_content_batch"
LINE = "Canary body text standing in for a real message of this length. " * 2
GROUP = re.compile(r"at most (\d+) ids per call")
NOTES = re.compile(r"When a result says ('[^']+'(?:,? or '[^']+')*)")
HEAD = re.compile(r"once more for that id alone with body_format '(\w+)'")
# google_workspace_mcp 2.1.0 cuts a body_format 'raw' read at this many characters of the
# decoded source and appends CUT_MARK (gmail_helpers.RAW_BODY_TRUNCATE_LIMIT and
# gmail_tools._truncate_content).
RAW_CUT = 20_000
CUT_MARK = "\n\n[Content truncated...]"
ROUTING_LINE = (
    "X-Canary-Routing: a routing header standing in for a real one of this source"
)


def message_id(n: int) -> str:
    """Gmail's id shape: 16 lowercase hex digits."""
    return f"19b5{n:012x}"


def heading(mid: str) -> str:
    """The connector's header lines for one message, up to its body label."""
    return (
        f"Subject: Canary window message {mid}\n"
        "From: Canary Sender <canary@example.invalid>\n"
        "Date: Sat, 26 Dec 2026 08:00:00 +0000\n"
        f"Message-ID: <{mid}@example.invalid>\n"
        "To: owner@example.invalid\n"
        f"Message ID: {mid}\n"
        f"Web Link: https://mail.google.com/mail/u/0/#all/{mid}\n"
    )


def block(mid: str, size: int) -> str:
    """One message as the connector prints it, exactly `size` characters long."""
    head = heading(mid) + "\n--- BODY ---\n"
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


def source(mid: str, size: int, routing: int) -> str:
    """The message's decoded source: `routing` characters of routing headers, a blank
    line, the text part's headers and the block's body as quoted-printable lines of 76
    characters (75 and a soft break `=`), all with CRLF line ends as Gmail serves them."""
    head, lines = "", ROUTING_LINE[:70] + "\r\n"
    while len(head) < routing:
        head += lines
    part = (
        "\r\n\r\n--canary-boundary\r\n"
        'Content-Type: text/plain; charset="UTF-8"\r\n'
        "Content-Transfer-Encoding: quoted-printable\r\n\r\n"
    )
    text = block(mid, size).split("\n--- BODY ---\n", 1)[1].replace("\n", " ")
    qp = "=\r\n".join(text[i : i + 75] for i in range(0, len(text), 75))
    return head[:routing] + part + qp + "\r\n--canary-boundary--\r\n"


def raw_head(mid: str, size: int, routing: int) -> str:
    """One message as the connector prints a body_format 'raw' read of it."""
    raw = source(mid, size, routing)
    if len(raw) > RAW_CUT:
        raw = raw[:RAW_CUT] + CUT_MARK
    return heading(mid) + f"\n--- RAW MIME ---\n{raw}\n"


def result(ids: list[str], sizes: dict[str, int]) -> str:
    """The connector's text for one batch read of `ids`."""
    return f"Retrieved {len(ids)} messages:\n\n" + "\n---\n\n".join(
        block(i, sizes[i]) for i in ids
    )


def raw_result(ids: list[str], sizes: dict[str, int], routing: dict[str, int]) -> str:
    """The connector's text for one batch read of `ids` with body_format 'raw'."""
    return f"Retrieved {len(ids)} messages:\n\n" + "\n---\n\n".join(
        raw_head(i, sizes[i], routing[i]) for i in ids
    )


def plan(fixture: Path, prompt: str, first: int = 0) -> dict:
    """One window's messages (ids from `first` on, so windows never share one), and the
    reading rule the prompt names: its group size (none means the whole window in one
    call), the overflow notes on which it reads a group again one id at a time (none
    means it never does), and the body_format it reads a message long on its own with
    once more (none means it never does)."""
    data = json.loads(fixture.read_text())
    sizes = data["sizes"]
    group, notes, head = GROUP.search(prompt), NOTES.search(prompt), HEAD.search(prompt)
    return {
        "key": fixture.stem.replace("-", "_"),
        "messages": [[message_id(first + n), s] for n, s in enumerate(sizes)],
        "routing_headers": data.get("routing_headers"),
        "group": int(group.group(1)) if group else len(sizes),
        "notes": re.findall(r"'([^']+)'", notes.group(1)) if notes else [],
        "head": head.group(1) if head else None,
    }


def plans(folder: Path, fixtures: list[str], prompt: str) -> list[dict]:
    """Every window the cases file names, in its order."""
    out, first = [], 0
    for name in fixtures:
        out.append(plan(folder / name, prompt, first))
        first += len(out[-1]["messages"])
    return out


def call_id(window: dict, kind: str, at: object = "") -> str:
    """A window read's tool_use id: `g<n>` for group n, `all` for the whole window in
    one call, `s<id>` for a message read alone, `h<id>` for its head read."""
    return f"toolu_{window['key']}_{kind}{at}"


def overflowed(window: dict, text: str) -> bool:
    """Whether a result is one of the notes the prompt reads a group again on."""
    return any(n in text for n in window["notes"])


def arrived(expected: str, text: str) -> bool:
    """Whether a result holds `expected` whole, as plain text or as the JSON string of
    the structured content Claude Code shows the model."""
    return expected in text or json.dumps(expected)[1:-1] in text


def arrived_whole(mid: str, size: int, text: str) -> bool:
    """Whether a result holds the message's whole block."""
    return arrived(block(mid, size), text)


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
        [TOOL, {"message_ids": g}, call_id(window, "g", n)]
        for n, g in enumerate(groups(window))
    ]
    if len(calls) > 1:
        ids = [m for m, _ in window["messages"]]
        calls.append([TOOL, {"message_ids": ids}, call_id(window, "all")])
    return calls


def reread_calls(window: dict, results: dict) -> list[list]:
    """The step the prompt's rule takes next: each id of a group whose result is an
    overflow note, read again in a call of its own. `results` maps tool_use ids to
    their text."""
    return [
        [TOOL, {"message_ids": [mid]}, call_id(window, "s", mid)]
        for n, g in enumerate(groups(window))
        if overflowed(window, results.get(call_id(window, "g", n), ""))
        for mid in g
    ]


def head_calls(window: dict, results: dict) -> list[list]:
    """The step after that: each message whose own read is an overflow note too, read
    once more with the body_format the prompt names for it."""
    if not window["head"]:
        return []
    return [
        [
            TOOL,
            {"message_ids": [mid], "body_format": window["head"]},
            call_id(window, "h", mid),
        ]
        for mid, _ in window["messages"]
        if overflowed(window, results.get(call_id(window, "s", mid), ""))
    ]
