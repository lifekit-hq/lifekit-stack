"""The entry helpers reconcile.py and agent_to_agent.py read a manifest row's
shipped tools entry with."""

from __future__ import annotations

import json


def send_of(entry: dict):
    return ((entry.get("tools") or {}).get("agentToAgent") or {}).get("send")


def fs_only_of(entry: dict):
    return ((entry.get("tools") or {}).get("fs") or {}).get("workspaceOnly")


def deny_of(entry: dict) -> list:
    return list((entry.get("tools") or {}).get("deny") or [])


def norm(v):
    return sorted(v, key=json.dumps) if isinstance(v, list) else v
