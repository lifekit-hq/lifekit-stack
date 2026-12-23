"""scripts/secrets/render-stack-env.sh with the age key in SOPS_AGE_KEY.

Intent: the owner's ask that the render takes the operator key from
SOPS_AGE_KEY inside an approved Infinitary Secrets run. Throwaway age keys and
a fixture master file only; `sudo` is a wrapper on PATH that logs what it was
asked and whether it could see the key.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from ci_tools import needs_tools

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/secrets/render-stack-env.sh"

pytestmark = [
    needs_tools("sops", "age-keygen"),
    pytest.mark.skipif(os.geteuid() == 0, reason="needs an unprivileged user"),
]


def keygen(path: Path) -> str:
    out = subprocess.run(
        ["age-keygen", "-o", str(path)], text=True, capture_output=True, check=True
    )
    return (out.stderr + out.stdout).split("Public key:")[1].split()[0]


@pytest.fixture
def box(tmp_path):
    pub = keygen(tmp_path / "key.txt")
    keygen(tmp_path / "other.txt")
    checkout = tmp_path / "checkout"
    (checkout / "secrets").mkdir(parents=True)
    plain = (
        "GRAFANA_PORT=3000\n"
        "LOGTO_DB_PASSWORD=fixture-db-password\n"
        "PARKED_BINANCE_API_KEY=fixture-parked\n"
        "GITHUB_APP_PRIVATE_KEY=fixture-app-key\n"
    )
    enc = subprocess.run(
        ["sops", "-e", "--age", pub, "--input-type", "dotenv"]
        + ["--output-type", "dotenv", "/dev/stdin"],
        cwd=checkout,
        input=plain,
        text=True,
        capture_output=True,
        check=True,
    )
    (checkout / "secrets/lifekit.env.sops").write_text(enc.stdout)
    (checkout / "scripts").mkdir()
    shutil.copy(REPO / "scripts/sops-one-key.sh", checkout / "scripts")
    # An approved run starts a user-writable script from a private copy.
    private = tmp_path / "private-run" / "a" / "b"
    private.mkdir(parents=True)
    script = private / SCRIPT.name
    shutil.copy(SCRIPT, script)
    home = tmp_path / "home"
    home.mkdir()
    out = tmp_path / "out"

    def run(key_file="key.txt", **extra):
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(home),
            "LIFEKIT_SECRETS_DIR": str(out),
            "SOPS_AGE_KEY": (tmp_path / key_file).read_text(),
            **extra,
        }
        return subprocess.run(
            ["bash", str(script)],
            cwd=checkout,
            env=env,
            stdin=subprocess.DEVNULL,
            text=True,
            capture_output=True,
        )

    return SimpleNamespace(root=tmp_path, home=home, out=out, run=run)


def test_renders_from_a_copy_of_the_script_without_parked_or_the_app_key(box):
    p = box.run()
    assert p.returncode == 0, p.stderr
    env_file = box.out / "stack.env"
    assert env_file.read_text() == (
        "GRAFANA_PORT=3000\nLOGTO_DB_PASSWORD=fixture-db-password\n"
    )
    assert env_file.stat().st_mode & 0o777 == 0o640
    assert "fixture-" not in p.stdout + p.stderr


def test_a_wrong_key_leaves_stack_env_as_it_was(box):
    """Also with a key file at sops's default place that does open the file."""
    default = box.home / ".config/sops/age"
    default.mkdir(parents=True)
    shutil.copy(box.root / "key.txt", default / "keys.txt")
    box.out.mkdir()
    env_file = box.out / "stack.env"
    env_file.write_text("GRAFANA_PORT=3000\n")
    p = box.run("other.txt")
    assert p.returncode != 0
    assert "did not decrypt" in p.stderr
    assert env_file.read_text() == "GRAFANA_PORT=3000\n"


def test_only_the_install_goes_through_sudo_and_sudo_gets_no_key(box):
    box.out.mkdir()
    box.out.chmod(0o555)
    bindir = box.root / "bin"
    bindir.mkdir()
    log = box.root / "sudo.log"
    stub = bindir / "sudo"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "key=%s %s\\n" "${{SOPS_AGE_KEY:+seen}}" "$*" >>"{log}"\n'
        "cat >/dev/null 2>&1 || true\n"
    )
    stub.chmod(0o755)
    try:
        p = box.run(PATH=f"{bindir}:{os.environ['PATH']}")
    finally:
        box.out.chmod(0o755)
    assert p.returncode == 0, p.stderr
    assert log.read_text().splitlines() == [
        f"key= -n install -d -o root -g lifekit -m 0750 {box.out}",
        f"key= -n install -o root -g lifekit -m 0640 /dev/stdin {box.out}/stack.env",
    ]
