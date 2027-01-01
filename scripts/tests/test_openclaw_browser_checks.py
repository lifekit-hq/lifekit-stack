"""scripts/openclaw-browser-checks.sh and the deploy line that runs it.

Intent (the signed-in browser task, "Extend openclaw-browser-checks.sh"): the
deploy goes red when kit-browser is not running, when its CDP relay does not
answer 401 without the token and 200 with it, when Chromium runs with
--no-sandbox, --headless or --enable-automation, or when its image is over 14
days old.

Intent: a merge that leaves the browser container unable to launch Chromium
goes red on its deploy, though its healthcheck (/pressure) stays green. A
healthy container can still fail every launch, as when a read-only home leaves
Chromium's crash handler unable to start and /json/version answers 500.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from test_deploy_openclaw import env, run_phases  # noqa: F401  (env is a fixture)

REPO = Path(__file__).resolve().parents[2]
CHECKS = REPO / "scripts/openclaw-browser-checks.sh"
FRESH = "2099-01-01T00:00:00Z"
STALE = "2020-01-01T00:00:00Z"


CHROMIUM = (
    "sandbox 4242 4200 0 09:18 ? 00:00:09 /usr/lib/chromium/chromium "
    "--remote-debugging-address=127.0.0.1 --remote-debugging-port=9223 "
    "--user-data-dir=/tmp/openclaw-home/.chrome --no-first-run about:blank"
)


def _docker(
    bin_dir: Path,
    answer: str,
    running: bool = True,
    created: str = FRESH,
    delegate: Path | None = None,
    kit_running: bool = True,
    kit_without_token: str = "401",
    kit_with_token: str = "200",
    kit_processes: str = CHROMIUM,
    kit_created: str = FRESH,
    gateway_running: bool = True,
    gateway_answer: str = "200",
    screen_answer: str = "RFB",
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
        f'  "ps -q "*"service=kit-browser"*) {"echo kit1" if kit_running else ":"} ;;\n'
        '  "inspect -f {{.State.Health.Status}} kit1") echo healthy ;;\n'
        '  "inspect --format {{.Image}} kit1") echo sha256:kitimg ;;\n'
        f'  "image inspect --format {{{{.Created}}}} sha256:kitimg") echo {kit_created} ;;\n'
        f'  "ps -q "*"service=openclaw-gateway"*) {"echo gw1" if gateway_running else ":"} ;;\n'
        f'  "exec gw1 sh -c "*) printf "%s" "{gateway_answer}" ;;\n'
        f'  "exec gw1 bash -c "*) printf "%s" "{screen_answer}" ;;\n'
        f'  "exec kit1 curl "*) printf "%s" "{kit_without_token}" ;;\n'
        f'  "exec kit1 bash -c "*) printf "%s" "{kit_with_token}" ;;\n'
        f'  "top kit1") cat "{bin_dir}/kit.top" ;;\n'
        f'  "exec browser1 "*) printf "%s" "{answer}"; echo "$@" > "{bin_dir}/exec.args" ;;\n'
        + fallback
        + "esac\n"
    )
    docker.chmod(0o755)
    (bin_dir / "kit.top").write_text(
        "UID PID PPID C STIME TTY TIME CMD\n" + kit_processes + "\n"
    )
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


def test_a_signed_in_browser_that_is_as_declared_passes(tmp_path):
    r = _run(tmp_path, "200")

    assert r.returncode == 0, r.stdout + r.stderr
    assert "relay 401 without the token, 200 with it" in r.stdout


def test_a_stopped_signed_in_browser_fails_even_when_the_other_is_fine(tmp_path):
    r = _run(tmp_path, "200", kit_running=False)

    assert r.returncode == 1
    assert "kit-browser) is not running" in r.stderr


@pytest.mark.parametrize(
    ("without_token", "with_token"),
    [("200", "200"), ("401", "401"), ("", "")],
    ids=["relay open without a token", "token refused", "no answer"],
)
def test_a_relay_that_does_not_gate_on_the_token_fails(
    tmp_path, without_token, with_token
):
    r = _run(
        tmp_path, "200", kit_without_token=without_token, kit_with_token=with_token
    )

    assert r.returncode == 1
    assert "CDP relay answered" in r.stderr


@pytest.mark.parametrize(
    "flag", ["--no-sandbox", "--headless=new", "--enable-automation"]
)
def test_chromium_started_with_a_forbidden_flag_fails(tmp_path, flag):
    r = _run(tmp_path, "200", kit_processes=CHROMIUM + " " + flag)

    assert r.returncode == 1
    assert f"runs Chromium with {flag.split('=')[0]}" in r.stderr


def test_a_signed_in_browser_image_over_two_weeks_old_fails(tmp_path):
    r = _run(tmp_path, "200", kit_created=STALE)

    assert r.returncode == 1
    assert "weekly rebuild has stopped" in r.stderr


def test_the_gateways_own_call_by_name_must_answer_200(tmp_path):
    r = _run(tmp_path, "200", gateway_answer="500")

    assert r.returncode == 1
    assert "gateway's call to the signed-in browser by name answered '500'" in r.stderr


def test_a_missing_gateway_fails_the_signed_in_check(tmp_path):
    r = _run(tmp_path, "200", gateway_running=False)

    assert r.returncode == 1
    assert "no gateway container is running" in r.stderr


def test_a_failing_public_browser_does_not_hide_the_signed_in_check(tmp_path):
    r = _run(tmp_path, "500", kit_without_token="200")

    assert r.returncode == 1
    assert "cannot launch Chromium" in r.stderr
    assert "CDP relay answered" in r.stderr


def test_an_old_image_only_warns(tmp_path):
    r = _run(tmp_path, "200", created=STALE)

    assert r.returncode == 0, r.stdout + r.stderr
    assert "over 14 days old" in r.stderr


def test_the_deploy_goes_red_when_the_checks_fail_and_not_otherwise(
    env,  # noqa: F811
    tmp_path,
):
    env = {k: v for k, v in env.items() if k != "OPENCLAW_BROWSER_CHECKS"}
    failing = {**env, "PATH": f"{tmp_path}/bad:{env['PATH']}"}
    ok = {**env, "PATH": f"{tmp_path}/good:{env['PATH']}"}
    for name, answer in (("bad", "500"), ("good", "200")):
        _docker(tmp_path / name, answer, delegate=tmp_path / "bin/docker")
    message = "a browser container failed its check (output above"

    assert message in run_phases(failing, ["up"]).stderr
    assert message not in run_phases(ok, ["up"]).stderr


# Intent: the captain's pick on LIS-792 turns on a screen-sharing server the
# Desktop panel attaches to; the deploy check proves the gateway's loopback side.


def test_a_gateway_loopback_that_greets_with_an_rfb_banner_passes(tmp_path):
    r = _run(tmp_path, "200", screen_answer="RFB")

    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("answer", ["", "HTT"])
def test_a_gateway_loopback_with_no_screen_behind_it_fails(tmp_path, answer):
    r = _run(tmp_path, "200", screen_answer=answer)

    assert r.returncode == 1
    assert "did not answer with an RFB banner" in r.stderr


def test_no_rendered_password_is_a_note_and_not_a_failure(tmp_path):
    r = _run(tmp_path, "200", screen_answer="off")

    assert r.returncode == 0, r.stdout + r.stderr
    assert "no screen-sharing password rendered" in r.stdout


def test_the_screen_check_reads_the_password_file_the_desktop_panel_reads():
    """Intent: the screen check must see the password the gateway gets, the secret file named by
    platform.patch.json, not an environment variable the gateway no longer receives."""
    patch = json.loads(
        (REPO / "compose/openclaw-gateway/platform.patch.json").read_text()
    )
    path = patch["desktop"]["host"]["passwordFile"]
    text = CHECKS.read_text()
    assert f"-s {path} " in text
    assert "KIT_BROWSER_VNC_PASSWORD" not in text
