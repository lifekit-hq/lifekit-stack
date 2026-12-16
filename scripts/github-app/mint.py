#!/usr/bin/env python3
"""Mint downscoped GitHub App installation tokens, one file per consumer.

The box's single GitHub issuer (the `GITHUB_APP_PRIVATE_KEY` row in
docs/secrets.md; docs/runbook.md, "GitHub App tokens"): the App private key signs a short-lived JWT, and for each consumer in the
consumers file GitHub answers with an installation token limited to that
consumer's repositories and permissions. Each token lands in
<state>/tokens/<consumer>.token, replaced atomically so a reader never sees a
half-written file. The only credential read is the App key; no personal token,
no `gh` login.

  mint.py --state /srv/lifekit-secrets/github-app --consumers consumers.json

State directory: `app.env` (GITHUB_APP_ID, GITHUB_APP_INSTALLATION_ID) and
`app-key.pem`. A consumer that GitHub refuses keeps its previous file (it
expires on its own within the hour), the other consumers still refresh, and the
run exits 1. Tokens are never printed or logged.
"""

from __future__ import annotations

import argparse
import base64
import grp
import json
import os
import pwd
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.github.com"
NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
# GitHub caps an App JWT at 10 minutes; iat is backdated for clock skew.
JWT_LIFETIME_S = 9 * 60
JWT_SKEW_S = 60


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def app_jwt(app_id: str, key_file: Path, now: float) -> str:
    # openssl signs, so the box needs no Python crypto package.
    header = b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claims = b64url(
        json.dumps(
            {
                "iat": int(now) - JWT_SKEW_S,
                "exp": int(now) + JWT_LIFETIME_S,
                "iss": app_id,
            }
        ).encode()
    )
    signing_input = f"{header}.{claims}".encode()
    signed = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", str(key_file)],
        input=signing_input,
        capture_output=True,
        check=False,
    )
    if signed.returncode != 0:
        raise RuntimeError("openssl could not sign with the App key")
    return f"{header}.{claims}.{b64url(signed.stdout)}"


def load_consumers(path: Path) -> list[dict]:
    consumers = json.loads(path.read_text())["consumers"]
    seen = set()
    for c in consumers:
        name = c.get("name", "")
        if not NAME_RE.match(name) or name in seen:
            raise ValueError(f"consumer name {name!r} is invalid or repeated")
        seen.add(name)
        repos = c.get("repositories")
        if not repos or not all(REPO_RE.match(r) for r in repos):
            raise ValueError(
                f"consumer {name}: repositories must be a non-empty list of names"
            )
        perms = c.get("permissions")
        if not perms or not all(v in ("read", "write") for v in perms.values()):
            raise ValueError(
                f"consumer {name}: permissions must map names to read or write"
            )
    return consumers


def request_token(api: str, installation: str, jwt: str, consumer: dict) -> str:
    body = json.dumps(
        {
            "repositories": consumer["repositories"],
            "permissions": consumer["permissions"],
        }
    ).encode()
    req = urllib.request.Request(
        f"{api}/app/installations/{installation}/access_tokens",
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {jwt}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
            "User-Agent": "lifekit-github-app-mint",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        token = json.load(resp).get("token")
    if not token:
        raise RuntimeError("GitHub answered without a token")
    return token


def write_token(tokens_dir: Path, consumer: dict, token: str) -> None:
    tokens_dir.mkdir(parents=True, exist_ok=True)
    mode = int(consumer.get("mode", "0400"), 8)
    fd, tmp = tempfile.mkstemp(dir=tokens_dir, prefix=".mint-")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(token + "\n")
        os.chmod(tmp, mode)
        if os.geteuid() == 0:
            uid = pwd.getpwnam(consumer["owner"]).pw_uid if "owner" in consumer else -1
            gid = grp.getgrnam(consumer["group"]).gr_gid if "group" in consumer else -1
            os.chown(tmp, uid, gid)
        os.replace(tmp, tokens_dir / f"{consumer['name']}.token")
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def read_app_env(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text().splitlines():
        key, sep, value = line.partition("=")
        if sep and not line.startswith("#"):
            values[key.strip()] = value.strip()
    return values


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--state", type=Path, required=True)
    ap.add_argument("--consumers", type=Path, required=True)
    ap.add_argument("--api-url", default=API)
    args = ap.parse_args(argv)

    try:
        env = read_app_env(args.state / "app.env")
        app_id = env["GITHUB_APP_ID"]
        installation = env["GITHUB_APP_INSTALLATION_ID"]
        key_file = args.state / "app-key.pem"
        if not key_file.is_file():
            raise FileNotFoundError("app-key.pem is missing")
        consumers = load_consumers(args.consumers)
        jwt = app_jwt(app_id, key_file, time.time())
    except (OSError, KeyError, ValueError, RuntimeError) as exc:
        print(f"github-app-mint: not configured: {exc}", file=sys.stderr)
        return 78

    failed = 0
    for consumer in consumers:
        try:
            token = request_token(args.api_url, installation, jwt, consumer)
            write_token(args.state / "tokens", consumer, token)
            print(f"github-app-mint: {consumer['name']}: refreshed")
        except urllib.error.HTTPError as exc:
            failed += 1
            print(
                f"github-app-mint: {consumer['name']}: GitHub answered {exc.code}",
                file=sys.stderr,
            )
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            failed += 1
            print(
                f"github-app-mint: {consumer['name']}: {type(exc).__name__}",
                file=sys.stderr,
            )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
