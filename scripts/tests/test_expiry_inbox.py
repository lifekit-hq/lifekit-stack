"""expiry_inbox.py: each credential warning reaches the Infinitary Inbox.

Intent: "each warning also reaches the Infinitary Inbox through the relay that
already sends notes there, so the first mate files the renewal". The queries are
the provisioned rules' own, evaluated by promtool; the notes go through the real
kit-relay, rendered with a stand-in infinitary-axi.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_alert_rules as alerts

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/credential-expiry/expiry_inbox.py"
_spec = importlib.util.spec_from_file_location("expiry_inbox", SCRIPT)
inbox = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(inbox)

QUERIES = dict(inbox.warning_rules(alerts.DOC))
DAY_S = 86400
END = "lifekit_credential_expiry_timestamp_seconds"


def dated(credential: str, days: float) -> list[tuple[str, str]]:
    return [(f'{END}{{credential="{credential}"}}', f"{days * DAY_S + 300}x10")]


@pytest.mark.parametrize(
    ("uid", "series", "warns"),
    [
        ("credential-expiring", dated("infinitary-login", 6), True),
        ("credential-expiring", dated("infinitary-login", 8), False),
        ("credential-expiring", dated("setup-token", 6), False),
        ("setup-token-expiring", dated("setup-token", 29), True),
        ("setup-token-expiring", dated("setup-token", 31), False),
        (
            "credential-refresh-failing",
            [('lifekit_credential_refresh_ok{credential="google-grant"}', "0x10")],
            True,
        ),
        (
            "credential-refresh-failing",
            [('lifekit_credential_refresh_ok{credential="google-grant"}', "1x10")],
            False,
        ),
    ],
)
def test_the_query_holds_when_the_rule_alerts(uid, series, warns):
    code, output = alerts.promtool_expr_alerts(QUERIES[uid], series, "5m")
    if warns:
        assert code != 0 and "got:" in output, output
    else:
        assert code == 0, output


SOURCE = 'lifekit_credential_source_up{source="grant-refresh",home="kit"}'


@pytest.mark.parametrize(
    ("values", "warns"),
    [
        ("0x300", True),
        # Down for one hour, then answering again, then down for one hour.
        ("0x60 1x120 0x60", False),
        ("1x300", False),
    ],
    ids=["down-three-hours", "down-briefly", "up"],
)
def test_an_unknown_waits_out_the_rules_own_for(values, warns):
    code, output = alerts.promtool_expr_alerts(
        QUERIES["credential-expiry-unknown"], [(SOURCE, values)], "4h"
    )
    if warns:
        assert code != 0 and "got:" in output, output
    else:
        assert code == 0, output


@pytest.fixture
def prometheus():
    answers: dict[str, list] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            query = parse_qs(urlparse(self.path).query)["query"][0]
            payload = json.dumps(
                {"status": "success", "data": {"result": answers.get(query, [])}}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", answers
    server.shutdown()
    server.server_close()


def result(value: float, **labels: str) -> dict:
    return {"metric": labels, "value": [0, str(value)]}


@pytest.fixture
def relay(tmp_path, monkeypatch):
    """The repo's kit-relay rendered around an `infinitary-axi` that records its argv."""
    axi = tmp_path / "infinitary-axi"
    axi.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, sys\n"
        f"state = pathlib.Path({str(tmp_path)!r})\n"
        "code = int((state / 'exit').read_text())\n"
        "if code:\n    print('error: Infinitary is closed'); sys.exit(code)\n"
        "with open(state / 'notes', 'a') as f:\n    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "print(json.dumps({'event': 'ev-1a2b3c4d5e6f', 'listening': 1}))\n"
    )
    axi.chmod(0o755)
    (tmp_path / "exit").write_text("0")
    env = {**os.environ, "INFINITARY_AXI": str(axi)}
    for name in ("FLEET_POLICY", "TASKS_AXI", "DECIDE_HOME", "DECIDE_HOME_ALT"):
        env.pop(name, None)
    rendered = subprocess.run(
        ["bash", str(REPO / "scripts/kit-relay/install-kit-relay.sh"), "--print"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    path = tmp_path / "kit-relay"
    path.write_text(rendered)
    path.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))

    def notes() -> list[list[str]]:
        log = tmp_path / "notes"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text().splitlines()]

    return path, notes, tmp_path / "exit"


def run(prometheus, relay) -> int:
    return inbox.main(["--prometheus", prometheus[0], "--relay", str(relay[0])])


def test_a_warning_arrives_as_a_note_naming_the_credential_and_its_days(
    prometheus, relay
):
    prometheus[1][QUERIES["credential-expiring"]] = [
        result(6.2, credential="infinitary-login", home="admin", slot="4a1c096b")
    ]
    assert run(prometheus, relay) == 0
    (argv,) = relay[1]()
    assert argv[0] == "note"
    assert argv[argv.index("--source") + 1] == "credential-expiry"
    assert argv[argv.index("--request-id") + 1].startswith("exp-credential-expiring-")
    body = argv[-1]
    assert body.startswith("infinitary-login admin 4a1c096b ends in 6 days.")
    assert "Grafana rule credential-expiring" in body


def test_the_same_warning_keeps_its_request_id_within_the_week(prometheus, relay):
    prometheus[1][QUERIES["setup-token-expiring"]] = [
        result(29, credential="setup-token", home="lifekit-stack/agents")
    ]
    assert run(prometheus, relay) == 0
    prometheus[1][QUERIES["setup-token-expiring"]] = [
        result(28.9, credential="setup-token", home="lifekit-stack/agents")
    ]
    assert run(prometheus, relay) == 0
    first, second = (a[a.index("--request-id") + 1] for a in relay[1]())
    assert first == second


def test_each_credential_gets_its_own_note(prometheus, relay):
    prometheus[1][QUERIES["credential-refresh-failing"]] = [
        result(1, credential="google-grant", home="kit"),
        result(1, credential="drive-uploader-grant", home="doc-door"),
    ]
    assert run(prometheus, relay) == 0
    ids = {a[a.index("--request-id") + 1] for a in relay[1]()}
    assert len(ids) == 2


def test_nothing_is_sent_while_no_rule_holds(prometheus, relay):
    assert run(prometheus, relay) == 0
    assert relay[1]() == []


def test_a_closed_app_is_retried_next_pass_without_failing_the_unit(
    prometheus, relay, capsys
):
    prometheus[1][QUERIES["credential-refresh-failing"]] = [
        result(1, credential="google-grant", home="kit")
    ]
    relay[2].write_text("1")
    assert run(prometheus, relay) == 0
    assert "not sent (75)" in capsys.readouterr().err
    relay[2].write_text("0")
    assert run(prometheus, relay) == 0
    assert len(relay[1]()) == 1


def test_a_relay_without_the_expiry_sender_fails_the_unit(prometheus, relay):
    prometheus[1][QUERIES["credential-refresh-failing"]] = [
        result(1, credential="google-grant", home="kit")
    ]
    old = relay[0].read_text().replace("  expiry) SENDER=credential-expiry", "  gone)")
    relay[0].write_text(old)
    assert run(prometheus, relay) == 1
