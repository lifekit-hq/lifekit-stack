"""Platform pieces of the ops door (issues #543, #827): the Grafana route, the
compose service, the receiver's transport run against the real queue script, the
ensure script, and (until the follow-up issue removes it) the host drain with a
stub fleet-policy. The receiver's own lifecycle is tested by
compose/ops-door/test (node:test)."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
ALERTING = REPO / "compose/observability/grafana/provisioning/alerting"
DRAIN = REPO / "scripts/ops-door/drain-escalations.py"
ENSURE = REPO / "scripts/ensure-ops-door.sh"
JOBQ = REPO / "skills/job-queue/jobq.py"
STORE_JS = REPO / "compose/ops-door/store.js"


def test_every_alert_also_reaches_the_door_and_telegram_is_unchanged():
    doc = yaml.safe_load(
        (ALERTING / "policies.yml.tmpl").read_text().replace("__HEARTBEAT_ROUTES__", "")
    )
    routes = doc["policies"][0]["routes"]
    door = next(r for r in routes if r["receiver"] == "ops-door")
    assert door["continue"] is True
    assert "object_matchers" not in door  # any severity
    # Telegram: critical pages, everything else stays muted, and both come after the door.
    tg = [r for r in routes if r["receiver"] == "telegram-lifekit"]
    assert [r.get("object_matchers") for r in tg] == [
        [["severity", "=", "critical"]],
        None,
    ]
    assert routes.index(door) < routes.index(tg[0])


def test_contact_point_posts_to_the_receiver():
    text = (ALERTING / "contact-points.yml.tmpl").read_text()
    points = yaml.safe_load(text)["contactPoints"]
    door = next(p for p in points if p["name"] == "ops-door")
    (receiver,) = door["receivers"]
    assert receiver["type"] == "webhook"
    assert receiver["settings"]["url"] == "http://ops-door:8097/alerts"
    assert receiver["disableResolveMessage"] is False
    assert any(p["name"] == "telegram-lifekit" for p in points)


def test_compose_service_meets_the_policy_and_contract():
    svc = yaml.safe_load((REPO / "compose/docker-compose.yml").read_text())["services"][
        "ops-door"
    ]
    assert svc["read_only"] is True
    assert svc["deploy"]["resources"]["limits"]["memory"] == "128m"
    labels = svc["labels"]
    assert labels["lifekit.contract"] == "v1"
    assert labels["lifekit.contract.port"] == "8097"
    assert labels["lifekit.contract.ingress"] == "internal"
    assert "ports" not in svc
    # No credential at all: the door writes a directory, not a service.
    env = svc["environment"]
    assert not [k for k in env if "TOKEN" in k or "SECRET" in k or "GITHUB" in k]
    assert env["OPS_DOOR_JOBQ_DIR"] == "/jobq-store"
    assert env["OPS_DOOR_JOBQ_SCRIPT"] == "/opt/job-queue/jobq.py"
    # The queue script is the installed skill, read-only; the store is the
    # gateway's job-queue directory, read-write (jobq.py stays the only writer).
    vols = svc["volumes"]
    assert any(
        v.endswith("/job-queue:/jobq-store") and "/var/lib/lifekit" in v for v in vols
    )
    assert any(v.endswith("/skills/job-queue:/opt/job-queue:ro") for v in vols)


def fake_fleet_policy(tmp: Path, exit_code: int = 0) -> tuple[Path, Path]:
    log = tmp / "calls.log"
    bin_ = tmp / "fleet-policy"
    bin_.write_text(
        f"#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> {log}\nexit {exit_code}\n"
    )
    bin_.chmod(bin_.stat().st_mode | stat.S_IXUSR)
    return bin_, log


def spool_call(spool: Path, call_id: str) -> None:
    (spool / f"{call_id}.json").write_text(
        json.dumps(
            {
                "id": call_id,
                "title": "Alert still repeating",
                "question": "What next?",
                "kind": "call",
                "tier": 2,
            }
        )
    )


def drain(spool: Path, fp: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, "OPS_DOOR_SPOOL_DIR": str(spool), "FLEET_POLICY_BIN": str(fp)}
    return subprocess.run(
        ["python3", str(DRAIN)], env=env, capture_output=True, text=True, check=False
    )


def test_drain_files_one_decide_call_and_never_a_second(tmp_path):
    fp, log = fake_fleet_policy(tmp_path)
    spool = tmp_path / "spool"
    spool.mkdir()
    spool_call(spool, "ops-repeat-abc123-7")
    assert drain(spool, fp).returncode == 0
    assert drain(spool, fp).returncode == 0  # a second run finds nothing to do
    calls = log.read_text().splitlines()
    assert len(calls) == 1
    assert calls[0].startswith(
        "decide ops-repeat-abc123-7 --kind call --tier 2 --rec another-fix"
    )
    assert "--origin alertmanager" in calls[0]
    assert (spool / "done/ops-repeat-abc123-7.json").exists()
    assert not (spool / "ops-repeat-abc123-7.json").exists()


def test_a_failed_decide_stays_spooled_for_the_next_run(tmp_path):
    fp, log = fake_fleet_policy(tmp_path, exit_code=3)
    spool = tmp_path / "spool"
    spool.mkdir()
    spool_call(spool, "ops-repeat-abc123-7")
    result = drain(spool, fp)
    assert result.returncode == 1
    assert (spool / "ops-repeat-abc123-7.json").exists()
    assert len(log.read_text().splitlines()) == 1


def test_a_request_whose_id_does_not_match_its_file_is_refused(tmp_path):
    fp, log = fake_fleet_policy(tmp_path)
    spool = tmp_path / "spool"
    spool.mkdir()
    (spool / "ops-repeat-a-1.json").write_text(
        json.dumps({"id": "other; rm -rf", "title": "t"})
    )
    assert drain(spool, fp).returncode == 1
    assert not log.exists()


def test_ensure_fails_loudly_when_there_is_no_receiver(tmp_path):
    docker = tmp_path / "docker"
    docker.write_text("#!/usr/bin/env bash\nexit 0\n")
    docker.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    result = subprocess.run(
        ["bash", str(ENSURE)], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 1
    assert "no running container" in result.stderr


def fake_docker(tmp: Path, exec_script: str) -> dict[str, str]:
    """A `docker` whose `ps` finds a container and whose `exec` runs `exec_script`."""
    docker = tmp / "docker"
    docker.write_text(
        '#!/usr/bin/env bash\n[ "$1" = ps ] && { echo abc123; exit 0; }\n'
        f"{exec_script}\n"
    )
    docker.chmod(0o755)
    return {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "OPS_DOOR_WAIT": "0"}


def run_ensure(env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(ENSURE)], env=env, capture_output=True, text=True, check=False
    )


def test_ensure_reports_a_store_that_is_not_ready(tmp_path):
    result = run_ensure(fake_docker(tmp_path, "exit 1"))
    assert result.returncode == 1
    assert "/ready did not answer 200" in result.stderr
    assert "GITHUB" not in result.stderr  # the door holds no token any more


def test_ensure_passes_when_ready_and_the_webhook_answers(tmp_path):
    result = run_ensure(fake_docker(tmp_path, "exit 0"))
    assert result.returncode == 0, result.stderr
    assert "ready" in result.stdout and "webhook receiver answers" in result.stdout


def test_ensure_fails_when_the_webhook_path_does_not_answer(tmp_path):
    # /ready answers (the first exec), the webhook check (the second) does not.
    flag = tmp_path / "seen"
    script = f"[ -e {flag} ] && exit 2; touch {flag}; exit 0"
    result = run_ensure(fake_docker(tmp_path, script))
    assert result.returncode == 1
    assert "webhook receiver" in result.stderr


# The receiver's transport against the real queue script: the door writes the
# fleet store through the same jobq.py the gateway runs, so a drift in either
# one shows here, not on the box.
needs_node = pytest.mark.skipif(
    shutil.which("node") is None, reason="node not installed"
)

DRIVER = """
import { execRunner, createJobqStore } from "%(store)s";
import { createApp } from "%(app)s";
const dir = process.env.JOBQ_DIR;
const store = createJobqStore({ run: execRunner({ script: "%(jobq)s", dir }), dir });
const app = createApp({ store });
const alert = (status, extra = {}) => ({
  status, labels: { alertname: "disk-full", severity: "critical", instance: "box" },
  annotations: { summary: "disk is full", runbook_url: "docs/runbook.md#disk" }, ...extra,
});
const out = [];
for (const status of ["firing", "firing", "resolved", "firing"]) {
  out.push((await app.handlePayload({ alerts: [alert(status)] })).receipts[0]);
}
console.log(JSON.stringify(out));
"""


def run_driver(tmp: Path) -> list[dict]:
    store = tmp / "store"
    store.mkdir(mode=0o700)
    driver = tmp / "driver.mjs"
    driver.write_text(
        DRIVER
        % {
            "store": STORE_JS.as_uri(),
            "app": (STORE_JS.parent / "app.js").as_uri(),
            "jobq": JOBQ,
        }
    )
    env = {**os.environ, "JOBQ_DIR": str(store)}
    done = subprocess.run(
        ["node", str(driver)], env=env, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    listing = subprocess.run(
        ["python3", str(JOBQ), "list", "--json"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return [json.loads(done.stdout), json.loads(listing.stdout)]


@needs_node
def test_door_writes_an_alert_item_through_the_real_queue_script(tmp_path):
    receipts, listing = run_driver(tmp_path)
    assert [r["outcome"] for r in receipts] == [
        "firing",
        "repeat",
        "resolved",
        "reopened",
    ]
    assert len({r["id"] for r in receipts}) == 1  # one item per fingerprint
    assert listing["schema"] == "jobq-list.v1"
    (item,) = listing["jobs"]
    assert item["ref"] == receipts[0]["id"]
    assert item["kind"] == item["type"] == "alert"
    assert item["owner"] == "firstmate"
    assert item["class"] == "ops"
    assert item["origin"] == "grafana"
    assert item["fingerprint"].startswith("disk-full{")
    assert "[critical]" in item["acceptance"]
    assert "docs/runbook.md#disk" in item["acceptance"]
    assert item["state"] in ("submitted", "working")  # reopened by the last firing
