"""The OpenClaw audit gauge: scripts/openclaw-audit-gauge.py.

Intent: on 2026-12-21 `openclaw security audit --deep` showed 4 critical findings
and nothing noticed (the audit exits 0 whatever it finds), and a plaintext secret
that is not on docs/secrets-runbook.md's "Gate" list must not come back unseen.
The reports below have the shape of the live gateway's of 2026-12-22 (OpenClaw
2026.12.14); the OpenAI account address is an invented one.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
GAUGE = REPO / "scripts/openclaw-audit-gauge.py"
STATE = "/home/node/.openclaw/state/openclaw.sqlite"

TRUSTED_PROXY = {
    "checkId": "gateway.trusted_proxy_auth",
    "severity": "critical",
    "title": "Trusted-proxy auth mode enabled",
}
INTAKE_DOOR = {
    "checkId": "plugins.code_safety",
    "severity": "critical",
    "title": 'Plugin "intake-door" contains dangerous code patterns',
}
WARN = {"checkId": "tools.exec.agent_skill_mcp_boundary_drift", "severity": "warn"}

SETUP_TOKEN = {
    "code": "PLAINTEXT_FOUND",
    "file": STATE,
    "jsonPath": "profiles.anthropic:setup-token.token",
}
OPENAI_ROW = {
    "code": "LEGACY_RESIDUE",
    "file": STATE,
    "jsonPath": "profiles.openai:jane.doe+ops@mail.example.com",
    "provider": "openai",
}
NEW_KEY = {
    "code": "PLAINTEXT_FOUND",
    "file": "/home/node/.openclaw/agents/finance/agent/openclaw-agent.sqlite",
    "jsonPath": "profiles.anthropic:default.key",
}


def run(tmp_path, security, secrets, prefix=""):
    (tmp_path / "security.json").write_text(prefix + json.dumps(security))
    (tmp_path / "secrets.json").write_text(json.dumps(secrets))
    return subprocess.run(
        [
            sys.executable,
            "-I",
            str(GAUGE),
            str(tmp_path / "security.json"),
            str(tmp_path / "secrets.json"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def values(proc):
    return {
        ln.split()[0]: int(ln.split()[-1])
        for ln in proc.stdout.splitlines()
        if ln and not ln.startswith("#") and "{" not in ln
    }


def report(findings, suppressed=()):
    return {"summary": {}, "findings": findings, "suppressedFindings": list(suppressed)}


def test_a_clean_audit_with_accepted_findings_reports_zero_unaccepted(tmp_path):
    proc = run(
        tmp_path,
        report([WARN], suppressed=[TRUSTED_PROXY, INTAKE_DOOR]),
        {"findings": [SETUP_TOKEN, OPENAI_ROW]},
    )
    assert proc.returncode == 0, proc.stderr
    got = values(proc)
    assert got["lifekit_openclaw_audit_critical_count"] == 0
    assert got["lifekit_openclaw_audit_suppressed_critical_count"] == 2
    assert got["lifekit_openclaw_audit_secrets_unaccepted_count"] == 0
    # The findings SCR-272 and LIS-4 own stay visible as a count until they clear.
    assert got["lifekit_openclaw_audit_secrets_accepted_count"] == 2


def test_an_added_critical_finding_is_counted_and_named(tmp_path):
    proc = run(
        tmp_path,
        report([TRUSTED_PROXY, WARN], suppressed=[INTAKE_DOOR]),
        {"findings": []},
    )
    assert values(proc)["lifekit_openclaw_audit_critical_count"] == 1
    assert (
        'lifekit_openclaw_audit_critical{check_id="gateway.trusted_proxy_auth",'
        'title="Trusted-proxy auth mode enabled"} 1'
    ) in proc.stdout


def test_a_new_plaintext_key_is_not_accepted_and_its_path_is_logged(tmp_path):
    proc = run(tmp_path, report([]), {"findings": [SETUP_TOKEN, NEW_KEY]})
    got = values(proc)
    assert got["lifekit_openclaw_audit_secrets_unaccepted_count"] == 1
    assert got["lifekit_openclaw_audit_secrets_accepted_count"] == 1
    assert (
        "agents/finance/agent/openclaw-agent.sqlite:profiles.anthropic:default.key"
        in proc.stderr
    )


def test_an_account_address_never_reaches_the_output(tmp_path):
    openai_unaccepted = {**OPENAI_ROW, "provider": "other"}
    proc = run(tmp_path, report([]), {"findings": [openai_unaccepted]})
    assert "jane.doe" not in proc.stdout + proc.stderr


def test_cli_log_lines_before_the_json_are_skipped(tmp_path):
    proc = run(
        tmp_path,
        report([INTAKE_DOOR]),
        {"findings": []},
        prefix='{"level":"warn","message":"x"}\n',
    )
    assert values(proc)["lifekit_openclaw_audit_critical_count"] == 1


def test_an_unreadable_report_exits_2_and_writes_no_series(tmp_path):
    (tmp_path / "security.json").write_text("not json")
    (tmp_path / "secrets.json").write_text(json.dumps({"findings": []}))
    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            str(GAUGE),
            str(tmp_path / "security.json"),
            str(tmp_path / "secrets.json"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2 and proc.stdout == ""
