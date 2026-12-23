"""scripts/sops-one-key.sh runs sops with only the named age key.

Intent: BACK-9 - a deploy that names its own age key must not open a file
through the owner's key at sops's default location. Real sops and age-keygen
(the CI-pinned ones); throwaway keys only.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from ci_tools import needs_tools

REPO = Path(__file__).resolve().parents[2]
HELPER = REPO / "scripts/sops-one-key.sh"

pytestmark = needs_tools("sops", "age-keygen")


def keygen(path: Path) -> str:
    out = subprocess.run(
        ["age-keygen", "-o", str(path)], text=True, capture_output=True, check=True
    )
    return (out.stderr + out.stdout).split("Public key:")[1].split()[0]


@pytest.fixture
def box(tmp_path):
    """A file only the owner's key opens; the owner's key sits at the default place."""
    owner_pub = keygen(tmp_path / "owner.txt")
    keygen(tmp_path / "own.txt")
    home = tmp_path / "home"
    (home / ".config/sops/age").mkdir(parents=True)
    shutil.copy(tmp_path / "owner.txt", home / ".config/sops/age/keys.txt")
    enc = subprocess.run(
        ["sops", "-e", "--age", owner_pub, "--input-type", "dotenv"]
        + ["--output-type", "dotenv", "/dev/stdin"],
        cwd=tmp_path,
        input="NAME=fixture-value\n",
        text=True,
        capture_output=True,
        check=True,
    )
    sealed = tmp_path / "file.env.sops"
    sealed.write_text(enc.stdout)

    def run(*args, key=None, **extra):
        env = {"PATH": os.environ["PATH"], "HOME": str(home), **extra}
        if key:
            env["SOPS_AGE_KEY"] = (tmp_path / key).read_text()
        return subprocess.run(
            ["bash", str(HELPER), *args, "-d", "--input-type", "dotenv"]
            + ["--output-type", "dotenv", str(sealed)],
            env=env,
            text=True,
            capture_output=True,
        )

    run.root = tmp_path
    return run


def test_plain_sops_opens_the_file_through_the_default_key(box):
    """The decoy works: this is what the helper must not allow."""
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(box.root / "home"),
        "SOPS_AGE_KEY": (box.root / "own.txt").read_text(),
    }
    p = subprocess.run(
        ["sops", "-d", "--input-type", "dotenv", "--output-type", "dotenv"]
        + [str(box.root / "file.env.sops")],
        env=env,
        text=True,
        capture_output=True,
    )
    assert p.stdout == "NAME=fixture-value\n"


def test_a_named_key_that_does_not_open_the_file_fails_despite_the_default_key(box):
    p = box(key="own.txt")
    assert p.returncode != 0
    assert "fixture-value" not in p.stdout


def test_the_named_key_that_opens_the_file_works(box):
    p = box(key="owner.txt")
    assert p.returncode == 0, p.stderr
    assert p.stdout == "NAME=fixture-value\n"


def test_a_named_key_file_is_the_only_one_and_other_sources_are_dropped(box):
    decoy = (box.root / "owner.txt").read_text()
    p = box(
        "--key-file",
        str(box.root / "own.txt"),
        SOPS_AGE_KEY=decoy,
        SOPS_AGE_KEY_CMD=f"printf %s '{decoy}'",
    )
    assert p.returncode != 0
    assert "fixture-value" not in p.stdout


def test_no_named_key_is_refused_with_the_default_key_in_place(box):
    p = box()
    assert p.returncode == 65
    assert "fixture-value" not in p.stdout
