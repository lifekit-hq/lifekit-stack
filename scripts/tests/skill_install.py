"""Install one row of scripts/skills/manifest.yaml into a scratch state dir.

The per-skill tests used to run each skill's own ensure-*.sh; since issue 912 a
skill is a manifest row and scripts/skills/reconcile.py installs it. This runs
`reconcile.py apply --no-check` on a manifest holding just that row (its fetches
and upstream copy dropped unless kept: they need the network), with the fake
gateway of fake_skill_gateway.py as `docker`.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
RECONCILE = REPO / "scripts/skills/reconcile.py"
FAKE = Path(__file__).resolve().parent / "fake_skill_gateway.py"


def row(name: str) -> dict:
    rows = yaml.safe_load((REPO / "scripts/skills/manifest.yaml").read_text())["skills"]
    return next(r for r in rows if r["name"] == name)


def install(
    tmp_path: Path,
    name: str,
    state: Path,
    *,
    mode: tuple[str, ...] = ("apply", "--no-check"),
    keep_fetch: bool = False,
    patch: dict | None = None,
    **env: str,
) -> subprocess.CompletedProcess:
    """Run the reconciler for skill `name` against host state dir `state`.

    `patch` replaces keys of the row, e.g. a fetch pointed at a local file.
    """
    r = dict(row(name))
    if not keep_fetch:
        r.pop("fetch", None)
    r.update(patch or {})
    manifest = tmp_path / f"skills-{name}.yaml"
    manifest.write_text(yaml.safe_dump({"skills": [r]}))
    bindir = tmp_path / "skill-bin"
    bindir.mkdir(exist_ok=True)
    docker = bindir / "docker"
    docker.write_text(f'#!/bin/sh\nexec {sys.executable} {FAKE} "$@"\n')
    docker.chmod(0o755)
    return subprocess.run(
        [sys.executable, str(RECONCILE), *mode],
        env={
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "FAKE_STATE": str(state),
            "FAKE_CALLS": str(tmp_path / "skill-calls.jsonl"),
            "OPENCLAW_CONFIG_DIR": str(state),
            "SKILLS_MANIFEST": str(manifest),
            **env,
        },
        capture_output=True,
        text=True,
    )
