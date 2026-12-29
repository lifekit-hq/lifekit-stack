"""kit-relay's `app` verb and relay.sh's `app`: Kit's status and start of the Infinitary app.

Intent: the owner's ask that Infinitary's first mate on the box stay alive, and that the
fleet bring it back without them ("Its bad that you cant do it. You should be able to do
anything"): one logged, rate-limited relay verb runs the keepalive
(test_app_watchdog.py owns its decisions). The relay's stand-ins are test_kit_relay.py's;
here the keepalive at the relay's APP_WATCHDOG pin is a stand-in that records what it was
given and answers as the keepalive does, except in the end-to-end test, which runs the
real keepalive against test_app_watchdog.py's stand-in systemd.
"""

# ruff: noqa: F401, F811 - the shared fixtures are imported, then named as arguments
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest
from test_app_watchdog import UNIT_STOPPED, WATCHDOG, Host
from test_kit_relay import (
    CLIENT,
    CONF,
    FAKE_SSH_FORCED,
    INSTALLER,
    Relay,
    recording_ssh,
    render,
    write_exec,
)

# The keepalive's answers as app_watchdog.py prints them.
ANSWERS = {
    "status": (
        0,
        "schema: lifekit-app-status.v1\nunit: active\n"
        'since: "2026-12-29T09:31:23Z"\nboot_start: on\nlast_exit: null\n'
        "app: connected\nlast_stop: updated\ndoor: answers\n"
        'door_read: "2026-12-29T09:53:02Z"\ndoor_silent_since: null\n',
    ),
    "restart": (
        0,
        "schema: lifekit-app-restart.v1\nsteps[2]: enable,start\n"
        "reason: the run unit was inactive\nstatus:\n  unit: active\n",
    ),
}
FAKE_WATCHDOG = r"""import json, os, pathlib, sys
home = pathlib.Path(os.environ["HOME"])
with (home / "watchdog.calls").open("a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "env": dict(os.environ)}) + "\n")
mode = (home / "watchdog-mode").read_text()
if mode == "fails":
    print("app-watchdog: the admin account's user manager did not answer: Failed to connect to bus",
          file=sys.stderr)
    sys.exit(1)
if mode == "stuck":
    print("schema: lifekit-app-restart.v1\nsteps[0]:\n"
          "reason: its last run exited 78 (its settings file needs fixing); not started")
    sys.exit(69)
code, out = json.loads(mode)[sys.argv[1]]
sys.stdout.write(out)
sys.exit(code)
"""
# Runs the real keepalive with the stand-ins test_app_watchdog.py's Host names:
# kit-relay hands it only HOME, PATH and LANG.
REAL_WATCHDOG = r"""import json, os, pathlib, sys
env = json.loads((pathlib.Path(os.environ["HOME"]) / "host-env.json").read_text())
os.execve(sys.executable, [sys.executable, "-I", env.pop("REAL"), *sys.argv[1:]], env)
"""


class AppRelay(Relay):
    def __init__(self, tmp: Path, watchdog: str = FAKE_WATCHDOG):
        super().__init__(tmp)
        self._tmp = tmp
        self.watchdog = tmp / "app_watchdog.py"
        self.watchdog.write_text(watchdog)
        rendered = render(INFINITARY_AXI=str(self.axi), APP_WATCHDOG=str(self.watchdog))
        assert rendered.returncode == 0, rendered.stderr
        self.script = write_exec(tmp / "kit-relay", rendered.stdout)
        self.env["KIT_RELAY_SCRIPT"] = str(self.script)
        self.mode(ANSWERS)

    def mode(self, mode) -> None:
        text = mode if isinstance(mode, str) else json.dumps(mode)
        (self._tmp / "watchdog-mode").write_text(text)

    def asks(self) -> list[dict]:
        path = self._tmp / "watchdog.calls"
        return (
            [json.loads(x) for x in path.read_text().splitlines()]
            if path.exists()
            else []
        )

    def asked_already(self, ask: str, count: int, age_s: int = 0) -> None:
        markers = self._tmp / ".local/state/lifekit-kit-relay/app"
        markers.mkdir(parents=True, exist_ok=True)
        for i in range(count):
            path = markers / f"{ask}-{i}"
            path.touch()
            if age_s:
                t = time.time() - age_s
                os.utime(path, (t, t))


@pytest.fixture
def relay(tmp_path):
    return AppRelay(tmp_path)


def client(relay: AppRelay, *args: str) -> subprocess.CompletedProcess:
    write_exec(relay.bin / "ssh", FAKE_SSH_FORCED)
    return subprocess.run(
        ["sh", str(CLIENT), "app", *args],
        env=relay.env,
        capture_output=True,
        text=True,
        check=False,
    )


# ─── the verb ────────────────────────────────────────────────────────────────


def test_the_installer_pins_the_keepalive_copy(relay):
    text = relay.script.read_text()
    assert f"readonly WATCHDOG='{relay.watchdog}'\n" in text
    assert "__APP_WATCHDOG__" not in text


def test_the_installer_pins_roots_copy_by_default(relay):
    rendered = render(INFINITARY_AXI=str(relay.axi))
    assert rendered.returncode == 0, rendered.stderr
    assert (
        "readonly WATCHDOG='/usr/local/lib/lifekit/app_watchdog.py'\n"
        in rendered.stdout
    )


@pytest.mark.parametrize("args, ask", [((), "status"), (("status",), "status"),
                                       (("restart",), "restart")])  # fmt: skip
def test_kits_app_ask_runs_the_keepalive_and_prints_its_answer(relay, args, ask):
    result = client(relay, *args)
    assert result.returncode == 0, result.stderr
    assert result.stdout == ANSWERS[ask][1]
    (call,) = relay.asks()
    assert call["argv"] == [ask]


def test_the_keepalive_gets_only_the_pinned_environment(relay):
    client(relay, "restart")
    (call,) = relay.asks()
    env = {k: v for k, v in call["env"].items() if k != "LC_CTYPE"}
    assert env == {"HOME": str(relay._tmp), "PATH": "/usr/local/bin:/usr/bin:/bin",
                   "LANG": "C.UTF-8"}  # fmt: skip


def test_each_ask_is_logged_with_its_exit_and_steps(relay):
    client(relay, "restart")
    client(relay)
    assert relay.logged().splitlines() == [
        "-t kit-relay -p auth.notice -- app restart exit=0 steps[2]: enable,start",
        "-t kit-relay -p auth.notice -- app status exit=0",
    ]


@pytest.mark.parametrize("sender", [("dashboard",), ("finance-sentry",), ("openclaw",),
                                    ("expiry",), ("deploy",)])  # fmt: skip
def test_no_key_but_kits_may_ask(relay, sender):
    result = relay.run("app restart", sender=sender)
    assert result.returncode == 64
    assert result.stderr.decode() == (
        "kit-relay: refused: app is Kit's; this key has note and receipts\n"
    )
    assert relay.asks() == []


@pytest.mark.parametrize("cmd", ["app bogus", "app restart now", "app status restart"])
def test_anything_but_status_or_restart_is_usage(relay, cmd):
    result = relay.run(cmd)
    assert result.returncode == 64
    assert "usage: app [status|restart]" in result.stderr.decode()
    assert relay.asks() == []


def test_a_keepalive_that_may_start_nothing_passes_69_and_its_reason(relay):
    relay.mode("stuck")
    result = client(relay, "restart")
    assert result.returncode == 69
    assert "reason: its last run exited 78" in result.stdout
    assert "app restart exit=69 steps[0]:" in relay.logged()


def test_a_keepalive_that_fails_is_a_75_naming_why(relay):
    relay.mode("fails")
    result = client(relay)
    assert result.returncode == 75
    assert result.stderr == (
        "kit-relay: refused: app status not done (app-watchdog: the admin account's"
        " user manager did not answer: Failed to connect to bus); try again later\n"
    )
    assert result.stdout == ""


def test_a_missing_keepalive_is_a_75_before_anything_runs(relay):
    relay.watchdog.unlink()
    result = client(relay, "restart")
    assert result.returncode == 75
    assert "the keepalive is not installed" in result.stderr


# ─── its rate ────────────────────────────────────────────────────────────────


def test_six_restart_asks_an_hour_then_75(relay):
    relay.asked_already("restart", 5)
    assert client(relay, "restart").returncode == 0
    result = client(relay, "restart")
    assert result.returncode == 75
    assert "rate limit: 6 app restart asks in the last hour" in result.stderr
    assert len(relay.asks()) == 1


def test_restart_asks_older_than_an_hour_do_not_count(relay):
    relay.asked_already("restart", 6, age_s=3700)
    assert client(relay, "restart").returncode == 0


def test_status_reads_and_restart_asks_have_their_own_counts(relay):
    relay.asked_already("status", 59)
    assert client(relay, "restart").returncode == 0
    assert client(relay).returncode == 0
    result = client(relay)
    assert result.returncode == 75
    assert "rate limit: 60 app status asks in the last hour" in result.stderr


def test_an_ask_that_fails_still_counts(relay):
    relay.mode("fails")
    relay.asked_already("restart", 5)
    assert client(relay, "restart").returncode == 75
    relay.mode(ANSWERS)
    assert "rate limit" in client(relay, "restart").stderr


# ─── relay.sh ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "args, sent",
    [((), ["app", "status"]), (("status",), ["app", "status"]),
     (("restart",), ["app", "restart"])],
)  # fmt: skip
def test_client_app_names_its_ask_to_the_relay(recording_ssh, args, sent):
    result, argv, _ = recording_ssh("app", *args)
    assert result.returncode == 0, result.stderr
    assert argv == ["-F", CONF, "relay", *sent]


@pytest.mark.parametrize("args", [("bogus",), ("restart", "now")])
def test_client_app_refuses_anything_else_before_ssh_runs(recording_ssh, args):
    result, argv, _ = recording_ssh("app", *args)
    assert result.returncode == 64
    assert argv is None


# ─── end to end: Kit starts a closed app ─────────────────────────────────────


def test_kits_restart_through_the_relay_starts_a_closed_app(tmp_path):
    (tmp_path / "host").mkdir()
    (tmp_path / "relay").mkdir()
    host = Host(tmp_path / "host")
    host.unit(UNIT_STOPPED)
    relay = AppRelay(tmp_path / "relay", watchdog=REAL_WATCHDOG)
    (tmp_path / "relay/host-env.json").write_text(
        json.dumps({**host.env, "REAL": str(WATCHDOG)})
    )
    result = client(relay, "restart")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[:3] == [
        "schema: lifekit-app-restart.v1",
        "steps[2]: enable,start",
        "reason: the run unit was inactive",
    ]
    assert host.steps() == ["enable", "start"]
    assert host.state()["ActiveState"] == "active"
