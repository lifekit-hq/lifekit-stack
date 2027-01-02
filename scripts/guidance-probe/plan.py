#!/usr/bin/env python3
"""What the guidance probe applies, read from what the repo ships and nothing beyond it:

- the Agent Guidance slice of compose/openclaw-gateway/platform.patch.json (its
  allow-list entry and its plugin entry, as shipped);
- each agent's shipped entry (defaults/agents/<id>/agent.json, its sharedUserDir
  included), with the manifest's model and workspace for a key the entry does not ship;
- the text each agent must show (the shared files the installer copies) and the
  agents that must show none (the ones the patch does not list).

    plan.py <out file>
"""

import json
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
BLOCKS = ("dev-problems", "a2a-envelope", "receipts")


def block_text(name: str) -> str:
    """A block as the installer writes it: the source file without its marker lines."""
    lines = (REPO / f"defaults/agents/shared/{name}.md").read_text().splitlines()
    return "\n".join(ln for ln in lines if not ln.startswith("<!-- lifekit:")).strip()


def build() -> dict:
    platform = json.loads(
        (REPO / "compose/openclaw-gateway/platform.patch.json").read_text()
    )
    entry = platform["plugins"]["entries"]["agent-guidance"]
    rows = yaml.safe_load((REPO / "scripts/agents/manifest.yaml").read_text())["agents"]
    entries = {}
    for row in rows:
        if not row["enabled"]:
            continue
        shipped = json.loads((REPO / row["tools"]).read_text())["agents"]["entries"]
        e = shipped[row["name"]]
        e.setdefault("model", row["model"])
        e.setdefault("workspace", row["workspace"])
        entries[row["name"]] = e
    models = {
        e["model"]: {"agentRuntime": {"id": "claude-cli"}} for e in entries.values()
    }
    listed = entry["config"]["agents"]
    return {
        "patch": {
            "plugins": {
                "allow": ["agent-guidance"],
                "entries": {"agent-guidance": entry},
            },
            "agents": {"entries": entries, "defaults": {"models": models}},
        },
        "agents": [
            {
                "id": a,
                "blocks": list(entry["config"]["append"]) if a in listed else [],
                "shared_user": bool(entries[a].get("sharedUserDir")),
            }
            for a in entries
        ],
        "blocks": {n: block_text(n) for n in BLOCKS},
        "files": {f"{n}.md": n for n in BLOCKS},
    }


if __name__ == "__main__":
    Path(sys.argv[1]).write_text(json.dumps(build()))
