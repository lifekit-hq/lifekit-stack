"""The gateway's GitHub credential is the read-only App token file (issue 935).

Intent: issue 935's "Done when" - no personal `gh` login and no writable token
store in the gateway, and `gh` works from the token file the minter replaces
every 15 minutes (docs/runbook.md "GitHub App tokens").
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
COMPOSE = REPO / "compose/openclaw/docker-compose.yml"
WRAPPER = REPO / "compose/openclaw-gateway/gh-app-token.sh"


def gateway_mounts() -> list[str]:
    services = yaml.safe_load(COMPOSE.read_text())["services"]
    return services["openclaw-gateway"]["volumes"]


def test_no_gh_login_is_mounted() -> None:
    assert [m for m in gateway_mounts() if "config/gh" in m or "GH_CONFIG" in m] == []


def test_the_token_directory_is_mounted_read_only_where_the_wrapper_reads() -> None:
    consumers = json.loads((REPO / "scripts/github-app/consumers.json").read_text())
    name = next(c["name"] for c in consumers["consumers"] if c["name"] == "gateway")
    source = "${LIFEKIT_SECRETS_DIR:-/srv/lifekit-secrets}/github-app/tokens"
    assert [m for m in gateway_mounts() if "github-app" in m] == [
        f"{source}:/run/lifekit/github-app:ro"
    ]
    assert f":-/run/lifekit/github-app/{name}.token}}" in WRAPPER.read_text()


@pytest.fixture
def gh(tmp_path: Path):
    """Run the wrapper over a gh that prints what it was started with."""
    real = tmp_path / "real-gh"
    real.write_text(
        "#!/bin/sh\n"
        'echo "GH_TOKEN=${GH_TOKEN-unset}"\n'
        'echo "GITHUB_TOKEN=${GITHUB_TOKEN-unset}"\n'
        'for a in "$@"; do echo "arg=$a"; done\n'
        "exit 4\n"
    )
    real.chmod(0o755)

    def run(*args: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["/bin/sh", str(WRAPPER), *args],
            env={
                "PATH": os.environ["PATH"],
                "LIFEKIT_GH_BIN": str(real),
                "LIFEKIT_GH_TOKEN_FILE": str(tmp_path / "gateway.token"),
                **env,
            },
            capture_output=True,
            text=True,
            timeout=30,
        )

    return run


def mint(tmp_path: Path, token: str) -> None:
    # As mint.py writes it: a trailing newline, renamed into place.
    staged = tmp_path / ".mint-staged"
    staged.write_text(token + "\n")
    staged.replace(tmp_path / "gateway.token")


def test_each_call_uses_the_token_the_minter_last_wrote(gh, tmp_path: Path) -> None:
    mint(tmp_path, "ghs_first")
    assert gh().stdout.splitlines()[0] == "GH_TOKEN=ghs_first"
    mint(tmp_path, "ghs_second")
    assert gh().stdout.splitlines()[0] == "GH_TOKEN=ghs_second"


@pytest.mark.parametrize("content", [None, ""], ids=["missing", "empty"])
def test_without_a_token_gh_gets_no_credential(gh, tmp_path: Path, content) -> None:
    if content is not None:
        (tmp_path / "gateway.token").write_text(content)
    result = gh(GH_TOKEN="inherited", GITHUB_TOKEN="inherited")
    assert result.stdout.splitlines() == ["GH_TOKEN=unset", "GITHUB_TOKEN=unset"]


def test_an_inherited_token_never_replaces_the_app_token(gh, tmp_path: Path) -> None:
    mint(tmp_path, "ghs_app")
    result = gh(GH_TOKEN="inherited", GITHUB_TOKEN="inherited")
    assert result.stdout.splitlines() == ["GH_TOKEN=ghs_app", "GITHUB_TOKEN=unset"]


def test_arguments_and_exit_status_pass_through(gh) -> None:
    result = gh("issue", "view", "a title with spaces")
    assert result.stdout.splitlines()[2:] == [
        "arg=issue",
        "arg=view",
        "arg=a title with spaces",
    ]
    assert result.returncode == 4
