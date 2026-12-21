"""The deploy's secrets audit verdict: scripts/openclaw-secrets-audit.py.

Intent: the secrets runbook's "Gate" section names exactly the audit findings
that remain, and a plaintext Anthropic profile in an agent store must not come
back unseen again (anthropic:default, removed 2026-09-30, was back by
2026-10-22). The reports below are the live gateway's `openclaw secrets audit
--allow-exec --json` of 2026-12-21 (OpenClaw 2026.12.14), with the OpenAI
account address replaced by an invented one.
"""

from __future__ import annotations

import json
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


def run(raw: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(VERDICT)],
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
