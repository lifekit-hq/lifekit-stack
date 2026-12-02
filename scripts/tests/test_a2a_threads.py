"""Behaviour of scripts/fleet-publisher/a2a_threads.py against a fake gateway."""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import subprocess
import sys
import time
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
    if key == os.environ.get("FAIL_KEY"):
        sys.exit(1)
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


def refresh(tmp_path, *extra, env=None):
    return run(tmp_path, "--refresh", *extra, env=env)


def gets(calls):
    return [c for c in calls.read_text().splitlines() if "sessions.get" in c]


def load_module():
    spec = importlib.util.spec_from_file_location("a2a_threads", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_reads_open_threads_folded_from_envelopes_after_a_refresh(tmp_path):
    done, calls = refresh(tmp_path)
    assert done.returncode == 0, done.stderr
    assert done.stdout == ""
    result, _ = run(tmp_path)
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


def test_reading_an_unfilled_cache_is_unreadable_not_empty(tmp_path):
    result, calls = run(tmp_path)
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.strip().count("\n") == 0 and "not filled" in result.stderr
    assert not calls.exists()  # reading never calls the gateway


def test_reading_never_calls_the_gateway_however_old_the_cache(tmp_path):
    refresh(tmp_path)
    calls = tmp_path / "calls.log"
    calls.unlink()
    result, _ = run(tmp_path)
    assert result.returncode == 0 and len(json.loads(result.stdout)) == 2
    assert not calls.exists()


def test_a_refresh_rereads_only_changed_sessions(tmp_path):
    _, calls = refresh(tmp_path)
    assert len(gets(calls)) == 3
    calls.unlink()
    result, _ = refresh(tmp_path)
    assert result.returncode == 0
    assert gets(calls) == []  # same updatedAt: nothing re-read


def test_a_refresh_with_no_gateway_and_no_cache_fails_without_a_cache(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            str(SCRIPT),
            "--cache",
            str(tmp_path / "c.json"),
            "--refresh",
        ],
        env={"PATH": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1 and result.stdout == ""
    assert "refresh failed" in result.stderr
    assert not (tmp_path / "c.json").exists()


def test_a_refresh_killed_mid_pass_keeps_the_sessions_it_had_read(tmp_path):
    # a SIGKILL (the unit's timeout) lands on the second session read
    killed, _ = refresh(tmp_path, env={"KILL_ON_GET": "2"})
    assert killed.returncode != 0
    unfilled, _ = run(tmp_path)
    assert unfilled.returncode == 1 and unfilled.stdout == ""
    calls = tmp_path / "calls.log"
    calls.unlink()
    result, _ = refresh(tmp_path)
    assert result.returncode == 0, result.stderr
    assert len(gets(calls)) == 2  # three sessions, the first was already saved
    final, _ = run(tmp_path)
    assert len(json.loads(final.stdout)) == 2


def test_a_thread_whose_envelopes_left_the_message_window_stays_open(tmp_path):
    refresh(tmp_path)
    first, _ = run(tmp_path)
    assert {r["thread"] for r in json.loads(first.stdout)} == {"t-open", "t-two"}
    # the session took more traffic: the window now holds none of the envelopes
    later = [user(f"unrelated {i}", T0 + 100 + i) for i in range(3)]
    (tmp_path / "fixture.json").write_text(
        json.dumps(SESSIONS | {"agent:kit:main": later})
    )
    refresh(tmp_path, env={"BUMP": "50"})
    result, _ = run(tmp_path)
    assert result.returncode == 0, result.stderr
    rows = {r["thread"]: r for r in json.loads(result.stdout)}
    assert set(rows) == {"t-open", "t-two"}
    assert rows["t-open"]["state"] == "working" and rows["t-open"]["owner"] == "dev"


class Clock:
    """A monotonic clock the fake CLI advances: the list takes 40 s, a read 12 s."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now


def test_the_budget_counts_from_after_the_slow_session_list(tmp_path, monkeypatch):
    a2a = load_module()
    clock = Clock()
    monkeypatch.setattr(a2a.time, "monotonic", clock.monotonic)
    listed = [
        {"key": f"s{i}", "updatedAt": 100 - i} for i in range(3)
    ]  # s0 is the newest

    def slow_list(container, window_days):
        clock.now += 40
        return listed

    reads = []

    def slow_get(container, key, timeout):
        assert timeout == a2a.CALL_TIMEOUT
        reads.append(key)
        clock.now += 12
        return []

    monkeypatch.setattr(a2a, "list_sessions", slow_list)
    monkeypatch.setattr(a2a, "session_messages", slow_get)
    # 40 s of budget after the list: reads at 40 s and 28 s left, then 16 s is under a call
    first = a2a.refresh({}, "c", 30, 40, lambda doc: None)
    assert reads == ["s0", "s1"]
    assert first["filled"] is False

    reads.clear()
    second = a2a.refresh(first, "c", 30, 40, lambda doc: None)
    assert reads == ["s2"]  # newest-first order, finished sessions are not re-read
    assert second["filled"] is True


def test_filled_stays_true_while_a_later_pass_is_still_catching_up(
    tmp_path, monkeypatch
):
    a2a = load_module()
    monkeypatch.setattr(
        a2a, "list_sessions", lambda c, w: [{"key": "s0", "updatedAt": 2}]
    )
    monkeypatch.setattr(a2a, "session_messages", lambda c, k, t: [])
    cache = {
        "version": 1,
        "filled": True,
        "sessions": {"s0": {"updatedAt": 1, "turns": []}},
    }
    monkeypatch.setattr(a2a.time, "monotonic", lambda: 0.0)
    out = a2a.refresh(cache, "c", 30, 0, lambda doc: None)  # no budget to re-read s0
    assert out["filled"] is True
    assert out["sessions"]["s0"]["updatedAt"] == 1  # the old turns stand


def test_a_permanently_failing_session_does_not_block_the_fill(tmp_path):
    env = {"FAIL_KEY": "agent:idle:main"}
    done, calls = refresh(tmp_path, env=env)
    assert done.returncode == 0, done.stderr
    cache = json.loads((tmp_path / "cache.json").read_text())
    assert cache["filled"] is True
    skipped = cache["sessions"]["agent:idle:main"]["skipped"]
    assert skipped["reason"] and isinstance(skipped["at"], int)
    # inside the backoff the failing session is not read again, the rest are not either
    calls.unlink()
    again, _ = refresh(tmp_path, env=env)
    assert again.returncode == 0
    assert gets(calls) == []


def filled_cache(tmp_path, total, skipped):
    sessions = {
        f"s{i}": {"updatedAt": 1, "turns": []}
        | (
            {"skipped": {"updatedAt": 1, "at": 1, "reason": "ValueError"}}
            if i < skipped
            else {}
        )
        for i in range(total)
    }
    sessions["s0"]["turns"] = [
        {"thread": "t-1", "at": T0, "owner": "dev", "deadline": None, "state": None}
    ]
    (tmp_path / "cache.json").write_text(
        json.dumps(
            {
                "version": 1,
                "filled": True,
                "refreshed": int(time.time()),
                "sessions": sessions,
            }
        )
    )


def test_one_bad_session_among_many_still_reads(tmp_path):
    filled_cache(tmp_path, total=5, skipped=1)
    result, _ = run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert [r["thread"] for r in json.loads(result.stdout)] == ["t-1"]


def test_a_systemic_read_failure_is_unreadable_not_empty(tmp_path):
    for total, skipped in ((5, 2), (3, 3)):
        filled_cache(tmp_path, total=total, skipped=skipped)
        result, _ = run(tmp_path)
        assert result.returncode == 1 and result.stdout == ""
        assert "too many sessions unread" in result.stderr
        assert result.stderr.strip().count("\n") == 0


def test_a_skipped_session_is_retried_after_the_backoff_and_last(tmp_path, monkeypatch):
    a2a = load_module()
    clock = {"now": 10_000}
    monkeypatch.setattr(a2a.time, "time", lambda: clock["now"])
    monkeypatch.setattr(a2a.time, "monotonic", lambda: 0.0)
    listed = [
        {"key": "bad", "updatedAt": 100},
        {"key": "new", "updatedAt": 90},
    ]
    monkeypatch.setattr(a2a, "list_sessions", lambda c, w: list(listed))
    reads = []

    def get(container, key, timeout):
        reads.append(key)
        if key == "bad":
            raise ValueError("no messages")
        return []

    monkeypatch.setattr(a2a, "session_messages", get)
    first = a2a.refresh({}, "c", 30, 100, lambda doc: None)
    assert first["filled"] is True and reads == ["bad", "new"]
    assert first["sessions"]["bad"]["skipped"]["reason"] == "ValueError"

    reads.clear()
    clock["now"] += a2a.RETRY_AFTER - 1
    a2a.refresh(first, "c", 30, 100, lambda doc: None)
    assert reads == []

    clock["now"] += 1
    listed.append({"key": "fresh", "updatedAt": 80})
    a2a.refresh(first, "c", 30, 100, lambda doc: None)
    assert reads == ["fresh", "bad"]  # the skipped one goes behind the rest


def test_a_stale_cache_is_unreadable_not_frozen(tmp_path):
    refresh(tmp_path)
    cache = json.loads((tmp_path / "cache.json").read_text())
    cache["refreshed"] -= 3601
    (tmp_path / "cache.json").write_text(json.dumps(cache))
    result, calls = run(tmp_path)
    assert result.returncode == 1 and result.stdout == ""
    assert result.stderr.strip().count("\n") == 0 and "stale" in result.stderr
    # a cache that never recorded a refresh is just as unreadable
    del cache["refreshed"]
    (tmp_path / "cache.json").write_text(json.dumps(cache))
    result, _ = run(tmp_path)
    assert result.returncode == 1 and "stale" in result.stderr
    # the next successful refresh makes it readable again
    refresh(tmp_path, env={"BUMP": "1"})
    result, _ = run(tmp_path)
    assert result.returncode == 0, result.stderr
