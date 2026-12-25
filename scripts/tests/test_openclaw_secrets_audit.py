"""The deploy's secrets audit verdict: scripts/openclaw-secrets-audit.py.

Intent: the secrets runbook's "Gate" section names exactly the audit findings
that remain, and a plaintext Anthropic profile in an agent store must not come
back unseen again (anthropic:default, removed 2026-09-30, was back by
2026-10-22). The reports below are the live gateway's `openclaw secrets audit
--allow-exec --json` of 2026-12-21 (OpenClaw 2026.12.14), with the OpenAI
account address replaced by an invented one.

Intent for --state-dir: no auth store or copy of one may keep a credential no
live store holds any more unseen. After the 2026-12-21 removal Finance and
Kit's Claude token stayed in 12 migration copies, in their rows and in the
anthropic plugin's cached model list, and in the unused space of both live
stores. The stores below have the live tables' schema, OpenClaw's JSON form
and profile shapes of that day; the credential values are invented.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
VERDICT = REPO / "scripts/openclaw-secrets-audit.py"

ADDRESS = "jane.doe+ops@mail.example.com"
STATE = "/home/node/.openclaw/state/openclaw.sqlite"


def agent_store(agent: str) -> str:
    return f"/home/node/.openclaw/agents/{agent}/agent/openclaw-agent.sqlite"


def plaintext_key(agent: str, profile: str, provider: str) -> dict:
    return {
        "code": "PLAINTEXT_FOUND",
        "severity": "warn",
        "file": agent_store(agent),
        "jsonPath": f"profiles.{profile}.key",
        "message": "Auth profile API key is stored as plaintext.",
        "provider": provider,
        "profileId": profile,
    }


LEGACY_ROW = {
    "code": "LEGACY_RESIDUE",
    "severity": "info",
    "file": STATE,
    "jsonPath": f"profiles.openai:{ADDRESS}",
    "message": "OAuth credentials are present (out of scope for static SecretRef migration).",
    "provider": "openai",
    "profileId": f"openai:{ADDRESS}",
}
SHARED_SETUP_TOKEN = {
    "code": "PLAINTEXT_FOUND",
    "severity": "warn",
    "file": STATE,
    "jsonPath": "profiles.anthropic:setup-token.token",
    "message": "Auth profile token is stored as plaintext.",
    "provider": "anthropic",
    "profileId": "anthropic:setup-token",
}
AGENT_COPIES = [
    plaintext_key("finance", "anthropic:default", "anthropic"),
    plaintext_key("finance", "anthropic:cli-default", "anthropic"),
    plaintext_key("finance", "claude-cli:default", "claude-cli"),
    plaintext_key("kit", "anthropic:default", "anthropic"),
    plaintext_key("kit", "anthropic:cli-default", "anthropic"),
    plaintext_key("kit", "claude-cli:default", "claude-cli"),
    plaintext_key("reader", "anthropic:cli-default", "anthropic"),
    plaintext_key("reader", "claude-cli:default", "claude-cli"),
]


def report(findings: list[dict], status: str = "findings") -> str:
    return json.dumps(
        {
            "version": 1,
            "status": status,
            "resolution": {
                "refsChecked": 4,
                "skippedExecRefs": 0,
                "resolvabilityComplete": True,
            },
            "filesScanned": [STATE]
            + [agent_store(a) for a in ("finance", "kit", "reader")],
            "summary": {
                "plaintextCount": sum(f["code"] == "PLAINTEXT_FOUND" for f in findings)
            },
            "findings": findings,
        },
        indent=2,
    )


def run(raw: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(VERDICT), *args],
        input=raw,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_agent_store_copies_of_2026_12_21_fail_the_deploy_one_line_each():
    r = run(report([LEGACY_ROW, SHARED_SETUP_TOKEN, *AGENT_COPIES]))
    assert r.returncode == 1
    rejected = [line for line in r.stdout.splitlines() if line.endswith("NOT ACCEPTED")]
    assert rejected == [
        "- [PLAINTEXT_FOUND] agents/finance/agent/openclaw-agent.sqlite:profiles.anthropic:default.key NOT ACCEPTED",
        "- [PLAINTEXT_FOUND] agents/finance/agent/openclaw-agent.sqlite:profiles.anthropic:cli-default.key NOT ACCEPTED",
        "- [PLAINTEXT_FOUND] agents/finance/agent/openclaw-agent.sqlite:profiles.claude-cli:default.key NOT ACCEPTED",
        "- [PLAINTEXT_FOUND] agents/kit/agent/openclaw-agent.sqlite:profiles.anthropic:default.key NOT ACCEPTED",
        "- [PLAINTEXT_FOUND] agents/kit/agent/openclaw-agent.sqlite:profiles.anthropic:cli-default.key NOT ACCEPTED",
        "- [PLAINTEXT_FOUND] agents/kit/agent/openclaw-agent.sqlite:profiles.claude-cli:default.key NOT ACCEPTED",
        "- [PLAINTEXT_FOUND] agents/reader/agent/openclaw-agent.sqlite:profiles.anthropic:cli-default.key NOT ACCEPTED",
        "- [PLAINTEXT_FOUND] agents/reader/agent/openclaw-agent.sqlite:profiles.claude-cli:default.key NOT ACCEPTED",
    ]
    assert "10 finding(s), 8 not accepted" in r.stdout


def test_what_remains_after_the_removal_passes():
    r = run(report([LEGACY_ROW, SHARED_SETUP_TOKEN]))
    assert r.returncode == 0, r.stdout
    assert "2 finding(s), 0 not accepted" in r.stdout


def test_a_clean_audit_passes():
    r = run(report([], status="clean"))
    assert r.returncode == 0, r.stdout


def test_an_unresolved_ref_fails_even_beside_accepted_findings():
    # What the audit printed in a 2026-12-21 rehearsal with the key gone and its profile left.
    unresolved = {
        "code": "REF_UNRESOLVED",
        "severity": "error",
        "file": agent_store("kit"),
        "jsonPath": "profiles.anthropic:api-key.key",
        "message": "Failed to resolve exec:sops:anthropic-api-key (NOT_FOUND)",
        "provider": "anthropic",
        "profileId": "anthropic:api-key",
    }
    r = run(report([LEGACY_ROW, SHARED_SETUP_TOKEN, unresolved], status="unresolved"))
    assert r.returncode == 1
    assert (
        "[REF_UNRESOLVED] agents/kit/agent/openclaw-agent.sqlite:profiles.anthropic:api-key.key NOT ACCEPTED"
        in r.stdout
    )


def test_the_shared_setup_token_is_accepted_only_in_the_shared_store():
    in_an_agent_store = {**SHARED_SETUP_TOKEN, "file": agent_store("kit")}
    r = run(report([in_an_agent_store]))
    assert r.returncode == 1


def test_the_account_address_is_never_printed():
    r = run(
        report(
            [
                LEGACY_ROW,
                {
                    **LEGACY_ROW,
                    "code": "PLAINTEXT_FOUND",
                    "jsonPath": f"profiles.openai:{ADDRESS}.access",
                },
            ]
        )
    )
    assert ADDRESS not in r.stdout + r.stderr
    assert (
        "[LEGACY_RESIDUE] state/openclaw.sqlite:profiles.openai:<account> accepted"
        in r.stdout
    )


def test_the_setup_token_is_the_only_plaintext_accepted_in_the_shared_store():
    anthropic_default_there = {
        **SHARED_SETUP_TOKEN,
        "jsonPath": "profiles.anthropic:default.key",
        "message": "Auth profile API key is stored as plaintext.",
        "profileId": "anthropic:default",
    }
    r = run(report([SHARED_SETUP_TOKEN, anthropic_default_there]))
    assert r.returncode == 1
    assert (
        "- [PLAINTEXT_FOUND] state/openclaw.sqlite:profiles.anthropic:default.key NOT ACCEPTED"
        in r.stdout
    )


def test_an_audit_that_printed_no_report_is_its_own_failure():
    # `docker compose exec` puts its own errors on stderr, so the helper sees empty stdout.
    r = run("")
    assert r.returncode == 2
    assert "no audit report" in r.stdout


# The live tables, as OpenClaw 2026.12.14 creates them.
AGENT_STORE_TABLE = """CREATE TABLE auth_profile_store (
  store_key TEXT NOT NULL PRIMARY KEY,
  store_json TEXT NOT NULL,
  updated_at INTEGER NOT NULL
) STRICT"""
CACHE_TABLE = """CREATE TABLE cache_entries (
  scope TEXT NOT NULL,
  key TEXT NOT NULL,
  value_json TEXT,
  blob BLOB,
  expires_at INTEGER,
  updated_at INTEGER NOT NULL,
  PRIMARY KEY (scope, key)
) STRICT"""
SHARED_STORE_TABLE = """CREATE TABLE config_machine_state (
  state_key TEXT NOT NULL PRIMARY KEY,
  value_json TEXT NOT NULL,
  updated_at_ms INTEGER NOT NULL
) STRICT"""

FINANCE_KIT_TOKEN = "invented-0finance-kit-token-0001"
SHARED_SETUP_VALUE = "invented-0shared-setup-token-0001"
# What the cached model list of a SecretRef-backed agent holds instead of a key
# (career's and learnclaw's copies of 2026-12-04).
SECRETREF_PLACEHOLDER = "secretref-managed"
API_KEY_REF = {
    "type": "api_key",
    "provider": "anthropic",
    "keyRef": {"source": "exec", "provider": "sops", "id": "anthropic-api-key"},
}
SHARED_PROFILES = {
    f"openai:{ADDRESS}": {
        "type": "oauth",
        "provider": "openai",
        "access": "invented-codex-access-0001",
        "refresh": "invented-codex-refresh-0001",
        "expires": 1797900000000,
    },
    "anthropic:setup-token": {
        "type": "token",
        "provider": "anthropic",
        "token": SHARED_SETUP_VALUE,
        "expires": 1821105477021,
    },
}


def api_key(provider: str, value: str) -> dict:
    return {"type": "api_key", "provider": provider, "key": value}


def store_json(profiles: dict) -> str:
    # OpenClaw writes its auth stores' JSON without spaces.
    return json.dumps({"version": 1, "profiles": profiles}, separators=(",", ":"))


def model_catalog(keys: dict[str, str]) -> str:
    """The anthropic plugin's cached model list, indented as OpenClaw writes it."""
    providers = {
        provider: {
            "baseUrl": "https://api.anthropic.com",
            "api": "anthropic-messages",
            "models": [{"id": "claude-sonnet-4-5", "name": "Claude Sonnet 4.5"}],
            "apiKey": key,
        }
        for provider, key in keys.items()
    }
    return json.dumps(
        {"generatedBy": "openclaw-plugin-model-catalog-v1", "providers": providers},
        indent=2,
    )


def write_agent_store(
    path: Path, profiles: dict, cached: dict | None = None, removed: dict | None = None
) -> Path:
    """An agent store; `removed` profiles are written first, then taken out as on 2026-12-21."""
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    # OpenClaw's SQLite leaves freed space as it was; Debian's builds clear it by default.
    db.execute("pragma secure_delete=off")
    db.execute(AGENT_STORE_TABLE)
    db.execute(CACHE_TABLE)
    db.execute(
        "insert into auth_profile_store values ('primary', ?, 1797871000000)",
        (store_json({**(removed or {}), **profiles}),),
    )
    db.commit()
    if removed:
        db.execute(
            "update auth_profile_store set store_json = ?", (store_json(profiles),)
        )
        db.commit()
    if cached:
        db.execute(
            "insert into cache_entries values"
            " ('plugin-model-catalog-v1', 'anthropic', ?, null, null, 1797871000000)",
            (model_catalog(cached),),
        )
        db.commit()
    db.close()
    return path


def write_shared_store(path: Path, profiles: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute(SHARED_STORE_TABLE)
    db.execute(
        "insert into config_machine_state values ('authProfiles.store', ?, 1797871000000)",
        (store_json(profiles),),
    )
    db.commit()
    db.close()
    return path


MIGRATION = "auth-profile-migration-db4e9680-3c7d-4117-9667-b69133c90fca.bak"
STARTUP = "pre-startup-migration-e082ee66-93a2-8dd9-88e1-f123425377ef.bak"
OCT_7 = "pre-startup-migration-1b58566f-ee11-4a43-9f53-04791a1c1af5.bak"
BOTH_PROVIDERS = ("anthropic", "claude-cli")


def state_after_the_removal(root: Path) -> Path:
    """The state dir of 2026-12-21 evening: rows of the live stores clean, the rest not."""
    for agent in ("finance", "kit"):
        folder = root / f"agents/{agent}/agent"
        write_agent_store(
            folder / "openclaw-agent.sqlite",
            {"anthropic:api-key": API_KEY_REF},
            cached=dict.fromkeys(BOTH_PROVIDERS, SHARED_SETUP_VALUE),
            removed={
                "anthropic:default": api_key("anthropic", FINANCE_KIT_TOKEN),
                "claude-cli:default": api_key("claude-cli", FINANCE_KIT_TOKEN),
            },
        )
        write_agent_store(
            folder / f"openclaw-agent.sqlite.{MIGRATION}",
            {
                "anthropic:default": api_key("anthropic", FINANCE_KIT_TOKEN),
                "anthropic:api-key": API_KEY_REF,
                "claude-cli:default": api_key("claude-cli", FINANCE_KIT_TOKEN),
            },
            cached=dict.fromkeys(BOTH_PROVIDERS, FINANCE_KIT_TOKEN),
        )
        write_agent_store(
            folder / f"openclaw-agent.sqlite.{STARTUP}",
            {"anthropic:default": api_key("anthropic", FINANCE_KIT_TOKEN)},
        )
        # Before the profile existed, the cached model list already held the token.
        write_agent_store(
            folder / f"openclaw-agent.sqlite.{OCT_7}",
            {"anthropic:api-key": API_KEY_REF},
            cached={"anthropic": FINANCE_KIT_TOKEN},
        )
        # OpenClaw's own lock database beside the store.
        (folder / "openclaw-agent.sqlite.generation-lock.sqlite").write_bytes(b"")
    reader = root / "agents/reader/agent"
    write_agent_store(
        reader / "openclaw-agent.sqlite",
        {},
        cached=dict.fromkeys(BOTH_PROVIDERS, SHARED_SETUP_VALUE),
    )
    # Reader's removed profile held the shared setup token, which the shared store still holds.
    write_agent_store(
        reader / f"openclaw-agent.sqlite.{MIGRATION}",
        {"claude-cli:default": api_key("claude-cli", SHARED_SETUP_VALUE)},
    )
    career = root / "agents/career/agent"
    write_agent_store(career / "openclaw-agent.sqlite", {})
    write_agent_store(
        career / f"openclaw-agent.sqlite.{STARTUP}",
        {"anthropic:api-key": API_KEY_REF},
        cached=dict.fromkeys(BOTH_PROVIDERS, SECRETREF_PLACEHOLDER),
    )
    # career's seal is JSON, not SQLite.
    (career / "openclaw-agent.sqlite.seal").write_text('{"payload":"{}"}')
    write_shared_store(root / "state/openclaw.sqlite", SHARED_PROFILES)
    write_shared_store(root / f"state/openclaw.sqlite.{STARTUP}", SHARED_PROFILES)
    return root


ACCEPTED_AUDIT = report([LEGACY_ROW, SHARED_SETUP_TOKEN])
CACHED = "cache.plugin-model-catalog-v1.anthropic.providers"


def rejected_lines(r: subprocess.CompletedProcess) -> list[str]:
    return [line for line in r.stdout.splitlines() if line.endswith("NOT ACCEPTED")]


def test_what_held_the_token_after_the_2026_12_21_removal_fails_one_line_each(tmp_path):
    state = state_after_the_removal(tmp_path / "config")
    r = run(ACCEPTED_AUDIT, "--state-dir", str(state))
    assert r.returncode == 1, r.stdout + r.stderr
    expected = []
    for agent in ("finance", "kit"):
        copy = f"- [BACKUP_RESIDUE] agents/{agent}/agent/openclaw-agent.sqlite"
        expected += [
            f"{copy}.{MIGRATION}:{CACHED}.anthropic.apiKey NOT ACCEPTED",
            f"{copy}.{MIGRATION}:{CACHED}.claude-cli.apiKey NOT ACCEPTED",
            f"{copy}.{MIGRATION}:profiles.anthropic:default.key NOT ACCEPTED",
            f"{copy}.{MIGRATION}:profiles.claude-cli:default.key NOT ACCEPTED",
            f"{copy}.{OCT_7}:{CACHED}.anthropic.apiKey NOT ACCEPTED",
            f"{copy}.{STARTUP}:profiles.anthropic:default.key NOT ACCEPTED",
        ]
    expected += [
        "- [FREED_RESIDUE] agents/finance/agent/openclaw-agent.sqlite:unused space.page 2.key NOT ACCEPTED",
        "- [FREED_RESIDUE] agents/kit/agent/openclaw-agent.sqlite:unused space.page 2.key NOT ACCEPTED",
    ]
    assert rejected_lines(r) == expected
    assert "secrets audit: 2 finding(s), 0 not accepted" in r.stdout
    assert (
        "auth stores: 5 live and 11 copies read, 14 credential(s) no live store holds"
        in r.stdout
    )
    assert (
        "- agents/career/agent/openclaw-agent.sqlite.seal: no SQLite database, not read"
        in r.stdout
    )


def test_the_purge_takes_deleting_the_copies_and_compacting_the_stores(tmp_path):
    state = state_after_the_removal(tmp_path / "config")
    for agent in ("finance", "kit"):
        for copy in (state / f"agents/{agent}/agent").glob(
            "openclaw-agent.sqlite.*.bak"
        ):
            copy.unlink()
    r = run(ACCEPTED_AUDIT, "--state-dir", str(state))
    assert r.returncode == 1, r.stdout + r.stderr
    assert rejected_lines(r) == [
        "- [FREED_RESIDUE] agents/finance/agent/openclaw-agent.sqlite:unused space.page 2.key NOT ACCEPTED",
        "- [FREED_RESIDUE] agents/kit/agent/openclaw-agent.sqlite:unused space.page 2.key NOT ACCEPTED",
    ]
    for agent in ("finance", "kit"):
        db = sqlite3.connect(state / f"agents/{agent}/agent/openclaw-agent.sqlite")
        db.execute("vacuum")
        db.close()
    r = run(ACCEPTED_AUDIT, "--state-dir", str(state))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "auth stores: 5 live and 5 copies read, 0 credential(s)" in r.stdout


def test_a_shared_store_copy_holding_the_live_setup_token_passes(tmp_path):
    # The setup token is still in the live shared store (the Gate accepts it),
    # so its copies hold nothing removed. Codex's OAuth values rotate on refresh
    # and are not judged, so an older pair in a copy is no finding either.
    state = tmp_path / "config"
    write_shared_store(state / "state/openclaw.sqlite", SHARED_PROFILES)
    older = json.loads(json.dumps(SHARED_PROFILES))
    older[f"openai:{ADDRESS}"].update(
        access="older-access-0001", refresh="older-refresh-0001"
    )
    write_shared_store(state / f"state/openclaw.sqlite.{STARTUP}", older)
    r = run(ACCEPTED_AUDIT, "--state-dir", str(state))
    assert r.returncode == 0, r.stdout
    assert "auth stores: 1 live and 1 copies read, 0 credential(s)" in r.stdout


def test_a_setup_token_moved_off_the_shared_store_leaves_its_copies_failing(tmp_path):
    # Issue 815 will turn the shared setup token into a SecretRef; the copies
    # made before keep the plaintext value until they are purged.
    state = tmp_path / "config"
    moved = {
        **SHARED_PROFILES,
        "anthropic:setup-token": {
            "type": "token",
            "provider": "anthropic",
            "tokenRef": {
                "source": "exec",
                "provider": "sops",
                "id": "claude-oauth-token",
            },
        },
    }
    write_shared_store(state / "state/openclaw.sqlite", moved)
    write_shared_store(state / f"state/openclaw.sqlite.{STARTUP}", SHARED_PROFILES)
    r = run(report([LEGACY_ROW]), "--state-dir", str(state))
    assert r.returncode == 1
    assert (
        f"- [BACKUP_RESIDUE] state/openclaw.sqlite.{STARTUP}:profiles.anthropic:setup-token.token NOT ACCEPTED"
        in r.stdout
    )


# A paired device as a cron job's JSON carries it (`"device":{"deviceId":..,"key":..}`):
# not an auth credential, and kept by the live cron job itself.
DEVICE = {"deviceId": "4f1c" * 16, "key": "9e2b" * 16}


def shared_store_with_a_dropped_table(root: Path, rows: list[str]) -> Path:
    """The shared store after a migration dropped a table that held `rows`.

    Its pages go on the free list as they were (the shared store has no auto_vacuum).
    """
    path = write_shared_store(root / "state/openclaw.sqlite", SHARED_PROFILES)
    db = sqlite3.connect(path)
    db.execute("pragma secure_delete=off")
    db.execute("create table legacy_state (value_json text not null)")
    db.executemany("insert into legacy_state values (?)", [(row,) for row in rows])
    db.commit()
    db.execute("drop table legacy_state")
    db.commit()
    db.close()
    return root


def test_a_removed_token_on_a_free_page_fails(tmp_path):
    removed = store_json({"anthropic:default": api_key("anthropic", FINANCE_KIT_TOKEN)})
    state = shared_store_with_a_dropped_table(tmp_path / "config", [removed])
    r = run(ACCEPTED_AUDIT, "--state-dir", str(state))
    assert r.returncode == 1, r.stdout + r.stderr
    # Page 4 is the dropped table's: 2 and 3 hold config_machine_state and its key index.
    assert rejected_lines(r) == [
        "- [FREED_RESIDUE] state/openclaw.sqlite:unused space.page 4.key NOT ACCEPTED"
    ]


def test_a_device_key_on_a_free_page_is_no_finding(tmp_path):
    # The live shared store's free pages hold older cron jobs with a paired
    # device's key; reading every "key" there would fail each deploy.
    job = json.dumps({"id": "ledger-pulse", "device": DEVICE}, separators=(",", ":"))
    state = shared_store_with_a_dropped_table(tmp_path / "config", [job])
    r = run(ACCEPTED_AUDIT, "--state-dir", str(state))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "auth stores: 1 live and 0 copies read, 0 credential(s)" in r.stdout


def test_a_hand_made_copy_with_its_own_wal_is_read_with_it(tmp_path):
    # The hand-made copies of 2026-10-31 were taken with their -wal beside them;
    # a key written after the last checkpoint is only in that -wal.
    folder = tmp_path / "config/agents/kit/agent"
    write_agent_store(folder / "openclaw-agent.sqlite", {})
    source = tmp_path / "in-use.sqlite"
    db = sqlite3.connect(source)
    db.execute("pragma journal_mode=wal")
    db.execute("pragma wal_autocheckpoint=0")
    db.execute(AGENT_STORE_TABLE)
    db.execute(
        "insert into auth_profile_store values ('primary', ?, 1797871000000)",
        (store_json({"anthropic:default": api_key("anthropic", FINANCE_KIT_TOKEN)}),),
    )
    db.commit()
    copy = folder / "openclaw-agent.sqlite.bak-2026-10-31-cost-fixes"
    for suffix in ("", "-wal", "-shm"):
        shutil.copyfile(f"{source}{suffix}", f"{copy}{suffix}")
    db.close()
    r = run(ACCEPTED_AUDIT, "--state-dir", str(tmp_path / "config"))
    assert r.returncode == 1, r.stdout + r.stderr
    assert (
        "- [BACKUP_RESIDUE] agents/kit/agent/openclaw-agent.sqlite.bak-2026-10-31-cost-fixes:profiles.anthropic:default.key NOT ACCEPTED"
        in r.stdout
    )


def test_a_state_dir_that_cannot_be_read_is_never_a_pass(tmp_path):
    r = run(ACCEPTED_AUDIT, "--state-dir", str(tmp_path / "no-config"))
    assert r.returncode == 2
    assert "auth stores: not judged" in r.stdout


def test_a_credential_in_a_form_the_unused_space_scan_misses_stops_the_gate(tmp_path):
    # The unused-space scan matches OpenClaw's own JSON form; if OpenClaw wrote
    # profiles another way, removed tokens would sit there unseen.
    state = tmp_path / "config"
    path = state / "agents/kit/agent/openclaw-agent.sqlite"
    path.parent.mkdir(parents=True)
    db = sqlite3.connect(path)
    db.execute(AGENT_STORE_TABLE)
    reordered = {"provider": "anthropic", "type": "api_key", "key": FINANCE_KIT_TOKEN}
    db.execute(
        "insert into auth_profile_store values ('primary', ?, 1797871000000)",
        (store_json({"anthropic:default": reordered}),),
    )
    db.commit()
    db.close()
    r = run(ACCEPTED_AUDIT, "--state-dir", str(state))
    assert r.returncode == 2, r.stdout + r.stderr
    assert "auth stores: not judged" in r.stdout
    assert "STORED_VALUE does not match" in r.stdout


def test_an_account_address_in_a_copy_is_never_printed(tmp_path):
    state = tmp_path / "config"
    write_agent_store(state / "agents/kit/agent/openclaw-agent.sqlite", {})
    write_agent_store(
        state / f"agents/kit/agent/openclaw-agent.sqlite.{STARTUP}",
        {
            f"openai:{ADDRESS}": {
                "type": "token",
                "provider": "openai",
                "token": "invented-0openai-0001",
            }
        },
    )
    r = run(ACCEPTED_AUDIT, "--state-dir", str(state))
    assert r.returncode == 1
    assert ADDRESS not in r.stdout + r.stderr
    # The mask takes the field suffix with the address, as for the audit's lines.
    assert (
        f"- [BACKUP_RESIDUE] agents/kit/agent/openclaw-agent.sqlite.{STARTUP}:profiles.openai:<account> NOT ACCEPTED"
        in r.stdout
    )
