"""Kit's read-only file grants (scripts/agents/manifest.yaml, the cat to find rows).

Intent (LIS-586): the owner said "I am done with approving all the crap"; 15 of
the 22 exec approvals Kit asked for in chat on Dec 26 and 27, 2026 were reads of
its workspace, the vault or OpenClaw's docs. They run unasked now; a read
elsewhere, by a relative path, or one that writes or runs something still asks.
`granted` reads the grants as OpenClaw does, a pipeline only when every part
matches; the offline check against OpenClaw's own evaluator is in the pull
request that added these grants.
"""

from __future__ import annotations

import pytest
from test_agents_reconcile import REPO, granted

KIT_CHAT_READS = REPO / "scripts/tests/fixtures/kit-chat-reads.txt"

# A relative path (the exec call may set any workdir, so it can name any file)
# and a directory above the three roots.
STILL_ASK = {'grep -l "## Journal" -r memory', "ls /home/node"}


def test_kits_chat_reads_run_unasked_but_a_relative_path_or_home():
    reads = [
        ln
        for ln in KIT_CHAT_READS.read_text().splitlines()
        if ln.strip() and not ln.startswith("#")
    ]
    assert len(reads) == 15
    assert {c for c in reads if not granted(c)} == STILL_ASK


@pytest.mark.parametrize(
    "command",
    [
        # Two the scheduled runs were denied (Dec 22 and 27, 2026), by full path.
        "cat /home/node/memory/system/goals.md",
        "cat /home/node/.openclaw/agents/kit/workspace/state/deadlines.json",
        "cat -n /app/docs/tools/exec.md /home/node/memory/README.md",
        "tail -n +5 /home/node/memory/README.md",
        "wc -l /home/node/memory/README.md /app/docs/tools/exec.md",
        "sed -n '10,$p' /app/docs/tools/exec.md",
        "grep -e foo -e 'bar baz' /home/node/memory/README.md",
        "grep -rn --include='*.md' approval /app/docs",
        "find /home/node/memory -name '*.md' -type f -mtime -7",
        "find /app/docs -maxdepth 2 -iname '*lobster*' -o -iname '*card*' -print",
        "grep kcal /home/node/memory/domains/health.md | wc -l",
    ],
)
def test_each_read_command_runs_unasked_on_a_path_under_kits_roots(command):
    assert granted(command)


@pytest.mark.parametrize(
    "command",
    [
        "cat /etc/hostname",
        "cat /home/node/memory/../../.openclaw/agents/finance/workspace/AGENTS.md",
        "cat /home/node/memoryX/notes.md",
        "cat /home/node/.openclaw/agents/kit/workspace-old/state/deadlines.json",
        # Relative, as a scheduled run sent it on Dec 27, 2026.
        "cat state/deadlines.json",
        "head -c 100 /etc/hostname",
        "ls",
        "ls /home/node/memory/..",
        "grep -r token /home/node/.openclaw",
        "grep -r token",
        # A space in the pattern cannot pass a relative file off as part of it.
        "grep 'new page' relfile /home/node/memory/README.md",
        "grep -e x relfile /home/node/memory/README.md",
        "grep relfile -e x /home/node/memory/README.md",
        "grep x /home/node/memory/README.md -f /etc/hostname",
        "grep -f /etc/hostname /home/node/memory/README.md",
        "find . -name x",
        "wc --files0-from=/tmp/list",
        # Writes and runs.
        "sed -i s/a/b/ /home/node/memory/README.md",
        "sed -n '1w /tmp/out' /home/node/memory/README.md",
        "sed -n 1e /home/node/memory/README.md",
        "tail -f /home/node/memory/README.md",
        "find /home/node/memory -delete",
        "find /home/node/memory -name x -exec rm {} +",
        "find /home/node/memory -fprint /tmp/out",
        "cat /home/node/memory/README.md > /home/node/memory/copy.md",
        "grep x /home/node/memory/README.md | tee /home/node/memory/out",
    ],
)
def test_a_read_elsewhere_or_one_that_writes_or_runs_still_asks(command):
    assert not granted(command)
