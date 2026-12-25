"""Every provisioned Grafana alert rule renders its summary and description
when its query returns nothing, in the Grafana that compose pins.

Bug this guards: a NoData or Error evaluation carries no reduced value, so
`$values.B` is missing. Grafana 11.2 expands annotations with
missingkey=invalid, so a function reading `$values.B.Value` gets nil:
humanizeDuration fails the expansion and Grafana keeps the raw template,
printf renders `%!f(<nil>)`, and a bare value renders `[no value]`. Live,
app-door-unanswered, intake-spool-stuck, unrouted-check-stale and
disk-over-budget logged "can't convert <nil> to float" at their first
evaluation, and an Error evaluation (execErrState: Error) sends the same text
to Telegram as DatasourceError.

Each rule goes through Grafana's own rule preview (POST /api/v1/rule/test/grafana),
which evaluates it and expands its annotations as the scheduler does. The
committed datasources file points Prometheus at an empty pinned Prometheus, so
every query that reads a series returns none, and Loki at a name that does not
resolve, so the Loki rules evaluate to Error.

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
from pathlib import Path

import pytest
from ci_tools import tool_missing

yaml = pytest.importorskip("yaml")

REPO = Path(__file__).resolve().parents[2]
PROVISIONING = REPO / "compose/observability/grafana/provisioning"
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
# How it prints a missing key. A missing series label prints the same, and a
# NoData or Error evaluation has no series labels, so this is checked only in
# an annotation that reads no label.
MISSING = "[no value]"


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
    network = f"lifekit-annotations-{uuid.uuid4().hex[:12]}"
    containers: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        # No scrape jobs: the Prometheus holds no series at all.
        (Path(tmp) / "prometheus.yml").write_text("global: {}\n")
        # The image runs Prometheus as nobody; a temporary directory is 0700.
        Path(tmp).chmod(0o755)
        (Path(tmp) / "prometheus.yml").chmod(0o644)
        docker("network", "create", network)
        try:
            containers.append(docker(
                "run", "-d", "--network", network, "--network-alias", "prometheus",
                "-v", f"{tmp}:/etc/lifekit:ro", PROMETHEUS_IMAGE,
                "--config.file=/etc/lifekit/prometheus.yml",
            ))  # fmt: skip
            containers.append(docker(
                "run", "-d", "--network", network, "-p", "127.0.0.1::3000",
                "-e", "GF_AUTH_ANONYMOUS_ENABLED=true",
                "-e", "GF_AUTH_ANONYMOUS_ORG_ROLE=Admin",
                "-v", f"{PROVISIONING / 'datasources'}:/etc/grafana/provisioning/datasources:ro",
                GRAFANA_IMAGE,
            ))  # fmt: skip
            port = (
                docker("port", containers[-1], "3000/tcp")
                .splitlines()[0]
                .rsplit(":", 1)[1]
            )
            base = f"http://127.0.0.1:{port}"
            # Grafana provisions the datasources before it serves its API.
            for _ in range(240):
                try:
                    request(f"{base}/api/datasources/uid/prometheus")
                    break
                except (urllib.error.URLError, ConnectionError):
                    time.sleep(0.5)
            else:
                pytest.fail(docker("logs", containers[-1]))
            folder = request(f"{base}/api/folders", {"title": "lifekit"})["uid"]
            yield base, folder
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


@pytest.mark.parametrize(
    ("group", "rule"), RULES, ids=[rule["uid"] for _, rule in RULES]
)
def test_summary_and_description_render_without_a_value(grafana, group, rule):
    alerts = preview(*grafana, group, rule)
    assert alerts
    for alert in alerts:
        for key in ("summary", "description"):
            template = rule.get("annotations", {}).get(key, "")
            text = alert["annotations"].get(key, "")
            left = [PRINTF_ERROR] if PRINTF_ERROR in text else []
            if "{{" in template and text == template:
                left.append("the template, kept")
            if "$labels" not in template and MISSING in text:
                left.append(MISSING)
            assert not left, f"{key}: {text}"
