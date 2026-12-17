"""Kit's web search on its workspace-confined turns (issue 1034).

Kit's search is Claude Code's WebSearch, and Kit's file tools are confined to
its workspace (issue 1096); OpenClaw 2026.12.14 drops WebSearch from every
turn of a confined agent. compose/openclaw-gateway/keep-native-websearch.py
patches the image so a confined turn keeps WebSearch alone.

The fixture is the compiled selection block from OpenClaw 2026.12.14's
dist/prepare.runtime chunk, byte for byte, plus the closing brace of the
turn-policy `if` it opens. Each test runs the patcher on a
dist tree holding it, then runs the patched block in node with the backend's
default kept tools, so the lists below are what the real code selects.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
PATCHER = REPO / "compose/openclaw-gateway/keep-native-websearch.py"
FIXTURE = REPO / "scripts/tests/fixtures/openclaw-2026.12.14-managed-native-tools.mjs"

needs_node = pytest.mark.skipif(
    shutil.which("node") is None, reason="node not installed"
)

# The block's free names: o = sender-restricted turn, s = delegated execution,
# n and r = the policy and kept-tool results it assigns. The helpers stand in
# for OpenClaw's config readers and its sandbox status; everything they feed is
# the block's own logic. The block awaits the sandbox status, so it runs in an
# async function. Prints the native tools the turn launches Claude Code with.
HARNESS = """
const resolveEffectiveToolFsWorkspaceOnly = ({ cfg }) => cfg.workspaceOnly === true;
const resolveExecConfigState = () => ({ host: "gateway" });
const resolveSandboxRuntimeStatusAsync = async () => ({ sandboxed: turn.sandboxed === true });
const turn = JSON.parse(process.argv[1]);
let t = { config: { workspaceOnly: turn.workspaceOnly }, sessionEntry: {},
          cliToolAvailability: turn.cap };
const e = { backendId: "claude-cli", bundleMcp: true, canEnforceExactToolAvailability: true,
            policyAgentId: "kit", projectNativeToolAuthority: (names) => names,
            resolveManagedNativeTools: () => ["Agent", "Workflow", "WebSearch"] };
const o = turn.senderRestricted === true;
const s = turn.delegated === true;
let n;
let r = [];
(async () => {
%BLOCK%
console.log(JSON.stringify(t.cliToolAvailability.native));
})();
"""

# The ai-brief row runs as Kit with a `read`-only tool cap.
READ_CAP = {"native": [], "openClaw": ["read"]}


def run_patcher(dist: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(PATCHER), str(dist)],
        capture_output=True,
        text=True,
        check=False,
    )


def dist_tree(tmp_path: Path, block: str) -> Path:
    # Built OpenClaw carries the selection in a main chunk and a worker chunk;
    # both copies here hold the main chunk's block.
    dist = tmp_path / "dist"
    (dist / "worker").mkdir(parents=True)
    (dist / "prepare.runtime-rxtDYIts.mjs").write_text(block)
    (dist / "worker" / "worker-chunk-AKqBHUqx.mjs").write_text(block)
    return dist


def launched_native_tools(block: str, **turn) -> list[str]:
    out = subprocess.run(
        [
            shutil.which("node"),
            "-e",
            HARNESS.replace("%BLOCK%", block),
            json.dumps(turn),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(out.stdout)


@pytest.fixture
def patched(tmp_path: Path) -> list[str]:
    dist = dist_tree(tmp_path, FIXTURE.read_text())
    result = run_patcher(dist)
    assert result.returncode == 0, result.stderr
    return [
        (dist / "prepare.runtime-rxtDYIts.mjs").read_text(),
        (dist / "worker" / "worker-chunk-AKqBHUqx.mjs").read_text(),
    ]


@needs_node
def test_confined_turn_keeps_websearch_alone(patched):
    for block in patched:
        assert launched_native_tools(block, workspaceOnly=True) == ["WebSearch"]


@needs_node
def test_unconfined_turn_keeps_every_configured_tool(patched):
    for block in patched:
        assert launched_native_tools(block, workspaceOnly=False) == [
            "Agent",
            "Workflow",
            "WebSearch",
        ]


@needs_node
@pytest.mark.parametrize(
    "turn",
    [
        {"senderRestricted": True},
        {"delegated": True},
        {"cap": READ_CAP},
        {"sandboxed": True},
    ],
    ids=["restricted-sender", "delegated", "tool-cap", "sandboxed"],
)
def test_restricted_confined_turns_keep_no_native_tool(patched, turn):
    for block in patched:
        assert launched_native_tools(block, workspaceOnly=True, **turn) == []


def test_unknown_shape_fails_the_build(tmp_path):
    # A later OpenClaw that reorders the condition must not ship unpatched.
    original = FIXTURE.read_text()
    reshaped = original.replace("&&!o&&!s&&!c&&!f?", "&&!c&&!o&&!s&&!f?")
    dist = dist_tree(tmp_path, original)
    (dist / "worker" / "worker-chunk-AKqBHUqx.mjs").write_text(reshaped)
    result = run_patcher(dist)
    assert result.returncode != 0
    assert "worker-chunk-AKqBHUqx.mjs" in result.stderr
    assert "does not know" in result.stderr
    # The chunk it could patch is left as built too: no half-patched image.
    assert (dist / "prepare.runtime-rxtDYIts.mjs").read_text() == original


def test_missing_selection_fails_the_build(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.mjs").write_text("export const x = 1;\n")
    result = run_patcher(dist)
    assert result.returncode != 0
    assert "no file" in result.stderr
