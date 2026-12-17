"""Issue 781: the gateway's Claude Code on the setup token, and its expiry gauge.

claude-token-wrapper.py runs against a fake SOPS resolver and a fake Claude
Code binary that reports only whether it got the token, never the value.
claude_auth_expiry.py runs against a fake `docker` that answers the two status
commands from canned JSON and the grant refresh probes with one word.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
WRAPPER = REPO / "compose/openclaw-gateway/claude-token-wrapper.py"
EXPORTER = REPO / "scripts/openclaw-auth/claude_auth_expiry.py"
TOKEN = "sk-ant-oat01-fake-test-value"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


wrapper = load("claude_token_wrapper", WRAPPER)
expiry = load("claude_auth_expiry", EXPORTER)


# ── the wrapper ───────────────────────────────────────────────────────────────


@pytest.fixture
def box(tmp_path):
    resolver = tmp_path / "resolver"
    real = tmp_path / "claude.exe"
    real.write_text(
        "#!/bin/sh\n"
        'if [ -z "${CLAUDE_CODE_OAUTH_TOKEN:-}" ]; then echo token=none;\n'
        f'elif [ "$CLAUDE_CODE_OAUTH_TOKEN" = "{TOKEN}" ]; then echo token=match;\n'
        "else echo token=other; fi\n"
        'echo "args=$*"\n'
    )
    real.chmod(0o755)

    def set_resolver(reply: str | None = None, code: int = 0):
        body = f"cat > {tmp_path}/request\n"
        if reply is not None:
            body += f"cat <<'JSON'\n{reply}\nJSON\n"
        resolver.write_text(f"#!/bin/sh\n{body}exit {code}\n")
        resolver.chmod(0o755)

    set_resolver(
        json.dumps({"protocolVersion": 1, "values": {"claude-oauth-token": TOKEN}})
    )

    def run(*args: str, **env: str) -> subprocess.CompletedProcess:
        base = {
            "PATH": os.environ["PATH"],
            "LIFEKIT_CLAUDE_REAL": str(real),
            "LIFEKIT_CLAUDE_RESOLVER": str(resolver),
        }
        return subprocess.run(
            [sys.executable, str(WRAPPER), *args],
            env=base | env,
            capture_output=True,
            text=True,
            check=False,
        )

    return type(
        "Box",
        (),
        {
            "run": staticmethod(run),
            "set_resolver": staticmethod(set_resolver),
            "dir": tmp_path,
        },
    )


def test_puts_the_setup_token_in_claude_codes_env_and_passes_argv(box):
    proc = box.run("auth", "status", "--json")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == ["token=match", "args=auth status --json"]
    assert proc.stderr == ""
    request = json.loads((box.dir / "request").read_text())
    assert request == {
        "protocolVersion": 1,
        "provider": "sops",
        "ids": ["claude-oauth-token"],
    }


@pytest.mark.parametrize(
    "env",
    [
        {"ANTHROPIC_API_KEY": "x"},
        {"CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR": "3"},
    ],
)
def test_leaves_a_chosen_credential_alone(box, env):
    # OpenClaw forwarding a profile.
    proc = box.run("-p", "hi", **env)
    assert proc.stdout.splitlines()[0] == "token=none"
    assert not (box.dir / "request").exists()


def test_an_explicit_token_wins(box):
    proc = box.run(CLAUDE_CODE_OAUTH_TOKEN="other-token")
    assert proc.stdout.splitlines()[0] == "token=other"
    assert not (box.dir / "request").exists()


@pytest.mark.parametrize(
    ("reply", "code", "reason"),
    [
        (None, 1, "resolver exited 1"),
        ("not json", 0, "not in the resolver reply"),
        (json.dumps({"values": {}}), 0, "not in the resolver reply"),
        (
            json.dumps({"values": {"claude-oauth-token": "  "}}),
            0,
            "not in the resolver reply",
        ),
    ],
)
def test_falls_back_to_the_stored_login_and_says_why(box, reply, code, reason):
    box.set_resolver(reply, code)
    proc = box.run("-p", "hi")
    assert proc.returncode == 0
    assert proc.stdout.splitlines()[0] == "token=none"
    assert reason in proc.stderr
    assert "using the stored Claude Code login" in proc.stderr


def test_a_missing_resolver_still_runs_claude(box):
    (box.dir / "resolver").unlink()
    proc = box.run("--version")
    assert proc.stdout.splitlines()[0] == "token=none"
    assert "resolver did not run" in proc.stderr


def test_the_token_value_is_never_printed(box):
    # The wrapper itself writes nothing but its fallback line; and no argv carries it.
    for reply, code in (
        (json.dumps({"values": {"claude-oauth-token": TOKEN}}), 0),
        (TOKEN, 1),
    ):
        box.set_resolver(reply, code)
        proc = box.run("-p", "hi")
        assert TOKEN not in proc.stderr
        assert TOKEN not in proc.stdout


def test_resolver_env_matches_the_gateway_sops_provider():
    patch = json.loads(
        (REPO / "compose/openclaw-gateway/platform.patch.json").read_text()
    )
    provider = patch["secrets"]["providers"]["sops"]
    assert wrapper.RESOLVER_ENV == provider["env"]
    assert wrapper.RESOLVER == provider["command"]


# ── the expiry gauge ──────────────────────────────────────────────────────────

LOGIN = {
    "loggedIn": True,
    "authMethod": "claude.ai",
    "loginExpiresAt": "2026-12-29T23:24:28.682Z",
}
ON_TOKEN = {"loggedIn": True, "authMethod": "oauth_token", "loginExpiresAt": None}
MODELS = {
    "auth": {
        "oauth": {
            "profiles": [
                {"profileId": "anthropic:api-key", "provider": "anthropic", "type": "api_key"},
                {"profileId": "anthropic:setup-token", "provider": "anthropic", "type": "token", "expiresAt": 1821105477021},
                {"profileId": "openai:someone", "provider": "openai", "type": "oauth", "expiresAt": 1},
            ]
        }
    }
}  # fmt: skip


def test_the_stored_login_is_exported_with_its_expiry():
    samples = expiry.claude_samples(LOGIN)
    assert (expiry.METHOD, {"method": "claude.ai"}, 1) in samples
    assert (
        expiry.EXPIRY,
        {"credential": "claude-code-login", "home": "openclaw", "slot": ""},
        pytest.approx(1798586668.682),
    ) in samples


def test_on_the_setup_token_there_is_no_login_expiry():
    samples = expiry.claude_samples(ON_TOKEN)
    assert (expiry.METHOD, {"method": "oauth_token"}, 1) in samples
    assert not [s for s in samples if s[0] == expiry.EXPIRY]


def test_only_anthropic_profiles_with_an_expiry_are_exported():
    samples = [s for s in expiry.profile_samples(MODELS) if s[0] == expiry.EXPIRY]
    assert samples == [
        (
            expiry.EXPIRY,
            {
                "credential": "openclaw-profile",
                "home": "openclaw",
                "slot": "anthropic:setup-token",
            },
            1821105477.021,
        )
    ]


def test_a_silent_source_is_reported_down():
    assert expiry.claude_samples(None) == [
        (expiry.SOURCE_UP, {"source": "claude-auth-status"}, 0)
    ]
    assert expiry.profile_samples(None) == [
        (expiry.SOURCE_UP, {"source": "openclaw-models-status"}, 0)
    ]


def test_render_keeps_full_precision():
    text = expiry.render_prom(expiry.profile_samples(MODELS))
    assert (
        'lifekit_credential_expiry_timestamp_seconds{credential="openclaw-profile",'
        'home="openclaw",slot="anthropic:setup-token"} 1821105477.021'
    ) in text
    assert "# TYPE lifekit_credential_expiry_timestamp_seconds gauge" in text


def test_names_shared_with_the_host_exporter_carry_its_help_text():
    # node-exporter refuses one metric name with two help texts across textfiles.
    host = load(
        "credential_expiry", REPO / "scripts/credential-expiry/credential_expiry.py"
    )
    for name in (host.EXPIRY, host.SOURCE_UP):
        assert expiry.HELP[name] == host.HELP[name]


def fake_docker(
    tmp_path: Path,
    status: str,
    models: str,
    status_code: int = 0,
    busy: int = 0,
    kit: str = "ok",
    fleet: str = "unset",
    drive: str = "ok",
) -> Path:
    """`docker` answering the two status commands and the grant probes; the first
    `busy` calls fail. A probe is answered only when the probe's own source arrives
    on stdin, in the container that holds that grant."""
    (tmp_path / "status.json").write_text(status)
    (tmp_path / "models.json").write_text(models)
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> {tmp_path}/calls\n'
        f'if [ "$(wc -l < {tmp_path}/calls)" -le {busy} ]; then echo "Error: gateway busy" >&2; exit 1; fi\n'
        'case "$*" in\n'
        f'  "exec gw claude auth status --json") cat {tmp_path}/status.json; exit {status_code} ;;\n'
        f'  "exec gw openclaw models status --json") cat {tmp_path}/models.json ;;\n'
        '  "ps"*"service=google-workspace-mcp-fleet "*) echo fleet-id ;;\n'
        '  "ps"*"service=google-workspace-mcp "*) echo kit-id ;;\n'
        f'  "exec -i kit-id python3 - workspace") grep -q grant_type && echo {kit} ;;\n'
        f'  "exec -i fleet-id python3 - workspace") grep -q grant_type && echo {fleet} ;;\n'
        f'  "exec -i gw python3 - rclone") grep -q grant_type && echo {drive} ;;\n'
        "  *) exit 9 ;;\n"
        "esac\n"
    )
    docker.chmod(0o755)
    return docker


@pytest.fixture
def no_retry_sleep(monkeypatch):
    monkeypatch.setattr(expiry, "RETRY_SLEEP_S", 0)


def run_pass(tmp_path: Path, docker: Path) -> tuple[int, str]:
    out = tmp_path / "textfile"
    out.mkdir()
    code = expiry.main(
        ["--textfile", str(out), "--container", "gw", "--docker", str(docker)]
    )
    return code, (out / expiry.PROM_NAME).read_text()


def calls(tmp_path: Path) -> list[str]:
    """The gateway status reads, without the grant probes and their lookups."""
    every = (tmp_path / "calls").read_text().splitlines()
    return [c for c in every if not c.startswith(("ps ", "exec -i "))]


# Intent: grants with no end date get a refresh test, and the fleet's Google
# grant joins once it is set up.
@pytest.mark.parametrize(
    ("verdicts", "code", "present", "absent"),
    [
        (
            {},
            0,
            [
                'lifekit_credential_refresh_ok{credential="google-grant",home="kit",slot=""} 1',
                'lifekit_credential_refresh_ok{credential="drive-uploader-grant",home="doc-door",slot=""} 1',
            ],
            ['home="fleet"'],
        ),
        (
            {"fleet": "ok"},
            0,
            [
                'lifekit_credential_refresh_ok{credential="google-grant",home="fleet",slot=""} 1'
            ],
            [],
        ),
        (
            {"kit": "refused"},
            0,
            [
                'lifekit_credential_refresh_ok{credential="google-grant",home="kit",slot=""} 0',
                'lifekit_credential_source_up{source="grant-refresh",home="kit"} 1',
            ],
            [],
        ),
        (
            {"drive": "unreachable"},
            1,
            ['lifekit_credential_source_up{source="grant-refresh",home="doc-door"} 0'],
            ['credential="drive-uploader-grant"'],
        ),
        (
            {"kit": "unset"},
            1,
            ['lifekit_credential_source_up{source="grant-refresh",home="kit"} 0'],
            ['credential="google-grant",home="kit"'],
        ),
    ],
    ids=["both-refresh", "fleet-set-up", "kit-refused", "no-verdict", "kit-gone"],
)
def test_each_grant_is_tested_in_the_container_that_holds_it(
    tmp_path, no_retry_sleep, verdicts, code, present, absent
):
    docker = fake_docker(tmp_path, json.dumps(ON_TOKEN), json.dumps(MODELS), **verdicts)
    got, text = run_pass(tmp_path, docker)
    assert got == code
    for line in present:
        assert line in text.splitlines()
    for part in absent:
        assert part not in text


def test_a_pass_writes_the_textfile(tmp_path, no_retry_sleep):
    docker = fake_docker(tmp_path, json.dumps(LOGIN), json.dumps(MODELS), status_code=1)
    code, text = run_pass(tmp_path, docker)
    assert code == 0
    assert 'credential="claude-code-login"' in text
    assert 'slot="anthropic:setup-token"' in text
    assert 'lifekit_claude_auth_source_up{source="claude-auth-status"} 1' in text
    assert len(calls(tmp_path)) == 2


def test_a_read_that_fails_once_is_retried(tmp_path, no_retry_sleep):
    # A busy gateway fails a read now and then; the pass must not report it down.
    docker = fake_docker(tmp_path, json.dumps(ON_TOKEN), json.dumps(MODELS), busy=1)
    code, text = run_pass(tmp_path, docker)
    assert code == 0
    assert 'lifekit_claude_code_auth_method{method="oauth_token"} 1' in text
    assert 'lifekit_claude_auth_source_up{source="claude-auth-status"} 1' in text
    assert calls(tmp_path) == [
        "exec gw claude auth status --json",
        "exec gw claude auth status --json",
        "exec gw openclaw models status --json",
    ]


def test_a_pass_with_a_broken_source_still_writes_and_exits_1(tmp_path, no_retry_sleep):
    docker = fake_docker(tmp_path, json.dumps(ON_TOKEN), "Error: gateway busy")
    code, text = run_pass(tmp_path, docker)
    assert code == 1
    assert 'lifekit_claude_code_auth_method{method="oauth_token"} 1' in text
    assert 'lifekit_claude_auth_source_up{source="openclaw-models-status"} 0' in text
    # Bounded: the broken source is tried TRIES times, then reported down.
    assert calls(tmp_path).count("exec gw openclaw models status --json") == 3
