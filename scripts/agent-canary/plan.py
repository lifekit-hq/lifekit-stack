#!/usr/bin/env python3
"""What the canary applies for one agent, and nothing beyond this list:

- the shipped entry (defaults/agents/<id>/agent.json), with the manifest's model and
  workspace for a key the entry does not ship (an entry that ships one keeps it);
- the global `tools` block: profile and allow-list from global-tools.json (host state,
  which reconcile.py --check holds equal to the live gateway), and agent-to-agent switched
  on for the manifest's agents that ship a send list, as the deploy converges it;
- the manifest row's exec allowlist and exec grants.

    plan.py <agent id> <entry file> <global tools file> <out file>

An agent's effective tools are its entry's cut of the global list, so the canary
proves the cap of that pair, not of the entry alone.
"""

import json
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]


def sends(row: dict) -> list:
    entry = json.loads((REPO / row["tools"]).read_text())["agents"]["entries"][
        row["name"]
    ]
    return entry["tools"]["agentToAgent"]["send"]


def build(agent: str, entry_path: str, global_tools_path: str) -> dict:
    rows = yaml.safe_load((REPO / "scripts/agents/manifest.yaml").read_text())["agents"]
    row = next(r for r in rows if r["name"] == agent)
    patch = json.loads(Path(entry_path).read_text())
    entry = patch["agents"]["entries"][agent]
    entry.setdefault("model", row["model"])
    entry.setdefault("workspace", row["workspace"])
    patch["tools"] = {
        **json.loads(Path(global_tools_path).read_text()),
        "agentToAgent": {
            "enabled": True,
            "allow": sorted(r["name"] for r in rows if r["enabled"] and sends(r)),
        },
    }
    return {
        "patch": patch,
        "exec_allowlist": row.get("exec_allowlist") or [],
        "exec_grants": row.get("exec_grants") or [],
    }


if __name__ == "__main__":
    Path(sys.argv[4]).write_text(json.dumps(build(*sys.argv[1:4])))
