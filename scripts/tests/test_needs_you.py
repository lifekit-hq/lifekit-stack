"""kit's needs-you ledger writer (skills/needs-you/needs_you.py): the lock, the
append-only closed.jsonl and the receipt."""

from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import skill_install

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "skills/needs-you/needs_you.py"


def run(tmp_path, *args, check=True, **extra_env):
    env = dict(os.environ, NEEDS_YOU_DIR=str(tmp_path / "needs-you"), **extra_env)
    p = subprocess.run(
        [sys.executable, str(SCRIPT), *args], env=env, capture_output=True, text=True
    )
    if check:
        assert p.returncode == 0, p.stdout + p.stderr
    return p.returncode, json.loads(p.stdout)


def open_args(i, opts=("Go", "Wait")):
    a = ["open", "--id", i, "--ask", f"Decide {i}?", "--origin", "main"]
    for o in opts:
        a += ["--option", o]
    return a


def test_open_returns_receipt_and_keeps_the_publisher_shape(tmp_path):
    before = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    _, r = run(tmp_path, *open_args("one"), "--context", "https://x/1")
    after = datetime.datetime.now(datetime.timezone.utc)
    assert r["ok"] and r["op"] == "open" and r["id"] == "one" and r["open"] == 1
    entries = json.loads((tmp_path / "needs-you/open.json").read_text())
    assert entries == [
        {
            "id": "one",
            "ask": "Decide one?",
            "options": ["Go", "Wait"],
            "origin": "main",
            "context": "https://x/1",
            "opened": entries[0]["opened"],
            "opened_at": entries[0]["opened_at"],
        }
    ]
    # The push (card.py push) sends another agent's decision only within an hour of
    # this moment, so it is the write's own UTC time (the owner's ask: a decision
    # another agent needs reaches their Telegram as it opens).
    at = datetime.datetime.strptime(entries[0]["opened_at"], "%Y-%m-%dT%H:%M:%SZ")
    assert before <= at.replace(tzinfo=datetime.timezone.utc) <= after


@pytest.mark.parametrize(
    "args",
    [
        [
            "open",
            "--id",
            "Bad_ID",
            "--ask",
            "q",
            "--option",
            "a",
            "--option",
            "b",
            "--origin",
            "main",
        ],
        ["open", "--id", "x", "--ask", "q", "--option", "a", "--origin", "main"],
        [
            "open",
            "--id",
            "x",
            "--ask",
            "q",
            "--option",
            "a",
            "--option",
            "b",
            "--origin",
            "web",
        ],
        [
            "open",
            "--id",
            "x",
            "--ask",
            "q",
            "--option",
            "a",
            "--option",
            "b",
            "--origin",
            "main",
            "--opened",
            "tomorrow",
        ],
    ],
)
def test_invalid_open_writes_nothing(tmp_path, args):
    rc, r = run(tmp_path, *args, check=False)
    assert rc == 1 and r["ok"] is False
    assert not (tmp_path / "needs-you/open.json").exists()


def test_duplicate_open_id_is_refused(tmp_path):
    run(tmp_path, *open_args("dup"))
    rc, r = run(tmp_path, *open_args("dup"), check=False)
    assert rc == 1 and "already open" in r["error"]


def test_close_moves_the_entry_and_appends(tmp_path):
    run(tmp_path, *open_args("a"))
    run(tmp_path, *open_args("b"))
    _, r = run(tmp_path, "close", "--id", "a", "--answer", "Go")
    assert r["ok"] and r["open"] == 1 and r["closed"] == 1
    assert [
        e["id"] for e in json.loads((tmp_path / "needs-you/open.json").read_text())
    ] == ["b"]
    line = json.loads((tmp_path / "needs-you/closed.jsonl").read_text())
    assert line["id"] == "a" and line["answer"] == "Go" and line["closed"]
    rc, r = run(tmp_path, "close", "--id", "a", "--answer", "again", check=False)
    assert rc == 1 and "not open" in r["error"]


def test_closed_jsonl_is_append_only(tmp_path):
    d = tmp_path / "needs-you"
    d.mkdir()
    # Existing history, the last line without a newline: kept byte for byte.
    history = b'{"id":"old","answer":"x"}\n{"id":"older","answer":"y"}'
    (d / "closed.jsonl").write_bytes(history)
    run(tmp_path, *open_args("new"))
    run(tmp_path, "close", "--id", "new", "--answer", "Go")
    data = (d / "closed.jsonl").read_bytes()
    assert data.startswith(history)
    lines = data.decode().splitlines()
    assert [json.loads(x)["id"] for x in lines] == ["old", "older", "new"]
    # An open leaves the history untouched too.
    run(tmp_path, *open_args("newer"))
    assert (d / "closed.jsonl").read_bytes() == data


def test_a_reused_id_keeps_both_answers(tmp_path):
    d = tmp_path / "needs-you"
    run(tmp_path, *open_args("go"), "--opened", "2026-01-01")
    run(tmp_path, "close", "--id", "go", "--answer", "Go")
    # Same id, same open date: refused, so close can never mistake it for the first.
    rc, r = run(tmp_path, *open_args("go"), "--opened", "2026-01-01", check=False)
    assert rc == 1 and "pick another id" in r["error"]
    # A later open of the same id is a new decision and keeps its own answer.
    run(tmp_path, *open_args("go"), "--opened", "2026-02-01")
    run(tmp_path, "close", "--id", "go", "--answer", "Stop")
    lines = [json.loads(x) for x in (d / "closed.jsonl").read_text().splitlines()]
    assert [(x["opened"], x["answer"]) for x in lines] == [
        ("2026-01-01", "Go"),
        ("2026-02-01", "Stop"),
    ]


def test_a_failure_between_append_and_removal_is_finished_by_a_second_close(
    tmp_path, monkeypatch
):
    import importlib.util

    spec = importlib.util.spec_from_file_location("needs_you_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setenv("NEEDS_YOU_DIR", str(tmp_path / "needs-you"))
    assert mod.main(open_args("f")) == 0
    real_write = mod.write_open

    def fail(*_):
        raise OSError("disk full")

    monkeypatch.setattr(mod, "write_open", fail)
    with pytest.raises(OSError):
        mod.main(["close", "--id", "f", "--answer", "Go"])
    monkeypatch.setattr(mod, "write_open", real_write)
    d = tmp_path / "needs-you"
    assert len((d / "closed.jsonl").read_text().splitlines()) == 1
    assert [e["id"] for e in json.loads((d / "open.json").read_text())] == ["f"]
    assert mod.main(["close", "--id", "f", "--answer", "Go"]) == 0
    assert len((d / "closed.jsonl").read_text().splitlines()) == 1
    assert json.loads((d / "open.json").read_text()) == []


def test_close_after_a_crash_between_append_and_removal_adds_no_second_line(tmp_path):
    run(tmp_path, *open_args("c"))
    d = tmp_path / "needs-you"
    entry = json.loads((d / "open.json").read_text())[0]
    (d / "closed.jsonl").write_text(
        json.dumps(dict(entry, answer="Go", closed="2026-01-01")) + "\n"
    )
    run(tmp_path, "close", "--id", "c", "--answer", "Go")
    assert len((d / "closed.jsonl").read_text().splitlines()) == 1
    assert json.loads((d / "open.json").read_text()) == []


def test_corrupt_open_json_is_never_overwritten(tmp_path):
    d = tmp_path / "needs-you"
    d.mkdir()
    (d / "open.json").write_text("{not json")
    rc, r = run(tmp_path, *open_args("x"), check=False)
    assert rc == 1 and r["ok"] is False
    assert (d / "open.json").read_text() == "{not json"


def test_two_overlapping_writers_lose_nothing(tmp_path):
    """Many writers started at once: every open lands, every close lands once."""
    n = 12
    env = dict(os.environ, NEEDS_YOU_DIR=str(tmp_path / "needs-you"))

    def spawn(*args):
        return subprocess.Popen(
            [sys.executable, str(SCRIPT), *args],
            env=env,
            stdout=subprocess.PIPE,
            text=True,
        )

    # Two writers, one opening a-*, one opening b-*, overlapping in time.
    procs = []
    for i in range(n):
        procs.append(spawn(*open_args(f"a-{i}")))
        procs.append(spawn(*open_args(f"b-{i}")))
    for p in procs:
        out, _ = p.communicate(timeout=60)
        assert p.returncode == 0 and json.loads(out)["ok"]
    ids = {e["id"] for e in json.loads((tmp_path / "needs-you/open.json").read_text())}
    assert ids == {f"{k}-{i}" for k in "ab" for i in range(n)}

    # Now closes from both writers while a third keeps opening.
    procs = []
    for i in range(n):
        procs.append(spawn("close", "--id", f"a-{i}", "--answer", "A"))
        procs.append(spawn("close", "--id", f"b-{i}", "--answer", "B"))
        procs.append(spawn(*open_args(f"c-{i}")))
    for p in procs:
        out, _ = p.communicate(timeout=60)
        assert p.returncode == 0 and json.loads(out)["ok"]
    open_ids = [
        e["id"] for e in json.loads((tmp_path / "needs-you/open.json").read_text())
    ]
    assert sorted(open_ids) == sorted(f"c-{i}" for i in range(n))
    closed = [
        json.loads(x)
        for x in (tmp_path / "needs-you/closed.jsonl").read_text().splitlines()
    ]
    assert sorted(c["id"] for c in closed) == sorted(
        f"{k}-{i}" for k in "ab" for i in range(n)
    )


def test_a_held_lock_makes_the_second_writer_wait(tmp_path):
    import fcntl

    d = tmp_path / "needs-you"
    d.mkdir()
    with open(d / ".lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        env = dict(os.environ, NEEDS_YOU_DIR=str(d))
        p = subprocess.Popen(
            [sys.executable, str(SCRIPT), *open_args("w")],
            env=env,
            stdout=subprocess.PIPE,
            text=True,
        )
        time.sleep(0.6)
        assert p.poll() is None, "the writer must wait for the lock"
        assert not (d / "open.json").exists()
    out, _ = p.communicate(timeout=30)
    assert json.loads(out)["ok"]


def test_the_declared_skill_installs_and_its_probe_reads_the_ledger(tmp_path):
    ws = tmp_path / "config/agents/kit/workspace"
    (ws / "needs-you").mkdir(parents=True)
    (ws / "needs-you/open.json").write_text("[]\n")
    r = skill_install.install(tmp_path, "needs-you", tmp_path / "config")
    assert r.returncode == 0, r.stdout + r.stderr
    dest = ws / "skills/needs-you"
    assert (dest / "needs_you.py").stat().st_mode & 0o111
    # The check reads the ledger back with the installed copy, when there is one.
    (probe,) = skill_install.row("needs-you")["probe"]
    assert probe["run"] == ["python3", "{skill}/needs_you.py", "list"]
    assert probe["if_exists"] == "{workspace}/needs-you"
    env = {k: v for k, v in os.environ.items() if k != "NEEDS_YOU_DIR"}
    listed = subprocess.run(
        [sys.executable, str(dest / "needs_you.py"), "list"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert listed.returncode == 0, listed.stderr
    # The installed copy finds the workspace ledger on its own.
    p = subprocess.run(
        [
            sys.executable,
            str(dest / "needs_you.py"),
            "open",
            "--id",
            "z",
            "--ask",
            "q?",
            "--option",
            "a",
            "--option",
            "b",
            "--origin",
            "main",
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    assert json.loads(p.stdout)["ledger"] == str(ws / "needs-you")


def test_the_install_skips_a_box_without_kit(tmp_path):
    (tmp_path / "config").mkdir()
    r = skill_install.install(tmp_path, "needs-you", tmp_path / "config")
    assert r.returncode == 0 and "skip, no workspace for agent kit" in r.stdout


REPLY = {
    "message_id": "18f3a0b1c2d3e4f5",
    "thread_id": "18f3a0b1c2d3e4a9",
    "address": "ana@example.com",
    "sender": "Ana",
    "subject": 'Lease `id` $(touch pwned) "Friday"',
    "proposed": "Friday works. // See you then.",
}


def run_reply(tmp_path, payload):
    env = dict(os.environ, NEEDS_YOU_DIR=str(tmp_path / "needs-you"))
    p = subprocess.run(
        [sys.executable, str(SCRIPT), "reply"],
        env=env,
        input=payload if isinstance(payload, str) else json.dumps(payload),
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    return p.returncode, json.loads(p.stdout)


def test_reply_opens_a_send_skip_entry_and_keeps_shell_text_inert(tmp_path):
    rc, r = run_reply(tmp_path, REPLY)
    assert rc == 0 and r["id"] == "reply-18f3a0b1c2d3e4f5"
    (e,) = json.loads((tmp_path / "needs-you/open.json").read_text())
    assert e["options"] == ["Send", "Skip"] and e["origin"] == "main"
    assert e["ask"] == (
        'Reply to Ana <ana@example.com> — Lease `id` $(touch pwned) "Friday"? '
        "Proposed reply: Friday works. // See you then."
    )
    assert e["context"] == (
        "ref: msg=18f3a0b1c2d3e4f5 thread=18f3a0b1c2d3e4a9 to=ana@example.com"
    )
    assert not (tmp_path / "pwned").exists()


def test_reply_takes_the_object_as_an_argument_too(tmp_path):
    # A cron run cannot get a heredoc approved (OpenClaw always asks for one and
    # a cron ask is denied), so the digest passes `reply --json '<object>'`.
    payload = json.dumps(dict(REPLY, subject="Ana's lease"), ensure_ascii=True)
    env = dict(os.environ, NEEDS_YOU_DIR=str(tmp_path / "needs-you"))
    p = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "reply",
            "--json",
            payload.replace("'", "\\u0027"),
        ],
        env=env,
        capture_output=True,
        text=True,
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
    )
    assert p.returncode == 0, p.stdout + p.stderr
    (e,) = json.loads((tmp_path / "needs-you/open.json").read_text())
    assert e["ask"].startswith("Reply to Ana <ana@example.com> — Ana's lease?")


def test_a_reply_object_that_is_not_json_names_the_argument(tmp_path):
    env = dict(os.environ, NEEDS_YOU_DIR=str(tmp_path / "needs-you"))
    p = subprocess.run(
        [sys.executable, str(SCRIPT), "reply", "--json", "{nope"],
        env=env,
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert p.returncode != 0 and "--json is not valid JSON" in p.stdout


@pytest.mark.parametrize(
    "change",
    [
        {"message_id": "x; rm -rf /"},
        {"thread_id": "$(id)"},
        {"address": "ana@example.com' --option 'x"},
        {"address": "a@b.com, c@d.com"},
        {"proposed": " "},
    ],
)
def test_reply_refuses_ids_and_addresses_that_are_not_plain(tmp_path, change):
    rc, r = run_reply(tmp_path, dict(REPLY, **change))
    assert rc == 1 and not r["ok"]
    assert not (tmp_path / "needs-you/open.json").exists()


def test_reply_proposes_a_mail_once_even_after_it_is_closed(tmp_path):
    assert run_reply(tmp_path, REPLY)[0] == 0
    assert run_reply(tmp_path, REPLY)[0] == 1
    run(tmp_path, "close", "--id", "reply-18f3a0b1c2d3e4f5", "--answer", "Skip")
    rc, r = run_reply(tmp_path, REPLY)
    assert rc == 1 and "already proposed" in r["error"]


APPT = {
    "message_id": "18f3a0b1c2d3e4f5",
    "title": 'Dentist `id` $(touch pwned) "check-up"',
    "start": "2026-12-28T10:30",
    "end": "2026-12-28T11:30",
    "location": "Main Street 4",
}


def run_appointment(tmp_path, payload):
    env = dict(os.environ, NEEDS_YOU_DIR=str(tmp_path / "needs-you"))
    p = subprocess.run(
        [sys.executable, str(SCRIPT), "appointment"],
        env=env,
        input=payload if isinstance(payload, str) else json.dumps(payload),
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    return p.returncode, json.loads(p.stdout)


def test_appointment_opens_an_add_skip_entry_and_keeps_shell_text_inert(tmp_path):
    rc, r = run_appointment(tmp_path, APPT)
    assert rc == 0 and r["id"] == "appt-18f3a0b1c2d3e4f5"
    (e,) = json.loads((tmp_path / "needs-you/open.json").read_text())
    assert e["options"] == ["Add", "Skip"] and e["origin"] == "main"
    assert e["ask"] == (
        'Add to your calendar: Dentist `id` $(touch pwned) "check-up", '
        "Mon 28 Dec 2026 10:30-11:30 Europe/Dublin, Main Street 4?"
    )
    assert e["context"] == (
        "ref: msg=18f3a0b1c2d3e4f5 start=2026-12-28T10:30 "
        "end=2026-12-28T11:30 tz=Europe/Dublin"
    )
    assert not (tmp_path / "pwned").exists()


def test_appointment_across_midnight_names_both_days(tmp_path):
    rc, _ = run_appointment(
        tmp_path,
        dict(APPT, start="2026-12-31T22:00", end="2027-01-01T01:00", location=None),
    )
    assert rc == 0
    (e,) = json.loads((tmp_path / "needs-you/open.json").read_text())
    assert e["ask"].endswith("Thu 31 Dec 2026 22:00 to Fri 01 Jan 01:00 Europe/Dublin?")


@pytest.mark.parametrize(
    "change",
    [
        {"message_id": "x; rm -rf /"},
        {"start": "2026-12-28 10:30"},
        {"start": "2026-12-8T9:30", "end": "2026-12-08T10:30"},
        {"start": "2026-02-30T10:30"},
        {"end": "2026-12-28T10:30"},
        {"end": "2026-12-28T09:00"},
        {"end": "2026-12-30T10:30"},
        {"title": " "},
    ],
)
def test_appointment_refuses_ids_and_times_that_are_not_plain(tmp_path, change):
    rc, r = run_appointment(tmp_path, dict(APPT, **change))
    assert rc == 1 and not r["ok"]
    assert not (tmp_path / "needs-you/open.json").exists()


def test_appointment_proposes_a_mail_once_even_after_it_is_closed(tmp_path):
    assert run_appointment(tmp_path, APPT)[0] == 0
    assert run_appointment(tmp_path, APPT)[0] == 1
    run(tmp_path, "close", "--id", "appt-18f3a0b1c2d3e4f5", "--answer", "Skip")
    rc, r = run_appointment(tmp_path, APPT)
    assert rc == 1 and "already proposed" in r["error"]


def reply_json(address, msg="18c0ffee00112233"):
    return json.dumps(
        {
            "message_id": msg,
            "thread_id": msg,
            "address": address,
            "sender": "Sender",
            "subject": "Subject",
            "proposed": "Thanks",
        }
    )


# The owner's ruling: never ask them to reply to a no-reply sender.
@pytest.mark.parametrize(
    "address",
    [
        "noreply@github.com",
        "no_reply@email.apple.com",
        "donotreply@interactivebrokers.com",
        "do-not-reply@ses.binance.com",
        "Bounce+abc@mail.example.com",
        "notifications@example.com",
        "account-security-noreply@accountprotection.microsoft.com",
        "security-noreply@linkedin.com",
        "no-reply-aws@amazon.com",
    ],
)
def test_reply_refuses_an_automated_sender(tmp_path, address):
    rc, r = run(tmp_path, "reply", "--json", reply_json(address), check=False)
    assert rc == 1 and r["ok"] is False and "automated sender" in r["error"]
    assert not (tmp_path / "needs-you/open.json").exists()


def test_reply_opens_an_entry_for_a_person(tmp_path):
    _, r = run(tmp_path, "reply", "--json", reply_json("anna.murphy@example.com"))
    assert r["ok"] and r["id"] == "reply-18c0ffee00112233"
    entries = json.loads((tmp_path / "needs-you/open.json").read_text())
    assert "<anna.murphy@example.com>" in entries[0]["ask"]


# Live run on 6f86502: a no-reply line with made-up ids was refused only for
# its ids; the automated-sender reason must come first.
def test_automated_refusal_comes_before_the_id_check(tmp_path):
    obj = json.loads(reply_json("noreply@github.com"))
    obj.update(message_id="not-hex", thread_id="not-hex")
    rc, r = run(tmp_path, "reply", "--json", json.dumps(obj), check=False)
    assert rc == 1 and "automated sender" in r["error"]


# LIS-496 follow-ups: a nudge to a quiet sent thread is a reply entry marked
# followup=1, and an answer in that thread closes only such entries.
def followup_json(
    address="office@clinic.example", msg="18f3a0b1c2d3e4f6", thread="18f3a0b1c2d3e4b0"
):
    return json.dumps(
        {
            "message_id": msg,
            "thread_id": thread,
            "address": address,
            "sender": "Clinic office",
            "subject": "Appointment letter",
            "followup": True,
            "proposed": "Checking whether you had a chance to look at my question. // Thanks.",
        }
    )


def test_a_followup_reply_entry_is_marked_in_its_context(tmp_path):
    _, r = run(tmp_path, "reply", "--json", followup_json())
    assert r["id"] == "reply-18f3a0b1c2d3e4f6"
    (e,) = json.loads((tmp_path / "needs-you/open.json").read_text())
    assert e["context"] == (
        "ref: msg=18f3a0b1c2d3e4f6 thread=18f3a0b1c2d3e4b0 "
        "to=office@clinic.example followup=1"
    )
    assert e["options"] == ["Send", "Skip"]


def test_a_followup_to_an_automated_address_is_refused(tmp_path):
    rc, r = run(
        tmp_path,
        "reply",
        "--json",
        followup_json("no-reply@clinic.example"),
        check=False,
    )
    assert rc == 1 and "automated sender" in r["error"]
    assert not (tmp_path / "needs-you/open.json").exists()


def test_answered_closes_only_the_followup_whose_thread_has_an_answer(tmp_path):
    run(tmp_path, "reply", "--json", followup_json())
    run(
        tmp_path,
        "reply",
        "--json",
        followup_json(msg="18f3a0b1c2d3e4f7", thread="18f3a0b1c2d3e4b1"),
    )
    # an ordinary reply entry in a thread named by the same line stays open
    _, plain = run(tmp_path, "reply", "--json", reply_json("ana@example.com"))
    plain_thread = "18c0ffee00112233"
    _, r = run(
        tmp_path,
        "answered",
        "--json",
        json.dumps(
            {"thread_ids": ["18F3A0B1C2D3E4B0", plain_thread, "not hex; rm -rf"]}
        ),
    )
    assert r["closed"] == ["reply-18f3a0b1c2d3e4f6"]
    ids = [e["id"] for e in json.loads((tmp_path / "needs-you/open.json").read_text())]
    assert ids == ["reply-18f3a0b1c2d3e4f7", plain["id"]]
    (line,) = (tmp_path / "needs-you/closed.jsonl").read_text().splitlines()
    assert json.loads(line)["answer"] == "answered: the thread has a later message"


def test_answered_with_no_ledger_or_bad_list_writes_nothing(tmp_path):
    rc, r = run(tmp_path, "answered", "--json", '{"thread_ids": "x"}', check=False)
    assert rc == 1 and r["ok"] is False
    _, r = run(tmp_path, "answered", "--json", '{"thread_ids": ["18f3a0b1c2d3e4b0"]}')
    assert r["closed"] == []
    assert not (tmp_path / "needs-you/closed.jsonl").exists()
    assert not (tmp_path / "needs-you/open.json").exists()


def test_answered_rerun_after_a_crash_adds_no_second_closed_line(tmp_path):
    run(tmp_path, "reply", "--json", followup_json())
    d = tmp_path / "needs-you"
    # the crash left the decision in both files: closed line written, open.json not
    entry = json.loads((d / "open.json").read_text())[0]
    (d / "closed.jsonl").write_text(
        json.dumps(dict(entry, answer="x", closed="2026-12-26")) + "\n"
    )
    _, r = run(tmp_path, "answered", "--json", '{"thread_ids": ["18f3a0b1c2d3e4b0"]}')
    assert r["closed"] == ["reply-18f3a0b1c2d3e4f6"]
    assert len((d / "closed.jsonl").read_text().splitlines()) == 1
    assert json.loads((d / "open.json").read_text()) == []


# Intent: a decision the digest moved to firstmate's Monday card can be put back,
# so the owner's answer there reaches Kit's Decide turn (a mail Send or a calendar
# Add goes no other way).
def test_ask_again_clears_the_asked_days_and_the_move_of_an_open_entry(tmp_path):
    run(tmp_path, *open_args("renew-gym"))
    d = tmp_path / "needs-you"
    rows = json.loads((d / "open.json").read_text())
    rows[0].update(asked=["2026-12-24", "2026-12-25", "2026-12-26"], moved="2026-12-27")
    (d / "open.json").write_text(json.dumps(rows))
    _, r = run(tmp_path, "ask-again", "--id", "renew-gym")
    assert r["ok"] and r["op"] == "ask-again" and r["id"] == "renew-gym"
    [entry] = json.loads((d / "open.json").read_text())
    assert "asked" not in entry and "moved" not in entry
    assert entry["ask"] == "Decide renew-gym?"


def test_ask_again_refuses_an_id_that_is_not_open(tmp_path):
    run(tmp_path, *open_args("renew-gym"))
    rc, r = run(tmp_path, "ask-again", "--id", "renew-car", check=False)
    assert rc == 1 and r["ok"] is False and "not open" in r["error"]


def test_a_refusal_exits_one_unless_asked_to_exit_zero(tmp_path):
    # The Lobster digest workflow proposes every mail of a run and must not stop
    # at one refusal, such as a no-reply sender or a mail proposed before.
    noreply = {
        "message_id": "18f3a2b4c5d6e7f8",
        "thread_id": "18f3a2b4c5d6e7f8",
        "address": "no-reply@accounts.example.com",
        "sender": "Example",
        "subject": "New sign-in",
        "proposed": "Thanks",
    }
    args = ["reply", "--json", json.dumps(noreply)]
    code, refusal = run(tmp_path, *args, check=False)
    assert (
        code == 1 and refusal["ok"] is False and "automated sender" in refusal["error"]
    )
    code, same = run(tmp_path, *args, check=False, NEEDS_YOU_REFUSALS_EXIT_ZERO="1")
    assert code == 0 and same == refusal


def test_the_deploy_copies_the_workflow_and_every_script_it_calls_outside_kits_workspace(
    tmp_path,
):
    # Source: the task goal, "deploy the workflow files and a copy of every script
    # they call outside Kit's workspace, as watch_list_install does; the workflow
    # calls only those copies". The workflow's own commands name the gates folder.
    state = tmp_path / "config"
    (state / "agents/kit/agent").mkdir(parents=True)
    r = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1" && needs_you_workflow_install',
            "-",
            str(REPO / "scripts/lib/deploy-common.sh"),
        ],
        env={
            "PATH": "/usr/bin:/bin",
            "REPO_DIR": str(REPO),
            "OPENCLAW_CONFIG_DIR": str(state),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0, r.stderr
    dest = state / "gates/needs-you-digest"
    workflow = (REPO / "scripts/needs-you-digest/needs-you-digest.lobster").read_text()
    copies = {
        "needs-you-digest.lobster": REPO
        / "scripts/needs-you-digest/needs-you-digest.lobster",
        "needs_you.py": SCRIPT,
        "needs-you-digest.mjs": REPO / "skills/secondmate-relay/needs-you-digest.mjs",
    }
    for name, source in copies.items():
        assert (dest / name).read_bytes() == source.read_bytes(), name
        if name != "needs-you-digest.lobster":
            assert f"/home/node/.openclaw/gates/needs-you-digest/{name}" in workflow
    assert "agents/kit/workspace/skills" not in workflow
    assert "/home/node/.openclaw/gates/watch-list/watch.py" in workflow
    bare = tmp_path / "bare"
    r = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1" && needs_you_workflow_install',
            "-",
            str(REPO / "scripts/lib/deploy-common.sh"),
        ],
        env={
            "PATH": "/usr/bin:/bin",
            "REPO_DIR": str(REPO),
            "OPENCLAW_CONFIG_DIR": str(bare),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0 and not bare.exists()


def test_the_workflow_runs_needs_you_per_object_without_a_shell_and_the_gate_lists_it():
    # Source: the task goal, "needs_you.py per object as argv, never through a
    # shell" and "the gate lets only listed workflow files run": the mail-derived
    # objects reach only exec stages (no shell), and the file the digest prompt
    # runs is the one the gate lists.
    import re
    import yaml

    workflow = yaml.safe_load(
        (REPO / "scripts/needs-you-digest/needs-you-digest.lobster").read_text()
    )
    loops = [s for s in workflow["steps"] if "for_each" in s]
    assert [s["id"] for s in loops] == [
        "answered",
        "replies",
        "followups",
        "appointments",
    ]
    for loop in loops:
        (step,) = loop["steps"]
        assert step["pipeline"].startswith("exec --stdin jsonl python3 ")
        assert "run" not in step and "$" not in step["pipeline"]
        assert step["stdin"] == "$item.json"
    shell = [s["run"] for s in workflow["steps"] if "run" in s]
    assert shell and not any("$item" in c or "$mail" in c for c in shell)
    gate = (REPO / "compose/openclaw-gateway/plugins/lobster-gate/gate.js").read_text()
    listed = re.search(r'WORKFLOW_FILES = new Set\(\[\s*"([^"]+)"', gate).group(1)
    prompt = (REPO / "scripts/cron/messages/needs-you-digest.md").read_text()
    assert f"pipeline '{listed}'" in prompt
    assert (
        listed == "/home/node/.openclaw/gates/needs-you-digest/needs-you-digest.lobster"
    )
