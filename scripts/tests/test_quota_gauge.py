"""The quota and quota-share sections of scripts/host-gauge/lifekit-gauges.sh against a
fake quota-axi, a fake gateway (docker) and a fake quota_share. The quota is read on
the gateway's setup token, with one inference read and no admin login (issue SCR-225)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
COLLECTOR = REPO / "scripts/host-gauge/lifekit-gauges.sh"

WINDOW = {
    "id": "seven_day",
    "resetsAt": "2026-10-05T06:00:00.048397+00:00",
    "percentRemaining": 33,
    "pace": {"status": "ahead", "reservePercentPoints": -8.6, "burnMultiple": 1.14},
}


def payload(runway=None):
    effective = {"scope": "all_models", "status": "known"}
    if runway is not None:
        effective["runway"] = runway
    return {
        "providers": [
            {
                "provider": "claude",
                "windows": [WINDOW],
                "quotaSemantics": {"effectiveAvailability": [effective]},
            }
        ]
    }


@pytest.fixture
def env(tmp_path):
    bindir, out = tmp_path / "bin", tmp_path / "out"
    bindir.mkdir()
    out.mkdir()
    (tmp_path / "quota.json").write_text(json.dumps(payload()))
    e = {
        **os.environ,
        "HOME": str(tmp_path),
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "FAKE_DIR": str(tmp_path),
        "DOCKER": str(bindir / "docker"),
    }
    fake(bindir, "docker", FAKE_DOCKER)
    # Records the token, the config folder and the arguments quota-axi was given.
    fake(
        bindir,
        "quota-axi",
        'printf \'%s\\n\' "$CLAUDE_CODE_OAUTH_TOKEN" "$CLAUDE_CONFIG_DIR" "$@" '
        '> "$FAKE_DIR/quota-call.txt"\n'
        'cat "$FAKE_DIR/quota.json"\n',
    )
    return e, bindir, out


def fake(bindir, name, body):
    bindir.mkdir(parents=True, exist_ok=True)
    path = bindir / name
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(0o755)
    return path


def prom(path):
    return [ln for ln in path.read_text().splitlines() if ln]


# The gateway answers the one lookup the quota read makes: the SOPS resolver for
# claude-oauth-token. TOKEN_FAIL makes the resolver fail.
FAKE_DOCKER = """#!/usr/bin/env bash
case "$1" in
  ps) echo 09e4c10841ca ;;
  exec)
    cat > /dev/null
    [[ -z "${TOKEN_FAIL:-}" ]] || exit 1
    echo '{"values":{"claude-oauth-token":"fake-setup-token"}}'
    ;;
esac
"""


def run_gauge(env, bindir, out, data, **extra):
    (Path(env["FAKE_DIR"]) / "quota.json").write_text(json.dumps(data))
    return subprocess.run(
        ["bash", str(COLLECTOR), "--only", "quota", str(out)],
        env={**env, **extra},
        capture_output=True,
        text=True,
    )


def test_quota_is_read_on_the_setup_token_with_one_inference_and_no_admin_login(env):
    e, bindir, out = env
    assert run_gauge(e, bindir, out, payload()).returncode == 0
    token, config_dir, *args = (
        (Path(e["FAKE_DIR"]) / "quota-call.txt").read_text().splitlines()
    )
    assert token == "fake-setup-token"
    assert config_dir != str(Path(e["HOME"]) / ".claude")
    assert "--allow-claude-inference" in args
    assert "--no-credential-refresh" in args
    assert "fake-setup-token" not in args


def test_an_unresolved_setup_token_keeps_the_previous_file_and_reads_nothing(env):
    e, bindir, out = env
    (out / "claude_quota.prom").write_text("old 1\n")
    result = run_gauge(e, bindir, out, payload(), TOKEN_FAIL="1")
    assert result.returncode == 1
    assert "setup token did not resolve" in result.stderr
    assert (out / "claude_quota.prom").read_text() == "old 1\n"
    assert not (Path(e["FAKE_DIR"]) / "quota-call.txt").exists()


# systemd's PATH for a system service (`systemctl show-environment` on the host), the
# one lifekit-gauges.service runs with: no ~/.local/bin, no nvm.
SYSTEMD_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin"


def test_quota_axi_finds_claude_code_under_the_units_path(env):
    # Bug: quota-axi's inference read starts Claude Code, found only on PATH. Under
    # the unit's PATH it found none, so every hourly read failed on the host while a
    # by-hand run from a shell worked. The host's layout: quota-axi under nvm, and
    # `claude` from Claude Code's native installer in ~/.local/bin.
    e, bindir, out = env
    home = Path(e["HOME"])
    fake(
        home / ".nvm/versions/node/v22.23.2/bin",
        "quota-axi",
        'command -v claude > "$FAKE_DIR/claude-found.txt"\ncat "$FAKE_DIR/quota.json"\n',
    )
    claude = fake(home / ".local/bin", "claude", "exit 0\n")
    # The script reads the resolver's reply with jq, which the host has in
    # /usr/bin. Where jq lives elsewhere, a directory holding only jq after the
    # unit's PATH lets the read go on without adding anything else to PATH.
    jq = shutil.which("jq")
    assert jq, "the quota section needs jq"
    tools = Path(e["FAKE_DIR"]) / "jq-only"
    tools.mkdir()
    (tools / "jq").symlink_to(jq)
    result = run_gauge(e, bindir, out, payload(), PATH=f"{SYSTEMD_PATH}:{tools}")
    assert result.returncode == 0, result.stderr
    found = (Path(e["FAKE_DIR"]) / "claude-found.txt").read_text().strip()
    assert found == str(claude)


# quota-axi's --json reading of an expired admin login, as the host's unit got it
# (2026-12-23): exit 1, the reason only in the provider's state, stderr empty.
EXPIRED_READING = {
    "generatedAt": "2026-12-23T22:03:10.223Z",
    "schemaVersion": 5,
    "providers": [
        {
            "provider": "claude",
            "windows": [],
            "state": {
                "status": "unavailable",
                "stale": False,
                "error": "Claude credential expired",
                "authStatus": "expired_refreshable",
            },
            "quotaSemantics": {"status": "unknown", "effectiveAvailability": []},
            "accountKeys": ["default"],
        }
    ],
}


def test_a_failed_read_names_quota_axis_reason_in_the_journal(env):
    # Bug: the journal said only that the section failed, so a two-day outage
    # carried no cause; quota-axi gives its reason on stdout, not stderr.
    e, bindir, out = env
    fake(bindir, "quota-axi", 'cat "$FAKE_DIR/quota.json"\nexit 1\n')
    result = run_gauge(e, bindir, out, EXPIRED_READING)
    assert result.returncode == 1
    assert (
        "quota-axi exited 1: Claude credential expired (auth expired_refreshable)"
        in result.stderr
    )


def test_runway_metrics_exported(env):
    e, bindir, out = env
    runway = {
        "status": "projected_exhaustion",
        "usableRunwaySeconds": 4262,
        "projectedExhaustedAt": "2026-10-02T09:17:18.690Z",
        "limitingWindowId": "five_hour",
    }
    assert run_gauge(e, bindir, out, payload(runway)).returncode == 0
    lines = prom(out / "claude_quota.prom")
    assert "claude_quota_runway_seconds 4262" in lines
    assert "claude_quota_projected_exhausted_at_seconds 1790932638" in lines
    assert 'claude_quota_runway_status{status="projected_exhaustion"} 1' in lines
    assert 'claude_quota_limiting_window{window="five_hour"} 1' in lines
    assert 'claude_quota_percent_remaining{window="seven_day"} 33' in lines


def test_runway_lines_absent_without_projection(env):
    e, bindir, out = env
    runway = {"status": "no_projection"}
    assert run_gauge(e, bindir, out, payload(runway)).returncode == 0
    lines = prom(out / "claude_quota.prom")
    assert 'claude_quota_runway_status{status="no_projection"} 1' in lines
    assert not [ln for ln in lines if ln.startswith("claude_quota_runway_seconds")]
    assert not [ln for ln in lines if "limiting_window" in ln]


def test_runway_lines_absent_when_quota_axi_has_no_runway(env):
    e, bindir, out = env
    assert run_gauge(e, bindir, out, payload()).returncode == 0
    assert not [ln for ln in prom(out / "claude_quota.prom") if "runway" in ln]


def test_null_resets_at_skips_only_that_series(env):
    e, bindir, out = env
    data = payload()
    data["providers"][0]["windows"].append(
        {"id": "five_hour", "resetsAt": None, "percentRemaining": 100}
    )
    assert run_gauge(e, bindir, out, data).returncode == 0
    lines = prom(out / "claude_quota.prom")
    assert 'claude_quota_percent_remaining{window="five_hour"} 100' in lines
    assert 'claude_quota_resets_at_seconds{window="seven_day"} 1791180000' in lines
    assert not [ln for ln in lines if 'resets_at_seconds{window="five_hour"' in ln]


REPORT = {
    "consumers": [
        {"name": "crew", "imputedUsedPct": 12.5},
        {"name": "captain", "imputedUsedPct": None, "residual": True},
        {"name": "devclaw", "imputedUsedPct": 0},
    ]
}


def run_share(env, bindir, out, exit_code):
    stub = Path(env["FAKE_DIR"]) / "quota_share.py"
    stub.write_text(
        f"import json, sys\nprint(json.dumps({REPORT!r}))\nsys.exit({exit_code})\n"
    )
    return subprocess.run(
        ["bash", str(COLLECTOR), "--only", "quota-share", str(out)],
        env={**env, "QUOTA_SHARE": str(stub)},
        capture_output=True,
        text=True,
    )


def test_share_metric_skips_residual_consumer(env):
    e, bindir, out = env
    assert run_share(e, bindir, out, 0).returncode == 0
    assert prom(out / "claude_quota_share.prom") == [
        'claude_quota_share_percent{consumer="crew"} 12.5',
        'claude_quota_share_percent{consumer="devclaw"} 0',
    ]


def test_share_over_budget_exit_still_writes(env):
    e, bindir, out = env
    assert run_share(e, bindir, out, 1).returncode == 0
    assert (out / "claude_quota_share.prom").exists()


def test_share_unreadable_quota_keeps_previous_file(env):
    e, bindir, out = env
    (out / "claude_quota_share.prom").write_text("old 1\n")
    result = run_share(e, bindir, out, 2)
    assert result.returncode == 1
    assert "section failed: quota-share (exit 2)" in result.stderr
    assert (out / "claude_quota_share.prom").read_text() == "old 1\n"
    assert not [p for p in out.iterdir() if p.name.startswith(".")]


def test_share_crash_with_exit_one_keeps_previous_file(env):
    e, bindir, out = env
    (out / "claude_quota_share.prom").write_text("old 1\n")
    stub = Path(e["FAKE_DIR"]) / "quota_share.py"
    stub.write_text("import sys\nsys.exit(1)\n")
    result = subprocess.run(
        ["bash", str(COLLECTOR), "--only", "quota-share", str(out)],
        env={**e, "QUOTA_SHARE": str(stub)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert (out / "claude_quota_share.prom").read_text() == "old 1\n"
    assert not [p for p in out.iterdir() if p.name.startswith(".")]


def test_share_report_with_warnings_keeps_previous_file(env):
    e, bindir, out = env
    (out / "claude_quota_share.prom").write_text("old 1\n")
    stub = Path(e["FAKE_DIR"]) / "quota_share.py"
    report = {**REPORT, "warnings": ["gateway session logs unreadable"], "notes": []}
    stub.write_text(f"import json\nprint(json.dumps({report!r}))\n")
    result = subprocess.run(
        ["bash", str(COLLECTOR), "--only", "quota-share", str(out)],
        env={**e, "QUOTA_SHARE": str(stub)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "gateway session logs unreadable" in result.stderr
    assert (out / "claude_quota_share.prom").read_text() == "old 1\n"
    assert not [p for p in out.iterdir() if p.name.startswith(".")]


def test_share_report_with_only_notes_still_writes(env):
    e, bindir, out = env
    stub = Path(e["FAKE_DIR"]) / "quota_share.py"
    report = {**REPORT, "warnings": [], "notes": ["12 weighted units did not match"]}
    stub.write_text(f"import json\nprint(json.dumps({report!r}))\n")
    result = subprocess.run(
        ["bash", str(COLLECTOR), "--only", "quota-share", str(out)],
        env={**e, "QUOTA_SHARE": str(stub)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert (out / "claude_quota_share.prom").exists()
