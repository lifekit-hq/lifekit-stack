"""scripts/claude-home: the pinned user-scope skills declaration (issue 943) and
install-user-skills.sh against a local fixture repo standing in for upstream."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/claude-home/install-user-skills.sh"
MANIFEST = REPO / "scripts/claude-home/user-skills.txt"
DECLARED = {"grilling", "grill-me", "retro", "writing-for-agents"}


def parse(path):
    repo = commit = None
    skills = {}
    for line in path.read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        key, value = line.split()
        if key == "repo":
            repo = value
        elif key == "commit":
            commit = value
        else:
            skills[key] = value
    return repo, commit, skills


def test_declares_the_four_skills_at_one_pinned_upstream_commit():
    repo, commit, skills = parse(MANIFEST)
    assert repo == "https://github.com/mattpocock/skills"
    assert re.fullmatch(r"[0-9a-f]{40}", commit), "pin a full SHA, not a branch"
    assert set(skills) == DECLARED
    for name, path in skills.items():
        assert path.startswith("skills/") and path.endswith("/" + name)


def git(cwd, *args):
    return subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture
def upstream(tmp_path):
    """A git repo laid out like upstream, plus a manifest pinned to its HEAD."""
    up = tmp_path / "upstream"
    for name, area in [
        ("grilling", "productivity"),
        ("grill-me", "productivity"),
        ("retro", "engineering"),
        ("writing-for-agents", "productivity"),
        ("undeclared", "productivity"),
    ]:
        d = up / "skills" / area / name
        (d / "agents").mkdir(parents=True)
        (d / "SKILL.md").write_text(f"---\nname: {name}\n---\nbody\n")
        (d / "agents/openai.yaml").write_text("x: 1\n")
    git(tmp_path, "init", "-q", str(up))
    git(up, "add", ".")
    git(up, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    _, _, skills = parse(MANIFEST)
    manifest = tmp_path / "user-skills.txt"
    manifest.write_text(
        f"# fixture\nrepo {up}\ncommit {git(up, 'rev-parse', 'HEAD')}\n"
        + "".join(f"{n} {p}\n" for n, p in skills.items())
    )
    return manifest, up


def run(home, manifest, *args, check=True):
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        env={
            **os.environ,
            "LIFEKIT_CLAUDE_HOME": str(home),
            "LIFEKIT_USER_SKILLS_MANIFEST": str(manifest),
        },
        capture_output=True,
        text=True,
        check=check,
    )


def wrote(out):
    return [line for line in out.stdout.splitlines() if line.startswith("user skills:")]


def tree(d):
    return {str(p.relative_to(d)): p.read_bytes() for p in d.rglob("*") if p.is_file()}


def test_installs_declared_skills_verbatim_and_second_run_is_silent(tmp_path, upstream):
    manifest, up = upstream
    home = tmp_path / ".claude"
    other = home / "skills/grilling-board"
    other.mkdir(parents=True)
    (other / "SKILL.md").write_text("local\n")

    out = run(home, manifest)

    assert len(wrote(out)) == 4
    assert "install stamp: user-skills" in out.stdout
    installed = {p.name for p in (home / "skills").iterdir()}
    assert installed == DECLARED | {"grilling-board"}
    assert tree(home / "skills/retro") == tree(up / "skills/engineering/retro")
    assert (other / "SKILL.md").read_text() == "local\n"

    before = tree(home)
    again = run(home, manifest)
    assert again.stdout == ""
    assert tree(home) == before
    assert run(home, manifest, "--check").stdout == ""


def test_check_reports_drift_without_writing_and_install_repairs_it(tmp_path, upstream):
    manifest, up = upstream
    home = tmp_path / ".claude"
    run(home, manifest)
    (home / "skills/grilling/SKILL.md").write_text("old copy\n")
    (home / "skills/grill-me/extra.md").write_text("stray\n")
    shutil.rmtree(home / "skills/retro")

    check = run(home, manifest, "--check", check=False)

    assert check.returncode == 1
    lines = check.stdout.splitlines()
    assert len(lines) == 3
    assert any("grilling differs" in line for line in lines)
    assert any("grill-me differs" in line for line in lines)
    assert any("retro is missing" in line for line in lines)
    assert (home / "skills/grilling/SKILL.md").read_text() == "old copy\n"
    assert not (home / "skills/retro").exists()

    out = run(home, manifest)

    assert len(wrote(out)) == 3
    assert tree(home / "skills/grilling") == tree(up / "skills/productivity/grilling")
    assert tree(home / "skills/grill-me") == tree(up / "skills/productivity/grill-me")
    assert (home / "skills/retro/SKILL.md").exists()
    assert not list((home / "skills").glob(".*"))


def test_refuses_a_commit_upstream_does_not_have(tmp_path, upstream):
    manifest, _ = upstream
    text = manifest.read_text()
    manifest.write_text(re.sub(r"commit \w+", "commit " + "0" * 40, text))
    home = tmp_path / ".claude"

    out = run(home, manifest, check=False)

    assert out.returncode == 1
    assert "cannot fetch" in out.stderr
    assert not (home / "skills").exists()


def test_refuses_a_branch_name_as_the_pin(tmp_path, upstream):
    manifest, _ = upstream
    manifest.write_text(re.sub(r"commit \w+", "commit main", manifest.read_text()))

    out = run(tmp_path / ".claude", manifest, check=False)

    assert out.returncode == 1
    assert "full 40-hex SHA" in out.stderr
