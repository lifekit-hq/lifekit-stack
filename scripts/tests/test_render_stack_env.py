"""scripts/secrets/render-stack-env.sh: one env file per reader.

Intents: the owner's ask that the render takes the operator key from
SOPS_AGE_KEY inside an approved Infinitary Secrets run; and one env file per
compose project in place of the one shared stack.env, the last gap the
deploy-split plan names against the ecosystem decoupling page. Throwaway age
keys, a fixture master file and a fixture routing of real key names only;
`sudo` is a wrapper on PATH that logs what it was asked and whether it could
see the key.
"""

from __future__ import annotations

import json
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
    needs_tools("sops", "age-keygen", "git"),
    pytest.mark.skipif(os.geteuid() == 0, reason="needs an unprivileged user"),
]

MASTER = (
    "OPENCLAW_TZ=Etc/UTC\n"
    "LOGTO_DB_PASSWORD=fixture-db-password\n"
    "GRAFANA_PORT=3000\n"
    "REMINDER_BOT_TOKEN=fixture-bot-token\n"
    "OPENCLAW_IMAGE=fixture-image\n"
    "PARKED_BINANCE_API_KEY=fixture-parked\n"
    "GITHUB_APP_PRIVATE_KEY=fixture-app-key\n"
)
# GRAFANA_PORT has no line; MEMORY_MCP_TOKEN is routed but not in the master
# file; GITHUB_APP_PRIVATE_KEY is routed, and must still never be written.
ROUTES = (
    "# fixture routing\n"
    "OPENCLAW_TZ compose openclaw identity\n"
    "LOGTO_DB_PASSWORD identity\n"
    "REMINDER_BOT_TOKEN reminder-bot\n"
    "MEMORY_MCP_TOKEN memory-mcp\n"
    "GITHUB_APP_PRIVATE_KEY openclaw\n"
    "OPENCLAW_IMAGE -\n"
)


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
    enc = subprocess.run(
        ["sops", "-e", "--age", pub, "--input-type", "dotenv"]
        + ["--output-type", "dotenv", "/dev/stdin"],
        cwd=checkout,
        input=MASTER,
        text=True,
        capture_output=True,
        check=True,
    )
    (checkout / "secrets/lifekit.env.sops").write_text(enc.stdout)
    (checkout / "scripts/secrets").mkdir(parents=True)
    (checkout / "scripts/lib").mkdir()
    shutil.copy(REPO / "scripts/sops-one-key.sh", checkout / "scripts")
    shutil.copy(REPO / "scripts/lib/install-stamp.sh", checkout / "scripts/lib")
    (checkout / "scripts/secrets/env-files.txt").write_text(ROUTES)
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

    return SimpleNamespace(
        root=tmp_path, checkout=checkout, home=home, out=out, run=run
    )


def env_files(out: Path) -> dict[str, str]:
    return {p.name: p.read_text() for p in sorted((out / "env").iterdir())}


def test_each_reader_gets_only_its_keys_and_never_parked_or_the_app_key(box):
    p = box.run()
    assert p.returncode == 0, p.stderr
    assert env_files(box.out) == {
        "compose.env": "OPENCLAW_TZ=Etc/UTC\n",
        "identity.env": "OPENCLAW_TZ=Etc/UTC\nLOGTO_DB_PASSWORD=fixture-db-password\n",
        # Routed, but absent from the master file: still a file, so an
        # `--env-file` pointing at it resolves.
        "memory-mcp.env": "",
        "openclaw.env": "OPENCLAW_TZ=Etc/UTC\n",
        "reminder-bot.env": "REMINDER_BOT_TOKEN=fixture-bot-token\n",
    }
    assert (box.out / "env").stat().st_mode & 0o777 == 0o750
    for f in (box.out / "env").iterdir():
        assert f.stat().st_mode & 0o777 == 0o640, f.name
    assert (
        "not in scripts/secrets/env-files.txt, so written to no env file: GRAFANA_PORT"
        in p.stderr
    )
    assert "fixture-" not in p.stdout + p.stderr


def test_the_shared_stack_env_and_unrouted_files_are_removed(box):
    (box.out / "env").mkdir(parents=True)
    (box.out / "stack.env").write_text("OPENCLAW_TZ=Etc/UTC\n")
    (box.out / "env/old-project.env").write_text("OPENCLAW_TZ=Etc/UTC\n")
    (box.out / "openclaw-sso-rollback.json").write_text("{}\n")
    p = box.run()
    assert p.returncode == 0, p.stderr
    assert not (box.out / "stack.env").exists()
    assert "old-project.env" not in env_files(box.out)
    # Other files in the secrets folder are not the render's.
    assert (box.out / "openclaw-sso-rollback.json").read_text() == "{}\n"


def test_a_wrong_key_leaves_every_file_as_it_was(box):
    """Also with a key file at sops's default place that does open the file."""
    default = box.home / ".config/sops/age"
    default.mkdir(parents=True)
    shutil.copy(box.root / "key.txt", default / "keys.txt")
    (box.out / "env").mkdir(parents=True)
    (box.out / "stack.env").write_text("GRAFANA_PORT=3000\n")
    (box.out / "env/identity.env").write_text("OPENCLAW_TZ=Etc/UTC\n")
    p = box.run("other.txt")
    assert p.returncode != 0
    assert "did not decrypt" in p.stderr
    assert (box.out / "stack.env").read_text() == "GRAFANA_PORT=3000\n"
    assert env_files(box.out) == {"identity.env": "OPENCLAW_TZ=Etc/UTC\n"}


def test_a_bad_env_file_name_writes_nothing(box):
    (box.checkout / "scripts/secrets/env-files.txt").write_text(
        ROUTES + "LOGTO_DB_PASSWORD ../identity\n"
    )
    p = box.run()
    assert p.returncode != 0
    assert "not an env file name" in p.stderr
    assert not box.out.exists()


def test_only_install_remove_and_stamp_go_through_sudo_and_sudo_gets_no_key(box):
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
        p = box.run(
            PATH=f"{bindir}:{os.environ['PATH']}",
            LIFEKIT_INSTALLED_DIR=str(box.root / "installed"),
        )
    finally:
        box.out.chmod(0o755)
    assert p.returncode == 0, p.stderr
    install = "key= -n install -o root -g lifekit -m 0640"
    assert log.read_text().splitlines() == [
        f"key= -n install -d -o root -g lifekit -m 0750 {box.out}",
        f"key= -n install -d -o root -g lifekit -m 0750 {box.out}/env",
        f"{install} /dev/stdin {box.out}/env/compose.env",
        f"{install} /dev/stdin {box.out}/env/openclaw.env",
        f"{install} /dev/stdin {box.out}/env/identity.env",
        f"{install} /dev/stdin {box.out}/env/reminder-bot.env",
        f"{install} /dev/null {box.out}/env/memory-mcp.env",
        f"key= -n bash {box.checkout}/scripts/lib/install-stamp.sh secrets-render",
    ]


def git_checkout(box) -> str:
    def git(*args):
        return subprocess.run(
            ["git", "-C", str(box.checkout), *args],
            env={
                "PATH": os.environ["PATH"],
                "HOME": str(box.home),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": "fixture",
                "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                "GIT_COMMITTER_NAME": "fixture",
                "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
            },
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()

    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "fixture")
    return git("rev-parse", "HEAD")


def test_a_render_stamps_secrets_render_so_the_deploy_stops_asking(box):
    head = git_checkout(box)
    stamps = box.root / "installed"
    p = box.run(LIFEKIT_INSTALLED_DIR=str(stamps))
    assert p.returncode == 0, p.stderr
    assert json.loads((stamps / "secrets-render").read_text())["commit"] == head


def test_a_dry_run_into_a_scratch_folder_stamps_nothing(box):
    git_checkout(box)
    # Where a stamp would land with no LIFEKIT_INSTALLED_DIR, kept off the host.
    root = box.root / "root"
    p = box.run(INSTALL_ROOT=str(root))
    assert p.returncode == 0, p.stderr
    assert not (root / "var/lib/lifekit/installed/secrets-render").exists()
