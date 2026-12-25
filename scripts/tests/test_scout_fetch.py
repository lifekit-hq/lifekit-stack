"""The scout fetch glue (scripts/scout): lens pages -> feed2exec -> candidates.

What this file pins: a feed seen for the first time (a new lens, or a source
added to one) is caught up silently, so its back catalogue never reaches the
judge, while a new source answering an error page, an HTML page or nothing is
reported and caught up on a later run instead; after that a run with new items sends exactly one note carrying the
count and the candidates path, and a second run sends none; each feed's items
are written newest first even when the feed lists them oldest first, and a big
feed gets only its fair share of the per-lens cap beside small ones; a feed
reached while empty is not caught up again when it first publishes; a lens page
that cannot be fed to feed2exec safely is skipped and reported once (not every day);
`scout: off` and non-lens pages are ignored; `--catchup` records items as seen
and sends nothing; the last 14 days of candidates are copied to the directory
Kit reads; a normal run sends no note, and the only notes are the alerts for a
broken lens, a feed with no new item for 14 days (once per quiet
streak, from the day it was added) and a failed copy, sent through kit-relay as sender `scout` and
retried when the relay did not confirm; the installer puts down the unit and
timer without enabling the timer, and drops the retired firstmate settings and
judge units. A run whose new candidates hold a launch (OpenAI Product or
Release, or an "Introducing" / "Meet" title) sends one envelope to notify-relay,
each launch once, none for launches already fetched before the first such run,
retried after a relay failure that never fails the run and is reported once.
feed2exec, kit-relay and docker (the notify-relay transport) are stubs;
the lens pages' feeds are local files or a local HTTP server; one test runs the
real feed2exec (with scout_echo) over a local feed file.
"""

from __future__ import annotations

import configparser
import fcntl
import json
import os
import re
import shutil
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fakeserver import serve, stop

REPO = Path(__file__).resolve().parents[2]
DIR = REPO / "scripts/scout"
FETCH = DIR / "scout-fetch.sh"
INSTALLER = DIR / "install-scout.sh"
TIMER = DIR / "lifekit-scout.timer"

# Plays feed2exec over the lens config: each section is a feed of `items` items
# (default 1) plus `grows` (default 1) more per F2E_GROW step; item i is dated
# 1000*i and listed newest first, or oldest first with `order = asc`. The seen
# database is a real feedcache table, as feed2exec keeps it. With the echo plugin
# an item prints as the echo line; with scout_echo as feed TAB date TAB line.
# It never reads the url. FAILME exits 1; PARTIAL exits 1 and KILLME kills the
# caller after a fetch.
FAKE_FEED2EXEC = r"""#!/usr/bin/env python3
import configparser, os, signal, sqlite3, sys
args = sys.argv[1:]
cfg = args[args.index("--config") + 1]
db = args[args.index("--database") + 1]
catchup = "--catchup" in args
p = configparser.RawConfigParser()
p.read(cfg)
with open(os.environ["STATE_DIR"] + "/f2e-calls", "a") as f:
    f.write(" ".join(args) + " sections=" + ",".join(p.sections())
            + " output=" + p.defaults().get("output", "") + "\n")
text = open(cfg).read()
if "FAILME" in text:
    print("KeyError: 'published'", file=sys.stderr)
    sys.exit(1)
con = sqlite3.connect(db)
con.execute("CREATE TABLE IF NOT EXISTS feedcache (name text, guid text, PRIMARY KEY (name, guid))")
grow = int(os.environ.get("F2E_GROW", "0"))
for name in p.sections():
    n = p.getint(name, "items", fallback=1) + grow * p.getint(name, "grows", fallback=1)
    ids = list(range(1, n + 1))
    if p.get(name, "order", fallback="desc") != "asc":
        ids.reverse()
    for i in ids:
        guid = f"{name}-{i}"
        if con.execute("SELECT 1 FROM feedcache WHERE name=? AND guid=?", (name, guid)).fetchone():
            continue
        if not catchup:
            line = p.get(name, "args").replace("{item.link}", f"https://x.test/{i}")
            line = line.replace("{item.title}", f"'Title {i}'")
            if p.get(name, "output") == "scout_echo":
                line = f"{name}\t{1000 * i}\t{line}"
            print(line, flush=True)
        con.execute("INSERT INTO feedcache VALUES (?, ?)", (name, guid))
        con.commit()
if not catchup and "PARTIAL" in text:
    print("KeyError: 'published'", file=sys.stderr)
    sys.exit(1)
if not catchup and "KILLME" in text:
    os.kill(os.getppid(), signal.SIGKILL)
"""

# kit-relay: records <sender argument>|<SSH_ORIGINAL_COMMAND>|<body> into the
# file named by its marker line; exits 75 (the Inbox did not confirm) while the
# file `fail` beside it exists. The real relay runs under `env -i`, so the stub
# gets its paths baked in, not through the environment.
FAKE_RELAY = """#!/usr/bin/env bash
[[ ! -e "__DIR__/fail" ]] || exit 75
echo "$1|$SSH_ORIGINAL_COMMAND|$(cat)" >> "__DIR__/notes"
"""

# docker, as scripts/ledger-persona/drift-alert.py's transport calls it: `ps -q`
# names the notify-relay container, `exec -i <id> node -e <js>` takes the
# envelope on stdin. It records each envelope as one JSON line, and refuses
# (exit 1) while the file `docker-fail` beside it exists.
FAKE_DOCKER = """#!/usr/bin/env bash
case "$1" in
  ps) echo cid123 ;;
  exec)
    [[ ! -e "__DIR__/docker-fail" ]] || { echo "502 telegram refused"; exit 1; }
    python3 -c 'import json,sys; print(json.dumps(json.load(sys.stdin)))' >> "__DIR__/envelopes"
    echo '200 {"ok":true}' ;;
esac
"""

LENS = """---
name: scout-lens-test
status: active
scout: on
---

# Scout lens: test

## Question
Anything useful?

## Sources
```ini
[DEFAULT]
output = feed2exec.plugins.echo

[gh:a]
url = https://x.test/a.atom
args = gh:a {item.link} {item.title}

[web:b]
url = https://x.test/b.atom
args = web:b {item.link} {item.title}
```
"""


class Env:
    def __init__(self, tmp: Path):
        self.lenses = tmp / "lenses"
        self.state = tmp / "state"
        self.stub = tmp / "stub"
        self.feeds = tmp / "feeds"
        self.share = tmp / "share"
        for d in (self.lenses, self.stub, self.state, self.feeds, self.share):
            d.mkdir()
        self.stub_state = tmp / "stubstate"
        self.stub_state.mkdir()
        for name, body in (
            ("feed2exec", FAKE_FEED2EXEC),
            ("kit-relay", FAKE_RELAY),
            ("docker", FAKE_DOCKER),
        ):
            p = self.stub / name
            p.write_text(body.replace("__DIR__", str(self.stub_state)))
            p.chmod(0o755)

    def lens(self, name: str, text: str = LENS) -> None:
        """A lens page; each `url = https://x.test/<f>` becomes a local empty feed."""

        def local(m: re.Match) -> str:
            feed = self.feeds / m.group(1)
            if not feed.exists():
                feed.write_text(atom([]))
            return f"url = {feed.as_uri()}"

        text = re.sub(r"^url = https://x\.test/(\S+)$", local, text, flags=re.MULTILINE)
        (self.lenses / f"{name}.md").write_text(text)

    def run(self, *args: str, date: str = "2026-11-16", **extra: str):
        env = {
            **os.environ,
            "SCOUT_LENS_DIR": str(self.lenses),
            "SCOUT_STATE_DIR": str(self.state),
            "SCOUT_SHARE_DIR": str(self.share),
            "FEED2EXEC": str(self.stub / "feed2exec"),
            "SCOUT_RELAY": str(self.stub / "kit-relay"),
            "STATE_DIR": str(self.stub_state),
            "SCOUT_DATE": date,
            "DOCKER": str(self.stub / "docker"),
            **extra,
        }
        docker_fail = self.stub_state / "docker-fail"
        if env.pop("RELAY_FAIL", None):
            docker_fail.touch()
        else:
            docker_fail.unlink(missing_ok=True)
        fail = self.stub_state / "fail"
        if env.pop("NOTE_FAIL", None):
            fail.touch()
        else:
            fail.unlink(missing_ok=True)
        r = subprocess.run(
            ["bash", str(FETCH), *args], env=env, capture_output=True, text=True
        )
        # A run killed mid-way (KILLME) returns here while its feed2exec is
        # still exiting, holding the run's lock through the fd it inherited;
        # the next run would find it held and quietly skip. Wait for the lock,
        # as systemd waits for the unit's whole cgroup, so no run overlaps one
        # before it.
        lock = self.state / "lock"
        if lock.exists():
            with lock.open() as fh:
                fcntl.flock(fh, fcntl.LOCK_EX)
        return r

    def notes(self) -> list[str]:
        f = self.stub_state / "notes"
        return f.read_text().splitlines() if f.exists() else []

    def envelopes(self) -> list[dict]:
        f = self.stub_state / "envelopes"
        return (
            [json.loads(line) for line in f.read_text().splitlines()]
            if f.exists()
            else []
        )

    def candidates(self, date: str = "2026-11-16") -> list[str]:
        f = self.state / f"candidates/{date}.txt"
        return f.read_text().splitlines() if f.exists() else []

    def calls(self) -> list[str]:
        f = self.stub_state / "f2e-calls"
        return f.read_text().splitlines() if f.exists() else []


def tags(lines: list[str]) -> list[str]:
    """The source tag of each candidate line."""
    return [ln.split("\t", 1)[1].split(" ", 1)[0] for ln in lines]


def test_a_new_lens_is_caught_up_silently_then_new_items_are_kept_and_no_note_goes_out(
    tmp_path,
):
    e = Env(tmp_path)
    e.lens("harness")
    r = e.run()  # first sighting: the back catalogue is recorded, not offered
    assert r.returncode == 0, r.stderr
    assert e.notes() == [] and e.candidates() == []
    assert "--catchup sections=gh:a,web:b" in e.calls()[0]
    r = e.run(F2E_GROW="1")
    assert r.returncode == 0, r.stderr
    lines = e.candidates()
    assert lines == [
        "harness\tgh:a https://x.test/2 'Title 2'",
        "harness\tweb:b https://x.test/2 'Title 2'",
    ]
    # the normal fetch runs through scout_echo, not the bare echo plugin
    assert "output=scout_echo" in e.calls()[-1]
    assert (
        e.notes() == []
    )  # new items are never announced: Kit and the rule read the file

    r = e.run(F2E_GROW="1")
    assert r.returncode == 0, r.stderr
    assert e.notes() == []
    assert e.candidates() == lines


def shared(e: Env) -> list[str]:
    return sorted(p.name for p in e.share.iterdir())


def test_the_last_14_days_of_candidates_are_shared_and_older_copies_dropped(
    tmp_path,
):
    e = Env(tmp_path)
    e.lens("harness")
    e.run()
    cand = e.state / "candidates"
    for name in ("2026-11-02", "2026-11-03", "2026-11-10"):
        (cand / f"{name}.txt").write_text(f"{name}\n")
        (cand / f"{name}.sent").write_text("")
    (cand / "2026-11-10.overflow").write_text("cut\n")
    (e.share / "2026-10-30.txt").write_text("stale\n")
    r = e.run(F2E_GROW="1")
    assert r.returncode == 0, r.stderr
    # 11-03 is the 14th day counted from 11-16; only dated candidates are copied
    assert shared(e) == ["2026-11-03.txt", "2026-11-10.txt", "2026-11-16.txt"]
    today = (cand / "2026-11-16.txt").read_text()
    assert (e.share / "2026-11-16.txt").read_text() == today
    assert (e.share / "2026-11-16.txt").stat().st_mode & 0o777 == 0o644
    # a later same-day run appends, and the copy follows
    r = e.run(F2E_GROW="2")
    assert r.returncode == 0, r.stderr
    grown = (cand / "2026-11-16.txt").read_text()
    assert grown != today
    assert (e.share / "2026-11-16.txt").read_text() == grown


def test_a_copy_that_fails_turns_the_run_red_and_is_reported_once(tmp_path):
    e = Env(tmp_path)
    e.lens("harness")
    e.run()
    e.share.chmod(0o500)
    try:
        r = e.run(F2E_GROW="1")
        assert r.returncode == 1 and "cannot copy" in r.stderr
        [note] = e.notes()
        assert note.startswith("scout|note scout-copy-failed-2026-11-16|")
        assert str(e.share) in note
        r = e.run(date="2026-11-17")  # still failing: red again, not reported again
        assert r.returncode == 1
        assert len(e.notes()) == 1
    finally:
        e.share.chmod(0o700)
    r = e.run(date="2026-11-18")
    assert r.returncode == 0, r.stderr
    assert not (e.state / "copy-failed").exists()
    e.share.chmod(0o500)
    try:
        # a new failure after a good copy is a new transition
        e.run(F2E_GROW="2", date="2026-11-19")
    finally:
        e.share.chmod(0o700)
    assert len(e.notes()) == 2


def test_a_copy_alert_the_inbox_did_not_confirm_is_sent_again_next_run(tmp_path):
    e = Env(tmp_path)
    e.lens("harness")
    e.run()
    e.share.chmod(0o500)
    try:
        r = e.run(F2E_GROW="1", NOTE_FAIL="1")
        assert r.returncode == 1 and e.notes() == []
        e.run(date="2026-11-17")
    finally:
        e.share.chmod(0o700)
    assert [n.split("|")[1] for n in e.notes()] == ["note scout-copy-failed-2026-11-17"]


def test_without_the_shared_directory_the_fetch_still_runs(tmp_path):
    e = Env(tmp_path)
    e.lens("harness")
    e.run()
    e.share.rmdir()
    r = e.run(F2E_GROW="1")
    assert r.returncode == 0, r.stderr
    assert "not copied for Kit" in r.stderr
    assert e.notes() == [] and not e.share.exists()


def test_a_source_added_to_a_lens_is_caught_up_and_the_others_still_offered(
    tmp_path,
):
    e = Env(tmp_path)
    e.lens("harness")
    e.run()
    backlog = "[web:c]\nurl = https://x.test/c.atom\nargs = web:c {item.link} {item.title}\nitems = 40\n```\n"
    e.lens("harness", LENS.replace("```\n", backlog))
    r = e.run(F2E_GROW="1")
    assert r.returncode == 0, r.stderr
    # only web:c's 41 items were caught up; then every feed was fetched as
    # usual, and the seeded web:c had nothing new
    assert "--catchup sections=web:c " in e.calls()[-2]
    assert "fetch sections=gh:a,web:b,web:c " in e.calls()[-1]
    assert e.candidates() == [
        "harness\tgh:a https://x.test/2 'Title 2'",
        "harness\tweb:b https://x.test/2 'Title 2'",
    ]
    r = e.run(F2E_GROW="2", date="2026-11-17")
    assert r.returncode == 0, r.stderr
    assert tags(e.candidates("2026-11-17")) == ["gh:a", "web:b", "web:c"]
    assert "web:c https://x.test/42 'Title 42'" in e.candidates("2026-11-17")[2]


def test_a_feed_listing_oldest_first_is_written_newest_first(tmp_path):
    e = Env(tmp_path)
    e.lens("harness", LENS.replace("args = gh:a", "order = asc\nargs = gh:a"))
    e.run()
    e.run(F2E_GROW="3")
    assert e.candidates() == [
        "harness\tgh:a https://x.test/4 'Title 4'",
        "harness\tgh:a https://x.test/3 'Title 3'",
        "harness\tgh:a https://x.test/2 'Title 2'",
        "harness\tweb:b https://x.test/4 'Title 4'",
        "harness\tweb:b https://x.test/3 'Title 3'",
        "harness\tweb:b https://x.test/2 'Title 2'",
    ]
    assert "gh:a" in e.calls()[-1]  # the stub really listed gh:a oldest first


def test_a_large_backlog_feed_cannot_crowd_out_small_feeds(tmp_path):
    e = Env(tmp_path)
    big = LENS.replace(
        "args = gh:a {item.link} {item.title}",
        "args = gh:a {item.link} {item.title}\ngrows = 100",
    ).replace(
        "args = web:b {item.link} {item.title}",
        "args = web:b {item.link} {item.title}\ngrows = 5\n\n"
        "[web:claude]\nurl = https://x.test/c.atom\n"
        "args = web:claude {item.link} {item.title}\ngrows = 3",
    )
    e.lens("harness", big)
    e.run()
    r = e.run(F2E_GROW="1")
    assert r.returncode == 0, r.stderr
    lines = e.candidates()
    # 60 in all: both small feeds whole, the big one gets the rest, newest first
    assert len(lines) == 60
    assert tags(lines) == ["gh:a"] * 52 + ["web:b"] * 5 + ["web:claude"] * 3
    assert lines[0] == "harness\tgh:a https://x.test/101 'Title 101'"
    assert lines[51] == "harness\tgh:a https://x.test/50 'Title 50'"
    assert lines[52] == "harness\tweb:b https://x.test/6 'Title 6'"
    # what did not fit is kept beside the file, not dropped and not announced
    over = (e.state / "candidates/2026-11-16.overflow").read_text().splitlines()
    assert len(over) == 48 and over[0] == "harness\tgh:a https://x.test/49 'Title 49'"
    # a later same-day run only has what is left of the lens's cap
    e.run(F2E_GROW="2")
    assert len(e.candidates()) == 60
    assert (
        len((e.state / "candidates/2026-11-16.overflow").read_text().splitlines())
        == 48 + 108
    )


@pytest.fixture
def server():
    """A local HTTP server answering each path from `routes`: (status, type, body)."""
    routes: dict[str, tuple[int, str, str]] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            status, ctype, body = routes[self.path]
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    srv = serve(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
    yield routes, f"http://127.0.0.1:{srv.server_address[1]}"
    stop(srv)


def test_a_feed_served_empty_offers_its_first_item(tmp_path, server):
    routes, base = server
    routes["/a.atom"] = (200, "application/atom+xml", atom([]))
    e = Env(tmp_path)
    empty = LENS.replace("https://x.test/a.atom", f"{base}/a.atom").replace(
        "args = gh:a", "items = 0\ngrows = 0\nargs = gh:a"
    )
    e.lens("harness", empty)
    r = e.run()  # gh:a answers a valid feed that has published nothing yet
    assert r.returncode == 0, r.stderr
    assert "--catchup sections=gh:a,web:b" in e.calls()[0]
    assert e.notes() == []
    e.run(date="2026-11-17")
    # not a first sighting any more: fetched as usual, not caught up again
    assert "fetch sections=gh:a,web:b " in e.calls()[-1]
    e.lens("harness", empty.replace("items = 0\ngrows = 0\n", ""))  # first item
    r = e.run(date="2026-11-18")
    assert r.returncode == 0, r.stderr
    assert e.candidates("2026-11-18") == ["harness\tgh:a https://x.test/1 'Title 1'"]
    assert sum("--catchup" in c for c in e.calls()) == 1


NOT_A_FEED = {
    "404": (404, "text/html", "<html><body>Not Found</body></html>"),
    "429": (429, "text/plain", "rate limited"),
    "503": (503, "text/html", "<html><body>Service Unavailable</body></html>"),
    "html": (200, "text/html", "<!doctype html><html><body>a page</body></html>"),
}


@pytest.mark.parametrize("answer", [*NOT_A_FEED, "no server"])
def test_a_new_source_that_answers_no_feed_is_reported_and_caught_up_later(
    tmp_path, server, answer
):
    routes, base = server
    if answer == "no server":
        closed = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        bad = f"http://127.0.0.1:{closed.server_address[1]}/a.atom"
        closed.server_close()  # nothing listens there any more
    else:
        routes["/bad.atom"] = NOT_A_FEED[answer]
        bad = f"{base}/bad.atom"
    routes["/a.atom"] = (200, "application/atom+xml", atom([1, 2]))
    e = Env(tmp_path)
    page = LENS.replace("args = gh:a", "items = 30\nargs = gh:a")
    e.lens("harness", page.replace("https://x.test/a.atom", bad))
    r = e.run()
    assert r.returncode == 0, r.stderr
    # gh:a is neither caught up nor fetched; web:b goes on as usual
    assert "--catchup sections=web:b " in e.calls()[0]
    assert "fetch sections=web:b " in e.calls()[-1]
    broken = [n for n in e.notes() if "scout-broken-harness" in n]
    assert len(broken) == 1 and "catch-up failed for gh:a" in broken[0], e.notes()
    assert broken[0].startswith(
        "scout|note scout-broken-harness-2026-11-16|scout: lens 'harness' skipped"
    )

    # the source answers a feed now: caught up, its backlog never offered
    e.lens("harness", page.replace("https://x.test/a.atom", f"{base}/a.atom"))
    r = e.run(F2E_GROW="1", date="2026-11-17")
    assert r.returncode == 0, r.stderr
    assert "--catchup sections=gh:a " in e.calls()[-2]
    assert e.candidates("2026-11-17") == ["harness\tweb:b https://x.test/2 'Title 2'"]
    assert not (e.state / "broken/harness").exists()


def test_a_quiet_first_day_writes_nothing(tmp_path):
    e = Env(tmp_path)
    e.lens("harness")
    e.run()
    e.run(F2E_GROW="1")
    e.run(F2E_GROW="1", date="2026-11-17")
    assert not (e.state / "candidates/2026-11-17.txt").exists()
    assert e.notes() == []


def test_broken_lens_is_skipped_and_reported_once(tmp_path):
    e = Env(tmp_path)
    e.lens("harness")
    e.run()
    e.lens("bad", LENS.replace("{item.link}", "{item.published}", 1))
    e.lens("nosources", "---\nscout: on\n---\n\n# no sources here\n")
    e.lens("exec", LENS.replace("feed2exec.plugins.echo", "feed2exec.plugins.exec"))
    e.lens("crash", LENS.replace("args = web:b", "fake = FAILME\nargs = web:b"))
    r = e.run(F2E_GROW="1")
    assert r.returncode == 0, r.stderr
    notes = e.notes()
    broken = [n for n in notes if "scout-broken-" in n]
    assert len(broken) == 4, notes
    assert any("lens 'bad' skipped" in n and "{item.published}" in n for n in broken)
    assert any("lens 'nosources'" in n for n in broken)
    assert any("lens 'exec'" in n for n in broken)
    assert any("lens 'crash'" in n and "catch-up failed" in n for n in broken)
    # the healthy lens still ran; its items are no alert
    assert len(notes) == 4 and len(e.candidates()) == 2

    e.run(date="2026-11-17")
    assert len([n for n in e.notes() if "scout-broken-" in n]) == 4  # not again

    # fixed, then broken again: that is a new transition and is reported
    e.lens("bad")
    e.run(date="2026-11-18")
    e.lens("bad", LENS.replace("{item.link}", "{item.published}", 1))
    e.run(date="2026-11-19")
    assert len([n for n in e.notes() if "lens 'bad'" in n]) == 2


def test_items_are_kept_even_when_the_args_carry_no_source_tag(tmp_path):
    e = Env(tmp_path)
    e.lens(
        "plain",
        LENS.replace("args = gh:a ", "args = gh ").replace(
            "args = web:b ", "args = web "
        ),
    )
    e.run()
    r = e.run(F2E_GROW="1")
    assert r.returncode == 0, r.stderr
    assert e.candidates() == [
        "plain\tgh https://x.test/2 'Title 2'",
        "plain\tweb https://x.test/2 'Title 2'",
    ]
    assert e.notes() == []


def test_items_printed_before_a_feed2exec_failure_are_kept(tmp_path):
    e = Env(tmp_path)
    e.lens("partial", LENS.replace("args = web:b", "fake = PARTIAL\nargs = web:b"))
    e.run()
    r = e.run(F2E_GROW="1")
    assert r.returncode == 0, r.stderr
    lines = e.candidates()
    assert len(lines) == 2 and all(line.startswith("partial\t") for line in lines)
    [note] = e.notes()
    assert "lens 'partial' skipped, feed2exec failed" in note


def test_items_of_earlier_lenses_survive_a_killed_run(tmp_path):
    e = Env(tmp_path)
    e.lens("a-first")
    e.lens("z-last", LENS.replace("args = web:b", "fake = KILLME\nargs = web:b"))
    e.run()  # the catch-up of both lenses (z-last's fetch already kills it)
    r = e.run(F2E_GROW="1")
    assert r.returncode != 0  # the run was killed mid-way
    assert [line.split("\t")[0] for line in e.candidates()] == ["a-first", "a-first"]
    # what the killed run had already recorded is still there after the next one
    e.lens("z-last")
    r = e.run(F2E_GROW="1")
    assert r.returncode == 0, r.stderr
    assert [line.split("\t")[0] for line in e.candidates()] == ["a-first", "a-first"]
    assert e.notes() == []


def test_off_and_non_lens_pages_are_ignored(tmp_path):
    e = Env(tmp_path)
    e.lens("off", LENS.replace("scout: on", "scout: off"))
    e.lens("inventory", "---\nname: x\nstatus: active\n---\n\n# inventory\n")
    e.lens("plain", "# no frontmatter at all\n")
    r = e.run()
    assert r.returncode == 0, r.stderr
    assert e.notes() == []
    assert e.calls() == []


def test_unterminated_frontmatter_is_reported(tmp_path):
    e = Env(tmp_path)
    e.lens("half", "---\nscout: on\n\n# never closed\n")
    e.run()
    assert any("lens 'half' skipped, frontmatter is not closed" in n for n in e.notes())


def test_catchup_records_items_and_sends_nothing(tmp_path):
    e = Env(tmp_path)
    e.lens("harness")
    e.lens("bad", LENS.replace("{item.link}", "{item.published}", 1))
    r = e.run("--catchup", F2E_GROW="1")
    assert r.returncode == 0, r.stderr
    assert e.notes() == []
    assert not list((e.state / "candidates").glob("*"))
    assert "--catchup" in e.calls()[0]
    # what was recorded is not new on the next normal run
    e.run(F2E_GROW="1")
    assert not list((e.state / "candidates").glob("*.txt"))


def test_a_broken_lens_alert_the_inbox_did_not_confirm_is_sent_again_next_run(tmp_path):
    e = Env(tmp_path)
    e.lens("bad", LENS.replace("{item.link}", "{item.published}", 1))
    r = e.run(NOTE_FAIL="1")
    assert r.returncode == 0, r.stderr
    assert e.notes() == [] and not (e.state / "broken/bad").exists()
    e.run(date="2026-11-17")
    [note] = e.notes()
    assert note.split("|")[1] == "note scout-broken-bad-2026-11-17"
    e.run(date="2026-11-18")
    assert len(e.notes()) == 1


def quiet_notes(e: Env) -> list[str]:
    return [n for n in e.notes() if "|note scout-quiet-" in n]


def test_a_feed_with_no_new_item_for_14_days_is_reported_once_and_clears_when_it_yields(
    tmp_path,
):
    # LIS-404: reddit:harness and hn:agents went quiet and nobody heard.
    # gh:a keeps growing; web:b never does.
    e = Env(tmp_path)
    e.lens("harness", LENS.replace("args = web:b", "grows = 0\nargs = web:b"))
    e.run()  # first sighting, 16 Nov: both feeds are added that day
    e.run(F2E_GROW="1", date="2026-11-29")  # gh:a yields on day 13
    assert quiet_notes(e) == []  # web:b is 13 days in: too early

    e.run(F2E_GROW="2", date="2026-11-30")  # day 14: web:b is quiet, gh:a yielded
    [note] = quiet_notes(e)
    assert note.split("|")[:2] == ["scout", "note scout-quiet-harness-web:b-2026-11-30"]
    assert note.split("|", 2)[2] == (
        "scout: feed 'web:b' of lens 'harness' has given no new item for 14 days"
        " (last new item: none since 2026-11-16)"
    )
    e.run(F2E_GROW="2", date="2026-12-01")
    assert len(quiet_notes(e)) == 1  # once per quiet streak

    # web:b yields again: the marker clears; a second streak is reported anew
    e.lens("harness", LENS.replace("args = web:b", "grows = 1\nargs = web:b"))
    e.run(F2E_GROW="2", date="2026-12-02")
    e.lens("harness", LENS.replace("args = web:b", "grows = 0\nargs = web:b"))
    e.run(F2E_GROW="2", date="2026-12-16")
    [first, second] = [n for n in quiet_notes(e) if "web:b" in n]
    assert "web:b-2026-11-30" in first and "web:b-2026-12-16" in second
    assert "(last new item: 2026-12-02)" in second


def test_a_feed_added_less_than_14_days_ago_is_not_reported(tmp_path):
    e = Env(tmp_path)
    e.lens("harness")
    e.run()
    e.run(F2E_GROW="1", date="2026-11-17")
    # a third feed joins on 1 Dec, 15 days after the others
    page = (e.lenses / "harness.md").read_text().rstrip().removesuffix("```")
    web_c = "\n[web:c]\nurl = https://x.test/c.atom\ngrows = 0\nargs = web:c {item.link} {item.title}\n"
    e.lens("harness", page + web_c + "```\n")
    e.run(date="2026-12-01")
    e.run(date="2026-12-02")
    quiet = quiet_notes(e)
    assert [n.split("|")[1] for n in quiet] == [
        "note scout-quiet-harness-gh:a-2026-12-01",
        "note scout-quiet-harness-web:b-2026-12-01",
    ]  # web:c, added 1 Dec, is 14 days off


def test_a_quiet_alert_the_inbox_did_not_confirm_is_sent_again_next_run(tmp_path):
    e = Env(tmp_path)
    e.lens("harness")
    e.run()
    e.run(date="2026-11-30", NOTE_FAIL="1")
    assert e.notes() == []
    e.run(date="2026-12-01")
    assert len(quiet_notes(e)) == 2
    e.run(date="2026-12-02")
    assert len(quiet_notes(e)) == 2


def test_a_lens_that_ran_before_the_feed_state_dates_its_feeds_from_the_candidates(
    tmp_path,
):
    e = Env(tmp_path)
    e.lens("harness")
    e.run()
    e.run(F2E_GROW="1", date="2026-11-20")  # both feeds yield on 20 Nov
    shutil.rmtree(e.state / "feeds")  # the state a deploy of this change finds: none
    e.run(date="2026-12-03")
    assert quiet_notes(e) == []  # 13 days since 20 Nov
    e.run(date="2026-12-04")
    assert len(quiet_notes(e)) == 2
    assert "(last new item: 2026-11-20)" in quiet_notes(e)[0]


def test_a_legacy_lens_with_no_candidates_lines_is_dated_today_not_from_other_lenses(
    tmp_path,
):
    # Live case behind this: the web lens had a database and no candidates
    # lines, while another lens's files went back to 16 Nov.
    e = Env(tmp_path)
    e.lens("harness")
    e.run()
    e.run(F2E_GROW="1", date="2026-11-17")
    e.lens("web")
    e.run(date="2026-11-18")  # web is caught up: database, no candidates lines
    shutil.rmtree(e.state / "feeds")
    e.run(date="2026-12-01")
    assert [n for n in quiet_notes(e) if "scout-quiet-web-" in n] == []
    e.run(date="2026-12-15")
    assert len([n for n in quiet_notes(e) if "scout-quiet-web-" in n]) == 2


ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>t</title><id>urn:t</id>
<updated>2026-11-26T00:00:00Z</updated>{entries}</feed>
"""


def atom(days: list[int]) -> str:
    entry = (
        "<entry><title>Post {d}</title><id>urn:p{d}</id>"
        '<link href="https://x.test/p{d}"/>'
        "<updated>2026-11-{d:02d}T00:00:00Z</updated></entry>"
    )
    return ATOM.format(entries="".join(entry.format(d=d) for d in days))


@pytest.mark.skipif(shutil.which("feed2exec") is None, reason="needs feed2exec")
def test_with_the_real_feed2exec_a_new_source_is_seeded_and_items_come_newest_first(
    tmp_path,
):
    e = Env(tmp_path)
    feed = tmp_path / "feed.atom"
    feed.write_text(atom([1, 2, 3]))  # an old-items-first feed
    empty = tmp_path / "empty.atom"
    empty.write_text(atom([]))  # reachable, nothing published yet
    e.lens(
        "harness",
        LENS.replace("https://x.test/a.atom", feed.as_uri()).replace(
            "https://x.test/b.atom", empty.as_uri()
        ),
    )
    real = {"FEED2EXEC": shutil.which("feed2exec"), "HOME": str(tmp_path)}
    r = e.run(**real)
    assert r.returncode == 0, r.stderr
    assert e.candidates() == [] and e.notes() == []
    feed.write_text(atom([1, 2, 3, 4, 5]))
    empty.write_text(atom([6]))
    r = e.run(**real)
    assert r.returncode == 0, r.stderr
    assert e.candidates() == [
        "harness\tgh:a https://x.test/p5 'Post 5'",
        "harness\tgh:a https://x.test/p4 'Post 4'",
        "harness\tweb:b https://x.test/p6 'Post 6'",
    ]


def test_needs_feed2exec_and_no_firstmate_inbox(tmp_path):
    e = Env(tmp_path)
    r = e.run(FM_INBOX_BIN="", FM_INBOX_HOME="")
    assert r.returncode == 0, r.stderr
    r = e.run(FEED2EXEC="/nonexistent/feed2exec")
    assert r.returncode == 2 and "not found" in r.stderr


def test_unknown_argument_is_a_usage_error(tmp_path):
    assert Env(tmp_path).run("--bogus").returncode == 2


@pytest.mark.skipif(
    shutil.which("systemd-analyze") is None, reason="needs systemd-analyze"
)
def test_timer_fires_daily_at_0530_london_time():
    timer = configparser.ConfigParser(strict=False, interpolation=None)
    timer.optionxform = str
    timer.read(TIMER)
    spec = timer["Timer"]["OnCalendar"]
    assert timer["Timer"]["Persistent"] == "true"

    def elapses(base: str) -> list[str]:
        out = subprocess.run(
            [
                "systemd-analyze",
                "calendar",
                "--iterations=3",
                f"--base-time={base}",
                spec,
            ],
            capture_output=True,
            text=True,
            check=True,
            # TZ=UTC pins the output shape: with a non-UTC host zone systemd adds an
            # "(in UTC)" line, with a UTC host it does not.
            env={**os.environ, "TZ": "UTC"},
        ).stdout
        return re.findall(r"(?:Next elapse|Iteration #\d+): \w+ (\S+ \S+) UTC", out)

    # 05:30 in London is 05:30 UTC in winter and 04:30 UTC under BST, every day
    assert elapses("2026-11-16 00:00:00 UTC") == [
        "2026-11-16 05:30:00",
        "2026-11-17 05:30:00",
        "2026-11-18 05:30:00",
    ]
    assert elapses("2026-07-01 00:00:00 UTC") == [
        "2026-07-01 04:30:00",
        "2026-07-02 04:30:00",
        "2026-07-03 04:30:00",
    ]


def test_installer_installs_feed2exec_and_units_but_does_not_enable(tmp_path):
    root = tmp_path / "root"
    calls = tmp_path / "calls"
    for name in ("apt-get", "systemctl"):
        p = tmp_path / name
        p.write_text(f'#!/usr/bin/env bash\necho "{name} $*" >> "{calls}"\n')
        p.chmod(0o755)
    r = subprocess.run(
        ["bash", str(INSTALLER)],
        env={
            **os.environ,
            "INSTALL_ROOT": str(root),
            "APT_GET": str(tmp_path / "apt-get"),
            "SYSTEMCTL": str(tmp_path / "systemctl"),
            "SCOUT_USER": "scoutuser",
        },
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr
    log = calls.read_text()
    assert "apt-get install -y feed2exec" in log
    assert "systemctl daemon-reload" in log
    assert "enable" not in log and "start" not in log
    unit = (root / "etc/systemd/system/lifekit-scout.service").read_text()
    assert "User=scoutuser" in unit and "__" not in unit
    assert (root / "etc/systemd/system/lifekit-scout.timer").is_file()
    if shutil.which("systemd-analyze"):
        v = subprocess.run(
            [
                "systemd-analyze",
                "verify",
                str(root / "etc/systemd/system/lifekit-scout.service"),
                str(root / "etc/systemd/system/lifekit-scout.timer"),
            ],
            capture_output=True,
            text=True,
        )
        # verify also lints the host's own units; only our units are ours to fix
        ours = [
            ln for ln in (v.stdout + v.stderr).splitlines() if "lifekit-scout" in ln
        ]
        assert v.returncode == 0 and ours == [], v.stdout + v.stderr
    assert "FM_INBOX" not in unit and "firstmate" not in unit


def install(tmp_path, *, lens_dir=None):
    root = tmp_path / "root"
    for name in ("apt-get", "systemctl"):
        p = tmp_path / name
        p.write_text("#!/usr/bin/env bash\n")
        p.chmod(0o755)
    env = {
        **os.environ,
        "INSTALL_ROOT": str(root),
        "APT_GET": str(tmp_path / "apt-get"),
        "SYSTEMCTL": str(tmp_path / "systemctl"),
    }
    if lens_dir:
        env["SCOUT_LENS_DIR"] = lens_dir
    r = subprocess.run(
        ["bash", str(INSTALLER)], env=env, capture_output=True, text=True
    )
    assert r.returncode == 0, r.stderr
    return root


def test_installer_drops_the_retired_firstmate_settings_and_judge_units(tmp_path):
    root = tmp_path / "root"
    (root / "etc/lifekit").mkdir(parents=True)
    (root / "etc/systemd/system").mkdir(parents=True)
    # what the host holds before this change
    (root / "etc/lifekit/scout.env").write_text(
        "FM_INBOX_BIN=/home/denys/fm-vps/bin/fm-inbox.sh\n"
        "FM_INBOX_HOME=/home/denys/fm-vps\n"
        "SCOUT_LENS_DIR=/srv/memory/system/scout\n"
        "SCOUT_JUDGE_HOME=/home/denys/fm-vps\n"
    )
    for name in ("lifekit-scout-judge.service", "lifekit-scout-judge.timer"):
        (root / "etc/systemd/system" / name).write_text("[Unit]\n")
    install(tmp_path)
    assert (root / "etc/lifekit/scout.env").read_text() == (
        "SCOUT_LENS_DIR=/srv/memory/system/scout\n"
    )
    assert sorted(p.name for p in (root / "etc/systemd/system").iterdir()) == [
        "lifekit-scout.service",
        "lifekit-scout.timer",
    ]


def test_installer_writes_the_lens_dir_only(tmp_path):
    root = install(tmp_path, lens_dir="/srv/memory/system/scout")
    assert (root / "etc/lifekit/scout.env").read_text() == (
        "SCOUT_LENS_DIR=/srv/memory/system/scout\n"
    )


def test_installer_needs_root_outside_a_test_root():
    r = subprocess.run(
        ["bash", str(INSTALLER)],
        env={k: v for k, v in os.environ.items() if k != "INSTALL_ROOT"},
        capture_output=True,
        text=True,
    )
    if os.geteuid() != 0:
        assert r.returncode == 1 and "root" in r.stderr


# LIS-404 same-day-launches: a launch (OpenAI news in category Product or
# Release, or a web:openai-news / web:claude-articles title starting
# "Introducing" or "Meet") reaches the owner's Telegram the morning it is
# fetched, once, without a model turn.
LAUNCH_LENS = """---
name: scout-lens-launch
status: active
scout: on
---

## Sources
```ini
[DEFAULT]
output = feed2exec.plugins.echo

[web:openai-news]
url = https://x.test/openai.atom
args = web:openai-news https://openai.com/index/meet-skydive 'Meet Skydive' 'summary=Skydive is a fast on-device agent runtime for OpenAI models.' category=Product

[web:claude-articles]
url = https://x.test/claude.atom
args = web:claude-articles https://claude.com/resources/articles/auto-model-router 'Introducing a model router for Claude Enterprise' 'summary=Route each request to the right Claude model automatically.'

[web:customer]
url = https://x.test/customer.atom
args = web:openai-news https://openai.com/business/customer-stories/mixi-codex 'How teams across MIXI build software with Codex' category=Customer
```
"""


def launch_env(tmp_path) -> Env:
    e = Env(tmp_path)
    e.lens("launch", LAUNCH_LENS)
    e.run()  # first sighting: the back catalogue is caught up, not announced
    return e


def test_a_run_with_launches_sends_one_info_message_and_each_launch_only_once(tmp_path):
    e = launch_env(tmp_path)
    assert e.envelopes() == []

    r = e.run(F2E_GROW="1", date="2026-11-17")
    assert r.returncode == 0
    [env] = e.envelopes()
    assert env["level"] == "info" and env["source"] == "scout"
    assert env["headline"] == (
        "2 new launches: Meet Skydive; Introducing a model router for Claude Enterprise"
    )
    assert env["body"].splitlines() == [
        "• Meet Skydive: Skydive is a fast on-device agent runtime for OpenAI models.",
        "• Introducing a model router for Claude Enterprise: Route each request to the right Claude model automatically.",
    ]
    assert [x["url"] for x in env["links"]] == [
        "https://openai.com/index/meet-skydive",
        "https://claude.com/resources/articles/auto-model-router",
    ]
    assert quiet_notes(e) == [] and not [
        n for n in e.notes() if "launch" in n
    ]  # the Inbox hears nothing

    e.run(F2E_GROW="1", date="2026-11-17")  # same candidates, nothing new
    e.run(F2E_GROW="2", date="2026-11-18")  # the same two links again, another day
    assert len(e.envelopes()) == 1


def test_a_run_without_a_launch_sends_nothing(tmp_path):
    e = Env(tmp_path)
    e.lens(
        "launch",
        LAUNCH_LENS.replace("[web:openai-news]", "[web:customer-a]")
        .replace("'Meet Skydive'", "'Skydive pricing'")
        .replace("category=Product", "category=Research")
        .replace(
            "'Introducing a model router for Claude Enterprise'",
            "'A model router for Claude'",
        ),
    )
    e.run()
    e.run(F2E_GROW="1", date="2026-11-17")
    assert e.candidates("2026-11-17")  # items were fetched
    assert e.envelopes() == []


def test_an_openai_item_in_category_product_is_a_launch_whatever_its_title(tmp_path):
    e = Env(tmp_path)
    e.lens(
        "launch",
        LAUNCH_LENS.replace("'Meet Skydive'", "'GPT-Live-1.2 is rolling out'")
        .replace(
            "https://claude.com/resources/articles/auto-model-router",
            "https://claude.com/x",
        )
        .replace(
            "'Introducing a model router for Claude Enterprise'", "'Router notes'"
        ),
    )
    e.run()
    e.run(F2E_GROW="1", date="2026-11-17")
    [env] = e.envelopes()
    assert env["headline"] == "new launch: GPT-Live-1.2 is rolling out"


def test_a_launch_fetched_before_the_first_message_run_is_not_announced(tmp_path):
    e = Env(tmp_path)
    e.lens(
        "empty", LENS.replace("scout: on", "scout: off")
    )  # a lens dir with nothing to fetch
    old = e.state / "candidates/2026-12-15.txt"
    old.parent.mkdir(parents=True)
    old.write_text(
        "harness\tweb:openai-news https://openai.com/index/meet-skydive 'Meet Skydive'\n"
    )
    e.run(date="2026-12-16")
    assert (
        e.envelopes() == []
    )  # the back catalogue before the deploy is recorded as sent

    (e.state / "candidates/2026-12-17.txt").write_text(
        "harness\tweb:openai-news https://openai.com/index/meet-skydive 'Meet Skydive'\n"
        "harness\tweb:openai-news https://openai.com/index/meet-next 'Meet Next' 'summary=A new thing.'\n"
    )
    e.run(date="2026-12-17")
    [env] = e.envelopes()
    assert env["headline"] == "new launch: Meet Next"


def test_a_relay_failure_never_fails_the_fetch_and_the_launch_is_sent_next_run(
    tmp_path,
):
    e = launch_env(tmp_path)
    r = e.run(F2E_GROW="1", date="2026-11-17", RELAY_FAIL="1")
    assert r.returncode == 0
    assert e.envelopes() == []
    assert "launch message not sent" in r.stderr
    assert [n for n in e.notes() if "scout-launch-failed-2026-11-17" in n]
    e.run(F2E_GROW="1", date="2026-11-17", RELAY_FAIL="1")
    assert (
        len([n for n in e.notes() if "scout-launch-failed" in n]) == 1
    )  # once per streak

    e.run(
        date="2026-11-18"
    )  # the relay is back; no new item, the launches are still unsent
    [env] = e.envelopes()
    assert env["headline"].startswith("2 new launches: Meet Skydive")
    e.run(date="2026-11-19")
    assert len(e.envelopes()) == 1


def test_a_long_summary_is_cut_to_150_characters_and_at_most_3_links_are_sent(tmp_path):
    e = Env(tmp_path)
    old = e.state / "candidates/2026-12-15.txt"
    old.parent.mkdir(parents=True)
    old.write_text("x\tweb:openai-news https://openai.com/index/seed 'Meet Seed'\n")
    e.run(date="2026-12-16")
    long = "word " * 60
    (e.state / "candidates/2026-12-17.txt").write_text(
        "".join(
            f"h\tweb:claude-articles https://claude.com/a/{n} 'Introducing {n}' 'summary={long}'\n"
            for n in range(4)
        )
    )
    e.run(date="2026-12-17")
    [env] = e.envelopes()
    bullets = env["body"].splitlines()
    assert len(bullets) == 4 and all(len(b) <= 152 for b in bullets)  # "• " plus 150
    assert bullets[0].endswith("…")
    assert len(env["links"]) == 3
    assert env["headline"].startswith("4 new launches: Introducing 0; Introducing 1")


def test_a_link_text_is_cut_by_its_escaped_length(tmp_path):
    # notify-relay counts the 100-character limit of a link's text after HTML escaping.
    e = Env(tmp_path)
    old = e.state / "candidates/2026-12-15.txt"
    old.parent.mkdir(parents=True)
    old.write_text("x\tweb:openai-news https://openai.com/index/seed 'Meet Seed'\n")
    e.run(date="2026-12-16")
    title = "Introducing " + "R&D " * 24
    (e.state / "candidates/2026-12-17.txt").write_text(
        f"h\tweb:claude-articles https://claude.com/a/1 '{title}'\n"
    )
    e.run(date="2026-12-17")
    [env] = e.envelopes()
    text = env["links"][0]["text"]
    assert len(text.replace("&", "&amp;")) <= 100 and text.endswith("…")
