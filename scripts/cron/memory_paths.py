"""The vault-read rule of reconcile.py (memory_path_agents): which prompt lines
name a /home/node/memory/ path that no tool of a cron turn reaches. Its reading
of an agent's exec grants is the trigger exec check's and the exec rule's too
(trigger_tools.py, prompt_rules.py)."""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
AGENTS_MANIFEST = Path(
    os.environ.get("AGENTS_MANIFEST") or REPO / "scripts/agents/manifest.yaml"
)
MEMORY_ROOT = "/home/node/memory/"


def exec_grants(agent: str) -> list[dict]:
    """The allowlist entries the agents manifest declares for the agent: its
    exec_grants, then each exec_allowlist path, which takes any arguments."""
    data = yaml.safe_load(AGENTS_MANIFEST.read_text())
    for row in data.get("agents") or []:
        if row.get("name") == agent:
            paths = row.get("exec_allowlist") or []
            return (row.get("exec_grants") or []) + [{"pattern": p} for p in paths]
    return []


def arg_subject(args: list[str], arg_pattern: str) -> str:
    """The text OpenClaw tests an argPattern against (matchArgPattern, 2026.12.14):
    the arguments joined by one space, or, when the pattern holds a NUL, each
    argument followed by a NUL, and two NULs for none."""
    if "\0" in arg_pattern:
        return "".join(a + "\0" for a in args) if args else "\0\0"
    return " ".join(args)


def grant_matches(grant: dict, exe: str, args: list[str]) -> bool:
    pattern = grant.get("argPattern") or ""
    return grant["pattern"] == exe and bool(
        re.search(pattern, arg_subject(args, pattern))
    )


def command_granted(command: str, grants: list[dict]) -> bool:
    """Whether the grants cover one shell command as OpenClaw's allowlist reads
    it: the executable by name, its shell-split arguments as arg_subject renders
    them. Anything with a pipe, redirect or list operator is not analyzable here."""
    lex = shlex.shlex(command, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    try:
        tokens = list(lex)
    except ValueError:
        return False
    if not tokens or any(set(t) <= set(";&|()<>") for t in tokens):
        return False
    return any(grant_matches(g, tokens[0], tokens[1:]) for g in grants)


def unreachable_memory_lines(message: str, grants: list[dict]) -> list[tuple[int, str]]:
    """(line number, the vault path) for each line naming one that no tool of a
    cron turn reaches: read is confined to the workspace, and exec runs only
    what a grant covers. The prompt text itself never leaves the row: the check
    table is printed into the public deploy log."""
    out = []
    for no, ln in enumerate(message.splitlines(), 1):
        if MEMORY_ROOT not in ln or "memory_get" in ln:
            continue
        spans = re.findall(r"`([^`]+)`", ln)
        # A granted command clears the line only when it names the vault path
        # itself: an unrelated one (gym.py) on the same line reads nothing there.
        if not any(MEMORY_ROOT in sp and command_granted(sp, grants) for sp in spans):
            out.append((no, re.search(rf"{MEMORY_ROOT}[^\s`'\",;)]*", ln).group(0)))
    return out
