"""Agent-to-agent for reconcile.py: the global allow list each enabled agent's send
implies, the drift against the gateway's tools.agentToAgent, and the patch that sets it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from entries import deny_of, fs_only_of, norm, send_of

if TYPE_CHECKING:
    from reconcile import Live


def a2a_allow(rows: list[dict]) -> list[str]:
    """The global allow list: every enabled agent that may message someone."""
    return sorted(r["name"] for r in rows if r["enabled"] and send_of(r["entry"]))


def isolated(rows: list[dict]) -> list[str]:
    """The agents nothing may reach: they ship send []."""
    return sorted(r["name"] for r in rows if send_of(r["entry"]) == [])


def a2a_drift(rows: list[dict], live: Live) -> list[str]:
    if not live.a2a_on:
        return []
    allow, want = live.allow, a2a_allow(rows)
    if not isinstance(allow, list) or not allow:
        return [
            "tools.agentToAgent.enabled is true with no allow list: every agent "
            f"is reachable; want {want}"
        ]
    shut = isolated(rows)
    if any(a in shut or a == "*" or a.endswith("*") for a in allow):
        return [f"tools.agentToAgent.allow {allow} reaches {', '.join(shut)}"]
    if sorted(allow) != want:
        return [f"tools.agentToAgent.allow {sorted(allow)}, want {want}"]
    return []


def a2a_patch(rows: list[dict], live: Live) -> dict:
    """The config patch for each live agent's send and, when on, the allow list;
    also sharedUserDir for an agent whose entry file ships it (the one USER.md every
    agent reads), tools.fs.workspaceOnly for an agent whose tools file ships it (every
    agent without a tool cap keeps its file tools in its workspace, issue 1096), and the
    tools.deny entries a tools file ships that its live entry lacks (every agent but
    Kit denies the calendar writer and Gmail send). A deny list is
    patched whole, as the live one plus the missing entries: a patch replaces arrays,
    and apply only narrows. An entry whose tools file ships tools.allow is a cap the
    operator applies whole after its canary, so a deny missing there stays drift and
    keeps its command ungranted (gateway_steps)."""
    patch = {}
    sends = {
        r["name"]: send_of(r["entry"])
        for r in rows
        if r["enabled"]
        and isinstance(live.entries.get(r["name"]), dict)
        and norm(send_of(live.entries[r["name"]])) != norm(send_of(r["entry"]))
    }
    if sends:
        patch["agents"] = {
            "entries": {
                n: {"tools": {"agentToAgent": {"send": s}}} for n, s in sends.items()
            }
        }
    for r in rows:
        want_fs = fs_only_of(r["entry"])
        live_entry = live.entries.get(r["name"])
        if (
            r["enabled"]
            and want_fs is not None
            and isinstance(live_entry, dict)
            and fs_only_of(live_entry) != want_fs
        ):
            tools = (
                patch.setdefault("agents", {"entries": {}})["entries"]
                .setdefault(r["name"], {})
                .setdefault("tools", {})
            )
            tools["fs"] = {"workspaceOnly": want_fs}
    for r in rows:
        want_dir = r["entry"].get("sharedUserDir")
        live_entry = live.entries.get(r["name"])
        if (
            r["enabled"]
            and want_dir is not None
            and isinstance(live_entry, dict)
            and live_entry.get("sharedUserDir") != want_dir
        ):
            patch.setdefault("agents", {"entries": {}})["entries"].setdefault(
                r["name"], {}
            )["sharedUserDir"] = want_dir
    for r in rows:
        live_entry = live.entries.get(r["name"])
        if (
            not r["enabled"]
            or not isinstance(live_entry, dict)
            or "allow" in (r["entry"].get("tools") or {})
        ):
            continue
        have = deny_of(live_entry)
        if missing := [d for d in deny_of(r["entry"]) if d not in have]:
            tools = (
                patch.setdefault("agents", {"entries": {}})["entries"]
                .setdefault(r["name"], {})
                .setdefault("tools", {})
            )
            tools["deny"] = have + missing
    want = a2a_allow(rows)
    if live.a2a_on and (not isinstance(live.allow, list) or sorted(live.allow) != want):
        patch["tools"] = {"agentToAgent": {"allow": want}}
    return patch
