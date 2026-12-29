#!/usr/bin/env python3
"""Vault paths lint: a file under defaults/ names only ~/memory/ paths the vault has.

The agents' MEMORY.md pointer, the Claude Code CLAUDE.md and the agents' personas
tell a reader where to look in the vault. A page the vault later removed or
renamed (bin/subjects.txt, PR 163) left those instructions pointing at nothing,
and nothing failed. This lint reads every file under defaults/ and fails when one
names a `~/memory/<path>` that is not in the vault checkout. A path with a
placeholder (`<id>`, `YYYY`, `$name`, `*`, `{`) names a family, not a page, and is
skipped; a trailing slash names a folder.

Run by lifekit-stack's own Data flow job and by the vault's pull request job, so a
vault change that deletes a named page fails there. `--map` takes the vault's
system/system-map.md like the other gates, so the vault's gate loop runs this one
unchanged. Exit 0 clean, 1 on a finding, 2 when the vault cannot be read.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
VAULT_URL = "https://github.com/dsdevq/memory.git"
NAMED = re.compile(r"~/memory/([^\s`'\"),;:]*)")
PLACEHOLDER = re.compile(r"[<>$*{}]|YYYY")


def named_paths(text: str) -> list[tuple[int, str]]:
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        for m in NAMED.finditer(line):
            path = m.group(1).rstrip(".")
            if path and not PLACEHOLDER.search(path):
                out.append((n, path))
    return out


def check(repo: Path, vault: Path) -> list[str]:
    findings = []
    for f in sorted((repo / "defaults").rglob("*")):
        if not f.is_file():
            continue
        try:
            text = f.read_text()
        except UnicodeDecodeError:
            continue
        for n, path in named_paths(text):
            if not (vault / path).exists():
                findings.append(
                    f"{f.relative_to(repo)}:{n}: ~/memory/{path} is not in the vault"
                )
    return findings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--repo", default=str(REPO))
    ap.add_argument(
        "--vault", help="a vault checkout (default: clone dsdevq/memory main)"
    )
    ap.add_argument("--map", help="the vault's system/system-map.md; its vault is read")
    args = ap.parse_args(argv)
    repo = Path(args.repo).resolve()
    with tempfile.TemporaryDirectory() as tmp:
        if args.vault:
            vault = Path(args.vault)
        elif args.map:
            vault = Path(args.map).resolve().parent.parent
        else:
            try:
                subprocess.run(
                    [
                        "git",
                        "clone",
                        "--quiet",
                        "--depth",
                        "1",
                        "--branch",
                        "main",
                        VAULT_URL,
                        tmp,
                    ],
                    check=True,
                    timeout=120,
                )
            except (OSError, subprocess.SubprocessError) as err:
                print(
                    f"vault-paths: FAIL - cannot read the vault: {err}", file=sys.stderr
                )
                return 2
            vault = Path(tmp)
        if not (vault / "CORE.md").is_file():
            print(
                f"vault-paths: FAIL - {vault} is not a vault checkout", file=sys.stderr
            )
            return 2
        findings = check(repo, vault)
    for line in findings:
        print(f"  FAIL {line}")
    print(f"vault-paths: {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
