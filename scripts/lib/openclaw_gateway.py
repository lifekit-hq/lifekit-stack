"""Find the production OpenClaw gateway container from Python.

Every Python host script that acts on the gateway resolves it here, never with
its own `docker ps` filter (the gateway-by-resolver-in-scripts pre-commit hook
rejects one). This runs `openclaw_gateway_id` from openclaw-gateway.sh beside
it (issue 716), so the four compose labels and the refusal of a second match
live in that one file.

Compose stamps the project and service labels on the image it builds, so every
`docker run lifekit-openclaw:local` (a canary, a measurement gateway) carries
them too, and `docker ps` lists the newest container first: a lookup on those
two labels that takes the first id reads the canary.

    cid = openclaw_gateway.gateway_id(docker)   # "" when no gateway runs
    # GatewayLookupError: docker ps failed or several containers match; its
    # message is the shell library's own.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

LIB = Path(__file__).resolve().with_name("openclaw-gateway.sh")


class GatewayLookupError(Exception):
    """The gateway cannot be picked; the caller stops instead of guessing."""


def gateway_id(docker: str = "docker", timeout: float = 30) -> str:
    """The id of the one running production gateway, or "" when none runs."""
    try:
        p = subprocess.run(
            [
                "bash",
                "-c",
                'set -euo pipefail; source "$1"; openclaw_gateway_id',
                "openclaw-gateway",
                str(LIB),
            ],
            env={**os.environ, "DOCKER": docker},
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GatewayLookupError(f"openclaw-gateway: {LIB.name} failed: {exc}") from exc
    if p.returncode != 0:
        raise GatewayLookupError(
            p.stderr.strip() or f"openclaw-gateway: {LIB.name} exited {p.returncode}"
        )
    return p.stdout.strip()
