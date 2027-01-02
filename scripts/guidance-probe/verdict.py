#!/usr/bin/env python3
"""Reads back one guidance probe run and says, per agent and per kind of turn
(a chat turn, a light-context cron row), which shared blocks and which USER.md
its model request carried.

    verdict.py <out dir>

An agent the plan lists shows each of its blocks exactly once in the prompt
(twice would be the old copy left beside the plugin's). An agent it does not list
shows none. A turn that loads workspace bootstrap files shows the shared USER.md
line and never the workspace's own USER.md text. A light-context cron row loads
none of them by design (`--light-context`: "skip workspace bootstrap file
injection"), so it is judged by its SOUL.md: where that is out, USER.md is not
expected, and where it is in, USER.md must be the shared one. A turn that made no model request is red, never a pass. Exit 0
when every line is as planned; 1 otherwise, with each miss named as
`MISS <block> <agent> <kind>`.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

USER_MARKER = "SHARED-USER-MARKER: the owner is a probe."
KINDS = {"turn": "probe-turn:", "cron": "probe-cron:"}


def text_of(node) -> str:
    """Every string under a request, so a prompt that moved between `system`,
    a message and a tool result is still found."""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "\n".join(text_of(x) for x in node)
    if isinstance(node, dict):
        return "\n".join(text_of(v) for v in node.values())
    return ""


def requests(out: Path) -> list[str]:
    log = out / "mock.log"
    rows = []
    for line in log.read_text().splitlines() if log.exists() else []:
        try:
            req = json.loads(line).get("req") or {}
        except ValueError:
            continue
        if req.get("messages") is not None:
            rows.append(text_of(req))
    return rows


def judge(out: Path) -> list[str]:
    plan = json.loads((out / "plan.json").read_text())
    names = plan["files"]
    seen = requests(out)
    lines = []
    for agent in plan["agents"]:
        for kind, marker in KINDS.items():
            mine = [r for r in seen if f"{marker}{agent['id']} " in r]
            if not mine:
                lines.append(f"MISS no-request {agent['id']} {kind}")
                continue
            prompt = mine[0]
            for file, block in names.items():
                want = 1 if file in agent["blocks"] else 0
                have = prompt.count(plan["blocks"][block])
                if have != want:
                    lines.append(
                        f"MISS {block} {agent['id']} {kind} (wanted {want}, found {have})"
                    )
                else:
                    lines.append(f"ok {block} {agent['id']} {kind}: {have}")
            if not agent["shared_user"]:
                continue
            loaded = f"Persona of the {agent['id']} probe agent." in prompt
            good = prompt.count(USER_MARKER) == 1
            stale = f"STALE-WORKSPACE-USER-{agent['id']}" in prompt
            state = (
                f"SOUL.md {'in' if loaded else 'out'}, shared text {'in' if good else 'out'},"
                f" workspace text {'in' if stale else 'out'}"
            )
            if stale or (loaded and not good) or (not loaded and good):
                lines.append(f"MISS USER.md {agent['id']} {kind} ({state})")
            else:
                lines.append(f"ok USER.md {agent['id']} {kind} ({state})")
    return lines


if __name__ == "__main__":
    lines = judge(Path(sys.argv[1]))
    print("\n".join(lines))
    sys.exit(1 if any(ln.startswith("MISS") for ln in lines) else 0)
