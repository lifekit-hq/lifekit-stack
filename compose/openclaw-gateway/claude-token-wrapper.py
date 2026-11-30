#!/usr/bin/python3
"""`claude` in the OpenClaw gateway image: Claude Code on the one-year setup token.

The gateway's claude-cli runtime spawns `claude`. Without this wrapper Claude
Code falls back to the interactive claude.ai login stored in the shared Claude
home, whose refresh token lapses about 30 days after each `claude auth login`
(issue 781: every finance run failed on 2026-11-30 with "OAuth session expired
and could not be refreshed"). Scheduled and hook-triggered runs never get an
OpenClaw auth profile forwarded (OpenClaw runs them native-auth-only), so the
token has to come from Claude Code's own side.

This wrapper resolves CLAUDE_OAUTH_TOKEN (the `claude setup-token` in
secrets/lifekit-gateway.env.sops) through the same SOPS resolver the gateway's
SecretRefs use, puts it in CLAUDE_CODE_OAUTH_TOKEN for the Claude Code process
it execs and nowhere else, then replaces itself with the real binary. OpenClaw's
own process never holds the variable (OpenClaw also strips it from the child env
it builds, which is why it is set here, after that), so OpenClaw's own client
cannot present the token (docs/secrets-runbook.md "Claude service token").

It leaves the environment alone when a credential is already chosen:
ANTHROPIC_API_KEY, CLAUDE_CODE_OAUTH_TOKEN or CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR
set (OpenClaw forwarding a profile), or LIFEKIT_CLAUDE_NATIVE_LOGIN=1 (an
operator who wants the stored login, e.g. `claude auth login`). When the token
cannot be resolved it says so on stderr, without the value, and runs Claude Code
on the stored login: a run that can still work beats one that certainly fails,
and the expiry alert (claude-credential-expiring) sees the stored login's
expiry reappear in `claude auth status`.

Stdlib only. The value is never written to a file, argv or stderr.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

REAL_CLAUDE = os.environ.get(
    "LIFEKIT_CLAUDE_REAL",
    "/home/node/.npm-global/lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe",
)
RESOLVER = os.environ.get(
    "LIFEKIT_CLAUDE_RESOLVER", "/opt/lifekit-secrets/sops-resolver.py"
)
REF_ID = "claude-oauth-token"
# The sops provider's env map in compose/openclaw-gateway/platform.patch.json
# (scripts/tests/test_claude_token_wrapper.py keeps the two equal).
RESOLVER_ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "LIFEKIT_SOPS_BIN": "/usr/local/bin/sops",
    "LIFEKIT_SOPS_FILE": "/run/lifekit/secrets/lifekit-gateway.env.sops",
    "SOPS_AGE_KEY_FILE": "/run/lifekit/gateway/lifekit-gateway.agekey",
}
TIMEOUT_S = 30
CHOSEN = (
    "ANTHROPIC_API_KEY",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR",
)


def say(msg: str) -> None:
    print(f"lifekit claude wrapper: {msg}", file=sys.stderr)


def resolve() -> str | None:
    """CLAUDE_OAUTH_TOKEN from the SOPS resolver, or None with the reason on stderr."""
    request = json.dumps({"protocolVersion": 1, "provider": "sops", "ids": [REF_ID]})
    try:
        proc = subprocess.run(
            [RESOLVER],
            input=request,
            env=RESOLVER_ENV,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as err:
        say(
            f"setup token unavailable (resolver did not run: {type(err).__name__}); using the stored Claude Code login"
        )
        return None
    if proc.returncode != 0:
        say(
            f"setup token unavailable (resolver exited {proc.returncode}); using the stored Claude Code login"
        )
        return None
    try:
        value = json.loads(proc.stdout).get("values", {}).get(REF_ID)
    except (json.JSONDecodeError, AttributeError):
        value = None
    if not isinstance(value, str) or not value.strip():
        say(
            f"setup token unavailable ({REF_ID} not in the resolver reply); using the stored Claude Code login"
        )
        return None
    return value.strip()


def main() -> None:
    env = dict(os.environ)
    if env.get("LIFEKIT_CLAUDE_NATIVE_LOGIN") != "1" and not any(
        env.get(k) for k in CHOSEN
    ):
        token = resolve()
        if token:
            env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    os.execve(REAL_CLAUDE, [REAL_CLAUDE, *sys.argv[1:]], env)


if __name__ == "__main__":
    main()
