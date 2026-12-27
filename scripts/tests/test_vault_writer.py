"""scripts/vault-writer (issue 917): the host's writer of the vault the gateway
mounts read-only, now only doc-door's hourly log flush.

What this file pins: the installer renders the flush's two units, enables a
timer new to the host but never turns back on one already installed and
disabled or masked, and retires the weekly model pass that the same installer
once installed (task MEMO-30: the audit's findings go to the Infinitary Inbox
instead, scripts/tests/test_vault_audit_inbox.py).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
HERE = REPO / "scripts/vault-writer"
FLUSH_TIMER = "lifekit-vault-log-flush.timer"
RETIRED = (
    "lifekit-vault-model-pass.service",
    "lifekit-vault-model-pass.timer",
    "lifekit-vault-owner-calls.service",
)


def run_installer(tmp_path, **extra):
    root = tmp_path / "root"
    res = subprocess.run(
        ["bash", str(HERE / "install-vault-writer.sh")],
        env={
            "PATH": "/usr/bin:/bin",
            "INSTALL_ROOT": str(root),
            "SYSTEMCTL": "true",
            **extra,
        },
        capture_output=True,
        text=True,
    )
    return root / "etc/systemd/system", res


def fake_systemctl(tmp_path: Path, states: dict[str, str]) -> tuple[Path, Path]:
    """A systemctl that logs every call and answers `is-enabled` from `states`
    (a unit it does not know is not-found), exiting 0 only for enabled, as
    systemctl does."""
    log = tmp_path / "systemctl.log"
    table = tmp_path / "systemctl.states"
    table.write_text("".join(f"{u} {s}\n" for u, s in states.items()))
    stub = tmp_path / "systemctl"
    stub.write_text(
        "#!/bin/bash\n"
        f'echo "$*" >> "{log}"\n'
        'if [ "$1" = is-enabled ]; then\n'
        f'  state=$(awk -v u="$2" \'$1 == u {{print $2}}\' "{table}")\n'
        '  echo "${state:-not-found}"\n'
        '  [ "$state" = enabled ]\n'
        "fi\n"
    )
    stub.chmod(0o755)
    return stub, log


def enables(log: Path) -> list[str]:
    return [
        line.removeprefix("enable --now ")
        for line in log.read_text().splitlines()
        if line.startswith("enable")
    ]


def test_installer_installs_the_log_flush_units_and_the_stamp(tmp_path):
    units, res = run_installer(tmp_path)
    assert res.returncode == 0, res.stderr
    for unit in ("lifekit-vault-log-flush.service", FLUSH_TIMER):
        assert (units / unit).read_text() == (HERE / unit).read_text()
    flush = (units / "lifekit-vault-log-flush.service").read_text()
    assert "User=lifekit" in flush and "door.py log-flush" in flush
    assert "ReadWritePaths=/srv/memory /var/lib/lifekit/doc-door" in flush
    assert "ReadOnlyPaths=-/srv/memory/domains/learning" in flush
    assert (tmp_path / "root/var/lib/lifekit/installed/vault-writer").is_file()
    assert not [p.name for p in HERE.iterdir() if "model" in p.name]


def test_a_first_install_enables_the_timer(tmp_path):
    # Nothing installed yet: even a timer systemd would call disabled is new here.
    stub, log = fake_systemctl(tmp_path, {FLUSH_TIMER: "disabled"})
    _, res = run_installer(tmp_path, SYSTEMCTL=str(stub))
    assert res.returncode == 0, res.stderr
    assert enables(log) == [FLUSH_TIMER]
    assert "stays off" not in res.stdout


@pytest.mark.parametrize("off_state", ["disabled", "masked"])
def test_a_rerun_keeps_a_timer_that_was_turned_off(tmp_path, off_state):
    run_installer(tmp_path)
    stub, log = fake_systemctl(tmp_path, {FLUSH_TIMER: off_state})
    _, res = run_installer(tmp_path, SYSTEMCTL=str(stub))
    assert res.returncode == 0, res.stderr
    assert enables(log) == []
    assert f"{FLUSH_TIMER} stays off" in res.stdout
    assert "daemon-reload" in log.read_text().splitlines()


def test_a_rerun_with_the_timer_on_enables_it(tmp_path):
    run_installer(tmp_path)
    stub, log = fake_systemctl(tmp_path, {FLUSH_TIMER: "enabled"})
    _, res = run_installer(tmp_path, SYSTEMCTL=str(stub))
    assert res.returncode == 0, res.stderr
    assert enables(log) == [FLUSH_TIMER]


def test_the_installer_retires_the_model_pass_units_a_host_still_has(tmp_path):
    # The state of lifekit-vps before this change: all three units installed,
    # the timer disabled and never fired.
    units = tmp_path / "root/etc/systemd/system"
    units.mkdir(parents=True)
    for name in RETIRED:
        (units / name).write_text("[Unit]\n")
    stub, log = fake_systemctl(tmp_path, {"lifekit-vault-model-pass.timer": "disabled"})
    _, res = run_installer(tmp_path, SYSTEMCTL=str(stub))
    assert res.returncode == 0, res.stderr
    assert [p.name for p in units.glob("lifekit-vault-model-pass*")] == []
    assert not (units / "lifekit-vault-owner-calls.service").exists()
    calls = log.read_text().splitlines()
    assert "disable --now lifekit-vault-model-pass.timer" in calls
    assert calls.index("disable --now lifekit-vault-model-pass.timer") < calls.index(
        "daemon-reload"
    )
