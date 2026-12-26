"""The job scratch rule of reconcile.py (docs/runbook.md, "Job scratch").

OpenClaw puts a row's scratch into every run's prompt beside its message
(2026.11.5 on), and `cron list` leaves scratch out, so each declared model-turn
row takes its own `openclaw cron scratch <id> --json` call, a few seconds
apiece. A command row runs no model and is not read. The manifest declares no
scratch, so text there is a second prompt no review saw. The reconciler reports
it and never writes it: the text is someone's words, and removing it is the
operator's step after saving it.
"""

from __future__ import annotations

import json
import subprocess
from typing import Callable


class Unreadable(Exception):
    """A row's scratch could not be read: the check cannot run (exit 3)."""


def pick_json(out: str, key: str) -> dict | None:
    """The first JSON object with the key: the CLI may print log lines too."""
    dec = json.JSONDecoder()
    for i, ch in enumerate(out):
        if ch != "{":
            continue
        try:
            obj, _ = dec.raw_decode(out, i)
        except ValueError:
            continue
        if isinstance(obj, dict) and key in obj:
            return obj
    return None


def read_scratch(
    call: Callable[..., subprocess.CompletedProcess],
    manifest: dict,
    ctx: dict,
    clean: Callable[[str], str],
) -> None:
    """ctx["scratch"]: the scratch (content, revision) of each declared live
    model-turn row that has one. `call(*args)` runs `openclaw <args>` in the
    gateway; `clean` masks what an error line must not print."""
    ctx["scratch"] = {}
    for job in manifest["jobs"]:
        live = ctx["live"].get(job["name"])
        if live is None or job["name"] in ctx["dupes"]:
            continue
        if (live.get("payload") or {}).get("kind") != "agentTurn":
            continue
        try:
            r = call("cron", "scratch", live["id"], "--json")
        except subprocess.TimeoutExpired as e:
            raise Unreadable(f"reading {job['name']}'s scratch timed out") from e
        out = pick_json(r.stdout, "currentRevision") if r.returncode == 0 else None
        if out is None:
            raise Unreadable(
                f"could not read {job['name']}'s scratch: {clean(r.stderr.strip()[-300:])}"
            )
        if isinstance(out.get("scratch"), dict):
            ctx["scratch"][job["name"]] = out["scratch"]


def scratch_drift(held: dict | None) -> str | None:
    """The drift detail for a row's scratch, or None when it holds no text.
    It names the length and revision, never the text."""
    if not held or not str(held.get("content") or "").strip():
        return None
    return (
        f"scratch holds {len(held['content'])} characters (revision"
        f" {held.get('revision')}) the manifest does not declare, and every run's"
        ' prompt carries them: save and remove them (docs/runbook.md, "Job scratch")'
    )
