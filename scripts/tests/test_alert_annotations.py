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

Skips when docker or either image is missing (no pull here). CI pulls both and
names grafana in LIFEKIT_CI_TOOLS, so there it fails instead.
"""

from __future__ import annotations

import json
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
from test_alert_rules import POLICIES, deliveries

yaml = pytest.importorskip("yaml")

REPO = Path(__file__).resolve().parents[2]
PROVISIONING = REPO / "compose/observability/grafana/provisioning"
CONTACT_POINTS = PROVISIONING / "alerting/contact-points.yml.tmpl"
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


@pytest.fixture(scope="module")
def grafana():
    if not shutil.which("docker"):
        tool_missing("grafana", "docker is not available")
    for image in (GRAFANA_IMAGE, PROMETHEUS_IMAGE):
        if subprocess.run(
            ["docker", "image", "inspect", image], capture_output=True
        ).returncode:
            tool_missing("grafana", f"{image} is not present")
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
        # The contact point as scripts/deploy.sh renders it, with a stand-in chat.
        alerting = Path(tmp) / "alerting"
        alerting.mkdir(mode=0o755)
        rendered = alerting / "contact-points.yml"
        rendered.write_text(
            CONTACT_POINTS.read_text().replace("__TELEGRAM_CHAT_ID__", "1000001")
        )
        rendered.chmod(0o644)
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
                containers.append(docker(
                    "run", "-d", "--network", network, "-p", "127.0.0.1::3000",
                    "-e", "GF_AUTH_ANONYMOUS_ENABLED=true",
                    "-e", "GF_AUTH_ANONYMOUS_ORG_ROLE=Admin",
                    "-e", "TELEGRAM_BOT_TOKEN=stand-in",
                    "-v", f"{PROVISIONING / 'datasources'}:/etc/grafana/provisioning/datasources:ro",
                    "-v", f"{alerting}:/etc/grafana/provisioning/alerting:ro",
                    GRAFANA_IMAGE,
                ))  # fmt: skip
                grafanas[name] = containers[-1]
            bases = {}
            for name, cid in grafanas.items():
                port = docker("port", cid, "3000/tcp").splitlines()[0].rsplit(":", 1)[1]
                base = f"http://127.0.0.1:{port}"
                # Grafana provisions the datasources before it serves its API.
                for _ in range(240):
                    try:
                        request(f"{base}/api/datasources/uid/prometheus")
                        break
                    except (urllib.error.URLError, ConnectionError):
                        time.sleep(0.5)
                else:
                    pytest.fail(docker("logs", cid))
                folder = request(f"{base}/api/folders", {"title": "lifekit"})["uid"]
                bases[name] = (base, folder)
            yield bases
        finally:
            for cid in containers:
                subprocess.run(["docker", "rm", "-f", cid], capture_output=True)
            for network in networks.values():
                subprocess.run(
                    ["docker", "network", "rm", network], capture_output=True
                )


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


def test_an_unanswering_datasource_pages_its_rules_and_error_within_telegrams_limit(
    grafana,
):
    # Intent (the over-long DatasourceError message): when Prometheus or Loki
    # stops answering, the owner gets a Telegram message within Telegram's 4096
    # characters that names the rules that could not evaluate and the query
    # error Grafana recorded.
    base, folder = grafana["no-prometheus"]
    # The policy as scripts/render-heartbeat.sh renders it with the heartbeat off.
    (root,) = yaml.safe_load(POLICIES.read_text().replace("__HEARTBEAT_ROUTES__", ""))[
        "policies"
    ]
    groups: dict[tuple, list[dict]] = {}
    for group, rule in RULES:
        for alert in preview(base, folder, group, rule):
            if alert["labels"]["alertname"] != "DatasourceError":
                continue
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
    paged = {
        a["labels"]["datasource_uid"] for alerts in groups.values() for a in alerts
    }
    assert paged == {"prometheus", "loki"}
    for alerts in groups.values():
        firing = telegram_message(base, alerts)
        # Resolved: Grafana reads an alert whose end has passed as resolved.
        resolved = telegram_message(
            base, [{**a, "endsAt": a["startsAt"]} for a in alerts]
        )
        for message in (firing, resolved):
            units = len(message.encode("utf-16-le")) // 2
            assert units <= TELEGRAM_LIMIT, f"{units} UTF-16 units:\n{message}"
            shown(message)
        text = shown(firing)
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
