#!/usr/bin/env python3
"""security.installPolicy command: a skill installs only when it is on the pinned ClawHub list.

OpenClaw runs this after staging a skill and before committing it, with one JSON
object on stdin (protocolVersion 1; verified against OpenClaw 2026.12.14) and
expects one JSON object on stdout. The list is allowed.json beside this file,
which reconcile.py writes from the `clawhub` rows of scripts/skills/manifest.yaml
as [{"owner", "slug", "version"}]. A missing or unreadable list allows nothing,
so a skill an agent tries to install live, or one at another version, is blocked.
"""

import json
import sys
from pathlib import Path


def decide(request: dict, allowed: list[dict]) -> dict:
    if request.get("targetType") != "skill":
        return {"decision": "allow"}
    origin = request.get("origin") or {}
    if origin.get("type") != "clawhub":
        return {
            "decision": "block",
            "reason": "only ClawHub skills on the pinned list install (scripts/skills/manifest.yaml)",
        }
    want = (origin.get("ownerHandle"), origin.get("slug"), origin.get("version"))
    if any((a["owner"], a["slug"], a["version"]) == want for a in allowed):
        return {"decision": "allow"}
    owner, slug, version = want
    return {
        "decision": "block",
        "reason": f"@{owner}/{slug}@{version} is not on the pinned ClawHub list; "
        "propose it to the owner instead of installing it",
    }


def main() -> int:
    try:
        allowed = json.loads((Path(__file__).parent / "allowed.json").read_text())
    except (OSError, ValueError):
        allowed = []
    out = decide(json.load(sys.stdin), allowed)
    print(json.dumps({"protocolVersion": 1, **out}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
