"""scripts/openclaw-browser-checks.sh and the deploy line that runs it.

Intent: a merge that leaves the browser container unable to launch Chromium
goes red on its deploy, though its healthcheck (/pressure) stays green. The
live proof of the browser container change showed exactly that: healthy, and
/json/version answering 500 because Chromium's crash handler had no writable
home.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from test_deploy_openclaw import env, run_phases  # noqa: F401  (env is a fixture)

REPO = Path(__file__).resolve().parents[2]
CHECKS = REPO / "scripts/openclaw-browser-checks.sh"
FRESH = "2099-01-01T00:00:00Z"
STALE = "2020-01-01T00:00:00Z"


def _docker(
    bin_dir: Path,
    answer: str,
    running: bool = True,
    created: str = FRESH,
    delegate: Path | None = None,
):
    bin_dir.mkdir(exist_ok=True)
    docker = bin_dir / "docker"
    fallback = f'  *) exec "{delegate}" "$@" ;;\n' if delegate else ""
    docker.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        f'  "ps -q "*"service=openclaw-browser"*) {"echo browser1" if running else ":"} ;;\n'
        '  "inspect -f {{.State.Health.Status}} browser1") echo healthy ;;\n'
        '  "inspect --format {{.Image}} browser1") echo sha256:img ;;\n'
        f'  "image inspect --format {{{{.Created}}}} sha256:img") echo {created} ;;\n'
        f'  "exec browser1 "*) printf "%s" "{answer}"; echo "$@" > "{bin_dir}/exec.args" ;;\n'
        + fallback
        + "esac\n"
    )
    docker.chmod(0o755)
    return bin_dir


def _run(tmp_path, answer, **kw):
    bin_dir = _docker(tmp_path / "bin", answer, **kw)
    return subprocess.run(
        ["bash", str(CHECKS)],
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_container_that_answers_200_passes_and_the_request_is_bounded(tmp_path):
    r = _run(tmp_path, "200")

    assert r.returncode == 0, r.stdout + r.stderr
    assert " -m 60 " in (tmp_path / "bin/exec.args").read_text()


@pytest.mark.parametrize("answer", ["500", ""])
def test_a_container_whose_chromium_cannot_launch_fails(tmp_path, answer):
    r = _run(tmp_path, answer)

    assert r.returncode == 1
    assert "cannot launch Chromium" in r.stderr


def test_a_stopped_container_fails(tmp_path):
    r = _run(tmp_path, "200", running=False)

    assert r.returncode == 1
    assert "not running" in r.stderr


def test_an_old_image_only_warns(tmp_path):
    r = _run(tmp_path, "200", created=STALE)

    assert r.returncode == 0, r.stdout + r.stderr
    assert "over 7 days old" in r.stderr


def test_the_deploy_goes_red_when_the_checks_fail_and_not_otherwise(
    env, tmp_path  # noqa: F811
):
    env = {k: v for k, v in env.items() if k != "OPENCLAW_BROWSER_CHECKS"}
    failing = {**env, "PATH": f"{tmp_path}/bad:{env['PATH']}"}
    ok = {**env, "PATH": f"{tmp_path}/good:{env['PATH']}"}
    for name, answer in (("bad", "500"), ("good", "200")):
        _docker(tmp_path / name, answer, delegate=tmp_path / "bin/docker")
    message = "the browser container cannot launch Chromium (output above"

    assert message in run_phases(failing, ["up"]).stderr
    assert message not in run_phases(ok, ["up"]).stderr
