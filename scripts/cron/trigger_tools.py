"""The tools a cron trigger script calls, held to its row's toolsAllow, and the
commands it runs through exec, held to its agent's exec grants.

OpenClaw 2026.12.14 gives a trigger script only the tools its row's toolsAllow
grants (docs/runbook.md, "What gating the mail reader takes"), but its save
check lets any built-in tool through, so a gate calling exec on a row without
exec saves and then fails on every tick. A tool call is what that save check
reads as one, a bare name(...) the script does not declare and JavaScript
does not define, and MCP.<server>.<tool>(...); unlike the save check, a call
in a branch counts too, since it fails on every tick that takes the branch.

The script's exec runs under the row agent's exec policy, and a trigger run
cannot wait for an approval: on an agent that asks on a miss, a command no
allowlist entry covers is denied on every tick that runs it (ledger-pulse,
Dec 23-24, 2026: "exec denied: Automation runs cannot wait for interactive
exec approval").
"""

from __future__ import annotations

import re

from memory_paths import command_granted, exec_grants

JS_STRING = re.compile(
    r"\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`", re.S
)
JS_SKIP = re.compile(r"//[^\n]*|/\*.*?\*/|" + JS_STRING.pattern, re.S)
JS_NAME = r"[A-Za-z_$][\w$]*"
JS_WORDS = set(
    "async await case catch class const delete do else for function if import in"
    " instanceof let new of return super switch throw typeof var void while with"
    " yield".split()
)
# CODE_MODE_RESERVED_GLOBAL_NAMES in OpenClaw 2026.12.14, then the Node globals
# a script may call bare that are not tools.
JS_GLOBALS = set(
    "ALL_TOOLS API MCP agents catalog clearTimeout globalThis json load log"
    " namespaces nodes phase results setTimeout skills store text tools"
    " yield_control AggregateError Array ArrayBuffer Atomics BigInt BigInt64Array"
    " BigUint64Array Boolean DataView Date Error EvalError FinalizationRegistry"
    " Float32Array Float64Array Function Infinity Int16Array Int32Array Int8Array"
    " Intl JSON Map Math NaN Number Object Promise Proxy RangeError ReferenceError"
    " Reflect RegExp Set SharedArrayBuffer String Symbol SyntaxError TextDecoder"
    " TextEncoder TypeError URIError Uint16Array Uint32Array Uint8Array"
    " Uint8ClampedArray WeakMap WeakRef WeakSet WebAssembly console decodeURI"
    " decodeURIComponent encodeURI encodeURIComponent escape eval isFinite isNaN"
    " parseFloat parseInt undefined unescape"
    " atob btoa clearImmediate clearInterval fetch queueMicrotask setImmediate"
    " setInterval structuredClone".split()
)


def trigger_calls(source: str) -> tuple[set[str], set[tuple[str, str | None]], bool]:
    """(bare tool names, (MCP server, tool or None) pairs, whether MCP is used
    other than as MCP.<server>) in a trigger script."""
    code = JS_SKIP.sub(lambda m: " " if m.group().startswith("/") else '""', source)
    declared = set(
        re.findall(rf"\b(?:const|let|var|function\*?|class)\s+({JS_NAME})", code)
    )
    for group in re.findall(
        r"\b(?:const|let|var)\s*([{\[][^=;]*)=|\bfunction\b[^(]*\(([^)]*)\)"
        rf"|\(([^()]*)\)\s*=>|\bcatch\s*\(([^)]*)\)|({JS_NAME})\s*=>",
        code,
    ):
        declared.update(re.findall(JS_NAME, "".join(group)))
    known, bare = JS_WORDS | JS_GLOBALS | declared, set()
    for m in re.finditer(rf"({JS_NAME})\s*\(", code):
        if m.group(1) not in known and not code[: m.start()].rstrip().endswith("."):
            bare.add(m.group(1))
    mcp, unread = set(), False
    for m in re.finditer(rf"(?<![\w$.])MCP\b(\s*\??\.\s*({JS_NAME}))?", code):
        if not m.group(2):
            unread = True
            continue
        tool = re.match(rf"\s*\??\.\s*({JS_NAME})\s*\(", code[m.end() :])
        mcp.add((m.group(2), tool.group(1) if tool else None))
    return bare, mcp, unread


def trigger_tool_gaps(source: str, allow: list[str] | None) -> list[str]:
    """The calls in a trigger script that `allow` (a row's toolsAllow) does not
    grant. Entries are read as OpenClaw reads them: any letter case, `*` globs,
    and `<server>__<tool>` naming an MCP tool, whose server and tool match the
    script's MCP.<server>.<tool> with dashes and underscores ignored. No list
    or a `*` grants every bare tool, and so does a `group:` entry, which this
    check does not expand; only a `<server>__` entry grants an MCP call, as at
    run time."""

    def glob(pat: str) -> re.Pattern:
        return re.compile(".*".join(map(re.escape, pat.split("*"))), re.I)

    def squash(s: str) -> str:
        return re.sub(r"[-_]", "", s).lower()

    bare, mcp, unread = trigger_calls(source)
    entries = [str(e) for e in allow or []]
    gaps = []
    if allow is not None and not any(
        e == "*" or e.startswith("group:") for e in entries
    ):
        pats = [glob(re.sub(r"[^A-Za-z0-9_$*:]", "_", e)) for e in entries]
        pats += [glob(e) for e in entries]
        gaps += sorted(n for n in bare if not any(p.fullmatch(n) for p in pats))
    servers = [e.split("__", 1) for e in entries if "__" in e]
    for server, tool in sorted(mcp, key=str):
        if not any(
            squash(s) == squash(server)
            and (tool is None or glob(squash(t)).fullmatch(squash(tool)))
            for s, t in servers
        ):
            gaps.append(f"MCP.{server}" + (f".{tool}" if tool else ""))
    if unread:
        gaps.append("MCP other than as MCP.<server>")
    return gaps


def trigger_exec_commands(source: str) -> list[str | None]:
    """The command of each exec({command: ...}) call in a trigger script, in
    source order. None stands for a call whose command is not one plain string
    literal (a variable, a concatenation, a template with ${...}, an escape):
    no check can hold such a command to an allowlist, so it counts as a gap."""

    def mask(m: re.Match, strings: bool) -> str:
        t = m.group()
        if t.startswith("/"):
            return " " * len(t)
        return t[0] + " " * (len(t) - 2) + t[-1] if strings else t

    # Same length as the source, so an offset in one is the offset in the other.
    shape = JS_SKIP.sub(lambda m: mask(m, True), source)
    code = JS_SKIP.sub(lambda m: mask(m, False), source)
    out: list[str | None] = []
    for m in re.finditer(r"(?<![\w$.])exec\s*\(", shape):
        obj = re.match(r"\s*\{([^{}]*)\}\s*\)", shape[m.end() :])
        key = obj and re.search(r"(?<![\w$])command\s*:\s*", obj.group(1))
        if not key:
            out.append(None)
            continue
        at = m.end() + obj.start(1) + key.end()
        lit = JS_STRING.match(code, at)
        after = shape[lit.end() :].lstrip()[:1] if lit else ""
        body = lit.group()[1:-1] if lit else ""
        if (
            not lit
            or after not in (",", "}")
            or "\\" in body
            or (lit.group().startswith("`") and "${" in body)
        ):
            out.append(None)
            continue
        out.append(body)
    return out


def trigger_exec_gaps(source: str, grants: list[dict]) -> list[str]:
    """The exec commands of a trigger script that `grants` (an agent's allowlist
    entries, scripts/agents/manifest.yaml) do not cover, as OpenClaw's
    allowlist reads them; an unreadable command is always a gap."""
    gaps = []
    for command in trigger_exec_commands(source):
        if command is None:
            gaps.append("an exec command that is not one plain string")
        elif not command_granted(command, grants):
            gaps.append(repr(command))
    return gaps


def trigger_exec_refusal(source: str, agent: str | None) -> str:
    """Why the reconciler refuses a declared trigger script for the exec it runs
    as its row's agent, or "" when every command is granted."""
    if not trigger_exec_commands(source):
        return ""
    if not agent:
        return (
            "runs exec, so the row names its agent, whose exec grants in"
            " scripts/agents/manifest.yaml must cover it"
        )
    gaps = trigger_exec_gaps(source, exec_grants(agent))
    if not gaps:
        return ""
    return (
        f"runs {', '.join(gaps)}, which no exec grant of agent {agent} in"
        " scripts/agents/manifest.yaml covers"
    )
