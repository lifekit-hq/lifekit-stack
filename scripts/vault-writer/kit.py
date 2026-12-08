#!/usr/bin/env python3
"""The vault model pass's two ways to Kit, from the host (issue 917).

    kit.py decide <envelope file>   one owner call through the relay's decide verb;
                                    prints its one kit-relay-decide.v1 line and
                                    exits with the relay's status
    kit.py needs-you open <args>    record a filed call in Kit's needs-you ledger
                                    (needs_you.py open); prints its JSON

Both run Kit's own installed skills inside the production gateway container
with `docker exec`, as the `memory-vault-cleanup` cron did from Kit's session:
the decide envelope goes through skills/secondmate-relay/relay.sh, so it reaches
fleet-policy under Kit's relay key with actor `kit` and the same request id
(`kit-dec-<UTC date>-<sha256 of the envelope>`), and the ledger entry is written
by skills/needs-you/needs_you.py in Kit's workspace. Kit's main session raises
every open entry at its next needs-you digest.

The gateway is the one scripts/lib/openclaw-gateway.sh picks: no container, or
more than one, is exit 1 before any exec. DOCKER overrides the docker binary.

KIT_DRY_RUN=<dir> is the rehearsal (docs/runbook.md "Vault writer (host
timers)"): nothing reaches the gateway. decide keeps the envelope in the
directory and answers `filed` for a call and `recorded` for a self call, with a
`dry-<sha256 prefix>` id; needs-you open appends its arguments to
needs-you.jsonl there and answers ok.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

LIB = Path(__file__).resolve().parents[1] / "lib" / "openclaw-gateway.sh"
SKILLS = "/home/node/.openclaw/agents/kit/workspace/skills"
RELAY = f"{SKILLS}/secondmate-relay/relay.sh"
NEEDS_YOU = f"{SKILLS}/needs-you/needs_you.py"
# relay.sh decide reads a file: the envelope is copied in on stdin to a temp file
# inside the container, which is removed whatever the relay answers.
DECIDE_SH = (
    'f=$(mktemp) || exit 1; cat > "$f"; sh "$0" decide "$f"; s=$?; rm -f "$f"; exit $s'
)
USAGE = "usage: kit.py decide <envelope file> | kit.py needs-you open <needs_you.py open args>"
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


def run(argv: list[str], data: bytes | None = None) -> int:
    try:
        res = subprocess.run(argv, input=data, capture_output=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        die(f"no answer from the gateway within {TIMEOUT}s")
    sys.stdout.write(res.stdout.decode(errors="replace"))
    sys.stderr.write(res.stderr.decode(errors="replace"))
    return res.returncode


def dry_decide(out: Path, data: bytes) -> int:
    try:
        env = json.loads(data)
    except ValueError:
        env = None
    if not isinstance(env, dict) or env.get("kind") not in ("call", "self"):
        print(json.dumps({"schema": "kit-relay-decide.v1", "verdict": "refused",
                          "message": "dry run: not a call or self envelope"}))  # fmt: skip
        return 2
    cid = "dry-" + hashlib.sha256(data).hexdigest()[:12]
    (out / f"decide-{cid}.json").write_bytes(data)
    verdict = "filed" if env["kind"] == "call" else "recorded"
    line = {"schema": "kit-relay-decide.v1", "request_id": cid, "actor": "kit",
            "verdict": verdict, "id": cid, "dry_run": True}  # fmt: skip
    if env.get("rows"):
        line["rows"] = env["rows"]
    print(json.dumps(line))
    return 0


def main(argv: list[str]) -> int:
    dry = os.environ.get("KIT_DRY_RUN")
    if dry:
        Path(dry).mkdir(parents=True, exist_ok=True)
    if len(argv) == 3 and argv[1] == "decide":
        try:
            data = Path(argv[2]).read_bytes()
        except OSError as exc:
            die(f"cannot read the envelope: {exc}", 64)
        if not data.strip():
            die("the envelope file is empty", 64)
        if dry:
            return dry_decide(Path(dry), data)
        gw = gateway()
        return run([docker(), "exec", "-i", gw, "sh", "-c", DECIDE_SH, RELAY], data)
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
