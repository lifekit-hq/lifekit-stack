#!/usr/bin/env python3
"""Replay each host unit's write contract in its own sandbox (issue 918).

The unit class of the capability gauge's write-contract smokes. Runs as root, as
the gauge unit's `ExecStartPre=+` line, because only root can start a transient
unit under another account: for each unit smoke `actor-contracts.py --smokes`
defines, one `systemd-run` as the unit's User, with ProtectSystem=strict and the
unit's own ReadWritePaths and ReadOnlyPaths, probes the directory its contract declares a write in
(the write must land) and one it never touches (the write must be refused).

Root runs no code from the checkout: the definitions come from the lint run as
the admin account (runuser), are treated as untrusted input and checked strictly
(an existing non-root account, absolute paths of plain characters with no `.` or
`..` part), and the command is built here, with this file's own copy of the
probe (PROBE_SH, kept equal to the lint's by a test). install-host-gauges.sh
installs this file root-owned to /usr/local/lib/lifekit/.

Writes {"checked_epoch", "units": {<unit>: {"allowed": rc, "refused": rc}}} to
--out, or {"checked_epoch", "error"} when it cannot run the smokes, so the gauge
reads every unit row 0 instead of a gap. rc is the probe's exit code (0 landed,
10 refused, 11 no such directory), or -1 when systemd-run did not finish in time.
Stdlib only; reads no secret.
"""

from __future__ import annotations

import argparse
import json
import os
import pwd
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# A copy of scripts/lint/actor-contracts.py PROBE_SH (test_capability_gauge keeps
# them equal): create and remove the smoke file in the directory $1.
PROBE_SH = (
    'd="$1"; f="$d/.lifekit-contract-smoke"; [ -d "$d" ] || exit 11; '
    'if touch "$f" 2>/dev/null; then rm -f "$f"; exit 0; fi; exit 10'
)
USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
PATH_RE = re.compile(r"^/[A-Za-z0-9._/-]+$")
NAME_RE = re.compile(r"^[A-Za-z0-9_.@-]{1,128}$")
LINT_TIMEOUT_S = 120
PROBE_TIMEOUT_S = 60


class Invalid(ValueError):
    pass


def safe_path(p) -> str:
    if not isinstance(p, str) or not PATH_RE.match(p):
        raise Invalid(f"not a plain absolute path: {p!r}")
    if any(part in (".", "..") for part in p.split("/")):
        raise Invalid(f"path with a . or .. part: {p!r}")
    return p


def safe_user(u) -> str:
    if not isinstance(u, str) or not USER_RE.match(u):
        raise Invalid(f"not an account name: {u!r}")
    try:
        if pwd.getpwnam(u).pw_uid == 0:
            raise Invalid(f"refusing a smoke as uid 0: {u!r}")
    except KeyError:
        raise Invalid(f"no such account: {u!r}") from None
    return u


def unit_smokes(defs) -> list[dict]:
    """The unit-class definitions, checked; raises Invalid on anything unexpected."""
    if not isinstance(defs, list):
        raise Invalid("definitions are not a list")
    out = []
    for d in defs:
        if not isinstance(d, dict) or d.get("class") != "unit":
            continue
        name = d.get("agent")
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise Invalid(f"not a unit name: {name!r}")
        rwp = d.get("read_write_paths")
        if not isinstance(rwp, list):
            raise Invalid(f"{name}: read_write_paths is not a list")
        # Absent from a lint older than issue 959: no narrowing to replay.
        ro = d.get("read_only_paths", [])
        if not isinstance(ro, list):
            raise Invalid(f"{name}: read_only_paths is not a list")
        out.append(
            {
                "name": name,
                "user": safe_user(d.get("user")),
                "rwp": [safe_path(p) for p in rwp],
                "ro": [safe_path(p) for p in ro],
                "allowed": safe_path((d.get("allowed") or {}).get("path")),
                "refused": safe_path((d.get("refused") or {}).get("path")),
            }
        )
    return out


def probe_cmd(
    systemd_run: str, user: str, rwp: list[str], ro: list[str], target: str
) -> list[str]:
    # "-" before a ReadWritePaths or ReadOnlyPaths entry: a missing one must not
    # fail the namespace setup (the probe then reports the missing directory).
    return [
        systemd_run,
        "--wait",
        "--quiet",
        "--collect",
        f"--uid={user}",
        "-p",
        "ProtectSystem=strict",
        "-p",
        f"RuntimeMaxSec={PROBE_TIMEOUT_S}",
        *[x for p in rwp for x in ("-p", f"ReadWritePaths=-{p}")],
        *[x for p in ro for x in ("-p", f"ReadOnlyPaths=-{p}")],
        "/bin/sh",
        "-c",
        PROBE_SH,
        "sh",
        target,
    ]


def run_probe(cmd: list[str]) -> int:
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=PROBE_TIMEOUT_S + 30,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return -1
    return proc.returncode


def definitions(admin: str, repo: str, runuser: str) -> list:
    proc = subprocess.run(
        [
            runuser,
            "-u",
            admin,
            "--",
            "python3",
            f"{repo}/scripts/lint/actor-contracts.py",
            "--repo",
            repo,
            "--smokes",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=LINT_TIMEOUT_S,
        check=False,
    )
    if proc.returncode != 0:
        raise Invalid(f"actor-contracts --smokes exited {proc.returncode}")
    try:
        return json.loads(proc.stdout)
    except ValueError as err:
        raise Invalid(f"actor-contracts --smokes printed no JSON: {err}") from None


def write_atomic(path: Path, doc: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(doc, out)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--admin", required=True, help="the account the lint runs as")
    ap.add_argument("--out", required=True, help="the results JSON to write")
    ap.add_argument("--repo", default="/srv/lifekit-stack")
    ap.add_argument("--definitions", help="read the definitions from this file (tests)")
    ap.add_argument("--systemd-run", default="systemd-run")
    ap.add_argument("--runuser", default="runuser")
    args = ap.parse_args(argv)
    out = Path(args.out)
    try:
        safe_user(args.admin)
        defs = (
            json.loads(Path(args.definitions).read_text())
            if args.definitions
            else definitions(args.admin, safe_path(args.repo), args.runuser)
        )
        smokes = unit_smokes(defs)
    except (Invalid, OSError, ValueError, subprocess.SubprocessError) as err:
        print(f"write-contract units: {err}", file=sys.stderr)
        write_atomic(out, {"checked_epoch": int(time.time()), "error": str(err)})
        return 0
    units = {}
    for s in smokes:
        units[s["name"]] = {
            side: run_probe(
                probe_cmd(args.systemd_run, s["user"], s["rwp"], s["ro"], s[side])
            )
            for side in ("allowed", "refused")
        }
    write_atomic(out, {"checked_epoch": int(time.time()), "units": units})
    print(f"write-contract units: {json.dumps(units, sort_keys=True)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
