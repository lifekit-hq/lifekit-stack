"""The Kit relay: the kit-relay forced command, its installer, Kit's relay.sh
client and the skill installer (docs/runbook.md, "Kit's second-mate relay").

kit-relay runs rendered by install-kit-relay.sh --print against a scratch
FM_HOME whose bin/fm-inbox.sh is a stub that records each call. sshd is not
started: SSH_ORIGINAL_COMMAND is set the way sshd sets it for a forced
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
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
RELAY_DIR = REPO / "scripts/kit-relay"
INSTALLER = RELAY_DIR / "install-kit-relay.sh"
CLIENT = REPO / "skills/secondmate-relay/relay.sh"
SKILL_MD = REPO / "skills/secondmate-relay/SKILL.md"
ENSURE = REPO / "scripts/ensure-secondmate-relay.sh"
COMPOSE = REPO / "compose/openclaw/docker-compose.yml"
CONF = "/run/lifekit/kit-relay/ssh_config"

FAKE_INBOX = r"""#!/usr/bin/env python3
import json, os, pathlib, sys
home = pathlib.Path(os.environ["FM_HOME"])
with (home / "calls.jsonl").open("a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "env": dict(os.environ)}) + "\n")
verb = sys.argv[1]
if verb == "note":
    rid = sys.argv[sys.argv.index("--request-id") + 1]
    body = sys.stdin.buffer.read()
    req = home / "state/inbox/.requests"
    req.mkdir(parents=True, exist_ok=True)
    if (req / rid).exists():
        nid, outcome = (req / rid).read_text(), "replay"
    else:
        nid, outcome = "note-%d" % (len(list(req.iterdir())) + 1), "created"
        (req / rid).write_text(nid)
        (home / "state/inbox" / (nid + ".note")).write_bytes(body)
    code = int((home / "note-exit").read_text()) if (home / "note-exit").exists() else 0
    print(json.dumps({"schema": "fm-inbox-note.v1", "outcome": outcome, "id": nid,
                      "request_id": rid, "saved": True, "announced": code == 0}))
    sys.exit(code)
if verb == "receipts":
    sys.stdout.write((home / "receipts.json").read_text())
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

# `curl -fsS` as relay.sh status calls it: record argv, print a body that is
# not valid JSON on purpose (the client must not parse or reformat it), and
# exit with whatever the test asks for.
FAKE_CURL = """#!/bin/sh
printf '%s\\n' "$@" > "$CURL_TEST_DIR/argv"
printf '%s' "$CURL_TEST_BODY"
[ -z "$CURL_TEST_ERR" ] || printf '%s\\n' "$CURL_TEST_ERR" >&2
exit "${CURL_TEST_EXIT:-0}"
"""


def write_exec(path: Path, text: str) -> Path:
    path.write_text(text)
    path.chmod(0o755)
    return path


def render(fm_home: Path, alt: Path | None = None) -> subprocess.CompletedProcess:
    extra = {"FM_HOME_ALT": str(alt)} if alt else {}
    return subprocess.run(
        ["bash", str(INSTALLER), "--print"],
        env={**os.environ, "FM_HOME": str(fm_home), **extra},
        capture_output=True,
        text=True,
        check=False,
    )


class Relay:
    def __init__(self, tmp: Path):
        self.home = tmp / "home"
        (self.home / "bin").mkdir(parents=True)
        (self.home / "state/inbox/.requests").mkdir(parents=True)
        write_exec(self.home / "bin/fm-inbox.sh", FAKE_INBOX)
        # The second home the installer may pin; named "firstmate" on the wire.
        self.main = tmp / "firstmate"
        (self.main / "bin").mkdir(parents=True)
        (self.main / "state/inbox/.requests").mkdir(parents=True)
        write_exec(self.main / "bin/fm-inbox.sh", FAKE_INBOX)
        self.bin = tmp / "bin"
        self.bin.mkdir()
        write_exec(self.bin / "logger", FAKE_LOGGER)
        self.log = tmp / "logger.log"
        rendered = render(self.home, self.main)
        assert rendered.returncode == 0, rendered.stderr
        self.script = write_exec(tmp / "kit-relay", rendered.stdout)
        # The same script rendered with no second home pinned.
        alone = render(self.home)
        assert alone.returncode == 0, alone.stderr
        self.script_alone = write_exec(tmp / "kit-relay-alone", alone.stdout)
        self.env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(tmp),
            "KIT_RELAY_TEST_LOG": str(self.log),
            "KIT_RELAY_SCRIPT": str(self.script),
        }

    def run(
        self,
        cmd: str | None,
        body: bytes = b"",
        sender: tuple[str, ...] = (),
        script: Path | None = None,
        **env,
    ) -> subprocess.CompletedProcess:
        full = {**self.env, **env}
        if cmd is not None:
            full["SSH_ORIGINAL_COMMAND"] = cmd
        return subprocess.run(
            [str(script or self.script), *sender],
            input=body,
            env=full,
            capture_output=True,
            check=False,
        )

    def calls(self, home: Path | None = None) -> list[dict]:
        path = (home or self.home) / "calls.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def requests(self, home: Path | None = None) -> list[str]:
        return sorted(
            p.name for p in ((home or self.home) / "state/inbox/.requests").iterdir()
        )

    def notes(self, home: Path | None = None) -> list[Path]:
        return sorted(((home or self.home) / "state/inbox").glob("*.note"))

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


def test_installer_pins_fm_home(relay):
    text = relay.script.read_text()
    assert f"readonly DEFAULT_HOME='{relay.home}'\n" in text
    assert f"readonly ALT_HOME='{relay.main}'" in text
    assert "__FM_HOME__" not in text
    assert "__FM_HOME_ALT__" not in text
    alone = relay.script_alone.read_text()
    assert f"readonly DEFAULT_HOME='{relay.home}'\n" in alone
    assert "readonly ALT_HOME=''" in alone


@pytest.mark.parametrize(
    "fm_home", ["", "relative/home", "/tmp/it's", "/tmp/a|b", "/tmp/$(id)"]
)
def test_installer_refuses_unsafe_fm_home(fm_home):
    result = subprocess.run(
        ["bash", str(INSTALLER), "--print"],
        env={**os.environ, "FM_HOME": fm_home},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert result.stdout == ""


@pytest.mark.parametrize(
    "alt, reason",
    [
        ("relative/firstmate", "FM_HOME_ALT must be an absolute path"),
        ("/tmp/$(id)", "FM_HOME_ALT must be an absolute path"),
        ("/tmp/First-Mate", "last path part must match"),
        ("/tmp/home", "must differ in their last path part"),
        ("/tmp/nowhere/firstmate", "fm-inbox.sh is missing"),
    ],
)
def test_installer_refuses_unsafe_alt_home(relay, alt, reason):
    result = subprocess.run(
        ["bash", str(INSTALLER), "--print"],
        env={**os.environ, "FM_HOME": str(relay.home), "FM_HOME_ALT": alt},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert reason in result.stderr
    assert result.stdout == ""


def test_installer_needs_fm_inbox_in_the_home(tmp_path):
    result = render(tmp_path)
    assert result.returncode == 1
    assert "fm-inbox.sh is missing" in result.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="checks the non-root refusal")
def test_installer_installs_only_as_root(relay):
    result = subprocess.run(
        ["bash", str(INSTALLER)],
        env={**os.environ, "FM_HOME": str(relay.home)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "must run as root" in result.stderr


# ─── note ────────────────────────────────────────────────────────────────────


def test_note_body_is_stored_byte_identical(relay):
    body = "say \"hi\" and 'bye' $HOME `id` back\\slash \U0001f680\n--\nnot a header\n"
    body_bytes = body.encode()
    result = relay.run("note kit-20261002-abc", body_bytes)
    assert result.returncode == 0, result.stderr
    received, note = lines(result)
    assert received == {
        "schema": "kit-relay-received.v1",
        "bytes": len(body_bytes),
        "sha256": hashlib.sha256(body_bytes).hexdigest(),
    }
    assert note["outcome"] == "created"
    [stored] = relay.notes()
    assert stored.read_bytes() == body_bytes
    [call] = relay.calls()
    assert call["argv"] == ["note", "--request-id", "kit-20261002-abc", "--json", "-"]
    assert "rid=kit-20261002-abc" in relay.logged()
    assert "exit=0" in relay.logged()


def test_same_request_id_is_a_replay_and_drops_the_second_body(relay):
    first = lines(relay.run("note kit-1", b"first body\n"))[1]
    second = relay.run("note kit-1", b"a different body\n")
    assert second.returncode == 0
    replay = lines(second)[1]
    assert replay["outcome"] == "replay"
    assert replay["id"] == first["id"]
    [stored] = relay.notes()
    assert stored.read_bytes() == b"first body\n"


def test_body_at_the_limit_is_accepted(relay):
    result = relay.run("note kit-max", b"a" * 32768)
    assert result.returncode == 0, result.stderr
    assert lines(result)[0]["bytes"] == 32768


@pytest.mark.parametrize(
    "body, reason",
    [
        (b"a" * 32769, "body over 32768 bytes; nothing saved"),
        (b"a" * 40000, "body over 32768 bytes; nothing saved"),
        (b"", "empty body; nothing saved"),
        (b"\xff\xfe", "body is not valid UTF-8"),
        (b"text\x00more", "body contains NUL bytes"),
    ],
)
def test_bad_body_is_refused_whole(relay, body, reason):
    result = relay.run("note kit-bad", body)
    assert result.returncode == 65
    assert f"kit-relay: refused: {reason}" in result.stderr.decode()
    assert result.stdout == b""
    assert relay.calls() == []
    assert relay.requests() == []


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
        "note kit-1 extra",
        "note kit-",
        "receipts 123",
        "receipts 00000000000a",
        "receipts 000000000001 more",
        "note kit-" + "a" * 160,
    ],
)
def test_anything_but_the_two_verbs_is_refused(relay, cmd):
    result = relay.run(cmd, b"body\n")
    assert result.returncode == 64
    assert result.stderr.decode().startswith("kit-relay: refused: ")
    assert relay.calls() == []
    assert "refused: " in relay.logged()


# ─── rate limit ──────────────────────────────────────────────────────────────


def fill_requests(relay, count, prefix="kit-old-", age_s=0):
    req = relay.home / "state/inbox/.requests"
    for i in range(count):
        path = req / f"{prefix}{i}"
        path.write_text(f"note-old-{i}")
        if age_s:
            t = time.time() - age_s
            os.utime(path, (t, t))


def test_rate_limit_refuses_a_new_note_after_thirty_in_an_hour(relay):
    fill_requests(relay, 30)
    result = relay.run("note kit-new", b"body\n")
    assert result.returncode == 75
    assert "rate limit: 30 notes in the last hour" in result.stderr.decode()
    assert relay.calls() == []


def test_rate_limit_never_blocks_a_replay(relay):
    fill_requests(relay, 30)
    result = relay.run("note kit-old-3", b"body\n")
    assert result.returncode == 0, result.stderr
    note = lines(result)[1]
    assert (note["outcome"], note["id"]) == ("replay", "note-old-3")


def test_rate_limit_counts_only_recent_kit_notes(relay):
    fill_requests(relay, 29)
    fill_requests(relay, 10, prefix="kit-stale-", age_s=2 * 3600)
    fill_requests(relay, 10, prefix="alert-")
    assert relay.run("note kit-new", b"body\n").returncode == 0


# ─── the dashboard sender ────────────────────────────────────────────────────

DASH = ("dashboard",)


def test_dashboard_note_uses_the_dash_prefix(relay):
    result = relay.run("note dash-20261005-abc", b"proposal: add a thing\n", DASH)
    assert result.returncode == 0, result.stderr
    assert lines(result)[1]["outcome"] == "created"
    assert relay.requests() == ["dash-20261005-abc"]
    assert "rid=dash-20261005-abc" in relay.logged()


def test_each_sender_refuses_the_others_prefix(relay):
    dash = relay.run("note kit-1", b"body\n", DASH)
    kit = relay.run("note dash-1", b"body\n")
    assert dash.returncode == kit.returncode == 64
    assert "must match dash-" in dash.stderr.decode()
    assert "must match kit-" in kit.stderr.decode()
    assert relay.calls() == []


def test_explicit_kit_argument_is_kits_key(relay):
    assert relay.run("note kit-1", b"body\n", ("kit",)).returncode == 0


def test_unknown_sender_is_refused_before_anything_runs(relay):
    result = relay.run("note kit-1", b"body\n", ("root",))
    assert result.returncode == 78
    assert "unknown sender" in result.stderr.decode()
    assert relay.calls() == []


def test_rate_buckets_are_separate(relay):
    fill_requests(relay, 30, prefix="kit-old-")
    assert relay.run("note dash-new", b"body\n", DASH).returncode == 0
    fill_requests(relay, 30, prefix="dash-old-")
    result = relay.run("note dash-new2", b"body\n", DASH)
    assert result.returncode == 75
    assert "rate limit: 31 notes" in result.stderr.decode()
    assert relay.run("note dash-old-3", b"body\n", DASH).returncode == 0  # replay


def test_receipts_are_filtered_to_the_senders_prefix(relay):
    data = receipts_fixture()
    data["pending"].append({"id": "p4", "request_id": "dash-a", "body": "d"})
    data["handled"].append({"id": "hd", "request_id": "dash-h", "body": "d"})
    data["replies"].append({"id": "hd", "at": "2026-10-05T00:00:00Z", "body": "ok"})
    (relay.home / "receipts.json").write_text(json.dumps(data))
    [out] = lines(relay.run("receipts", sender=DASH))
    assert [n["id"] for n in out["pending"]] == ["p4"]
    assert [n["id"] for n in out["handled"]] == ["hd"]
    assert [r["id"] for r in out["replies"]] == ["hd"]
    [kit] = lines(relay.run("receipts"))
    assert [n["id"] for n in kit["pending"]] == ["p1"]
    assert all(r["id"] != "hd" for r in kit["replies"])


# ─── the finance-sentry sender ───────────────────────────────────────────────

FS = ("finance-sentry",)


def test_finance_sentry_note_uses_the_fs_prefix(relay):
    result = relay.run("note fs-report-42", b"something broke\n", FS)
    assert result.returncode == 0, result.stderr
    assert lines(result)[1]["outcome"] == "created"
    assert relay.requests() == ["fs-report-42"]
    assert "rid=fs-report-42" in relay.logged()


@pytest.mark.parametrize(
    ("sender", "rid", "must_match"),
    [
        (FS, "kit-1", "fs-"),
        (FS, "dash-1", "fs-"),
        ((), "fs-1", "kit-"),
        (DASH, "fs-1", "dash-"),
    ],
)
def test_finance_sentry_and_the_other_senders_refuse_each_others_prefix(
    relay, sender, rid, must_match
):
    result = relay.run(f"note {rid}", b"body\n", sender)
    assert result.returncode == 64
    assert f"must match {must_match}" in result.stderr.decode()
    assert relay.calls() == []


def test_finance_sentry_rate_bucket_is_its_own(relay):
    fill_requests(relay, 30, prefix="kit-old-")
    fill_requests(relay, 30, prefix="dash-old-")
    assert relay.run("note fs-new", b"body\n", FS).returncode == 0
    fill_requests(relay, 30, prefix="fs-old-")
    result = relay.run("note fs-new2", b"body\n", FS)
    assert result.returncode == 75
    assert "rate limit: 31 notes" in result.stderr.decode()
    assert relay.run("note fs-old-3", b"body\n", FS).returncode == 0  # replay
    assert (
        relay.run("note kit-new", b"body\n").returncode == 75
    )  # kit's bucket is full too


def test_finance_sentry_refuses_a_bad_body_whole(relay):
    assert relay.run("note fs-empty", b"", FS).returncode == 65
    assert relay.run("note fs-big", b"x" * 32769, FS).returncode == 65
    assert relay.requests() == []


def test_finance_sentry_receipts_show_only_fs_notes(relay):
    data = receipts_fixture()
    data["pending"].append({"id": "p5", "request_id": "fs-report-1", "body": "f"})
    data["handled"].append({"id": "hf", "request_id": "fs-report-2", "body": "f"})
    data["replies"].append({"id": "hf", "at": "2026-10-12T00:00:00Z", "body": "ok"})
    (relay.home / "receipts.json").write_text(json.dumps(data))
    [out] = lines(relay.run("receipts", sender=FS))
    assert [n["id"] for n in out["pending"]] == [
        "p3",
        "p5",
    ]  # p3: the fixture's fs- note
    assert [n["id"] for n in out["handled"]] == ["hf"]
    assert [r["id"] for r in out["replies"]] == ["hf"]
    [kit] = lines(relay.run("receipts"))
    assert all(
        n["id"] not in ("p3", "p5", "hf") for n in kit["pending"] + kit["handled"]
    )


def test_finance_sentry_can_name_the_main_home(relay):
    result = relay.run("note fs-report-9 firstmate", b"body\n", FS)
    assert result.returncode == 0, result.stderr
    assert relay.requests(relay.main) == ["fs-report-9"]
    assert relay.requests() == []


# ─── the openclaw sender (fleet-gate P16 stops) ──────────────────────────────

OC = ("openclaw",)


def test_openclaw_note_uses_the_oc_prefix(relay):
    result = relay.run("note oc-20261108-abc", b"fleet-gate P16 stop\n", OC)
    assert result.returncode == 0, result.stderr
    assert lines(result)[1]["outcome"] == "created"
    assert relay.requests() == ["oc-20261108-abc"]
    assert "rid=oc-20261108-abc" in relay.logged()


@pytest.mark.parametrize(
    ("sender", "rid", "must_match"),
    [
        (OC, "kit-1", "oc-"),
        (OC, "dash-1", "oc-"),
        (OC, "fs-1", "oc-"),
        ((), "oc-1", "kit-"),
        (DASH, "oc-1", "dash-"),
        (FS, "oc-1", "fs-"),
    ],
)
def test_openclaw_and_the_other_senders_refuse_each_others_prefix(
    relay, sender, rid, must_match
):
    result = relay.run(f"note {rid}", b"body\n", sender)
    assert result.returncode == 64
    assert f"must match {must_match}" in result.stderr.decode()
    assert relay.calls() == []


def test_openclaw_rate_bucket_is_its_own(relay):
    fill_requests(relay, 30, prefix="kit-old-")
    fill_requests(relay, 30, prefix="fs-old-")
    assert relay.run("note oc-new", b"body\n", OC).returncode == 0
    fill_requests(relay, 30, prefix="oc-old-")
    result = relay.run("note oc-new2", b"body\n", OC)
    assert result.returncode == 75
    assert relay.run("note oc-old-3", b"body\n", OC).returncode == 0  # replay


def test_openclaw_refuses_a_bad_body_whole(relay):
    assert relay.run("note oc-empty", b"", OC).returncode == 65
    assert relay.run("note oc-big", b"x" * 32769, OC).returncode == 65
    assert relay.requests() == []


def test_openclaw_receipts_show_only_oc_notes(relay):
    data = receipts_fixture()
    data["pending"].append({"id": "p6", "request_id": "oc-1", "body": "o"})
    data["handled"].append({"id": "ho", "request_id": "oc-2", "body": "o"})
    data["replies"].append({"id": "ho", "at": "2026-11-08T00:00:00Z", "body": "ok"})
    (relay.home / "receipts.json").write_text(json.dumps(data))
    [out] = lines(relay.run("receipts", sender=OC))
    assert [n["id"] for n in out["pending"]] == ["p6"]
    assert [n["id"] for n in out["handled"]] == ["ho"]
    assert [r["id"] for r in out["replies"]] == ["ho"]
    [kit] = lines(relay.run("receipts"))
    assert all(n["id"] not in ("p6", "ho") for n in kit["pending"] + kit["handled"])


# ─── the home argument ───────────────────────────────────────────────────────


def test_no_home_is_the_default_home(relay):
    result = relay.run("note kit-1", b"body\n")
    assert result.returncode == 0, result.stderr
    assert relay.requests() == ["kit-1"]
    assert relay.requests(relay.main) == []
    assert relay.calls(relay.main) == []
    assert " home=" not in relay.logged()  # the log line is the one it always was


def test_the_default_home_can_be_named(relay):
    result = relay.run("note kit-1 home", b"body\n")
    assert result.returncode == 0, result.stderr
    assert relay.requests() == ["kit-1"]
    assert relay.requests(relay.main) == []
    assert "rid=kit-1 " in relay.logged() and " home=home" in relay.logged()


def test_the_main_home_gets_the_note_and_runs_with_its_own_fm_home(relay):
    body = b"answer export-format: CSV\n"
    result = relay.run("note dash-1 firstmate", body, DASH)
    assert result.returncode == 0, result.stderr
    assert relay.requests(relay.main) == ["dash-1"]
    [stored] = relay.notes(relay.main)
    assert stored.read_bytes() == body
    assert relay.requests() == [] and relay.calls() == []
    [call] = relay.calls(relay.main)
    assert call["env"]["FM_HOME"] == str(relay.main)
    assert set(call["env"]) == {"HOME", "PATH", "LANG", "FM_HOME"}
    assert "home=firstmate" in relay.logged()


def test_the_main_homes_rate_bucket_is_its_own(relay):
    fill_requests(relay, 30)  # the default home is full
    assert relay.run("note kit-new firstmate", b"body\n").returncode == 0
    assert relay.run("note kit-new2", b"body\n").returncode == 75


def test_receipts_read_the_named_home(relay):
    default, main = receipts_fixture(), receipts_fixture()
    default["home"], main["home"] = str(relay.home), str(relay.main)
    main["pending"] = [{"id": "m1", "request_id": "kit-main", "body": "m"}]
    (relay.home / "receipts.json").write_text(json.dumps(default))
    (relay.main / "receipts.json").write_text(json.dumps(main))
    [out] = lines(relay.run("receipts firstmate"))
    assert (out["home"], [n["id"] for n in out["pending"]]) == (str(relay.main), ["m1"])
    [out] = lines(relay.run("receipts 000000000001 firstmate"))
    assert out["home"] == str(relay.main)
    assert relay.calls(relay.main)[-1]["argv"][:3] == [
        "receipts",
        "--after",
        "000000000001",
    ]
    assert relay.calls(relay.main)[-1]["env"]["FM_HOME"] == str(relay.main)
    [out] = lines(relay.run("receipts"))
    assert out["home"] == str(relay.home)


@pytest.mark.parametrize(
    "home",
    [
        "other",  # not in the allowlist
        "FIRSTMATE",  # exact match only
        "firstmat",  # no prefix matching
        "firstmate2",
        "firstmate-",
        "..",  # traversal
        "../firstmate",
        "firstmate/../home",
        "/tmp/firstmate",  # a path is never a home
        "{main}",  # the main home's full path
        "{default}",  # the default home's full path
        "~",
        "$HOME",
        "firstmate;id",
        "firstmate`id`",
        "firstmate%00",
        "fir\tstmate",
        "-firstmate",
        "a" * 80,
    ],
)
@pytest.mark.parametrize("verb", ["note kit-bad", "receipts", "receipts 000000000001"])
def test_an_unknown_or_hostile_home_is_refused_and_writes_nothing(relay, home, verb):
    home = home.replace("{main}", str(relay.main)).replace("{default}", str(relay.home))
    result = relay.run(f"{verb} {home}", b"body\n")
    assert result.returncode == 64, result.stderr
    assert result.stderr.decode().startswith("kit-relay: refused: ")
    assert result.stdout == b""
    for h in (relay.home, relay.main):
        assert relay.calls(h) == []
        assert relay.requests(h) == [] and relay.notes(h) == []


def test_a_traversal_cannot_reach_a_home_that_is_not_pinned(relay, tmp_path):
    other = tmp_path / "other"
    (other / "bin").mkdir(parents=True)
    write_exec(other / "bin/fm-inbox.sh", FAKE_INBOX)
    for cmd in ("note kit-1 ../other", "note kit-1 other", f"note kit-1 {other}"):
        assert relay.run(cmd, b"body\n").returncode == 64
    assert relay.calls(other) == [] and not (other / "state").exists()


def test_without_a_pinned_second_home_only_the_default_is_named(relay):
    alone = relay.script_alone
    assert relay.run("note kit-1 firstmate", b"body\n", script=alone).returncode == 64
    assert relay.run("receipts firstmate", script=alone).returncode == 64
    assert relay.calls(relay.main) == [] and relay.calls() == []
    assert relay.run("note kit-1 home", b"body\n", script=alone).returncode == 0
    assert relay.requests() == ["kit-1"]


def test_too_many_words_are_still_refused(relay):
    for cmd in (
        "note kit-1 firstmate extra",
        "receipts 000000000001 firstmate extra",
        "receipts firstmate firstmate",
        "receipts firstmate 000000000001",
    ):
        assert relay.run(cmd, b"body\n").returncode == 64, cmd
    assert relay.calls() == [] and relay.calls(relay.main) == []


# ─── environment and exit codes ──────────────────────────────────────────────


def test_fm_inbox_gets_only_the_pinned_environment(relay):
    result = relay.run(
        "note kit-env",
        b"body\n",
        FM_HOME="/tmp/evil",
        FM_INBOX_OVERRIDE="/tmp/evil",
        LC_ALL="C",
        AWS_SECRET_ACCESS_KEY="x",
    )
    assert result.returncode == 0, result.stderr
    [call] = relay.calls()
    assert set(call["env"]) == {"HOME", "PATH", "LANG", "FM_HOME"}
    assert call["env"]["FM_HOME"] == str(relay.home)
    assert call["env"]["LANG"] == "C.UTF-8"


def test_saved_but_not_announced_exit_passes_through(relay):
    (relay.home / "note-exit").write_text("3")
    result = relay.run("note kit-wake", b"body\n")
    assert result.returncode == 3
    assert lines(result)[1]["announced"] is False
    assert "exit=3" in relay.logged()


# ─── receipts ────────────────────────────────────────────────────────────────


def receipts_fixture() -> dict:
    def note(nid, rid):
        return {"id": nid, "request_id": rid, "body": f"body of {nid}"}

    return {
        "schema": "fm-inbox-receipts.v1",
        "home": "/srv/home",
        "generated": "2026-10-02T16:51:13Z",
        "pending": [note("p1", "kit-a"), note("p2", None), note("p3", "fs-x")],
        "handled": [note(f"h{i}", f"kit-h{i}") for i in range(25)]
        + [note("h-alert", "alert-1")],
        "replies": [
            {"id": "h0", "at": "2026-10-02T16:51:13Z", "body": 'Done: é "quoted"'},
            {"id": "h-alert", "at": "2026-10-02T16:52:00Z", "body": "not for kit"},
        ],
        "reply_cursor": "000000000007",
    }


def test_receipts_show_only_kit_notes_and_their_replies(relay):
    (relay.home / "receipts.json").write_text(json.dumps(receipts_fixture()))
    result = relay.run("receipts")
    assert result.returncode == 0, result.stderr
    [out] = lines(result)
    assert out["schema"] == "kit-relay-receipts.v1"
    assert out["source_schema"] == "fm-inbox-receipts.v1"
    assert [n["id"] for n in out["pending"]] == ["p1"]
    assert [n["id"] for n in out["handled"]] == [f"h{i}" for i in range(20)]
    assert out["replies"] == [receipts_fixture()["replies"][0]]
    assert out["reply_cursor"] == "000000000007"
    [call] = relay.calls()
    assert call["argv"] == [
        "receipts",
        "--all-pending",
        "--all-handled",
        "--all-replies",
    ]


def test_receipts_pass_the_cursor_through(relay):
    (relay.home / "receipts.json").write_text(json.dumps(receipts_fixture()))
    assert relay.run("receipts 000000000001").returncode == 0
    [call] = relay.calls()
    assert call["argv"][:3] == ["receipts", "--after", "000000000001"]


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


def test_client_replies_with_and_without_cursor(recording_ssh):
    result, argv, sent = recording_ssh("replies")
    assert result.returncode == 0
    assert argv == ["-F", CONF, "relay", "receipts"]
    assert sent == b""
    _, argv, _ = recording_ssh("replies", "000000000003")
    assert argv == ["-F", CONF, "relay", "receipts", "000000000003"]


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["bogus"],
        ["note"],
        ["note", "/nonexistent"],
        ["status", "extra"],
        ["replies", "000000000003", "firstmate", "extra"],
        ["replies", "firstmate", "000000000003"],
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


@pytest.mark.parametrize("home", ["fm-vps", "firstmate"])
def test_client_note_names_an_allowlisted_home(recording_ssh, tmp_path, home):
    body = b"task: look at the backup job\n"
    (tmp_path / "body.txt").write_bytes(body)
    result, argv, sent = recording_ssh("note", str(tmp_path / "body.txt"), home)
    assert result.returncode == 0, result.stderr
    assert argv[:4] == ["-F", CONF, "relay", "note"]
    assert argv[4].startswith("kit-") and argv[5:] == [home]
    assert sent == body


def test_client_note_without_a_home_sends_no_home_argument(recording_ssh, tmp_path):
    (tmp_path / "body.txt").write_bytes(b"x\n")
    result, argv, _ = recording_ssh("note", str(tmp_path / "body.txt"))
    assert result.returncode == 0
    assert len(argv) == 5  # note <rid>, so the host keeps its default home


@pytest.mark.parametrize(
    "home",
    [
        "other",
        "FIRSTMATE",
        "firstmat",
        "firstmate2",
        "../firstmate",
        "firstmate;id",
        "/home/denys/firstmate",
        "home",
    ],
)
def test_client_refuses_a_home_outside_the_allowlist(recording_ssh, tmp_path, home):
    (tmp_path / "body.txt").write_bytes(b"x\n")
    result, argv, _ = recording_ssh("note", str(tmp_path / "body.txt"), home)
    assert result.returncode == 64
    assert argv is None  # ssh never ran
    assert "unknown home" in result.stderr
    for args in (("replies", home), ("replies", "000000000003", home)):
        result, argv, _ = recording_ssh(*args)
        assert result.returncode == 64, args
        assert argv is None


def test_client_replies_name_a_home_with_and_without_cursor(recording_ssh):
    _, argv, sent = recording_ssh("replies", "firstmate")
    assert argv == ["-F", CONF, "relay", "receipts", "firstmate"]
    assert sent == b""
    _, argv, _ = recording_ssh("replies", "000000000003", "firstmate")
    assert argv == ["-F", CONF, "relay", "receipts", "000000000003", "firstmate"]
    _, argv, _ = recording_ssh("replies", "000000000003", "fm-vps")
    assert argv == ["-F", CONF, "relay", "receipts", "000000000003", "fm-vps"]


@pytest.fixture
def recording_curl(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    write_exec(bindir / "curl", FAKE_CURL)
    write_exec(bindir / "ssh", FAKE_SSH_RECORD)

    def run(body="", exit_code=0, err="", args=("status",)):
        env = {
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "CURL_TEST_DIR": str(tmp_path),
            "CURL_TEST_BODY": body,
            "CURL_TEST_EXIT": str(exit_code),
            "CURL_TEST_ERR": err,
            "SSH_TEST_DIR": str(tmp_path),
        }
        result = subprocess.run(
            ["sh", str(CLIENT), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        argv = tmp_path / "argv"
        return result, argv.read_text().splitlines() if argv.exists() else None

    return run


def test_client_status_reads_the_fleet_endpoint_and_prints_it_unchanged(recording_curl):
    body = '{"b":1,\n  "a": [ "\u00e9" ] }  not reformatted\n\n'
    result, argv = recording_curl(body=body)
    assert result.returncode == 0, result.stderr
    assert result.stdout == body
    assert argv == ["-fsS", "-m", "10", "http://lifekit-dashboard:8080/api/fleet"]


def test_client_status_propagates_a_curl_failure(recording_curl):
    result, argv = recording_curl(
        exit_code=22, err="curl: (22) The requested URL returned error: 503"
    )
    assert result.returncode == 22
    assert result.stdout == ""
    assert "503" in result.stderr


def test_client_status_never_touches_ssh_or_the_inbox(recording_curl, tmp_path):
    recording_curl(body="{}")
    assert not (tmp_path / "stdin").exists()  # the fake ssh was not run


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
    assert len(relay.notes()) == 1


# ─── the skill and its wiring ────────────────────────────────────────────────


FAKE_DOCKER = """#!/bin/sh
case "$1" in
  ps) [ -n "$FAKE_GATEWAY" ] && echo "$FAKE_GATEWAY" ;;
  exec) printf '%s' "$FAKE_LISTED" ;;
esac
exit 0
"""


def run_ensure(tmp_path, gateway="", listed=""):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    write_exec(bindir / "docker", FAKE_DOCKER)
    return subprocess.run(
        ["bash", str(ENSURE)],
        env={
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "OPENCLAW_CONFIG_DIR": str(tmp_path / "config"),
            "FAKE_GATEWAY": gateway,
            "FAKE_LISTED": listed,
        },
        capture_output=True,
        text=True,
        check=False,
    )


def test_ensure_installs_the_skill_into_kits_workspace(tmp_path):
    workspace = tmp_path / "config/agents/kit/workspace"
    workspace.mkdir(parents=True)
    for _ in range(2):  # converges on re-run
        result = run_ensure(tmp_path)
        assert result.returncode == 0, result.stderr
    dest = workspace / "skills/secondmate-relay"
    assert (dest / "SKILL.md").read_bytes() == SKILL_MD.read_bytes()
    assert (dest / "relay.sh").read_bytes() == CLIENT.read_bytes()
    digest = CLIENT.with_name("needs-you-digest.mjs")
    assert (dest / digest.name).read_bytes() == digest.read_bytes()
    assert (dest / "SKILL.md").stat().st_mode & 0o777 == 0o644
    assert (dest / "relay.sh").stat().st_mode & 0o777 == 0o755
    assert "allowlist not checked" in result.stdout


def test_ensure_reports_a_missing_allowlist_entry(tmp_path):
    (tmp_path / "config/agents/kit/workspace").mkdir(parents=True)
    result = run_ensure(tmp_path, gateway="abc123", listed="no")
    assert result.returncode == 0, result.stderr
    assert "NOT on agent 'kit''s skills list" in result.stdout


def test_ensure_needs_the_agent_workspace(tmp_path):
    result = run_ensure(tmp_path)
    assert result.returncode == 1
    assert "no workspace for agent 'kit'" in result.stderr


def test_skill_frontmatter_names_its_folder_and_gates_on_ssh_and_curl():
    yaml = pytest.importorskip("yaml")
    _, front, _ = SKILL_MD.read_text().split("---\n", 2)
    meta = yaml.safe_load(front)
    assert meta["name"] == "secondmate-relay"
    assert meta["metadata"]["openclaw"]["requires"]["bins"] == ["ssh", "curl"]


DIGEST = REPO / "scripts/ensure-needs-you-digest.sh"
READER = "needs-you-mail-reader"
READER_TOOLS = {
    "google-workspace__search_gmail_messages",
    "google-workspace__get_gmail_messages_content_batch",
}

FAKE_CRON_DOCKER = r"""#!/usr/bin/env python3
import json, os, pathlib, sys
state = pathlib.Path(os.environ["FAKE_STATE"])
args = sys.argv[1:]
if args[0] == "ps":
    print("gw123")
    sys.exit(0)
cmd = args[args.index("openclaw") + 1:]
data = json.loads(state.read_text())
if cmd[:3] == ["config", "get", "agents"]:  # auth-mode.sh mode: api
    print(json.dumps({"defaults": {"models": {"anthropic/model": {"agentRuntime": {"id": "openclaw"}}}}}))
    sys.exit(0)
if cmd[:3] == ["config", "get", "auth"]:
    print(json.dumps({"order": {"anthropic": ["anthropic:api-key"]}}))
    sys.exit(0)
if cmd[:2] == ["config", "get"]:  # ensure-reader-agent.sh --check: no reader agent here
    print("Config path not found: " + cmd[2], file=sys.stderr)
    sys.exit(1)
if cmd[:2] == ["models", "status"]:  # every agent carries the api-key profile
    print(json.dumps({"auth": {"oauth": {"profiles": [{"profileId": "anthropic:api-key"}]}}}))
    sys.exit(0)
if cmd[:2] == ["cron", "list"]:
    print(json.dumps(data))
    sys.exit(0)
if cmd[:2] == ["cron", "enable"]:  # re-enables a paused row; a no-op on these rows
    sys.exit(0)
with (state.parent / "calls.jsonl").open("a") as f:
    f.write(json.dumps(cmd) + "\n")
if cmd[:2] == ["cron", "add"]:
    name = cmd[cmd.index("--name") + 1]
    data["jobs"].append({"id": "reader1" if name == "needs-you-mail-reader" else "job1", "name": name})
    state.write_text(json.dumps(data))
    print(json.dumps(data["jobs"][-1]))
elif cmd[:2] == ["cron", "edit"]:
    # what the live row reads back as after the edit
    for job in data["jobs"]:
        if job["id"] == cmd[2]:
            job["delivery"] = {"mode": "none" if "--no-deliver" in cmd else "announce"}
            job["agentId"] = cmd[cmd.index("--agent") + 1]
            job["sessionTarget"] = cmd[cmd.index("--session") + 1]
            if "--session-key" in cmd:
                job["sessionKey"] = cmd[cmd.index("--session-key") + 1]
            if "--tools" in cmd:
                job["payload"] = {"toolsAllow": cmd[cmd.index("--tools") + 1].split(",")}
                if "--model" in cmd:
                    job["payload"]["model"] = cmd[cmd.index("--model") + 1]
            if "--message" in cmd:
                job.setdefault("payload", {})["message"] = cmd[cmd.index("--message") + 1]
            if "--cron" in cmd:
                job["schedule"] = {"expr": cmd[cmd.index("--cron") + 1], "tz": cmd[cmd.index("--tz") + 1]}
            job.update(json.loads(os.environ.get("FAKE_ROW_OVERRIDE", "{}")).get(job["id"], {}))
    state.write_text(json.dumps(data))
else:
    sys.exit("unexpected: " + " ".join(cmd))
"""

BOTH_ROWS = [
    {"id": "reader1", "name": READER},
    {"id": "job1", "name": "needs-you-digest"},
]


def run_digest(tmp_path, jobs, row_override=None, env=None):
    state = tmp_path / "state.json"
    if not state.exists():
        state.write_text(json.dumps({"jobs": jobs}))
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    write_exec(bindir / "docker", FAKE_CRON_DOCKER)
    result = subprocess.run(
        ["bash", str(DIGEST)],
        env={
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "FAKE_STATE": str(state),
            "NEEDS_YOU_ALERT_CHAT": "12345",
            "FAKE_ROW_OVERRIDE": json.dumps(row_override or {}),
            **(env or {}),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    calls = tmp_path / "calls.jsonl"
    argvs = (
        [json.loads(line) for line in calls.read_text().splitlines()]
        if calls.exists()
        else []
    )
    return result, argvs


def message_of(argv):
    return argv[argv.index("--message") + 1]


def tools_of(argv):
    return set(argv[argv.index("--tools") + 1].split(","))


def edit_of(calls, job_id):
    (edit,) = [c for c in calls if c[:3] == ["cron", "edit", job_id]]
    return edit


def test_digest_converges_an_existing_row_with_the_fleet_read(tmp_path):
    result, calls = run_digest(tmp_path, BOTH_ROWS)
    assert result.returncode == 0, result.stderr
    assert [c[:3] for c in calls] == [
        ["cron", "edit", "reader1"],
        ["cron", "edit", "job1"],
    ]
    message = message_of(edit_of(calls, "job1"))
    digest_cmd = (
        "node /home/node/.openclaw/agents/kit/workspace/skills/"
        "secondmate-relay/needs-you-digest.mjs "
        "/home/node/.openclaw/agents/kit/workspace/needs-you/open.json"
    )
    assert digest_cmd in message
    # the ledger and fleet reads are the script's; the prompt names no relay verb
    assert not re.findall(r"relay\.sh (\w+)", message)
    assert "NO_REPLY" not in message
    assert "the first line is the date" in message


def test_digest_refuses_a_row_whose_delivery_could_reach_telegram(tmp_path):
    for override in (
        {"delivery": {"mode": "announce", "channel": "telegram", "to": "1"}},
        # the pre-751 shape: announce through the remembered "last" route
        {"delivery": {"mode": "announce"}},
        {"delivery": {"mode": "none", "channel": "telegram"}},
        {"sessionTarget": "current"},
        {"sessionTarget": "session:agent:kit:telegram:direct:1"},
        {"sessionKey": "agent:kit:telegram:direct:1"},
        {"sessionKey": "agent:kit:main:telegram:direct:1"},
    ):
        sub = tmp_path / str(len(list(tmp_path.iterdir())))
        sub.mkdir()
        result, _ = run_digest(sub, BOTH_ROWS, row_override={"job1": override})
        assert result.returncode != 0
        assert "could route outside the chat" in result.stderr


def test_digest_accepts_the_in_chat_row_and_says_so(tmp_path):
    result, _ = run_digest(tmp_path, BOTH_ROWS)
    assert result.returncode == 0, result.stderr
    assert "verified in-chat only" in result.stdout


def test_digest_runs_twice_a_day_in_one_row(tmp_path):
    result, calls = run_digest(tmp_path, BOTH_ROWS)
    assert result.returncode == 0, result.stderr
    edit = edit_of(calls, "job1")
    assert edit[edit.index("--cron") + 1] == "0 9,17 * * *"
    assert edit[edit.index("--tz") + 1] == "Europe/Dublin"


def test_mail_reader_runs_before_each_digest_in_an_isolated_silent_session(tmp_path):
    result, calls = run_digest(tmp_path, BOTH_ROWS)
    assert result.returncode == 0, result.stderr
    edit = edit_of(calls, "reader1")
    # 15 minutes before the 09:00 and 17:00 digest runs, not staggered
    assert edit[edit.index("--cron") + 1] == "45 8,16 * * *"
    assert edit[edit.index("--tz") + 1] == "Europe/Dublin"
    assert "--exact" in edit
    assert edit[edit.index("--session") + 1] == "isolated"
    assert "--session-key" not in edit
    # nothing is delivered: the summary only reaches the digest through run history
    assert "--no-deliver" in edit
    assert "--announce" not in edit


def test_mail_reader_allowlist_is_only_the_two_gmail_read_tools(tmp_path):
    result, calls = run_digest(tmp_path, BOTH_ROWS)
    assert result.returncode == 0, result.stderr
    tools = tools_of(edit_of(calls, "reader1"))
    assert tools == READER_TOOLS
    for forbidden in (
        "*",
        "exec",
        "process",
        "write",
        "edit",
        "apply_patch",
        "ask_user",
        "sessions_send",
        "sessions_spawn",
        "message",
        "group:plugins",
        "bundle-mcp",
        "google-workspace__*",
    ):
        assert forbidden not in tools
    # no Gmail write tool, and no other google-workspace tool
    assert not any(
        verb in tool for tool in tools for verb in ("send", "draft", "modify", "manage")
    )
    message = message_of(edit_of(calls, "reader1"))
    assert "search_gmail_messages" in message
    assert "get_gmail_messages_content_batch" in message
    assert "page_size" in message
    # the server exposes one write tool (send_gmail_message): send and draft
    # are named as forbidden in the prompt of the only run that has Gmail
    assert "never send_gmail_message or draft_gmail_message" in message
    assert "relay.sh" not in message


def test_digest_prompt_no_longer_names_gmail_tools_and_reads_the_reader(tmp_path):
    result, calls = run_digest(tmp_path, BOTH_ROWS)
    assert result.returncode == 0, result.stderr
    edit = edit_of(calls, "job1")
    message = message_of(edit)
    assert "gmail_" not in message.lower()
    # the digest reads the reader's latest run by its id
    assert "openclaw cron runs reader1 --limit 1" in message
    assert "mail unavailable:" in message
    # and its own runtime allow-list has no Gmail, ask_user, send or message tool
    assert tools_of(edit) == {"read", "exec", "process"}


def test_digest_and_reader_prompts_share_the_reply_markers(tmp_path):
    result, calls = run_digest(tmp_path, BOTH_ROWS)
    assert result.returncode == 0, result.stderr
    reader = message_of(edit_of(calls, "reader1"))
    digest = message_of(edit_of(calls, "job1"))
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


def test_digest_refuses_a_reader_row_with_more_than_the_gmail_read_tools(tmp_path):
    for override in (
        {"payload": {"toolsAllow": ["*"]}},
        {"payload": {"toolsAllow": sorted(READER_TOOLS) + ["exec"]}},
        {"payload": {}},
        {"delivery": {"mode": "announce"}},
        {"sessionKey": "agent:kit:main"},
    ):
        sub = tmp_path / str(len(list(tmp_path.iterdir())))
        sub.mkdir()
        result, calls = run_digest(sub, BOTH_ROWS, row_override={"reader1": override})
        assert result.returncode != 0
        assert "the mail reader could do more than read mail" in result.stderr
        # the digest is never pointed at a reader that failed the check
        assert not [c for c in calls if c[:3] == ["cron", "edit", "job1"]]


def agent_of(argv):
    return argv[argv.index("--agent") + 1]


def test_the_mail_reader_stays_on_kit_until_the_reader_agent_is_installed(tmp_path):
    result, calls = run_digest(tmp_path, BOTH_ROWS)
    assert result.returncode == 0, result.stderr
    assert "reader agent not installed" in result.stdout
    assert agent_of(edit_of(calls, "reader1")) == "kit"
    assert agent_of(edit_of(calls, "job1")) == "kit"


def test_the_mail_reader_moves_to_the_reader_and_the_digest_stays_on_kit(tmp_path):
    result, calls = run_digest(
        tmp_path, BOTH_ROWS, env={"NEEDS_YOU_READER_AGENT": "reader"}
    )
    assert result.returncode == 0, result.stderr
    reader = edit_of(calls, "reader1")
    assert agent_of(reader) == "reader" and tools_of(reader) == READER_TOOLS
    digest = edit_of(calls, "job1")
    assert agent_of(digest) == "kit"
    assert "agent:reader" in result.stdout


def test_digest_refuses_a_reader_row_that_runs_as_another_agent(tmp_path):
    result, _ = run_digest(
        tmp_path,
        BOTH_ROWS,
        row_override={"reader1": {"agentId": "kit"}},
        env={"NEEDS_YOU_READER_AGENT": "reader"},
    )
    assert result.returncode != 0
    assert "agentId='kit', want 'reader'" in result.stderr


def test_digest_refuses_a_row_with_a_wider_tool_list(tmp_path):
    result, _ = run_digest(
        tmp_path, BOTH_ROWS, row_override={"job1": {"payload": {"toolsAllow": ["*"]}}}
    )
    assert result.returncode != 0
    assert "needs-you-digest payload.toolsAllow" in result.stderr


def test_digest_runs_on_sonnet_and_refuses_a_row_on_another_model(tmp_path):
    result, calls = run_digest(tmp_path, BOTH_ROWS)
    assert result.returncode == 0, result.stderr
    for verb in ("edit",):
        digest_edit = [c for c in calls if c[:3] == ["cron", verb, "job1"]][0]
        assert (
            digest_edit[digest_edit.index("--model") + 1]
            == "anthropic/claude-sonnet-5-5"
        )
    sub = tmp_path / "other"
    sub.mkdir()
    result, _ = run_digest(
        sub,
        BOTH_ROWS,
        row_override={
            "job1": {
                "payload": {"toolsAllow": ["read", "exec", "process"], "model": "opus"}
            }
        },
    )
    assert result.returncode != 0
    assert "needs-you-digest payload.model" in result.stderr


def test_digest_all_clear_line_yields_to_mail_that_needs_the_owner(tmp_path):
    result, calls = run_digest(tmp_path, BOTH_ROWS)
    assert result.returncode == 0, result.stderr
    message = message_of(edit_of(calls, "job1"))
    all_clear = "'Nothing needs you today.'"
    assert message.count(all_clear) == 1
    at = message.index(all_clear)
    # the delivered rule that introduces the all-clear line, up to its end
    start = message.rindex(". ", 0, at) + 2
    rule = message[start : message.index(". No preamble", at)]
    # it yields to the Mail section: an empty ledger and fleet with mail that
    # needs a reply never prints the line above the Mail line
    assert "mail section lists a message that needs you" in rule
    assert "line is left out" in rule


def test_digest_creates_missing_rows_with_the_same_messages(tmp_path):
    result, calls = run_digest(tmp_path, [])
    assert result.returncode == 0, result.stderr
    reader_add, reader_edit, add, edit = calls
    assert reader_add[:2] == ["cron", "add"]
    assert reader_add[reader_add.index("--name") + 1] == READER
    assert tools_of(reader_add) == READER_TOOLS
    assert "--no-deliver" in reader_add
    assert reader_edit[:3] == ["cron", "edit", "reader1"]
    assert message_of(reader_add) == message_of(reader_edit)
    assert add[:2] == ["cron", "add"]
    assert add[add.index("--name") + 1] == "needs-you-digest"
    assert tools_of(add) == {"read", "exec", "process"}
    assert edit[:3] == ["cron", "edit", "job1"]
    assert message_of(add) == message_of(edit)
    assert not re.findall(r"relay\.sh (\w+)", message_of(add))
    assert "needs-you-digest.mjs" in message_of(add)


def test_digest_row_description_and_verify_hint_keep_their_quoted_phrase(tmp_path):
    result, calls = run_digest(tmp_path, [])
    assert result.returncode == 0, result.stderr
    for add in (c for c in calls if c[:2] == ["cron", "add"]):
        assert add[add.index("--description") + 1].endswith(
            "Declared by scripts/ensure-needs-you-digest.sh (source: lifekit-stack)."
        )
        # every argument is a flag or the value of the flag before it: no stray words
        switches = {
            "--announce",
            "--json",
            "--exact",
            "--light-context",
            "--no-deliver",
        }
        stray = [
            arg
            for prev, arg in zip(add[2:], add[3:], strict=False)
            if not arg.startswith("--")
            and (prev in switches or not prev.startswith("--"))
        ]
        assert stray == []
    add = calls[2]
    assert add[add.index("--description") + 1].endswith(
        'says "Nothing needs you today." when none are. '
        "Declared by scripts/ensure-needs-you-digest.sh (source: lifekit-stack)."
    )
    assert (
        'posts "Nothing needs you today." while the ledger and the fleet'
        in result.stdout
    )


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
        "url": "relay.sh replies fm-vps",
        "state": "submitted",
    }
    (saved,) = relay.notes()
    assert saved.read_text() == (
        "---\n"
        "origin: kit\nowner: firstmate\nclass: dev\n"
        "fingerprint: backup-nightly\n"
        "acceptance: the nightly backup is confirmed\n"
        "thread: backup-nightly\n"
        "---\n"
        "Did the nightly backup run?\n"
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
    assert len(relay.notes()) == 1
    assert len(relay.requests()) == 1


def test_a_different_thread_is_a_second_note(relay, tmp_path):
    first = lines(_enveloped(relay, tmp_path, *ENVELOPE))
    other = [*ENVELOPE[:-1], "disk-space"]
    second = lines(_enveloped(relay, tmp_path, *other))
    assert second[2]["id"] != first[2]["id"]
    assert second[2]["state"] == "submitted"
    assert len(relay.notes()) == 2


def test_the_thread_defaults_to_the_bodys_digest(relay, tmp_path):
    no_thread = ENVELOPE[:-2]
    first = lines(_enveloped(relay, tmp_path, *no_thread))
    again = lines(_enveloped(relay, tmp_path, *no_thread))
    assert again[2]["id"] == first[2]["id"] and again[2]["state"] == "working"
    thread = hashlib.sha256(b"Did the nightly backup run?\n").hexdigest()[:16]
    assert f"thread: kit-{thread}\n" in relay.notes()[0].read_text()


def test_the_receipt_names_the_home_it_went_to(relay, tmp_path):
    out = lines(_enveloped(relay, tmp_path, "firstmate", *ENVELOPE))
    assert out[2]["url"] == "relay.sh replies firstmate"
    assert len(relay.notes(relay.main)) == 1 and not relay.notes()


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
    assert not relay.notes() and not relay.calls()


def test_a_note_with_an_unknown_class_or_flag_is_refused(relay, tmp_path):
    bad = [*ENVELOPE[:5], "weather", *ENVELOPE[6:]]
    assert _enveloped(relay, tmp_path, *bad).returncode == 64
    assert _enveloped(relay, tmp_path, *ENVELOPE, "--priority", "high").returncode == 64
    assert not relay.notes()


def test_an_enveloped_note_not_yet_announced_still_gets_its_receipt(relay, tmp_path):
    (relay.home / "note-exit").write_text("3")
    r = _enveloped(relay, tmp_path, *ENVELOPE)
    assert r.returncode == 3
    assert lines(r)[2]["state"] == "submitted"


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
    assert relay.notes()[0].read_bytes() == b"Did the nightly backup run?\n"
