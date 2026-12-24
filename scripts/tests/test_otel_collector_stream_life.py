"""The committed otel-collector config keeps a quiet delta stream in
deltatocumulative until after its prometheus exporter has stopped serving the
stream's series.

Bug this guards: deltatocumulative's max_stale (24h) was shorter than the
exporter's metric_expiration (192h). A Claude Code series quiet for more than a
day lost its stream while the exporter kept serving its last cumulative value,
so the next delta started from zero and Prometheus counted only the new value
minus the served one. One crew series held a compaction call's 299,115
cacheRead tokens for 34.6 h; the next call's 300,014 read as +899.

The exporter removes an expired series only when it is scraped, so the stream
has to outlive metric_expiration by at least the scrape interval of the
Prometheus job that reads the exporter.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

REPO = Path(__file__).resolve().parents[2]
COLLECTOR = REPO / "compose/observability/otel-collector/otel-collector-config.yml"
PROMETHEUS = REPO / "compose/observability/prometheus/prometheus.yml"
EXPORTER_JOB = "otel-collector-metrics"

# (seconds per unit, number pattern). Go's time.ParseDuration (the collector)
# has no d, w or y; Prometheus durations have no fractions or units below ms.
GO = (
    {"h": 3600, "m": 60, "s": 1, "ms": 1e-3, "us": 1e-6, "µs": 1e-6, "ns": 1e-9},
    r"[0-9]+(?:\.[0-9]*)?|\.[0-9]+",
)
PROMETHEUS_DURATION = (
    {
        "y": 365 * 86400,
        "w": 7 * 86400,
        "d": 86400,
        "h": 3600,
        "m": 60,
        "s": 1,
        "ms": 1e-3,
    },
    r"[0-9]+",
)


def seconds(text: str, grammar: tuple[dict[str, float], str]) -> float:
    units, number = grammar
    unit = "|".join(sorted(map(re.escape, units), key=len, reverse=True))
    part = rf"({number})({unit})"
    if not re.fullmatch(rf"(?:{part})+", text):
        raise ValueError(f"not a duration in these units: {text!r}")
    return sum(float(n) * units[u] for n, u in re.findall(part, text))


def test_collector_keeps_a_stream_until_the_exporter_stops_serving_it():
    collector = yaml.safe_load(COLLECTOR.read_text())
    prometheus = yaml.safe_load(PROMETHEUS.read_text())
    max_stale = seconds(collector["processors"]["deltatocumulative"]["max_stale"], GO)
    expiration = seconds(collector["exporters"]["prometheus"]["metric_expiration"], GO)
    (job,) = [j for j in prometheus["scrape_configs"] if j["job_name"] == EXPORTER_JOB]
    scrape = seconds(
        job.get("scrape_interval", prometheus["global"]["scrape_interval"]),
        PROMETHEUS_DURATION,
    )
    assert max_stale >= expiration + scrape, (
        f"max_stale {max_stale:.0f}s must cover metric_expiration "
        f"{expiration:.0f}s plus one {scrape:.0f}s scrape"
    )
