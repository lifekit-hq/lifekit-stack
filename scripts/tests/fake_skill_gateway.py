#!/usr/bin/env python3
"""A fake `docker` for scripts/skills/reconcile.py: one gateway that lists each
agent's skills the way `openclaw skills --agent <id> list --json` does, from the
host state dir behind /home/node/.openclaw.

It answers `ps` and, under `exec <gw>`:
- `openclaw skills --agent <id> list --json`: every <state>/agents/<id>/workspace/
  skills/*/SKILL.md (openclaw-workspace) and <state>/skills/*/SKILL.md
  (openclaw-managed; a workspace copy of the same name shadows it), with the
  agent's allowlist (agents.entries.<id>.skills) and skills.entries.<name>.enabled
  from FAKE_CONFIG. An agent with neither a workspace nor a config entry is
  unknown (exit 1).
- `openclaw config get agents.entries.<id>.skills --json`: that list, or exit 1.
- anything else (a setup step or a probe): recorded, exit 0, or exit 1 when an
  argument contains FAKE_EXEC_FAIL.

Environment: FAKE_STATE (the host state dir), FAKE_CONFIG (an openclaw.json-like
file), FAKE_CALLS (each argv is appended as a JSON line), FAKE_NO_GATEWAY=1 (ps
lists nothing), FAKE_INELIGIBLE (comma-separated skill names missing a bin).
"""

import json
import os
import sys
from pathlib import Path

CONTAINER_STATE = "/home/node/.openclaw"


def config() -> dict:
    path = os.environ.get("FAKE_CONFIG")
    return json.loads(Path(path).read_text()) if path and Path(path).exists() else {}


def skills_list(agent: str) -> int:
    state = Path(os.environ["FAKE_STATE"])
    cfg = config()
    entry = ((cfg.get("agents") or {}).get("entries") or {}).get(agent)
    ws = state / "agents" / agent / "workspace"
    if entry is None and not ws.is_dir():
        print(f'Error: unknown agent "{agent}"', file=sys.stderr)
        return 1
    allow = (entry or {}).get("skills")
    entries = (cfg.get("skills") or {}).get("entries") or {}
    ineligible = set(filter(None, os.environ.get("FAKE_INELIGIBLE", "").split(",")))
    found: dict[str, str] = {}
    for src, root in (
        ("openclaw-managed", state / "skills"),
        ("openclaw-workspace", ws / "skills"),
    ):
        for md in sorted(root.glob("*/SKILL.md")):
            found[md.parent.name] = src
    skills = []
    for name, src in sorted(found.items()):
        missing = ["whisper"] if name in ineligible else []
        disabled = (entries.get(name) or {}).get("enabled") is False
        blocked = isinstance(allow, list) and name not in allow
        skills.append(
            {
                "name": name,
                "eligible": not missing and not disabled and not blocked,
                "disabled": disabled,
                "blockedByAllowlist": False,
                "blockedByAgentFilter": blocked,
                "source": src,
                "bundled": False,
                "missing": {
                    "bins": missing,
                    "anyBins": [],
                    "env": [],
                    "config": [],
                    "os": [],
                },
            }
        )
    print("[skills] loading workspace skills")  # the CLI's log lines come first
    print(
        json.dumps(
            {
                "workspaceDir": f"{CONTAINER_STATE}/agents/{agent}/workspace",
                "managedSkillsDir": f"{CONTAINER_STATE}/skills",
                "skills": skills,
            }
        )
    )
    return 0


def config_get(path: str) -> int:
    parts = path.split(".")
    if len(parts) != 4 or parts[:2] != ["agents", "entries"] or parts[3] != "skills":
        print(f"unsupported path {path}", file=sys.stderr)
        return 2
    entry = ((config().get("agents") or {}).get("entries") or {}).get(parts[2]) or {}
    if "skills" not in entry:
        print(json.dumps({"error": "Config path is valid but unset"}))
        return 1
    print(json.dumps(entry["skills"]))
    return 0


def main(argv: list[str]) -> int:
    if calls := os.environ.get("FAKE_CALLS"):
        with open(calls, "a") as f:
            f.write(json.dumps(argv) + "\n")
    if argv[:1] == ["ps"]:
        if not os.environ.get("FAKE_NO_GATEWAY"):
            print("gw1")
        return 0
    if argv[:1] != ["exec"] or len(argv) < 3:
        print(f"fake docker: unsupported {argv}", file=sys.stderr)
        return 2
    cmd = argv[2:]
    if cmd[:3] == ["openclaw", "skills", "--agent"] and cmd[4:] == ["list", "--json"]:
        return skills_list(cmd[3])
    if cmd[:3] == ["openclaw", "config", "get"] and cmd[4:] == ["--json"]:
        return config_get(cmd[3])
    fail = os.environ.get("FAKE_EXEC_FAIL")
    return 1 if fail and any(fail in a for a in cmd) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
