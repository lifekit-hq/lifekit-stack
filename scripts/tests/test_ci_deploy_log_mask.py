"""The deploy workflows mask personal identifiers before their logs go public.

This repository is public, so the Deploy to VPS job log is readable by anyone.
Main deploys printed the OpenAI OAuth auth profile id, `openai:<account
email>`, twice (the secrets audit's LEGACY_RESIDUE line and doctor's expired
profile line), and doctor's memory-provenance line printed a Telegram direct
chat's user id. These tests run the real `run:` script of the Deploy step from
ci.yml with a stand-in scripts/deploy.sh that prints those lines as the box
printed them, an invented address and id in place of the real ones.
"""

from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

yaml = pytest.importorskip("yaml")

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github/workflows"
# The platform's deploy and OpenClaw's, whose log is where these lines come from.
DEPLOYS = [("deploy.yml", "deploy.sh"), ("deploy-openclaw.yml", "deploy-openclaw.sh")]


@pytest.fixture(params=DEPLOYS, ids=[w for w, _ in DEPLOYS])
def deploy(request):
    workflow, script = request.param
    doc = yaml.safe_load((WORKFLOWS / workflow).read_text())
    step = next(s for s in doc["jobs"]["deploy"]["steps"] if s.get("name") == "Deploy")
    return step["run"], script


CLONE = "/srv/lifekit-stack"

ADDRESS = "jane.doe+ops@mail.example.com"
CHAT_ID = "123456789"

# Lines as main deploy 49808328436 printed them, the address and id swapped.
AUDIT_LINE = (
    '{"time":"2026-12-16T14:02:57.984+00:00","level":"info","message":"- [LEGACY_RESIDUE] '
    f"/home/node/.openclaw/state/openclaw.sqlite:profiles.openai:{ADDRESS} OAuth credentials are present "
    '(out of scope for static SecretRef migration)."}'
)
DOCTOR_LINE = (
    '{"time":"2026-12-16T14:11:44.302+00:00","level":"info","message":"- Auth profile '
    f'openai:{ADDRESS} is expired [refresh_failed]. (stores: Shared)"}}'
)
PROVENANCE_LINE = (
    '{"time":"2026-12-16T14:11:44.317+00:00","level":"info","message":"- Agent \\"kit\\": MEMORY.md is '
    "excluded from automatic context: its memory provenance is untrusted. Last recorded tracked write: "
    f"2026-10-14T18:34:52.845Z, session agent:kit:telegram:direct:{CHAT_ID}. The record names only the "
    'latest tracked write, not necessarily the write that quarantined the file."}'
)


def run_step(tmp_path, deploy, *, stdout_lines=(), stderr_lines=(), code=0):
    """Run the Deploy step's script the way the runner does (`bash -e {0}`),
    with the VPS clone replaced by a directory holding the stand-in deploy script."""
    run, script_name = deploy
    clone = tmp_path / "clone"
    (clone / "scripts").mkdir(parents=True)
    (tmp_path / "out.txt").write_text("".join(f"{line}\n" for line in stdout_lines))
    (tmp_path / "err.txt").write_text("".join(f"{line}\n" for line in stderr_lines))
    (clone / "scripts" / script_name).write_text(
        f'cat "{tmp_path}/out.txt"\ncat "{tmp_path}/err.txt" >&2\nexit {code}\n'
    )
    assert run.count(CLONE) == 1, "the Deploy step no longer cds into the VPS clone"
    script = tmp_path / "step.sh"
    script.write_text(run.replace(CLONE, str(clone)))
    return subprocess.run(
        ["bash", "-e", str(script)], capture_output=True, text=True, timeout=30
    )


def test_profile_address_and_chat_id_are_masked_on_both_streams(tmp_path, deploy):
    result = run_step(
        tmp_path,
        deploy,
        stdout_lines=[AUDIT_LINE],
        stderr_lines=[DOCTOR_LINE, PROVENANCE_LINE],
    )

    log = result.stdout + result.stderr
    assert ADDRESS not in log
    assert CHAT_ID not in log
    assert (
        "/home/node/.openclaw/state/openclaw.sqlite:profiles.openai:<email> OAuth credentials"
        in log
    )
    assert (
        "- Auth profile openai:<email> is expired [refresh_failed]. (stores: Shared)"
        in log
    )
    assert "session agent:kit:telegram:direct:<id>. The record" in log


def test_a_probed_telegram_bot_handle_is_masked(tmp_path, deploy):
    line = "- Telegram kit: enabled, configured, running, connected, bot:@jane_ops_bot, token:config"
    result = run_step(tmp_path, deploy, stdout_lines=[line])

    assert "jane_ops_bot" not in result.stdout
    assert "bot:@<bot>, token:config" in result.stdout


def test_lines_without_an_address_pass_unchanged(tmp_path, deploy):
    lines = [
        "#6 [ 1/23] FROM ghcr.io/openclaw/openclaw:2026.12.2@sha256:"
        "f9b7242693175e4f78ebc2e2a8d531ab774b8e1ec8acdd0859c4c9b166ff90f4",
        "ledger persona: unchanged (finance-sentry@13ccaae, 8156 chars)",
        "- agent:kit:explicit:deploy-smoke-kit-20261216t133825z (32m ago)",
    ]
    result = run_step(tmp_path, deploy, stdout_lines=lines)

    assert result.stdout.splitlines() == lines


def test_a_failed_deploy_still_fails_the_step(tmp_path, deploy):
    result = run_step(tmp_path, deploy, stderr_lines=[DOCTOR_LINE], code=3)

    assert result.returncode == 3
    assert ADDRESS not in result.stdout + result.stderr
