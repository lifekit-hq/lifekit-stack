#!/usr/bin/env python3
"""Ask Google whether a stored OAuth grant still refreshes, and print one word.

A Google refresh token has no end date: it works until it is revoked, so the
only way to know is to use it. claude_auth_expiry.py pipes this file into the
container that already holds the grant (`docker exec -i <id> python3 - KIND`),
so no token leaves that container. The access token Google answers with is
dropped and nothing is written: the service's own copy stays as it was.

  grant_refresh.py workspace   the google_workspace_mcp credentials directory
  grant_refresh.py rclone      the document door's rclone config

The one word printed, and the only output:

  ok           Google issued an access token for the stored refresh token
  refused      Google says the grant or its OAuth client is no longer valid
  unset        no OAuth client or no stored refresh token here
  unreachable  no verdict: network error, or an answer that is neither

Stdlib only, Python 3.11 (the oldest in the containers it runs in).
"""

from __future__ import annotations

import configparser
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

TOKEN_URL = "https://oauth2.googleapis.com/token"
WORKSPACE_DIR = "/home/app/.google_workspace_mcp/credentials"
RCLONE_CONF = "/run/lifekit/doc-door-drive/rclone.conf"
RCLONE_SECTION = "docdoor"
TIMEOUT_S = 15
# Errors only a new consent or a new client fixes (RFC 6749 §5.2 and Google's own).
REFUSED = {"invalid_grant", "invalid_client", "unauthorized_client", "deleted_client"}


def workspace_grant(directory: str, environ) -> tuple[str, str, str] | None:
    """(client id, client secret, refresh token), or None while it is not set up.

    The connector's own client comes from its environment: without one it cannot
    refresh, whatever token file an earlier setup left behind."""
    client_id = environ.get("GOOGLE_OAUTH_CLIENT_ID", "")
    client_secret = environ.get("GOOGLE_OAUTH_CLIENT_SECRET", "")
    if not client_id or not client_secret:
        return None
    paths = sorted(Path(directory).glob("*.json"))
    own = f"{environ.get('USER_GOOGLE_EMAIL', '')}.json"
    paths.sort(key=lambda p: p.name != own)
    for path in paths:
        try:
            stored = json.loads(path.read_text())
        except ValueError:
            continue
        if isinstance(stored, dict) and stored.get("refresh_token"):
            return client_id, client_secret, stored["refresh_token"]
    return None


def rclone_grant(conf: str) -> tuple[str, str, str] | None:
    parser = configparser.RawConfigParser(interpolation=None)
    try:
        parser.read_string(Path(conf).read_text())
        section = parser[RCLONE_SECTION]
        token = json.loads(section["token"])["refresh_token"]
        grant = section["client_id"], section["client_secret"], token
    except (FileNotFoundError, KeyError, ValueError, TypeError, configparser.Error):
        return None
    return grant if all(grant) else None


def refresh(grant: tuple[str, str, str], url: str) -> str:
    client_id, client_secret, token = grant
    body = urllib.parse.urlencode(
        {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": token,
        }
    ).encode()
    try:
        with urllib.request.urlopen(  # noqa: S310
            urllib.request.Request(url, body), timeout=TIMEOUT_S
        ) as response:
            answer = json.load(response)
    except urllib.error.HTTPError as exc:
        try:
            error = json.load(exc).get("error")
        except (ValueError, AttributeError, OSError):
            return "unreachable"
        return "refused" if error in REFUSED else "unreachable"
    except (OSError, ValueError):
        return "unreachable"
    ok = isinstance(answer, dict) and answer.get("access_token")
    return "ok" if ok else "unreachable"


def main(argv: list[str]) -> str:
    kind = argv[1]
    url = argv[2] if len(argv) > 2 else TOKEN_URL
    path = argv[3] if len(argv) > 3 else None
    if kind == "workspace":
        grant = workspace_grant(path or WORKSPACE_DIR, os.environ)
    elif kind == "rclone":
        grant = rclone_grant(path or RCLONE_CONF)
    else:
        raise SystemExit(f"unknown kind {kind!r}")
    return "unset" if grant is None else refresh(grant, url)


if __name__ == "__main__":
    try:
        verdict = main(sys.argv)
    except OSError:
        # A traceback could quote a path or a value; no verdict is the whole message.
        verdict = "unreachable"
    print(verdict)
