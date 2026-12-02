"""The deploy smoke turn's verdict: scripts/openclaw-smoke-verdict.py.

deploy-openclaw.sh pipes `openclaw agent --json ... 2>&1` into it, so the reply
is pretty-printed JSON with CLI log lines around it. #382: a good reply (status
ok, text pong) was judged "no JSON" because the first-"{"-to-last-"}" slice took
in log lines that carry braces, and every OpenClaw deploy ended red.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
VERDICT = REPO / "scripts/openclaw-smoke-verdict.py"

# The reply shape from the failing run (actions run 39585097732), as the CLI
# prints it: indented two spaces, one key per line.
REPLY = """{
  "runId": "0f96f1ce-af75-4a5b-b5ae-eefcecacdd68",
  "status": "ok",
  "summary": "completed",
  "result": {
    "payloads": [
      {
        "text": "pong",
        "mediaUrl": null
      }
    ],
    "meta": {
      "durationMs": 4210
    }
  }
}"""
LEADING_NOISE = "[plugins] loaded {diagnostics-otel}\n"
TRAILING_NOISE = (
    "[diagnostics] flushed {spans: 3}\n"
    '[agent] session closed {"sessionId": "deploy-smoke-kit-20261021T103500Z"}\n'
)


def run(raw: str) -> str:
    r = subprocess.run(
        [sys.executable, str(VERDICT)],
        input=raw,
        capture_output=True,
        text=True,
        check=True,
    )
    return r.stdout.rstrip("\n")


def old_slice_parses(raw: str) -> bool:
    try:
        json.loads(raw[raw.index("{") : raw.rindex("}") + 1])
    except ValueError:
        return False
    return True


def test_regression_382_multiline_reply_among_log_lines_passes():
    raw = LEADING_NOISE + REPLY + "\n" + TRAILING_NOISE
    # The shape that broke: the old slice cannot parse it.
    assert not old_slice_parses(raw)
    assert run(raw) == "PASS"


@pytest.mark.parametrize(
    "raw",
    [
        REPLY,
        REPLY + "\n",
        LEADING_NOISE + REPLY,
        REPLY + "\n" + TRAILING_NOISE,
        REPLY + "\n}\n",
        "warning: { unbalanced\n" + REPLY,
    ],
)
def test_good_reply_passes_whatever_surrounds_it(raw):
    assert run(raw) == "PASS"


def reply(**fields) -> str:
    d = json.loads(REPLY)
    d.update(fields)
    return json.dumps(d, indent=2)


def test_empty_reply_fails():
    out = run(reply(result={"payloads": [{"text": "  ", "mediaUrl": None}]}))
    assert out.startswith("FAIL ")
    assert json.loads(out[5:]) == {
        "status": "ok",
        "summary": "completed",
        "reply": ["  "],
    }


def test_error_status_fails_with_the_error():
    out = run(
        reply(status="error", error={"message": "model crashed"})
        + "\n"
        + TRAILING_NOISE
    )
    assert out == 'FAIL {"message": "model crashed"}'


@pytest.mark.parametrize(
    "message", ["rate_limit_error", "weekly limit reached", "OAuth token expired"]
)
def test_auth_and_quota_errors_only_warn(message):
    out = run(LEADING_NOISE + reply(status="error", error={"message": message}))
    assert out == "WARN " + json.dumps({"message": message})


def test_no_json_fails_with_the_output_head():
    out = run("Error: gateway not reachable\n{ not json }\n")
    assert out == "FAIL no JSON: Error: gateway not reachable { not json } "


def test_empty_output_fails():
    assert run("") == "FAIL no JSON: "


# The 2026-12-02 deploys (#844): the turn returned after ~14s with gateway log
# lines only, so the last JSON object had no "status" and the verdict printed
# the null triple, hiding why. It now names the end of the output.
LOG_ONLY = (
    '{"time":"2026-12-02T20:26:20.101+00:00","level":"warn","message":"mcp retry"}\n'
    "\x1b[31mError: claude-cli exited 1: session store locked\x1b[0m\n"
    '{"time":"2026-12-02T20:26:33.001+00:00","level":"info","message":"closing"}\n'
)


def test_a_turn_with_no_reply_object_fails_naming_the_end_of_the_output():
    out = run(LOG_ONLY)
    assert out.startswith("FAIL no reply object in the output; it ends: ")
    assert "session store locked" in out
    assert "\x1b" not in out and "\n" not in out
    assert '"status": null' not in out


def test_the_tail_is_bounded_and_keeps_the_last_characters():
    out = run('{"level": "info"}\n' + "x" * 2000 + " END")
    assert out.endswith(" END")
    assert len(out) < 500


def test_a_log_only_turn_is_never_a_soft_verdict():
    # "authentication refused (401)" in a log line is not an auth answer for the turn.
    assert run('{"message":"authentication refused (401)"}\n').startswith(
        "FAIL no reply object"
    )


def smoke_phase(tmp_path: Path, cli_output: str) -> subprocess.CompletedProcess:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    out = tmp_path / "cli-output"
    out.write_text(cli_output)
    docker = bin_dir / "docker"
    docker.write_text(f'#!/bin/sh\ncat "{out}"\n')
    docker.chmod(0o755)
    script = f"""
set -euo pipefail
source {REPO}/scripts/lib/deploy-common.sh
source {REPO}/scripts/deploy-openclaw.sh
openclaw_phase_smoke
printf 'failure: %s\\n' "${{DEPLOY_FAILURES[@]}}"
"""
    return subprocess.run(
        ["bash", "-c", script],
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "REPO_DIR": str(REPO),
            "ENV_FILE": str(tmp_path / "stack.env"),
            "OPENCLAW_COMPOSE_AUTH_MODE": "token",
            "SMOKE_AGENTS": "kit",
        },
        capture_output=True,
        text=True,
        check=False,
    )


def failures(r: subprocess.CompletedProcess) -> list[str]:
    # The agent turns' failures only: with no deploy recorded, the phase also
    # runs the post-upgrade smoke checks (test_deploy_openclaw.py tests those).
    return [
        line[len("failure: ") :]
        for line in r.stdout.splitlines()
        if line.startswith("failure: ")
        and line != "failure: "
        and not line.startswith("failure: upgrade smoke ")
    ]


def test_smoke_phase_passes_the_382_reply(tmp_path):
    r = smoke_phase(tmp_path, LEADING_NOISE + REPLY + "\n" + TRAILING_NOISE)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "kit: ok" in r.stdout
    assert failures(r) == []


def test_smoke_phase_queues_a_failure_for_a_bad_reply(tmp_path):
    r = smoke_phase(tmp_path, "Error: gateway not reachable\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "kit: ok" not in r.stdout
    assert failures(r) == ["kit: no JSON: Error: gateway not reachable"]


def test_smoke_phase_queues_the_cause_of_a_turn_with_no_reply(tmp_path):
    r = smoke_phase(tmp_path, LOG_ONLY)
    assert r.returncode == 0, r.stdout + r.stderr
    (failure,) = failures(r)
    assert failure.startswith("kit: no reply object in the output; it ends: ")
    assert "session store locked" in failure
