"""The scout's first-sighting catch-up when the source asks to be tried later.

What this file pins: a new source whose first fetch is answered 503 is asked
again in the same run and caught up when the next answer is a feed, with no
alert; one that answers 429 or 5xx on every try is reported once, and each later
run that still fails rewrites the broken marker with its own reason and day; a
marker the earlier script wrote, with no days in it, keeps its file's day as the
day it was first reported. The bug behind them: a lens with one YouTube feed met a
503 at its only daily try on its first day and stayed empty for days, while its
marker kept that first answer, so the tries on the days after left no trace.
Split from test_scout_fetch.py, which the standard's 1000-line limit leaves no
room in; the stubs are that file's.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fakeserver import serve, stop
from test_scout_fetch import LENS, Env, atom

UNAVAILABLE = (503, "text/html", "<html><body>Service Unavailable</body></html>")
BAD_GATEWAY = (502, "text/html", "<html><body>Bad Gateway</body></html>")


@pytest.fixture
def server():
    """A local HTTP server answering each path with the next of its answers.

    `routes[path]` is a list of (status, type, body); each request takes the
    first, and the last one answers every request after it. `hits[path]` counts
    the requests.
    """
    routes: dict[str, list[tuple[int, str, str]]] = {}
    hits: dict[str, int] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            answers = routes[self.path]
            hits[self.path] = hits.get(self.path, 0) + 1
            status, ctype, body = answers.pop(0) if len(answers) > 1 else answers[0]
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    srv = serve(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
    yield routes, hits, f"http://127.0.0.1:{srv.server_address[1]}"
    stop(srv)


def lens_page(base: str) -> str:
    """The test lens with gh:a at the local server and a 30-item back catalogue."""
    return LENS.replace("https://x.test/a.atom", f"{base}/a.atom").replace(
        "args = gh:a", "items = 30\nargs = gh:a"
    )


def test_a_first_catch_up_answered_503_is_asked_again_and_caught_up_in_the_same_run(
    tmp_path, server
):
    routes, hits, base = server
    routes["/a.atom"] = [UNAVAILABLE, (200, "application/atom+xml", atom([1, 2]))]
    e = Env(tmp_path)
    e.lens("videos", lens_page(base))
    r = e.run()
    assert r.returncode == 0, r.stderr
    assert hits["/a.atom"] == 2
    assert "--catchup sections=gh:a,web:b " in e.calls()[0]
    assert e.notes() == []
    assert not (e.state / "broken/videos").exists()
    # caught up: the next run offers only what is new, not the back catalogue
    r = e.run(F2E_GROW="1", date="2026-11-17")
    assert r.returncode == 0, r.stderr
    assert e.candidates("2026-11-17") == [
        "videos\tgh:a https://x.test/31 'Title 31'",
        "videos\tweb:b https://x.test/2 'Title 2'",
    ]


def test_a_first_catch_up_failing_every_try_is_reported_once_and_each_later_try_kept(
    tmp_path, server
):
    routes, hits, base = server
    routes["/a.atom"] = [UNAVAILABLE]
    e = Env(tmp_path)
    e.lens("videos", lens_page(base))
    marker = e.state / "broken/videos"
    r = e.run()
    assert r.returncode == 0, r.stderr
    assert hits["/a.atom"] == 3  # the first try and one after each of the two waits
    [note] = e.notes()
    assert note == (
        "scout|note scout-broken-videos-2026-11-16|scout: lens 'videos' skipped,"
        " first-sighting catch-up failed for gh:a"
        " (HTTP Error 503: Service Unavailable, 3 tries)"
    )
    assert marker.read_text() == (
        "first-sighting catch-up failed for gh:a"
        " (HTTP Error 503: Service Unavailable, 3 tries)\n"
        "reported 2026-11-16, last tried 2026-11-16\n"
    )

    routes["/a.atom"] = [BAD_GATEWAY]
    r = e.run(date="2026-11-17")
    assert r.returncode == 0, r.stderr
    assert hits["/a.atom"] == 6  # tried again on the next run
    assert len(e.notes()) == 1  # not reported again
    assert marker.read_text() == (
        "first-sighting catch-up failed for gh:a (HTTP Error 502: Bad Gateway, 3 tries)\n"
        "reported 2026-11-16, last tried 2026-11-17\n"
    )


def test_a_marker_from_before_its_days_were_written_keeps_its_file_day_as_reported(
    tmp_path, server
):
    routes, _, base = server
    routes["/a.atom"] = [UNAVAILABLE]
    e = Env(tmp_path)
    e.lens("videos", lens_page(base))
    # the marker as the earlier script wrote it on 26 Dec: the reason line only
    marker = e.state / "broken/videos"
    marker.parent.mkdir(parents=True)
    marker.write_text(
        "first-sighting catch-up failed for gh:a (HTTP Error 503: Service Unavailable)\n"
    )
    written = datetime(2026, 12, 26, 5, 30, 18, tzinfo=timezone.utc).timestamp()
    os.utime(marker, (written, written))
    r = e.run(date="2026-12-28")
    assert r.returncode == 0, r.stderr
    assert e.notes() == []
    assert (
        marker.read_text().splitlines()[1]
        == "reported 2026-12-26, last tried 2026-12-28"
    )
