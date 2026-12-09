"""Every skills/<dir> is declared for install, and its vault paths exist.

Declared = a row of scripts/skills/manifest.yaml names it (scripts/ensure-skills.sh
installs every row; issue 912).
Vault paths = `~/memory/<path>` mentions in a skill's files, resolved against the vault
copy on the host (`/srv/memory`, or `$LIFEKIT_VAULT_COPY`); skipped when no copy is there.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
# Documented as not installed by the stack (skills/README.md, docs/runbook.md "not on Kit's path").
NOT_INSTALLED_OK = {"lifekit-router"}
VAULT_REF = re.compile(r"~/memory/([A-Za-z0-9_][A-Za-z0-9_./-]*[A-Za-z0-9_])")
TEXT = {".md", ".py", ".sh", ".js", ".mjs", ".yaml", ".yml", ".json"}


def uninstalled(skills: Path, manifest: Path) -> list[str]:
    declared = {row["name"] for row in yaml.safe_load(manifest.read_text())["skills"]}
    return sorted(
        d.name
        for d in skills.iterdir()
        if d.is_dir() and d.name not in NOT_INSTALLED_OK and d.name not in declared
    )


def missing_vault_paths(skills: Path, vault: Path) -> list[str]:
    out = []
    for f in sorted(skills.rglob("*")):
        if not f.is_file() or f.suffix not in TEXT:
            continue
        for ref in sorted(set(VAULT_REF.findall(f.read_text()))):
            if not (vault / ref.rstrip("/.")).exists():
                out.append(f"{f.relative_to(skills)}: ~/memory/{ref}")
    return out


def test_blocked_case_uninstalled_skill_and_dangling_vault_path(tmp_path):
    skills, manifest, vault = (
        tmp_path / "skills",
        tmp_path / "manifest.yaml",
        tmp_path / "vault",
    )
    for d in (skills / "wired", skills / "orphan", vault / "system"):
        d.mkdir(parents=True)
    manifest.write_text("skills:\n  - name: wired\n")
    (skills / "wired/SKILL.md").write_text(
        "reads ~/memory/system/gone.md and ~/memory/system/ok.md\n"
    )
    (vault / "system/ok.md").write_text("x")
    assert uninstalled(skills, manifest) == ["orphan"]
    assert missing_vault_paths(skills, vault) == [
        "wired/SKILL.md: ~/memory/system/gone.md"
    ]


def test_allowed_case_synthetic(tmp_path):
    skills, manifest, vault = (
        tmp_path / "skills",
        tmp_path / "manifest.yaml",
        tmp_path / "vault",
    )
    for d in (skills / "wired", vault / "system"):
        d.mkdir(parents=True)
    manifest.write_text("skills:\n  - name: wired\n")
    (skills / "wired/SKILL.md").write_text("reads ~/memory/system/ok.md\n")
    (vault / "system/ok.md").write_text("x")
    assert uninstalled(skills, manifest) == []
    assert missing_vault_paths(skills, vault) == []


def test_every_skill_in_the_repo_is_installed():
    assert uninstalled(REPO / "skills", REPO / "scripts/skills/manifest.yaml") == []


# Issue 918 moved the learning page into its own directory; the vault move is the
# operator's host step (issue 951). Until a vault copy has made it, that one path
# is expected missing there, and every other path is still checked.
LEARNING_PAGE = "domains/learning/learning.md"
LEARNING_PAGE_BEFORE = "domains/learning.md"


def test_skill_vault_paths_exist_in_the_vault_copy():
    vault = Path(os.environ.get("LIFEKIT_VAULT_COPY", "/srv/memory"))
    if not vault.is_dir():
        pytest.skip(f"no vault copy at {vault}")
    missing = missing_vault_paths(REPO / "skills", vault)
    premove = (
        not (vault / LEARNING_PAGE).exists() and (vault / LEARNING_PAGE_BEFORE).exists()
    )
    if premove:
        missing = [m for m in missing if not m.endswith(f"~/memory/{LEARNING_PAGE}")]
    assert missing == []
    if premove:
        pytest.skip(
            f"{vault} still has {LEARNING_PAGE_BEFORE}, not {LEARNING_PAGE}: the vault move "
            "is the operator's host step (lifekit-hq/lifekit-stack#951); every other path exists"
        )
