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
- `openclaw skills verify <ref> ...`: exit 1 without --agent (as the real CLI does with
  several agents) or when FAKE_VERIFY_FAIL names its slug.
  With --json it prints ClawHub's envelope as FAKE_REVERIFY says: unset or
  `pass`; `flag` (decision fail); `gone` (error: skill not found); `offline`
  (error: getaddrinfo EAI_AGAIN); `silent` (nothing).
- `openclaw skills install @owner/slug --version V --agent <id> --force`: the
  policy the real gateway runs (install-policy.py, from <state>/install-policy)
  decides first; an allowed skill gets a workspace folder and a .clawhub/lock.json
  record (version, ownerHandle) the way the real CLI writes them.
- `sh -c 'cd <ws> && clawhub pin <slug>'`: marks that lock record pinned.
- anything else (a setup step or a probe): recorded, exit 0, or exit 1 when an
  argument contains FAKE_EXEC_FAIL.

Environment: FAKE_STATE (the host state dir), FAKE_CONFIG (an openclaw.json-like
file), FAKE_CALLS (each argv is appended as a JSON line), FAKE_NO_GATEWAY=1 (ps
lists nothing), FAKE_INELIGIBLE (comma-separated skill names missing a bin).
"""

import json
import os
import subprocess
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
        ("agents-skills-project", ws / ".agents" / "skills"),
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


def skills_install(cmd: list[str]) -> int:
    ref, version, agent = (
        cmd[3],
        cmd[cmd.index("--version") + 1],
        cmd[cmd.index("--agent") + 1],
    )
    owner, slug = ref[1:].split("/")
    state = Path(os.environ["FAKE_STATE"])
    policy = state / "install-policy" / "install-policy.py"
    ask = {
        "targetType": "skill",
        "origin": {
            "type": "clawhub",
            "ownerHandle": owner,
            "slug": slug,
            "version": version,
        },
    }
    out = subprocess.run(
        [sys.executable, str(policy)],
        input=json.dumps(ask),
        capture_output=True,
        text=True,
    )
    verdict = json.loads(out.stdout) if out.returncode == 0 else {"decision": "block"}
    if verdict["decision"] != "allow":
        print(f"install policy: {verdict.get('reason', 'blocked')}", file=sys.stderr)
        return 0  # the real CLI prints the refusal and still exits 0
    ws = state / "agents" / agent / "workspace"
    (ws / "skills" / slug).mkdir(parents=True, exist_ok=True)
    (ws / "skills" / slug / "SKILL.md").write_text(f"# {slug}\n")
    lock = ws / ".clawhub" / "lock.json"
    lock.parent.mkdir(exist_ok=True)
    data = (
        json.loads(lock.read_text()) if lock.exists() else {"version": 1, "skills": {}}
    )
    data["skills"][slug] = {"version": version, "ownerHandle": owner}
    lock.write_text(json.dumps(data))
    return 0


def skills_pin(ws: str, slug: str) -> int:
    lock = (
        Path(os.environ["FAKE_STATE"])
        / Path(ws).relative_to(CONTAINER_STATE)
        / ".clawhub"
        / "lock.json"
    )
    data = json.loads(lock.read_text())
    data["skills"][slug]["pinned"] = True
    lock.write_text(json.dumps(data))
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
    if cmd[:3] == ["openclaw", "skills", "verify"] and "--agent" not in cmd:
        # The real CLI refuses a verify with no owner once more than one agent exists.
        print(
            "Multiple agents are configured, but the skills command has no explicit"
            " owner. Pass --agent <id>.",
            file=sys.stderr,
        )
        return 1
    if cmd[:3] == ["openclaw", "skills", "verify"] and "--json" in cmd:
        mode = os.environ.get("FAKE_REVERIFY", "pass")
        envelope = {
            "pass": {"ok": True, "decision": "pass", "reasons": []},
            "flag": {"ok": False, "decision": "fail", "reasons": ["malware"]},
            "gone": {
                "ok": False,
                "error": {
                    "type": "cli_error",
                    "message": 'Skill "github" not found on ClawHub.',
                },
            },
            "offline": {
                "ok": False,
                "error": {
                    "type": "cli_error",
                    "message": "getaddrinfo EAI_AGAIN clawhub.ai",
                },
            },
            "silent": None,
        }[mode]
        if envelope is not None:
            print(json.dumps(envelope))
        return 0 if mode == "pass" else 1
    if cmd[:3] == ["openclaw", "skills", "verify"]:
        slug = cmd[3].split("/")[-1]
        return 1 if slug in os.environ.get("FAKE_VERIFY_FAIL", "").split(",") else 0
    if cmd[:3] == ["openclaw", "skills", "install"]:
        return skills_install(cmd)
    if cmd[:2] == ["sh", "-c"] and "clawhub pin" in cmd[2]:
        return skills_pin(cmd[4], cmd[5])
    fail = os.environ.get("FAKE_EXEC_FAIL")
    return 1 if fail and any(fail in a for a in cmd) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
