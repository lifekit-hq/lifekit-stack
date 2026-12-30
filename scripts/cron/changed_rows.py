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


FILE_PLACEHOLDER = re.compile(r"\{\{file:([^}]+)\}\}")


def named_paths(value) -> tuple[set[str], set[str]]:
    """(files read as text, files read as they are) a declaration names itself:
    {file: p} and {{file:p}} are texts, a trigger's source is not."""
    texts: set[str] = set()
    raw: set[str] = set()
    if isinstance(value, dict):
        for k, v in value.items():
            if k == "file" and isinstance(v, str):
                texts.add(v)
            elif k == "source" and isinstance(v, str):
                raw.add(v)
            else:
                t, r = named_paths(v)
                texts |= t
                raw |= r
    elif isinstance(value, list):
        for v in value:
            t, r = named_paths(v)
            texts |= t
            raw |= r
    elif isinstance(value, str):
        texts |= set(FILE_PLACEHOLDER.findall(value))
    return texts, raw


def referenced_paths(value) -> set[str]:
    """Every repo file a declaration reads: {file: p}, {{file:p}}, a trigger's
    source, and each file a {{file:p}} inside a file read as text names, at any
    depth (reconcile.text() expands the placeholders of a {file: p} file)."""
    texts, raw = named_paths(value)
    # Read at HEAD only: a file that only the old text included is reached
    # through a file whose include changed, and that file is in the diff.
    todo, seen = list(texts), set()
    while todo:
        rel = todo.pop()
        if rel in seen:
            continue
        seen.add(rel)
        try:
            body = (REPO / rel).read_text()
        except OSError:
            # It stays in the set, and the apply stops on it as a bad manifest.
            continue
        todo += FILE_PLACEHOLDER.findall(body)
    return seen | raw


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
        # YAML reads paused_until as a datetime.date, which json cannot encode.
        uses_model = "{{cron_model}}" in json.dumps(job, default=str)
        if (
            before.get(job["name"]) != job
            or referenced_paths(job) & paths
            or (uses_model and model_moved)
        ):
            out.add(job["name"])
    print(f"rows changed since {since[:7]}: {', '.join(sorted(out)) or 'none'}")
    return out, model_moved
