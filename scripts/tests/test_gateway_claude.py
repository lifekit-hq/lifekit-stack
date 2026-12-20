"""scripts/unrouted/gateway-claude.sh: the unrouted check's claude runs in the gateway.

Intent: the check's `claude -p` runs inside the production gateway (where the
token wrapper supplies the agents' setup token), not as the admin account's
Claude login (approved plan step 2, claude-cut). A fake docker records what the
wrapper sends it.
"""

import os
import stat
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WRAPPER = REPO / "scripts/unrouted/gateway-claude.sh"
GATEWAY_ID = "3f9a2c1d7e6b"

FAKE_DOCKER = f"""#!/usr/bin/env bash
if [ "$1" = ps ]; then printf '%s\\n' "$@" > "$FAKE_LOG.ps"; echo {GATEWAY_ID}; exit 0; fi
printf '%s\\n' "$@" > "$FAKE_LOG"
cat > "$FAKE_LOG.stdin"
"""


def run_wrapper(tmp_path, args, stdin, docker_ps_output=None):
    fake = tmp_path / "docker"
    body = FAKE_DOCKER
    if docker_ps_output is not None:
        body = body.replace(f"echo {GATEWAY_ID}", f"printf '%s' '{docker_ps_output}'")
    fake.write_text(body)
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "argv.log"
    res = subprocess.run(
        ["bash", str(WRAPPER), *args],
        input=stdin,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "DOCKER": str(fake), "FAKE_LOG": str(log)},
    )
    return res, log


def test_claude_runs_in_the_gateway_with_stdin_and_argv(tmp_path):
    res, log = run_wrapper(
        tmp_path,
        ["-p", "--model", "claude-haiku-5-5", "--output-format", "json"],
        "the chat transcript\n",
    )
    assert res.returncode == 0, res.stderr
    assert Path(f"{log}.ps").read_text().split() == [
        "ps", "-q",
        "--filter", "label=com.docker.compose.project=openclaw",
        "--filter", "label=com.docker.compose.service=openclaw-gateway",
        "--filter", "label=com.docker.compose.oneoff=False",
        "--filter", "label=com.docker.compose.project.working_dir=/srv/lifekit-stack/compose/openclaw",
    ]  # fmt: skip
    assert log.read_text().split() == [
        "exec", "-i", GATEWAY_ID, "claude",
        "-p", "--model", "claude-haiku-5-5", "--output-format", "json",
    ]  # fmt: skip
    assert Path(f"{log}.stdin").read_text() == "the chat transcript\n"


def test_refuses_when_no_gateway_runs(tmp_path):
    res, log = run_wrapper(tmp_path, ["-p"], "", docker_ps_output="")
    assert res.returncode == 1
    assert "gateway is not running" in res.stderr
    assert not log.exists()
