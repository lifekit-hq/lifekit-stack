"""Behaviour of scripts/fleet-publisher/a2a_threads.py against a fake gateway."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/fleet-publisher/a2a_threads.py"
T0 = 1_800_000_000


def env_msg(thread, at, **extra):
    return {"a2a": 1, "thread": thread, "from": "a", "to": "b", **extra} | {"at": at}


def user(text, at):
    return {"role": "user", "content": text, "timestamp": at * 1000}


def tool_call(envelope, at):
    # a sessions_send call carries the envelope as a JSON string argument
    block = {"type": "toolCall", "arguments": {"message": json.dumps(envelope)}}
    return {"role": "assistant", "content": [block], "timestamp": at * 1000}


SESSIONS = {
    "agent:kit:main": [
        user("hello, no envelope here {not json", T0),
        user(
            json.dumps(
                env_msg(
                    "t-open", T0 + 10, type="request", owner="dev", deadline=T0 + 500
                )
            ),
            T0 + 10,
        ),
        tool_call(
            env_msg("t-open", T0 + 20, type="ack", state="working", owner="dev"),
            T0 + 20,
        ),
        user(json.dumps(env_msg("t-done", T0, type="request", owner="ops")), T0),
        tool_call(env_msg("t-done", T0 + 5, type="completed"), T0 + 5),
    ],
    "agent:ledger:main": [
        user(
            "prefix "
            + json.dumps(
                env_msg("t-two", T0 + 1, type="ack", state="submitted", owner="finance")
            ),
            T0 + 1,
        ),
    ],
    "agent:idle:main": [user("nothing", T0)],
}


def fake_docker(tmp_path, calls):
    """A docker that answers `ps` with one container and `exec <c> openclaw ...`
    from the fixture, logging every openclaw call."""
    fixture = tmp_path / "fixture.json"
    fixture.write_text(json.dumps(SESSIONS))
    script = tmp_path / "bin/docker"
    script.parent.mkdir()
    script.write_text(
        f"""#!{sys.executable}
import json, os, sys
args = sys.argv[1:]
open({str(calls)!r}, "a").write(json.dumps(args) + "\\n")
fx = json.load(open({str(fixture)!r}))
if args[0] == "ps":
    print("c0ffee")
elif args[3:5] == ["sessions", "list"]:
    print(json.dumps({{"sessions": [
        {{"key": k, "updatedAt": 1000 + i + int(os.environ.get("BUMP", 0))}} for i, k in enumerate(fx)]}}))
elif args[3:6] == ["gateway", "call", "sessions.get"]:
    import os, signal
    if os.environ.get("KILL_ON_GET") and args.count("sessions.get") and open({str(calls)!r}).read().count("sessions.get") >= int(os.environ["KILL_ON_GET"]):
        os.kill(os.getppid(), signal.SIGKILL)
        sys.exit(1)
    key = json.loads(args[args.index("--params") + 1])["key"]
    print(json.dumps({{"messages": fx[key]}}))
else:
    sys.exit(2)
"""
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script.parent


def run(tmp_path, *extra, env=None):
    calls = tmp_path / "calls.log"
    path = (
        fake_docker(tmp_path, calls)
        if not (tmp_path / "bin").exists()
        else tmp_path / "bin"
    )
    return subprocess.run(
        [
            sys.executable,
            "-I",
            str(SCRIPT),
            "--cache",
            str(tmp_path / "cache.json"),
            *extra,
        ],
        env={"PATH": f"{path}:{os.environ['PATH']}", **(env or {})},
        capture_output=True,
        text=True,
        check=False,
    ), calls


def test_prints_open_threads_folded_from_envelopes(tmp_path):
    result, calls = run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [
        {
            "thread": "t-open",
            "owner": "dev",
            "deadline": T0 + 500,
            "last_turn": T0 + 20,
            "state": "working",
        },
        {
            "thread": "t-two",
            "owner": "finance",
            "deadline": None,
            "last_turn": T0 + 1,
            "state": "submitted",
        },
    ]
    # only the CLI reads, and only list + get: never a config file or a write verb
    for line in calls.read_text().splitlines():
        args = json.loads(line)
        assert args[0] in ("ps", "exec")
        assert (
            args[3:5] == ["sessions", "list"]
            or args[3:6] == ["gateway", "call", "sessions.get"]
            or args[0] == "ps"
        )


def test_a_fresh_cache_answers_without_calling_the_gateway(tmp_path):
    run(tmp_path)
    calls = tmp_path / "calls.log"
    calls.unlink()
    result, _ = run(tmp_path)
    assert result.returncode == 0 and len(json.loads(result.stdout)) == 2
    assert not calls.exists()


def test_a_refresh_rereads_only_changed_sessions(tmp_path):
    run(tmp_path)
    calls = tmp_path / "calls.log"
    calls.unlink()
    result, _ = run(tmp_path, "--max-age", "0")
    assert result.returncode == 0
    gets = [c for c in calls.read_text().splitlines() if "sessions.get" in c]
    assert gets == []  # same updatedAt: nothing re-read


def test_no_gateway_and_no_cache_is_unreadable_not_empty(tmp_path):
    result = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--cache", str(tmp_path / "c.json")],
        env={"PATH": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert result.stdout == "" and "unreadable" in result.stderr


def test_a_run_killed_mid_pass_keeps_the_sessions_it_had_read(tmp_path):
    # the publisher's `timeout` SIGKILLs the process; the second session read dies with it
    killed, _ = run(tmp_path, env={"KILL_ON_GET": "2"})
    assert killed.returncode != 0 and killed.stdout == ""
    calls = tmp_path / "calls.log"
    calls.unlink()
    result, _ = run(tmp_path)
    assert result.returncode == 0, result.stderr
    gets = [c for c in calls.read_text().splitlines() if "sessions.get" in c]
    assert len(gets) == 2  # three sessions, the first was already saved
    assert len(json.loads(result.stdout)) == 2


def test_a_thread_whose_envelopes_left_the_message_window_stays_open(tmp_path):
    first, _ = run(tmp_path)
    assert {r["thread"] for r in json.loads(first.stdout)} == {"t-open", "t-two"}
    # the session took more traffic: the window now holds none of the envelopes
    later = [user(f"unrelated {i}", T0 + 100 + i) for i in range(3)]
    (tmp_path / "fixture.json").write_text(
        json.dumps(SESSIONS | {"agent:kit:main": later})
    )
    result, _ = run(tmp_path, "--max-age", "0", env={"BUMP": "50"})
    assert result.returncode == 0, result.stderr
    rows = {r["thread"]: r for r in json.loads(result.stdout)}
    assert set(rows) == {"t-open", "t-two"}
    assert rows["t-open"]["state"] == "working" and rows["t-open"]["owner"] == "dev"
