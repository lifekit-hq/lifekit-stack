"""The cron model rule of reconcile.py (cron_model_agents): which model-turn rows
of the rule's agents run on another model than the repo's cron model."""

from __future__ import annotations


def agent_made(row: dict) -> bool:
    """The row was made by an agent's automations tool in a conversation: only
    that call records the owner's session key (`openclaw cron add` records none)."""
    owner = row.get("owner")
    return isinstance(owner, dict) and bool(owner.get("sessionKey"))


def model_finding(
    row: dict, agent: str | None, declared: dict | None, model: str
) -> tuple[str, str] | None:
    """(state, detail) when a model-turn row of `agent` runs on another model than
    `model`; `declared` is the row's manifest entry, if any. A row whose
    declaration names its own model is the declaration's to compare."""
    payload = row.get("payload") or {}
    if payload.get("kind") != "agentTurn" or "model" in (
        (declared or {}).get("turn") or {}
    ):
        return None
    if payload.get("model") == model:
        return None
    detail = f"model {payload.get('model')!r}, want {model!r} (rule cron_model_agents)"
    if declared is not None or not agent_made(row):
        return "drift", detail
    # OpenClaw 2026.12.14 drops the requester a conversation granted its row on
    # any operator edit of the model, so the row's next run may start without the
    # owner's authority: apply never edits it.
    detail += f"; {agent} made it in a conversation, so apply leaves it"
    if not payload.get("model"):
        detail += (
            " with no model (it runs on its session's /model override, else"
            " the subagent model)"
        )
    return "note", detail
