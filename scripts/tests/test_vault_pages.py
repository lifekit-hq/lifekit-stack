"""Kit's vault pages stay current after a vault save, and a stale one is caught.

The bug: the gateway bound each page Kit reads as a single file. A single-file
bind keeps the inode it saw, and the vault saves a page by rename (memory-sync's
git rebase, an editor), so Kit's ai-brief judged against an old goals page until
the gateway was recreated. scripts/vault-pages copies the pages into a folder the
gateway mounts read-only, and its check compares Kit's view with the vault.

`docker` here is a stand-in for the gateway: `inspect` reports it running, and
`exec` runs the command on this host with Kit's view mapped to a folder the test
fills. A view that hard-links a page's old inode is what a single-file bind saw.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

import pytest
import yaml
from test_deploy_openclaw import env  # noqa: F401  (env is a fixture)
from test_deploy_openclaw_entry import run_openclaw, trace_of

REPO = Path(__file__).resolve().parents[2]
HERE = REPO / "scripts/vault-pages"
SCRIPT = HERE / "vault-pages.sh"
INSTALLER = HERE / "install-vault-pages.sh"
# The gateway's mount target for the copies (compose/openclaw/docker-compose.yml,
# owned by test_ai_brief's mount test).
KIT_VIEW = "/home/node/.openclaw/agents/kit/workspace/vault-pages"

DOCKER_STUB = f"""#!/usr/bin/env python3
import os, subprocess, sys
state = os.environ.get("STUB_GATEWAY", "running")
if sys.argv[1] == "inspect":
    if state == "absent":
        sys.exit(1)
    print("true" if state in ("running", "exec-fails") else "false")
    sys.exit(0)
if sys.argv[1] == "exec":
    if state == "exec-fails":
        sys.exit(126)
    view = os.environ["STUB_KIT_VIEW"]
    cmd = [a.replace({KIT_VIEW!r}, view) for a in sys.argv[3:]]
    r = subprocess.run(cmd, capture_output=True, text=True)
    sys.stdout.write(r.stdout.replace(view, {KIT_VIEW!r}))
    sys.exit(r.returncode)
sys.exit(2)
"""

# Page text in the shape of the vault's pages, none of it personal.
TEXT = {
    "career.md": "# Career\n\n## Direction\n- Grow into platform work.\n",
    "goals.md": "# Goals\n\n## This quarter\n- Finish the reading list.\n",
    "CORE.md": "# Core\n\nStart here: domains/, system/.\n",
    "health.md": "# Health\n\n## Targets\n- kcal: 2400\n- protein: 150 g\n",
}
NEW_GOALS = "# Goals\n\n## This quarter\n- Finish the reading list.\n- Run a 10k.\n"


def pages():
    lines = (HERE / "pages.txt").read_text().splitlines()
    return [x.strip() for x in lines if x.strip() and not x.lstrip().startswith("#")]


def save_by_rename(path: Path, text: str):
    """How git and editors save a page: a new file renamed over the old one."""
    tmp = path.with_name(f".{path.name}.new")
    tmp.write_text(text)
    os.replace(tmp, path)


def age(path: Path, seconds: int):
    t = time.time() - seconds
    os.utime(path, (t, t))


@pytest.fixture
def box(tmp_path):
    vault = tmp_path / "memory"
    for page in pages():
        (vault / page).parent.mkdir(parents=True, exist_ok=True)
        (vault / page).write_text(TEXT.get(Path(page).name, f"# {page}\n"))
        age(vault / page, 3600)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "docker").write_text(DOCKER_STUB)
    (bindir / "docker").chmod(0o755)
    copies = tmp_path / "cache/kit-vault-pages"

    class Box:
        def __init__(self):
            self.vault, self.copies = vault, copies
            self.view = copies  # the folder mount: Kit sees the copies

        def page(self, name):
            return vault / next(p for p in pages() if Path(p).name == name)

        def run(self, mode, **extra):
            run_env = {
                **os.environ,
                "PATH": f"{bindir}:{os.environ['PATH']}",
                "LIFEKIT_LIFE_DIR": str(vault),
                "LIFEKIT_VAULT_PAGES_DIR": str(copies),
                "STUB_KIT_VIEW": str(self.view),
                **extra,
            }
            return subprocess.run(
                ["bash", str(SCRIPT), mode],
                env=run_env,
                capture_output=True,
                text=True,
                check=False,
            )

    return Box()


def no_page_text(r):
    """The deploy log is public: page names only."""
    out = r.stdout + r.stderr
    lines = [x for t in (*TEXT.values(), NEW_GOALS) for x in t.splitlines()]
    return not [x for x in lines if x.startswith("- ") and x in out]


def test_a_page_saved_by_rename_reaches_kits_view_on_the_next_run(box):
    assert box.run("run").returncode == 0
    save_by_rename(box.page("goals.md"), NEW_GOALS)
    r = box.run("run")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (box.view / "goals.md").read_text() == NEW_GOALS
    assert "copied goals.md" in r.stdout
    assert f"{len(pages())} of {len(pages())} pages current in Kit's view" in r.stdout
    assert no_page_text(r)


def test_check_catches_a_view_pinned_to_the_old_page(box, tmp_path):
    # A single-file bind: Kit's view holds each page's inode as it was at `up`.
    box.view = tmp_path / "pinned"
    box.view.mkdir()
    for page in pages():
        os.link(box.vault / page, box.view / Path(page).name)
    save_by_rename(box.page("goals.md"), NEW_GOALS)
    age(box.page("goals.md"), 600)
    r = box.run("run")
    assert r.returncode == 1
    assert "Kit's goals.md differs from the vault page saved" in r.stderr
    assert (
        f"{len(pages()) - 1} of {len(pages())} pages current in Kit's view" in r.stdout
    )
    assert no_page_text(r)


def test_a_save_seconds_old_is_waiting_not_stale(box, tmp_path):
    box.run("sync")
    box.view = tmp_path / "behind"
    box.view.mkdir()
    for page in pages():
        (box.view / Path(page).name).write_text((box.vault / page).read_text())
    save_by_rename(box.page("goals.md"), NEW_GOALS)  # mtime: now
    r = box.run("check")
    assert r.returncode == 0, r.stderr
    assert "goals.md was saved" in r.stdout and "Kit does not see it yet" in r.stdout
    assert (
        f"{len(pages()) - 1} of {len(pages())} pages current in Kit's view" in r.stdout
    )
    r = box.run("check", VAULT_PAGES_GRACE_SECONDS="0")
    assert r.returncode == 1


def test_a_page_missing_from_the_vault_keeps_its_last_copy_and_fails(box):
    box.run("sync")
    box.page("health.md").unlink()
    assert box.run("check").returncode == 1
    r = box.run("run")
    assert r.returncode == 1
    assert (
        f"{box.page('health.md').relative_to(box.vault)} is missing from the vault"
        in r.stderr
    )
    assert (box.copies / "health.md").read_text() == TEXT["health.md"]


@pytest.mark.parametrize("gateway", ["stopped", "absent", "exec-fails"])
def test_a_check_that_cannot_read_kits_view_judges_nothing(box, gateway):
    r = box.run("run", STUB_GATEWAY=gateway)
    assert r.returncode == 2, r.stdout + r.stderr
    assert "pages current" not in r.stdout
    # The copies are still made: the deploy runs this before the gateway's `up`.
    assert sorted(p.name for p in box.copies.iterdir()) == sorted(
        Path(p).name for p in pages()
    )


def test_no_vault_still_makes_the_folder_the_gateway_mounts(box, tmp_path):
    r = box.run("sync", LIFEKIT_LIFE_DIR=str(tmp_path / "none"))
    assert r.returncode == 2
    assert box.copies.is_dir() and not list(box.copies.iterdir())


def test_two_pages_with_one_copy_name_are_refused(tmp_path):
    (tmp_path / "vault-pages.sh").write_text(SCRIPT.read_text())
    (tmp_path / "pages.txt").write_text("system/goals.md\narchive/goals.md\n")
    r = subprocess.run(
        ["bash", str(tmp_path / "vault-pages.sh"), "list"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 1
    assert "pages.txt names one copy for two pages: goals.md" in r.stderr


# --- the deploy -----------------------------------------------------------------

# The OpenClaw deploy calls vault-pages.sh `sync`, then `run` after the gateway's `up`;
# the entry's stand-in exits with VAULT_PAGES_EXIT on `run`.


@pytest.mark.parametrize(("code", "ok"), [(0, True), (1, False), (2, True)])
def test_a_deploy_goes_red_only_when_kit_sees_a_stale_page(env, tmp_path, code, ok):  # noqa: F811
    r, _, _ = run_openclaw(
        env, tmp_path, mode="always", extra_env={"VAULT_PAGES_EXIT": str(code)}
    )
    trace = trace_of(env)
    assert (r.returncode == 0) is ok, r.stdout + r.stderr
    assert ("Kit does not see a vault page's current text" in r.stderr) is not ok
    assert ("Kit's view was not checked" in r.stderr) is (code == 2)
    # Copied before anything runs the gateway's image; checked after its `up`.
    assert trace.index("vault-pages-sync") < trace.index("openclaw:prepare")
    assert trace.index("openclaw:up") < trace.index("vault-pages-run")


# --- every page Kit reads is one it gets; no compose file binds a vault file --


def test_every_vault_page_kits_instructions_name_is_a_copy_it_gets():
    named = set()
    for top in ("defaults/agents/kit", "scripts/cron/messages", "skills"):
        for f in (REPO / top).rglob("*.md"):
            named |= set(re.findall(r"vault-pages/([\w.-]+\.md)", f.read_text()))
    assert named, "no instruction names a vault page"
    assert named <= {Path(p).name for p in pages()}


def bind_sources(compose_file: Path):
    services = (yaml.safe_load(compose_file.read_text()) or {}).get("services") or {}
    for name, svc in services.items():
        for v in svc.get("volumes") or []:
            spec = v.get("source", "") if isinstance(v, dict) else v
            # Defaults first: `${VAR:-default}` holds the colon the split would cut at.
            spec = re.sub(r"\$\{LIFEKIT_LIFE_DIR(:-[^}]*)?\}", "/srv/memory", spec)
            yield name, re.sub(r"\$\{\w+:-([^}]*)\}", r"\1", spec).split(":")[0]


def test_no_compose_service_binds_a_single_vault_file():
    """A vault page changes between deploys by rename; a file bind would keep its old text."""
    found = []
    for f in sorted((REPO / "compose").rglob("docker-compose*.yml")):
        for service, source in bind_sources(f):
            if (source == "/srv/memory" or source.startswith("/srv/memory/")) and Path(
                source
            ).suffix:
                found.append(f"{f.relative_to(REPO)} {service}: {source}")
    assert found == []


# --- the units ------------------------------------------------------------------


def install(tmp_path, *args):
    calls = tmp_path / "systemctl.log"
    systemctl = tmp_path / "systemctl"
    systemctl.write_text(
        f'#!/bin/sh\necho "$*" >> {calls}\n[ "$1" = is-enabled ] && echo enabled\nexit 0\n'
    )
    systemctl.chmod(0o755)
    run_env = {
        **os.environ,
        "INSTALL_ROOT": str(tmp_path / "root"),
        "SYSTEMCTL": str(systemctl),
        "REPO_DIR": "/srv/lifekit-stack",
        "LIFEKIT_USER": "deployer",
    }
    run_env.pop("LIFEKIT_INSTALLED_DIR", None)
    run_env.pop("LIFEKIT_LIFE_DIR", None)
    r = subprocess.run(
        ["bash", str(INSTALLER), *args],
        env=run_env,
        capture_output=True,
        text=True,
        check=False,
    )
    return r, (calls.read_text().splitlines() if calls.exists() else [])


def test_the_installer_watches_every_page_and_runs_the_checkout(tmp_path):
    r, calls = install(tmp_path)
    assert r.returncode == 0, r.stderr
    units = tmp_path / "root/etc/systemd/system"
    path_unit = (units / "lifekit-vault-pages.path").read_text().splitlines()
    watched = [x for x in path_unit if x.startswith("PathChanged=")]
    assert watched == [f"PathChanged=/srv/memory/{p}" for p in pages()]
    service = (units / "lifekit-vault-pages.service").read_text()
    assert "User=deployer\n" in service
    assert (
        "ExecStart=/bin/bash /srv/lifekit-stack/scripts/vault-pages/vault-pages.sh run\n"
        in service
    )
    for unit in units.iterdir():
        directives = [x for x in unit.read_text().splitlines() if not x.startswith("#")]
        assert not [x for x in directives if "__" in x], unit.name
    assert calls == [
        "daemon-reload",
        "enable --now lifekit-vault-pages.path lifekit-vault-pages.timer",
        "start lifekit-vault-pages.service",
    ]
    assert (tmp_path / "root/srv/openclaw/cache/kit-vault-pages").is_dir()
    assert (tmp_path / "root/var/lib/lifekit/installed/vault-pages").is_file()


def test_check_reports_a_unit_that_is_not_what_the_checkout_renders(tmp_path):
    install(tmp_path)
    r, _ = install(tmp_path, "--check")
    assert r.returncode == 0, r.stdout
    path_unit = tmp_path / "root/etc/systemd/system/lifekit-vault-pages.path"
    path_unit.write_text(
        path_unit.read_text().replace("PathChanged=/srv/memory/CORE.md\n", "")
    )
    r, _ = install(tmp_path, "--check")
    assert r.returncode == 1
    assert (
        "lifekit-vault-pages.path: present but not what this checkout renders"
        in r.stdout
    )


def test_uninstall_removes_the_units_and_stamp_and_keeps_the_copies(tmp_path):
    install(tmp_path)
    r, calls = install(tmp_path, "--uninstall")
    assert r.returncode == 0, r.stderr
    assert not list((tmp_path / "root/etc/systemd/system").iterdir())
    assert not (tmp_path / "root/var/lib/lifekit/installed/vault-pages").exists()
    assert (tmp_path / "root/srv/openclaw/cache/kit-vault-pages").is_dir()
    assert calls[-3:] == [
        "disable --now lifekit-vault-pages.path",
        "disable --now lifekit-vault-pages.timer",
        "daemon-reload",
    ]
    r, _ = install(tmp_path, "--check")
    assert r.returncode == 1
