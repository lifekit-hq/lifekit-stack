#!/usr/bin/env python3
"""Send each pending host step of the last deploy to the Infinitary Inbox.

A deploy that ends needs-host-step (or failed with steps pending) writes the
steps to /var/lib/lifekit/deploy-state.json, and nothing reads them but a person
reading the deploy log. This pass sends one note per step through kit-relay's
`deploy` sender, so the first mate files a task for it, or skips it when an open
task already names the component. Nothing is installed here.

The request id names the component, the commit its install stamp holds (12 hex,
`none` when unstamped) and the ISO week. The Inbox records a request id once, so
the pass keeps no state: it sends what is pending every hour, a repeat is a
no-op, and a step nobody ran comes again the next week. A step whose component
was stamped after the state file was written is already installed: it is skipped
until the next deploy rewrites the file. With no state file yet (a host before
its first deploy) there is nothing to send, and the pass exits 0.

Runs hourly as the admin account (lifekit-host-steps-inbox.timer). Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

STATE = Path("/var/lib/lifekit/deploy-state.json")
STAMPS = Path("/var/lib/lifekit/installed")
RELAY = "/usr/local/libexec/kit-relay"
RELAY_TIMEOUT_S = 60
# kit-relay: the Inbox did not confirm (app closed, Inbox off, rate limit).
TRY_LATER = 75
RUNBOOK = 'lifekit-stack docs/runbook.md, "Deploy ends needs host step"'


def stamp(stamps: Path, component: str) -> tuple[str, float | None]:
    """(commit, installed-at epoch) of a component's install stamp; ("none", None) when unusable."""
    try:
        data = json.loads((stamps / component).read_text())
        at = datetime.fromisoformat(data["at"]).timestamp()
        commit = data["commit"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return "none", None
    return (commit[:12] if re.fullmatch(r"[0-9a-f]{40}", commit) else "none"), at


def notes(state: dict, stamps: Path, week: str) -> list[tuple[str, str]]:
    """(request id, body) for each step the last deploy left and nobody has installed since."""
    out = []
    for step in state.get("steps", []):
        component = step["component"]
        commit, installed_at = stamp(stamps, component)
        if installed_at is not None and installed_at > state["at"]:
            continue
        body = (
            f"Host step pending: {component}.\n"
            f"Why: {step.get('why', 'unknown')}. Deploy commit: {state.get('commit', '')[:12] or 'unknown'}"
            f" (deploy state: {state.get('state', 'unknown')}).\n"
            f"Command: {step['command']}\n"
            f"File a task to run it, unless an open task already names {component}.\n"
            f"{RUNBOOK}.\n"
        )
        out.append((f"dep-{component}-{commit}-{week}", body))
    return out


def send(relay: str, rid: str, body: str) -> int:
    env = {
        "HOME": os.environ["HOME"],
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "SSH_ORIGINAL_COMMAND": f"note {rid}",
    }
    proc = subprocess.run(
        [relay, "deploy"],
        input=body.encode(),
        env=env,
        stdout=subprocess.DEVNULL,
        timeout=RELAY_TIMEOUT_S,
        check=False,
    )
    return proc.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--state", type=Path, default=STATE)
    parser.add_argument("--stamps", type=Path, default=STAMPS)
    parser.add_argument("--relay", default=RELAY)
    args = parser.parse_args(argv)
    try:
        state = json.loads(args.state.read_text())
    except FileNotFoundError:
        # A host before its first deploy: bootstrap-vps.sh enables this timer and
        # only deploy.sh writes the file. An unreadable or malformed file still
        # fails the unit, since that is a broken host rather than a new one.
        print(f"no deploy state yet ({args.state}): nothing to send")
        return 0
    year, week, _ = datetime.now(UTC).isocalendar()
    failed = False
    for rid, body in notes(state, args.stamps, f"{year}-W{week:02d}"):
        status = send(args.relay, rid, body)
        if status == 0:
            print(f"in the Inbox: {rid}")
        else:
            print(f"not sent ({status}): {rid}", file=sys.stderr)
            # A closed app is retried next hour; anything else fails the unit.
            failed = failed or status != TRY_LATER
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
