"""expiry_inbox.py: each credential warning reaches the Infinitary Inbox.

Intent: "each warning also reaches the Infinitary Inbox through the relay that
already sends notes there, so the first mate files the renewal". The queries are
the provisioned rules' own, evaluated by promtool; the notes go through the real
kit-relay in test_kit_relay's harness, whose stand-in infinitary-axi answers in
the launcher's own shapes and whose stand-in `logger` keeps the relay's lines out
of the host's journal.
"""

from __future__ import annotations

import importlib.util
import json
import shlex
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_alert_rules as alerts
from test_kit_relay import Relay, write_exec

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


class PassRelay(Relay):
    """test_kit_relay's relay, run by the pass through `wrapper`.

    send() gives the relay sshd's fixed PATH, which drops the harness's stand-in
    `logger`; the wrapper puts it back, or the relay journals on the host.
    """

    def __init__(self, tmp: Path):
        super().__init__(tmp)
        self.wrapper = write_exec(
            tmp / "relay-in-test",
            "#!/bin/sh\n"
            f'export PATH={shlex.quote(str(self.bin))}:"$PATH"\n'
            f"export KIT_RELAY_TEST_LOG={shlex.quote(str(self.log))}\n"
            f'exec {shlex.quote(str(self.script))} "$@"\n',
        )


@pytest.fixture
def relay(tmp_path, monkeypatch) -> PassRelay:
    r = PassRelay(tmp_path)
    monkeypatch.setenv("HOME", r.env["HOME"])
    return r


def sent(relay: PassRelay) -> list[list[str]]:
    """Each note the relay handed to infinitary-axi, answered or not."""
    return [call["argv"] for call in relay.calls() if call["argv"][0] == "note"]


def rid(argv: list[str]) -> str:
    return argv[argv.index("--request-id") + 1]


def run(prometheus, relay: PassRelay) -> int:
    return inbox.main(["--prometheus", prometheus[0], "--relay", str(relay.wrapper)])


def test_a_warning_arrives_as_a_note_naming_the_credential_and_its_days(
    prometheus, relay
):
    prometheus[1][QUERIES["credential-expiring"]] = [
        result(6.2, credential="infinitary-login", home="admin", slot="4a1c096b")
    ]
    assert run(prometheus, relay) == 0
    (argv,) = sent(relay)
    assert argv[argv.index("--source") + 1] == "credential-expiry"
    assert rid(argv).startswith("exp-credential-expiring-")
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
    first, second = (rid(argv) for argv in sent(relay))
    assert first == second


def test_each_credential_gets_its_own_note_sent_once_per_pass(prometheus, relay):
    """Intent: each pass sends each request id to kit-relay once."""
    prometheus[1][QUERIES["credential-refresh-failing"]] = [
        result(1, credential="google-grant", home="kit"),
        result(1, credential="drive-uploader-grant", home="doc-door"),
    ]
    assert run(prometheus, relay) == 0
    ids = [rid(argv) for argv in sent(relay)]
    assert len(ids) == len(set(ids)) == 2


def test_the_relays_journal_lines_stay_out_of_the_hosts_journal(prometheus, relay):
    """Bug: every run of this file journaled its sends and a refusal on the host,
    where they read as a real pass sending one request id three times."""
    prometheus[1][QUERIES["credential-refresh-failing"]] = [
        result(1, credential="google-grant", home="kit")
    ]
    assert run(prometheus, relay) == 0
    (argv,) = sent(relay)
    assert f"rid={rid(argv)} source=credential-expiry" in relay.logged()


def test_nothing_is_sent_while_no_rule_holds(prometheus, relay):
    assert run(prometheus, relay) == 0
    assert sent(relay) == []


def test_a_closed_app_is_retried_next_pass_without_failing_the_unit(
    prometheus, relay, capsys
):
    prometheus[1][QUERIES["credential-refresh-failing"]] = [
        result(1, credential="google-grant", home="kit")
    ]
    relay.set_mode("closed")
    assert run(prometheus, relay) == 0
    assert "not sent (75)" in capsys.readouterr().err
    relay.set_mode("on")
    assert run(prometheus, relay) == 0
    assert len(relay.events()) == 1


def test_a_relay_without_the_expiry_sender_fails_the_unit(prometheus, relay):
    prometheus[1][QUERIES["credential-refresh-failing"]] = [
        result(1, credential="google-grant", home="kit")
    ]
    old = relay.script.read_text().replace(
        "  expiry) SENDER=credential-expiry", "  gone)"
    )
    relay.script.write_text(old)
    assert run(prometheus, relay) == 1
