"""scripts/lib/pin-host-key.sh: the pinned known_hosts of learnharness-sync.

Bug fixed: re-running install-learnharness-sync.sh while the PC was off emptied
the sync's known_hosts (the scan was redirected straight into it), so the pull
failed host-key checking once the PC was back. A PC that is off is ssh-keyscan
exiting 1 with nothing on stdout, read from the real PC while it was off.
"""

import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PIN = REPO / "scripts/lib/pin-host-key.sh"


def scan_of_fresh_key(tmp_path, host, name):
    """What ssh-keyscan 10.0 prints for `host` holding a freshly made key."""
    key = tmp_path / name
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", str(key)],
        check=True,
    )
    pub = " ".join(Path(f"{key}.pub").read_text().split()[:2])
    return f"# {host}:22 SSH-2.0-OpenSSH_10.0p2 Debian-7\n{host} {pub}\n"


def pin(host, known_hosts, env=None):
    return subprocess.run(
        ["bash", str(PIN), host, str(known_hosts)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_rerun_while_the_host_is_off_keeps_the_pinned_key(tmp_path):
    keydir = tmp_path / "learnharness-sync"
    keydir.mkdir(mode=0o700)
    known_hosts = keydir / "known_hosts"
    # .invalid never resolves (RFC 6761): the real ssh-keyscan finds no host,
    # exits 1 and prints nothing on stdout, as it does for the PC while it is off.
    pinned = scan_of_fresh_key(tmp_path, "pc.invalid", "pc_key")
    known_hosts.write_text(pinned)

    r = pin("pc.invalid", known_hosts)

    assert known_hosts.read_text() == pinned
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in keydir.iterdir()) == ["known_hosts"]


def test_a_run_while_the_host_answers_pins_the_scanned_key(tmp_path):
    keydir = tmp_path / "learnharness-sync"
    keydir.mkdir(mode=0o700)
    known_hosts = keydir / "known_hosts"
    known_hosts.write_text(scan_of_fresh_key(tmp_path, "pc", "old_key"))
    answer = scan_of_fresh_key(tmp_path, "pc", "new_key")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "answer").write_text(answer)
    stand_in = bin_dir / "ssh-keyscan"
    stand_in.write_text(f"#!/bin/sh\ncat '{tmp_path / 'answer'}'\n")
    stand_in.chmod(0o755)

    r = pin(
        "pc", known_hosts, env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    )

    assert known_hosts.read_text() == answer
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in keydir.iterdir()) == ["known_hosts"]
