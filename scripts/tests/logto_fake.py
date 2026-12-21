"""The fake Logto Management API and the `logto` fixture for the logto-admin.py tests.

Kept out of test_logto_admin.py, whose length may not grow (REPO-STANDARD K3).
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fakeserver import serve, stop

REPO = Path(__file__).resolve().parents[2]
ADMIN = REPO / "scripts/identity/logto-admin.py"

APP_ID = "m2mappid"
APP_SECRET = "m2m-secret-value-0123456789abcdef"
TOKEN = "access-token-value-zyx"
GATE_SECRET = "gate-secret-value-abcdefghijklmnop"
SMTP_PASSWORD = "abcdefghijklmnop"
USER_PASSWORD = "user-password-value-Qz7!kd93"
SMTP_PASSWORD_AS_SHOWN = "abcd efgh ijkl mnop"


class FakeLogto:
    def __init__(self) -> None:
        self.roles: list[dict] = []
        self.users = [
            {"id": "u1", "primaryEmail": "owner@example.com", "username": "owner"},
            {"id": "u2", "primaryEmail": "member@example.com", "username": "member"},
        ]
        self.user_roles: dict[str, list[str]] = {}
        self.passwords: dict[str, str] = {}
        self.reject_verify = False
        self.apps: list[dict] = []
        self.secrets: dict[str, list[dict]] = {}
        self.resources: list[dict] = []
        self.resource_scopes: dict[str, list[dict]] = {}
        self.role_scopes: dict[str, list[str]] = {}
        self.app_roles: dict[str, list[str]] = {}
        self.sign_in_exp = {
            "id": "default",
            "color": {
                "primaryColor": "#6139F6",
                "isDarkModeEnabled": False,
                "darkPrimaryColor": "#9F7AFF",
            },
            "branding": {"logoUrl": "https://old/logo.png"},
            "signInMode": "SignInAndRegister",
            "signIn": {
                "methods": [
                    {
                        "identifier": "username",
                        "password": True,
                        "verificationCode": False,
                        "isPasswordPrimary": True,
                    }
                ]
            },
            "signUp": {"identifiers": ["username"], "password": True, "verify": False},
            "socialSignInConnectorTargets": ["google"],
            "socialSignIn": {"automaticAccountLinking": False},
        }
        self.app_sie: dict[str, dict] = {}
        self.connectors: list[dict] = []
        self.test_sends: list[dict] = []
        self.requests: list[tuple[str, str, object]] = []
        self.seq = 0

    def next_secret(self) -> str:
        self.seq += 1
        return f"rotated-secret-value-{self.seq:04d}-0123456789abcdef"

    def next_id(self, prefix: str) -> str:
        self.seq += 1
        return f"{prefix}{self.seq}"


def handler_for(fake: FakeLogto):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # quiet
            pass

        def reply(self, status: int, body=None, headers=None) -> None:
            raw = json.dumps(body).encode() if body is not None else b""
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(n) if n else b""

        def page(self, items: list, query: dict) -> None:
            page = int(query.get("page", ["1"])[0])
            size = int(query.get("page_size", ["20"])[0])
            chunk = items[(page - 1) * size : page * size]
            self.reply(200, chunk, {"Total-Number": str(len(items))})

        def handle_any(self, method: str) -> None:
            url = urllib.parse.urlsplit(self.path)
            query = urllib.parse.parse_qs(url.query)
            raw = self.body()
            parts = [p for p in url.path.split("/") if p]
            if url.path == "/oidc/token":
                form = urllib.parse.parse_qs(raw.decode())
                want = base64.b64encode(f"{APP_ID}:{APP_SECRET}".encode()).decode()
                ok = self.headers.get("Authorization") == f"Basic {want}"
                granted = None
                for app in fake.apps:
                    for sec in fake.secrets.get(app["id"], []):
                        pair = base64.b64encode(
                            f"{app['id']}:{sec['value']}".encode()
                        ).decode()
                        if self.headers.get("Authorization") == f"Basic {pair}":
                            ok = True
                            held = {
                                sid
                                for rid in fake.app_roles.get(app["id"], [])
                                for sid in fake.role_scopes.get(rid, [])
                            }
                            granted = {
                                sc["name"]
                                for scs in fake.resource_scopes.values()
                                for sc in scs
                                if sc["id"] in held
                            }
                audiences = ["https://default.logto.app/api"] + [
                    r["indicator"] for r in fake.resources
                ]
                good_form = (
                    form.get("grant_type") == ["client_credentials"]
                    and form.get("resource", [""])[0] in audiences
                )
                if not (ok and good_form):
                    return self.reply(
                        400, {"error": "invalid_client", "error_description": "bad"}
                    )
                scope = form.get("scope", ["all"])[0]
                if granted is not None:
                    scope = " ".join(s for s in scope.split() if s in granted)
                return self.reply(
                    200,
                    {
                        "access_token": TOKEN,
                        "expires_in": 3600,
                        "token_type": "Bearer",
                        "scope": scope,
                    },
                )
            if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                return self.reply(401, {"code": "auth.unauthorized", "message": "no"})
            data = json.loads(raw) if raw else None
            fake.requests.append((method, url.path, data))
            if parts == ["api", "sign-in-exp"]:
                if method == "GET":
                    return self.reply(200, fake.sign_in_exp)
                if method == "PATCH":
                    bad = set(data) - {
                        "color",
                        "branding",
                        "signIn",
                        "signUp",
                        "termsOfUseUrl",
                        "privacyPolicyUrl",
                    }
                    if bad:
                        return self.reply(
                            400, {"code": "guard.invalid_input", "message": str(bad)}
                        )
                    # Logto refuses a code sign-in with no connector for it.
                    coded = [
                        m["identifier"]
                        for m in data.get("signIn", {}).get("methods", [])
                        if m.get("verificationCode")
                    ]
                    if "email" in coded and not any(
                        c["type"] == "Email" for c in fake.connectors
                    ):
                        return self.reply(
                            400,
                            {
                                "code": "sign_in_experiences.enabled_connector_not_found",
                                "message": "no email connector",
                            },
                        )
                    fake.sign_in_exp.update(data)
                    return self.reply(200, fake.sign_in_exp)
            if parts[:2] == ["api", "connectors"]:
                if len(parts) == 2 and method == "GET":
                    return self.reply(200, fake.connectors)
                if len(parts) == 2 and method == "POST":
                    if data["connectorId"] != "simple-mail-transfer-protocol":
                        return self.reply(
                            422, {"code": "connector.not_found", "message": "x"}
                        )
                    if any(c["type"] == "Email" for c in fake.connectors):
                        return self.reply(
                            422, {"code": "connector.more_than_one", "message": "x"}
                        )
                    need = {"SignIn", "Register", "ForgotPassword", "Generic"}
                    got = {t["usageType"] for t in data["config"].get("templates", [])}
                    if not need <= got:
                        return self.reply(
                            400, {"code": "connector.invalid_config", "message": "t"}
                        )
                    conn = {
                        "id": fake.next_id("c"),
                        "type": "Email",
                        "connectorId": data["connectorId"],
                        "config": data["config"],
                    }
                    fake.connectors.append(conn)
                    return self.reply(200, conn)
                if len(parts) == 3 and parts[2] != "simple-mail-transfer-protocol":
                    conn = next(
                        (c for c in fake.connectors if c["id"] == parts[2]), None
                    )
                    if conn is None:
                        return self.reply(
                            404, {"code": "entity.not_found", "message": "gone"}
                        )
                    if method == "PATCH":
                        conn["config"] = data["config"]
                        return self.reply(200, conn)
                    if method == "DELETE":
                        fake.connectors.remove(conn)
                        return self.reply(204)
                if len(parts) == 4 and parts[3] == "test" and method == "POST":
                    fake.test_sends.append(data)
                    return self.reply(204)
            if parts[:2] == ["api", "resources"]:
                if len(parts) == 2 and method == "GET":
                    return self.page(fake.resources, query)
                if len(parts) == 2 and method == "POST":
                    res = {"id": fake.next_id("res"), **data}
                    fake.resources.append(res)
                    fake.resource_scopes[res["id"]] = []
                    return self.reply(201, res)
                res = next((r for r in fake.resources if r["id"] == parts[2]), None)
                if res is None:
                    return self.reply(404, {"code": "entity.not_found", "message": "x"})
                scopes = fake.resource_scopes[res["id"]]
                if len(parts) == 4 and parts[3] == "scopes":
                    if method == "GET":
                        return self.page(scopes, query)
                    if method == "POST":
                        if any(sc["name"] == data["name"] for sc in scopes):
                            return self.reply(
                                422, {"code": "resource.scope_exists", "message": "x"}
                            )
                        scope = {"id": fake.next_id("sc"), **data}
                        scopes.append(scope)
                        return self.reply(201, scope)
                if len(parts) == 5 and parts[3] == "scopes" and method == "DELETE":
                    scopes[:] = [sc for sc in scopes if sc["id"] != parts[4]]
                    return self.reply(204)
                if len(parts) == 3 and method == "DELETE":
                    fake.resources.remove(res)
                    return self.reply(204)
            if (
                parts[:2] == ["api", "roles"]
                and len(parts) >= 4
                and parts[3] == "scopes"
            ):
                have = fake.role_scopes.setdefault(parts[2], [])
                every = [sc for scs in fake.resource_scopes.values() for sc in scs]
                if method == "GET":
                    return self.page([sc for sc in every if sc["id"] in have], query)
                if method == "POST":
                    have.extend(i for i in data["scopeIds"] if i not in have)
                    return self.reply(201, {"scopeIds": data["scopeIds"]})
                if method == "DELETE":
                    have.remove(parts[4])
                    return self.reply(204)
            if parts[:2] == ["api", "roles"]:
                if len(parts) == 4 and parts[3] == "users" and method == "GET":
                    holders = [
                        u
                        for u in fake.users
                        if parts[2] in fake.user_roles.get(u["id"], [])
                    ]
                    return self.page(holders, query)
                if method == "GET":
                    return self.page(fake.roles, query)
                if method == "POST":
                    if "description" not in data:
                        return self.reply(
                            400,
                            {"code": "guard.invalid_input", "message": "description"},
                        )
                    role = {"id": fake.next_id("r"), **data}
                    fake.role_scopes[role["id"]] = list(role.pop("scopeIds", []))
                    fake.roles.append(role)
                    return self.reply(200, role)
                if method == "DELETE":
                    fake.roles = [r for r in fake.roles if r["id"] != parts[2]]
                    for ids in fake.user_roles.values():
                        if parts[2] in ids:
                            ids.remove(parts[2])
                    return self.reply(204)
            if parts[:2] == ["api", "users"]:
                if len(parts) == 2 and method == "POST":
                    if any(
                        u["primaryEmail"] == data["primaryEmail"] for u in fake.users
                    ):
                        return self.reply(
                            422, {"code": "user.email_already_in_use", "message": "x"}
                        )
                    user = {"id": fake.next_id("nu"), **data}
                    fake.users.append(user)
                    return self.reply(201, user)
                if len(parts) == 2:
                    return self.page(fake.users, query)
                uid = parts[2]
                if len(parts) == 3 and method == "DELETE":
                    fake.users = [u for u in fake.users if u["id"] != uid]
                    fake.user_roles.pop(uid, None)
                    return self.reply(204)
                if len(parts) == 4 and parts[3] == "is-suspended" and method == "PATCH":
                    user = next(u for u in fake.users if u["id"] == uid)
                    user["isSuspended"] = data["isSuspended"]
                    return self.reply(200, user)
                if len(parts) == 4 and parts[3] == "password" and method == "PATCH":
                    fake.passwords[uid] = data["password"]
                    return self.reply(204)
                if (
                    len(parts) == 5
                    and parts[3:] == ["password", "verify"]
                    and method == "POST"
                ):
                    if (
                        fake.reject_verify
                        or fake.passwords.get(uid) != data["password"]
                    ):
                        return self.reply(
                            422, {"code": "session.invalid_credentials", "message": "x"}
                        )
                    return self.reply(204)
                have = fake.user_roles.setdefault(uid, [])
                if method == "GET":
                    return self.page([r for r in fake.roles if r["id"] in have], query)
                if method == "POST":
                    have.extend(i for i in data["roleIds"] if i not in have)
                    return self.reply(201, {"roleIds": data["roleIds"]})
                if method == "DELETE":
                    have.remove(parts[4])
                    return self.reply(204)
            if (
                parts[:2] == ["api", "applications"]
                and parts[3:] == ["sign-in-experience"]
                and parts[2] in {a["id"] for a in fake.apps}
            ):
                if method == "GET":
                    if parts[2] not in fake.app_sie:
                        return self.reply(404, {"message": "no sign-in experience"})
                    return self.reply(200, fake.app_sie[parts[2]])
                if method == "PUT":
                    bad = set(data) - {"color", "branding", "displayName"}
                    if bad:
                        return self.reply(
                            400, {"code": "guard.invalid_input", "message": str(bad)}
                        )
                    created = parts[2] not in fake.app_sie
                    fake.app_sie[parts[2]] = {**fake.app_sie.get(parts[2], {}), **data}
                    return self.reply(201 if created else 200, fake.app_sie[parts[2]])
            if parts[:2] == ["api", "applications"]:
                if len(parts) == 2 and method == "GET":
                    return self.page(fake.apps, query)
                if len(parts) == 2 and method == "POST":
                    app = {"id": fake.next_id("a"), **data}
                    fake.apps.append(app)
                    fake.secrets[app["id"]] = [
                        {
                            "name": "Default secret",
                            "value": GATE_SECRET,
                            "expiresAt": None,
                        }
                    ]
                    return self.reply(200, app)
                app = next((a for a in fake.apps if a["id"] == parts[2]), None)
                if app is None:
                    return self.reply(
                        404, {"code": "entity.not_found", "message": "gone"}
                    )
                if len(parts) == 4 and parts[3] == "secrets":
                    if method == "POST":
                        secret = {
                            "expiresAt": None,
                            "value": fake.next_secret(),
                            **data,
                        }
                        fake.secrets[app["id"]].append(secret)
                        return self.reply(201, secret)
                    return self.reply(200, fake.secrets[app["id"]])
                if len(parts) == 5 and parts[3] == "secrets" and method == "DELETE":
                    fake.secrets[app["id"]] = [
                        sec
                        for sec in fake.secrets[app["id"]]
                        if sec["name"] != urllib.parse.unquote(parts[4])
                    ]
                    return self.reply(204)
                if len(parts) >= 4 and parts[3] == "roles":
                    have = fake.app_roles.setdefault(app["id"], [])
                    if method == "GET":
                        return self.page(
                            [r for r in fake.roles if r["id"] in have], query
                        )
                    if method == "POST":
                        have.extend(i for i in data["roleIds"] if i not in have)
                        return self.reply(201, {"roleIds": data["roleIds"]})
                    if method == "DELETE":
                        have.remove(parts[4])
                        return self.reply(204)
                if method == "PATCH":
                    meta = data["oidcClientMetadata"]
                    if (
                        "redirectUris" not in meta
                        or "postLogoutRedirectUris" not in meta
                    ):
                        return self.reply(
                            400, {"code": "guard.invalid_input", "message": "both"}
                        )
                    app["oidcClientMetadata"] = meta
                    return self.reply(200, app)
                if method == "DELETE":
                    fake.apps.remove(app)
                    return self.reply(204)
            return self.reply(404, {"code": "route", "message": f"{method} {url.path}"})

        def do_GET(self):  # noqa: N802
            self.handle_any("GET")

        def do_POST(self):  # noqa: N802
            self.handle_any("POST")

        def do_PATCH(self):  # noqa: N802
            self.handle_any("PATCH")

        def do_PUT(self):  # noqa: N802
            self.handle_any("PUT")

        def do_DELETE(self):  # noqa: N802
            self.handle_any("DELETE")

    return Handler


@pytest.fixture
def logto(tmp_path):
    fake = FakeLogto()
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(fake))
    serve(server)
    outputs: list[str] = []
    ledger = tmp_path / "ledger.jsonl"

    def run(*args, secret=APP_SECRET, app_id=APP_ID, extra_env=None):
        env = {
            **(extra_env or {}),
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "LOGTO_ENDPOINT": f"http://127.0.0.1:{server.server_port}",
            "LOGTO_ADMIN_LEDGER": str(ledger),
            "LOGTO_M2M_APP_ID": app_id,
            "LOGTO_M2M_APP_SECRET": secret,
        }
        proc = subprocess.run(
            ["python3", str(ADMIN), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        outputs.append(proc.stdout + proc.stderr)
        return proc

    run.fake = fake
    run.endpoint = f"http://127.0.0.1:{server.server_port}"
    run.ledger = ledger
    run.outputs = outputs
    yield run
    stop(server)
    for out in outputs:
        for secret in (APP_SECRET, TOKEN, GATE_SECRET, SMTP_PASSWORD, USER_PASSWORD):
            assert secret not in out
        assert "rotated-secret-value" not in out
        assert "STORED-SECRET" not in out
    if ledger.exists():
        assert SMTP_PASSWORD not in ledger.read_text()
        assert USER_PASSWORD not in ledger.read_text()


def ledger_entries(run) -> list[dict]:
    return [json.loads(line) for line in run.ledger.read_text().splitlines()]
