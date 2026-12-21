"""The Management API client, change ledger and error type of logto-admin.py.

Split from it so the script stays under the file-size ceiling (REPO-STANDARD K3).
"""

from __future__ import annotations

import base64
import datetime
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

RESOURCE = "https://default.logto.app/api"
PAGE_SIZE = 100


class AdminError(Exception):
    pass


class Api:
    def __init__(self, endpoint: str, app_id: str, app_secret: str) -> None:
        self.endpoint = endpoint.rstrip("/")
        self._app_id = app_id
        self._app_secret = app_secret
        self._token: str | None = None

    def _send(self, req: urllib.request.Request) -> tuple[int, dict, object]:
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                status, headers = resp.status, dict(resp.headers)
        except urllib.error.HTTPError as err:
            raw = err.read()
            status, headers = err.code, dict(err.headers or {})
        except urllib.error.URLError as err:
            raise AdminError(f"cannot reach {self.endpoint}: {err.reason}") from None
        body: object = None
        if raw:
            try:
                body = json.loads(raw)
            except ValueError:
                body = raw.decode(errors="replace")[:200]
        return status, headers, body

    def token(self, resource: str = RESOURCE, scope: str = "all") -> dict:
        """POST /oidc/token, client_credentials. Returns the response minus the token."""
        basic = base64.b64encode(
            f"{urllib.parse.quote(self._app_id, safe='')}:"
            f"{urllib.parse.quote(self._app_secret, safe='')}".encode()
        ).decode()
        data = urllib.parse.urlencode(
            {"grant_type": "client_credentials", "resource": resource, "scope": scope}
        ).encode()
        req = urllib.request.Request(
            f"{self.endpoint}/oidc/token",
            data=data,
            method="POST",
            headers={
                "Authorization": f"Basic {basic}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        status, _, body = self._send(req)
        if status != 200 or not isinstance(body, dict) or "access_token" not in body:
            detail = (
                body.get("error_description") or body.get("error")
                if isinstance(body, dict)
                else body
            )
            raise AdminError(f"token request failed: HTTP {status}: {detail}")
        self._token = body["access_token"]
        return {k: v for k, v in body.items() if k != "access_token"}

    def call(self, method: str, path: str, body: object = None, ok=(200, 201, 204)):
        if self._token is None:
            self.token()
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            f"{self.endpoint}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
            },
        )
        status, headers, out = self._send(req)
        if status not in ok:
            msg = out.get("message") if isinstance(out, dict) else out
            code = (
                f" ({out['code']})" if isinstance(out, dict) and out.get("code") else ""
            )
            raise AdminError(f"{method} {path}: HTTP {status}{code}: {msg}")
        return status, headers, out

    def list_all(self, path: str) -> list:
        items: list = []
        page = 1
        sep = "&" if "?" in path else "?"
        while True:
            _, headers, out = self.call(
                "GET", f"{path}{sep}page={page}&page_size={PAGE_SIZE}"
            )
            if not isinstance(out, list):
                raise AdminError(f"GET {path}: expected a list")
            items.extend(out)
            total = next(
                (v for k, v in headers.items() if k.lower() == "total-number"), None
            )
            if len(out) < PAGE_SIZE or (total is not None and len(items) >= int(total)):
                return items
            page += 1


class Ledger:
    def __init__(self, path: Path) -> None:
        self.path = path

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [
            json.loads(line)
            for line in self.path.read_text().splitlines()
            if line.strip()
        ]

    def append(self, entry: dict) -> int:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        n = len(self.entries()) + 1
        entry = {"n": n, "at": now(), **entry}
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")
        return n


def now() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def say(msg: str) -> None:
    print(msg, flush=True)
