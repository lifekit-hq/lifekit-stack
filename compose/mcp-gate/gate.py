"""The gate in front of a custom-connector MCP server, shared by learn-mcp and memory-mcp
(docs/runbook.md, "learn-mcp (the study coach's connector)" and "memory-mcp").

The gate runs before the MCP app sees a byte, in this order:
  1. /health, /ready and /metrics answer only a direct caller (Prometheus and
     the platform contract on lifekit-shared). A request that came through
     the edge carries X-Forwarded-For and gets 404 there.
  2. When Funnel passed the client address, a request from outside the allowed
     CIDRs (Anthropic's published outbound ranges) gets 403. Tailscale's serve
     proxy sets X-Forwarded-For to the connecting address, replacing whatever
     the client sent, and Traefik appends its own hop, so the client is the
     entry before the last (client_of). When Funnel passed none, the bearer
     alone decides and the access log records `client_address: absent`.
  3. Every other request needs `Authorization: Bearer <token>`, compared in
     constant time; anything else gets 401. With no token set, every request
     gets 401.
  4. A body over max_body gets 413; over rate_per_min requests a minute get 429.

The access log is one JSON line per request: time, trace id, source address,
method, status, the MCP method and the tool name. Tool arguments and results
are never logged. The trace id is the caller's W3C traceparent one, or a fresh
one. A successful /health, /ready or /metrics answer is logged only when the
caller sent a traceparent.
"""

from __future__ import annotations

import datetime as dt
import hmac
import ipaddress
import json
import logging
import logging.config
import re
import threading
import time
import uuid
from collections import Counter, deque
from typing import Any

LOCAL_PATHS = ("/health", "/ready", "/metrics")
# W3C trace context (version-traceid-parentid-flags); the trace id is group 1.
TRACEPARENT = re.compile(r"^[0-9a-f]{2}-([0-9a-f]{32})-[0-9a-f]{16}-[0-9a-f]{2}$")
OUTCOMES = ("ok", "unauthorized", "forbidden", "rate_limited", "too_large")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        out.update(getattr(record, "fields", {}))
        if record.exc_info:
            out["error"] = self.formatException(record.exc_info).splitlines()[-1]
        return json.dumps(out)


def configure_logging() -> None:
    """JSON lines on stdout for every logger, uvicorn's errors included."""
    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {"json": {"()": JsonFormatter}},
            "handlers": {
                "out": {
                    "class": "logging.StreamHandler",
                    "formatter": "json",
                    "stream": "ext://sys.stdout",
                }
            },
            "root": {"handlers": ["out"], "level": "INFO"},
            "loggers": {
                # Our access line replaces uvicorn's; its errors stay, as JSON.
                "uvicorn.access": {"handlers": [], "propagate": False},
                "uvicorn": {"handlers": ["out"], "level": "INFO", "propagate": False},
                # The SDK logs each request at INFO; one access line is enough.
                "mcp": {"level": "WARNING"},
            },
        }
    )


class Metrics:
    """Gate-outcome and tool-call counters in Prometheus text format.

    `name` is the metric prefix (learn_mcp); `tools` the tool names rendered
    with every result so a series exists before its first call.
    """

    def __init__(self, name: str, tools: tuple[str, ...]) -> None:
        self.name = name
        self.tool_names = tools
        self.lock = threading.Lock()
        self.requests: Counter[str] = Counter()
        self.tools: Counter[tuple[str, str]] = Counter()

    def request(self, outcome: str) -> None:
        with self.lock:
            self.requests[outcome] += 1

    def tool(self, name: str, result: str) -> None:
        with self.lock:
            self.tools[(name, result)] += 1

    def render(self) -> str:
        n = self.name
        with self.lock:
            lines = [
                f"# HELP {n}_requests_total Requests by gate outcome.",
                f"# TYPE {n}_requests_total counter",
            ]
            for outcome in OUTCOMES:
                lines.append(
                    f'{n}_requests_total{{outcome="{outcome}"}} '
                    f"{self.requests[outcome]}"
                )
            lines += [
                f"# HELP {n}_tool_calls_total Tool calls by tool and result.",
                f"# TYPE {n}_tool_calls_total counter",
            ]
            for tool in self.tool_names:
                for result in ("ok", "refused", "error"):
                    lines.append(
                        f'{n}_tool_calls_total{{tool="{tool}",result="{result}"}} '
                        f"{self.tools[(tool, result)]}"
                    )
        return "\n".join(lines) + "\n"


def parse_cidrs(text: str) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    return [ipaddress.ip_network(c.strip()) for c in text.split(",") if c.strip()]


class Gate:
    def __init__(
        self,
        app,
        *,
        token: str,
        cidrs: list,
        rate_per_min: int,
        max_body: int,
        ready,
        metrics: Metrics,
        log: logging.Logger,
    ) -> None:
        self.app = app
        self.metrics = metrics
        self.log = log
        self.expected = f"Bearer {token}".encode() if token else None
        self.cidrs = cidrs
        self.rate = rate_per_min
        self.max_body = max_body
        self.ready = ready
        self.recent: deque[float] = deque()

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.monotonic()
        headers = {k.decode("latin-1").lower(): v for k, v in scope["headers"]}
        forwarded = headers.get("x-forwarded-for", b"").decode("latin-1")
        src, client_address = client_of(forwarded, scope)
        traced = TRACEPARENT.match(
            headers.get("traceparent", b"").decode("latin-1").strip()
        )
        entry = {
            "trace_id": traced.group(1) if traced else uuid.uuid4().hex,
            "src": src,
            "method": scope["method"],
            "path": scope["path"],
        }
        if forwarded and client_address is None:
            entry["client_address"] = "absent"

        async def reply(status: int, body: bytes, ctype: str = "text/plain") -> None:
            await send(
                {
                    "type": "http.response.start",
                    "status": status,
                    "headers": [(b"content-type", ctype.encode())],
                }
            )
            await send({"type": "http.response.body", "body": body})
            # Probes every few seconds would drown the access log; a traced
            # one is the contract's, and its line is that item's evidence.
            if scope["path"] in LOCAL_PATHS and status == 200 and not traced:
                return
            self._log(entry, status, started)

        if scope["path"] in LOCAL_PATHS:
            if forwarded:
                await reply(404, b"not found\n")
            elif scope["path"] == "/health":
                await reply(200, b"ok\n")
            elif scope["path"] == "/ready":
                why = self.ready()
                await reply(503 if why else 200, (why or "ready").encode() + b"\n")
            else:
                await reply(
                    200, self.metrics.render().encode(), "text/plain; version=0.0.4"
                )
            return

        # The range check applies only when Funnel passed the client address;
        # without one the bearer alone decides, and the log line says so.
        if client_address is not None and self.cidrs and not self._allowed(src):
            self.metrics.request("forbidden")
            await reply(403, b"forbidden\n")
            return
        given = headers.get("authorization", b"")
        if self.expected is None or not hmac.compare_digest(given, self.expected):
            self.metrics.request("unauthorized")
            await reply(401, b"unauthorized\n")
            return
        if not self._take():
            self.metrics.request("rate_limited")
            await reply(429, b"too many requests\n")
            return

        body = b""
        more = True
        while more:
            msg = await receive()
            if msg["type"] != "http.request":
                return  # the client went away
            body += msg.get("body", b"")
            more = msg.get("more_body", False)
            if len(body) > self.max_body:
                self.metrics.request("too_large")
                await reply(413, b"request too large\n")
                return
        self.metrics.request("ok")
        entry.update(describe(body))

        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        status = {"code": 0}

        async def capture(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        try:
            await self.app(scope, replay, capture)
        finally:
            self._log(entry, status["code"] or 500, started)

    def _allowed(self, src: str) -> bool:
        try:
            ip = ipaddress.ip_address(src)
        except ValueError:
            return False
        return any(ip in net for net in self.cidrs)

    def _take(self) -> bool:
        now = time.monotonic()
        while self.recent and now - self.recent[0] > 60:
            self.recent.popleft()
        if len(self.recent) >= self.rate:
            return False
        self.recent.append(now)
        return True

    def _log(self, entry: dict[str, Any], status: int, started: float) -> None:
        fields = {
            **entry,
            "status": status,
            "ms": round((time.monotonic() - started) * 1000),
        }
        self.log.info("request", extra={"fields": fields})


def client_of(forwarded: str, scope) -> tuple[str, str | None]:
    """(the address to log, the Funnel client address or None when absent).

    Through the edge, X-Forwarded-For is `<funnel client>, <edge hop>`:
    Tailscale's serve proxy sets it to the one connecting address (replacing
    whatever the caller sent) when it has one, and Traefik always appends the
    address it was reached from. So the client is the entry just before the
    last; a header holding only the edge's hop means Funnel passed none.
    A direct caller (no header) logs its socket address.
    """
    hops = [h.strip() for h in forwarded.split(",") if h.strip()]
    if not hops:
        return (scope.get("client") or ("", 0))[0], None
    if len(hops) < 2:
        return hops[-1], None
    return hops[-2], hops[-2]


def describe(body: bytes) -> dict[str, str]:
    """The JSON-RPC method and, for a tool call, the tool's name. Nothing else."""
    try:
        msg = json.loads(body)
    except ValueError:
        return {}
    calls = msg if isinstance(msg, list) else [msg]
    out: dict[str, str] = {}
    methods = [c.get("method") for c in calls if isinstance(c, dict)]
    if methods and all(isinstance(m, str) for m in methods):
        out["rpc"] = ",".join(methods)[:200]
    tools = [
        c["params"].get("name")
        for c in calls
        if isinstance(c, dict)
        and c.get("method") == "tools/call"
        and isinstance(c.get("params"), dict)
        and isinstance(c["params"].get("name"), str)
    ]
    if tools:
        out["tool"] = ",".join(tools)[:200]
    return out
