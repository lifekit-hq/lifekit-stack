"""errors_report (compose/errors-report/): what the stack's Python services send to the
error tracker. Source: plan LIS-295 part stack-report - names, places and the release
leave; memory-mcp's note bodies and learn-mcp's content never do.

The SDK runs for real against a local server that answers as the tracker's ingest does,
so these read the bytes that would leave the box.
"""

from __future__ import annotations

import gzip
import http.server
import json
import logging
import sys
import threading
from pathlib import Path

import pytest
import sentry_sdk

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import errors_report  # noqa: E402

# A note body of the kind memory-mcp relays and a learning row learn-mcp records.
NOTE_BODY = "Remember: my GP appointment is on 3 March at the clinic"
RELEASE = "6808758448a4e4342ae267bf86c25cc354e4fb0a"


class Ingest(http.server.BaseHTTPRequestHandler):
    received: list[bytes] = []

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        if self.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        type(self).received.append(raw)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        return


@pytest.fixture
def tracker():
    Ingest.received = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Ingest)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://key@127.0.0.1:{server.server_port}/7"
    server.shutdown()
    sentry_sdk.get_client().close()


def events() -> list[dict]:
    """Every event item of every envelope the tracker received."""
    out = []
    for raw in Ingest.received:
        lines = raw.split(b"\n")
        for header, body in zip(lines[1::2], lines[2::2]):
            if json.loads(header).get("type") == "event":
                out.append(json.loads(body))
    return out


def test_without_a_dsn_nothing_starts(monkeypatch):
    monkeypatch.delenv("ERRORS_DSN", raising=False)
    assert errors_report.init("learn-mcp") is False


def test_an_exception_arrives_with_its_release_and_no_value(tracker, monkeypatch):
    monkeypatch.setenv("ERRORS_RELEASE", RELEASE)
    assert errors_report.init("memory-mcp", dsn=tracker) is True
    log = logging.getLogger("memory-mcp")
    try:
        note_local = NOTE_BODY  # noqa: F841 - a local the SDK must not send
        raise ValueError(f"cannot send {NOTE_BODY}")
    except ValueError:
        log.exception("send_note failed for %s", NOTE_BODY)
    sentry_sdk.flush(5)

    (event,) = events()
    assert event["release"] == RELEASE
    assert event["server_name"] == "memory-mcp"
    assert event["exception"]["values"][0]["type"] == "ValueError"
    assert event["logentry"]["message"] == "send_note failed for %s"
    sent = b"".join(Ingest.received).decode("latin-1")
    for fragment in ("GP appointment", "the clinic", "note_local"):
        assert fragment not in sent


def test_the_selftest_is_one_issue_however_often_it_runs(tracker):
    errors_report.init("learn-mcp", dsn=tracker)
    errors_report.selftest("learn-mcp")
    errors_report.selftest("learn-mcp")
    first, second = events()
    assert (
        first["fingerprint"]
        == second["fingerprint"]
        == ["errors-selftest", "learn-mcp"]
    )
    assert first["exception"]["values"][0]["type"] == "SelfTestError"


def test_scrub_drops_request_user_and_other_contexts():
    event = {
        "request": {"data": NOTE_BODY, "headers": {"authorization": "Bearer x"}},
        "user": {"ip_address": "203.0.113.7"},
        "breadcrumbs": {"values": [{"message": NOTE_BODY}]},
        "extra": {"note": NOTE_BODY},
        "contexts": {"runtime": {"name": "CPython"}, "trace": {"x": 1}},
        "exception": {
            "values": [
                {
                    "type": "KeyError",
                    "value": NOTE_BODY,
                    "stacktrace": {
                        "frames": [
                            {"function": "f", "lineno": 3, "vars": {"body": NOTE_BODY}}
                        ]
                    },
                }
            ]
        },
    }
    out = errors_report.scrub(event)
    assert NOTE_BODY not in json.dumps(out)
    assert out["contexts"] == {"runtime": {"name": "CPython"}}
    assert out["exception"]["values"][0]["stacktrace"]["frames"] == [
        {"function": "f", "lineno": 3}
    ]
