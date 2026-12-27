"""Two edits of a cron row that reconcile.py applies: cutting an older marked
block out of a prompt and listing a row's tools with some taken out."""

from __future__ import annotations


def cut_block(msg: str, old: dict | None) -> str:
    """The prompt without the marked block `old` ({start, end}), when it holds one."""
    if not old or old["start"] not in msg or old["end"] not in msg:
        return msg
    a = msg.index(old["start"])
    b = msg.index(old["end"], a) + len(old["end"])
    return (msg[:a].rstrip("\n") + "\n\n" + msg[b:].lstrip("\n")).rstrip("\n")


def wanted_tools(allow: list[str], turn: dict) -> list[str]:
    """The live tool list with the turn's tools_include added and tools_exclude out."""
    drop = turn.get("tools_exclude") or []
    add = [t for t in turn.get("tools_include") or [] if t not in allow]
    return [t for t in allow + add if t not in drop]
