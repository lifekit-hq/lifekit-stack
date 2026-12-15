#!/usr/bin/env python3
"""captain_hold - the firstmate home's captain-hold primitive, as the Calls page shows it.

`Hub` wraps `fm-captain-hold.sh` and `tasks-axi` (every call a subprocess, so the
home's own gates apply); `one_line`, `slug` and `item_id` are the small text
helpers its callers build item ids and one-line reasons with. Shared by
scripts/kit-held/kit_held.py (Kit's held items) and scripts/unrouted/unrouted.py
(the hub check); installed beside kit_held.py by
scripts/kit-relay/install-kit-relay.sh. Not a command: nothing here runs on its own.
"""

from __future__ import annotations

import json
import re
import shlex
import os
import subprocess
import tempfile
from pathlib import Path

TIMEOUT = 60


def one_line(text: str) -> str:
    return " ".join(re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", text).split())


def slug(key: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", key.lower()).strip("-")


def item_id(base: str, n: int) -> str:
    return base if n == 1 else f"{base}-{n}"


class Hub:
    """The firstmate home's captain-hold primitive, the one the Calls page
    shows. Every call is a subprocess so the home's own gates apply."""

    def __init__(self, home: str):
        self.home = home
        self.hold_cmd = str(Path(home) / "bin" / "fm-captain-hold.sh")
        self.tasks = shlex.split(os.environ.get("TASKS_AXI", "tasks-axi"))

    def run(self, argv: list[str]) -> subprocess.CompletedProcess:
        return subprocess.run(
            argv,
            cwd=self.home,
            env={**os.environ, "FM_HOME": self.home},
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            check=False,
        )

    def state(self, item: str) -> str:
        """open (held for the captain), closed, or absent."""
        res = self.run([self.hold_cmd, "open", item, "--distinguish-absent"])
        states = {0: "open", 1: "closed", 3: "absent"}
        if res.returncode not in states:
            raise RuntimeError(
                f"fm-captain-hold open {item} exit {res.returncode}: {one_line(res.stderr)[:200]}"
            )
        return states[res.returncode]

    def hold(self, item: str, title: str | None, reason: str) -> None:
        argv = [self.hold_cmd, "hold", item, "--reason", reason]
        if title:
            argv += ["--title", title]
        res = self.run(argv)
        if res.returncode != 0:
            raise RuntimeError(
                f"fm-captain-hold hold {item} exit {res.returncode}: {one_line(res.stderr)[:200]}"
            )

    def reopen(self, item: str, reason: str) -> None:
        """Put a closed item back under its hold with a new reason."""
        res = self.run([*self.tasks, "reopen", item])
        if res.returncode != 0:
            raise RuntimeError(
                f"tasks-axi reopen {item} exit {res.returncode}: {one_line(res.stderr)[:200]}"
            )
        self.hold(item, None, reason)

    def close(self, item: str, why: str) -> None:
        """Close a held item the owner no longer needs to answer, recording why
        in place of the owner's words."""
        with tempfile.TemporaryDirectory() as tmp:
            note = Path(tmp) / "decision.txt"
            note.write_text(why + "\n", encoding="utf-8")
            res = self.run(
                [self.hold_cmd, "answer", item, "--decision-file", str(note)]
            )
        if res.returncode != 0:
            raise RuntimeError(
                f"fm-captain-hold answer {item} exit {res.returncode}: {one_line(res.stderr)[:200]}"
            )

    def retitle(self, item: str, title: str) -> None:
        res = self.run([*self.tasks, "update", item, "--title", title])
        if res.returncode != 0:
            raise RuntimeError(
                f"tasks-axi update {item} exit {res.returncode}: {one_line(res.stderr)[:200]}"
            )

    def decision(self, item: str) -> str | None:
        """The owner's recorded words on a closed item, else None."""
        res = self.run([*self.tasks, "show", item, "--full"])
        if res.returncode != 0:
            raise RuntimeError(
                f"tasks-axi show {item} exit {res.returncode}: {one_line(res.stderr)[:200]}"
            )
        raw = next(
            (
                ln[len("  body: ") :]
                for ln in res.stdout.splitlines()
                if ln.startswith("  body: ")
            ),
            "",
        )
        try:
            body = json.loads(raw)
        except ValueError:
            body = raw
        answers = re.findall(r"^Captain decision:\n(.*?)(?:\n\n|\Z)", body, re.M | re.S)
        return answers[-1].strip() if answers else None
