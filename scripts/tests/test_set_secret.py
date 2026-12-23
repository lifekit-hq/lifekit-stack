"""scripts/set-secret.sh: one command puts a secret value in place.

Throwaway age key, fixture repo and fixture sops file only; no real secret is
read. `sops` and `gh` are wrappers on PATH that log their argv, so the tests can
assert the value is never in an argument, in any output, or in any file other
than the encrypted one.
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
SCRIPT = REPO / "scripts/set-secret.sh"
VALUE = "sk-ant-TESTVALUE-0123456789abcdef"
OLD = "old-placeholder-value"

pytestmark = needs_tools("sops", "age-keygen", "git")


def run(cmd, cwd, env=None, **kw):
    return subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True, **kw)


@pytest.fixture
def box(tmp_path):
    key = tmp_path / "key.txt"
    gen = run(["age-keygen", "-o", str(key)], tmp_path)
    pub = (gen.stderr + gen.stdout).split("Public key:")[1].split()[0]
    bare = tmp_path / "origin.git"
    work = tmp_path / "work"
    run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], tmp_path)
    work.mkdir()
    (work / "secrets").mkdir()
    (work / ".sops.yaml").write_text(
        "creation_rules:\n"
        "  - path_regex: secrets/lifekit-gateway\\.env\\.sops$\n"
        f"    age: {pub}\n"
        "  - path_regex: secrets/lifekit\\.env\\.sops$\n"
        f"    age: {pub}\n"
    )
    plain = f"ANTHROPIC_API_KEY={OLD}\nOTHER_TOKEN=keep-me\n"
    env = {**os.environ, "SOPS_AGE_KEY_FILE": str(key)}
    for name in ("lifekit-gateway", "lifekit"):
        enc = run(
            [
                "sops",
                "-e",
                "--config",
                str(work / ".sops.yaml"),
                "--filename-override",
                f"secrets/{name}.env.sops",
                "--input-type",
                "dotenv",
                "--output-type",
                "dotenv",
                "/dev/stdin",
            ],
            work,
            env,
            input=plain,
        )
        assert enc.returncode == 0, enc.stderr
        (work / "secrets" / f"{name}.env.sops").write_text(enc.stdout)
    for c in (
        ["init", "-q", "-b", "main"],
        ["config", "user.email", "t@example.invalid"],
        ["config", "user.name", "t"],
        ["add", "-A"],
        ["commit", "-q", "-m", "init"],
        ["remote", "add", "origin", str(bare)],
        ["push", "-q", "origin", "main"],
    ):
        assert run(["git", *c], work).returncode == 0
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "argv.log"
    real_sops = shutil.which("sops")
    (bindir / "sops").write_text(
        f'#!/usr/bin/env bash\nprintf "sops %s\\n" "$*" >>"{log}"\nexec "{real_sops}" "$@"\n'
    )
    (bindir / "gh").write_text(
        f'#!/usr/bin/env bash\nprintf "gh %s\\n" "$*" >>"{log}"\n'
        '[[ "$1 $2" == "pr create" ]] && echo https://example.invalid/pull/1\nexit 0\n'
    )
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    for f in bindir.iterdir():
        f.chmod(0o755)
    env.update(
        PATH=f"{bindir}:{os.environ['PATH']}",
        SET_SECRET_ROOT=str(work),
        SET_SECRET_TEST_CMD="true",
        TMPDIR=str(scratch),
    )
    return SimpleBox(tmp_path, work, env, log, scratch)


class SimpleBox:
    def __init__(self, root, work, env, log, scratch):
        self.root, self.work, self.env, self.log, self.scratch = (
            root,
            work,
            env,
            log,
            scratch,
        )

    def decrypt(self, ref_file):
        d = run(
            [
                "sops",
                "-d",
                "--input-type",
                "dotenv",
                "--output-type",
                "dotenv",
                str(ref_file),
            ],
            self.work,
            self.env,
        )
        assert d.returncode == 0, d.stderr
        return d.stdout


def files_with_value(roots, skip):
    hits = []
    for root in roots:
        for p in Path(root).rglob("*"):
            if p.is_file() and p not in skip and VALUE.encode() in p.read_bytes():
                hits.append(p)
    return hits


def test_stdin_puts_value_in_place_and_never_leaks(box):
    p = run(
        [str(SCRIPT), "gateway", "ANTHROPIC_API_KEY"],
        box.work,
        box.env,
        input=VALUE + "\n",
    )
    assert p.returncode == 0, p.stderr
    assert VALUE not in p.stdout + p.stderr
    assert VALUE not in box.log.read_text()
    # Intent: a red PR never merges (AGENTS.md) and CI has not run when the PR
    # opens, so the script stops there and names the merge as the next step.
    # Only a merge running a destructive migration waits for the owner's click
    # (AGENTS.md), so the script must not say a secrets change does.
    assert "gh pr create" in box.log.read_text()
    assert "gh pr merge" not in box.log.read_text()
    assert "Merge it once CI is green; this script never merges." in p.stdout
    assert "owner's click" not in p.stdout
    assert "openclaw secrets reload" in p.stdout and "auth-mode.sh probe" in p.stdout
    # the value is in the encrypted file on the new branch, and nowhere else
    branch = run(["git", "branch", "--show-current"], box.work).stdout.strip()
    assert branch.startswith("chore/rotate-anthropic-api-key-")
    enc = box.work / "secrets/lifekit-gateway.env.sops"
    assert VALUE not in enc.read_text()
    dec = box.decrypt(enc)
    assert f"ANTHROPIC_API_KEY={VALUE}" in dec and "OTHER_TOKEN=keep-me" in dec
    assert OLD not in dec
    assert files_with_value([box.root], skip=set()) == []
    # not in the commit, nor in git's object store as plaintext
    show = run(["git", "log", "-p", "-1"], box.work).stdout
    assert VALUE not in show
    status = run(["git", "status", "--porcelain"], box.work).stdout
    assert status == ""


def test_master_class_uses_master_file(box):
    p = run(
        [str(SCRIPT), "master", "ANTHROPIC_API_KEY"], box.work, box.env, input=VALUE
    )
    assert p.returncode == 0, p.stderr
    assert f"ANTHROPIC_API_KEY={VALUE}" in box.decrypt(
        box.work / "secrets/lifekit.env.sops"
    )
    assert "auth-mode.sh probe" not in p.stdout
    # the render step is manual; the closing text must name it
    assert "sudo bash scripts/secrets/render-stack-env.sh" in p.stdout
    assert "nothing for you to run" not in p.stdout


@pytest.mark.parametrize(
    "args,stdin",
    [
        (["bogus", "ANTHROPIC_API_KEY"], VALUE),
        (["gateway", "NOT_A_KEY"], VALUE),
        (["gateway", "ANTHROPIC_API_KEY"], ""),
        (["gateway", "ANTHROPIC_API_KEY"], VALUE + "\nsecond-line"),
    ],
)
def test_refusals_leave_the_file_alone_and_leak_nothing(box, args, stdin):
    enc = box.work / "secrets/lifekit-gateway.env.sops"
    before = enc.read_text()
    p = run([str(SCRIPT), *args], box.work, box.env, input=stdin)
    assert p.returncode != 0
    assert VALUE not in p.stdout + p.stderr
    assert enc.read_text() == before
    assert "pr create" not in (box.log.read_text() if box.log.exists() else "")


def test_dirty_tree_is_refused(box):
    (box.work / "stray.txt").write_text("x")
    p = run(
        [str(SCRIPT), "gateway", "ANTHROPIC_API_KEY"], box.work, box.env, input=VALUE
    )
    assert p.returncode != 0 and "not clean" in p.stderr


def test_failing_tests_stop_before_commit(box):
    env = {**box.env, "SET_SECRET_TEST_CMD": "false"}
    p = run([str(SCRIPT), "gateway", "ANTHROPIC_API_KEY"], box.work, env, input=VALUE)
    assert p.returncode != 0
    assert "pr create" not in box.log.read_text()
    assert VALUE not in p.stdout + p.stderr


def test_hidden_prompt_reads_without_echo_and_leaks_nothing(box):
    import pty
    import select
    import signal
    import time

    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(box.work)
        os.execve(str(SCRIPT), [str(SCRIPT), "gateway", "ANTHROPIC_API_KEY"], box.env)
    out = b""
    sent = False
    deadline = time.time() + 60
    while time.time() < deadline:
        r, _, _ = select.select([fd], [], [], 1)
        if r:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
        if not sent and b"(hidden): " in out:
            os.write(fd, VALUE.encode() + b"\n")
            sent = True
    if time.time() >= deadline:
        os.kill(pid, signal.SIGKILL)
    _, status = os.waitpid(pid, 0)
    os.close(fd)
    text = out.decode(errors="replace")
    assert sent, text
    assert os.waitstatus_to_exitcode(status) == 0, text
    # no echo: the terminal output never carries the typed value
    assert VALUE not in text
    assert VALUE not in box.log.read_text()
    enc = box.work / "secrets/lifekit-gateway.env.sops"
    assert f"ANTHROPIC_API_KEY={VALUE}" in box.decrypt(enc)
    assert files_with_value([box.root], skip=set()) == []
    assert VALUE not in run(["git", "log", "-p", "-1"], box.work).stdout


# Intent for the tests below: the owner's ask that a new value reaches the two
# SOPS files through an approved Infinitary Secrets run, which hands the program
# the age key in SOPS_AGE_KEY and each value in the variable of its name, and
# that no agent sees a value.

GATEWAY = "secrets/lifekit-gateway.env.sops"


def from_env(box, *args, key=None, **values):
    env = {k: v for k, v in box.env.items() if k != "SOPS_AGE_KEY_FILE"}
    env["SOPS_AGE_KEY"] = (box.root / "key.txt").read_text() if key is None else key
    env.pop("SET_SECRET_ROOT")
    return run(["bash", str(SCRIPT), *args], box.work, {**env, **values})


def test_publish_rewrites_the_named_entry_and_touches_nothing_else(box):
    p = from_env(
        box, "--publish", "gateway", "ANTHROPIC_API_KEY", ANTHROPIC_API_KEY=VALUE
    )
    assert p.returncode == 0, p.stderr
    assert box.decrypt(box.work / GATEWAY) == (
        f"ANTHROPIC_API_KEY={VALUE}\nOTHER_TOKEN=keep-me\n"
    )
    assert VALUE not in p.stdout + p.stderr
    log = box.log.read_text()
    assert VALUE not in log and "AGE-SECRET-KEY" not in log
    assert "gh " not in log
    assert files_with_value([box.root], skip=set()) == []
    status = run(["git", "status", "--porcelain", "--", "secrets"], box.work).stdout
    assert status == f" M {GATEWAY}\n"
    assert run(["git", "branch", "--show-current"], box.work).stdout == "main\n"


def test_publish_writes_a_pair_in_one_run(box):
    p = from_env(
        box,
        "--publish",
        "master",
        "ANTHROPIC_API_KEY",
        "OTHER_TOKEN",
        ANTHROPIC_API_KEY=VALUE,
        OTHER_TOKEN="second-new-value",
    )
    assert p.returncode == 0, p.stderr
    assert box.decrypt(box.work / "secrets/lifekit.env.sops") == (
        f"ANTHROPIC_API_KEY={VALUE}\nOTHER_TOKEN=second-new-value\n"
    )


def test_publish_adds_a_new_name_only_with_add(box):
    enc = box.work / GATEWAY
    before = enc.read_bytes()
    p = from_env(box, "--publish", "gateway", "WGER_API_TOKEN", WGER_API_TOKEN=VALUE)
    assert p.returncode == 13 and enc.read_bytes() == before
    p = from_env(
        box, "--publish", "gateway", "--add", "WGER_API_TOKEN", WGER_API_TOKEN=VALUE
    )
    assert p.returncode == 0, p.stderr
    assert box.decrypt(enc) == (
        f"ANTHROPIC_API_KEY={OLD}\nOTHER_TOKEN=keep-me\nWGER_API_TOKEN={VALUE}\n"
    )


@pytest.mark.parametrize("mode", ["--publish", "--check"])
def test_a_wrong_key_is_refused_though_a_key_file_at_the_default_place_opens_the_file(
    box, mode
):
    home = box.root / "home"
    default = home / ".config/sops/age"
    default.mkdir(parents=True)
    shutil.copy(box.root / "key.txt", default / "keys.txt")
    other = box.root / "other.txt"
    assert run(["age-keygen", "-o", str(other)], box.root).returncode == 0
    box.env.pop("XDG_CONFIG_HOME", None)
    box.env["HOME"] = str(home)
    enc = box.work / GATEWAY
    before = enc.read_bytes()
    p = from_env(
        box,
        mode,
        "gateway",
        "ANTHROPIC_API_KEY",
        key=other.read_text(),
        ANTHROPIC_API_KEY=OLD,
    )
    assert p.returncode == 14, p.stderr
    assert enc.read_bytes() == before


@pytest.mark.parametrize(
    "key,values,code",
    [
        ("", {"ANTHROPIC_API_KEY": VALUE}, 10),
        (None, {}, 11),
        (None, {"ANTHROPIC_API_KEY": ""}, 11),
        (None, {"ANTHROPIC_API_KEY": VALUE + "\nsecond-line"}, 12),
    ],
)
def test_publish_refusals_leave_the_file_alone(box, key, values, code):
    enc = box.work / GATEWAY
    before = enc.read_bytes()
    box.env.pop("ANTHROPIC_API_KEY", None)
    p = from_env(box, "--publish", "gateway", "ANTHROPIC_API_KEY", key=key, **values)
    assert p.returncode == code, p.stderr
    assert enc.read_bytes() == before
    assert VALUE not in p.stdout + p.stderr


def test_publish_does_not_write_a_file_its_key_could_not_open_again(box):
    other = box.root / "other.txt"
    gen = run(["age-keygen", "-o", str(other)], box.root)
    pub = (gen.stderr + gen.stdout).split("Public key:")[1].split()[0]
    (box.work / ".sops.yaml").write_text(f"creation_rules:\n  - age: {pub}\n")
    enc = box.work / GATEWAY
    before = enc.read_bytes()
    p = from_env(
        box, "--publish", "gateway", "ANTHROPIC_API_KEY", ANTHROPIC_API_KEY=VALUE
    )
    assert p.returncode == 15, p.stderr
    assert enc.read_bytes() == before


def test_publish_outside_a_checkout_is_refused(box):
    env = {
        **box.env,
        "SOPS_AGE_KEY": (box.root / "key.txt").read_text(),
        "ANTHROPIC_API_KEY": VALUE,
    }
    env.pop("SET_SECRET_ROOT")
    p = run(
        ["bash", str(SCRIPT), "--publish", "gateway", "ANTHROPIC_API_KEY"],
        box.scratch,
        env,
    )
    assert p.returncode == 16, p.stderr


def test_publish_works_from_a_copy_of_the_script(box):
    # An approved run starts a user-writable script from a private copy.
    copy = box.scratch / "set-secret.sh"
    shutil.copy(SCRIPT, copy)
    (box.work / "scripts").mkdir()
    shutil.copy(SCRIPT.parent / "sops-one-key.sh", box.work / "scripts")
    env = {
        **box.env,
        "SOPS_AGE_KEY": (box.root / "key.txt").read_text(),
        "ANTHROPIC_API_KEY": VALUE,
    }
    env.pop("SET_SECRET_ROOT")
    env.pop("SOPS_AGE_KEY_FILE")
    p = run(
        ["bash", str(copy), "--publish", "gateway", "ANTHROPIC_API_KEY"], box.work, env
    )
    assert p.returncode == 0, p.stderr
    assert f"ANTHROPIC_API_KEY={VALUE}\n" in box.decrypt(box.work / GATEWAY)


def test_check_passes_on_equal_values_and_writes_nothing(box):
    enc = box.work / GATEWAY
    before = enc.read_bytes()
    p = from_env(
        box,
        "--check",
        "gateway",
        "ANTHROPIC_API_KEY",
        "OTHER_TOKEN",
        ANTHROPIC_API_KEY=OLD,
        OTHER_TOKEN="keep-me",
    )
    assert p.returncode == 0, p.stderr
    assert enc.read_bytes() == before


def test_check_names_the_value_that_differs_by_one_character(box):
    enc = box.work / GATEWAY
    before = enc.read_bytes()
    names = box.root / "differs.txt"
    p = from_env(
        box,
        "--check",
        "gateway",
        "--names-to",
        str(names),
        "ANTHROPIC_API_KEY",
        "OTHER_TOKEN",
        ANTHROPIC_API_KEY=OLD,
        OTHER_TOKEN="keep-mf",
    )
    assert p.returncode == 20, p.stderr
    assert names.read_text() == "OTHER_TOKEN\n"
    assert enc.read_bytes() == before
    assert "keep-m" not in p.stdout + p.stderr


def test_check_refuses_a_names_path_that_already_exists(box):
    """Intent: Infinitary hands an existing path to a run as a read-only copy,
    so the names would be lost; the script refuses it with its own code."""
    names = box.root / "differs.txt"
    names.write_text("")
    names.chmod(0o400)
    p = from_env(
        box,
        "--check",
        "gateway",
        "--names-to",
        str(names),
        "ANTHROPIC_API_KEY",
        ANTHROPIC_API_KEY=OLD,
    )
    assert p.returncode == 18, p.stderr
    assert "already exists" in p.stderr


@pytest.mark.parametrize("file", ["gateway", "--repo"])
def test_check_of_a_name_the_file_does_not_hold(box, fs, file):
    where = ["gateway"] if file == "gateway" else ["--repo", str(fs.work)]
    p = from_env(box, "--check", *where, "WGER_API_TOKEN", WGER_API_TOKEN=VALUE)
    assert p.returncode == 13, p.stderr


# Intent for the tests below: finance-sentry publishes its docker/.env.sops
# through this one script, from a stack checkout, rather than through a copy of
# its own (the owner's choice). --repo <checkout> names that checkout; the file
# keeps the recipients its own .sops.yaml lists.

FS_FILE = "docker/.env.sops"
FS_PLAIN = (
    "# Auth\n"
    "JWT_SECRET=old-jwt-placeholder\n"
    "# Shared with the stack\n"
    "COMPANION_AGENT_TRIGGER_TOKEN=old-hook-placeholder\n"
)


@pytest.fixture
def fs(box):
    """A finance-sentry checkout beside the stack's: its own .sops.yaml lists the
    crew key and a deploy key that is no recipient of the stack's files."""
    work = box.root / "finance-sentry"
    (work / "docker").mkdir(parents=True)
    deploy = box.root / "deploy.txt"
    gen = run(["age-keygen", "-o", str(deploy)], box.root)
    deploy_pub = (gen.stderr + gen.stdout).split("Public key:")[1].split()[0]
    crew_pub = run(["age-keygen", "-y", str(box.root / "key.txt")], box.root).stdout
    (work / ".sops.yaml").write_text(
        "creation_rules:\n"
        "  - path_regex: docker/\\.env(\\.sops)?$\n"
        "    age: >-\n"
        f"      {crew_pub.strip()},\n"
        f"      {deploy_pub}\n"
    )
    enc = run(
        ["sops", "-e", "--input-type", "dotenv", "--output-type", "dotenv"]
        + ["--filename-override", FS_FILE, "/dev/stdin"],
        work,
        box.env,
        input=FS_PLAIN,
    )
    assert enc.returncode == 0, enc.stderr
    (work / FS_FILE).write_text(enc.stdout)
    return SimpleNamespace(work=work, file=work / FS_FILE, deploy=deploy)


def open_with_deploy_key(box, fs):
    empty = box.root / "no-config"
    empty.mkdir(exist_ok=True)
    env = {k: v for k, v in box.env.items() if not k.startswith("SOPS_AGE_KEY")}
    env.update(SOPS_AGE_KEY_FILE=str(fs.deploy), XDG_CONFIG_HOME=str(empty))
    d = run(
        ["sops", "-d", "--input-type", "dotenv", "--output-type", "dotenv"]
        + [str(fs.file)],
        box.work,
        env,
    )
    assert d.returncode == 0, d.stderr
    return d.stdout


def test_repo_publish_writes_that_checkouts_file_under_its_own_recipients(box, fs):
    stack = {f: f.read_bytes() for f in (box.work / "secrets").iterdir()}
    p = from_env(
        box, "--publish", "--repo", str(fs.work), "JWT_SECRET", JWT_SECRET=VALUE
    )
    assert p.returncode == 0, p.stderr
    # The deploy key is a recipient in finance-sentry's .sops.yaml only, so it
    # opens the file only if the stack's rules were not used.
    assert open_with_deploy_key(box, fs) == FS_PLAIN.replace(
        "old-jwt-placeholder", VALUE
    )
    assert {f: f.read_bytes() for f in (box.work / "secrets").iterdir()} == stack
    assert VALUE not in p.stdout + p.stderr
    log = box.log.read_text()
    assert VALUE not in log and "AGE-SECRET-KEY" not in log
    assert files_with_value([box.root], skip=set()) == []


def test_repo_publish_adds_a_new_name_only_with_add(box, fs):
    before = fs.file.read_bytes()
    p = from_env(box, "--publish", "--repo", str(fs.work), "NEW_TOKEN", NEW_TOKEN=VALUE)
    assert p.returncode == 13 and fs.file.read_bytes() == before
    p = from_env(
        box, "--publish", "--repo", str(fs.work), "--add", "NEW_TOKEN", NEW_TOKEN=VALUE
    )
    assert p.returncode == 0, p.stderr
    assert open_with_deploy_key(box, fs) == FS_PLAIN + f"NEW_TOKEN={VALUE}\n"


def test_repo_check_compares_with_that_checkouts_file(box, fs):
    before = fs.file.read_bytes()
    names = box.root / "differs.txt"
    hook = "old-hook-placeholder"
    p = from_env(
        box,
        "--check",
        "--repo",
        str(fs.work),
        "JWT_SECRET",
        "COMPANION_AGENT_TRIGGER_TOKEN",
        JWT_SECRET="old-jwt-placeholder",
        COMPANION_AGENT_TRIGGER_TOKEN=hook,
    )
    assert p.returncode == 0, p.stderr
    p = from_env(
        box,
        "--check",
        "--repo",
        str(fs.work),
        "--names-to",
        str(names),
        "JWT_SECRET",
        "COMPANION_AGENT_TRIGGER_TOKEN",
        JWT_SECRET="old-jwt-placeholder",
        COMPANION_AGENT_TRIGGER_TOKEN=hook + "x",
    )
    assert p.returncode == 20, p.stderr
    assert names.read_text() == "COMPANION_AGENT_TRIGGER_TOKEN\n"
    assert fs.file.read_bytes() == before


@pytest.mark.parametrize("mode", ["--publish", "--check"])
def test_repo_names_a_checkout_that_holds_the_file(box, mode):
    # The stack checkout itself has no docker/.env.sops.
    p = from_env(box, mode, "--repo", str(box.work), "JWT_SECRET", JWT_SECRET=VALUE)
    assert p.returncode == 16, p.stderr
    p = from_env(box, mode, "--repo")
    assert p.returncode == 2, p.stderr
