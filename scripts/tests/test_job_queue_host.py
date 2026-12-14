"""One jobq on the host and in the gateway: a queue shared with the lifekit
group, the host's `jobq` command and the gateway's mount of the same path."""

import json
import os
import stat
import subprocess
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
JOBQ = REPO / "skills/job-queue/jobq.py"
INSTALLER = REPO / "skills/job-queue/install-jobq-host.sh"
QUEUE = "/var/lib/lifekit/job-queue"


def _mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


def _install(root: Path) -> Path:
    subprocess.run(
        ["bash", str(INSTALLER)],
        env={**os.environ, "INSTALL_ROOT": str(root)},
        check=True,
    )
    return root / "usr/local/bin/jobq"


def _run(jobq: Path, queue: Path, *args: str):
    return subprocess.run(
        [str(jobq), *args],
        env={**os.environ, "JOBQ_DIR": str(queue)},
        capture_output=True,
        text=True,
    )


def test_bootstrap_creates_a_group_shared_queue():
    lines = (REPO / "scripts/bootstrap-vps.sh").read_text().splitlines()
    for want in (
        f'install -d -o "$LIFEKIT_USER" -g "$LIFEKIT_USER" -m 2770 {QUEUE}',
        f'sudo -u "$LIFEKIT_USER" touch {QUEUE}/jobq.db {QUEUE}/.lock',
        f'sudo -u "$LIFEKIT_USER" chmod 0660 {QUEUE}/jobq.db {QUEUE}/.lock',
        'bash "$REPO_DIR/skills/job-queue/install-jobq-host.sh"',
    ):
        assert want in lines


def test_the_installed_command_shares_a_group_queue(tmp_path):
    jobq = _install(tmp_path / "root")
    queue = tmp_path / "queue"
    queue.mkdir()
    queue.chmod(0o2770)
    r = _run(
        jobq, queue, "enqueue", "idea", "a1", "--origin", "o", "--owner", "w",
        "--class", "dev", "--acceptance", "x",
    )  # fmt: skip
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["id"] == "idea-a1"
    assert _mode(queue) == 0o2770
    for name in ("jobq.db", ".lock"):
        assert _mode(queue / name) == 0o660


def test_the_installed_command_leaves_runs_to_the_gateway(tmp_path):
    jobq = _install(tmp_path / "root")
    for verb in ("next", "output", "runner", "launcher", "launcher-status"):
        r = _run(jobq, tmp_path / "queue", verb)
        assert r.returncode == 2 and "only in the gateway" in r.stderr
    assert not (tmp_path / "queue").exists()


def test_the_installed_command_defaults_to_the_host_queue(tmp_path):
    jobq = _install(tmp_path / "root")
    assert f'JOBQ_DIR="${{JOBQ_DIR:-{QUEUE}}}"' in jobq.read_text()
    assert str(JOBQ) in jobq.read_text()


def test_the_gateway_mounts_the_queue_at_the_host_path():
    compose = yaml.safe_load((REPO / "compose/openclaw/docker-compose.yml").read_text())
    gateway = compose["services"]["openclaw-gateway"]
    assert gateway["environment"]["JOBQ_DIR"] == QUEUE
    assert (
        f"${{LIFEKIT_STATE_DIR_HOST:-/var/lib/lifekit}}/job-queue:{QUEUE}"
        in (gateway["volumes"])
    )
