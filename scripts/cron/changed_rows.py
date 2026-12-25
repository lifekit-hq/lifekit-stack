"""Which declared cron rows a change since a commit altered (reconcile.py apply --since)."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import yaml

REPO = Path(os.environ.get("CRON_REPO") or Path(__file__).resolve().parents[2])


def git_out(*args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(REPO), *args], capture_output=True, text=True
    )
    if done.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout


def referenced_paths(value) -> set[str]:
    """Every repo file a declaration reads: {file: p}, {{file:p}}, a trigger's source."""
    found: set[str] = set()
    if isinstance(value, dict):
        for k, v in value.items():
            if k in ("file", "source") and isinstance(v, str):
                found.add(v)
            else:
                found |= referenced_paths(v)
    elif isinstance(value, list):
        for v in value:
            found |= referenced_paths(v)
    elif isinstance(value, str):
        found |= {m.group(1) for m in re.finditer(r"\{\{file:([^}]+)\}\}", value)}
    return found


def changed_rows(manifest: dict, since: str | None) -> tuple[set[str] | None, bool]:
    """(None, True) with no `since`: every row. Otherwise (names of the declared rows a change since commit `since` altered, whether
    the cron model changed).

    A row is altered when its declaration differs from the one at `since`, it is
    new there, or a file it reads changed. An unreadable old manifest alters
    every row: an apply that cannot tell what changed converges them all.
    """
    if since is None:
        return None, True
    paths = set(git_out("diff", "--name-only", since, "HEAD").split())
    model_moved = bool(
        paths
        & {"scripts/lib/cron-model.sh", "compose/openclaw-gateway/platform.patch.json"}
    )
    try:
        old = yaml.safe_load(git_out("show", f"{since}:scripts/cron/manifest.yaml"))
        before = {j["name"]: j for j in old["jobs"]}
    except (RuntimeError, yaml.YAMLError, KeyError, TypeError):
        return {j["name"] for j in manifest["jobs"]}, True
    out = set()
    for job in manifest["jobs"]:
        uses_model = "{{cron_model}}" in json.dumps(job)
        if (
            before.get(job["name"]) != job
            or referenced_paths(job) & paths
            or (uses_model and model_moved)
        ):
            out.add(job["name"])
    print(f"rows changed since {since[:7]}: {', '.join(sorted(out)) or 'none'}")
    return out, model_moved
