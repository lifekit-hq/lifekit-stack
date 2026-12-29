"""Tests for scripts/platform-contract.py (no Docker, no network)."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "platform-contract.py"
_spec = importlib.util.spec_from_file_location("platform_contract", SCRIPT)
pc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pc)

V1 = {
    "lifekit.contract": "v1",
    "lifekit.contract.port": "8090",
    "lifekit.contract.health": "/health",
    "lifekit.contract.ready": "/ready",
    "lifekit.contract.metrics": "/metrics",
    "lifekit.contract.ingress": "internal",
}
JSON_LINE = json.dumps({"level": "info", "msg": "request", "trace_id": "ab" * 16})
# A recreate race as the box's Prometheus v2.54.1 (15 s interval, 10 s timeout)
# and Docker recorded it in a throwaway rehearsal of the 2026-12-20 deploy: the
# container was stopped, scraped `down`, recreated, and checked before the next
# scrape, which read it `up`.
DOWN_SCRAPE = "2026-12-20T09:26:44.691397043Z"
STARTED = "2026-12-20T09:26:47.643446208Z"
CHECKED = pc.epoch("2026-12-20T09:26:53Z")
NEXT_SCRAPE = "2026-12-20T09:26:59.691397043Z"


# ─── static gate ─────────────────────────────────────────────────────────────


def test_static_complete_declaration_passes():
    assert pc.static_findings("relay", dict(WITH_DSN)) == []


def test_static_none_opts_out():
    assert pc.static_findings("db", {"labels": {"lifekit.contract": "none"}}) == []


def test_static_undeclared_fails():
    assert pc.static_findings("x", {}) == ["no lifekit.contract=v1|none label"]


@pytest.mark.parametrize("missing", ["port", "health", "ready", "metrics", "ingress"])
def test_static_missing_item_fails(missing):
    labels = dict(V1)
    del labels[f"lifekit.contract.{missing}"]
    assert f"no lifekit.contract.{missing} label" in pc.static_findings(
        "x", {"labels": labels}
    )


def test_static_internal_with_host_port_fails():
    spec = {"labels": dict(V1), "ports": [{"target": 8090, "published": "8090"}]}
    assert (
        "ingress=internal but the service publishes host ports"
        in pc.static_findings("x", spec)
    )


def test_static_ready_equal_to_health_fails():
    labels = dict(V1, **{"lifekit.contract.ready": "/health"})
    assert "readiness path is the liveness path" in pc.static_findings(
        "x", {"labels": labels}
    )


def test_static_has_no_waiver_label():
    # An unknown key is not a way out: the declaration is still checked in full.
    labels = {"lifekit.contract": "v1", "lifekit.contract.waive": "ready:2099-01-01:x"}
    assert len(pc.static_findings("x", {"labels": labels})) == 6


def test_run_static_exit_codes(tmp_path, capsys):
    good = tmp_path / "good.json"
    good.write_text(json.dumps({"name": "p", "services": {"a": WITH_DSN}}))
    assert pc.run_static(str(good)) == 0
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"name": "p", "services": {"a": WITH_DSN, "b": {}}}))
    assert pc.run_static(str(bad)) == 1
    assert "b: no lifekit.contract=v1|none label" in capsys.readouterr().out


# ─── errors item (plan LIS-295, part stack-report) ───────────────────────────

WITH_DSN = {
    "labels": {**V1, "lifekit.contract.errors": "ERRORS_DSN"},
    "environment": {"ERRORS_DSN": "", "TZ": "UTC"},
}


def test_errors_item_fails_a_service_without_a_dsn_by_default(tmp_path, capsys):
    # The shipped default, with nothing monkeypatched: the goal of LIS-723.
    doc = tmp_path / "c.json"
    doc.write_text(json.dumps({"name": "p", "services": {"relay": {"labels": V1}}}))
    assert pc.run_static(str(doc)) == 1
    out = capsys.readouterr().out
    assert "relay: no lifekit.contract.errors label" in out


def test_errors_item_only_warns_when_the_switch_is_off(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(pc, "ERRORS_ENFORCED", False)
    doc = tmp_path / "c.json"
    doc.write_text(json.dumps({"name": "p", "services": {"relay": {"labels": V1}}}))
    assert pc.run_static(str(doc)) == 0
    relay = next(
        line
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("relay")
    )
    assert relay.endswith("WARN")


def test_errors_item_fails_a_service_without_a_dsn_once_enforced(
    tmp_path, capsys, monkeypatch
):
    monkeypatch.setattr(pc, "ERRORS_ENFORCED", True)
    doc = tmp_path / "c.json"
    doc.write_text(
        json.dumps({"name": "p", "services": {"relay": {"labels": V1}, "ok": WITH_DSN}})
    )
    assert pc.run_static(str(doc)) == 1
    out = capsys.readouterr().out
    assert "relay: no lifekit.contract.errors label" in out
    assert "ok: no lifekit.contract.errors" not in out


def test_errors_item_label_must_name_a_variable_the_service_has(monkeypatch):
    monkeypatch.setattr(pc, "ERRORS_ENFORCED", True)
    spec = {
        "labels": {**V1, "lifekit.contract.errors": "ERRORS_DSN"},
        "environment": {"TZ": "UTC"},
    }
    assert pc.static_findings("x", spec) == [
        "lifekit.contract.errors='ERRORS_DSN' is not in the service's environment"
    ]


def test_errors_item_reads_a_list_environment(monkeypatch):
    monkeypatch.setattr(pc, "ERRORS_ENFORCED", True)
    spec = {"labels": WITH_DSN["labels"], "environment": ["TZ=UTC", "ERRORS_DSN="]}
    assert pc.static_findings("x", spec) == []


@pytest.mark.parametrize("cls", ["upstream", "watched"])
def test_errors_item_class_values_need_no_variable(monkeypatch, cls):
    monkeypatch.setattr(pc, "ERRORS_ENFORCED", True)
    assert (
        pc.static_findings("x", {"labels": {**V1, "lifekit.contract.errors": cls}})
        == []
    )


def test_errors_item_leaves_none_services_alone(monkeypatch):
    monkeypatch.setattr(pc, "ERRORS_ENFORCED", True)
    assert pc.static_findings("db", {"labels": {"lifekit.contract": "none"}}) == []
    assert pc.static_warnings("db", {"labels": {"lifekit.contract": "none"}}) == []


# ─── logs ────────────────────────────────────────────────────────────────────


def test_logs_json_with_trace_passes():
    assert pc.log_verdict([JSON_LINE] * 10, "cd" * 16)[0] == "PASS"


def test_logs_text_fails():
    assert pc.log_verdict(["[15:19:37 INF] hello"] * 10, "x")[0] == "FAIL"


def test_logs_json_without_trace_fails():
    assert pc.log_verdict([json.dumps({"msg": "hi"})] * 10, "x")[0] == "FAIL"


def test_logs_share_threshold():
    lines = [JSON_LINE] * 9 + ["plain"]
    assert pc.log_verdict(lines, "x")[0] == "PASS"
    assert pc.log_verdict(lines + ["plain"], "x")[0] == "FAIL"


@pytest.mark.parametrize(
    "record",
    [{"@tr": "1"}, {"traceId": "1"}, {"trace_id": "1"}, {"trace": {"id": "1"}}],
)
def test_logs_trace_key_shapes(record):
    assert pc.log_verdict([json.dumps(record)], "x")[0] == "PASS"


def test_logs_empty_fails():
    assert pc.log_verdict(["", "  "], "x") == ("FAIL", "no log lines")


def test_logs_reports_probe_trace():
    assert "probe trace id logged" in pc.log_verdict([JSON_LINE], "ab" * 16)[1]


# ─── runtime check ───────────────────────────────────────────────────────────


def container(labels, published=False, started="2026-12-19T09:40:55.120536464Z"):
    return {
        "Id": "abc",
        "Name": "/compose-notify-relay-1",
        "State": {"StartedAt": started},
        "Config": {
            "Labels": {
                "com.docker.compose.project": "compose",
                "com.docker.compose.service": "notify-relay",
                **labels,
            }
        },
        "NetworkSettings": {
            "Networks": {
                "compose_default": {
                    "IPAddress": "172.18.0.9",
                    "Aliases": ["compose-notify-relay-1", "notify-relay"],
                }
            }
        },
        "HostConfig": {"PortBindings": {"8090/tcp": [{}]} if published else {}},
    }


def target(
    address,
    path="/metrics",
    health="up",
    job="notify-relay",
    last_scrape="2026-12-20T09:20:21.190605409Z",
):
    return {
        "discoveredLabels": {"__address__": address, "__metrics_path__": path},
        "labels": {"job": job, "instance": address},
        "scrapePool": job,
        "scrapeUrl": f"http://{address}{path}",
        "lastScrape": last_scrape,
        "health": health,
        "scrapeInterval": "15s",
        "scrapeTimeout": "10s",
    }


class Clock:
    """time.time/time.sleep for the checker: sleeping advances the clock."""

    def __init__(self, now):
        self.now = now

    def time(self):
        return self.now

    def sleep(self, s):
        self.now += s


@pytest.fixture
def box(monkeypatch):
    """Fake HTTP answers per path and fake `docker logs` output."""
    state = {
        "http": {
            "/health": (200, "application/json"),
            "/ready": (200, "application/json"),
            "/metrics": (200, "text/plain; version=0.0.4"),
        },
        "logs": [JSON_LINE] * 5,
        "samples": 20.0,
        "clashes": [],
        # Prometheus' targets as later readings return them, by clock time:
        # [(from_epoch, [targets])]; before the first, Prometheus has nothing new.
        "rescrapes": [],
        "reads": 0,
        "clock": Clock(pc.epoch("2026-12-20T09:20:30Z")),
    }

    def prometheus_targets():
        state["reads"] += 1
        now = state["clock"].now
        due = [ts for at, ts in state["rescrapes"] if at <= now]
        return due[-1] if due else []

    monkeypatch.setattr(pc, "time", state["clock"])
    monkeypatch.setattr(pc, "prometheus_targets", prometheus_targets)
    monkeypatch.setattr(
        pc,
        "get",
        lambda url, headers=None: state["http"].get(url.split(":8090")[1], (404, "")),
    )
    monkeypatch.setattr(pc, "scraped_samples", lambda job, instance: state["samples"])
    monkeypatch.setattr(
        pc, "reserved_label_clashes", lambda job, instance: list(state["clashes"])
    )
    monkeypatch.setattr(
        pc.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, "\n".join(state["logs"]), ""),
    )
    return state


def test_conforming_container_passes(box):
    r = pc.check(container(V1), [target("notify-relay:8090")])
    assert {k: v[0] for k, v in r.items()} == {
        "health": "PASS",
        "ready": "PASS",
        "metrics": "PASS",
        "scraped": "PASS",
        "labels": "PASS",
        "logs": "PASS",
        "traces": "SKIP",
        "edge": "PASS",
        "topics": "SKIP",
        "request-duration": "SKIP",
    }


def test_spa_fallback_is_not_health(box):
    box["http"]["/health"] = (200, "text/html; charset=utf-8")
    assert pc.check(container(V1), [target("notify-relay:8090")])["health"][0] == "FAIL"


def test_scrape_target_must_match_path_and_be_up(box):
    assert (
        pc.check(container(V1), [target("notify-relay:8090", path="/other")])[
            "scraped"
        ][0]
        == "FAIL"
    )
    down = pc.check(container(V1), [target("notify-relay:8090", health="down")])
    assert down["scraped"] == ("FAIL", "job=notify-relay down")
    assert pc.check(container(V1), [])["scraped"][0] == "FAIL"


# The recreate race: deploy of 2026-12-20 went red on `scraped` (and so
# `labels`) for a container Prometheus had last scraped mid-recreate.


def test_a_down_scrape_from_before_the_recreate_is_judged_on_the_next_one(box):
    box["clock"].now = CHECKED
    up_again = target("notify-relay:8090", last_scrape=NEXT_SCRAPE)
    box["rescrapes"] = [(pc.epoch(NEXT_SCRAPE) + 0.1, [up_again])]
    r = pc.check(
        container(V1, started=STARTED),
        [target("notify-relay:8090", health="down", last_scrape=DOWN_SCRAPE)],
    )
    assert r["scraped"] == ("PASS", "job=notify-relay up, 20 samples")
    assert r["labels"][0] == "PASS"


def test_a_target_still_down_on_a_fresh_scrape_fails_at_that_scrape(box):
    box["clock"].now = CHECKED
    still_down = target("notify-relay:8090", health="down", last_scrape=NEXT_SCRAPE)
    box["rescrapes"] = [(pc.epoch(NEXT_SCRAPE) + 0.1, [still_down])]
    r = pc.check(
        container(V1, started=STARTED),
        [target("notify-relay:8090", health="down", last_scrape=DOWN_SCRAPE)],
    )
    assert r["scraped"] == ("FAIL", "job=notify-relay down")
    # It stopped at the first scrape after the probe, not at the deadline.
    assert box["clock"].now < pc.epoch(NEXT_SCRAPE) + 2


def test_an_up_scrape_of_the_replaced_container_is_judged_on_the_next_one(box):
    box["clock"].now = CHECKED
    down_now = target("notify-relay:8090", health="down", last_scrape=NEXT_SCRAPE)
    box["rescrapes"] = [(pc.epoch(NEXT_SCRAPE) + 0.1, [down_now])]
    r = pc.check(
        container(V1, started=STARTED),
        [target("notify-relay:8090", last_scrape=DOWN_SCRAPE)],
    )
    assert r["scraped"] == ("FAIL", "job=notify-relay down")


def test_without_a_fresh_scrape_the_wait_ends_at_interval_plus_timeout(box):
    box["clock"].now = CHECKED
    stale = target("notify-relay:8090", health="down", last_scrape=DOWN_SCRAPE)
    box["rescrapes"] = [(0, [stale])]
    r = pc.check(container(V1, started=STARTED), [stale])
    assert r["scraped"] == ("FAIL", "job=notify-relay down")
    # 15 s interval + 10 s timeout + the 4 s request timeout, polled each second.
    assert CHECKED + 29 <= box["clock"].now <= CHECKED + 30


def test_a_scrape_of_this_container_is_judged_without_waiting(box):
    r = pc.check(container(V1), [target("notify-relay:8090")])
    assert r["scraped"][0] == "PASS"
    assert box["reads"] == 0


def test_token_metrics_follow_the_scrape_target(box):
    labels = dict(V1, **{"lifekit.contract.metrics.auth": "token"})
    box["http"]["/metrics"] = (401, "application/json")
    assert (
        pc.check(container(labels), [target("notify-relay:8090")])["metrics"][0]
        == "PASS"
    )
    assert pc.check(container(labels), [])["metrics"][0] == "FAIL"


def test_ready_via_edge_skips_until_edge_is_enforced(box, monkeypatch):
    labels = dict(V1, **{"lifekit.contract.ready.via": "edge"})
    box["http"]["/ready"] = (403, "application/json")
    assert (
        pc.check(container(labels), [target("notify-relay:8090")])["ready"][0] == "SKIP"
    )
    monkeypatch.setattr(pc, "ENFORCED", pc.ENFORCED | {"edge"})
    assert (
        pc.check(container(labels), [target("notify-relay:8090")])["ready"][0] == "FAIL"
    )


def test_unenforced_failures_are_skipped(box):
    labels = dict(V1, **{"lifekit.contract.ingress": "edge"})
    verdict, detail = pc.check(container(labels, published=True), [])["edge"]
    assert verdict == "SKIP" and "no edge proxy yet" in detail


def test_enforced_failure_is_not_skipped(box):
    box["logs"] = ["plain text"]
    assert pc.check(container(V1), [target("notify-relay:8090")])["logs"][0] == "FAIL"


def test_up_target_without_samples_fails(box):
    box["samples"] = 0.0
    labels = dict(V1, **{"lifekit.contract.metrics.auth": "token"})
    r = pc.check(container(labels), [target("notify-relay:8090")])
    assert r["scraped"] == ("FAIL", "job=notify-relay up but exports no samples")
    assert r["metrics"][0] == "FAIL"


def test_labels_pass_when_no_reserved_label_exported(box):
    r = pc.check(container(V1), [target("notify-relay:8090")])
    assert r["labels"][0] == "PASS"


@pytest.mark.parametrize("name", ["job", "instance"])
def test_labels_fail_on_reserved_label(box, name):
    box["clashes"] = [name]
    r = pc.check(container(V1), [target("notify-relay:8090")])
    assert r["labels"][0] == "FAIL" and name in r["labels"][1]


def test_labels_exception_is_per_job_and_per_label(box, monkeypatch):
    monkeypatch.setattr(pc, "LABEL_EXCEPTIONS", {"old-svc": {"job"}})
    box["clashes"] = ["job"]
    assert pc.label_verdict("old-svc", "x")[0] == "PASS"
    assert pc.label_verdict("other", "x")[0] == "FAIL"
    box["clashes"] = ["instance"]
    assert pc.label_verdict("old-svc", "x")[0] == "FAIL"


def test_labels_query_failure_fails(monkeypatch):
    monkeypatch.setattr(pc, "reserved_label_clashes", lambda j, i: ["unreadable"])
    assert pc.label_verdict("a", "b")[0] == "FAIL"


# ─── census classification ───────────────────────────────────────────────────


def other_project_container(project):
    return container({"com.docker.compose.project": project})


def test_recorded_out_of_contract_container_is_not_undeclared(monkeypatch, capsys):
    monkeypatch.setattr(pc, "OUT_OF_CONTRACT", {"xui": "third-party, not a product"})
    monkeypatch.setattr(
        pc, "containers", lambda projects: [other_project_container("xui")]
    )
    monkeypatch.setattr(pc, "prometheus_targets", list)
    assert pc.run_runtime([], ["compose"], False) == 0
    out = capsys.readouterr().out
    assert "OUT-OF-CONTRACT" in out
    assert "UNDECLARED" not in out


def test_unrecorded_project_is_still_undeclared(monkeypatch, capsys):
    monkeypatch.setattr(pc, "OUT_OF_CONTRACT", {"xui": "third-party, not a product"})
    monkeypatch.setattr(
        pc, "containers", lambda projects: [other_project_container("devclaw")]
    )
    monkeypatch.setattr(pc, "prometheus_targets", list)
    assert pc.run_runtime([], ["compose"], False) == 0
    out = capsys.readouterr().out
    assert "UNDECLARED" in out
    assert "OUT-OF-CONTRACT" not in out


# ─── listing race ────────────────────────────────────────────────────────────
#
# Deploy of 2026-12-24 (commit b2e8039) went red, blaming every enforced
# project: a container removed between `docker ps` and `docker inspect` made
# the inspect exit 1 and crashed the check. The inspect runs through the real
# scripts/lib/docker-inspect-listed.sh; its docker, INSPECT_DOCKER, answers as
# Docker 29.8.2 did for the same call on the box: the containers it still has
# on stdout, one stderr line per removed id (worded by `--type`), exit 1.

REAL_RUN = subprocess.run
INSPECT_DOCKER = r"""#!/usr/bin/env python3
import json, os, sys
state = json.loads(os.environ["DOCKER_STATE"])
args = sys.argv[1:]
assert args[0] == "inspect", args
if state["inspect_error"]:
    print("[]")
    sys.stderr.write(state["inspect_error"])
    sys.exit(1)
print(json.dumps([c for c in state["running"] if c["Id"] in args], indent=4))
missing = [i for i in args if i in state["removed"]]
for i in missing:
    if "--type" in args:
        sys.stderr.write(f"Error response from daemon: No such container: {i}\n")
    else:
        sys.stderr.write(f"error: no such object: {i}\n")
sys.exit(1 if missing else 0)
"""

REMOVED_ID = "0feaa04aeb6b"  # a compose container that deploy listed, since removed
DAEMON_GONE = (
    "failed to connect to the docker API at unix:///var/run/docker.sock; check if"
    " the path is correct and if the daemon is running: dial unix"
    " /var/run/docker.sock: connect: no such file or directory\n"
)


def serving():
    labels = {
        **V1,
        "com.docker.compose.project": "compose",
        "com.docker.compose.project.working_dir": "/srv/lifekit-stack/compose",
    }
    return container(labels)


@pytest.fixture
def docker(box, monkeypatch, tmp_path):
    """`docker ps`, `inspect` and `logs` over running and removed containers."""
    state = {"running": [], "removed": [], "inspect_error": ""}
    fake = tmp_path / "docker"
    fake.write_text(INSPECT_DOCKER)
    fake.chmod(0o755)

    def answer(verb, args):
        if verb == "ps":
            ids = [c["Id"] for c in state["running"]] + state["removed"]
            return 0, "".join(f"{i}\n" for i in ids), ""
        if verb == "logs":
            return 0, "\n".join(box["logs"]), ""
        raise AssertionError(f"unexpected docker call {verb} {args}")

    def run(cmd, check=False, **kwargs):
        if cmd[:2] == ["bash", pc.INSPECT_LISTED]:
            env = {**os.environ, "DOCKER": str(fake), "DOCKER_STATE": json.dumps(state)}
            return REAL_RUN(cmd, check=check, env=env, **kwargs)
        res = subprocess.CompletedProcess(cmd, *answer(cmd[1], cmd[2:]))
        if check:
            res.check_returncode()
        return res

    monkeypatch.setattr(pc.subprocess, "run", run)
    monkeypatch.setattr(pc, "prometheus_targets", lambda: [target("notify-relay:8090")])
    return state


def rows(out):
    return [line.split() for line in out.splitlines()]


def test_a_container_removed_after_the_listing_does_not_fail_the_run(docker, capsys):
    docker["running"] = [serving()]
    docker["removed"] = [REMOVED_ID]
    assert pc.run_runtime([], ["compose"], False) == 0
    out = capsys.readouterr().out
    assert [REMOVED_ID, "ENDED"] in [r[:2] for r in rows(out)]
    # Skipping the whole listing would also exit 0: the row shows the
    # container that is still there was checked.
    assert ["compose-notify-relay-1", "health", "PASS"] in [r[:3] for r in rows(out)]


def test_any_other_inspect_error_still_fails_the_run(docker, capsys):
    docker["running"] = [serving()]
    docker["inspect_error"] = DAEMON_GONE
    with pytest.raises(subprocess.CalledProcessError):
        pc.run_runtime([], ["compose"], False)
    assert DAEMON_GONE in capsys.readouterr().err


# ─── request-duration (plan LIHG-88 S6: warn when an API serves no histogram) ──

API = {**V1, "lifekit.contract.api": "true"}
HISTOGRAM = (
    "# TYPE http_server_request_duration_seconds histogram\n"
    'http_server_request_duration_seconds_bucket{http_route="/api/x",le="0.5"} 3\n'
)


def test_an_api_serving_the_request_duration_histogram_passes(box, monkeypatch):
    monkeypatch.setattr(pc, "metrics_text", lambda url: HISTOGRAM)
    r = pc.check(container(API), [target("notify-relay:8090")])
    assert r["request-duration"][0] == "PASS"


def test_an_api_serving_no_request_duration_histogram_warns_and_does_not_fail(
    box, monkeypatch, capsys
):
    monkeypatch.setattr(pc, "metrics_text", lambda url: "# TYPE up gauge\nup 1\n")
    r = pc.check(container(API), [target("notify-relay:8090")])
    assert r["request-duration"] == (
        "WARN",
        f"api declared but {pc.DURATION_HISTOGRAM} is not served on /metrics",
    )
    # A warning is not a failure: the run's verdict reads FAIL only.
    monkeypatch.setattr(pc, "prometheus_targets", lambda: [target("notify-relay:8090")])
    monkeypatch.setattr(pc, "containers", lambda projects: [container(API)])
    assert pc.run_runtime([], [], False) == 0
    assert "request-duration WARN" in capsys.readouterr().out


def test_a_service_that_declares_no_api_is_not_asked_for_a_histogram(box, monkeypatch):
    monkeypatch.setattr(pc, "metrics_text", lambda url: "")
    r = pc.check(container(V1), [target("notify-relay:8090")])
    assert r["request-duration"] == ("SKIP", "no api declared")


def test_static_api_label_must_be_true():
    assert pc.static_findings(
        "x",
        {**WITH_DSN, "labels": {**WITH_DSN["labels"], "lifekit.contract.api": "yes"}},
    ) == ["lifekit.contract.api must be 'true'"]
    assert (
        pc.static_findings(
            "x",
            {**WITH_DSN, "labels": {**API, "lifekit.contract.errors": "ERRORS_DSN"}},
        )
        == []
    )
