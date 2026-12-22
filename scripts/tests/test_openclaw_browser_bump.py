"""The browser image bump waits until a tag has been public for 7 days.

Intent (the 7-day wait the owner chose for the browser image, and the defect it
fixes): Dependabot proposed browserless/chromium tags with no wait, because its
cooldown dates Docker tags on Docker Hub only and "skips cooldown" for ghcr.io.
scripts/openclaw-browser-bump.py replaces it: it proposes the newest tag that
has been public for 7 days and never one it cannot date.

ghcr.io and GitHub are a local fake server replaying answers recorded from both
on 2026-12-22 (fixtures/openclaw-browser-bump.json, config blobs trimmed to
their architecture, os and build time, release records to the fields read).
Readings the tests rely on:
  v2.66.0  released 2026-12-09T19:46:51Z, built 19:50:31Z (amd64), 19:51:26Z (arm64)
  v2.66.1  released 2026-12-18T11:21:00Z
  v2.67.0  released 2026-12-22T03:37:29Z, built 03:41:04Z (arm64), 03:41:07.88Z (amd64)
  v2.51.0  built 2026-06-03T19:31:04Z (arm64), with no GitHub release; releases
           start at v2.51.1, 2026-06-08T13:41:48Z
"""

from __future__ import annotations

import http.server
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from fakeserver import serve, stop

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/openclaw-browser-bump.py"
COMPOSE = REPO / "compose/openclaw/docker-compose.yml"
RECORDED = json.loads(
    (Path(__file__).parent / "fixtures/openclaw-browser-bump.json").read_text()
)
TOKEN = json.loads(
    RECORDED["/token?scope=repository:browserless/chromium:pull&service=ghcr.io"][
        "body"
    ]
)["token"]

PIN = re.compile(r"chromium:v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}")

# Index digests as `docker buildx imagetools inspect` prints them for each tag.
DIGEST = {
    "v2.50.1": "sha256:9136b2a9d72fa03969788d78a94b984226b91f8e68c90f9b2f89e5e2caff539f",
    "v2.65.2": "sha256:d422775be0a246a91d0b1474dbcd80c9f296ce38b6a884033ff34499c51a9d43",
    "v2.66.0": "sha256:8682b53d1709109055daa0a9f55e3d9253210c902749d696469ed90fcf357429",
    "v2.66.1": "sha256:1355e223cb9c211630a6dd3df22e5c4b1a91472c49e56426a30ed4d609c31c60",
    "v2.67.0": "sha256:33a1c40c9da0801c2ef9a8c360c20289081c245e1e23ed585f2d14205e87c7d9",
}


@pytest.fixture(scope="module")
def fake():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            answer = RECORDED.get(self.path)
            # ghcr.io refuses a registry read without the token it handed out.
            if (
                self.path.startswith("/v2/")
                and self.headers.get("Authorization") != f"Bearer {TOKEN}"
            ):
                answer, status = {"body": '{"errors":[{"code":"UNAUTHORIZED"}]}'}, 401
            elif answer is None:
                answer, status = {"body": '{"message":"Not Found"}'}, 404
            else:
                status = 200
            body = answer["body"].encode()
            self.send_response(status)
            for name, value in answer.get("headers", {}).items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = serve(http.server.HTTPServer(("127.0.0.1", 0), Handler))
    yield f"http://127.0.0.1:{server.server_port}"
    stop(server)


def pinned_at(tmp_path: Path, tag: str) -> Path:
    """The real compose file with the browser image pinned at `tag`."""
    text, pins = PIN.subn(f"chromium:{tag}@{DIGEST[tag]}", COMPOSE.read_text())
    assert pins == 1
    compose = tmp_path / "docker-compose.yml"
    compose.write_text(text)
    return compose


def bump(fake: str, compose: Path, now: str, *extra: str):
    env = {k: v for k, v in os.environ.items() if k != "GITHUB_TOKEN"}
    env |= {"BROWSER_BUMP_REGISTRY": fake, "BROWSER_BUMP_GITHUB_API": fake}
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--compose", str(compose), "--now", now, *extra],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def proposal(result) -> dict[str, str]:
    assert result.returncode == 0, result.stderr
    return dict(line.split("=", 1) for line in result.stdout.splitlines())


def test_the_newest_tag_public_for_seven_days_is_proposed_and_newer_ones_wait(
    tmp_path, fake
):
    result = bump(fake, pinned_at(tmp_path, "v2.65.2"), "2026-12-22T18:00:00Z")

    assert proposal(result) == {
        "from": "v2.65.2",
        "tag": "v2.66.0",
        "digest": DIGEST["v2.66.0"],
        "public-since": "2026-12-09T19:51:26Z",
        "release-url": "https://github.com/browserless/browserless/releases/tag/v2.66.0",
    }
    assert "v2.67.0: held until 2026-12-29T03:37:29Z" in result.stderr
    assert "v2.66.1: held until 2026-12-25T11:21:00Z" in result.stderr


@pytest.mark.parametrize(
    ("now", "proposed"),
    [
        # 7 days after the release and after the arm64 build, before the amd64 build.
        ("2026-12-29T03:41:06Z", False),
        ("2026-12-29T03:41:08Z", True),
    ],
)
def test_the_wait_runs_from_the_later_of_the_release_and_the_newest_build(
    tmp_path, fake, now, proposed
):
    result = bump(fake, pinned_at(tmp_path, "v2.66.1"), now)

    if proposed:
        assert proposal(result)["tag"] == "v2.67.0"
        assert proposal(result)["digest"] == DIGEST["v2.67.0"]
    else:
        assert proposal(result) == {}
        assert "v2.67.0: held until 2026-12-29T03:41:08Z" in result.stderr


def test_a_tag_with_no_publication_date_is_never_proposed(tmp_path, fake):
    # v2.51.0 was built over 7 days before this moment but has no release, so
    # nothing says when it went public: where Dependabot proposes at once. Every
    # tag above it was released less than 7 days before, or later.
    result = bump(fake, pinned_at(tmp_path, "v2.50.1"), "2026-06-11T00:00:00Z")

    assert proposal(result) == {}
    assert "v2.51.0: held, no published release" in result.stderr


def test_write_moves_only_the_image_pin(tmp_path, fake):
    compose = pinned_at(tmp_path, "v2.65.2")
    before = compose.read_text()

    result = bump(fake, compose, "2026-12-22T18:00:00Z", "--write")

    assert result.returncode == 0, result.stderr
    assert compose.read_text() == before.replace(
        f"chromium:v2.65.2@{DIGEST['v2.65.2']}", f"chromium:v2.66.0@{DIGEST['v2.66.0']}"
    )
