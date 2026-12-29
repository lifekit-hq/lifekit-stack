"""memory-mcp: the chat apps' one door into Infinitary, a custom MCP connector
(docs/runbook.md, "memory-mcp (the chat apps' connector)"; MEMO-26).

Three tools and nothing else. `send_to_infinitary` sends one note to the
Infinitary Inbox, where the first mate turns it into a memory task: the vault
is written only by those tasks, never by a chat app. `vault_search` and
`vault_read` read the vault's knowledge pages (vault.py's allowlist). No tool
takes a command, a URL or a path outside that list.

The note travels over SSH to the host's kit-relay forced command under its
`connector` sender (request ids `cn-`, its own rate bucket, 30 notes an hour),
the same door Kit, the dashboard and the other senders use. The request id is
the UTC day and the note's digest, so a retry of the same words is a replay,
never a second note.

The gate in front of the MCP app is compose/mcp-gate/gate.py, shared with
learn-mcp; this service's bearer is MEMORY_MCP_TOKEN, and its allowed client
range (MEMORY_MCP_ALLOW_CIDRS) is Anthropic's outbound range plus whatever the
owner adds for another chat app.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import os
import subprocess
from typing import Any

import errors_report
import gate
import vault
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

# Anthropic's published outbound IP ranges for claude.ai connectors.
DEFAULT_CIDRS = "160.79.104.0/21,153.61.208.0/20"
MCP_PATH = "/mcp"
MAX_NOTE = 8000
SSH_CONFIG = "/run/lifekit/mcp-relay/ssh_config"
TOOLS = ("send_to_infinitary", "vault_search", "vault_read")

log = logging.getLogger("memory-mcp")
METRICS = gate.Metrics("memory_mcp", TOOLS)


def request_id(note: str, today: dt.date) -> str:
    return f"cn-{today:%Y%m%d}-{hashlib.sha256(note.encode()).hexdigest()[:16]}"


def send_note(note: str) -> str:
    """One note to the Inbox through the relay; the relay's reply, reduced to one line."""
    if not note.strip():
        METRICS.tool("send_to_infinitary", "refused")
        raise ToolError("the note is empty; nothing sent")
    if len(note) > MAX_NOTE or "\x00" in note:
        METRICS.tool("send_to_infinitary", "refused")
        raise ToolError(
            f"the note is over {MAX_NOTE} characters or holds a NUL; nothing sent"
        )
    rid = request_id(note, dt.datetime.now(dt.timezone.utc).date())
    try:
        r = subprocess.run(
            [
                "ssh",
                "-F",
                os.environ.get("MEMORY_MCP_SSH_CONFIG", SSH_CONFIG),
                "relay",
                f"note {rid}",
            ],
            input=note.encode(),
            capture_output=True,
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired:
        METRICS.tool("send_to_infinitary", "error")
        raise ToolError(
            "Infinitary did not answer in time; nothing confirmed, send the same note again"
        )
    except OSError:
        METRICS.tool("send_to_infinitary", "error")
        raise ToolError("the relay cannot be reached; nothing sent")
    out = r.stdout.decode("utf-8", "replace")
    if r.returncode == 0:
        METRICS.tool("send_to_infinitary", "ok")
        replay = '"outcome":"replay"' in out
        return (
            f"Already in the Infinitary Inbox as {rid}; not sent twice."
            if replay
            else f"Sent to the Infinitary Inbox as {rid}. A memory task writes it to the vault."
        )
    # The relay's refusal names the rule (rate limit, app closed), never a secret.
    why = r.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or [
        f"exit {r.returncode}"
    ]
    METRICS.tool(
        "send_to_infinitary", "refused" if r.returncode in (64, 65) else "error"
    )
    raise ToolError(
        f"not sent: {why[0][:300]}. Nothing was kept; the same note is safe to send again."
    )


def build_mcp() -> MCPServer:
    mcp = MCPServer(
        "memory-mcp",
        instructions=(
            "The owner's memory. To remember something, call send_to_infinitary "
            "with the owner's own words; it goes to Infinitary, whose memory "
            "tasks write the vault, so never claim the vault page changed. To "
            "recall, call vault_search, then vault_read on a returned path."
        ),
    )

    @mcp.tool(
        annotations=ToolAnnotations(
            title="Send to Infinitary",
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    def send_to_infinitary(note: str) -> str:
        """Send one note to the owner's Infinitary Inbox: something to remember,
        a decision or a task, in the owner's own words and complete on its own
        (what, and why or since when). It is not written to the vault now; a
        memory task there does that. The same text on the same day sends once."""
        return send_note(note)

    @mcp.tool(
        annotations=ToolAnnotations(
            title="Search the vault", read_only_hint=True, open_world_hint=False
        )
    )
    def vault_search(query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Search the owner's memory vault (knowledge pages only) for pages that
        hold every word of the query. Returns path, line and a snippet per page,
        best first. Read-only."""
        try:
            out = vault.search(query, limit)
        except ValueError as e:
            METRICS.tool("vault_search", "refused")
            raise ToolError(str(e))
        except Exception:
            METRICS.tool("vault_search", "error")
            log.exception("vault_search failed")
            raise ToolError("the vault cannot be read")
        METRICS.tool("vault_search", "ok")
        return out

    @mcp.tool(
        annotations=ToolAnnotations(
            title="Read a vault page", read_only_hint=True, open_world_hint=False
        )
    )
    def vault_read(path: str) -> str:
        """Read one vault page by its path, such as `CORE.md` or
        `domains/profile.md`, as returned by vault_search or listed in
        `index.md`. Read-only; only knowledge pages are readable."""
        try:
            out = vault.read_page(path)
        except LookupError as e:
            METRICS.tool("vault_read", "refused")
            raise ToolError(str(e))
        except Exception:
            METRICS.tool("vault_read", "error")
            log.exception("vault_read failed")
            raise ToolError("the vault cannot be read")
        METRICS.tool("vault_read", "ok")
        return out

    return mcp


def ready() -> str:
    """Empty when the connector can serve; else why not."""
    if not os.environ.get("MEMORY_MCP_TOKEN"):
        return "no MEMORY_MCP_TOKEN"
    if not (vault.vault_root() / "CORE.md").is_file():
        return "no vault"
    if not os.path.isfile(os.environ.get("MEMORY_MCP_SSH_CONFIG", SSH_CONFIG)):
        return "no relay key"
    return ""


def build_app():
    inner = build_mcp().streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )
    return gate.Gate(
        inner,
        token=os.environ.get("MEMORY_MCP_TOKEN", ""),
        cidrs=gate.parse_cidrs(os.environ.get("MEMORY_MCP_ALLOW_CIDRS", DEFAULT_CIDRS)),
        rate_per_min=int(os.environ.get("MEMORY_MCP_RATE_PER_MIN", "60")),
        max_body=int(os.environ.get("MEMORY_MCP_MAX_BODY", "65536")),
        ready=ready,
        metrics=METRICS,
        log=log,
    )


def main() -> None:
    import uvicorn

    gate.configure_logging()
    errors_report.init("memory-mcp")
    if not os.environ.get("MEMORY_MCP_TOKEN"):
        log.warning("no MEMORY_MCP_TOKEN: every MCP request gets 401")
    uvicorn.run(
        build_app(),
        host="0.0.0.0",  # noqa: S104 - the container's own interface; no host port
        port=int(os.environ.get("MEMORY_MCP_PORT", "8098")),
        log_config=None,
        access_log=False,
        proxy_headers=False,
        server_header=False,
    )


if __name__ == "__main__":
    main()
