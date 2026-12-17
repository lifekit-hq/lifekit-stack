"""grant_refresh.py against a local stand-in for Google's token endpoint.

Intent: grants with no end date get a refresh test. The stand-in answers with
Google's documented bodies (RFC 6749 §5.1 and §5.2); the credential files have
the shapes google_workspace_mcp 2.1.0 and `rclone authorize` write.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "openclaw-auth/grant_refresh.py"
REFRESH = "1//stored-refresh-fake"
ISSUED = "ya29.issued-access-fake"


@pytest.fixture
def google():
    state = {"status": 200, "body": {}, "forms": []}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            state["forms"].append(parse_qs(raw.decode()))
            payload = json.dumps(state["body"]).encode()
            self.send_response(state["status"])
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{server.server_port}/token"
    yield state
    server.shutdown()
    server.server_close()


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "oauth_states.json").write_text("{}")
    (tmp_path / "someone@example.com.json").write_text(
        json.dumps(
            {
                "token": "ya29.old-access-fake",
                "refresh_token": REFRESH,
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_id": "file-client",
                "client_secret": "file-secret",
                "scopes": [],
                "expiry": "2026-12-17T10:00:00",
            }
        )
    )
    return tmp_path


@pytest.fixture
def rclone(tmp_path):
    token = json.dumps(
        {
            "access_token": "ya29.old-access-fake",
            "token_type": "Bearer",
            "refresh_token": REFRESH,
            "expiry": "2026-12-17T10:00:00Z",
        },
        separators=(",", ":"),
    )
    conf = tmp_path / "rclone.conf"
    conf.write_text(
        "[docdoor]\ntype = drive\nclient_id = env-client\n"
        f"client_secret = env-secret\nscope = drive.file\ntoken = {token}\n"
    )
    return conf


def probe(kind: str, url: str, path: Path, env: dict | None = None):
    # As production runs it: the source on stdin, the kind as the argument.
    return subprocess.run(
        [sys.executable, "-", kind, url, str(path)],
        input=SCRIPT.read_text(),
        env=env or {},
        capture_output=True,
        text=True,
        check=False,
    )


CLIENT = {
    "GOOGLE_OAUTH_CLIENT_ID": "env-client",
    "GOOGLE_OAUTH_CLIENT_SECRET": "env-secret",
    "USER_GOOGLE_EMAIL": "someone@example.com",
}


@pytest.mark.parametrize(
    ("status", "body", "word"),
    [
        (200, {"access_token": ISSUED, "expires_in": 3599}, "ok"),
        (400, {"error": "invalid_grant"}, "refused"),
        (401, {"error": "invalid_client"}, "refused"),
        (401, {"error": "deleted_client"}, "refused"),
        (400, {"error": "invalid_request"}, "unreachable"),
        (503, {"error": "backendError"}, "unreachable"),
        (200, {}, "unreachable"),
    ],
)
@pytest.mark.parametrize("kind", ["workspace", "rclone"])
def test_googles_answer_becomes_one_word_and_no_token(
    google, request, kind, status, body, word
):
    path = request.getfixturevalue(kind)
    google["status"], google["body"] = status, body
    proc = probe(kind, google["url"], path, CLIENT)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, f"{word}\n", "")
    assert google["forms"] == [
        {
            "grant_type": ["refresh_token"],
            "client_id": ["env-client"],
            "client_secret": ["env-secret"],
            "refresh_token": [REFRESH],
        }
    ]


def test_the_stored_grant_is_left_as_it_was(google, rclone):
    before = rclone.read_bytes()
    google["body"] = {"access_token": ISSUED}
    probe("rclone", google["url"], rclone)
    assert rclone.read_bytes() == before


def test_a_connector_with_no_oauth_client_is_unset_whatever_file_is_left(
    google, workspace
):
    proc = probe(
        "workspace",
        google["url"],
        workspace,
        {"GOOGLE_OAUTH_CLIENT_ID": "", "GOOGLE_OAUTH_CLIENT_SECRET": ""},
    )
    assert proc.stdout == "unset\n"
    assert google["forms"] == []


def test_a_connector_with_no_stored_token_is_unset(google, tmp_path):
    (tmp_path / "oauth_states.json").write_text("{}")
    assert probe("workspace", google["url"], tmp_path, CLIENT).stdout == "unset\n"


def test_no_rclone_config_is_unset(google, tmp_path):
    assert probe("rclone", google["url"], tmp_path / "absent.conf").stdout == "unset\n"


def test_no_network_is_unreachable(rclone):
    assert probe("rclone", "http://127.0.0.1:1/token", rclone).stdout == "unreachable\n"
