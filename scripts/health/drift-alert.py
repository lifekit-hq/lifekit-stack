#!/usr/bin/env python3
"""Daily health declarations alert: run `reconcile.py --check` and tell the
owner when a copy of a health-page value no longer holds it (issue 1039). A page
edit triggers no deploy, so deploy.sh alone would not see it.

Run by lifekit-health-declarations.timer as the deploy account. Three outcomes,
nothing else:

  agree     silent, exit 0
  drift     one `act` envelope through notify-relay (docs/message-format.md),
            exit 0. The timer is daily, so a drift nobody fixed is reported
            again each day.
  failure   the check could not run or the relay did not accept the envelope:
            the reason goes to stderr (the journal) and the exit is 1. That
            fails the service, which the unit gauge reports and the "host
            systemd unit is down or failed" rule alerts on.

The envelope carries the check's own lines, which name copies and fields and
never a value. notify-relay is internal to the compose network, so it is POSTed
from inside its own container with `docker exec`; no port is published and no
secret is read. DOCKER overrides the docker binary (tests).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

CHECK = Path(__file__).resolve().with_name("reconcile.py")
DOCKER = os.environ.get("DOCKER", "docker")
CHECK_TIMEOUT = 600
POST_TIMEOUT = 60
# Runs inside the notify-relay container (node, no curl): envelope on stdin.
POST_JS = (
    "let b='';"
    "process.stdin.on('data',d=>b+=d).on('end',async()=>{"
    "const r=await fetch('http://127.0.0.1:'+(process.env.NOTIFY_RELAY_PORT||8090)+'/notify',"
    "{method:'POST',headers:{'content-type':'application/json'},body:b});"
    "console.log(r.status+' '+await r.text());process.exit(r.ok?0:1)})"
)


def envelope(check_stdout: str) -> dict:
    lines = check_stdout.strip().splitlines()
    names = [line[:22].strip() for line in lines if line[22:].startswith(" drift ")]
    return {
        "level": "act",
        "source": "host",
        "subject": "health-declarations",
        "headline": f"Health values drifted: {', '.join(names)}"[:780],
        "body": "A copy of a value on the vault health page no longer holds it.",
        "detail": "\n".join(lines),
        "action": "run the fix in the detail, then bash "
        "/srv/lifekit-stack/scripts/check-health-declarations.sh",
    }


def post(env: dict) -> None:
    """POST the envelope to notify-relay; raise RuntimeError on any refusal."""
    ps = subprocess.run(
        [
            DOCKER,
            "ps",
            "-q",
            "--filter",
            "label=com.docker.compose.project=compose",
            "--filter",
            "label=com.docker.compose.service=notify-relay",
        ],
        capture_output=True,
        text=True,
        timeout=POST_TIMEOUT,
    )
    cid = ps.stdout.split()[0] if ps.returncode == 0 and ps.stdout.split() else ""
    if not cid:
        raise RuntimeError(
            "no running notify-relay container in compose project compose"
        )
    out = subprocess.run(
        [DOCKER, "exec", "-i", cid, "node", "-e", POST_JS],
        input=json.dumps(env),
        capture_output=True,
        text=True,
        timeout=POST_TIMEOUT,
    )
    if out.returncode != 0:
        raise RuntimeError(
            f"notify-relay refused the envelope: {(out.stdout + out.stderr).strip()}"
        )


def main() -> int:
    try:
        res = subprocess.run(
            [sys.executable, str(CHECK), "--check"],
            capture_output=True,
            text=True,
            timeout=CHECK_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        print(f"health check timed out after {CHECK_TIMEOUT}s", file=sys.stderr)
        return 1
    print(res.stdout.strip())
    if res.returncode == 0:
        return 0
    if res.returncode != 1:
        print(
            f"health check failed (exit {res.returncode}): {res.stderr.strip()}",
            file=sys.stderr,
        )
        return 1
    try:
        post(envelope(res.stdout))
    except (RuntimeError, subprocess.TimeoutExpired, OSError) as exc:
        print(
            f"health values drifted but the alert was not delivered: {exc}",
            file=sys.stderr,
        )
        return 1
    print("health drift alert sent")
    return 0


if __name__ == "__main__":
    sys.exit(main())
