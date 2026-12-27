"""The relay skill's cron exception (skills/secondmate-relay/SKILL.md) against the
cron prompts that send a kit-cards fault note through the relay."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SKILL_MD = REPO / "skills/secondmate-relay/SKILL.md"


def test_every_cron_card_fault_note_is_named_in_the_relay_exception(tmp_path):
    """A cron turn may send only the fault notes the skill's cron exception names,
    so a prompt that runs `card.py fault` for a card the list omits has its note
    refused. The card's name is the one card.py writes at the head of the note.
    The message files are read, not the created rows: the today brief, Sunday
    review and goal check-in reach live rows only as blocks."""
    exception = next(
        line
        for line in SKILL_MD.read_text().splitlines()
        if line.startswith("Never send anything from a cron")
    )
    listed = re.search(r"a `kit-cards` card \(([^)]*)\)", exception).group(1)
    names = {
        re.sub(r"^the ", "", n.strip().lower())
        for n in re.split(r",| or ", listed)
        if n.strip()
    }

    noted = {}
    for path in sorted((REPO / "scripts/cron/messages").rglob("*.md")):
        for tail in re.findall(r"card\.py fault (.*)", path.read_text()):
            command = re.split(r"`| then ", tail, maxsplit=1)[0]
            flags = []
            if card := re.search(r"--card (\w+)", command):
                flags += ["--card", card.group(1)]
            if label := re.search(r"--label '([^']+)'", command):
                flags += ["--label", label.group(1)]
            out = subprocess.run(
                [
                    "python3",
                    str(REPO / "skills/kit-cards/card.py"),
                    "fault",
                    "src",
                    "err",
                    *flags,
                ],
                env={**os.environ, "KIT_WORKSPACE": str(tmp_path)},
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            noted[path.relative_to(REPO).as_posix()] = out.split(":", 1)[0]

    assert (
        "scripts/cron/messages/ai-brief.md" not in noted
    )  # read-only row: no exec, no relay note
    missing = {msg: card for msg, card in noted.items() if card.lower() not in names}
    assert (
        not missing
    ), f"cron prompts whose fault note the relay exception does not name: {missing}"
