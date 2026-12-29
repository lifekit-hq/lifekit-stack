"""learn-mcp: a claude.ai custom connector over learnclaw's learning record
(docs/runbook.md, "learn-mcp (the study coach's connector)").

Two tools and nothing else: `learning_context` reads today's problem, the open
problems, the week, the page's In-progress lines and the LearnHarness gaps;
`record_artefact` appends one row through skills/learning-record/record.py, the
record's only write path, unchanged. No tool takes a path, runs a command of
the caller's choosing, or reads anything but the learning page and the mirror.

The gate (compose/mcp-gate/gate.py, shared with memory-mcp) runs before the MCP
app sees a byte, in this order:
  1. /health, /ready and /metrics answer only a direct caller (Prometheus and
     the platform contract on lifekit-shared). A request that came through
     the edge carries X-Forwarded-For and gets 404 there.
  2. When Funnel passed the client address, a request from outside
     LEARN_MCP_ALLOW_CIDRS (Anthropic's published outbound ranges) gets 403.
     Tailscale's serve proxy sets X-Forwarded-For to the connecting address,
     replacing whatever the client sent, and Traefik appends its own hop, so
     the client is the entry before the last (client_of). When Funnel passed
     none, the bearer alone decides and the access log records
     `client_address: absent` (a known gap, re-checked at install:
     docs/runbook.md "learn-mcp (the study coach's connector)").
  3. Every other request needs `Authorization: Bearer <LEARN_MCP_TOKEN>`,
     compared in constant time; anything else gets 401. With no token set,
     every request gets 401.
  4. A body over LEARN_MCP_MAX_BODY gets 413; over LEARN_MCP_RATE_PER_MIN
     requests a minute get 429.

The access log is one JSON line per request: time, trace id, source address,
method, status, the MCP method and the tool name. Tool arguments and results
are never logged. The trace id is the caller's W3C traceparent one, or a fresh
one. A successful /health, /ready or /metrics answer is logged only when the
request carried a traceparent: the platform contract's probe does
(docs/platform-contract.md, the logs item), so a container the deploy has just
recreated meets that item before any MCP traffic, while the Docker healthcheck
and the Prometheus scrape, which send none, stay out of the log.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import context
import errors_report
import gate
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

HERE = Path(__file__).resolve().parent
RECORD_PY = Path(
    os.environ.get("LEETCODE_RECORD_PY") or HERE / "skills/learning-record/record.py"
)
# Anthropic's published outbound IP ranges for claude.ai connectors.
DEFAULT_CIDRS = "160.79.104.0/21,153.61.208.0/20"
MCP_PATH = "/mcp"
STATUSES = ("in progress", "done", "dropped")

log = logging.getLogger("learn-mcp")
METRICS = gate.Metrics("learn_mcp", ("learning_context", "record_artefact"))


# --- the tools -------------------------------------------------------------------------------


def build_mcp() -> MCPServer:
    mcp = MCPServer(
        "learn-mcp",
        instructions=(
            "The owner's learning record. Call learning_context first. Call "
            "record_artefact only after the owner has said, in their own words, "
            "what to record; never invent the pattern or the complexity."
        ),
    )

    @mcp.tool(
        annotations=ToolAnnotations(
            title="Learning context", read_only_hint=True, open_world_hint=False
        )
    )
    def learning_context() -> dict[str, Any]:
        """Today's LeetCode problem (or why there is none today, and the next
        pick), the open problems, this week's solved count, recent record rows,
        the learning page's In-progress lines, and recent gaps (wrong, unsure,
        don't-know and skipped answers) from the LearnHarness record with the
        newest session's date. Read-only."""
        try:
            out = context.learning_context()
        except SystemExit as e:  # the skills' own `fail`: a missing page or list
            METRICS.tool("learning_context", "error")
            raise ToolError(f"the learning record cannot be read (exit {e.code})")
        except Exception:
            METRICS.tool("learning_context", "error")
            log.exception("learning_context failed")
            raise ToolError("the learning record cannot be read")
        METRICS.tool("learning_context", "ok")
        return out

    @mcp.tool(
        annotations=ToolAnnotations(
            title="Record a learning row",
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=False,
        )
    )
    def record_artefact(
        topic: str,
        artefact: str,
        status: str = "in progress",
        grilled: str = "-",
        reading: str = "-",
        applied: str = "-",
        post: str = "-",
    ) -> str:
        """Append one row to the owner's artefact record, dated today. Only on
        the owner's explicit approval, with their own words. A daily problem is
        topic `leetcode: <slug>`; `done` needs `grilled` to hold the pattern and
        the time and space complexity as the owner said them. Status is one of
        "in progress", "done", "dropped". The record is append-only: a
        correction is a new row. Refusals (a pipe or line break in a cell, a
        missing field, a lint finding) write nothing."""
        return append_row(
            topic=topic,
            artefact=artefact,
            status=status,
            grilled=grilled,
            reading=reading,
            applied=applied,
            post=post,
        )

    return mcp


def append_row(**cells: str) -> str:
    if cells["status"] not in STATUSES:
        METRICS.tool("record_artefact", "refused")
        raise ToolError(f"status must be one of {', '.join(STATUSES)}")
    date = context.load_daily().today().isoformat()
    argv = [sys.executable, str(RECORD_PY), "append", f"--date={date}"]
    argv += [f"--{k}={v}" for k, v in cells.items()]
    try:
        r = subprocess.run(
            argv, capture_output=True, text=True, timeout=120, check=False
        )
    except subprocess.TimeoutExpired:
        METRICS.tool("record_artefact", "error")
        raise ToolError("the record did not answer in time; nothing confirmed")
    if r.returncode == 0:
        METRICS.tool("record_artefact", "ok")
        return r.stdout.strip()
    METRICS.tool("record_artefact", "refused" if r.returncode in (1, 2) else "error")
    # record.py's refusal names the rule, never the vault's other content.
    raise ToolError((r.stderr.strip() or f"record.py exited {r.returncode}")[:1000])


def ready() -> str:
    """Empty when the record can be read and written through its skill; else why not."""
    vault = Path(os.environ.get("LEARNING_VAULT") or "/vault")
    page = vault / os.environ.get("LEARNING_PAGE", "domains/learning/learning.md")
    if not os.environ.get("LEARN_MCP_TOKEN"):
        return "no LEARN_MCP_TOKEN"
    if not page.is_file():
        return "no learning page"
    if not (vault / "bin/lint.sh").is_file():
        return "no vault lint"
    if not os.access(page, os.W_OK) or not os.access(page.parent, os.W_OK):
        return "learning page not writable"
    return ""


def build_app():
    mcp = build_mcp()
    # Stateless JSON: one POST in, one JSON reply out, no session to pin, so a
    # restart or a second claude.ai worker never loses state. Host checking is
    # off because the bearer and the edge's path rule are the gate; the Host is
    # the public tailnet name, which this service does not need to know.
    inner = mcp.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )
    return gate.Gate(
        inner,
        token=os.environ.get("LEARN_MCP_TOKEN", ""),
        cidrs=gate.parse_cidrs(os.environ.get("LEARN_MCP_ALLOW_CIDRS", DEFAULT_CIDRS)),
        rate_per_min=int(os.environ.get("LEARN_MCP_RATE_PER_MIN", "60")),
        max_body=int(os.environ.get("LEARN_MCP_MAX_BODY", "65536")),
        ready=ready,
        metrics=METRICS,
        log=log,
    )


def main() -> None:
    import uvicorn

    gate.configure_logging()
    errors_report.init("learn-mcp")
    port = int(os.environ.get("LEARN_MCP_PORT", "8099"))
    if not os.environ.get("LEARN_MCP_TOKEN"):
        log.warning("no LEARN_MCP_TOKEN: every MCP request gets 401")
    uvicorn.run(
        build_app(),
        host="0.0.0.0",  # noqa: S104 - the container's own interface; no host port
        port=port,
        log_config=None,
        access_log=False,
        proxy_headers=False,
        server_header=False,
    )


if __name__ == "__main__":
    main()
