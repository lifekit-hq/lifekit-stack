#!/usr/bin/env python3
"""Export when the gateway's Claude credentials expire, and whether OpenClaw's Google grants still refresh.

Issue 781: the gateway's Claude Code ran on the interactive claude.ai login,
whose refresh token lapsed on 2026-11-30 and failed every finance run. Claude
Code now runs on the one-year setup token (compose/openclaw-gateway/
claude-token-wrapper.py), and this exporter watches every Claude credential the
gateway reports an expiry for:

- `claude auth status --json` inside the gateway, through the same wrapper the
  agents use. On the setup token it reports `authMethod: oauth_token` and no
  expiry; if the wrapper fell back to the stored login it reports that login's
  `loginExpiresAt`, which is exported as credential="claude-code-login".
- `openclaw models status --json`: every Anthropic auth profile with an
  `expiresAt` (a stored setup token, an OAuth login), exported as
  credential="openclaw-profile" with its profile id as the slot.

Both dated series share credential_expiry.py's name and labels, so the expiry
rules and the Renewals panel read one list. The setup token in the SOPS file has
no expiry the box can read; its date is declared in
scripts/credential-expiry/fixed-dates.json.

- The grants in GRANTS have no date at all. grant_refresh.py, piped into the
  container that holds each one, asks Google whether it still refreshes:
  lifekit_credential_refresh_ok 1 or 0, and lifekit_credential_source_up 0 when
  there was no verdict.

Writes claude_auth_expiry.prom into node-exporter's textfile directory for the
container given (lifekit-claude-auth-expiry.sh finds the production gateway;
with none running it skips the pass, so textfile-collector-stale says the gauge
stopped instead of the alert going quiet). A busy gateway fails a read now and
then (scripts/openclaw-auth/auth-mode.sh retries its reads for the same
reason), so each source gets TRIES attempts; one that still does not answer is
exported as down and the pass exits 1. Stdlib only; no credential value is read
here: the status fields and grant_refresh.py's one word are all that comes back.

Installed by scripts/host-gauge/install-host-gauges.sh as
lifekit-claude-auth-expiry.timer (docs/secrets-runbook.md "Claude service token").
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

PROM_NAME = "claude_auth_expiry.prom"
TIMEOUT_S = 60
TRIES = 3
RETRY_SLEEP_S = 5
EXPIRY = "lifekit_credential_expiry_timestamp_seconds"
METHOD = "lifekit_claude_code_auth_method"
SOURCE_UP = "lifekit_claude_auth_source_up"
REFRESH_OK = "lifekit_credential_refresh_ok"
GRANT_SOURCE_UP = "lifekit_credential_source_up"
HOME = "openclaw"
GRANT_PROBE = Path(__file__).with_name("grant_refresh.py")


class Grant(NamedTuple):
    credential: str
    home: str
    kind: str
    service: str | None  # compose service holding it; None = the gateway itself
    required: bool  # False: no series until it is set up


GRANTS = (
    Grant("google-grant", "kit", "workspace", "google-workspace-mcp", True),
    Grant("google-grant", "fleet", "workspace", "google-workspace-mcp-fleet", False),
    Grant("drive-uploader-grant", "doc-door", "rclone", None, True),
)


def gateway_json(docker: str, cid: str, *cmd: str) -> dict | None:
    """Run cmd in the gateway; its JSON reply, or None when no attempt gave one."""
    for attempt in range(TRIES):
        if attempt:
            time.sleep(RETRY_SLEEP_S)
        try:
            proc = subprocess.run(
                [docker, "exec", cid, *cmd],
                capture_output=True,
                text=True,
                timeout=TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired:
            continue
        # `claude auth status` exits non-zero when signed out but still prints JSON.
        try:
            reply = json.loads(proc.stdout)
        except json.JSONDecodeError:
            continue
        if isinstance(reply, dict):
            return reply
    return None


def epoch_seconds(value) -> float | None:
    """An ISO-8601 string or an epoch in ms, as epoch seconds."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value / 1000
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def claude_samples(status: dict | None) -> list[tuple[str, dict, float]]:
    if status is None:
        return [(SOURCE_UP, {"source": "claude-auth-status"}, 0)]
    out = [(SOURCE_UP, {"source": "claude-auth-status"}, 1)]
    method = status.get("authMethod")
    if isinstance(method, str) and method:
        out.append((METHOD, {"method": method}, 1))
    expires = epoch_seconds(status.get("loginExpiresAt"))
    if expires is not None:
        out.append(
            (
                EXPIRY,
                {"credential": "claude-code-login", "home": HOME, "slot": ""},
                expires,
            )
        )
    return out


def profile_samples(models: dict | None) -> list[tuple[str, dict, float]]:
    if models is None:
        return [(SOURCE_UP, {"source": "openclaw-models-status"}, 0)]
    out = [(SOURCE_UP, {"source": "openclaw-models-status"}, 1)]
    profiles = ((models.get("auth") or {}).get("oauth") or {}).get("profiles") or []
    for profile in profiles:
        if not isinstance(profile, dict) or profile.get("provider") != "anthropic":
            continue
        expires = epoch_seconds(profile.get("expiresAt"))
        if expires is not None:
            labels = {
                "credential": "openclaw-profile",
                "home": HOME,
                "slot": str(profile.get("profileId", "")),
            }
            out.append((EXPIRY, labels, expires))
    return out


def service_container(docker: str, service: str) -> str | None:
    """The id of the one running production container of an openclaw service."""
    workdir = os.environ.get(
        "OPENCLAW_GATEWAY_WORKDIR", "/srv/lifekit-stack/compose/openclaw"
    )
    cmd = [docker, "ps", "-q"]
    for label in (
        "project=openclaw",
        f"service={service}",
        "oneoff=False",
        f"project.working_dir={workdir}",
    ):
        cmd += ["--filter", f"label=com.docker.compose.{label}"]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=TIMEOUT_S, check=False
        )
    except subprocess.TimeoutExpired:
        return None
    ids = proc.stdout.split()
    return ids[0] if proc.returncode == 0 and len(ids) == 1 else None


def grant_verdict(docker: str, cid: str, kind: str) -> str:
    verdict = "unreachable"
    for attempt in range(TRIES):
        if attempt:
            time.sleep(RETRY_SLEEP_S)
        try:
            proc = subprocess.run(
                [docker, "exec", "-i", cid, "python3", "-", kind],
                input=GRANT_PROBE.read_text(),
                capture_output=True,
                text=True,
                timeout=TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired:
            continue
        word = proc.stdout.strip()
        if proc.returncode == 0 and word in ("ok", "refused", "unset"):
            return word
    return verdict


def grant_samples(grant: Grant, verdict: str) -> list[tuple[str, dict, float]]:
    source = {"source": "grant-refresh", "home": grant.home}
    if verdict == "unset" and not grant.required:
        return []
    if verdict not in ("ok", "refused"):
        return [(GRANT_SOURCE_UP, source, 0)]
    labels = {"credential": grant.credential, "home": grant.home, "slot": ""}
    return [
        (GRANT_SOURCE_UP, source, 1),
        (REFRESH_OK, labels, 1 if verdict == "ok" else 0),
    ]


# EXPIRY and GRANT_SOURCE_UP are also written by credential_expiry.py:
# node-exporter refuses one name with two help texts, so these two are its words.
HELP = {
    EXPIRY: "When a credential's sign-in ends (epoch seconds); only while a date was read",
    METHOD: "Which credential the gateway's Claude Code uses, from `claude auth status` (1 = this one)",
    SOURCE_UP: "Whether the source answered with JSON on the last pass",
    REFRESH_OK: "1 when a grant with no end date refreshed on the last pass, 0 when the provider refused it",
    GRANT_SOURCE_UP: "Whether the command behind a credential answered with JSON on the last pass",
}


def esc(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render_prom(samples: list[tuple[str, dict, float]]) -> str:
    lines: list[str] = []
    for name in (EXPIRY, METHOD, SOURCE_UP, REFRESH_OK, GRANT_SOURCE_UP):
        rows = [(labels, value) for n, labels, value in samples if n == name]
        lines += [f"# HELP {name} {HELP[name]}", f"# TYPE {name} gauge"]
        for labels, value in rows:
            text = ",".join(f'{k}="{esc(v)}"' for k, v in labels.items())
            lines.append(
                f"{name}{{{text}}} {value:.15g}" if text else f"{name} {value:.15g}"
            )
    return "\n".join(lines) + "\n"


def write_atomic(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as out:
            out.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--textfile", required=True, help="node-exporter textfile directory"
    )
    parser.add_argument(
        "--container",
        required=True,
        help="the production gateway's id (lifekit-claude-auth-expiry.sh resolves it)",
    )
    parser.add_argument("--docker", default=os.environ.get("DOCKER", "docker"))
    args = parser.parse_args(argv)
    cid = args.container
    samples = claude_samples(
        gateway_json(args.docker, cid, "claude", "auth", "status", "--json")
    )
    samples += profile_samples(
        gateway_json(args.docker, cid, "openclaw", "models", "status", "--json")
    )
    for grant in GRANTS:
        holder = service_container(args.docker, grant.service) if grant.service else cid
        verdict = (
            grant_verdict(args.docker, holder, grant.kind) if holder else "unreachable"
        )
        samples += grant_samples(grant, verdict)
    write_atomic(Path(args.textfile) / PROM_NAME, render_prom(samples))
    up = (SOURCE_UP, GRANT_SOURCE_UP)
    return 0 if all(v for n, _, v in samples if n in up) else 1


if __name__ == "__main__":
    sys.exit(main())
