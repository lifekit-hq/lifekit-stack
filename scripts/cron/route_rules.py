"""Where a cron row's messages go: the delivery_channels and own_account rules
reconcile.py holds every live row to.

delivery_channels: an enabled row that announces, or has a failure alert, names
one of the rule's channels; "last" or none is drift (issue 896).

own_account: a row whose agent has a bot of its own on a channel (a binding
that names the account) sends its announce and its failure alert from that bot.
From another agent's bot the message lands in that agent's chat, and the
gateway keeps no transcript of it ("Conversation context skipped: the
destination belongs to a different agent", OpenClaw 2026.12.14). The failure
alerts the repo declared all went out on Kit's account `default`: ledger-pulse's
trigger timeout alerts reached the owner from Kit's bot for Ledger's row (five
between 2026-12-22 and 2026-12-28), and a leetcode-daily one did for learnclaw's.
An agent with no binding of its own (the reader) has no bot to send from, so its
rows are not held to it.

A message that names no account goes out on the agent's own bot: OpenClaw
2026.12.14 resolves a missing delivery or failure-alert accountId to the
agent's main session's last account, else its first bound account (a failure
alert to the delivery's chat takes the delivery's, which the delivery is held
to). So only an account that names another agent's bot is drift. The agent an
account's chat belongs to is the binding OpenClaw routes it by: one naming the
account, else one for every account ("*"), first in config order. A binding
scoped to a peer, guild, team or roles routes single chats, not an account, and
is not read.
"""

from __future__ import annotations

SCOPED = ("peer", "guildId", "teamId", "roles")


def account_id(value: object) -> str:
    # A binding with no accountId routes the default account (OpenClaw).
    return str(value or "default").strip().lower()


def routes(config: dict) -> dict[str, dict[str, str]]:
    """{channel: {account: agent}} from openclaw.json's bindings."""
    bound: dict[str, dict[str, str]] = {}
    for b in config.get("bindings") or []:
        match = b.get("match") or {}
        if b.get("type", "route") != "route" or any(match.get(k) for k in SCOPED):
            continue
        channel = str(match.get("channel") or "").strip().lower()
        bound.setdefault(channel, {}).setdefault(
            account_id(match.get("accountId")), b.get("agentId")
        )
    return bound


def announces(row: dict) -> list[tuple[str, str, str | None]]:
    """(what, channel, accountId) for the row's announce and its failure alert."""
    d = row.get("delivery") or {}
    fa = row.get("failureAlert")
    delivers = d.get("mode") == "announce"
    out = []
    if delivers:
        out.append(("delivery", d.get("channel") or "last", d.get("accountId")))
    if isinstance(fa, dict) and fa.get("mode", "announce") == "announce":
        channel = fa.get("channel") or (d.get("channel") if delivers else None)
        out.append(("failure alert", channel or "last", fa.get("accountId")))
    return out


def own_account_finding(
    what: str, channel: str, account: str | None, agent: str | None, live: dict
) -> str | None:
    bound = live.get(channel) or {}
    own = [a for a, who in bound.items() if who == agent and a != "*"]
    if not own or not account:
        return None
    sent_on = account_id(account)
    owner = bound.get(sent_on) or bound.get("*")
    if owner == agent:
        return None
    return (
        f"{what} goes out on {channel} account {sent_on!r}, {owner}'s bot:"
        f" want {own[0]!r}, {agent}'s own (rule own_account)"
    )


def route_findings(
    row: dict, agent: str | None, channels: list[str], live: dict | None
) -> list[tuple[str, str]]:
    """(state, detail) for each of the row's messages a rule flags: drift on an
    enabled row, a note on a disabled one."""
    found = []
    for what, channel, account in announces(row):
        if channels and channel not in channels:
            found.append(
                f"{what} channel {channel!r} is not supported"
                f" (want one of {', '.join(channels)})"
            )
        elif live is not None:
            detail = own_account_finding(what, channel, account, agent, live)
            if detail:
                found.append(detail)
    if row.get("enabled") is not False:
        return [("drift", d) for d in found]
    return [("note", d + "; the row is disabled") for d in found]
