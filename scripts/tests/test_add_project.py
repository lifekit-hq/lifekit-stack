"""scripts/errors/add-project.sh (LIS-295 tracker-door): the webhook it stores in Bugsink
carries error-door's hook token, and the token never reaches a command line.

`docker` is a stub on PATH: `exec ... cat /spool/hook-token` answers a token, and the
`bugsink-manage shell` call records its argv and the ERRORS_WEBHOOK it was given by name.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/errors/add-project.sh"
TOKEN = "the-door-token-of-the-test"

STUB = """#!/bin/sh
case "$*" in
  *"cat /spool/hook-token"*) printf '%s\\n' "$FAKE_TOKEN"; exit 0 ;;
esac
printf '%s\\n' "$*" > "$FAKE_STATE/argv"
printf '%s' "$ERRORS_WEBHOOK" > "$FAKE_STATE/webhook"
cat > /dev/null
echo "DSN=http://abc123@bugsink:8000/7"
"""


def run(tmp_path, token=TOKEN):
    stub = tmp_path / "bin" / "docker"
    stub.parent.mkdir()
    stub.write_text(STUB)
    stub.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{stub.parent}:{os.environ['PATH']}",
        "FAKE_TOKEN": token,
        "FAKE_STATE": str(tmp_path),
    }
    return subprocess.run(
        ["bash", str(SCRIPT), "basket"], env=env, capture_output=True, text=True
    )


def test_the_stored_webhook_carries_the_token_and_the_token_is_on_no_command_line(
    tmp_path,
):
    r = run(tmp_path)
    assert r.returncode == 0, r.stderr
    assert r.stdout == "http://abc123@bugsink:8000/7\n"
    assert (tmp_path / "webhook").read_text() == f"http://error-door:8100/hook/{TOKEN}"
    assert TOKEN not in (tmp_path / "argv").read_text()


def test_a_door_without_a_token_stops_the_script_before_it_stores_anything(tmp_path):
    r = run(tmp_path, token="")
    assert r.returncode == 1
    assert "no hook token" in r.stderr
    assert not (tmp_path / "webhook").exists()
