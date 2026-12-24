#!/usr/bin/env python3
"""Persona writes lint: an agent is told and granted only the vault writes its contract declares.

The gateway mounts the vault read-only apart from the read-write paths agents'
data contracts declare, and scripts/lint/actor-contracts.py holds those mounts and
contracts in step. This lint holds the other side: what each agent is told to
write and granted to run. Per agent of defaults/agents/<id>/ it reads

  persona  every .md file under its workspace/ folder, and for the agent whose
           AGENTS.md scripts/ledger-persona composes (Ledger), that persona at
           the commit in scripts/ledger-persona/PIN
  grants   its exec_grants and exec_allowlist in scripts/agents/manifest.yaml

and fails when one names a vault write that the Writes table of the agent's
data-contract.md does not cover. The shared files several agents get
(defaults/agents/shared/*.md, defaults/workspace-pointers/*.md) may name no vault
write at all. A vault write is one of:

  script   one of the vault's own write commands, bare or by path: log.sh (an
           entry in the root log.md), index.sh (index.md), normalize.sh (any page)
  notes    a vault path in the agent-notes tree, agents/<id>/memory

An instruction to edit a page in prose ("update its page") is not recognised;
the read-only mount still refuses it.

Exit 0 clean, 1 on a finding, 2 when the check cannot run (an unreadable file, or
the persona fetch failing). The fetch is ledger-persona.py's own, `gh api` with
gh's existing login; --ledger-source reads a local agent/ledger folder instead.
docs/runbook.md "Actor data contracts" has the rules beside the contract lint's.
"""

from __future__ import annotations

import argparse
import importlib.util
import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MANIFEST = "scripts/agents/manifest.yaml"
SHARED = ("defaults/agents/shared", "defaults/workspace-pointers")
# The file each write command changes, relative to the vault root ("" is any
# page). log.sh -p writes a project's log.md instead; no contract tells the
# two apart, so the root log stands for both.
SCRIPTS = {"log.sh": "log.md", "index.sh": "index.md", "normalize.sh": ""}


def _load(name: str, path: Path):
    mod = sys.modules.get(name)
    if mod is None:
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return mod


ac = _load("actor_contracts", REPO / "scripts/lint/actor-contracts.py")
lp = _load("ledger_persona", REPO / "scripts/ledger-persona/ledger-persona.py")
# The agent ledger-persona.py installs for: its workspace is agents/<id>/workspace.
LEDGER_AGENT = Path(lp.DEFAULT_WORKSPACE).parent.name


@dataclass
class Text:
    where: str
    text: str


def vault_root(repo: Path) -> str:
    """The host folder the gateway mounts at its vault path."""
    for src, tgt, _ro in ac.gateway_mounts(repo).get("openclaw-gateway", []):
        if tgt.rstrip("/") == ac.VAULT_TARGET:
            return src.rstrip("/")
    raise ValueError(f"{ac.GATEWAY_COMPOSE} mounts nothing at {ac.VAULT_TARGET}")


def patterns(root: str) -> tuple[re.Pattern[str], re.Pattern[str]]:
    """The script and notes forms, each anchored where the vault can be named."""
    # ~ is the gateway user's home, so ~/memory is the vault path in the container.
    roots = "|".join(map(re.escape, ("~/memory", ac.VAULT_TARGET, root)))
    names = "|".join(re.escape(n) for n in SCRIPTS)
    # Not after a path character: skills/<name>/log.sh is a skill's own script.
    script = re.compile(rf"(?<![\w./-])(?:(?:{roots})/)?(?:bin/)?({names})\b")
    notes = re.compile(rf"(?<![\w.-])(?:{roots})/agents/([\w.-]+)/memory\b")
    return script, notes


def vault_writes(text: str, root: str) -> list[tuple[int, str, str]]:
    """(line, the words that name it, the host path it writes) per vault write."""
    script, notes = patterns(root)
    found = []
    for n, line in enumerate(text.splitlines(), 1):
        for m in script.finditer(line):
            target = SCRIPTS[m.group(1)]
            found.append((n, m.group(0), f"{root}/{target}" if target else root))
        for m in notes.finditer(line):
            found.append((n, m.group(0), f"{root}/agents/{m.group(1)}/memory"))
    return found


def persona_texts(
    repo: Path, agent: str, ledger: str | None, ledger_where: str
) -> list[Text]:
    out = [
        Text(str(p.relative_to(repo)), p.read_text())
        for p in sorted((repo / "defaults/agents" / agent / "workspace").rglob("*.md"))
    ]
    if agent == LEDGER_AGENT and ledger is not None:
        out.append(Text(ledger_where, ledger))
    return out


def grant_texts(repo: Path) -> dict[str, list[Text]]:
    """Each agent's exec grants as one text each, regex escapes dropped."""
    yaml, loader = ac.df._yaml()
    doc = yaml.load((repo / MANIFEST).read_text(), Loader=loader) or {}
    out: dict[str, list[Text]] = {}
    for a in doc.get("agents") or []:
        rows = [
            (f"exec_grants[{i}]", f"{g.get('pattern', '')} {g.get('argPattern', '')}")
            for i, g in enumerate(a.get("exec_grants") or [])
        ] + [
            (f"exec_allowlist[{i}]", str(p))
            for i, p in enumerate(a.get("exec_allowlist") or [])
        ]
        out[a["name"]] = [
            Text(f"{MANIFEST} agent {a['name']} {key}", text.replace("\\", ""))
            for key, text in rows
        ]
    return out


def check(repo: Path, ledger: str | None, ledger_where: str = "") -> list[str]:
    """One line per vault write an agent is told or granted beyond its Writes.
    `ledger` is Ledger's composed persona; None leaves it out."""
    root = vault_root(repo)
    grants = grant_texts(repo)
    fails = []
    for d in sorted((repo / "defaults/agents").iterdir()):
        if not (d / "agent.json").is_file():
            continue
        contracts = ac.load_contracts(d / ac.CONTRACT, repo)
        c = next((c for c in contracts if c.name == d.name), None)
        writes = [e.path for e in c.writes] if c else []
        texts = persona_texts(repo, d.name, ledger, ledger_where)
        for t in texts + grants.get(d.name, []):
            for n, words, path in vault_writes(t.text, root):
                if any(ac.under(path, w) for w in writes):
                    continue
                where = t.where if t.where.startswith(MANIFEST) else f"{t.where}:{n}"
                fails.append(
                    f"{where}: agent {d.name} names vault write `{words}` ({path}), "
                    f"which {d.name}/{ac.CONTRACT} Writes does not declare"
                )
    for folder in SHARED:
        for p in sorted((repo / folder).glob("*.md")):
            for n, words, path in vault_writes(p.read_text(), root):
                fails.append(
                    f"{p.relative_to(repo)}:{n}: shared file names vault write "
                    f"`{words}` ({path}); several agents get it, so it names none"
                )
    return fails


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--repo", default=str(REPO))
    ap.add_argument("--pin", help="finance-sentry commit (default: the PIN file)")
    ap.add_argument(
        "--ledger-source",
        type=Path,
        help="a local agent/ledger folder to compose Ledger's persona from",
    )
    args = ap.parse_args(argv)
    repo = Path(args.repo).resolve()
    try:
        pin = args.pin or lp.read_pin(repo / "scripts/ledger-persona/PIN")
        ledger = lp.compose(lp.load_parts(pin, args.ledger_source))
        where = f"finance-sentry@{pin[:7]} composed persona"
        fails = check(repo, ledger, where)
    except SystemExit as err:
        # ledger-persona.py's own failures (a bad pin, a failed fetch) exit with text.
        if not isinstance(err.code, str):
            raise
        print(f"persona-writes: FAIL - {err.code}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as err:
        print(f"persona-writes: FAIL - {err}", file=sys.stderr)
        return 2
    for f in fails:
        print(f"  FAIL {f}")
    if fails:
        print(
            "persona-writes: FAIL - tell the agent to write where its contract declares, "
            'or declare the write and its mount (docs/runbook.md "Actor data contracts")'
        )
        return 1
    print(f"persona-writes: ok (Ledger's persona at finance-sentry@{pin[:7]})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
