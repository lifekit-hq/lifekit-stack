#!/usr/bin/env python3
"""The vault model pass's way to Kit, from the host (issue 917).

    kit.py needs-you open <args>    record an owner call in Kit's needs-you ledger
                                    (needs_you.py open); prints its JSON

It runs Kit's own installed skills/needs-you/needs_you.py inside the production
gateway container with `docker exec`. Kit's main session raises every open entry
at its next needs-you digest.

The gateway is the one scripts/lib/openclaw-gateway.sh picks: no container, or
more than one, is exit 1 before any exec. DOCKER overrides the docker binary.

KIT_DRY_RUN=<dir> is the rehearsal (docs/runbook.md "Vault writer (host
timers)"): nothing reaches the gateway. The arguments are appended to
needs-you.jsonl in that directory and the answer is ok.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

LIB = Path(__file__).resolve().parents[1] / "lib" / "openclaw-gateway.sh"
NEEDS_YOU = "/home/node/.openclaw/agents/kit/workspace/skills/needs-you/needs_you.py"
USAGE = "usage: kit.py needs-you open <needs_you.py open args>"
TIMEOUT = 120


def die(msg: str, code: int = 1) -> None:
    print(f"kit.py: {msg}", file=sys.stderr)
    sys.exit(code)


def docker() -> str:
    return os.environ.get("DOCKER") or "docker"


def gateway() -> str:
    res = subprocess.run(
        ["bash", "-c", 'source "$1" && openclaw_gateway_id', "_", str(LIB)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if res.returncode != 0:
        die(res.stderr.strip() or "cannot pick the openclaw-gateway container")
    gw = res.stdout.strip()
    if not gw:
        die("no running openclaw-gateway container in compose project openclaw")
    return gw


def run(argv: list[str]) -> int:
    try:
        res = subprocess.run(argv, capture_output=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        die(f"no answer from the gateway within {TIMEOUT}s")
    sys.stdout.write(res.stdout.decode(errors="replace"))
    sys.stderr.write(res.stderr.decode(errors="replace"))
    return res.returncode


def main(argv: list[str]) -> int:
    dry = os.environ.get("KIT_DRY_RUN")
    if dry:
        Path(dry).mkdir(parents=True, exist_ok=True)
    if len(argv) >= 3 and argv[1:3] == ["needs-you", "open"]:
        if dry:
            with (Path(dry) / "needs-you.jsonl").open("a") as f:
                f.write(json.dumps(argv[3:]) + "\n")
            print(json.dumps({"ok": True, "dry_run": True}))
            return 0
        gw = gateway()
        return run([docker(), "exec", gw, "python3", NEEDS_YOU, "open", *argv[3:]])
    die(USAGE, 64)
    return 64


if __name__ == "__main__":
    sys.exit(main(sys.argv))
