"""Which containers the paging container alerts page for: the container compose
created as a service of a deployed project, never a crew container
(declared_service_selector in scripts/lib/deployed_projects.py). Rule parsing
and the promtool runner come from test_alert_rules."""

from __future__ import annotations

import pytest
from test_alert_rules import (
    RULES,
    STOPPED,
    exporter,
    promtool_expr_alerts,
    queries,
    threshold,
)


def compose_service_labels(project: str, service: str) -> dict[str, str]:
    """The compose labels of a container `docker compose up` created as a service
    (the production gateway carries these; scripts/lib/openclaw-gateway.sh)."""
    return {
        "com.docker.compose.project": project,
        "com.docker.compose.service": service,
        "com.docker.compose.oneoff": "False",
    }


def exported_labels(name: str, docker_labels: dict, image: str = "i") -> dict:
    """The labels container-exporter puts on every series of this container."""
    inspect = {
        "Name": f"/{name}",
        "Config": {"Image": image, "Labels": docker_labels},
        "State": {"Status": "running"},
    }
    return exporter.container_samples(inspect)[0][1]


def _selector(metric: str, labels: dict) -> str:
    return metric + "{" + ",".join(f'{k}="{v}"' for k, v in labels.items()) + "}"


@pytest.mark.parametrize(
    ("image", "docker_labels", "fires"),
    [
        # scripts/rehearse-openclaw-bump.sh: a plain `docker build`, then `docker run`
        ("lifekit-openclaw:rehearse", {}, False),
        (
            "lifekit-openclaw:2026.11.9",
            compose_service_labels("openclaw", "openclaw-gateway"),
            True,
        ),
    ],
)
def test_container_unhealthy_skips_the_bump_rehearsal_image(
    image, docker_labels, fires
):
    (expr,) = queries(RULES["container-unhealthy"])
    labels = exported_labels("doctor-1", docker_labels, image)
    code, output = promtool_expr_alerts(
        f"({expr}) < 1", [(_selector("docker_container_healthy", labels), "0x10")], "5m"
    )
    if fires:
        assert code != 0 and "got:" in output, output
    else:
        assert code == 0, output


# Intent (an audit of a week of pages on lifekit-vps): 68 of 71 critical
# container pages came from crew scratch and test containers. Each container
# below is broken the same way for each paging rule; only the declared service's
# own container may page. Names are the leftovers the audit found there.
CREW_AND_SERVICE = {
    # Compose stamps project, service and version on an image it builds (read
    # with `docker image inspect` after a compose 5.4 build), so a `docker run`
    # of the gateway image inherits them and has no oneoff label.
    "scratch-gw-91a3a528-tap1-1798369246": {
        "com.docker.compose.project": "openclaw",
        "com.docker.compose.service": "openclaw-gateway",
        "com.docker.compose.version": "5.4.0",
    },
    "openclaw-openclaw-gateway-run-0867ab12": {
        **compose_service_labels("openclaw", "openclaw-gateway"),
        "com.docker.compose.oneoff": "True",
    },
    "lockrepro-openclaw-gateway-1": compose_service_labels(
        "lockrepro", "openclaw-gateway"
    ),
    "busy_dirac": {},
    "openclaw-openclaw-gateway-1": compose_service_labels(
        "openclaw", "openclaw-gateway"
    ),
}
SERVICE = "openclaw-openclaw-gateway-1"
# The series that break a container for each rule, and when to read the rule.
BROKEN = {
    "container-exited-abnormally": (
        {
            "docker_container_running": "0x10",
            "docker_container_restarting": "0x10",
            "docker_container_exit_code": "1x10",
        },
        "5m",
    ),
    STOPPED: (
        {"docker_container_running": "0x10", "docker_container_restarting": "0x10"},
        "5m",
    ),
    "container-restarting": (
        {"docker_container_restart_count": "0x200 1 2 3 4 5x30"},
        "210m",
    ),
    "container-restarting-slow": (
        {"docker_container_restart_count": "0x200 1 2 3 4 5x30"},
        "210m",
    ),
    "container-unhealthy": ({"docker_container_healthy": "0x10"}, "5m"),
    "container-oom-killed": ({"docker_container_oom_killed": "1x10"}, "5m"),
}
# The exporter's scrape is up: the stopped rule's vanished leg holds off otherwise.
UP = 'up{job="containers",instance="container-exporter:9417"}'


def test_every_paging_container_rule_has_a_crew_container_case():
    paging = {
        uid
        for uid, r in RULES.items()
        if r["labels"]["severity"] == "critical"
        and any("docker_container_" in e for e in queries(r))
    }
    assert paging == set(BROKEN)


@pytest.mark.parametrize("uid", sorted(BROKEN))
def test_crew_containers_never_page_and_the_service_container_does(uid):
    rule = RULES[uid]
    (expr,) = queries(rule)
    op, limit = threshold(rule)
    metrics, eval_time = BROKEN[uid]
    series = [(UP, "1x300")]
    for name, docker_labels in CREW_AND_SERVICE.items():
        labels = exported_labels(name, docker_labels)
        series += [(_selector(m, labels), v) for m, v in metrics.items()]
    service = exported_labels(SERVICE, CREW_AND_SERVICE[SERVICE])
    code, output = promtool_expr_alerts(
        f"({expr}) {'>' if op == 'gt' else '<'} {limit}",
        series,
        eval_time,
        expect=({k: v for k, v in service.items() if v},),
    )
    assert code == 0, output
