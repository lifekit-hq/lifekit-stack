#!/usr/bin/env python3
"""platform-contract - does every product on the box meet the platform contract?

The contract (vault system/architecture.md, locked 2026-09-13): health +
readiness, /metrics, JSON logs with trace id, OTLP traces, sits behind the
edge, owns its topics. Guardrail 1 (adopted 2026-09-16) enforces it at deploy:
the script lives here, lifekit-stack's deploy runs it on its own project, and
every product deploy runs it on its own project. There are no waivers.

A product declares itself with service labels in its OWN compose file, so the
facts about its endpoints live next to the code that serves them:

  lifekit.contract: "v1"                       # opt in; "none" = not a product
                                               #  (datastore, platform piece, upstream image)
  lifekit.contract.port: "5000"                # container port the paths below answer on
  lifekit.contract.health: /api/v1/health      # liveness, unauthenticated, 2xx, not HTML
  lifekit.contract.ready: /api/v1/health/ready # readiness, same rules, a different path
  lifekit.contract.ready.via: edge             # optional: readiness answers only an
                                               #  attributed proxy; probed through the edge
  lifekit.contract.metrics: /metrics           # Prometheus text, scraped by the box Prometheus
  lifekit.contract.metrics.auth: token         # optional: the path needs a credential only
                                               #  Prometheus holds; met by its up target
  lifekit.contract.ingress: edge               # edge (behind Traefik) | internal (no host port)
  lifekit.contract.service: finance-sentry-api # OTLP service.name (default: compose service)
  lifekit.contract.api: "true"                 # optional: the service answers an HTTP API, so
                                               #  it should serve a request-duration histogram
  lifekit.contract.errors: ERRORS_DSN          # errors item: the environment variable that holds
                                               #  the service's error tracker DSN; or `upstream`
                                               #  (the image is not our code) or `watched` (the
                                               #  service is the error path itself, an alert
                                               #  watches it)

The request-duration item is a warning, never a failure: a service that declares
`api: "true"` and serves no `http_server_request_duration_seconds` histogram on its
/metrics prints WARN, because the service-level alerts (docs/runbook.md "Service levels")
have nothing to read for it.

Two modes, both read-only:

  --static FILE   the pre-up gate: checks the declarations in a
                  `docker compose config --format json` document (FILE, or - for
                  stdin). A service that fails here never reaches `up`.
  (default)       the runtime gate: checks the RUNNING containers from the host -
                  HTTP GETs to the container's own IP, `docker inspect`,
                  `docker logs`, and the box Prometheus' targets API.

The metrics item is "metrics reach Prometheus" (captain, 2026-09-16): a
Prometheus target for the declared address and path is up. /metrics stays the
default for our own products.

The errors item (plan LIS-295): a `v1` service runs code we write and reports its errors to
the shared tracker, so it names the environment variable that holds its DSN, and that
variable is in the service's `environment`. It warns (the static run prints WARN and
passes) until finance-sentry and basket report their errors; then ERRORS_ENFORCED flips,
in the PR that lands the last of the two, and it fails like every other declaration item.

Items with no platform piece behind them (traces: collector checks not decided;
edge: no Traefik; topics: no broker) are SKIP with the reason until the PR that
lands the piece adds them to ENFORCED - one PR per piece. SKIP is never set per
product: there is no waiver label.

Usage (a product deploy - a missing script must fail the deploy, so no `|| true`):
  docker compose ... config --format json \\
    | python3 /srv/lifekit-stack/scripts/platform-contract.py --static -
  python3 /srv/lifekit-stack/scripts/platform-contract.py --project <its project>

Runtime exit 1 when a container of an enforced project (--enforce; default:
every project in scope) FAILs an enforced item or has no lifekit.contract label.
Containers of other projects are printed as a census and never fail the run.

A census container with no label is either an undeclared product (fix: add
labels to ITS compose file) or not a lifekit product at all (a third-party
tool this repo does not build or deploy). The second case is recorded in
OUT_OF_CONTRACT, keyed by compose project, so the census reports it as
classified instead of undeclared - never by relabeling the running container,
which only takes effect on recreate. There is still no waiver for a product:
an entry here is a class judgment ("this project ships no lifekit product"),
not an exemption for one that does.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

PROMETHEUS_URL = os.environ.get("PROMETHEUS_URL", "http://127.0.0.1:9090")
TIMEOUT = 4
LOG_LINES = 300
JSON_SHARE = 0.9

# Grows by one id per platform piece: traces once the trace rule is decided
# (otel-collector landed in #159), edge with Traefik, topics with Redpanda.
ENFORCED = {"health", "ready", "metrics", "scraped", "labels", "logs"}
SKIP_REASON = {
    "traces": "trace rule not decided yet (captain Q8)",
    "edge": "no edge proxy yet (build order step 2)",
    "topics": "no broker yet (build order step 3)",
}
# Prometheus reserves `job` and `instance` for the scrape target; with
# honor_labels unset (kept that way) an app's own copy is renamed exported_*.
RESERVED_LABELS = ("job", "instance")
# Per-service exceptions to the `labels` rule, keyed by Prometheus job. Each is
# removed when that service stops exporting the label; never add one without
# naming the rule and the removal condition here.
LABEL_EXCEPTIONS = {
    # labels rule: a consumer service's job metrics still carry a `job` label
    # (fix lives in its own repo). Remove once it renames that label.
    "finance-sentry-api": {"job"},
}
# Containers of other projects that are not lifekit products at all (a
# third-party tool, an external admin panel) - classified by class here, not
# by a `lifekit.contract=none` label, because this repo does not own that
# project's compose file and a label only takes effect on recreate. Keyed by
# compose project, one line reason each. Never add a project here that ships
# a lifekit product: that project declares itself in its own compose file
# instead (see docs/platform-contract.md, "Declaring a service"); there are
# no waivers for products.
OUT_OF_CONTRACT = {}
# The histogram the service-level recording rules read (ASP.NET Core and OpenTelemetry's
# HTTP server instrument, after Prometheus' unit suffix).
DURATION_HISTOGRAM = "http_server_request_duration_seconds_bucket"
PROM_TYPES = ("text/plain; version=0.0.4", "application/openmetrics-text")
# Serilog compact JSON writes @tr; OpenClaw and most OTel log bridges traceId /
# trace_id; ECS nests it as trace.id.
TRACE_KEYS = re.compile(
    r"^(@tr|trace_?id|traceparent|trace\.id|otel\.trace_id)$", re.IGNORECASE
)
LABEL = "lifekit.contract"
# The errors item fails a run only once finance-sentry and basket report their errors
# (docs/platform-contract.md, "The errors item"); until then it prints WARN.
ERRORS_ENFORCED = False
# Values of `lifekit.contract.errors` that name no variable, each a class of service.
ERRORS_CLASSES = ("upstream", "watched")
INGRESS = ("edge", "internal")
INSPECT_LISTED = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "lib", "docker-inspect-listed.sh"
)


def label(labels: dict, key: str = "") -> str:
    return (labels or {}).get(f"{LABEL}.{key}" if key else LABEL, "")


# ─── Static gate ─────────────────────────────────────────────────────────────


def errors_findings(spec: dict) -> list[str]:
    """The errors item for a `v1` service: its tracker DSN is named and present."""
    declared = label(spec.get("labels") or {}, "errors")
    if not declared:
        return [
            f"no {LABEL}.errors label (the environment variable holding its "
            f"error tracker DSN, or one of {'|'.join(ERRORS_CLASSES)})"
        ]
    if declared in ERRORS_CLASSES:
        return []
    env = spec.get("environment") or {}
    names = {e.split("=", 1)[0] for e in env} if isinstance(env, list) else set(env)
    if declared not in names:
        return [f"{LABEL}.errors={declared!r} is not in the service's environment"]
    return []


def static_findings(service: str, spec: dict) -> list[str]:
    """Declaration problems for one service of a `compose config` document."""
    labels = spec.get("labels") or {}
    declared = label(labels)
    if declared == "none":
        return []
    if declared != "v1":
        return [f"no {LABEL}=v1|none label"]
    out = []
    for key in ("port", "health", "ready", "metrics", "ingress"):
        if not label(labels, key):
            out.append(f"no {LABEL}.{key} label")
    port = label(labels, "port")
    if port and not port.isdigit():
        out.append(f"{LABEL}.port={port!r} is not a port number")
    for key in ("health", "ready", "metrics"):
        path = label(labels, key)
        if path and not path.startswith("/"):
            out.append(f"{LABEL}.{key}={path!r} is not a path")
    if label(labels, "health") and label(labels, "health") == label(labels, "ready"):
        out.append("readiness path is the liveness path")
    ingress = label(labels, "ingress")
    if ingress and ingress not in INGRESS:
        out.append(f"{LABEL}.ingress={ingress!r} is not one of {'|'.join(INGRESS)}")
    if ingress == "internal" and spec.get("ports"):
        out.append("ingress=internal but the service publishes host ports")
    if label(labels, "ready.via") not in ("", "edge"):
        out.append(f"{LABEL}.ready.via must be 'edge'")
    if label(labels, "metrics.auth") not in ("", "token"):
        out.append(f"{LABEL}.metrics.auth must be 'token'")
    if label(labels, "api") not in ("", "true"):
        out.append(f"{LABEL}.api must be 'true'")
    if ERRORS_ENFORCED:
        out += errors_findings(spec)
    return out


def static_warnings(service: str, spec: dict) -> list[str]:
    """Findings that do not fail the run yet: the errors item, until ERRORS_ENFORCED."""
    if ERRORS_ENFORCED or label(spec.get("labels") or {}) != "v1":
        return []
    return errors_findings(spec)


def run_static(source: str) -> int:
    if source == "-":
        doc = json.load(sys.stdin)
    else:
        with open(source) as fh:
            doc = json.load(fh)
    failed, warned = [], []
    for service, spec in sorted(doc.get("services", {}).items()):
        findings = static_findings(service, spec)
        warnings = static_warnings(service, spec)
        verdict = "none" if label(spec.get("labels"), "") == "none" else "ok"
        print(f"{service:28} {'FAIL' if findings else 'WARN' if warnings else verdict}")
        for f in findings:
            print(f"{'':28}   {f}")
            failed.append(f"{service}: {f}")
        for w in warnings:
            print(f"{'':28}   warning: {w}")
            warned.append(f"{service}: {w}")
    project = doc.get("name", "?")
    if warned:
        print(
            f"\nplatform contract (static, {project}): {len(warned)} errors-item "
            "warning(s); they fail the run once finance-sentry and basket report"
        )
        for w in warned:
            print(f"  - {w}")
    if failed:
        print(
            f"\nplatform contract (static, {project}): {len(failed)} declaration failure(s)"
        )
        for f in failed:
            print(f"  - {f}")
        return 1
    print(f"\nplatform contract (static, {project}): every service is declared")
    return 0


# ─── Runtime gate ────────────────────────────────────────────────────────────


def get(url: str, headers: dict | None = None) -> tuple[int, str]:
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            r.read(65536)
            return r.status, r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", "")
    except (OSError, ValueError):
        return 0, ""


def metrics_text(url: str) -> str:
    """The first 4 MiB of a /metrics body, or "" when it cannot be read."""
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
            return r.read(4 << 20).decode("utf-8", "replace")
    except (OSError, ValueError):
        return ""


def duration_verdict(labels: dict, base: str, path: str) -> tuple[str, str]:
    """WARN when a service that declares an API serves no request-duration histogram."""
    if label(labels, "api") != "true":
        return "SKIP", "no api declared"
    if label(labels, "metrics.auth") == "token":
        return "SKIP", "metrics need a token; Prometheus holds it"
    text = metrics_text(base + path)
    if any(line.startswith(DURATION_HISTOGRAM) for line in text.splitlines()):
        return "PASS", f"serves {DURATION_HISTOGRAM}"
    return "WARN", f"api declared but {DURATION_HISTOGRAM} is not served on {path}"


def inspect_listed(ids: list[str]) -> list[dict]:
    """`docker inspect` of the ids `docker ps` listed, less those removed since.

    The listing is box-wide and test containers start and end all day; one
    removed before the inspect crashed the deploy's check on 2026-12-24.
    scripts/lib/docker-inspect-listed.sh skips it and keeps any other inspect
    error, which still fails the run. A removed container is not running, so
    it prints as ENDED and is not checked, in any project.
    """
    res = subprocess.run(
        ["bash", INSPECT_LISTED, *ids], check=False, capture_output=True, text=True
    )
    if res.returncode:
        sys.stderr.write(res.stderr)
        res.check_returncode()
    found = json.loads(res.stdout)
    # `docker ps -q` prints the 12-character short id; inspect's Id is the full one.
    still_there = {c["Id"][:12] for c in found}
    for cid in ids:
        if cid[:12] not in still_there:
            print(f"{cid:34} ENDED  removed between docker ps and docker inspect")
    return found


def containers(projects: list[str]) -> list[dict]:
    ids = subprocess.run(
        ["docker", "ps", "-q", "--filter", "label=com.docker.compose.project"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    if not ids:
        return []
    found = inspect_listed(ids)
    # Compose bakes its project/service labels into the images it builds, so a
    # bare `docker run` of such an image carries them too (2026-09-16: worker
    # test containers and a 3-month-old dashboard one-shot). Only compose sets
    # working_dir, at container create - that is the real membership mark.
    # `compose run` one-offs are not the serving instance.
    found = [
        c
        for c in found
        if c["Config"]["Labels"].get("com.docker.compose.project.working_dir")
        and c["Config"]["Labels"].get("com.docker.compose.oneoff") != "True"
    ]
    if projects:
        found = [
            c
            for c in found
            if c["Config"]["Labels"].get("com.docker.compose.project") in projects
        ]
    return sorted(found, key=lambda c: c["Name"])


def log_verdict(lines: list[str], probe_trace_id: str) -> tuple[str, str]:
    lines = [ln for ln in lines if ln.strip()]
    if not lines:
        return "FAIL", "no log lines"
    parsed = []
    for ln in lines:
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if isinstance(d, dict):
            parsed.append(d)
    traced = [
        d
        for d in parsed
        if any(TRACE_KEYS.match(k) for k in d)
        or (isinstance(d.get("trace"), dict) and "id" in d["trace"])
    ]
    ok = len(parsed) / len(lines) >= JSON_SHARE and bool(traced)
    detail = f"{len(parsed)}/{len(lines)} JSON, {len(traced)} with trace id"
    if any(probe_trace_id in ln for ln in lines):
        detail += ", probe trace id logged"
    return ("PASS" if ok else "FAIL"), detail


def seconds(duration: str) -> float:
    """A Prometheus duration ("15s", "1m30s") in seconds."""
    unit = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
    return sum(int(n) * unit[u] for n, u in re.findall(r"(\d+)(ms|[smhdw])", duration))


def epoch(rfc3339: str) -> float:
    return dt.datetime.fromisoformat(rfc3339).timestamp()


def rescraped(hit: list[dict], after: float) -> list[dict]:
    """The targets as Prometheus scraped them after `after`, or as they were.

    A scrape that begins after `after` is due within one scrape interval, and
    its result is readable once it ends, up to the scrape timeout later.
    """
    keys = {(t["scrapePool"], t["scrapeUrl"]) for t in hit}
    wait = max(seconds(t["scrapeInterval"]) + seconds(t["scrapeTimeout"]) for t in hit)
    while time.time() < after + wait + TIMEOUT:
        time.sleep(1)
        fresh = [
            t for t in prometheus_targets() if (t["scrapePool"], t["scrapeUrl"]) in keys
        ]
        if fresh and all(epoch(t["lastScrape"]) > after for t in fresh):
            return fresh
    return hit


def check(c: dict, targets: list[dict]) -> dict[str, tuple[str, str]]:
    labels = c["Config"]["Labels"]
    name = c["Name"].lstrip("/")
    networks = c["NetworkSettings"]["Networks"].values()
    ip = next((n["IPAddress"] for n in networks if n["IPAddress"]), "")
    port = label(labels, "port")
    base = f"http://{ip}:{port}"
    trace_id = secrets.token_hex(16)
    tp = {"traceparent": f"00-{trace_id}-{secrets.token_hex(8)}-01"}
    r: dict[str, tuple[str, str]] = {}

    for item in ("health", "ready"):
        path = label(labels, item)
        if not path:
            r[item] = ("FAIL", "no label")
        elif item == "ready" and label(labels, "ready.via") == "edge":
            # Answers only an attributed proxy (OpenClaw's /readyz); never
            # forge X-Forwarded-For from the host. Probed through the edge
            # once it lands (captain Q7) - the edge PR implements that probe.
            r[item] = (
                ("FAIL", "edge probe not implemented")
                if "edge" in ENFORCED
                else (
                    "SKIP",
                    f"{path} answers only via the edge; {SKIP_REASON['edge']}",
                )
            )
        else:
            code, ctype = get(base + path, tp)
            # An SPA fallback answers 200 text/html to anything.
            ok = 200 <= code < 300 and "text/html" not in ctype
            r[item] = (
                "PASS" if ok else "FAIL",
                f"GET {path} -> {code} {ctype.split(';')[0]}",
            )
    if r["ready"][0] == "PASS" and label(labels, "ready") == label(labels, "health"):
        r["ready"] = ("FAIL", "readiness path is the liveness path")
    served = time.time() if r["health"][0] == "PASS" else None

    mpath = label(labels, "metrics")
    if not mpath:
        r["metrics"] = r["scraped"] = r["labels"] = ("FAIL", "no label")
    else:
        hosts = {f"{name}:{port}", f"{ip}:{port}"} | {
            f"{a}:{port}"
            for n in networks
            for a in (n.get("Aliases") or []) + (n.get("DNSNames") or [])
        }
        hit = [
            t
            for t in targets
            if t["discoveredLabels"].get("__address__") in hosts
            and t["discoveredLabels"].get("__metrics_path__", "/metrics") == mpath
        ]
        up = [t for t in hit if t["health"] == "up"]
        # A target's health is that of Prometheus' last scrape, and a deploy
        # checks seconds after `up` recreated the container: that scrape can
        # predate it or have hit it still starting (2026-12-20: learn-mcp read
        # `down` 9 s after its recreate, `up` one scrape later). Such a
        # verdict is judged again on a scrape that began after the health
        # probe found the container serving.
        started = epoch(c["State"]["StartedAt"])
        recheck = not up or any(epoch(t["lastScrape"]) < started for t in hit)
        if hit and recheck and served:
            hit = rescraped(hit, served)
            up = [t for t in hit if t["health"] == "up"]
        if up:
            job, instance = up[0]["labels"]["job"], up[0]["labels"].get("instance", "")
            # An up target can still export nothing: an untrusted OpenClaw
            # plugin copy answers 200 with an empty body.
            n = scraped_samples(job, instance)
            scraped = (
                ("PASS", f"job={job} up, {n:.0f} samples")
                if n
                else ("FAIL", f"job={job} up but exports no samples")
            )
        elif hit:
            scraped = ("FAIL", f"job={hit[0]['labels']['job']} {hit[0]['health']}")
        else:
            scraped = ("FAIL", f"no Prometheus target for {name}:{port}{mpath}")
        if label(labels, "metrics.auth") == "token":
            # Only Prometheus holds the credential: its up target is the proof.
            r["metrics"] = (scraped[0], f"{mpath} needs a token; see scraped")
        else:
            code, ctype = get(base + mpath)
            ok = code == 200 and ctype.startswith(PROM_TYPES)
            r["metrics"] = (
                "PASS" if ok else "FAIL",
                f"GET {mpath} -> {code} {ctype.split(';')[0]}",
            )
        r["scraped"] = scraped
        r["labels"] = (
            label_verdict(job, instance)
            if up
            else ("FAIL", "no up target to read labels from")
        )

    logs = subprocess.run(
        ["docker", "logs", "--tail", str(LOG_LINES), c["Id"]],
        check=False,
        capture_output=True,
        text=True,
        errors="replace",
    )
    r["logs"] = log_verdict((logs.stdout + logs.stderr).splitlines(), trace_id)

    service = label(labels, "service") or labels.get("com.docker.compose.service", name)
    r["traces"] = ("SKIP", f"service.name={service}; {SKIP_REASON['traces']}")

    published = any(c["HostConfig"].get("PortBindings") or {})
    ingress = label(labels, "ingress")
    if ingress == "internal":
        r["edge"] = (
            ("FAIL", "internal, host port published")
            if published
            else ("PASS", "internal")
        )
    elif ingress == "edge":
        routed = labels.get("traefik.enable") == "true"
        r["edge"] = (
            "PASS" if routed and not published else "FAIL",
            f"traefik.enable={routed}, host port published={published}",
        )
    else:
        r["edge"] = ("FAIL", "no ingress label")

    r["topics"] = ("SKIP", SKIP_REASON["topics"])
    r["request-duration"] = (
        duration_verdict(labels, base, mpath) if mpath else ("SKIP", "no metrics label")
    )

    for item, (verdict, detail) in r.items():
        if item not in ENFORCED and verdict == "FAIL":
            r[item] = ("SKIP", f"{SKIP_REASON[item]}: {detail}")
    return r


def reserved_label_clashes(job: str, instance: str) -> list[str]:
    """Reserved labels the target's own series tried to set (renamed exported_*)."""
    found = []
    for name in RESERVED_LABELS:
        query = urllib.parse.urlencode(
            {
                "query": f'count({{job="{job}",instance="{instance}",'
                f'exported_{name}=~".+"}})'
            }
        )
        try:
            with urllib.request.urlopen(
                f"{PROMETHEUS_URL}/api/v1/query?{query}", timeout=TIMEOUT
            ) as resp:
                if json.load(resp)["data"]["result"]:
                    found.append(name)
        except (OSError, ValueError, KeyError):
            return ["unreadable"]
    return found


def label_verdict(job: str, instance: str) -> tuple[str, str]:
    found = reserved_label_clashes(job, instance)
    if found == ["unreadable"]:
        return "FAIL", "Prometheus query failed"
    allowed = LABEL_EXCEPTIONS.get(job, set())
    bad = [n for n in found if n not in allowed]
    if bad:
        return "FAIL", f"exports reserved label(s) {', '.join(bad)} (see contract)"
    if found:
        return "PASS", f"reserved label(s) {', '.join(found)} excepted for job={job}"
    return "PASS", "no job/instance label exported"


def scraped_samples(job: str, instance: str) -> float:
    """Samples in the target's last scrape (0 when unknown)."""
    query = urllib.parse.urlencode(
        {"query": f'scrape_samples_scraped{{job="{job}",instance="{instance}"}}'}
    )
    try:
        with urllib.request.urlopen(
            f"{PROMETHEUS_URL}/api/v1/query?{query}", timeout=TIMEOUT
        ) as resp:
            result = json.load(resp)["data"]["result"]
        return float(result[0]["value"][1]) if result else 0.0
    except (OSError, ValueError, KeyError, IndexError):
        return 0.0


def prometheus_targets() -> list[dict]:
    try:
        with urllib.request.urlopen(
            f"{PROMETHEUS_URL}/api/v1/targets", timeout=TIMEOUT
        ) as resp:
            return json.load(resp)["data"]["activeTargets"]
    except (OSError, ValueError, KeyError) as e:
        print(f"! Prometheus targets unreadable ({e}); every `scraped` check fails")
        return []


def run_runtime(projects: list[str], enforce: list[str], report_only: bool) -> int:
    targets = prometheus_targets()
    failed, reported = [], 0
    for c in containers(projects):
        name = c["Name"].lstrip("/")
        labels = c["Config"]["Labels"]
        gating = not enforce or labels["com.docker.compose.project"] in enforce
        declared = label(labels)
        if declared == "none":
            continue
        if declared != "v1":
            reason = OUT_OF_CONTRACT.get(labels["com.docker.compose.project"])
            if reason:
                print(f"{name:34} OUT-OF-CONTRACT  {reason}")
                continue
            print(f"{name:34} UNDECLARED  no {LABEL}=v1|none label")
            if gating:
                failed.append(f"{name}: undeclared")
            else:
                reported += 1
            continue
        for item, (verdict, detail) in check(c, targets).items():
            print(f"{name:34} {item:8} {verdict:5} {detail}")
            if verdict == "FAIL" and gating:
                failed.append(f"{name}: {item} ({detail})")
            elif verdict == "FAIL":
                reported += 1

    census = f"{reported} failure(s) outside the enforced projects, reported only"
    if failed:
        print(f"\nplatform contract: {len(failed)} failure(s); {census}")
        for f in failed:
            print(f"  - {f}")
        return 0 if report_only else 1
    print(f"\nplatform contract: every enforced container passes; {census}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument(
        "--static",
        metavar="FILE",
        help="check a `docker compose config --format json` document (- = stdin)",
    )
    ap.add_argument(
        "--project",
        action="append",
        default=[],
        help="compose project(s) to check; default all",
    )
    ap.add_argument(
        "--enforce",
        action="append",
        default=[],
        help="project(s) whose failures fail the run; default every project in scope",
    )
    ap.add_argument("--report-only", action="store_true", help="print, never fail")
    args = ap.parse_args()
    if args.static:
        return run_static(args.static)
    return run_runtime(args.project, args.enforce, args.report_only)


if __name__ == "__main__":
    sys.exit(main())
