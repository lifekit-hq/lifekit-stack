"""The configure phase's gateway secrets steps in scripts/deploy-openclaw.sh.

`secrets reload` and `secrets audit` run in the running gateway after every
OpenClaw deploy. These tests use test_deploy_openclaw.py's docker stub and
`env` fixture: `$RELOAD_ERR` makes the stubbed reload fail, and
`$AUDIT_REPORT` / `$AUDIT_EXIT` give the stubbed audit its --json report and
exit code.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import test_deploy_openclaw as deploy
import test_openclaw_secrets_audit as verdict

# pytest finds a fixture by module attribute; importing it by name trips ruff F811.
env = deploy.env
run_phases = deploy.run_phases


def configure_failures(env, reload_err):
    r = run_phases(env, ["configure"], {"RELOAD_ERR": reload_err})
    failures = [
        line
        for line in r.stderr.splitlines()
        if "openclaw secrets reload failed" in line
    ]
    return r, failures


def test_secrets_reload_waits_120s_for_a_slow_gateway_and_passes(env):
    # A reload after a hot config reload can take >30s, the CLI default.
    r, failures = configure_failures(env, "")
    assert r.returncode == 0, r.stdout + r.stderr
    assert failures == []
    calls = Path(env["DOCKER_CALL_LOG"]).read_text()
    assert "openclaw secrets reload --timeout 120000" in calls


@pytest.mark.parametrize(
    "err",
    [
        "gateway timeout after 120000ms",  # still a timeout past the 120s: real
        "Gateway not reachable at ws://127.0.0.1:18789 (ECONNREFUSED)",
    ],
)
def test_secrets_reload_failure_still_fails_the_deploy(env, err):
    r, failures = configure_failures(env, err)
    assert len(failures) == 1, r.stdout + r.stderr


# The live audit's findings of 2026-12-21 (OpenClaw 2026.12.14), one of the
# agent-store copies and the two the secrets runbook's "Gate" section accepts.
AUDIT_SHARED_SETUP_TOKEN = {
    "code": "PLAINTEXT_FOUND",
    "severity": "warn",
    "file": "/home/node/.openclaw/state/openclaw.sqlite",
    "jsonPath": "profiles.anthropic:setup-token.token",
    "message": "Auth profile token is stored as plaintext.",
    "provider": "anthropic",
    "profileId": "anthropic:setup-token",
}
AUDIT_LEGACY_ROW = {
    "code": "LEGACY_RESIDUE",
    "severity": "info",
    "file": "/home/node/.openclaw/state/openclaw.sqlite",
    "jsonPath": "profiles.openai:jane.doe@mail.example.com",
    "message": "OAuth credentials are present (out of scope for static SecretRef migration).",
    "provider": "openai",
    "profileId": "openai:jane.doe@mail.example.com",
}
AUDIT_AGENT_COPY = {
    "code": "PLAINTEXT_FOUND",
    "severity": "warn",
    "file": "/home/node/.openclaw/agents/kit/agent/openclaw-agent.sqlite",
    "jsonPath": "profiles.claude-cli:default.key",
    "message": "Auth profile API key is stored as plaintext.",
    "provider": "claude-cli",
    "profileId": "claude-cli:default",
}
AUDIT_FAILURE = (
    "openclaw secrets audit: an audit error or a finding docs/secrets-runbook.md"
)


def audit_configure(env, tmp_path, findings, status="findings", audit_exit="0"):
    # The gate also reads the auth stores' copies under the state dir.
    Path(env["OPENCLAW_CONFIG_DIR"]).mkdir(exist_ok=True)
    report = tmp_path / "audit.json"
    report.write_text(
        json.dumps(
            {"version": 1, "status": status, "summary": {}, "findings": findings}
        )
    )
    return run_phases(
        env, ["configure"], {"AUDIT_REPORT": str(report), "AUDIT_EXIT": audit_exit}
    )


def test_a_plaintext_agent_profile_in_the_audit_fails_the_deploy(env, tmp_path):
    # Intent: a plaintext Anthropic profile in an agent store must not come back
    # unseen (anthropic:default, removed 2026-09-30, was back by 2026-10-22).
    r = audit_configure(
        env, tmp_path, [AUDIT_SHARED_SETUP_TOKEN, AUDIT_LEGACY_ROW, AUDIT_AGENT_COPY]
    )
    assert AUDIT_FAILURE in r.stderr
    assert (
        "- [PLAINTEXT_FOUND] agents/kit/agent/openclaw-agent.sqlite:profiles.claude-cli:default.key NOT ACCEPTED"
        in r.stdout
    )


def test_the_findings_the_gate_section_names_pass_the_deploy(env, tmp_path):
    r = audit_configure(env, tmp_path, [AUDIT_SHARED_SETUP_TOKEN, AUDIT_LEGACY_ROW])
    assert AUDIT_FAILURE not in r.stderr
    assert "secrets audit: 2 finding(s), 0 not accepted" in r.stdout


def test_an_unresolved_ref_fails_the_deploy(env, tmp_path):
    # What the audit printed, with exit 2, in a 2026-12-21 rehearsal with the
    # key gone and its profile left.
    unresolved = {
        **AUDIT_AGENT_COPY,
        "severity": "error",
        "code": "REF_UNRESOLVED",
        "jsonPath": "profiles.anthropic:api-key.key",
        "message": "Failed to resolve exec:sops:anthropic-api-key (NOT_FOUND)",
        "provider": "anthropic",
        "profileId": "anthropic:api-key",
    }
    r = audit_configure(
        env, tmp_path, [unresolved], status="unresolved", audit_exit="2"
    )
    assert AUDIT_FAILURE in r.stderr


def test_a_store_copy_holding_a_removed_token_fails_the_deploy(env, tmp_path):
    # Intent: the Claude token removed on 2026-12-21 stayed in the stores'
    # migration copies, which the audit never reads (docs/secrets-runbook.md "Purge").
    verdict.state_after_the_removal(Path(env["OPENCLAW_CONFIG_DIR"]))
    r = audit_configure(env, tmp_path, [AUDIT_SHARED_SETUP_TOKEN, AUDIT_LEGACY_ROW])
    assert AUDIT_FAILURE in r.stderr
    assert "secrets audit: 2 finding(s), 0 not accepted" in r.stdout
    assert (
        f"- [BACKUP_RESIDUE] agents/finance/agent/openclaw-agent.sqlite.{verdict.MIGRATION}"
        ":profiles.anthropic:default.key NOT ACCEPTED" in r.stdout
    )
