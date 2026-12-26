"""The Kit relay: the kit-relay forced command, its installer, Kit's relay.sh
client and the skill installer (docs/runbook.md, "Kit's relay to Infinitary").

Intent: the owner's ask to replace the terminal firstmate with Infinitary; the
relay sends every sender's notes to the Infinitary Inbox and nothing to fm-inbox.

kit-relay runs rendered by install-kit-relay.sh --print, pinned to a stand-in
infinitary-axi that answers in the launcher's own shapes (its NO_CHANNEL and
REFUSED texts, the Inbox's note and receipts JSON, and `api inf:sql:query`'s
answer, run with sqlite3 on a small record holding the columns of the app's
published view v_tasks_v1) and records each call. sshd
is not started: SSH_ORIGINAL_COMMAND is set the way sshd sets it for a forced
command, and the PTY/forwarding refusals belong to the key's `restrict`
option, not to this script. `logger` is stubbed so no test writes the journal.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import subprocess
import sqlite3
import time
import zoneinfo
from pathlib import Path

import pytest
import skill_install

REPO = Path(__file__).resolve().parents[2]
RELAY_DIR = REPO / "scripts/kit-relay"
INSTALLER = RELAY_DIR / "install-kit-relay.sh"
CLIENT = REPO / "skills/secondmate-relay/relay.sh"
SKILL_MD = REPO / "skills/secondmate-relay/SKILL.md"
COMPOSE = REPO / "compose/openclaw/docker-compose.yml"
CONF = "/run/lifekit/kit-relay/ssh_config"
# v_tasks_v1's columns as the Infinitary app publishes the view.
TASK_VIEW_COLUMNS = (
    "task_id key project_key parent_id kind status activity closed_reason title goal"
    " priority repo_name branch assignee model provider tier deliverable rigor delivery"
    " created_at updated_at started_at closed_at basis"
).split()
DUBLIN = zoneinfo.ZoneInfo("Europe/Dublin")

# relay.env gives it HOME=<tmp>; the forced command passes nothing else through.
FAKE_AXI = r"""#!/usr/bin/env python3
import json, os, pathlib, sys, time
state = pathlib.Path(os.environ["HOME"]) / "axi"
env = {k: v for k, v in os.environ.items() if k != "LC_CTYPE"}
with (state / "calls.jsonl").open("a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "env": env}) + "\n")
mode = (state / "mode").read_text() if (state / "mode").exists() else "on"
if mode == "stalls-after-first-page":
    if sys.argv[sys.argv.index("--after") + 1] != "0":
        time.sleep(30)
if mode == "closed":
    print("error: Infinitary is not open, so infinitary-axi cannot reach it")
    print("code: NO_CHANNEL")
    print("help[1]: Open Infinitary, then run infinitary-axi again")
    sys.exit(1)
if mode == "off":
    print("error: infinitary-axi is off in Settings \u2192 Integrations.")
    print("code: REFUSED")
    sys.exit(1)
if mode == "invalid":
    print("error: An event needs words.")
    print("code: VALIDATION_ERROR")
    sys.exit(2)
if mode == "garbage":
    print("<html>bad gateway</html>")
    sys.exit(0)
log = state / "inbox.jsonl"
lines = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
verb, args = sys.argv[1], sys.argv[2:]
if verb == "note":
    rid = args[args.index("--request-id") + 1]
    source = args[args.index("--source") + 1]
    (text,) = args[args.index("--") + 1:]
    listening = int((state / "listening").read_text())
    for e in lines:
        if e["type"] == "event" and e["request_id"] == rid:
            print(json.dumps({"event": e["id"], "recorded": False, "duplicate": True,
                              "listening": listening}))
            sys.exit(0)
    n = len(lines) + 1
    e = {"seq": n, "type": "event", "id": "ev-%012x" % n,
         "at": "2026-12-17T09:%02d:00.000Z" % (n % 60),
         "text": text.strip(), "request_id": rid, "source": source}
    with log.open("a") as f:
        f.write(json.dumps(e) + "\n")
    print(json.dumps({"event": e["id"], "recorded": True, "listening": listening}))
elif verb == "receipts":
    after = int(args[args.index("--after") + 1])
    events = {e["id"]: e for e in lines if e["type"] == "event"}
    due = [x for x in lines if x["seq"] > after]
    page = due[:100]
    out = [{"seq": x["seq"], "event": x["id"],
            "state": "recorded" if x["type"] == "event" else "handled", "at": x["at"],
            "request_id": events[x["id"]]["request_id"], "source": events[x["id"]]["source"]}
           for x in page]
    print(json.dumps({"receipts": out, "cursor": page[-1]["seq"] if page else after,
                      "more": len(due) > len(page)}))
elif verb == "api":
    import re, sqlite3
    channel, ask = args[0], json.loads(args[1])
    # The app's engine reads only the views a request names, and refuses others.
    named = set(re.findall(r"\bv_[a-z_]+_v[0-9]+\b", ask["sql"]))
    if mode == "sql-refused" or not named <= set(ask["views"]):
        value = {"refused": "sql_view_not_declared",
                 "message": 'the query reads "v_tasks_v1"; a query reads only these'
                            " views, each by its plain name: v_tasks_v2, v_version_v1"}
    else:
        db = sqlite3.connect(state / "record.sqlite")
        cur = db.execute(ask["sql"], ask.get("params", []))
        cols = [d[0] for d in cur.description]
        value = {"columns": cols, "rows": [dict(zip(cols, r)) for r in cur],
                 "truncated": False, "elapsedMs": 4.18}
    # api --json prints the answer as JSON.stringify(data, null, 2).
    print(json.dumps({"channel": channel, "value": value}, indent=2))
"""

FAKE_LOGGER = """#!/bin/sh
printf '%s\\n' "$*" >> "$KIT_RELAY_TEST_LOG"
"""

# sshd's forced-command shape: whatever the client asked for, joined by
# spaces, lands in SSH_ORIGINAL_COMMAND, and the pinned script runs instead.
FAKE_SSH_FORCED = """#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
assert args[:3] == ["-F", "/run/lifekit/kit-relay/ssh_config", "relay"], args
os.environ["SSH_ORIGINAL_COMMAND"] = " ".join(args[3:])
os.execv(os.environ["KIT_RELAY_SCRIPT"], [os.environ["KIT_RELAY_SCRIPT"]])
"""

FAKE_SSH_RECORD = """#!/bin/sh
printf '%s\\n' "$@" > "$SSH_TEST_DIR/argv"
cat > "$SSH_TEST_DIR/stdin"
"""


def write_exec(path: Path, text: str) -> Path:
    path.write_text(text)
    path.chmod(0o755)
    return path


def render(**pins: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(INSTALLER), "--print"],
        env={"PATH": os.environ["PATH"], **pins},
        capture_output=True,
        text=True,
        check=False,
    )


class Relay:
    def __init__(self, tmp: Path):
        self.state = tmp / "axi"
        self.state.mkdir()
        self.set_listening(1)
        self.axi = write_exec(tmp / "infinitary-axi", FAKE_AXI)
        self.bin = tmp / "bin"
        self.bin.mkdir()
        write_exec(self.bin / "logger", FAKE_LOGGER)
        self.log = tmp / "logger.log"
        rendered = render(INFINITARY_AXI=str(self.axi))
        assert rendered.returncode == 0, rendered.stderr
        self.script = write_exec(tmp / "kit-relay", rendered.stdout)
        self.markers = tmp / ".local/state/lifekit-kit-relay/notes"
        self.env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(tmp),
            "KIT_RELAY_TEST_LOG": str(self.log),
            "KIT_RELAY_SCRIPT": str(self.script),
        }

    def run(
        self, cmd: str | None, body: bytes = b"", sender: tuple[str, ...] = (), **env
    ) -> subprocess.CompletedProcess:
        full = {**self.env, **env}
        if cmd is not None:
            full["SSH_ORIGINAL_COMMAND"] = cmd
        return subprocess.run(
            [str(self.script), *sender],
            input=body,
            env=full,
            capture_output=True,
            check=False,
        )

    def set_mode(self, mode: str) -> None:
        (self.state / "mode").write_text(mode)

    def set_listening(self, count: int) -> None:
        (self.state / "listening").write_text(str(count))

    def calls(self) -> list[dict]:
        path = self.state / "calls.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def events(self) -> list[dict]:
        path = self.state / "inbox.jsonl"
        if not path.exists():
            return []
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        return [row for row in rows if row["type"] == "event"]

    def handle(self, event_id: str) -> None:
        path = self.state / "inbox.jsonl"
        seq = len(path.read_text().splitlines()) + 1
        row = {
            "seq": seq,
            "type": "handled",
            "id": event_id,
            "at": "2026-12-17T10:00:00.000Z",
        }
        with path.open("a") as f:
            f.write(json.dumps(row) + "\n")

    def add(
        self, request_id: str, source: str, handled: bool = False, era: int = 0
    ) -> str:
        """An event already in the Inbox, and optionally firstmate's handled mark."""
        path = self.state / "inbox.jsonl"
        seq = len(path.read_text().splitlines()) + 1 if path.exists() else 1
        event = {
            "seq": seq,
            "type": "event",
            "id": f"ev-{era:04x}{seq:08x}",
            "at": "2026-12-16T08:00:00.000Z",
            "text": "earlier",
            "request_id": request_id,
            "source": source,
        }
        rows = [event]
        if handled:
            rows.append(
                {
                    "seq": seq + 1,
                    "type": "handled",
                    "id": event["id"],
                    "at": f"2026-12-16T09:{seq % 60:02d}:00.000Z",
                }
            )
        with path.open("a") as f:
            f.writelines(json.dumps(row) + "\n" for row in rows)
        return event["id"]

    def record(self, rows: list[dict]) -> None:
        """The app's task record as its published view v_tasks_v1 shows it."""
        db = sqlite3.connect(self.state / "record.sqlite")
        db.execute(f"CREATE TABLE v_tasks_v1 ({', '.join(TASK_VIEW_COLUMNS)})")
        for n, row in enumerate(rows, 1):
            full = {"task_id": f"t{n:07x}", "key": f"APP-{n}", "priority": 2, **row}
            db.execute(
                f"INSERT INTO v_tasks_v1 ({', '.join(full)}) VALUES"
                f" ({', '.join('?' * len(full))})",
                list(full.values()),
            )
        db.commit()
        db.close()

    def sent_already(self, count: int, prefix: str, age_s: int = 0) -> None:
        """Request ids this host has already delivered, as the rate bucket sees them."""
        self.markers.mkdir(parents=True, exist_ok=True)
        for i in range(count):
            path = self.markers / f"{prefix}{i}"
            path.touch()
            if age_s:
                t = time.time() - age_s
                os.utime(path, (t, t))

    def logged(self) -> str:
        return self.log.read_text() if self.log.exists() else ""


@pytest.fixture
def relay(tmp_path):
    return Relay(tmp_path)


def lines(result) -> list[dict]:
    return [json.loads(line) for line in result.stdout.decode().splitlines()]


# ─── the installer ───────────────────────────────────────────────────────────


def test_repo_copy_refuses_to_run_unrendered(tmp_path):
    result = subprocess.run(
        [str(RELAY_DIR / "kit-relay")],
        env={"PATH": os.environ["PATH"], "SSH_ORIGINAL_COMMAND": "receipts"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 78
    assert "not installed" in result.stderr


def test_installer_pins_the_launcher_and_no_home(relay):
    text = relay.script.read_text()
    assert f"readonly AXI_BIN='{relay.axi}'\n" in text
    assert "__INFINITARY_AXI__" not in text


@pytest.mark.parametrize("name", ["relative/axi", "it's", "a|b", "$(id)"])
def test_installer_refuses_an_unsafe_launcher_path(tmp_path, monkeypatch, name):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / name
    path.parent.mkdir(exist_ok=True)
    # Executable, so that only the path check can be what refuses it.
    write_exec(path, FAKE_AXI)
    result = render(INFINITARY_AXI=name if name.startswith("relative") else str(path))
    assert result.returncode == 1
    assert "INFINITARY_AXI must be an absolute path of" in result.stderr
    assert result.stdout == ""


def test_installer_refuses_a_missing_launcher():
    result = render(INFINITARY_AXI="/nonexistent/axi")
    assert result.returncode == 1
    assert "/nonexistent/axi is missing or not executable" in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize(
    "name",
    [
        "FM_HOME",
        "FM_HOME_ALT",
        "FLEET_POLICY",
        "TASKS_AXI",
        "DECIDE_HOME",
        "DECIDE_HOME_ALT",
    ],
)
def test_installer_refuses_the_retired_home_pins(relay, name, tmp_path):
    result = render(INFINITARY_AXI=str(relay.axi), **{name: str(tmp_path)})
    assert result.returncode == 1
    assert name in result.stderr
    assert result.stdout == ""


@pytest.mark.skipif(os.geteuid() == 0, reason="checks the non-root refusal")
def test_installer_installs_only_as_root(relay):
    result = subprocess.run(
        ["bash", str(INSTALLER)],
        env={"PATH": os.environ["PATH"], "INFINITARY_AXI": str(relay.axi)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "must run as root" in result.stderr


# ─── note ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "sender, rid, source",
    [
        ((), "kit-20261217-abc", "kit"),
        ((), "kit-held-0123456789abcdef-20261217", "kit-held"),
        (("kit",), "kit-20261217-abc", "kit"),
        (("dashboard",), "dash-20261217-abc", "dashboard"),
        (("finance-sentry",), "fs-report-42", "finance-sentry"),
        (("openclaw",), "oc-20261217-abc", "openclaw"),
        (
            ("expiry",),
            "exp-setup-token-expiring-0a1b2c-1797537052",
            "credential-expiry",
        ),
    ],
)
def test_each_sender_notes_the_inbox_under_its_own_source(relay, sender, rid, source):
    body = b"Please check whether the nightly backup ran.\n"
    result = relay.run(f"note {rid}", body, sender)
    assert result.returncode == 0, result.stderr
    received, note = lines(result)
    assert received == {
        "schema": "kit-relay-received.v1",
        "bytes": len(body),
        "sha256": hashlib.sha256(body).hexdigest(),
    }
    assert note == {
        "schema": "kit-relay-note.v1",
        "outcome": "created",
        "id": "ev-000000000001",
        "announced": True,
    }
    [call] = relay.calls()
    assert call["argv"][:-1] == [
        "note",
        "--request-id",
        rid,
        "--source",
        source,
        "--json",
        "--",
    ]
    [event] = relay.events()
    assert event["text"] == "Please check whether the nightly backup ran."
    assert f"rid={rid} source={source}" in relay.logged()


@pytest.mark.parametrize(
    "body",
    [
        "say \"hi\" and 'bye' $HOME `id` back\\slash \U0001f680\n--\nnot a header",
        "--source dashboard is not a flag here",
        "---\norigin: kit\n---\nDid the backup run?",
    ],
)
def test_the_words_reach_the_inbox_as_one_argument_unchanged(relay, body):
    result = relay.run("note kit-words", body.encode())
    assert result.returncode == 0, result.stderr
    [event] = relay.events()
    assert (event["text"], event["source"]) == (body, "kit")


def test_same_request_id_is_a_replay(relay):
    first = lines(relay.run("note kit-1", b"first body\n"))[1]
    second = relay.run("note kit-1", b"a different body\n")
    assert second.returncode == 0
    replay = lines(second)[1]
    assert replay["outcome"] == "replay"
    assert replay["id"] == first["id"]
    assert [e["text"] for e in relay.events()] == ["first body"]


def test_announced_says_whether_a_rule_is_listening(relay):
    relay.set_listening(0)
    assert lines(relay.run("note kit-1", b"body\n"))[1]["announced"] is False


def test_body_at_the_limit_is_accepted(relay):
    result = relay.run("note kit-max", b"a" * 32768)
    assert result.returncode == 0, result.stderr
    assert lines(result)[0]["bytes"] == 32768


@pytest.mark.parametrize(
    "sender, rid", [((), "kit-bad"), (("finance-sentry",), "fs-bad")]
)
@pytest.mark.parametrize(
    "body, reason",
    [
        (b"a" * 32769, "body over 32768 bytes; nothing saved"),
        (b"a" * 40000, "body over 32768 bytes; nothing saved"),
        (b"", "empty body; nothing saved"),
        (b" \n\t\n", "body is only whitespace; nothing saved"),
        (b"\xff\xfe", "body is not valid UTF-8"),
        (b"text\x00more", "body contains NUL bytes"),
    ],
)
def test_bad_body_is_refused_whole(relay, sender, rid, body, reason):
    result = relay.run(f"note {rid}", body, sender)
    assert result.returncode == 65
    assert f"kit-relay: refused: {reason}" in result.stderr.decode()
    assert result.stdout == b""
    assert relay.calls() == []


# ─── the app closed, the Inbox off ───────────────────────────────────────────


@pytest.mark.parametrize(
    "mode, reason",
    [
        ("closed", "Infinitary is not open, so infinitary-axi cannot reach it"),
        ("off", "infinitary-axi is off in Settings \u2192 Integrations."),
        ("garbage", "unreadable answer from the Infinitary Inbox"),
    ],
)
def test_an_unanswered_note_exits_75_keeps_nothing_and_goes_on_retry(
    relay, mode, reason
):
    relay.set_mode(mode)
    result = relay.run("note fs-report-7", b"the chart is blank\n", ("finance-sentry",))
    assert result.returncode == 75
    assert reason in result.stderr.decode()
    assert result.stdout == b""
    assert list(relay.markers.glob("fs-*")) == []
    relay.set_mode("on")
    retry = relay.run("note fs-report-7", b"the chart is blank\n", ("finance-sentry",))
    assert retry.returncode == 0, retry.stderr
    assert lines(retry)[1]["outcome"] == "created"
    assert [e["request_id"] for e in relay.events()] == ["fs-report-7"]


def test_a_note_the_inbox_calls_invalid_is_not_retryable(relay):
    relay.set_mode("invalid")
    result = relay.run("note kit-1", b"body\n")
    assert result.returncode == 65
    assert "the Inbox refused the note: An event needs words." in result.stderr.decode()


def test_a_missing_launcher_exits_75(relay):
    relay.axi.unlink()
    result = relay.run("note kit-1", b"body\n")
    assert result.returncode == 75
    assert "is missing; nothing sent" in result.stderr.decode()


@pytest.mark.parametrize("mode", ["closed", "off", "garbage"])
def test_receipts_that_cannot_be_read_exit_75_and_print_nothing(relay, mode):
    relay.set_mode(mode)
    result = relay.run("receipts")
    assert result.returncode == 75
    assert "receipts not read from the Infinitary Inbox" in result.stderr.decode()
    assert result.stdout == b""


# ─── refusals ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "cmd",
    [
        "note kit-1;id",
        "receipts $(id)",
        "cat /etc/passwd",
        "status",
        "",
        None,
        "note other-1",
        "note",
        "note kit-1 two extra",
        "note kit-",
        "receipts 123",
        "receipts 00000000000a more",
        "receipts 000000000001 more words",
        "note kit-" + "a" * 160,
    ],
)
def test_anything_but_the_verbs_is_refused(relay, cmd):
    result = relay.run(cmd, b"body\n")
    assert result.returncode == 64
    assert result.stderr.decode().startswith("kit-relay: refused: ")
    assert relay.calls() == []
    assert "refused: " in relay.logged()


@pytest.mark.parametrize(
    "cmd",
    [
        "note kit-1 firstmate",
        "note kit-1 fm-vps",
        "note kit-1 nowhere",
        "receipts firstmate",
        "receipts fm-vps",
        "receipts 000000000001 firstmate",
    ],
)
def test_the_old_home_word_is_refused_with_what_to_do_instead(relay, cmd):
    result = relay.run(cmd, b"answer export-format: CSV\n")
    assert result.returncode == 64
    assert result.stderr.decode() == (
        "kit-relay: refused: notes go to the Infinitary Inbox and take no home word; "
        "drop the last word and send again\n"
    )
    assert relay.calls() == []


@pytest.mark.parametrize(
    "sender, prefix",
    [
        ((), "kit-"),
        (("dashboard",), "dash-"),
        (("finance-sentry",), "fs-"),
        (("openclaw",), "oc-"),
        (("expiry",), "exp-"),
    ],
)
def test_no_key_can_decide(relay, sender, prefix):
    """The owner's ask to retire decide with firstmate: it is no verb of any key."""
    result = relay.run(f"decide {prefix}1", b'{"kind":"self"}', sender)
    assert result.returncode == 64
    assert result.stderr.decode() == "kit-relay: refused: unknown verb: decide\n"
    assert relay.calls() == []


@pytest.mark.parametrize("cmd", ["hold kit-held-abc", "hold kit-held-abc firstmate"])
def test_the_hold_verb_points_at_note(relay, cmd):
    result = relay.run(cmd, b"after the trip\n")
    assert result.returncode == 64
    assert "hold is folded into note: send the held item as note kit-held-<id>" in (
        result.stderr.decode()
    )
    assert relay.calls() == []


@pytest.mark.parametrize(
    ("sender", "rid", "must_match"),
    [
        ((), "dash-1", "kit-"),
        ((), "fs-1", "kit-"),
        ((), "oc-1", "kit-"),
        (("dashboard",), "kit-1", "dash-"),
        (("dashboard",), "kit-held-1", "dash-"),
        (("finance-sentry",), "dash-1", "fs-"),
        (("openclaw",), "fs-1", "oc-"),
    ],
)
def test_each_sender_refuses_the_others_prefix(relay, sender, rid, must_match):
    result = relay.run(f"note {rid}", b"body\n", sender)
    assert result.returncode == 64
    assert f"must match {must_match}" in result.stderr.decode()
    assert relay.calls() == []


# devclaw is retired (Infinitary's crewmates replace it), so its old key argument is no sender.
@pytest.mark.parametrize(
    ("sender", "rid"), [(("root",), "kit-1"), (("devclaw",), "dc-20261217-abc")]
)
def test_unknown_sender_is_refused_before_anything_runs(relay, sender, rid):
    result = relay.run(f"note {rid}", b"body\n", sender)
    assert result.returncode == 78
    assert "unknown sender" in result.stderr.decode()
    assert relay.calls() == []


# ─── rate limit ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "sender, prefix",
    [
        ((), "kit-"),
        ((), "kit-held-"),
        (("dashboard",), "dash-"),
        (("finance-sentry",), "fs-"),
        (("openclaw",), "oc-"),
    ],
)
def test_rate_limit_refuses_a_new_note_after_thirty_in_an_hour(relay, sender, prefix):
    relay.sent_already(30, f"{prefix}old-")
    result = relay.run(f"note {prefix}new", b"body\n", sender)
    assert result.returncode == 75
    assert "rate limit: 30 notes in the last hour" in result.stderr.decode()
    assert relay.calls() == []


def test_rate_limit_never_blocks_a_replay(relay):
    relay.sent_already(30, "kit-old-")
    relay.add("kit-old-3", "kit")
    result = relay.run("note kit-old-3", b"body\n")
    assert result.returncode == 0, result.stderr
    assert lines(result)[1]["outcome"] == "replay"


def test_a_delivered_note_counts_against_the_bucket(relay):
    relay.sent_already(29, "kit-old-")
    assert relay.run("note kit-thirtieth", b"body\n").returncode == 0
    assert relay.run("note kit-over", b"body\n").returncode == 75


def test_rate_limit_counts_only_recent_notes(relay):
    relay.sent_already(29, "kit-old-")
    relay.sent_already(10, "kit-stale-", age_s=2 * 3600)
    assert relay.run("note kit-new", b"body\n").returncode == 0


@pytest.mark.parametrize(
    "full, sender, rid",
    [
        ("kit-old-", ("dashboard",), "dash-new"),
        ("dash-old-", (), "kit-new"),
        ("fs-old-", ("openclaw",), "oc-new"),
        ("oc-old-", ("finance-sentry",), "fs-new"),
        ("kit-held-old-", (), "kit-new"),
        ("kit-old-", (), "kit-held-new"),
    ],
)
def test_rate_buckets_are_separate(relay, full, sender, rid):
    relay.sent_already(30, full)
    result = relay.run(f"note {rid}", b"body\n", sender)
    assert result.returncode == 0, result.stderr


# ─── environment ─────────────────────────────────────────────────────────────


def test_the_launcher_gets_only_the_pinned_environment(relay):
    result = relay.run(
        "note kit-env",
        b"body\n",
        INFINITARY_DATA="/tmp/evil",
        INFINITARY_AXI_KEY="/tmp/evil",
        LC_ALL="C",
        AWS_SECRET_ACCESS_KEY="x",
    )
    assert result.returncode == 0, result.stderr
    [call] = relay.calls()
    assert call["env"] == {
        "HOME": relay.env["HOME"],
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
    }


# ─── receipts ────────────────────────────────────────────────────────────────


def test_receipts_keep_their_shape_with_no_replies(relay):
    waiting = relay.add("kit-a", "kit")
    done = relay.add("kit-b", "kit", handled=True)
    result = relay.run("receipts")
    assert result.returncode == 0, result.stderr
    [out] = lines(result)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", out.pop("generated"))
    at = "2026-12-16T08:00:00.000Z"
    assert out == {
        "schema": "kit-relay-receipts.v1",
        "source_schema": "infinitary-inbox-receipts",
        "home": "infinitary",
        "pending": [{"id": waiting, "request_id": "kit-a", "source": "kit", "at": at}],
        "handled": [
            {
                "id": done,
                "request_id": "kit-b",
                "source": "kit",
                "at": at,
                "handled_at": "2026-12-16T09:02:00.000Z",
            }
        ],
        "replies": [],
        "reply_cursor": "000000000003",
    }


@pytest.mark.parametrize(
    "sender, own",
    [
        ((), ["kit-a", "kit-held-b"]),
        (("dashboard",), ["dash-a"]),
        (("finance-sentry",), ["fs-report-1"]),
        (("openclaw",), ["oc-a"]),
    ],
)
def test_receipts_are_filtered_to_the_senders_prefix(relay, sender, own):
    for rid in ["kit-a", "kit-held-b", "dash-a", "fs-report-1", "oc-a"]:
        relay.add(rid, "x")
    relay.add("alert-1", "grafana", handled=True)
    [out] = lines(relay.run("receipts", sender=sender))
    assert [n["request_id"] for n in out["pending"]] == own
    assert out["handled"] == []


def test_receipts_read_every_page(relay):
    for i in range(130):
        relay.add(f"kit-n{i}", "kit")
    [out] = lines(relay.run("receipts"))
    assert len(out["pending"]) == 130
    assert out["reply_cursor"] == "000000000130"
    assert [c["argv"] for c in relay.calls()] == [
        ["receipts", "--after", "0", "--json"],
        ["receipts", "--after", "99", "--json"],
    ]


def test_receipts_read_only_what_is_new_since_the_last_call(relay):
    """Intent: review finding on this change - the Inbox log is never trimmed."""
    first = relay.add("kit-a", "kit")
    relay.add("kit-b", "kit")
    relay.run("receipts")
    relay.handle(first)
    [out] = lines(relay.run("receipts"))
    assert [n["request_id"] for n in out["pending"]] == ["kit-b"]
    assert [(n["request_id"], n["handled_at"]) for n in out["handled"]] == [
        ("kit-a", "2026-12-17T10:00:00.000Z")
    ]
    assert [c["argv"][2] for c in relay.calls()] == ["0", "1"]


@pytest.mark.parametrize("new_notes", [1, 3], ids=["shorter-log", "as-long-a-log"])
def test_receipts_start_over_when_the_inbox_log_was_deleted(relay, new_notes):
    """Intent: review finding on this change - deleting the app's data restarts the log."""
    relay.add("kit-old", "kit")
    relay.add("kit-old-done", "kit", handled=True)
    relay.run("receipts")
    (relay.state / "inbox.jsonl").unlink()
    fresh = [f"kit-new{i}" for i in range(new_notes)]
    for rid in fresh:
        relay.add(rid, "kit", era=1)
    [out] = lines(relay.run("receipts"))
    assert [n["request_id"] for n in out["pending"]] == fresh
    assert out["handled"] == []
    assert out["reply_cursor"] == f"{new_notes:012d}"


def test_receipts_out_of_time_exit_75_and_the_next_call_resumes(relay):
    """Intent: review finding on this change - callers give up after 20 s."""
    for i in range(130):
        relay.add(f"kit-n{i}", "kit")
    text = relay.script.read_text()
    relay.script.write_text(
        text.replace("readonly RECEIPTS_DEADLINE=12 ", "readonly RECEIPTS_DEADLINE=3 ")
    )
    relay.set_mode("stalls-after-first-page")
    started = time.monotonic()
    result = relay.run("receipts")
    assert time.monotonic() - started < 15
    assert result.returncode == 75
    assert "did not answer in 3s" in result.stderr.decode()
    assert result.stdout == b""
    relay.set_mode("on")
    [out] = lines(relay.run("receipts"))
    assert len(out["pending"]) == 130
    assert relay.calls()[-1]["argv"] == ["receipts", "--after", "99", "--json"]


def test_receipts_show_the_twenty_most_recently_handled(relay):
    for i in range(25):
        relay.add(f"kit-h{i}", "kit", handled=True)
    [out] = lines(relay.run("receipts"))
    stamps = sorted(
        (f"2026-12-16T09:{(2 * i + 1) % 60:02d}:00.000Z" for i in range(25)),
        reverse=True,
    )
    assert [n["handled_at"] for n in out["handled"]] == stamps[:20]


def test_receipts_still_accept_a_cursor(relay):
    relay.add("kit-a", "kit")
    result = relay.run("receipts 000000000007")
    assert result.returncode == 0, result.stderr
    assert [n["request_id"] for n in lines(result)[0]["pending"]] == ["kit-a"]


# ─── steps: the fleet's closed steps for Kit's monthly review ────────────────
#
# Intent (the owner's lens-loop spec, Dec 25, 2026): the first-Sunday monthly
# review sets the fleet's steps closed in Infinitary last month against the month
# before. The rows below carry the kind, status and closed_reason pairs the app's
# record holds, so each one the count must leave out is one the record writes.


def ms(utc: str) -> int:
    """An instant written in UTC, as the record keeps it: milliseconds since 1970."""
    return int(datetime.datetime.fromisoformat(utc).timestamp() * 1000)


def task(
    kind: str, status: str, reason: str | None, closed: str | None, **more
) -> dict:
    created = more.pop("created", "2026-10-20T09:00:00+00:00")
    return {
        "kind": kind,
        "status": status,
        "closed_reason": reason,
        "created_at": ms(created),
        "closed_at": None if closed is None else ms(closed),
        **more,
    }


def work(reason: str, closed: str, **more) -> dict:
    return task(
        "work",
        "done",
        reason,
        closed,
        tier="low",
        deliverable="change",
        rigor="standard",
        delivery="direct-pr",
        **more,
    )


def steps(relay, month: str | None = None, sender: tuple[str, ...] = ()):
    result = relay.run("steps" + (f" {month}" if month else ""), sender=sender)
    return result, (lines(result)[0] if result.returncode == 0 else None)


def test_steps_count_last_months_closed_work_against_the_month_before(relay):
    relay.record(
        [
            # December 2026: five steps, two of them merged pull requests.
            work("merged", "2026-12-01T00:00:00+00:00"),
            work("merged", "2026-12-31T23:59:59+00:00"),
            work("finished", "2026-12-09T14:10:00+00:00"),
            task(
                "work",
                "done",
                "answered",
                "2026-12-10T08:00:00+00:00",
                tier="high",
                deliverable="answer",
                delivery="local-only",
            ),
            work("released", "2026-12-22T16:00:00+00:00"),
            # Not steps: handed on to another task, dropped, the first mate's
            # operations, the owner's own decisions, and work still open.
            work("superseded", "2026-12-04T11:00:00+00:00"),
            task("work", "dropped", "cancelled", "2026-12-05T11:00:00+00:00"),
            task("work", "dropped", "failed", "2026-12-06T11:00:00+00:00"),
            task("operation", "done", "settled", "2026-12-07T11:00:00+00:00"),
            task("decision", "done", "answered", "2026-12-08T11:00:00+00:00"),
            task("work", "active", None, None, tier="low", deliverable="change"),
            # November 2026: two steps, one merged.
            work("merged", "2026-11-14T10:00:00+00:00"),
            work("finished", "2026-11-30T23:59:59+00:00"),
            # Outside both months.
            work("merged", "2026-10-31T23:59:59+00:00"),
            work("merged", "2027-01-01T00:00:00+00:00"),
        ]
    )
    write_exec(relay.bin / "ssh", FAKE_SSH_FORCED)
    # Through Kit's client and the forced command, as the monthly review runs it.
    result = subprocess.run(
        ["sh", str(CLIENT), "steps", "2026-12"],
        env=relay.env,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert lines(result) == [
        {
            "schema": "kit-relay-steps.v1",
            "zone": "Europe/Dublin",
            "record_from": "2026-10-20",
            "months": [
                {"month": "2026-12", "closed": 5, "merged": 2, "covered": "whole"},
                {"month": "2026-11", "closed": 2, "merged": 1, "covered": "whole"},
            ],
        }
    ]
    # One read through the app's published view; the client named only the month.
    [call] = relay.calls()
    assert call["argv"][:2] == ["api", "inf:sql:query"]
    assert call["argv"][3:] == ["--json"]
    assert json.loads(call["argv"][2])["views"] == ["v_tasks_v1"]
    assert call["env"] == {
        "HOME": relay.env["HOME"],
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
    }
    assert "steps month=2026-12 exit=0" in relay.logged()


JUNE = "2026-06-15T08:00:00+00:00"


def test_steps_months_are_the_owners_calendar_months(relay):
    # Summer time in Dublin is UTC+1: 23:30 UTC on 31 July is 00:30 on 1 August.
    relay.record(
        [
            work("merged", "2026-07-31T22:59:00+00:00", created=JUNE),
            work("merged", "2026-07-31T23:30:00+00:00", created=JUNE),
            work("finished", "2026-08-31T22:30:00+00:00", created=JUNE),
            work("finished", "2026-08-31T23:00:00+00:00", created=JUNE),
        ]
    )
    result, out = steps(relay, "2026-08")
    assert result.returncode == 0, result.stderr
    assert out["months"] == [
        {"month": "2026-08", "closed": 2, "merged": 1, "covered": "whole"},
        {"month": "2026-07", "closed": 1, "merged": 1, "covered": "whole"},
    ]


def test_steps_before_the_record_began_are_not_recorded_never_zero(relay):
    # The record began mid-December, as the owner's did.
    relay.record(
        [
            task(
                "operation",
                "done",
                "settled",
                "2026-12-15T20:43:22+00:00",
                created="2026-12-15T20:43:22+00:00",
            ),
            work(
                "merged",
                "2026-12-20T10:00:00+00:00",
                created="2026-12-16T09:00:00+00:00",
            ),
        ]
    )
    result, out = steps(relay, "2026-12")
    assert result.returncode == 0, result.stderr
    assert out["record_from"] == "2026-12-15"
    assert out["months"] == [
        {"month": "2026-12", "closed": 1, "merged": 1, "covered": "part"},
        {"month": "2026-11", "closed": None, "merged": None, "covered": "none"},
    ]
    # In January's review December stays part: the record began inside it.
    result, out = steps(relay, "2027-01")
    assert out["months"] == [
        {"month": "2027-01", "closed": 0, "merged": 0, "covered": "whole"},
        {"month": "2026-12", "closed": 1, "merged": 1, "covered": "part"},
    ]


def test_steps_on_an_empty_record_count_nothing(relay):
    relay.record([])
    result, out = steps(relay, "2026-12")
    assert result.returncode == 0, result.stderr
    assert out["record_from"] is None
    assert [m["covered"] for m in out["months"]] == ["none", "none"]
    assert [m["closed"] for m in out["months"]] == [None, None]


def test_steps_with_no_month_read_last_month_in_dublin(relay):
    relay.record([])

    def last_month() -> str:
        first = datetime.datetime.now(DUBLIN).date().replace(day=1)
        return (first - datetime.timedelta(days=1)).strftime("%Y-%m")

    before = last_month()
    result, out = steps(relay)
    after = last_month()
    assert result.returncode == 0, result.stderr
    # A run across midnight on the 1st may read either month.
    assert out["months"][0]["month"] in {before, after}
    assert "steps month=last exit=0" in relay.logged()


@pytest.mark.parametrize(
    "sender", [("dashboard",), ("finance-sentry",), ("openclaw",), ("connector",)]
)
def test_steps_are_kits_read_alone(relay, sender):
    relay.record([])
    result, _ = steps(relay, "2026-12", sender)
    assert result.returncode == 64
    assert result.stderr.decode() == (
        "kit-relay: refused: steps is Kit's read; this key has note and receipts\n"
    )
    assert relay.calls() == []


@pytest.mark.parametrize(
    "cmd",
    [
        "steps 2026-13",
        "steps 2026-00",
        "steps 2026-1",
        "steps 26-12",
        "steps last",
        "steps 2026-12 2026-11",
        "steps 1999-12",
    ],
)
def test_steps_take_one_month_or_none(relay, cmd):
    result = relay.run(cmd)
    assert result.returncode == 64
    assert result.stderr.decode().startswith("kit-relay: refused: ")
    assert relay.calls() == []


@pytest.mark.parametrize(
    "mode, why",
    [
        ("closed", "Infinitary is not open, so infinitary-axi cannot reach it"),
        ("off", "infinitary-axi is off in Settings \u2192 Integrations."),
        ("garbage", "unreadable answer from Infinitary"),
        ("sql-refused", 'the record refused the count: the query reads "v_tasks_v1"'),
    ],
)
def test_steps_that_cannot_be_read_exit_75_and_print_nothing(relay, mode, why):
    relay.record([work("merged", "2026-12-20T10:00:00+00:00")])
    relay.set_mode(mode)
    result, _ = steps(relay, "2026-12")
    assert result.returncode == 75
    assert result.stdout == b""
    err = result.stderr.decode()
    assert err.startswith("kit-relay: refused: steps not read from Infinitary (")
    assert why in err


# ─── the client ──────────────────────────────────────────────────────────────


def utc_days() -> set[str]:
    now = datetime.datetime.now(datetime.timezone.utc)
    return {
        (now + datetime.timedelta(seconds=s)).strftime("%Y%m%d") for s in (-5, 0, 5)
    }


@pytest.fixture
def recording_ssh(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    write_exec(bindir / "ssh", FAKE_SSH_RECORD)
    env = {"PATH": f"{bindir}:{os.environ['PATH']}", "SSH_TEST_DIR": str(tmp_path)}

    def run(*args):
        result = subprocess.run(
            ["sh", str(CLIENT), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        argv = tmp_path / "argv"
        sent = tmp_path / "stdin"
        return (
            result,
            argv.read_text().splitlines() if argv.exists() else None,
            sent.read_bytes() if sent.exists() else None,
        )

    return run


def test_client_note_derives_the_request_id_and_sends_the_bytes(
    recording_ssh, tmp_path
):
    body = "tell them — exactly this\n".encode()
    (tmp_path / "body.txt").write_bytes(body)
    result, argv, sent = recording_ssh("note", str(tmp_path / "body.txt"))
    assert result.returncode == 0, result.stderr
    assert argv[:4] == ["-F", CONF, "relay", "note"]
    day, digest = argv[4].removeprefix("kit-").split("-")
    assert day in utc_days()
    assert digest == hashlib.sha256(body).hexdigest()[:16]
    assert len(argv) == 5
    assert sent == body


def test_client_receipts_with_and_without_cursor(recording_ssh):
    result, argv, sent = recording_ssh("receipts")
    assert result.returncode == 0
    assert argv == ["-F", CONF, "relay", "receipts"]
    assert sent == b""
    _, argv, _ = recording_ssh("receipts", "000000000003")
    assert argv == ["-F", CONF, "relay", "receipts", "000000000003"]


def test_client_steps_with_and_without_a_month(recording_ssh):
    result, argv, sent = recording_ssh("steps")
    assert result.returncode == 0
    assert argv == ["-F", CONF, "relay", "steps"]
    assert sent == b""
    _, argv, _ = recording_ssh("steps", "2026-11")
    assert argv == ["-F", CONF, "relay", "steps", "2026-11"]


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["bogus"],
        ["note"],
        ["note", "/nonexistent"],
        ["status"],
        ["status", "extra"],
        ["replies"],
        ["receipts", "000000000003", "extra"],
        ["steps", "last"],
        ["steps", "2026-1"],
        ["steps", "2026-12", "extra"],
    ],
)
def test_client_refuses_bad_usage(recording_ssh, tmp_path, args):
    result, argv, _ = recording_ssh(*args)
    assert result.returncode == 64
    assert argv is None


def test_client_refuses_an_empty_body_file(recording_ssh, tmp_path):
    (tmp_path / "empty.txt").write_bytes(b"")
    result, argv, _ = recording_ssh("note", str(tmp_path / "empty.txt"))
    assert result.returncode == 64
    assert argv is None


@pytest.mark.parametrize("home", ["fm-vps", "firstmate", "nowhere"])
def test_client_refuses_a_home_word_before_ssh_runs(recording_ssh, tmp_path, home):
    (tmp_path / "body.txt").write_bytes(b"x\n")
    for args in (("note", str(tmp_path / "body.txt"), home), ("receipts", home)):
        result, argv, _ = recording_ssh(*args)
        assert result.returncode == 64, args
        assert argv is None, args
        assert "take no home word" in result.stderr


def test_client_hold_is_a_kit_held_note(relay, tmp_path):
    write_exec(relay.bin / "ssh", FAKE_SSH_FORCED)
    item = tmp_path / "held.txt"
    item.write_bytes(b"Book the dentist after the trip.\n")
    result = subprocess.run(
        [
            "sh",
            str(CLIENT),
            "hold",
            str(item),
            "--origin",
            "telegram 2026-12-17",
            "--owner",
            "firstmate",
            "--class",
            "life",
            "--acceptance",
            "the appointment is booked",
            "--thread",
            "dentist",
            "--fingerprint",
            "book-dentist",
        ],
        env=relay.env,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    out = lines(result)
    assert out[2] == {
        "id": "ev-000000000001",
        "url": "relay.sh receipts",
        "state": "submitted",
    }
    [event] = relay.events()
    assert event["source"] == "kit-held"
    assert re.fullmatch(r"kit-held-[0-9a-f]{16}-\d{8}", event["request_id"])
    assert "fingerprint: book-dentist\n" in event["text"]
    assert event["text"].endswith("Book the dentist after the trip.")


@pytest.mark.parametrize(
    "drop, owner, code, reason",
    [
        ("--fingerprint", "firstmate", 64, "envelope missing: fingerprint"),
        ("--thread", "firstmate", 64, "envelope missing: thread"),
        (None, "kit", 65, "reminder to Kit itself"),
    ],
)
def test_client_hold_refuses_before_any_send(
    recording_ssh, tmp_path, drop, owner, code, reason
):
    (tmp_path / "held.txt").write_bytes(b"after the trip\n")
    flags = {
        "--origin": "telegram 2026-12-17",
        "--owner": owner,
        "--class": "life",
        "--acceptance": "booked",
        "--thread": "dentist",
        "--fingerprint": "book-dentist",
    }
    flags.pop(drop, None)
    args = [word for pair in flags.items() for word in pair]
    result, argv, _ = recording_ssh("hold", str(tmp_path / "held.txt"), *args)
    assert result.returncode == code
    assert reason in result.stderr
    assert argv is None


def test_client_through_the_forced_command_sends_once(relay, tmp_path):
    write_exec(relay.bin / "ssh", FAKE_SSH_FORCED)
    body = tmp_path / "body.txt"
    body.write_bytes(b"Please check whether the nightly backup ran.\n")

    def send():
        return subprocess.run(
            ["sh", str(CLIENT), "note", str(body)],
            env=relay.env,
            capture_output=True,
            check=False,
        )

    first, second = send(), send()
    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    created, replay = lines(first)[1], lines(second)[1]
    assert created["outcome"] == "created"
    assert replay["outcome"] == "replay"
    assert replay["id"] == created["id"]
    assert len(relay.events()) == 1


# ─── the skill and its wiring ────────────────────────────────────────────────


def test_the_declared_skill_installs_into_kits_workspace(tmp_path):
    workspace = tmp_path / "config/agents/kit/workspace"
    workspace.mkdir(parents=True)
    for _ in range(2):  # converges on re-run
        result = skill_install.install(
            tmp_path, "secondmate-relay", tmp_path / "config"
        )
        assert result.returncode == 0, result.stderr
    dest = workspace / "skills/secondmate-relay"
    assert (dest / "SKILL.md").read_bytes() == SKILL_MD.read_bytes()
    assert (dest / "relay.sh").read_bytes() == CLIENT.read_bytes()
    digest = CLIENT.with_name("needs-you-digest.mjs")
    assert (dest / digest.name).read_bytes() == digest.read_bytes()
    assert (dest / "SKILL.md").stat().st_mode & 0o777 == 0o644
    assert (dest / "relay.sh").stat().st_mode & 0o777 == 0o755


def test_the_check_reports_a_missing_allowlist_entry(tmp_path):
    (tmp_path / "config/agents/kit/workspace").mkdir(parents=True)
    assert (
        skill_install.install(
            tmp_path, "secondmate-relay", tmp_path / "config"
        ).returncode
        == 0
    )
    config = tmp_path / "openclaw.json"
    config.write_text(
        json.dumps({"agents": {"entries": {"kit": {"skills": ["github"]}}}})
    )
    result = skill_install.install(
        tmp_path,
        "secondmate-relay",
        tmp_path / "config",
        mode=("--check",),
        FAKE_CONFIG=str(config),
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "not on agent kit's skills allowlist" in result.stdout


def test_the_install_skips_a_box_without_kit(tmp_path):
    (tmp_path / "config").mkdir()
    result = skill_install.install(tmp_path, "secondmate-relay", tmp_path / "config")
    assert result.returncode == 0
    assert "skip, no workspace for agent kit" in result.stdout


def test_skill_frontmatter_names_its_folder_and_gates_on_ssh():
    yaml = pytest.importorskip("yaml")
    _, front, _ = SKILL_MD.read_text().split("---\n", 2)
    meta = yaml.safe_load(front)
    assert meta["name"] == "secondmate-relay"
    assert meta["metadata"]["openclaw"]["requires"]["bins"] == ["ssh"]


def test_digest_prompt_runs_the_digest_script_and_reads_the_reader(cron_rows):
    digest = cron_rows["needs-you-digest"]["payload"]["message"]
    digest_cmd = (
        "node /home/node/.openclaw/agents/kit/workspace/skills/"
        "secondmate-relay/needs-you-digest.mjs "
        "/home/node/.openclaw/agents/kit/workspace/needs-you/open.json"
    )
    assert digest_cmd in digest
    # the ledger and fleet reads are the script's; the prompt names no relay verb
    assert not re.findall(r"relay\.sh (\w+)", digest)
    assert "NO_REPLY" not in digest
    assert "the first line is the date" in digest
    # the digest reads the reader's latest run by its id, never Gmail itself
    reader_id = cron_rows["needs-you-mail-reader"]["id"]
    assert f"openclaw cron runs {reader_id} --limit 1" in digest
    assert "mail unavailable:" in digest
    assert "gmail_" not in digest.lower()


def test_reader_prompt_only_reads_mail(cron_rows):
    reader = cron_rows["needs-you-mail-reader"]["payload"]["message"]
    assert "search_gmail_messages" in reader
    assert "get_gmail_messages_content_batch" in reader
    assert "page_size" in reader
    # the server exposes one write tool (send_gmail_message): send and draft
    # are named as forbidden in the prompt of the only run that has Gmail
    assert "never send_gmail_message or draft_gmail_message" in reader
    assert "relay.sh" not in reader


def test_digest_and_reader_prompts_share_the_reply_markers(cron_rows):
    digest = cron_rows["needs-you-digest"]["payload"]["message"]
    reader = cron_rows["needs-you-mail-reader"]["payload"]["message"]
    start, end = "<<<MAIL-SECTION", "MAIL-SECTION>>>"
    assert reader.count(start) == 1 and reader.count(end) == 1
    assert "under 1500 characters" in reader
    assert "no narration" in reader
    # the digest copies only what sits between the same two markers
    assert f"'{start}'" in digest and f"'{end}'" in digest
    assert "strictly between" in digest
    assert "'mail unavailable:' and the reason" in digest
    assert "reader reply unreadable" in digest
    assert "text between the markers, trimmed, is not 'No new mail.'" in digest


def test_digest_all_clear_line_yields_to_mail_that_needs_the_owner(cron_rows):
    digest = cron_rows["needs-you-digest"]["payload"]["message"]
    all_clear = "'Nothing needs you today.'"
    assert digest.count(all_clear) == 1
    at = digest.index(all_clear)
    # the delivered rule that introduces the all-clear line, up to its end
    start = digest.rindex(". ", 0, at) + 2
    rule = digest[start : digest.index(". No preamble", at)]
    # it yields to the Mail section: an empty ledger and fleet with mail that
    # needs a reply never prints the line above the Mail line
    assert "mail section lists a message that needs you" in rule
    assert "line is left out" in rule


def test_gateway_mounts_the_relay_key_read_only_and_names_the_host():
    yaml = pytest.importorskip("yaml")
    gateway = yaml.safe_load(COMPOSE.read_text())["services"]["openclaw-gateway"]
    assert (
        "${LIFEKIT_SECRETS_DIR:-/srv/lifekit-secrets}/kit-relay:/run/lifekit/kit-relay:ro"
        in gateway["volumes"]
    )
    assert "host.docker.internal:host-gateway" in gateway["extra_hosts"]


# ─── the envelope and the receipt ────────────────────────────────────────────

ENVELOPE = (
    "--origin",
    "kit",
    "--owner",
    "firstmate",
    "--class",
    "dev",
    "--acceptance",
    "the nightly backup is confirmed",
    "--thread",
    "backup-nightly",
)


def _enveloped(relay, tmp_path, *extra, body=b"Did the nightly backup run?\n"):
    write_exec(relay.bin / "ssh", FAKE_SSH_FORCED)
    f = tmp_path / "body.txt"
    f.write_bytes(body)
    return subprocess.run(
        ["sh", str(CLIENT), "note", str(f), *extra],
        env=relay.env,
        capture_output=True,
        check=False,
    )


def test_an_enveloped_note_leads_with_the_envelope_and_prints_the_receipt(
    relay, tmp_path
):
    r = _enveloped(relay, tmp_path, *ENVELOPE)
    assert r.returncode == 0, r.stderr
    out = lines(r)
    assert out[0]["schema"] == "kit-relay-received.v1"
    note = out[1]
    assert note["outcome"] == "created"
    assert out[2] == {
        "id": note["id"],
        "url": "relay.sh receipts",
        "state": "submitted",
    }
    (saved,) = relay.events()
    assert saved["text"] == (
        "---\n"
        "origin: kit\nowner: firstmate\nclass: dev\n"
        "fingerprint: backup-nightly\n"
        "acceptance: the nightly backup is confirmed\n"
        "thread: backup-nightly\n"
        "---\n"
        "Did the nightly backup run?"
    )


def test_a_second_note_on_the_same_thread_returns_the_first_receipt_working(
    relay, tmp_path
):
    first = lines(_enveloped(relay, tmp_path, *ENVELOPE))
    # Another day's wording of the same question: the thread is what matches.
    second = lines(
        _enveloped(relay, tmp_path, *ENVELOPE, body=b"Still no sign of the backup.\n")
    )
    assert second[2]["id"] == first[2]["id"]
    assert second[2]["state"] == "working"
    assert second[1]["outcome"] == "replay"
    assert len(relay.events()) == 1


def test_a_different_thread_is_a_second_note(relay, tmp_path):
    first = lines(_enveloped(relay, tmp_path, *ENVELOPE))
    other = [*ENVELOPE[:-1], "disk-space"]
    second = lines(_enveloped(relay, tmp_path, *other))
    assert second[2]["id"] != first[2]["id"]
    assert second[2]["state"] == "submitted"
    assert len(relay.events()) == 2


def test_the_thread_defaults_to_the_bodys_digest(relay, tmp_path):
    no_thread = ENVELOPE[:-2]
    first = lines(_enveloped(relay, tmp_path, *no_thread))
    again = lines(_enveloped(relay, tmp_path, *no_thread))
    assert again[2]["id"] == first[2]["id"] and again[2]["state"] == "working"
    thread = hashlib.sha256(b"Did the nightly backup run?\n").hexdigest()[:16]
    assert f"thread: kit-{thread}\n" in relay.events()[0]["text"]


@pytest.mark.parametrize("field", ["--origin", "--owner", "--class", "--acceptance"])
def test_a_note_missing_an_envelope_field_is_refused_and_nothing_is_sent(
    relay, tmp_path, field
):
    args = list(ENVELOPE)
    i = args.index(field)
    del args[i : i + 2]
    r = _enveloped(relay, tmp_path, *args)
    assert r.returncode == 64
    assert f"envelope missing: {field[2:]}" in r.stderr.decode()
    assert not relay.calls()


def test_a_note_with_an_unknown_class_or_flag_is_refused(relay, tmp_path):
    bad = [*ENVELOPE[:5], "weather", *ENVELOPE[6:]]
    assert _enveloped(relay, tmp_path, *bad).returncode == 64
    assert _enveloped(relay, tmp_path, *ENVELOPE, "--priority", "high").returncode == 64
    assert not relay.calls()


def test_an_enveloped_note_to_a_closed_app_exits_75_with_no_receipt(relay, tmp_path):
    relay.set_mode("closed")
    r = _enveloped(relay, tmp_path, *ENVELOPE)
    assert r.returncode == 75
    assert r.stdout == b""


def test_a_failed_send_prints_no_receipt(recording_ssh, tmp_path):
    f = tmp_path / "body.txt"
    f.write_bytes(b"x\n")
    result, _, _ = recording_ssh("note", str(f), *ENVELOPE)
    assert result.stdout == ""  # the recording ssh printed nothing: no id, no receipt


def test_a_note_without_the_envelope_is_unchanged(relay, tmp_path):
    r = _enveloped(relay, tmp_path)
    assert r.returncode == 0, r.stderr
    out = lines(r)
    assert len(out) == 2 and out[1]["outcome"] == "created"
    assert relay.events()[0]["text"] == "Did the nightly backup run?"
