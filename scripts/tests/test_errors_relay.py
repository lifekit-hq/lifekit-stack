"""scripts/errors-relay/install-errors-relay.sh: the error door's relay key.

The door runs `ssh -F /run/lifekit/errors-relay/ssh_config relay "note <id>"`; this installer
provisions that directory and the key's authorized_keys line for kit-relay's `errors` sender,
and its --check is the deploy's readiness test for the door. Source: the approved plan for
LIS-295; the installer is the memory-mcp one (test_mcp_relay.py) with its own key and sender.
"""

import getpass
import os
import pwd
import re
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
INSTALLER = REPO / "scripts/errors-relay/install-errors-relay.sh"
COMPOSE = REPO / "compose/bugsink/docker-compose.yml"
HOST_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHostKeyForTheTestOnly root@box"


@pytest.fixture
def box(tmp_path):
    root = tmp_path / "root"
    host_key = tmp_path / "ssh_host_ed25519_key.pub"
    host_key.write_text(HOST_KEY + "\n")
    user = getpass.getuser()
    keydir = root / "srv/lifekit-secrets/errors-relay"
    env = {
        **{k: v for k, v in os.environ.items() if k != "LIFEKIT_SECRETS_DIR"},
        "INSTALL_ROOT": str(root),
        "HOST_KEY_PUB": str(host_key),
        "ADMIN_USER": user,
        "LIFEKIT_INSTALLED_DIR": str(tmp_path / "installed"),
    }
    yield {
        "root": root,
        "env": env,
        "keydir": keydir,
        "stamps": tmp_path / "installed",
        "keys": root / pwd.getpwnam(user).pw_dir.lstrip("/") / ".ssh/authorized_keys",
    }
    if keydir.exists():
        keydir.chmod(0o700)  # 0500 after install; let tmp_path cleanup remove it


def run(env, *args):
    return subprocess.run(
        ["bash", str(INSTALLER), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_check_fails_while_the_directory_is_empty(box):
    box["keydir"].mkdir(parents=True)  # what Docker leaves behind
    result = run(box["env"], "--check")
    assert result.returncode == 1
    assert "missing" in result.stderr
    for name in ("ssh_config", "id_ed25519", "known_hosts"):
        assert name in result.stderr


def test_check_fails_when_the_directory_does_not_exist(box):
    assert run(box["env"], "--check").returncode == 1


def test_check_fails_when_the_door_spool_is_gone_though_the_key_is_in_place(box):
    assert run(box["env"]).returncode == 0
    (box["root"] / "srv/bugsink/door-spool").rmdir()
    result = run(box["env"], "--check")
    assert result.returncode == 1
    assert "door-spool" in result.stderr


def test_install_writes_the_ssh_config_the_plugin_reads_and_check_passes(box):
    result = run(box["env"])
    assert result.returncode == 0, result.stderr
    keydir = box["keydir"]
    config = (keydir / "ssh_config").read_text()
    assert re.search(r"^Host relay$", config, re.M)
    for line in (
        "HostName host.docker.internal",
        "HostKeyAlias lifekit-vps",
        f"User {getpass.getuser()}",
        "IdentityFile /run/lifekit/errors-relay/id_ed25519",
        "UserKnownHostsFile /run/lifekit/errors-relay/known_hosts",
        "StrictHostKeyChecking yes",
        "BatchMode yes",
    ):
        assert f"  {line}\n" in config
    assert (keydir / "known_hosts").read_text() == (
        "lifekit-vps " + " ".join(HOST_KEY.split()[:2]) + "\n"
    )
    assert stat.S_IMODE((keydir / "id_ed25519").stat().st_mode) == 0o400
    for name in ("ssh_config", "known_hosts", "id_ed25519.pub"):
        assert stat.S_IMODE((keydir / name).stat().st_mode) == 0o444
    assert stat.S_IMODE(keydir.stat().st_mode) == 0o500
    assert (box["stamps"] / "errors-relay").exists()

    check = run(box["env"], "--check")
    assert check.returncode == 0, check.stderr


def test_install_authorizes_the_key_for_the_errors_sender_once(box):
    assert run(box["env"]).returncode == 0
    pub = " ".join((box["keydir"] / "id_ed25519.pub").read_text().split()[:2])
    lines = box["keys"].read_text().splitlines()
    assert lines == [
        'restrict,command="/usr/local/libexec/kit-relay errors",'
        f'from="172.16.0.0/12" {pub} errors-relay@error-door'
    ]
    assert stat.S_IMODE(box["keys"].stat().st_mode) == 0o600

    # Re-running keeps the key and appends nothing.
    again = run(box["env"])
    assert again.returncode == 0, again.stderr
    assert "already authorized" in again.stdout
    assert box["keys"].read_text().splitlines() == lines
    assert " ".join((box["keydir"] / "id_ed25519.pub").read_text().split()[:2]) == pub


def test_install_appends_to_existing_authorized_keys_and_never_prints_the_key(box):
    box["keys"].parent.mkdir(parents=True)
    box["keys"].write_text("ssh-ed25519 AAAAexisting other@host\n")
    result = run(box["env"])
    assert result.returncode == 0, result.stderr
    lines = box["keys"].read_text().splitlines()
    assert lines[0] == "ssh-ed25519 AAAAexisting other@host"
    assert len(lines) == 2 and "kit-relay errors" in lines[1]
    private = (box["keydir"] / "id_ed25519").read_text()
    body = "".join(private.splitlines()[1:-1])
    assert body and body not in result.stdout + result.stderr


def test_install_refuses_without_an_admin_user(box):
    env = {k: v for k, v in box["env"].items() if k != "ADMIN_USER"}
    result = run(env)
    assert result.returncode != 0
    assert "ADMIN_USER" in result.stderr
    assert not box["keydir"].exists()


def test_install_refuses_a_public_key_that_is_not_one_ed25519_key(box):
    # The door's uid owns the directory, so a re-run must not carry extra
    # lines from id_ed25519.pub into authorized_keys as unrestricted keys.
    assert run(box["env"]).returncode == 0
    box["keys"].unlink()
    pub = box["keydir"] / "id_ed25519.pub"
    box["keydir"].chmod(0o700)
    pub.chmod(0o644)
    pub.write_text(pub.read_text() + "ssh-ed25519 AAAAplanted planted@host\n")
    result = run(box["env"])
    assert result.returncode != 0
    assert "not one ed25519 public key" in result.stderr
    assert not box["keys"].exists()


def door_volumes():
    """error-door's short-syntax volumes as (source, target, mode)."""
    service = yaml.safe_load(COMPOSE.read_text())["services"]["error-door"]
    for spec in service["volumes"]:
        source, target, *mode = re.sub(r"\$\{\w+:-([^}]*)\}", r"\1", spec).rsplit(
            ":", 2 if spec.endswith((":ro", ":rw")) else 1
        )
        yield source, target, (mode or ["rw"])[0]


def test_error_door_mounts_the_installed_directory_read_only_at_the_relay_path(
    box,
):
    assert run(box["env"]).returncode == 0
    [(source, mode)] = [
        (source, mode)
        for source, target, mode in door_volumes()
        if target == "/run/lifekit/errors-relay"
    ]
    assert mode == "ro"
    assert box["root"] / source.lstrip("/") == box["keydir"]
