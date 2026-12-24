#!/usr/bin/env python3
"""What the canary applies for one agent: the shipped entry (defaults/agents/<id>/agent.json)
plus the model and exec allowlist its row in scripts/agents/manifest.yaml declares, and
nothing else.

    plan.py <agent id> <entry file> <global tools file> <out file>

An entry that does not ship a model gets the manifest's, so a run drives the model the
live agent is declared to use; a shipped one is left as it is. The global `tools` block
(profile, allow-list, sessions, agent-to-agent) is applied beside it, because an agent's
effective tools are the entry's cut of that list; it is host state, so global-tools.json
mirrors the live gateway (CANARY_GLOBAL_TOOLS=live reads the live one).
"""

import json
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]


def build(agent: str, entry_path: str, global_tools_path: str) -> dict:
    rows = yaml.safe_load((REPO / "scripts/agents/manifest.yaml").read_text())["agents"]
    row = next(r for r in rows if r["name"] == agent)
    patch = json.loads(Path(entry_path).read_text())
    entry = patch["agents"]["entries"][agent]
    entry.setdefault("model", row["model"])
    entry.setdefault("workspace", row["workspace"])
    patch["tools"] = json.loads(Path(global_tools_path).read_text())
    return {"patch": patch, "exec_allowlist": row.get("exec_allowlist") or []}


if __name__ == "__main__":
    Path(sys.argv[4]).write_text(json.dumps(build(*sys.argv[1:4])))
