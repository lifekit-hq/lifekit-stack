"""The committed otel-collector metrics pipeline adds every delta point when
several Claude Code processes write the same stream.

Bug this guards: with OTEL_METRICS_INCLUDE_SESSION_ID=false, concurrent Claude
Code processes on one model share every attribute, so their delta points land
on one stream. deltatocumulative dropped a point that started before the
stream's first point (older-start) or arrived after a later one
(out-of-order), and claude_code_token_usage_tokens_total read a few percent
below the api_request events in Loki.

Runs the pinned collector image from compose/docker-compose.yml on the
committed config, metrics pipeline only. Skips when docker or that image is
not present (no pull here). CI pulls it before the suite and names
otelcol-contrib, the image's collector, in LIFEKIT_CI_TOOLS, so there it fails
instead.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

import pytest
from ci_tools import tool_missing

yaml = pytest.importorskip("yaml")

REPO = Path(__file__).resolve().parents[2]
CONFIG = REPO / "compose/observability/otel-collector/otel-collector-config.yml"
IMAGE = yaml.safe_load((REPO / "compose/docker-compose.yml").read_text())["services"][
    "otel-collector"
]["image"]

# cache_read_tokens of real api_request events, one per point.
B1, A1, A2, C1, B2 = 62289, 80857, 175108, 104609, 699331
T = 1_797_400_000 * 10**9  # an export window's base time, ns
S = 10**9

# Arrival order of three processes' exports, as the live collector saw them:
# B's first point creates the stream; A's first point started before it
# (older-start); C's point ends before A's second one (out-of-order).
EXPORTS = [
    ("B", T + 30 * S, T + 90 * S, B1),
    ("A", T + 0 * S, T + 60 * S, A1),
    ("A", T + 60 * S, T + 120 * S, A2),
    ("C", T + 100 * S, T + 110 * S, C1),
    ("B", T + 90 * S, T + 150 * S, B2),
]


def otlp_request(start: int, end: int, value: int) -> bytes:
    """One Claude Code token.usage delta point, as OTLP/HTTP JSON."""
    attrs = lambda d: [{"key": k, "value": {"stringValue": v}} for k, v in d.items()]  # noqa: E731
    return json.dumps(
        {
            "resourceMetrics": [
                {
                    "resource": {
                        "attributes": attrs(
                            {"service.name": "claude-code", "consumer": "firstmate"}
                        )
                    },
                    "scopeMetrics": [
                        {
                            "scope": {"name": "com.anthropic.claude_code"},
                            "metrics": [
                                {
                                    "name": "claude_code.token.usage",
                                    "unit": "tokens",
                                    "sum": {
                                        "aggregationTemporality": 1,  # DELTA
                                        "isMonotonic": True,
                                        "dataPoints": [
                                            {
                                                "attributes": attrs(
                                                    {
                                                        "model": "claude-opus-5-5",
                                                        "type": "cacheRead",
                                                    }
                                                ),
                                                "startTimeUnixNano": str(start),
                                                "timeUnixNano": str(end),
                                                "asDouble": value,
                                            }
                                        ],
                                    },
                                }
                            ],
                        }
                    ],
                }
            ]
        }
    ).encode()


def metrics_only(cfg: dict) -> dict:
    """The committed config with only its metrics pipeline (the others need
    Tempo, Loki and the Docker log directory)."""
    pipeline = cfg["service"]["pipelines"]["metrics"]
    return {
        "receivers": {r: cfg["receivers"][r] for r in pipeline["receivers"]},
        "processors": {p: cfg["processors"][p] for p in pipeline["processors"]},
        "exporters": {e: cfg["exporters"][e] for e in pipeline["exporters"]},
        "service": {
            "telemetry": cfg["service"]["telemetry"],
            "pipelines": {"metrics": pipeline},
        },
    }


def scrape(url: str) -> str:
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.read().decode()


def collector_log(cid: str) -> str:
    # The collector logs to stderr only.
    return subprocess.run(
        ["docker", "logs", cid], capture_output=True, text=True
    ).stderr


def series_value(text: str, name: str) -> float | None:
    for line in text.splitlines():
        if line.startswith(name + "{") or line.startswith(name + " "):
            return float(line.rsplit(" ", 1)[1])
    return None


def test_concurrent_writers_lose_no_delta_points():
    if not shutil.which("docker"):
        tool_missing("otelcol-contrib", "docker is not available")
    if subprocess.run(
        ["docker", "image", "inspect", IMAGE], capture_output=True
    ).returncode:
        tool_missing("otelcol-contrib", f"{IMAGE} is not present")
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "config.yml").write_text(
            yaml.safe_dump(metrics_only(yaml.safe_load(CONFIG.read_text())))
        )
        cid = subprocess.run(
            [
                "docker", "run", "-d", "--user", f"{os.getuid()}:{os.getgid()}",
                "-p", "127.0.0.1::4318", "-p", "127.0.0.1::8888", "-p", "127.0.0.1::8889",
                "-v", f"{tmp}:/etc/otel:ro", IMAGE, "--config=/etc/otel/config.yml",
            ],
            capture_output=True, text=True, check=True,
        ).stdout.strip()  # fmt: skip
        try:
            port = {}
            for p in (4318, 8888, 8889):
                out = subprocess.run(
                    ["docker", "port", cid, f"{p}/tcp"],
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout
                port[p] = out.splitlines()[0].rsplit(":", 1)[1]
            # Not 8888 answering: the collector serves it before the OTLP
            # receiver listens on 4318, and a point sent in that gap is reset.
            # It logs this line once every receiver has started.
            for _ in range(100):
                if "Everything is ready" in collector_log(cid):
                    break
                time.sleep(0.1)
            for _, start, end, value in EXPORTS:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port[4318]}/v1/metrics",
                    data=otlp_request(start, end, value),
                    headers={"Content-Type": "application/json"},
                )
                urllib.request.urlopen(req, timeout=5).close()
            seen = None
            for _ in range(100):
                seen = series_value(
                    scrape(f"http://127.0.0.1:{port[8888]}/metrics"),
                    "otelcol_deltatocumulative_datapoints_processed",
                )
                if seen == len(EXPORTS):
                    break
                time.sleep(0.1)
            assert seen == len(EXPORTS), collector_log(cid)
            # The exporter takes the batch right after deltatocumulative counts
            # it, so a scrape can briefly precede it.
            for _ in range(20):
                total = series_value(
                    scrape(f"http://127.0.0.1:{port[8889]}/metrics"),
                    "claude_code_token_usage_tokens_total",
                )
                if total == B1 + A1 + A2 + C1 + B2:
                    break
                time.sleep(0.1)
        finally:
            subprocess.run(["docker", "rm", "-f", cid], capture_output=True)
    assert total == B1 + A1 + A2 + C1 + B2
