"""logto-admin.py set-password, against the fake Management API in logto_fake.py."""

from __future__ import annotations

from logto_fake import USER_PASSWORD, ledger_entries


def test_set_password_sets_verifies_and_records_ids_only(logto):
    # Source: SCR-292, the smoke user's password rotates without a value in argv, output or ledger.
    proc = logto(
        "set-password",
        "member@example.com",
        extra_env={"LOGTO_USER_PASSWORD": USER_PASSWORD},
    )
    assert proc.returncode == 0, proc.stderr
    assert logto.fake.passwords == {"u2": USER_PASSWORD}
    assert ("POST", "/api/users/u2/password/verify", {"password": USER_PASSWORD}) in (
        logto.fake.requests
    )
    entries = ledger_entries(logto)
    assert [e["action"] for e in entries] == ["set-password"]
    assert entries[0]["user"] == {"id": "u2"}
    assert "undo" not in entries[0]
    assert logto("undo").returncode == 1


def test_set_password_needs_the_environment_variable(logto):
    proc = logto("set-password", "member@example.com")
    assert proc.returncode == 1
    assert "LOGTO_USER_PASSWORD" in proc.stderr
    assert logto.fake.passwords == {}
    assert not logto.ledger.exists()


def test_set_password_unknown_user_changes_nothing(logto):
    proc = logto(
        "set-password",
        "nobody@example.com",
        extra_env={"LOGTO_USER_PASSWORD": USER_PASSWORD},
    )
    assert proc.returncode == 1
    assert logto.fake.passwords == {}


def test_set_password_fails_when_verify_rejects(logto):
    logto.fake.reject_verify = True
    proc = logto("set-password", "u1", extra_env={"LOGTO_USER_PASSWORD": USER_PASSWORD})
    assert proc.returncode == 1
    assert "422" in proc.stderr
    assert not logto.ledger.exists()
