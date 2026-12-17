"""scripts/identity/logto-admin.py against a fake Logto Management API.

The fake keeps roles, users, applications and secrets in memory and checks
the client-credentials token, so these tests cover the request shapes, the
idempotency, the ledger and undo, and that no secret reaches the output.
scripts/identity/logto-m2m-bootstrap.sh is covered for its argument and
container checks with a stubbed `docker`; its SQL runs only against a real
Postgres, in scripts/identity/rehearse-logto-admin.sh.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
from pathlib import Path

import pytest
from logto_fake import (
    ADMIN,
    APP_ID,
    APP_SECRET,
    GATE_SECRET,
    SMTP_PASSWORD,
    SMTP_PASSWORD_AS_SHOWN,
    TOKEN,
    ledger_entries,
)

REPO = Path(__file__).resolve().parents[2]
BOOTSTRAP = REPO / "scripts/identity/logto-m2m-bootstrap.sh"


def test_missing_credentials_is_usage_error(tmp_path):
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path)}
    proc = subprocess.run(
        ["python3", str(ADMIN), "token-check"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    assert "LOGTO_M2M_APP_ID" in proc.stderr


def test_token_check(logto):
    proc = logto("token-check")
    assert proc.returncode == 0, proc.stderr
    assert "scope all" in proc.stdout


def test_bad_secret_fails_without_echo(logto):
    proc = logto("token-check", secret="wrong-secret-value")
    assert proc.returncode == 1
    assert "token request failed: HTTP 400" in proc.stderr
    assert "wrong-secret-value" not in proc.stdout + proc.stderr


def test_ensure_role_is_get_or_create(logto):
    first = logto("ensure-role", "admin", "--description", "lifekit admin")
    assert first.returncode == 0, first.stderr
    assert "created" in first.stdout
    second = logto("ensure-role", "admin")
    assert second.returncode == 0
    assert "exists" in second.stdout
    assert [r["name"] for r in logto.fake.roles] == ["admin"]
    assert logto.fake.roles[0] == {
        "id": "r1",
        "name": "admin",
        "description": "lifekit admin",
        "type": "User",
    }
    assert [e["action"] for e in ledger_entries(logto)] == ["create-role"]


def test_roles_are_paged(logto):
    logto.fake.roles = [
        {"id": f"x{i}", "name": f"r{i}", "type": "User"} for i in range(250)
    ]
    proc = logto("ensure-role", "r240")
    assert proc.returncode == 0, proc.stderr
    assert "exists (x240)" in proc.stdout
    assert not logto.ledger.exists()


def test_assign_role_by_email_then_username(logto):
    logto("ensure-role", "admin")
    first = logto("assign-role", "owner@example.com", "admin")
    assert first.returncode == 0, first.stderr
    assert "assigned" in first.stdout
    second = logto("assign-role", "owner", "admin")
    assert "already has role admin" in second.stdout
    assert logto.fake.user_roles["u1"] == ["r1"]
    entry = ledger_entries(logto)[-1]
    assert entry["undo"] == {"method": "DELETE", "path": "/api/users/u1/roles/r1"}


def test_assign_role_unknown_user_or_role(logto):
    assert logto("assign-role", "nobody@example.com", "admin").returncode == 1
    proc = logto("assign-role", "owner", "admin")
    assert proc.returncode == 1
    assert "no role named 'admin'" in proc.stderr


def test_role_users_prints_holders_emails(logto):
    logto("ensure-role", "admin")
    assert logto("role-users", "admin").stdout == ""
    logto("assign-role", "owner", "admin")
    proc = logto("role-users", "admin")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == "owner@example.com\n"
    logto.fake.users.append({"id": "u3", "username": "noemail"})
    logto("assign-role", "u3", "admin")
    proc = logto("role-users", "admin")
    assert proc.stdout == "owner@example.com\n"
    assert "u3 has no primary email" in proc.stderr
    assert logto("role-users", "nosuchrole").returncode == 1
    assert [e["action"] for e in ledger_entries(logto)] == [
        "create-role",
        "assign-role",
        "assign-role",
    ]


def test_ensure_app_creates_with_uris_and_writes_secret(logto, tmp_path):
    secret_file = tmp_path / "gate.secret"
    args = (
        "ensure-app",
        "gate",
        "--redirect-uri",
        "https://h:18790/oauth2/callback",
        "--redirect-uri",
        "https://h:18791/oauth2/callback",
        "--post-logout-uri",
        "https://h:18790/",
    )
    proc = logto(*args, "--secret-file", str(secret_file))
    assert proc.returncode == 0, proc.stderr
    app = logto.fake.apps[0]
    assert app["type"] == "Traditional"
    assert app["oidcClientMetadata"] == {
        "redirectUris": [
            "https://h:18790/oauth2/callback",
            "https://h:18791/oauth2/callback",
        ],
        "postLogoutRedirectUris": ["https://h:18790/"],
    }
    assert secret_file.read_text() == GATE_SECRET
    assert (secret_file.stat().st_mode & 0o777) == 0o600

    again = logto(*args)
    assert again.returncode == 0
    assert "already set" in again.stdout
    assert len(logto.fake.apps) == 1
    assert [e["action"] for e in ledger_entries(logto)] == ["create-app"]

    refused = logto("ensure-app", "gate", "--secret-file", str(secret_file))
    assert refused.returncode == 1
    assert "not overwriting" in refused.stderr
    assert secret_file.read_text() == GATE_SECRET


def test_ensure_app_refuses_other_type(logto):
    logto.fake.apps.append(
        {
            "id": "m1",
            "name": "firstmate-ops",
            "type": "MachineToMachine",
            "oidcClientMetadata": {},
        }
    )
    proc = logto("ensure-app", "firstmate-ops")
    assert proc.returncode == 1
    assert "not Traditional" in proc.stderr


def test_set_redirects_patches_and_keeps_the_other_list(logto):
    logto.fake.apps.append(
        {
            "id": "g1",
            "name": "Grafana",
            "type": "Traditional",
            "oidcClientMetadata": {
                "redirectUris": [],
                "postLogoutRedirectUris": ["https://h:3000/login"],
                "backchannelLogoutSessionRequired": False,
            },
        }
    )
    proc = logto(
        "set-redirects",
        "Grafana",
        "--redirect-uri",
        "https://h:3000/login/generic_oauth",
    )
    assert proc.returncode == 0, proc.stderr
    patch = [r for r in logto.fake.requests if r[0] == "PATCH"]
    assert patch == [
        (
            "PATCH",
            "/api/applications/g1",
            {
                "oidcClientMetadata": {
                    "redirectUris": ["https://h:3000/login/generic_oauth"],
                    "postLogoutRedirectUris": ["https://h:3000/login"],
                    "backchannelLogoutSessionRequired": False,
                }
            },
        )
    ]
    entry = ledger_entries(logto)[-1]
    assert entry["before"]["redirectUris"] == []
    again = logto(
        "set-redirects", "g1", "--redirect-uri", "https://h:3000/login/generic_oauth"
    )
    assert "already set" in again.stdout
    assert len([r for r in logto.fake.requests if r[0] == "PATCH"]) == 1


def test_set_redirects_needs_a_list_and_an_app(logto):
    assert logto("set-redirects", "Grafana").returncode != 0
    proc = logto("set-redirects", "Grafana", "--redirect-uri", "https://h/x")
    assert proc.returncode == 1
    assert "no application" in proc.stderr


def test_undo_reverses_newest_first(logto):
    logto.fake.apps.append(
        {
            "id": "g1",
            "name": "Grafana",
            "type": "Traditional",
            "oidcClientMetadata": {"redirectUris": [], "postLogoutRedirectUris": []},
        }
    )
    logto("ensure-role", "admin")
    logto("assign-role", "owner", "admin")
    logto("set-redirects", "Grafana", "--redirect-uri", "https://h:3000/cb")
    logto("ensure-app", "gate")
    for _ in range(4):
        assert logto("undo").returncode == 0
    assert logto("undo").returncode == 1
    assert [a["name"] for a in logto.fake.apps] == ["Grafana"]
    assert logto.fake.apps[0]["oidcClientMetadata"]["redirectUris"] == []
    assert logto.fake.roles == []
    assert logto.fake.user_roles["u1"] == []
    undos = [e["of"] for e in ledger_entries(logto) if e["action"] == "undo"]
    assert undos == [4, 3, 2, 1]
    again = logto("undo", "2")
    assert again.returncode == 0
    assert "already undone" in again.stdout


SOCIAL_KEYS = ("signInMode", "socialSignInConnectorTargets", "socialSignIn")


def test_set_sign_in_exp_email_and_username(logto):
    fake = logto.fake.sign_in_exp
    untouched = {k: json.loads(json.dumps(fake[k])) for k in SOCIAL_KEYS}
    proc = logto(
        "set-sign-in-exp",
        "--sign-in-identifiers",
        "email",
        "username",
        "--sign-up-identifiers",
        "username",
    )
    assert proc.returncode == 0, proc.stderr
    assert [m["identifier"] for m in fake["signIn"]["methods"]] == ["email", "username"]
    assert all(
        m["password"] and m["isPasswordPrimary"] and not m["verificationCode"]
        for m in fake["signIn"]["methods"]
    )
    patch = [r for r in logto.fake.requests if r[0] == "PATCH"]
    assert [set(r[2]) for r in patch] == [{"signIn"}]
    assert {k: fake[k] for k in SOCIAL_KEYS} == untouched
    again = logto("set-sign-in-exp", "--sign-in-identifiers", "email", "username")
    assert "already set" in again.stdout
    assert len([r for r in logto.fake.requests if r[0] == "PATCH"]) == 1


def test_set_sign_in_exp_branding_color_merge_and_undo(logto):
    fake = logto.fake.sign_in_exp
    original = json.loads(json.dumps(fake))
    proc = logto(
        "set-sign-in-exp",
        "--logo-url",
        "https://h/logo.svg",
        "--dark-logo-url",
        "https://h/logo-dark.svg",
        "--favicon",
        "https://h/fav.ico",
        "--dark-favicon",
        "https://h/fav-dark.ico",
        "--primary-color",
        "#112233",
        "--dark-mode",
        "--sign-up-identifiers",
        "none",
    )
    assert proc.returncode == 0, proc.stderr
    assert fake["branding"] == {
        "logoUrl": "https://h/logo.svg",
        "darkLogoUrl": "https://h/logo-dark.svg",
        "favicon": "https://h/fav.ico",
        "darkFavicon": "https://h/fav-dark.ico",
    }
    # color is replaced whole by PATCH: unasked leaves must survive the merge
    assert fake["color"] == {
        "primaryColor": "#112233",
        "isDarkModeEnabled": True,
        "darkPrimaryColor": "#9F7AFF",
    }
    assert fake["signUp"] == {"identifiers": [], "password": True, "verify": False}
    entry = ledger_entries(logto)[-1]
    assert entry["before"]["branding"] == {
        "logoUrl": "https://old/logo.png",
        "darkLogoUrl": None,
        "favicon": None,
        "darkFavicon": None,
    }
    assert entry["before"]["color"] == {
        "primaryColor": "#6139F6",
        "isDarkModeEnabled": False,
    }
    assert logto("undo").returncode == 0
    assert fake == original


def test_set_sign_in_exp_accepts_svg_data_uri_and_undoes(logto):
    fake = logto.fake.sign_in_exp
    original = json.loads(json.dumps(fake))
    uri = "data:image/svg+xml;base64," + base64.b64encode(b"<svg/>").decode()
    proc = logto(
        "set-sign-in-exp",
        "--logo-url",
        uri,
        "--dark-logo-url",
        uri,
        "--favicon",
        uri,
        "--dark-favicon",
        uri,
    )
    assert proc.returncode == 0, proc.stderr
    assert fake["branding"] == {
        "logoUrl": uri,
        "darkLogoUrl": uri,
        "favicon": uri,
        "darkFavicon": uri,
    }
    assert logto("undo").returncode == 0
    assert fake == original


def test_clear_terms_links_empties_both_and_undoes(logto):
    fake = logto.fake.sign_in_exp
    fake["termsOfUseUrl"] = "https://media.tenor.com/x.gif"
    fake["privacyPolicyUrl"] = "https://media.tenor.com/y.gif"
    original = json.loads(json.dumps(fake))
    assert logto("set-sign-in-exp", "--clear-terms-links").returncode == 0
    assert fake["termsOfUseUrl"] is None
    assert fake["privacyPolicyUrl"] is None
    assert "already set" in logto("set-sign-in-exp", "--clear-terms-links").stdout
    assert logto("undo").returncode == 0
    assert fake == original


def test_set_app_sign_in_exp_creates_merges_and_undoes(logto):
    logto("ensure-app", "gate")
    app_id = logto.fake.apps[0]["id"]
    args = (
        "set-app-sign-in-exp",
        "gate",
        "--display-name",
        "lifekit",
        "--logo-url",
        "https://h/lk.svg",
        "--primary-color",
        "#4f46e5",
        "--dark-primary-color",
        "#8e9aff",
    )
    proc = logto(*args)
    assert proc.returncode == 0, proc.stderr
    assert logto.fake.app_sie[app_id] == {
        "displayName": "lifekit",
        "branding": {"logoUrl": "https://h/lk.svg"},
        "color": {"primaryColor": "#4f46e5", "darkPrimaryColor": "#8e9aff"},
    }
    assert "already set" in logto(*args).stdout
    # a later change keeps the leaves it did not ask for
    assert (
        logto("set-app-sign-in-exp", "gate", "--primary-color", "#000000").returncode
        == 0
    )
    assert logto.fake.app_sie[app_id]["color"] == {
        "primaryColor": "#000000",
        "darkPrimaryColor": "#8e9aff",
    }
    assert logto("undo").returncode == 0
    assert logto.fake.app_sie[app_id]["color"]["primaryColor"] == "#4f46e5"


def test_set_app_sign_in_exp_unknown_app(logto):
    assert logto("set-app-sign-in-exp", "nope", "--display-name", "x").returncode == 1
    proc = logto("set-app-sign-in-exp", "nope", "--display-name", "x", "--if-exists")
    assert proc.returncode == 0
    assert "skipped" in proc.stdout
    assert logto("set-app-sign-in-exp", "nope").returncode != 0
    assert (
        logto("set-app-sign-in-exp", "nope", "--primary-color", "red").returncode == 2
    )


def test_set_sign_in_exp_rejects_bad_input(logto):
    assert logto("set-sign-in-exp").returncode != 0
    assert logto("set-sign-in-exp", "--primary-color", "red").returncode == 2
    assert logto("set-sign-in-exp", "--logo-url", "javascript:x").returncode == 2
    for bad in (
        "data:text/html;base64,PHNjcmlwdD4=",
        "data:image/svg+xml,<svg/>",
        "data:image/png;base64,iVBORw0KGgo=",
        "data:image/svg+xml;base64,not base64!",
    ):
        assert logto("set-sign-in-exp", "--dark-favicon", bad).returncode == 2
    assert logto("set-sign-in-exp", "--sign-in-identifiers", "fax").returncode == 2
    assert not [r for r in logto.fake.requests if r[0] == "PATCH"]


def smtp(logto, *args, password=SMTP_PASSWORD_AS_SHOWN):
    return logto(
        "set-email-connector",
        "--user",
        "me@gmail.example",
        *args,
        extra_env={"LOGTO_SMTP_PASSWORD": password},
    )


def test_set_email_connector_creates_idempotently(logto):
    proc = smtp(logto)
    assert proc.returncode == 0, proc.stderr
    assert "created" in proc.stdout
    (conn,) = logto.fake.connectors
    cfg = conn["config"]
    assert (cfg["host"], cfg["port"], cfg["secure"]) == ("smtp.gmail.com", 465, True)
    assert cfg["auth"] == {
        "type": "login",
        "user": "me@gmail.example",
        "pass": SMTP_PASSWORD,
    }
    assert cfg["fromEmail"] == "me@gmail.example"
    assert "requireTLS" not in cfg
    assert {"SignIn", "Register", "ForgotPassword", "Generic"} <= {
        t["usageType"] for t in cfg["templates"]
    }
    assert all("{{code}}" in t["content"] for t in cfg["templates"])
    (entry,) = ledger_entries(logto)
    assert entry["action"] == "create-email-connector"
    assert entry["undo"] == {
        "method": "DELETE",
        "path": f"/api/connectors/{conn['id']}",
    }
    again = smtp(logto)
    assert "already set" in again.stdout
    assert [r[0] for r in logto.fake.requests if r[1] == "/api/connectors"] == [
        "GET",
        "POST",
        "GET",
    ]


def test_set_email_connector_updates_without_a_secret_in_the_ledger(logto):
    smtp(logto)
    proc = smtp(logto, "--from-name", "Sign in", "--from-email", "alias@gmail.example")
    assert proc.returncode == 0, proc.stderr
    assert "updated fromEmail" in proc.stdout
    assert (
        logto.fake.connectors[0]["config"]["fromEmail"]
        == "Sign in <alias@gmail.example>"
    )
    update = ledger_entries(logto)[-1]
    assert update["action"] == "update-email-connector"
    assert update["changed"] == ["fromEmail"]
    assert "undo" not in update
    # the password changes: reported by field name only
    rotated = smtp(
        logto,
        "--from-name",
        "Sign in",
        "--from-email",
        "alias@gmail.example",
        password="zzzzzzzzzzzzzzzz",
    )
    assert "updated auth" in rotated.stdout
    assert "zzzzzzzzzzzzzzzz" not in rotated.stdout + rotated.stderr
    assert "zzzzzzzzzzzzzzzz" not in logto.ledger.read_text()


def test_set_email_connector_takes_no_host_or_port(logto):
    for flag, value in (("--host", "smtp.resend.com"), ("--port", "587")):
        assert smtp(logto, flag, value).returncode == 2
    assert not [r for r in logto.fake.requests if r[1] == "/api/connectors"]


def test_code_sign_in_is_email_only(logto):
    proc = logto("set-sign-in-exp", "--code-sign-in-identifiers", "phone")
    assert proc.returncode == 2
    assert not [r for r in logto.fake.requests if r[0] == "PATCH"]


def test_set_email_connector_needs_a_password(logto):
    for password in ("", "   "):
        proc = smtp(logto, password=password)
        assert proc.returncode != 0
        assert "LOGTO_SMTP_PASSWORD" in proc.stderr
    assert not [r for r in logto.fake.requests if r[1] == "/api/connectors"]
    bare = logto("set-email-connector", "--user", "me@gmail.example")
    assert bare.returncode != 0 and "LOGTO_SMTP_PASSWORD" in bare.stderr


def test_set_email_connector_refuses_a_different_email_connector(logto):
    logto.fake.connectors.append(
        {"id": "c0", "type": "Email", "connectorId": "aliyun-dm", "config": {}}
    )
    proc = smtp(logto)
    assert proc.returncode == 1
    assert "another email connector" in proc.stderr
    assert [r for r in logto.fake.requests if r[0] != "GET"] == []


def test_email_code_sign_in_needs_the_connector_and_undoes(logto):
    fake = logto.fake.sign_in_exp
    args = (
        "set-sign-in-exp",
        "--sign-in-identifiers",
        "email",
        "username",
        "--code-sign-in-identifiers",
        "email",
    )
    refused = logto(*args)
    assert refused.returncode == 1
    assert "no email connector" in refused.stderr
    smtp(logto)
    proc = logto(*args)
    assert proc.returncode == 0, proc.stderr
    methods = {m["identifier"]: m for m in fake["signIn"]["methods"]}
    assert (methods["email"]["password"], methods["email"]["verificationCode"]) == (
        True,
        True,
    )
    assert (
        methods["username"]["password"],
        methods["username"]["verificationCode"],
    ) == (
        True,
        False,
    )
    assert "already set" in logto(*args).stdout
    code_only = logto("set-sign-in-exp", "--code-sign-in-identifiers", "email")
    assert code_only.returncode == 0
    (only,) = fake["signIn"]["methods"]
    assert (only["identifier"], only["password"], only["verificationCode"]) == (
        "email",
        False,
        True,
    )


def test_undo_deletes_the_created_connector(logto):
    smtp(logto)
    assert logto("undo").returncode == 0
    assert logto.fake.connectors == []


def test_send_test_email_uses_the_stored_config(logto):
    missing = logto("send-test-email", "you@example.com")
    assert missing.returncode == 1 and "no email connector" in missing.stderr
    smtp(logto)
    proc = logto("send-test-email", "you@example.com")
    assert proc.returncode == 0, proc.stderr
    (sent,) = logto.fake.test_sends
    assert sent["email"] == "you@example.com"
    assert sent["config"]["auth"]["pass"] == SMTP_PASSWORD
    assert "you@example.com" in proc.stdout


def test_ledger_needs_no_credentials(logto, tmp_path):
    logto("ensure-role", "admin")
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "LOGTO_ADMIN_LEDGER": str(logto.ledger),
    }
    proc = subprocess.run(
        ["python3", str(ADMIN), "ledger"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert '"action": "create-role"' in proc.stdout
    assert (logto.ledger.stat().st_mode & 0o777) == 0o600


DOCKER_STUB = """#!/bin/sh
echo "docker $*" >>"$DOCKER_LOG"
[ "$1" = ps ] && [ -n "$PG_CTR" ] && echo "$PG_CTR"
exit 0
"""


@pytest.fixture
def bootstrap(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(DOCKER_STUB)
    (bin_dir / "docker").chmod(0o755)
    log = tmp_path / "docker.log"

    def run(*args, container="", project=None):
        env = {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "DOCKER_LOG": str(log),
            "PG_CTR": container,
        }
        if project:
            env["IDENTITY_PROJECT"] = project
        return subprocess.run(
            ["bash", str(BOOTSTRAP), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    run.log = log
    return run


@pytest.mark.parametrize(
    "args",
    [(), ("bogus",), ("apply", "--env-out"), ("apply", "extra"), ("remove", "x")],
)
def test_bootstrap_usage(bootstrap, args):
    assert bootstrap(*args).returncode == 2


def test_bootstrap_needs_the_postgres_container(bootstrap):
    proc = bootstrap("status")
    assert proc.returncode == 1
    assert "no running postgres container in compose project identity" in proc.stderr
    log = bootstrap.log.read_text()
    assert "label=com.docker.compose.project=identity" in log
    assert "label=com.docker.compose.service=postgres" in log


def test_bootstrap_project_override_and_env_out_guard(bootstrap, tmp_path):
    existing = tmp_path / "m2m.env"
    existing.write_text("keep\n")
    proc = bootstrap(
        "apply", "--env-out", str(existing), container="abc", project="logto-rehearsal"
    )
    assert proc.returncode == 1
    assert "not overwriting" in proc.stderr
    assert existing.read_text() == "keep\n"
    log = bootstrap.log.read_text()
    assert "label=com.docker.compose.project=logto-rehearsal" in log
    assert "exec" not in log


def test_create_user_is_get_or_create_and_undoable(logto):
    first = logto("create-user", "New.Person@Example.com", "--name", "New")
    assert first.returncode == 0, first.stderr
    assert "created" in first.stdout
    made = logto.fake.users[-1]
    assert made["primaryEmail"] == "new.person@example.com"
    assert made["name"] == "New"
    assert "password" not in made
    second = logto("create-user", "new.person@example.com")
    assert "exists" in second.stdout
    assert len(logto.fake.users) == 3
    entries = ledger_entries(logto)
    assert [e["action"] for e in entries] == ["create-user"]
    assert entries[0]["undo"] == {
        "method": "DELETE",
        "path": f"/api/users/{made['id']}",
    }
    assert logto("undo").returncode == 0
    assert all(u["id"] != made["id"] for u in logto.fake.users)


FLEET = "https://fleet.example.invalid/api"
FLEET_SCOPES = ("fleet:read", "fleet:recategorise", "basket:catalog-add")


def ensure_fleet_resource(run, *scopes):
    return run(
        "ensure-resource",
        FLEET,
        "--name",
        "Fleet apps",
        *[a for sc in (scopes or FLEET_SCOPES) for a in ("--scope", sc)],
    )


def ensure_fleet_app(run, *scopes, extra=()):
    return run(
        "ensure-m2m-app",
        "fleet-agent",
        "--resource",
        FLEET,
        *[a for sc in (scopes or FLEET_SCOPES) for a in ("--scope", sc)],
        *extra,
    )


def test_ensure_resource_creates_then_changes_nothing(logto):
    first = ensure_fleet_resource(logto)
    assert first.returncode == 0, first.stderr
    assert "created" in first.stdout
    res = logto.fake.resources[0]
    assert res["indicator"] == FLEET
    assert res["accessTokenTtl"] == 3600
    assert sorted(s["name"] for s in logto.fake.resource_scopes[res["id"]]) == sorted(
        FLEET_SCOPES
    )
    before = len(ledger_entries(logto))
    again = ensure_fleet_resource(logto)
    assert again.returncode == 0, again.stderr
    assert "created" not in again.stdout
    assert len(ledger_entries(logto)) == before
    assert len(logto.fake.resources) == 1


def test_ensure_resource_adds_a_scope_and_never_removes_one(logto):
    ensure_fleet_resource(logto)
    proc = ensure_fleet_resource(logto, "fleet:read", "basket:price-ingest")
    assert proc.returncode == 0, proc.stderr
    names = {s["name"] for s in logto.fake.resource_scopes["res1"]}
    assert names == {*FLEET_SCOPES, "basket:price-ingest"}


def test_ensure_resource_rejects_a_bad_scope_name(logto):
    proc = ensure_fleet_resource(logto, "has space")
    assert proc.returncode == 2
    assert not logto.fake.resources


def test_ensure_m2m_app_builds_role_scopes_and_grant(logto, tmp_path):
    ensure_fleet_resource(logto)
    secret_file = tmp_path / "fleet.secret"
    proc = ensure_fleet_app(
        logto,
        "fleet:read",
        "fleet:recategorise",
        extra=("--secret-file", str(secret_file)),
    )
    assert proc.returncode == 0, proc.stderr
    app = next(a for a in logto.fake.apps if a["name"] == "fleet-agent")
    assert app["type"] == "MachineToMachine"
    role = next(r for r in logto.fake.roles if r["name"] == "fleet-agent")
    assert role["type"] == "MachineToMachine"
    held = {
        s["name"]
        for s in logto.fake.resource_scopes["res1"]
        if s["id"] in logto.fake.role_scopes[role["id"]]
    }
    assert held == {"fleet:read", "fleet:recategorise"}
    assert logto.fake.app_roles[app["id"]] == [role["id"]]
    assert secret_file.read_text() == GATE_SECRET
    assert oct(secret_file.stat().st_mode & 0o777) == "0o600"
    assert [e["action"] for e in ledger_entries(logto)] == [
        "create-resource",
        "create-scope",
        "create-scope",
        "create-scope",
        "create-app",
        "create-role",
        "grant-app-role",
    ]


def test_ensure_m2m_app_is_idempotent_and_prints_no_secret(logto):
    ensure_fleet_resource(logto)
    ensure_fleet_app(logto)
    before = len(ledger_entries(logto))
    requests = len(logto.fake.requests)
    again = ensure_fleet_app(logto)
    assert again.returncode == 0, again.stderr
    assert len(ledger_entries(logto)) == before
    assert all(m == "GET" for m, _, _ in logto.fake.requests[requests:])
    assert len(logto.fake.apps) == 1
    assert GATE_SECRET not in again.stdout + again.stderr


def test_ensure_m2m_app_narrows_a_role_that_holds_more(logto):
    ensure_fleet_resource(logto)
    ensure_fleet_app(logto)
    proc = ensure_fleet_app(logto, "fleet:read")
    assert proc.returncode == 0, proc.stderr
    role = next(r for r in logto.fake.roles if r["name"] == "fleet-agent")
    names = {
        s["name"]
        for s in logto.fake.resource_scopes["res1"]
        if s["id"] in logto.fake.role_scopes[role["id"]]
    }
    assert names == {"fleet:read"}
    actions = [e["action"] for e in ledger_entries(logto)]
    assert actions.count("remove-role-scope") == 2
    # and widening again is one add per scope
    ensure_fleet_app(logto, *FLEET_SCOPES)
    assert len(logto.fake.role_scopes[role["id"]]) == 3


def test_ensure_m2m_app_refuses_unknown_resource_scope_and_wrong_types(logto):
    no_resource = ensure_fleet_app(logto)
    assert no_resource.returncode == 1
    assert "ensure-resource first" in no_resource.stderr
    ensure_fleet_resource(logto)
    bad_scope = ensure_fleet_app(logto, "fleet:read", "fleet:write")
    assert bad_scope.returncode == 1
    assert "fleet:write" in bad_scope.stderr
    assert not logto.fake.apps and not logto.fake.roles
    logto.fake.apps.append({"id": "w1", "name": "fleet-agent", "type": "Traditional"})
    wrong_app = ensure_fleet_app(logto)
    assert wrong_app.returncode == 1
    assert "not MachineToMachine" in wrong_app.stderr
    logto.fake.apps.clear()
    logto.fake.roles.append({"id": "u1r", "name": "fleet-agent", "type": "User"})
    wrong_role = ensure_fleet_app(logto)
    assert wrong_role.returncode == 1
    assert "not MachineToMachine" in wrong_role.stderr


def test_ensure_m2m_app_undo_reverses_in_order(logto):
    ensure_fleet_resource(logto)
    ensure_fleet_app(logto)
    while logto("undo").returncode == 0:
        pass
    assert not logto.fake.apps
    assert not logto.fake.roles
    assert not logto.fake.resources


def test_rotate_secret_writes_the_new_and_drops_the_old(logto, tmp_path):
    ensure_fleet_resource(logto)
    ensure_fleet_app(logto)
    target = tmp_path / "new.secret"
    proc = logto("rotate-secret", "fleet-agent", "--secret-file", str(target))
    assert proc.returncode == 0, proc.stderr
    app_id = next(a["id"] for a in logto.fake.apps if a["name"] == "fleet-agent")
    live = logto.fake.secrets[app_id]
    assert [s["name"].startswith("rotated-") for s in live] == [True]
    assert target.read_text() == live[0]["value"] != GATE_SECRET
    assert oct(target.stat().st_mode & 0o777) == "0o600"
    entry = ledger_entries(logto)[-1]
    assert entry["action"] == "rotate-secret"
    assert "undo" not in entry
    assert live[0]["value"] not in logto.ledger.read_text()
    refused = logto("rotate-secret", "fleet-agent", "--secret-file", str(target))
    assert refused.returncode == 1
    assert "not overwriting" in refused.stderr
    assert len(logto.fake.secrets[app_id]) == 1


def test_revoke_app_takes_the_role_away_and_undo_restores_it(logto):
    ensure_fleet_resource(logto)
    ensure_fleet_app(logto)
    app = next(a for a in logto.fake.apps if a["name"] == "fleet-agent")
    proc = logto("revoke-app", "fleet-agent")
    assert proc.returncode == 0, proc.stderr
    assert logto.fake.app_roles[app["id"]] == []
    again = logto("revoke-app", "fleet-agent")
    assert "already revoked" in again.stdout
    assert logto("undo").returncode == 0
    assert len(logto.fake.app_roles[app["id"]]) == 1


def test_revoke_app_delete_and_absent(logto):
    assert "absent" in logto("revoke-app", "fleet-agent").stdout
    ensure_fleet_resource(logto)
    ensure_fleet_app(logto)
    proc = logto("revoke-app", "fleet-agent", "--delete")
    assert proc.returncode == 0, proc.stderr
    assert not logto.fake.apps


def test_revoke_app_refuses_a_non_machine_app(logto):
    logto("ensure-app", "Grafana")
    proc = logto("revoke-app", "Grafana")
    assert proc.returncode == 1
    assert "not MachineToMachine" in proc.stderr
    assert logto.fake.apps


def test_app_status_prints_roles_scopes_and_count_only(logto):
    ensure_fleet_resource(logto)
    ensure_fleet_app(logto, "fleet:read")
    proc = logto("app-status", "fleet-agent")
    assert proc.returncode == 0, proc.stderr
    assert "roles [fleet-agent]" in proc.stdout
    assert "scopes [fleet:read]" in proc.stdout
    assert "1 live secret(s)" in proc.stdout
    assert "absent" in logto("app-status", "nope").stdout


def test_app_status_of_a_sign_in_app_shows_its_uris(logto, tmp_path):
    secret = tmp_path / "web.secret"
    logto(
        "ensure-app",
        "Web",
        "--redirect-uri",
        "https://x.invalid/cb",
        "--post-logout-uri",
        "https://x.invalid/out",
        "--secret-file",
        str(secret),
    )
    proc = logto("app-status", "Web")
    assert proc.returncode == 0, proc.stderr
    assert "redirect [https://x.invalid/cb]" in proc.stdout
    assert "post-logout [https://x.invalid/out]" in proc.stdout
    assert "1 live secret(s)" in proc.stdout
    assert secret.read_text().strip() not in proc.stdout


def test_token_check_asks_for_the_resource_and_scopes_given(logto):
    ensure_fleet_resource(logto)
    proc = logto(
        "token-check", "--resource", FLEET, "--scope", "fleet:read", "--scope", "x:y"
    )
    assert proc.returncode == 0, proc.stderr
    assert "scope fleet:read x:y" in proc.stdout
    unknown = logto("token-check", "--resource", "https://nowhere.invalid/")
    assert unknown.returncode == 1


FLEET_SH = REPO / "scripts/identity/fleet-agent.sh"

# A sops stand-in: "encrypt" keeps the dotenv and appends the recipients like
# sops does, "decrypt" drops the metadata lines. Real sops runs on the box.
STUB_SOPS = """#!/usr/bin/env bash
if [ -n "${SOPS_AGE_KEY_FILE:-}" ] && [ ! -e "$SOPS_AGE_KEY_FILE" ] && [ -n "${SOPS_AGE_KEY:-}" ]; then
  echo 'failed to open SOPS_AGE_KEY_FILE file' >&2
  exit 128
fi
case "$1" in
  decrypt) grep -v '^sops_' "${@: -1}" ;;
  encrypt)
    if [ -e "$PWD/.sops.yaml" ]; then
      echo 'error loading config: no matching creation rules found' >&2
      exit 128
    fi
    file="${@: -1}"
    cat "$file"
    n=0
    for k in $(printf '%s' "$3" | tr ',' ' '); do echo "sops_age__list_${n}__map_recipient=$k"; n=$((n+1)); done
    ;;
  *) exit 64 ;;
esac
"""


@pytest.fixture
def fleet(logto, tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "sops"
    stub.write_text(STUB_SOPS)
    stub.chmod(0o755)
    m2m = tmp_path / "m2m.env.sops"
    m2m.write_text(
        f"LOGTO_M2M_APP_ID={APP_ID}\nLOGTO_M2M_APP_SECRET={APP_SECRET}\n"
        "sops_age__list_0__map_recipient=age1captainkey\n"
        "sops_age__list_1__map_recipient=age1firstmatekey\n"
    )
    store = tmp_path / "cfg" / "fleet-agent.env.sops"

    def run(*args, script=FLEET_SH, cwd=None, **extra):
        env = {
            **extra,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "LOGTO_ENDPOINT": logto.endpoint,
            "LOGTO_ADMIN_LEDGER": str(logto.ledger),
            "FIRSTMATE_LOGTO_M2M_SOPS": str(m2m),
            "FLEET_AGENT_SOPS": str(store),
            "FLEET_RESOURCE": FLEET,
        }
        proc = subprocess.run(
            ["bash", str(script), *args],
            env=env,
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )
        logto.outputs.append(proc.stdout + proc.stderr)
        return proc

    run.store = store
    run.logto = logto
    return run


def test_fleet_issue_runs_on_an_injected_age_key_with_no_key_file(fleet):
    """Intent: the age key moves into Infinitary Secrets and its file is removed,
    so an approved run's SOPS_AGE_KEY must be enough (sops refuses a
    SOPS_AGE_KEY_FILE that does not exist, as the stand-in does)."""
    proc = fleet("issue", SOPS_AGE_KEY="stand-in-age-key")
    assert proc.returncode == 0, proc.stderr
    assert stored(fleet, "FLEET_AGENT_CLIENT_SECRET") == GATE_SECRET


def test_fleet_issue_works_from_a_private_copy_of_the_script(fleet, tmp_path):
    """Intent: an approved Infinitary Secrets run starts a script file from a
    private copy with no sibling files; the checkout is the working folder."""
    lone = tmp_path / "private" / "fleet-agent.sh"
    lone.parent.mkdir()
    lone.write_bytes(FLEET_SH.read_bytes())
    proc = fleet("issue", script=lone, cwd=REPO, SOPS_AGE_KEY="stand-in-age-key")
    assert proc.returncode == 0, proc.stderr
    assert stored(fleet, "FLEET_AGENT_CLIENT_SECRET") == GATE_SECRET


def stored(fleet, key):
    for line in fleet.store.read_text().splitlines():
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1]
    return None


def test_fleet_issue_creates_everything_and_stores_the_secret_only_there(fleet):
    proc = fleet("issue")
    assert proc.returncode == 0, proc.stderr
    fake = fleet.logto.fake
    app = next(a for a in fake.apps if a["name"] == "fleet-agent")
    assert app["type"] == "MachineToMachine"
    assert {s["name"] for s in fake.resource_scopes["res1"]} == {
        "fleet:read",
        "fleet:recategorise",
        "basket:price-ingest",
        "basket:catalog-read",
        "basket:catalog-add",
    }
    role = next(r for r in fake.roles if r["name"] == "fleet-agent")
    assert len(fake.role_scopes[role["id"]]) == 5
    assert oct(fleet.store.stat().st_mode & 0o777) == "0o600"
    assert stored(fleet, "FLEET_AGENT_CLIENT_ID") == app["id"]
    assert stored(fleet, "FLEET_AGENT_CLIENT_SECRET") == GATE_SECRET
    assert stored(fleet, "FLEET_AGENT_RESOURCE") == FLEET
    # the store is encrypted to the same recipients as the firstmate-ops file
    text = fleet.store.read_text()
    assert "age1captainkey" in text and "age1firstmatekey" in text
    assert GATE_SECRET not in proc.stdout + proc.stderr
    assert list(fleet.store.parent.iterdir()) == [fleet.store]


def test_fleet_issue_twice_changes_nothing(fleet):
    assert fleet("issue").returncode == 0
    entries = len(ledger_entries(fleet.logto))
    before = fleet.store.read_bytes()
    again = fleet("issue")
    assert again.returncode == 0, again.stderr
    assert "not touched" in again.stdout
    assert len(ledger_entries(fleet.logto)) == entries
    assert fleet.store.read_bytes() == before
    assert len(fleet.logto.fake.apps) == 1


def test_fleet_issue_replaces_a_store_that_belongs_to_a_deleted_app(fleet):
    assert fleet("issue").returncode == 0
    assert fleet("revoke", "--delete").returncode == 0
    assert not fleet.store.exists()
    fleet.store.parent.mkdir(exist_ok=True)
    fleet.store.write_text(
        "FLEET_AGENT_CLIENT_ID=gone\nFLEET_AGENT_CLIENT_SECRET=STORED-SECRET\n"
    )
    assert fleet("issue").returncode == 0
    new_id = next(a["id"] for a in fleet.logto.fake.apps if a["name"] == "fleet-agent")
    assert stored(fleet, "FLEET_AGENT_CLIENT_ID") == new_id
    assert "STORED-SECRET" not in fleet.store.read_text()


def test_fleet_verify_gets_a_token_with_the_stored_credentials(fleet):
    assert fleet("verify").returncode == 1
    assert fleet("issue").returncode == 0
    proc = fleet("verify")
    assert proc.returncode == 0, proc.stderr
    assert "token ok: scope fleet:read" in proc.stdout
    assert TOKEN not in proc.stdout


def test_fleet_verify_fails_once_the_role_is_revoked(fleet):
    assert fleet("issue").returncode == 0
    assert fleet("verify").returncode == 0
    assert fleet("revoke").returncode == 0
    proc = fleet("verify")
    assert proc.returncode == 1
    assert "lacks scope" in proc.stderr
    assert "fleet:read" in proc.stderr


def test_fleet_rotate_replaces_the_stored_secret(fleet):
    assert fleet("rotate").returncode == 1
    assert fleet("issue").returncode == 0
    proc = fleet("rotate")
    assert proc.returncode == 0, proc.stderr
    new = stored(fleet, "FLEET_AGENT_CLIENT_SECRET")
    assert new != GATE_SECRET
    assert new.startswith("rotated-secret-value-")
    app_id = next(a["id"] for a in fleet.logto.fake.apps if a["name"] == "fleet-agent")
    assert [s["value"] for s in fleet.logto.fake.secrets[app_id]] == [new]
    assert fleet("verify").returncode == 0
    assert new not in proc.stdout + proc.stderr


def test_fleet_revoke_keeps_the_app_and_delete_removes_app_and_store(fleet):
    assert fleet("issue").returncode == 0
    soft = fleet("revoke")
    assert soft.returncode == 0, soft.stderr
    assert "at most an hour" in soft.stdout
    assert len(fleet.logto.fake.apps) == 1
    assert fleet.store.exists()
    status = fleet("status")
    assert status.returncode == 0
    assert "roles []" in status.stdout
    assert "matching the app" in status.stdout
    hard = fleet("revoke", "--delete")
    assert hard.returncode == 0, hard.stderr
    assert not any(a["name"] == "fleet-agent" for a in fleet.logto.fake.apps)
    assert not fleet.store.exists()


def test_fleet_usage_errors(fleet):
    assert fleet().returncode == 2
    assert fleet("nope").returncode == 2
    assert fleet("revoke", "--now").returncode == 2
    assert fleet("issue", "extra").returncode == 2
