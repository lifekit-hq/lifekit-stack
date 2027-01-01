"""The learnclaw morning learning message (#609) and the LearnHarness sync behind it.

The row is declared in scripts/cron/manifest.yaml (its message is
scripts/cron/messages/learnclaw-morning.md) and checked by scripts/cron/reconcile.py.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml
from test_pin_host_key import scan_of_fresh_key

REPO = Path(__file__).resolve().parents[2]
MODEL = "anthropic/claude-sonnet-5-5"
MIRROR = "/home/node/.openclaw/agents/learnclaw/workspace/learnharness-mirror"


def declared_message():
    """The message the manifest declares for the row."""
    return (REPO / "scripts/cron/messages/learnclaw-morning.md").read_text()


# --- #611: the read tool reaches the workspace, so the mirror is copied there ---

SYNC = REPO / "scripts/learnharness-sync"


def render_sync(mirror, host="pc"):
    r = subprocess.run(
        ["bash", str(SYNC / "install-learnharness-sync.sh"), "--print"],
        env={
            **os.environ,
            "LH_SYNC_HOST": host,
            "LH_SYNC_USER": "u",
            "LH_MIRROR_DIR": str(mirror),
        },
        capture_output=True,
        text=True,
        check=True,
    )
    return r.stdout


def test_the_unit_refreshes_a_workspace_copy_the_read_tool_can_reach(tmp_path):
    unit = render_sync("/srv/x/agents/learnclaw/workspace/learnharness-mirror")
    assert "@MIRROR@" not in unit
    # Tolerates a host without the workspace; the sandbox may write only there.
    assert "ExecStartPost=-/usr/bin/rsync" in unit
    assert (
        "ReadWritePaths=/var/lib/lifekit/learnharness -/srv/x/agents/learnclaw/workspace/learnharness-mirror"
        in unit
    )
    default = subprocess.run(
        ["bash", str(SYNC / "install-learnharness-sync.sh"), "--print"],
        env={**os.environ, "LH_SYNC_HOST": "pc", "LH_SYNC_USER": "u"},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert (
        "/srv/openclaw/config/agents/learnclaw/workspace/learnharness-mirror" in default
    )


def test_the_copy_step_mirrors_the_record_and_removes_what_the_pc_dropped(tmp_path):
    data = tmp_path / "data"
    (data / "chats").mkdir(parents=True)
    (data / "chats/a.json").write_text("{}")
    mirror = tmp_path / "ws/learnharness-mirror"
    mirror.mkdir(parents=True)
    (mirror / "stale.json").write_text("{}")
    unit = render_sync(mirror)
    post = next(
        ln for ln in unit.splitlines() if ln.startswith("ExecStartPost=-/usr/bin/rsync")
    )
    body = unit[unit.index(post) :].split("\n", 2)
    cmd = (post + " " + body[1]).removeprefix("ExecStartPost=-").replace("\\", " ")
    cmd = cmd.replace("/var/lib/lifekit/learnharness/data/", f"{data}/")
    subprocess.run(cmd, shell=True, check=True)
    assert (mirror / "chats/a.json").read_text() == "{}"
    assert not (mirror / "stale.json").exists()
    assert oct((mirror / "chats/a.json").stat().st_mode & 0o777) == "0o640"


def test_learnclaws_row_declares_the_copy_dir_the_sync_writes():
    """scripts/agents/reconcile.py makes it (test_agents_reconcile.py); the row
    must name the same dir, 0750, under the workspace the morning job reads."""
    rows = yaml.safe_load((REPO / "scripts/agents/manifest.yaml").read_text())["agents"]
    row = next(r for r in rows if r["name"] == "learnclaw")
    assert row["dirs"] == {"learnharness-mirror": "0750"}
    assert MIRROR == row["workspace"] + "/learnharness-mirror"


# --- #691: .synced-at tells a stale copy (PC off) from a fresh one ---

SYNCED = MIRROR + "/.synced-at"
RESULT = MIRROR + "/.last-result"


# Bug fixed: line 3 read only .synced-at, so a stale copy always said "PC off
# since", also while the PC was on and refused the sync key. A stale copy now
# takes its form from the word the sync's last run left in .last-result.
@pytest.mark.parametrize(
    "state, rule",
    [
        (
            "fresh",
            "When that time is at most 30 minutes old, write: "
            "mirror newest session <YYYY-MM-DD>, synced <YYYY-MM-DD>.",
        ),
        (
            "pc-off",
            "pc-off means the PC did not answer, so write: "
            "mirror newest session <YYYY-MM-DD>, PC off since <YYYY-MM-DD>.",
        ),
        (
            "key-refused",
            "key-refused means the PC answered and refused the sync key, so write: "
            "mirror newest session <YYYY-MM-DD>, PC refused the sync key, "
            "last synced <YYYY-MM-DD>.",
        ),
        (
            "failed",
            "failed means the PC answered and the pull failed another way, so write: "
            "mirror newest session <YYYY-MM-DD>, sync failing, last synced <YYYY-MM-DD>.",
        ),
        (
            "no result",
            "When that file does not exist, its run is older than 30 minutes or it "
            "holds another word, write: "
            "mirror newest session <YYYY-MM-DD>, not synced since <YYYY-MM-DD>.",
        ),
        (
            "never",
            f"Only when {SYNCED} does not exist, write: "
            "mirror newest session <YYYY-MM-DD>, never synced.",
        ),
    ],
)
def test_line_3_has_one_form_per_sync_state(tmp_path, state, rule):
    msg = declared_message()
    (line3,) = [ln for ln in msg.splitlines() if ln.startswith("Line 3:")]
    assert "in exactly one of six forms" in line3
    assert rule in line3


def test_a_stale_copy_takes_its_cause_only_from_a_recent_run(tmp_path):
    # A word from a run older than the timer's 10 minutes, three times over, is
    # not the unit's last result: the unit itself has stopped running.
    msg = declared_message()
    (line3,) = [ln for ln in msg.splitlines() if ln.startswith("Line 3:")]
    assert (
        f"When it is older than 30 minutes, the copy is stale, not unreadable, and "
        f"{RESULT} says why: it holds the UTC time of the sync's last run and one "
        "word for what that run found (for example 2026-12-07T07:20:04Z pc-off). "
        "When that run is at most 30 minutes old, its word picks the form."
    ) in line3


def test_a_stale_copy_is_never_reported_unreadable(tmp_path):
    msg = declared_message()
    (line3,) = [ln for ln in msg.splitlines() if ln.startswith("Line 3:")]
    assert (
        "mirror unreadable in place of mirror newest session <YYYY-MM-DD> only when "
        "index.json cannot be read or names no session, never because the copy is old"
    ) in line3
    # The turn may read the stamp and the result: both are named among the files it reads.
    assert (
        "its .synced-at and .last-result files named in line 3" in msg.splitlines()[0]
    )


def pull_command(unit, data, rsync, keyscan, source=None):
    """ExecStart of the rendered unit as systemd would run it: continuation
    lines joined, %% and $$ unescaped, then the real paths swapped for the
    test's own; a local source replaces the PC (rsync then ignores -e)."""
    lines = unit.splitlines()
    i = next(n for n, ln in enumerate(lines) if ln.startswith("ExecStart="))
    text = lines[i]
    while text.endswith("\\"):
        i += 1
        text = text[:-1] + " " + lines[i]
    text = text.removeprefix("ExecStart=").replace("%%", "%").replace("$$", "$")
    text = text.replace("/var/lib/lifekit/learnharness/data/", f"{data}/")
    text = text.replace("/usr/bin/rsync", str(rsync))
    text = text.replace("/usr/bin/ssh-keyscan", str(keyscan))
    if source is not None:
        text = text.replace("u@pc:./", f"{source}/")
    return shlex.split(text)


def systemd_verdict(unit, code):
    """How systemd judges an ExecStart exit code: 0, or a code the unit's
    SuccessExitStatus lists, is a success; anything else fails the unit."""
    ok = {0}
    for ln in unit.splitlines():
        if ln.startswith("SuccessExitStatus="):
            ok |= {int(c) for c in ln.split("=", 1)[1].split() if c.isdigit()}
    return "success" if code in ok else "failed"


def fake_rsync(tmp_path, code, says=""):
    """rsync printing `says` on stderr and exiting `code`, leaving a mark that it ran."""
    said = tmp_path / f"rsync-{code}-says"
    said.write_text(says)
    rsync = tmp_path / f"rsync-{code}"
    rsync.write_text(
        f"#!/bin/sh\ntouch '{tmp_path}/rsync-ran'\ncat '{said}' >&2\nexit {code}\n"
    )
    rsync.chmod(0o755)
    return rsync


# What rsync printed for each failed pull: the refused key from the production
# host's journal; the other two from ssh against a wrongly pinned host key and
# rsync over a file it may not open, run on the same host. Host, account and
# paths are renamed and the host-key banner is shortened.
REFUSED_KEY = (
    "u@pc: Permission denied (publickey,password).\n"
    "rsync: connection unexpectedly closed (0 bytes received so far) [Receiver]\n"
    "rsync error: unexplained error (code 255) at io.c(285) [Receiver=3.5.0]\n"
)
CHANGED_HOST_KEY = (
    "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
    "@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n"
    "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
    "Host key for pc has changed and you have requested strict checking.\n"
    "Host key verification failed.\n"
    "rsync: connection unexpectedly closed (0 bytes received so far) [Receiver]\n"
    "rsync error: unexplained error (code 255) at io.c(285) [Receiver=3.5.0]\n"
)
UNREADABLE_FILE = (
    'rsync: [sender] send_files failed to open "chats/b.json": Permission denied (13)\n'
    "rsync error: some files/attrs were not transferred (see previous errors) "
    "(code 23) at main.c(1394) [sender=3.5.0]\n"
)


def last_result(path):
    """The word of a .last-result, after checking its time is this run's."""
    at, word = path.read_text().split()
    at = dt.datetime.strptime(at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.UTC)
    assert abs(dt.datetime.now(dt.UTC) - at) < dt.timedelta(minutes=5)
    return word


def answering_keyscan(tmp_path):
    """ssh-keyscan as it answers for a PC whose sshd is up."""
    answer = tmp_path / "keyscan-answer"
    answer.write_text(scan_of_fresh_key(tmp_path, "pc", "pc_host_key"))
    keyscan = tmp_path / "ssh-keyscan"
    keyscan.write_text(f"#!/bin/sh\ncat '{answer}'\n")
    keyscan.chmod(0o755)
    return keyscan


def test_a_pull_that_succeeds_stamps_the_data_before_the_mirror_copy(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    unit = render_sync(tmp_path / "ws/learnharness-mirror")
    r = subprocess.run(
        pull_command(unit, data, fake_rsync(tmp_path, 0), answering_keyscan(tmp_path)),
        check=False,
    )
    assert r.returncode == 0
    stamp = (data / ".synced-at").read_text().strip()
    at = dt.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.UTC)
    assert abs(dt.datetime.now(dt.UTC) - at) < dt.timedelta(minutes=5)
    assert not (data / ".synced-at.new").exists()


@pytest.mark.parametrize("code", [255, 12, 23])
def test_a_failed_pull_from_a_pc_that_answers_fails_the_unit(tmp_path, code):
    # Bug fixed: the PC answered and refused the sync key ("Permission denied
    # (publickey,password)" in the journal), and rsync exited 255 or 12 for it,
    # whichever it noticed first. 255 counted as the PC being off, so a refused
    # key mostly passed as success while the copy went stale. Every failed pull
    # from a PC that answers now fails the unit (23 is a partial transfer), and
    # none touches .synced-at, so its age says how old the copy is.
    data = tmp_path / "data"
    data.mkdir()
    (data / ".synced-at").write_text("2026-12-01T07:10:03Z\n")
    unit = render_sync(tmp_path / "ws/learnharness-mirror")
    r = subprocess.run(
        pull_command(
            unit, data, fake_rsync(tmp_path, code), answering_keyscan(tmp_path)
        ),
        check=False,
    )
    assert systemd_verdict(unit, r.returncode) == "failed"
    assert (data / ".synced-at").read_text() == "2026-12-01T07:10:03Z\n"


def test_a_pc_that_does_not_answer_keeps_the_copy_and_the_unit_succeeds(tmp_path):
    # Bug fixed: with the PC off, ssh timed out and rsync exited 12 instead of
    # 255 about one run in twenty, which failed the unit for a PC that was only
    # off. The PC off is now ssh-keyscan finding no host, decided before rsync
    # runs. The real ssh-keyscan finds no host at a .invalid name (RFC 6761), as
    # it finds none for a PC that is off; the rsync stand-in exits 12, as rsync did.
    data = tmp_path / "data"
    data.mkdir()
    (data / ".synced-at").write_text("2026-12-01T07:10:03Z\n")
    unit = render_sync(tmp_path / "ws/learnharness-mirror", host="pc.invalid")
    r = subprocess.run(
        pull_command(unit, data, fake_rsync(tmp_path, 12), "/usr/bin/ssh-keyscan"),
        check=False,
        capture_output=True,
        text=True,
    )
    assert systemd_verdict(unit, r.returncode) == "success", r.stderr
    assert not (tmp_path / "rsync-ran").exists()
    assert (data / ".synced-at").read_text() == "2026-12-01T07:10:03Z\n"
    assert "pc.invalid did not answer ssh" in r.stdout


# Bug fixed: the morning line read only .synced-at, so a PC that answered and
# refused the sync key read as the PC off. Every run now leaves one word for
# what it found in .last-result, the unit's last result in a file the turn reads.
@pytest.mark.parametrize(
    "host, code, says, word",
    [
        ("pc", 0, "", "pulled"),
        ("pc.invalid", 12, "", "pc-off"),
        ("pc", 255, REFUSED_KEY, "key-refused"),
        ("pc", 12, REFUSED_KEY, "key-refused"),
        ("pc", 255, CHANGED_HOST_KEY, "failed"),
        ("pc", 23, UNREADABLE_FILE, "failed"),
    ],
)
def test_each_run_records_what_it_found(tmp_path, host, code, says, word):
    data = tmp_path / "data"
    data.mkdir()
    (data / ".last-result").write_text("2026-12-01T07:10:03Z pulled\n")
    unit = render_sync(tmp_path / "ws/learnharness-mirror", host=host)
    keyscan = "/usr/bin/ssh-keyscan" if host.endswith(".invalid") else None
    r = subprocess.run(
        pull_command(
            unit,
            data,
            fake_rsync(tmp_path, code, says),
            keyscan or answering_keyscan(tmp_path),
        ),
        check=False,
        capture_output=True,
        text=True,
    )
    assert last_result(data / ".last-result") == word
    assert not (data / ".last-result.new").exists()
    # rsync's own lines still reach the journal, which says which key or file.
    assert says in r.stderr


def test_a_failed_run_carries_only_its_result_into_the_mirror(tmp_path):
    # A failed pull skips ExecStartPost, which copies the record into the
    # workspace; ExecStopPost runs after every run, so the morning turn reads
    # this run's result and the copy keeps the record as it was.
    data = tmp_path / "data"
    (data / "chats").mkdir(parents=True)
    (data / "chats/a.json").write_text("{}")
    mirror = tmp_path / "ws/learnharness-mirror"
    mirror.mkdir(parents=True)
    (mirror / ".last-result").write_text("2026-12-01T07:10:03Z pc-off\n")
    unit = render_sync(mirror)
    r = subprocess.run(
        pull_command(
            unit,
            data,
            fake_rsync(tmp_path, 255, REFUSED_KEY),
            answering_keyscan(tmp_path),
        ),
        check=False,
        capture_output=True,
        text=True,
    )
    assert systemd_verdict(unit, r.returncode) == "failed"
    for command in run_post_steps(unit, "ExecStopPost"):
        command = [
            c.replace("/var/lib/lifekit/learnharness/data", str(data)) for c in command
        ]
        subprocess.run(command, check=True)
    assert last_result(mirror / ".last-result") == "key-refused"
    assert oct((mirror / ".last-result").stat().st_mode & 0o777) == "0o640"
    assert not (mirror / "chats").exists()


def seed_pull(tmp_path):
    src = tmp_path / "pc"
    (src / "chats").mkdir(parents=True)
    (src / "chats/a.json").write_text("{}")
    (src / "settings.json").write_text("{}")
    data = tmp_path / "data"
    (data / "chats").mkdir(parents=True)
    (data / "chats/gone.json").write_text("{}")
    (data / ".synced-at").write_text("2026-12-01T07:10:03Z\n")
    return src, data


def test_a_real_pull_refreshes_the_record_and_restamps_it(tmp_path):
    src, data = seed_pull(tmp_path)
    (data / "index.json").write_text("kept\n")
    unit = render_sync(tmp_path / "ws/learnharness-mirror")
    cmd = pull_command(
        unit, data, "/usr/bin/rsync", answering_keyscan(tmp_path), source=src
    )
    r = subprocess.run(cmd, check=False, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert (data / "chats/a.json").exists()
    assert not (data / "chats/gone.json").exists()
    assert not (data / "settings.json").exists()
    assert (data / "index.json").read_text() == "kept\n"  # the PC has none
    stamp = (data / ".synced-at").read_text().strip()
    at = dt.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.UTC)
    assert abs(dt.datetime.now(dt.UTC) - at) < dt.timedelta(minutes=5)


def test_a_real_pulls_delete_keeps_the_stamp_when_the_pull_then_fails(tmp_path):
    # The real rsync runs (its --delete removes chats/gone.json) and then the pull
    # reports a partial transfer (23), so the stamp step is skipped: the old stamp
    # survives only because the filter shields it from --delete.
    src, data = seed_pull(tmp_path)
    partial = tmp_path / "rsync-partial"
    partial.write_text('#!/bin/sh\n/usr/bin/rsync "$@" || exit $?\nexit 23\n')
    partial.chmod(0o755)
    unit = render_sync(tmp_path / "ws/learnharness-mirror")
    r = subprocess.run(
        pull_command(unit, data, partial, answering_keyscan(tmp_path), source=src),
        check=False,
        capture_output=True,
        text=True,
    )
    assert r.returncode == 23, r.stderr
    assert (data / "chats/a.json").exists()
    assert not (data / "chats/gone.json").exists()
    assert (data / ".synced-at").read_text() == "2026-12-01T07:10:03Z\n"


def test_the_mirror_copy_carries_the_stamp(tmp_path):
    unit = render_sync(tmp_path / "ws/learnharness-mirror")
    data = tmp_path / "data"
    (data / "chats").mkdir(parents=True)
    (data / "chats/a.json").write_text("{}")
    (data / ".synced-at").write_text("2026-12-07T07:10:03Z\n")
    mirror = tmp_path / "ws/learnharness-mirror"
    mirror.mkdir(parents=True)
    post = next(
        ln for ln in unit.splitlines() if ln.startswith("ExecStartPost=-/usr/bin/rsync")
    )
    body = unit[unit.index(post) :].split("\n", 2)
    cmd = (post + " " + body[1]).removeprefix("ExecStartPost=-").replace("\\", " ")
    cmd = cmd.replace("/var/lib/lifekit/learnharness/data/", f"{data}/")
    subprocess.run(cmd, shell=True, check=True)
    assert (mirror / ".synced-at").read_text() == "2026-12-07T07:10:03Z\n"


# --- index.json: the read tool cannot list chats/, so the sync names the sessions ---


def session(updated, title, messages, kind=None):
    """A native LearnHarness chat record, in the shape the app writes."""
    record = {"id": title, "title": title, "updatedAt": updated, "messages": messages}
    return record | ({"kind": kind} if kind else {})


def quiz_result(question, correct, dont_know=False, confidence=None):
    details = {
        "kind": "quiz",
        "questionText": question,
        "correct": correct,
        "dontKnow": dont_know,
        "confidence": confidence,
    }
    return {
        "role": "toolResult",
        "toolName": "quiz",
        "isError": False,
        "details": details,
    }


def run_post_steps(unit, key="ExecStartPost"):
    """The unit's ExecStartPost (or `key`) commands, in order, as systemd runs them."""
    lines = unit.splitlines()
    for i, line in enumerate(lines):
        if not line.startswith(key + "="):
            continue
        while line.endswith("\\"):
            i += 1
            line = line[:-1] + " " + lines[i]
        yield shlex.split(line.removeprefix(key + "=").removeprefix("-"))


def test_the_sync_indexes_the_sessions_newest_first_with_missed_answers(tmp_path):
    # Intent: the morning run names the newest session and a gap from the record.
    data = tmp_path / "data"
    (data / "chats").mkdir(parents=True)
    # Named so that neither name order nor file time gives the newest.
    newest = session(
        "2026-11-22T12:40:05.510Z",
        "Binary search",
        [
            quiz_result("What does halving cost?", False, confidence=50),
            quiz_result("Is a set lookup\nconstant time?", True),
            quiz_result("When is greedy wrong?", None, dont_know=True),
        ],
    )
    older = session(
        "2026-11-14T17:34:35.644Z",
        "Rate limiting",
        [{"role": "toolResult", "toolName": "problem", "isError": False}],
        kind="practice",
    )
    (data / "chats/chat_a.json").write_text(json.dumps(newest))
    (data / "chats/chat_b.json").write_text(json.dumps(older))
    (data / "chats/chat_c.json").write_text('{"messages": [')  # caught mid-write
    mirror = tmp_path / "ws/learnharness-mirror"
    mirror.mkdir(parents=True)

    for command in run_post_steps(render_sync(mirror)):
        command = [
            c.replace("/var/lib/lifekit/learnharness/data", str(data)) for c in command
        ]
        subprocess.run(command, check=True)

    assert json.loads((mirror / "index.json").read_text()) == {
        "about": "written by learnharness-sync; sessions newest first",
        "newest_session": "2026-11-22",
        "sessions": [
            {
                "date": "2026-11-22",
                "kind": "teach",
                "file": "chats/chat_a.json",
                "title": "Binary search",
                "quiz_answered": 3,
                "quiz_right": 1,
                "missed": [
                    "wrong, 50% sure: What does halving cost?",
                    "did not know: When is greedy wrong?",
                ],
            },
            {
                "date": "2026-11-14",
                "kind": "practice",
                "file": "chats/chat_b.json",
                "title": "Rate limiting",
                "practice_posed": 1,
                "practice_concluded": 0,
            },
        ],
        "unreadable": ["chats/chat_c.json"],
    }
