"""Kit's "Answer shape (every reply)" block: the reader seed carries Kit's wording exactly,
and the block holds the plain-hyphen rule. Kit's SOUL.md is the source; ensure-agents.sh
copies the block into the reader's workspace on every deploy.
"""

from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
KIT_SOUL = REPO / "defaults/agents/kit/workspace/SOUL.md"
READER_SOUL = REPO / "defaults/agents/reader/workspace/SOUL.md"
HEADING = "## Answer shape (every reply)"


def section(text: str) -> str:
    lines = text.splitlines(keepends=True)
    start = lines.index(HEADING + "\n")
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")),
        len(lines),
    )
    return "".join(lines[start:end]).strip("\n") + "\n"


def test_reader_seed_carries_kits_block_exactly():
    assert section(READER_SOUL.read_text(encoding="utf-8")) == section(
        KIT_SOUL.read_text(encoding="utf-8")
    )


def test_block_keeps_the_plain_hyphen_rule():
    block = section(KIT_SOUL.read_text(encoding="utf-8"))
    assert "—" not in block and "–" not in block
