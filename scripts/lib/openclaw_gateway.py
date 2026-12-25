"""Find the production OpenClaw gateway container from Python.

The Python side of scripts/lib/openclaw-gateway.sh (issue 716): the same four
compose labels and the same refusal when more than one running container
matches, so a Python host script never picks one of several. Every Python
script that acts on the gateway resolves it here, never with its own `docker
ps` filter; the gateway-by-resolver-in-scripts pre-commit hook rejects one.

Compose stamps the project and service labels on the image it builds, so every
`docker run lifekit-openclaw:local` (a canary, a measurement gateway) carries
them too, and `docker ps` lists the newest container first: a lookup on those
two labels that takes the first id reads the canary. Only compose's own
container carries oneoff=False and the project's working dir.
OPENCLAW_GATEWAY_WORKDIR overrides the working dir, as it does for the shell
library.

    cid = openclaw_gateway.gateway_id(docker)   # "" when no gateway runs
    # GatewayLookupError: docker ps failed (DockerPsFailed) or several match
    # (MoreThanOneGateway); the message says which, in the shell library's words.
"""

from __future__ import annotations

import os
import subprocess

DEFAULT_WORKDIR = "/srv/lifekit-stack/compose/openclaw"


class GatewayLookupError(Exception):
    """The gateway cannot be picked; the caller stops instead of guessing."""


class DockerPsFailed(GatewayLookupError):
    """docker ps failed or timed out: unknown, not "no gateway"."""


class MoreThanOneGateway(GatewayLookupError):
    """More than one running container matches all four labels."""


def workdir() -> str:
    return os.environ.get("OPENCLAW_GATEWAY_WORKDIR") or DEFAULT_WORKDIR


def filters() -> list[str]:
    """The `docker ps` filter arguments that select the production gateway."""
    out: list[str] = []
    for label in (
        "com.docker.compose.project=openclaw",
        "com.docker.compose.service=openclaw-gateway",
        "com.docker.compose.oneoff=False",
        f"com.docker.compose.project.working_dir={workdir()}",
    ):
        out += ["--filter", f"label={label}"]
    return out


def gateway_id(docker: str = "docker", timeout: float = 30) -> str:
    """The id of the one running production gateway, or "" when none runs."""
    try:
        ps = subprocess.run(
            [docker, "ps", "-q", *filters()],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DockerPsFailed(_ps_failed(str(exc))) from exc
    if ps.returncode != 0:
        raise DockerPsFailed(_ps_failed(ps.stderr.strip()[-200:]))
    ids = ps.stdout.split()
    if len(ids) > 1:
        raise MoreThanOneGateway(
            f"openclaw-gateway: refusing to act: {len(ids)} running containers match "
            "the production gateway (compose project openclaw, service "
            f"openclaw-gateway, working dir {workdir()}): "
            f"{_names(docker, timeout) or ' '.join(ids)}. Stop the extra one "
            "(a rehearsal or throwaway gateway) and re-run."
        )
    return ids[0] if ids else ""


def _ps_failed(detail: str) -> str:
    text = "openclaw-gateway: docker ps failed; cannot find the gateway container"
    return f"{text}: {detail}" if detail else text


def _names(docker: str, timeout: float) -> str:
    """The matching containers' names for the refusal, or "" if unreadable."""
    try:
        ps = subprocess.run(
            [docker, "ps", *filters(), "--format", "{{.Names}}"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return " ".join(ps.stdout.split()) if ps.returncode == 0 else ""
