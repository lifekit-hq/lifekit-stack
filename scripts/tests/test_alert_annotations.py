"""Every provisioned Grafana alert rule renders its summary and description
when its query returns nothing or fails, in the Grafana that compose pins.

Bugs this guards: a NoData or Error evaluation carries no reduced value and no
series labels, so `$values.B` and `$labels.name` are missing. Grafana 11.2
expands annotations with missingkey=invalid, so a function reading
`$values.B.Value` gets nil: humanizeDuration fails the expansion and Grafana
keeps the raw template, printf renders `%!f(<nil>)`, and a bare value or label
renders `[no value]`. Live, app-door-unanswered, intake-spool-stuck,
unrouted-check-stale and disk-over-budget logged "can't convert <nil> to float"
at their first evaluation, and an Error evaluation (execErrState: Error) sends
the same text to Telegram as DatasourceError, such as "[no value] is unhealthy".

Each rule goes through Grafana's own rule preview (POST /api/v1/rule/test/grafana),
which evaluates it and expands its annotations as the scheduler does, in two
Grafanas built from the committed datasources file. In one, Prometheus resolves
to an empty pinned Prometheus, so every query that reads a series returns none.
In the other, Prometheus does not resolve, so every Prometheus query errors.
Loki resolves in neither, so the Loki rules evaluate to Error in both.

The Error evaluations also go through the notification policy and, in Grafana's
template test, through the contact point's message as Grafana provisions it from
the file, so the Telegram message an outage sends is read as the owner gets it.

A third Grafana reads a Prometheus that scrapes the real scrape config. Of its
targets only Prometheus, Grafana and container-exporter resolve, and in
container-exporter's place the real exporter's rendering reports every container
the box runs as failing, one way after another. Each paging rule's alerts then
take the same path to a Telegram message.

Skips when docker or either image is missing (no pull here). CI pulls both and
names grafana in LIFEKIT_CI_TOOLS, so there it fails instead.
"""

from __future__ import annotations

import functools
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from html.parser import HTMLParser
from pathlib import Path

import pytest
from ci_tools import tool_missing
from test_alert_rules import POLICIES, deliveries, exporter

yaml = pytest.importorskip("yaml")

REPO = Path(__file__).resolve().parents[2]
PROVISIONING = REPO / "compose/observability/grafana/provisioning"
CONTACT_POINTS = PROVISIONING / "alerting/contact-points.yml.tmpl"
PROMETHEUS_CONFIG = REPO / "compose/observability/prometheus/prometheus.yml"
# Telegram's sendMessage takes at most 4096 characters, and Grafana 11.2's
# Telegram integration cuts a longer message at 4096 runes, through an HTML tag
# if one is open there. Counted on the HTML in UTF-16 units, the message is
# under both.
TELEGRAM_LIMIT = 4096
SERVICES = yaml.safe_load((REPO / "compose/docker-compose.yml").read_text())["services"]
GRAFANA_IMAGE = SERVICES["grafana"]["image"]
PROMETHEUS_IMAGE = SERVICES["prometheus"]["image"]
GROUPS = [
    group
    for path in sorted((PROVISIONING / "alerting").glob("rules*.yml"))
    for group in yaml.safe_load(path.read_text())["groups"]
]
RULES = [(group, rule) for group in GROUPS for rule in group["rules"]]

# What Grafana 11.2's template.Expand leaves when a template reads a value the
# evaluation does not have: on an expansion error it keeps the template as
# written, and printf prints its error verb for a nil operand.
PRINTF_ERROR = "%!"
# How it prints a missing key: a value or a series label.
MISSING = "[no value]"
# What each Grafana evaluates every rule to: the empty Prometheus gives a
# Prometheus rule NoData, and a datasource that does not resolve gives Error.
EVALUATIONS = {"empty-prometheus": {"NoData", "Error"}, "no-prometheus": {"Error"}}

# The containers of the deployed projects on the box when this test was written
# (`docker ps`), as (name, compose project, compose service): an outage of
# all of them is the largest group one container rule can send.
BOX_CONTAINERS = [
    ("backstage", "backstage", "backstage"),
    ("backstage-db", "backstage", "backstage-db"),
    ("basket-app", "basket", "app"),
    ("basket-db", "basket", "db"),
    ("compose-container-exporter-1", "compose", "container-exporter"),
    ("compose-grafana-1", "compose", "grafana"),
    ("compose-loki-1", "compose", "loki"),
    ("compose-node-exporter-1", "compose", "node-exporter"),
    ("compose-notify-relay-1", "compose", "notify-relay"),
    ("compose-otel-collector-1", "compose", "otel-collector"),
    ("compose-prometheus-1", "compose", "prometheus"),
    ("compose-tempo-1", "compose", "tempo"),
    ("dashboard-lifekit-dashboard-1", "dashboard", "lifekit-dashboard"),
    ("edge-oauth2-proxy-1", "edge", "oauth2-proxy"),
    ("edge-traefik-1", "edge", "traefik"),
    ("finance-sentry-api", "finance-sentry", "api"),
    ("finance-sentry-frontend", "finance-sentry", "frontend"),
    ("finance-sentry-gateway", "finance-sentry", "gateway"),
    ("finance-sentry-mcp", "finance-sentry", "mcp"),
    ("finance-sentry-postgres", "finance-sentry", "postgres"),
    ("identity-logto-1", "identity", "logto"),
    ("identity-postgres-1", "identity", "postgres"),
    ("learn-mcp-learn-mcp-1", "learn-mcp", "learn-mcp"),
    ("openclaw-google-workspace-mcp-1", "openclaw", "google-workspace-mcp"),
    ("openclaw-google-workspace-mcp-fleet-1", "openclaw", "google-workspace-mcp-fleet"),
    ("openclaw-openclaw-browser-1", "openclaw", "openclaw-browser"),
    ("openclaw-openclaw-gateway-1", "openclaw", "openclaw-gateway"),
    ("openclaw-searxng-1", "openclaw", "searxng"),
    ("reminder-bot-reminder-bot-1", "reminder-bot", "reminder-bot"),
    ("wger-cache-1", "wger", "cache"),
    ("wger-db-1", "wger", "db"),
    ("wger-nginx-1", "wger", "nginx"),
    ("wger-powersync-1", "wger", "powersync"),
    ("wger-web-1", "wger", "web"),
]
# Each way a container fails, as `docker inspect` reports its State, and its
# RestartCount. The crash loop comes last: its rules read the increase of the
# restart count, which reads 0 in Prometheus only before it.
OUTAGES = [
    (
        "exited",
        {"Status": "exited", "Running": False, "Restarting": False,
         "OOMKilled": False, "ExitCode": 1},
        0,
    ),
    (
        "oom-killed",
        {"Status": "restarting", "Running": True, "Restarting": True,
         "OOMKilled": True, "ExitCode": 137},
        0,
    ),
    (
        "unhealthy",
        {"Status": "running", "Running": True, "Restarting": False,
         "OOMKilled": False, "ExitCode": 0, "Health": {"Status": "unhealthy"}},
        0,
    ),
    (
        "crash-looping",
        {"Status": "running", "Running": True, "Restarting": False,
         "OOMKilled": False, "ExitCode": 0, "Health": {"Status": "healthy"}},
        5,
    ),
]  # fmt: skip


def docker(*args: str) -> str:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def request(url: str, body: dict | None = None):
    req = urllib.request.Request(
        url,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def require_images() -> None:
    __tracebackhide__ = True
    if not shutil.which("docker"):
        tool_missing("grafana", "docker is not available")
    for image in (GRAFANA_IMAGE, PROMETHEUS_IMAGE):
        if subprocess.run(
            ["docker", "image", "inspect", image], capture_output=True
        ).returncode:
            tool_missing("grafana", f"{image} is not present")


def provisioned_alerting(tmp: Path) -> Path:
    """The contact point as scripts/deploy.sh renders it, with a stand-in chat."""
    alerting = tmp / "alerting"
    alerting.mkdir(mode=0o755)
    rendered = alerting / "contact-points.yml"
    rendered.write_text(
        CONTACT_POINTS.read_text().replace("__TELEGRAM_CHAT_ID__", "1000001")
    )
    rendered.chmod(0o644)
    return alerting


def run_grafana(network: str, alerting: Path, *args: str) -> str:
    return docker(
        "run", "-d", "--network", network, "-p", "127.0.0.1::3000", *args,
        "-e", "GF_AUTH_ANONYMOUS_ENABLED=true",
        "-e", "GF_AUTH_ANONYMOUS_ORG_ROLE=Admin",
        "-e", "TELEGRAM_BOT_TOKEN=stand-in",
        "-v", f"{PROVISIONING / 'datasources'}:/etc/grafana/provisioning/datasources:ro",
        "-v", f"{alerting}:/etc/grafana/provisioning/alerting:ro",
        GRAFANA_IMAGE,
    )  # fmt: skip


def published(cid: str, port: int) -> str:
    host_port = docker("port", cid, f"{port}/tcp").splitlines()[0].rsplit(":", 1)[1]
    return f"http://127.0.0.1:{host_port}"


def ready_grafana(cid: str) -> tuple[str, str]:
    """The Grafana's address and the uid of a `lifekit` folder made in it."""
    base = published(cid, 3000)
    # Grafana provisions the datasources before it serves its API.
    for _ in range(240):
        try:
            request(f"{base}/api/datasources/uid/prometheus")
            break
        except (urllib.error.URLError, ConnectionError):
            time.sleep(0.5)
    else:
        pytest.fail(docker("logs", cid))
    return base, request(f"{base}/api/folders", {"title": "lifekit"})["uid"]


@pytest.fixture(scope="module")
def grafana():
    require_images()
    # One network per evaluation; only the empty-prometheus one has a Prometheus.
    networks = {
        name: f"lifekit-annotations-{name}-{uuid.uuid4().hex[:12]}"
        for name in EVALUATIONS
    }
    containers: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        # No scrape jobs: the Prometheus holds no series at all.
        (Path(tmp) / "prometheus.yml").write_text("global: {}\n")
        # The image runs Prometheus as nobody; a temporary directory is 0700.
        Path(tmp).chmod(0o755)
        (Path(tmp) / "prometheus.yml").chmod(0o644)
        alerting = provisioned_alerting(Path(tmp))
        try:
            for network in networks.values():
                docker("network", "create", network)
            containers.append(docker(
                "run", "-d", "--network", networks["empty-prometheus"],
                "--network-alias", "prometheus",
                "-v", f"{tmp}:/etc/lifekit:ro", PROMETHEUS_IMAGE,
                "--config.file=/etc/lifekit/prometheus.yml",
            ))  # fmt: skip
            grafanas = {}
            for name, network in networks.items():
                containers.append(run_grafana(network, alerting))
                grafanas[name] = containers[-1]
            yield {name: ready_grafana(cid) for name, cid in grafanas.items()}
        finally:
            for cid in containers:
                subprocess.run(["docker", "rm", "-f", cid], capture_output=True)
            for network in networks.values():
                subprocess.run(
                    ["docker", "network", "rm", network], capture_output=True
                )


@pytest.fixture(scope="module")
def outage():
    """A Grafana whose Prometheus scrapes the real scrape config every second.
    Of its targets only Prometheus, Grafana and container-exporter resolve here,
    and a web server stands in for container-exporter, serving the exposition
    the yielded function is handed."""
    require_images()
    network = f"lifekit-annotations-outage-{uuid.uuid4().hex[:12]}"
    containers: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        tmp.chmod(0o755)
        www = tmp / "www"
        www.mkdir(mode=0o755)
        # A file_sd job has no target while its service is down, and none here.
        jobs = [
            {
                key: job[key]
                for key in ("job_name", "metrics_path", "static_configs")
                if key in job
            }
            for job in yaml.safe_load(PROMETHEUS_CONFIG.read_text())["scrape_configs"]
            if "static_configs" in job
        ]
        config = tmp / "prometheus.yml"
        config.write_text(
            yaml.safe_dump(
                {
                    "global": {"scrape_interval": "1s", "scrape_timeout": "1s"},
                    "scrape_configs": jobs,
                }
            )
        )
        config.chmod(0o644)
        alerting = provisioned_alerting(tmp)
        try:
            docker("network", "create", network)
            # The Prometheus image's busybox serves the exposition.
            containers.append(docker(
                "run", "-d", "--network", network,
                "--network-alias", "container-exporter",
                "-v", f"{www}:/srv:ro", "--entrypoint", "httpd", PROMETHEUS_IMAGE,
                "-f", "-p", "9417", "-h", "/srv",
            ))  # fmt: skip
            containers.append(docker(
                "run", "-d", "--network", network, "--network-alias", "prometheus",
                "-p", "127.0.0.1::9090", "-v", f"{tmp}:/etc/lifekit:ro",
                PROMETHEUS_IMAGE, "--config.file=/etc/lifekit/prometheus.yml",
            ))  # fmt: skip
            prometheus = published(containers[-1], 9090)
            containers.append(
                run_grafana(network, alerting, "--network-alias", "grafana")
            )
            base, folder = ready_grafana(containers[-1])

            def serve(samples: list[tuple[str, dict, float]]) -> None:
                """Serve the samples at /metrics and return once Prometheus
                has scraped them."""
                written = time.time()
                staged = www / "metrics.staged"
                staged.write_text(exporter.render(samples))
                staged.chmod(0o644)
                os.replace(staged, www / "metrics")
                # A scrape stamps its samples with the time it began, so a
                # later stamp read the file as written here.
                query = "timestamp(docker_exporter_scrape_errors)"
                for _ in range(300):
                    try:
                        result = request(f"{prometheus}/api/v1/query?query={query}")[
                            "data"
                        ]["result"]
                    except (urllib.error.URLError, ConnectionError):
                        result = []
                    if result and float(result[0]["value"][1]) > written:
                        return
                    time.sleep(0.1)
                pytest.fail(docker("logs", containers[1]))

            yield base, folder, serve
        finally:
            for cid in containers:
                subprocess.run(["docker", "rm", "-f", cid], capture_output=True)
            subprocess.run(["docker", "network", "rm", network], capture_output=True)


def preview(base: str, folder: str, group: dict, rule: dict) -> list[dict]:
    """The alerts Grafana's rule preview builds from one evaluation of the rule."""
    return request(
        f"{base}/api/v1/rule/test/grafana",
        {
            "rule": {
                "for": rule.get("for", "0s"),
                "labels": rule.get("labels", {}),
                "annotations": rule.get("annotations", {}),
                "grafana_alert": {
                    "title": rule["title"],
                    "condition": rule["condition"],
                    "data": rule["data"],
                    "no_data_state": rule.get("noDataState", "NoData"),
                    "exec_err_state": rule.get("execErrState", "Alerting"),
                },
            },
            "folderUid": folder,
            "folderTitle": "lifekit",
            "ruleGroup": group["name"],
        },
    )


def evaluated(alert: dict) -> str | None:
    """NoData or Error, or None for a series. Grafana renames an alert whose
    rule has execErrState Error to DatasourceError; it marks any other NoData or
    Error with grafana_state_reason."""
    if alert["labels"].get("alertname") == "DatasourceError":
        return "Error"
    return alert["annotations"].get("grafana_state_reason")


@pytest.mark.parametrize("evaluation", EVALUATIONS)
@pytest.mark.parametrize(
    ("group", "rule"), RULES, ids=[rule["uid"] for _, rule in RULES]
)
def test_summary_and_description_render_without_a_series(
    grafana, evaluation, group, rule
):
    alerts = preview(*grafana[evaluation], group, rule)
    assert alerts
    for alert in alerts:
        assert evaluated(alert) in EVALUATIONS[evaluation], alert
        for key in ("summary", "description"):
            template = rule.get("annotations", {}).get(key, "")
            text = alert["annotations"].get(key, "")
            left = [PRINTF_ERROR] if PRINTF_ERROR in text else []
            if "{{" in template and text == template:
                left.append("the template, kept")
            if MISSING in text:
                left.append(MISSING)
            if template.strip() and not text.strip():
                left.append("nothing")
            assert not left, f"{key}: {text}"


# Grafana reads provisioning at startup only, so one read serves every render.
@functools.cache
def provisioned_message(base: str) -> str:
    """The Telegram contact point's message template as Grafana provisioned it
    from the file. Provisioning expands $NAME in its settings from the
    environment, so a template variable in the file arrives empty."""
    for _ in range(60):
        points = request(f"{base}/api/v1/provisioning/contact-points")
        messages = [p["settings"]["message"] for p in points if p["type"] == "telegram"]
        if messages:
            (message,) = messages
            return message
        time.sleep(0.5)
    pytest.fail(f"no Telegram contact point provisioned: {points}")


def telegram_message(base: str, alerts: list[dict]) -> str:
    """The contact point's Telegram message for one notification group, from
    Grafana's template test, which runs the notifier's template engine."""
    result = request(
        f"{base}/api/alertmanager/grafana/config/api/v1/templates/test",
        {
            "name": "message",
            "template": '{{ define "message" }}'
            + provisioned_message(base)
            + "{{ end }}",
            "alerts": alerts,
        },
    )
    assert not result.get("errors"), result
    (text,) = [r["text"] for r in result["results"]]
    return text


class TelegramHTML(HTMLParser):
    """The text Telegram shows for a message sent with parse_mode HTML. Telegram
    refuses a message with a tag left open or closed out of order."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.open: list[str] = []
        self.text: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.open.append(tag)

    def handle_endtag(self, tag):
        assert self.open and self.open.pop() == tag, f"</{tag}> closes nothing"

    def handle_data(self, data):
        self.text.append(data)


def shown(message: str) -> str:
    parser = TelegramHTML()
    parser.feed(message)
    parser.close()
    assert not parser.open, f"left open: {parser.open}"
    return "".join(parser.text)


def paging_groups(alerts: list[dict]) -> list[list[dict]]:
    """The alerts in the notification groups the policy pages Telegram with."""
    # The policy as scripts/render-heartbeat.sh renders it with the heartbeat off.
    (root,) = yaml.safe_load(POLICIES.read_text().replace("__HEARTBEAT_ROUTES__", ""))[
        "policies"
    ]
    groups: dict[tuple, list[dict]] = {}
    for alert in alerts:
        for route in deliveries(root, alert["labels"], {}):
            if route["mute"]:
                continue
            # Two routes with the same settings share a key here, which can
            # only make a group larger than Grafana's.
            key = (
                route["receiver"],
                route["repeat_interval"],
                *(alert["labels"].get(label, "") for label in route["group_by"]),
            )
            groups.setdefault(key, []).append(alert)
    return list(groups.values())


def resolved(alert: dict) -> dict:
    """Grafana reads an alert whose end has passed as resolved."""
    return {**alert, "endsAt": alert["startsAt"]}


def firing(alert: dict) -> dict:
    """Grafana reads an alert with no end as firing. A preview ends its alerts
    two minutes after the evaluation, and previewing every rule can take longer
    than that (about 4 s a rule where a datasource name takes that long to fail
    to resolve), so a preview's own end may have passed by the time it renders."""
    return {key: value for key, value in alert.items() if key != "endsAt"}


def sendable(message: str) -> str:
    """The text Telegram shows for a message that fits in one message."""
    units = len(message.encode("utf-16-le")) // 2
    assert units <= TELEGRAM_LIMIT, f"{units} UTF-16 units:\n{message}"
    return shown(message)


def test_an_unanswering_datasource_pages_its_rules_and_error_within_telegrams_limit(
    grafana,
):
    # Intent (the over-long DatasourceError message): when Prometheus or Loki
    # stops answering, the owner gets a Telegram message within Telegram's 4096
    # characters that names the rules that could not evaluate and the query
    # error Grafana recorded.
    base, folder = grafana["no-prometheus"]
    groups = paging_groups(
        [
            alert
            for group, rule in RULES
            for alert in preview(base, folder, group, rule)
            if alert["labels"]["alertname"] == "DatasourceError"
        ]
    )
    paged = {a["labels"]["datasource_uid"] for alerts in groups for a in alerts}
    assert paged == {"prometheus", "loki"}
    for alerts in groups:
        text = sendable(telegram_message(base, [firing(a) for a in alerts]))
        sendable(telegram_message(base, [resolved(a) for a in alerts]))
        missing = [
            a["labels"]["rulename"]
            for a in alerts
            if a["labels"]["rulename"] not in text
        ]
        assert not missing, text
        for datasource in {a["labels"]["datasource_uid"] for a in alerts}:
            errors = [
                a["annotations"]["Error"]
                for a in alerts
                if a["labels"]["datasource_uid"] == datasource
            ]
            assert any(error in text for error in errors), (datasource, text)


def failing(state: dict, restarts: int) -> list[tuple[str, dict, float]]:
    """The exporter's samples for every box container in one State."""
    return [
        sample
        for name, project, service in BOX_CONTAINERS
        for sample in exporter.container_samples(
            {
                "Name": f"/{name}",
                "RestartCount": restarts,
                "State": state,
                "Config": {
                    # The labels `docker compose up` sets on a service's
                    # container; the paging container rules select on all three.
                    "Labels": {
                        "com.docker.compose.project": project,
                        "com.docker.compose.service": service,
                        "com.docker.compose.oneoff": "False",
                    }
                },
            }
        )
    ] + [("docker_exporter_scrape_errors", {}, 0.0)]


def mentioned(value: str, text: str) -> bool:
    """Whether the text holds the value as a whole name, not inside a longer
    one: backstage-db does not name backstage."""
    return re.search(rf"(?<![\w.:/-]){re.escape(value)}(?![\w.:/-])", text) is not None


def test_many_failing_containers_page_one_message_per_rule_naming_each_within_telegrams_limit(
    outage,
):
    # Intent (container alert groups past Telegram's limit): when many
    # containers fail one rule at once, the owner still gets a Telegram message
    # within Telegram's 4096 characters that names each affected container,
    # and each recovery still names the container that recovered, as the
    # contact point's resolved line does for a single alert.
    base, folder, serve = outage
    rules = [
        (group, rule)
        for group, rule in RULES
        if any(d["datasourceUid"] == "prometheus" for d in rule["data"])
    ]
    checked: set[frozenset] = set()
    for name, state, restarts in OUTAGES:
        serve(failing(state, restarts))
        # The preview returns a series in Normal state too, ending as it
        # starts; the notifier sends an alert only once it fired.
        groups = paging_groups(
            [
                alert
                for group, rule in rules
                for alert in preview(base, folder, group, rule)
                if alert["endsAt"] != alert["startsAt"]
            ]
        )
        # Each outage fails some rule for every container at once.
        assert max(len(alerts) for alerts in groups) == len(BOX_CONTAINERS), name
        for alerts in groups:
            key = frozenset(json.dumps(a["labels"], sort_keys=True) for a in alerts)
            if key in checked:
                continue
            checked.add(key)
            # What each alert is about: the labels no two alerts of the group share.
            own = [
                label
                for label in alerts[0]["labels"]
                if len({a["labels"].get(label) for a in alerts}) == len(alerts)
            ]
            # Containers fail one at a time, then recover one at a time.
            for k in range(1, len(alerts) + 1):
                for notification in (
                    alerts[:k],
                    [resolved(a) for a in alerts[:k]] + alerts[k:],
                ):
                    text = sendable(telegram_message(base, notification))
                    missing = [
                        {label: a["labels"][label] for label in own}
                        for a in notification
                        if not any(mentioned(a["labels"][label], text) for label in own)
                    ]
                    assert not missing, f"{name}: {missing} not named in\n{text}"


def test_each_host_timer_recovery_names_the_timer_that_recovered(grafana):
    # Intent (a failed host check pages): host-timer-failed fires once
    # per timer and the policy groups by alertname, so each recovery names its
    # timer, or two recoveries in one message read the same.
    base, _ = grafana["empty-prometheus"]
    (rule,) = [rule for _, rule in RULES if rule["uid"] == "host-timer-failed"]
    units = ("lifekit-unrouted", "lifekit-offbox-backup")
    alerts = [
        {
            "labels": {"alertname": rule["title"], **rule["labels"],
                       "unit": unit, "kind": "timer"},
            "annotations": {"summary": f"host timer {unit} has failed or stopped for 2 hours"},
            "startsAt": "2026-12-28T06:36:46Z",
        }
        for unit in units
    ]  # fmt: skip
    text = sendable(telegram_message(base, [resolved(a) for a in alerts]))
    assert all(mentioned(unit, text) for unit in units), text
