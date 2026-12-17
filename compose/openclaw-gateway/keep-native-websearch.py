#!/usr/bin/env python3
"""Keep Claude Code's WebSearch on workspace-confined claude-cli turns.

OpenClaw empties its list of kept Claude Code tools (WebSearch, Agent,
Workflow) on any turn of an agent with `tools.fs.workspaceOnly`. Kit has that
setting (issue 1096), and Kit's web search is Claude Code's WebSearch with no
OpenClaw provider (issue 1034), so Kit had no web search at all. WebSearch
runs on Anthropic's side and opens no file, so keeping it leaves the
workspace confinement of OpenClaw's file tools as it was. Agent and Workflow
stay dropped. Upstream made the same exception for sandboxed chats
(openclaw/openclaw#223818), not for workspace-only ones; this patch exists
until it does (asked in openclaw/openclaw#224733).

Usage: keep-native-websearch.py <OpenClaw dist dir>

Edits the built code in place. It exits non-zero, failing the image build,
when no file holds the condition or a file holds it in another shape: an
OpenClaw bump that moved it must re-port or drop this patch, never ship
without it silently.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Every compiled copy of the managed-tools selection calls the backend's
# resolver with this argument; the file list follows the bundler's chunking.
MARKER = "resolveManagedNativeTools?.({config"

# OpenClaw 2026.12.14, the managed-tools selection in dist/prepare.runtime as
# built: o = sender-restricted turn, s = delegated execution, c = workspace-only,
# f = sandboxed or exec-host turn, t.cliToolAvailability set = a turn with an
# explicit tool cap. 2026.12.2 had no f; 2026.12.14 added it to this condition.
CONDITION = (
    "t.cliToolAvailability===void 0&&!o&&!s&&!c&&!f"
    "?[...e.resolveManagedNativeTools?.({config:t.config,agentId:e.policyAgentId})??[]]:[]"
)
# Workspace-only turns keep WebSearch alone; the other cases are unchanged,
# and the later policy filter still drops it where `web_search` is denied,
# search is off or an OpenClaw provider is set. Sandboxed turns keep f's
# unchanged result, so they still keep no native tool.
KEEP_WEBSEARCH = (
    "t.cliToolAvailability===void 0&&!o&&!s&&!f"
    "?[...e.resolveManagedNativeTools?.({config:t.config,agentId:e.policyAgentId})??[]]"
    ".filter(x=>!c||x===`WebSearch`):[]"
)


def patch(dist: Path) -> list[Path]:
    """Patch every file under dist that selects the managed tools; return them.

    Every file is checked before any is written, so a refusal leaves dist as it was.
    """
    found: dict[Path, str] = {}
    for path in sorted(dist.rglob("*")):
        if path.suffix not in {".mjs", ".js"} or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        if MARKER not in text:
            continue
        if text.count(MARKER) != text.count(CONDITION):
            raise SystemExit(
                f"keep-native-websearch: {path} selects Claude Code's kept tools in a shape "
                "this patch does not know; re-port or drop the patch for this OpenClaw version"
            )
        found[path] = text
    if not found:
        raise SystemExit(
            f"keep-native-websearch: no file under {dist} selects Claude Code's kept tools; "
            "re-port or drop the patch for this OpenClaw version"
        )
    for path, text in found.items():
        path.write_text(text.replace(CONDITION, KEEP_WEBSEARCH), encoding="utf-8")
    return list(found)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[0], file=sys.stderr)
        print("usage: keep-native-websearch.py <OpenClaw dist dir>", file=sys.stderr)
        return 2
    for path in patch(Path(argv[1])):
        print(f"keep-native-websearch: patched {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
