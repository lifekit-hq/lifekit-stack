"""The doc-door skill (skills/doc-door/door.py), its manifest row and its gate job script.

The Workspace MCP is replaced by a canned fake that records every tool it is
asked for, MarkItDown by a stub that prints a fixture, and the vault by a
directory whose bin/log.sh appends to a file. Nothing touches the network.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import stat
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import skill_install
from fakeserver import serve, stop

REPO = Path(__file__).resolve().parents[2]
SKILL = REPO / "skills/doc-door"
ENSURE = REPO / "scripts/ensure-doc-door.sh"

spec = importlib.util.spec_from_file_location("door", SKILL / "door.py")
door = importlib.util.module_from_spec(spec)
sys.modules["door"] = door
spec.loader.exec_module(door)
REAL_MCP = door.Mcp
drive_upload = door.drive_upload

PDF = b"%PDF-1.4 " + b"x" * 5000
TEXT = "# Offer letter\n\nStart date: 4 January 2027\nNotice period: two months\nProbation lasts six months\nSalary review each April\n"
MESSAGE = """Subject: Your offer
From: HR <hr@example.com>
Date: Mon, 26 Oct 2026 09:00:00 +0000

--- BODY ---
Please see attached.

--- ATTACHMENTS ---
1. offer.pdf (application/pdf, 5.0 KB)
   Attachment ID: ATT1
   Use get_gmail_attachment_content(message_id='M1', attachment_id='ATT1', attachment_index=0) to download
2. logo.png (image/png, 9.0 KB)
   Attachment ID: ATT2
"""
GOOD = """Title: Offer letter
Folder: Employment
Page: domains/career.md
Proposal: Add the start date and notice period to the employment section.
Facts:
- Employment starts early January | "Start date: 4 January 2027" [L3]
- Two months of notice are required | "Notice period: two months" [L4]
- Probation is six months | "Probation lasts six months" [L5]
"""


@pytest.mark.parametrize(
    "folder",
    ["Finance//Tax", "Finance/", "Employment/-2027", "Finance/../Tax", "a" * 61],
)
def test_a_folder_the_uploader_would_refuse_is_rejected_at_validation(folder):
    _, errs = door.check_report(
        GOOD.replace("Folder: Employment", f"Folder: {folder}"), TEXT
    )
    assert any(e.startswith("Folder:") for e in errs)


@pytest.mark.parametrize("folder", ["Employment", "Finance/Tax 2027", "R&D/Q1_plan-b"])
def test_every_folder_the_validator_accepts_is_one_the_uploader_takes(folder, tmp_path):
    _, errs = door.check_report(
        GOOD.replace("Folder: Employment", f"Folder: {folder}"), TEXT
    )
    assert not [e for e in errs if e.startswith("Folder:")]
    drive_upload._segments(folder)


class FakeMcp:
    """Stubbed Workspace MCP: mail fixtures plus a tiny in-memory Drive."""

    calls: list[str] = []
    fail = False
    drive_error: str | None = None  # the text every Drive create refuses with
    folders: dict[str, str] = {}  # folder name -> id
    files: dict[str, list[str]] = {}  # folder id -> file names
    uploads: list[dict] = []
    routes: list[tuple[str, str]] = []  # (tool, server url) per call

    def __init__(self, url=None, *a, **k):
        self.url = url or door.MCP_URL
        if FakeMcp.fail:
            raise RuntimeError("Google sign-in required")

    def drive(self, tool, args):
        if tool == "search_drive_files":
            hits = [
                f'- Name: "{n}" (ID: {i}, Type: application/vnd.google-apps.folder, Size: n/a)'
                for n, i in FakeMcp.folders.items()
                if f"name = '{n}'" in args["query"]
            ]
            return f"Found {len(hits)} files\n" + "\n".join(hits)
        if tool == "list_drive_items":
            rows = [
                f'- Name: "{n}" (ID: f-{k}, Type: application/pdf, Size: 1)'
                for k, n in enumerate(FakeMcp.files.get(args["folder_id"], []))
            ]
            return f"Found {len(rows)} items\n" + "\n".join(rows)
        if FakeMcp.drive_error:
            raise RuntimeError(FakeMcp.drive_error)
        if tool == "create_drive_folder":
            fid = f"fold-{len(FakeMcp.folders) + 1}"
            FakeMcp.folders[args["folder_name"]] = fid
            return f"Successfully created folder '{args['folder_name']}' (ID: {fid})"
        assert tool == "create_drive_file"
        # The real server (image 2.1.0) rejects inline bytes without their type.
        if args.get("base64_content") and not args.get("content_mime_type"):
            raise RuntimeError(
                "'content_mime_type' is required when using 'base64_content'"
            )
        FakeMcp.uploads.append(args)
        FakeMcp.files.setdefault(args["folder_id"], []).append(args["file_name"])
        return f"Successfully created file '{args['file_name']}' (ID: file-{len(FakeMcp.uploads)})"

    def call(self, tool, **args):
        FakeMcp.calls.append(tool)
        FakeMcp.routes.append((tool, self.url))
        if tool in door.ALLOWED_TOOLS and "drive" in tool:
            return self.drive(tool, args)
        if tool == "search_gmail_messages":
            return "Found 1 message\nMessage ID: M1\nThread ID: T1\n"
        if tool == "get_gmail_message_content":
            return MESSAGE
        assert tool == "get_gmail_attachment_content" and args["return_base64"] is True
        return (
            "Attachment downloaded\n\nBase64 content (1 chars, standard base64):\n"
            + base64.b64encode(PDF).decode()
        )


@pytest.fixture
def env(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    (vault / "bin").mkdir(parents=True)
    (vault / "domains").mkdir()
    (vault / "domains/career.md").write_text("x")
    (vault / "bin/log.sh").write_text('echo "$@" >> "$VAULT/logged.txt"\n')
    conv = tmp_path / "markitdown"
    conv.write_text(f"#!/bin/sh\ncat <<'EOF'\n{TEXT}EOF\n")
    conv.chmod(0o755)
    monkeypatch.setattr(door, "HOME", tmp_path / "door")
    monkeypatch.setattr(door, "VAULT", vault)
    monkeypatch.setattr(door, "MARKITDOWN", str(conv))
    monkeypatch.setattr(door, "Mcp", FakeMcp)
    # No report copies unless a test sets the uploader up (tests/test_doc_door_drive.py).
    monkeypatch.setattr(drive_upload, "CONFIG", tmp_path / "no-secret" / "rclone.conf")
    monkeypatch.setattr(drive_upload, "REHEARSAL", False)
    FakeMcp.calls, FakeMcp.fail, FakeMcp.drive_error = [], False, None
    FakeMcp.routes = []
    FakeMcp.folders, FakeMcp.files, FakeMcp.uploads = {}, {}, []
    return tmp_path


def run(argv, stdin=""):
    import io

    old = sys.stdin
    sys.stdin = io.StringIO(stdin)
    try:
        return door.main(["door.py", *argv])
    finally:
        sys.stdin = old


def doc_id():
    return next(iter(door.load_state()["docs"]))


def test_parsers():
    assert door.parse_search(
        "Message ID: A\nThread ID: B\nMessage ID: C\nMessage ID: A"
    ) == ["A", "C"]
    msg = door.parse_message(MESSAGE)
    assert msg["subject"] == "Your offer" and msg["date"].startswith("Mon, 26 Oct")
    assert [a["filename"] for a in msg["attachments"]] == ["offer.pdf", "logo.png"]
    assert (
        msg["attachments"][0]["index"] == 0
        and msg["attachments"][0]["att_id"] == "ATT1"
    )
    assert door.parse_attachment("x\nBase64 content (4 chars):\nQUJDRA==\n") == b"ABCD"
    assert door.kind_of("a.PDF") == "pdf" and door.kind_of("a.png") is None


def test_scan_converts_privately_and_is_idempotent(env, capsys):
    assert run(["scan"]) == 0
    out = capsys.readouterr().out
    assert "L3: Start date: 4 January 2027" in out and "=== DOC " in out
    assert "logo.png" not in out
    d = doc_id()
    assert stat.S_IMODE((door.HOME / "documents").stat().st_mode) == 0o700
    assert stat.S_IMODE((door.HOME / "documents" / f"{d}.md").stat().st_mode) == 0o600
    # Not yet reported: shown again, never fetched twice.
    FakeMcp.calls.clear()
    run(["scan"])
    assert "=== DOC " in capsys.readouterr().out
    assert "get_gmail_attachment_content" not in FakeMcp.calls
    assert run(["report", d], GOOD) == 0
    capsys.readouterr()
    run(["scan"])
    assert "No new documents." in capsys.readouterr().out


@pytest.mark.parametrize("blob", [PDF, b"%PDF tiny"], ids=["same-blob", "too-small"])
def test_a_message_whose_attachments_are_all_rejected_is_remembered(
    env, monkeypatch, capsys, blob
):
    real = FakeMcp.call
    seen: list[str] = []

    def call(self, tool, **args):
        seen.append(tool)
        if tool == "search_gmail_messages":
            return "Found 2 messages\nMessage ID: M1\nMessage ID: M2\n"
        if tool == "get_gmail_attachment_content" and args["message_id"] == "M2":
            return "x\nBase64 content (1 chars):\n" + base64.b64encode(blob).decode()
        return real(self, tool, **args)

    monkeypatch.setattr(FakeMcp, "call", call)
    run(["scan"])
    capsys.readouterr()
    state = door.load_state()
    assert [r["message_id"] for r in state["docs"].values()] == ["M1"]
    assert state["skipped"] == ["M2"]
    seen.clear()
    run(["scan"])
    assert seen == ["search_gmail_messages"]


def test_a_message_whose_conversion_fails_is_retried(env, monkeypatch, capsys):
    monkeypatch.setattr(door, "MARKITDOWN", "/bin/false")
    run(["scan"])
    assert "conversion failed" in capsys.readouterr().out
    assert door.load_state().get("skipped", []) == []


def test_scan_alone_calls_only_mail_reads(env):
    run(["scan"])
    assert set(FakeMcp.calls) <= {
        "search_gmail_messages",
        "get_gmail_message_content",
        "get_gmail_attachment_content",
    }


def test_mail_unavailable_is_one_line(env, capsys):
    FakeMcp.fail = True
    assert run(["scan"]) == 0
    assert (
        capsys.readouterr().out.strip() == "mail unavailable: Google sign-in required"
    )


def test_report_filed_and_logged_without_facts(env, capsys):
    run(["scan"])
    d = doc_id()
    assert run(["report", d], GOOD) == 0
    assert (
        "Drive: filed in Employment" in (door.HOME / "reports" / f"{d}.md").read_text()
    )
    rec = door.load_state()["docs"][d]
    # The gateway's vault is read-only: the report never writes the log line,
    # the host's log-flush does (issue 917).
    assert rec["status"] == "reported" and rec.get("logged") is not True
    assert not (door.VAULT / "logged.txt").exists()
    assert run(["log-flush"]) == 0
    assert door.load_state()["docs"][d]["logged"] is True
    logged = (door.VAULT / "logged.txt").read_text()
    assert "Employment" in logged and "domains/career.md" in logged
    assert "January" not in logged and "two months" not in logged
    assert "file-1" not in logged  # the Drive reference is never in the vault log


GOOD_ARGS = [
    "--title",
    "Offer letter",
    "--folder",
    "Employment",
    "--page",
    "domains/career.md",
    "--proposal",
    "Add the start date and notice period to the employment section.",
    "--fact",
    'Employment starts early January | "Start date: 4 January 2027" [L3]',
    "--fact",
    'Two months of notice are required | "Notice period: two months" [L4]',
    "--fact",
    'Probation is six months | "Probation lasts six months" [L5]',
]


def test_two_overlapping_reports_both_survive(env, monkeypatch):
    import threading
    import time

    run(["scan"])
    first = doc_id()
    second = "b" * 16
    state = door.load_state()
    state["docs"][second] = {**state["docs"][first], "message_id": "M2"}
    door.save_state(state)
    (door.HOME / "documents" / f"{second}.md").write_text(TEXT)

    real_load = door.load_state

    def slow_load():
        loaded = real_load()
        time.sleep(0.3)  # long enough that an unlocked second run loads the same file
        return loaded

    monkeypatch.setattr(door, "load_state", slow_load)
    codes: list[int] = []
    threads = [
        threading.Thread(target=lambda d=d: codes.append(door.report(d, GOOD_ARGS)))
        for d in (first, second)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    docs = real_load()["docs"]
    assert codes == [0, 0]
    assert docs[first]["status"] == docs[second]["status"] == "reported"


def test_a_report_as_arguments_is_the_same_report_as_stdin():
    assert door.body_from_flags(GOOD_ARGS) == GOOD.strip("\n")


@pytest.mark.parametrize(
    "args",
    [
        GOOD_ARGS[2:],  # no title
        [*GOOD_ARGS, "--title", "again"],  # a field twice
        [*GOOD_ARGS, "--bogus", "x"],  # an unknown flag
        [*GOOD_ARGS, "--fact"],  # a flag without its value
        ["--title", "two\nlines", *GOOD_ARGS[2:]],  # a value on two lines
    ],
)
def test_report_arguments_that_do_not_parse_are_none(args):
    assert door.body_from_flags(args) is None


def test_report_filed_from_arguments(env, capsys):
    run(["scan"])
    d = doc_id()
    assert run(["report", d, *GOOD_ARGS]) == 0
    assert door.load_state()["docs"][d]["status"] == "reported"
    capsys.readouterr()
    assert run(["report", doc_id(), "--title", "x"]) == 3
    assert "report arguments:" in capsys.readouterr().err


def test_scan_ends_with_how_to_report_because_the_reader_cannot_read_the_skill(
    env, capsys
):
    assert run(["scan"]) == 0
    out = capsys.readouterr().out
    guide = out[out.index("=== HOW TO REPORT") :]
    assert "door.py report" in guide and "{baseDir}" not in guide
    assert str(SKILL) in guide
    assert "=== END HOW TO REPORT ===" in guide


def test_a_scan_with_nothing_new_prints_no_guide(env, capsys):
    run(["scan"])
    assert run(["report", doc_id(), *GOOD_ARGS]) == 0
    capsys.readouterr()
    run(["scan"])
    assert "HOW TO REPORT" not in capsys.readouterr().out


def test_log_failure_is_retried(env, capsys):
    run(["scan"])
    d = doc_id()
    (door.VAULT / "bin/log.sh").write_text("exit 1\n")
    assert run(["report", d], GOOD) == 0
    assert run(["log-flush"]) == 1
    assert door.load_state()["docs"][d].get("logged") is not True
    assert f"log line for {d} pending" in capsys.readouterr().err
    (door.VAULT / "bin/log.sh").write_text('echo "$@" >> "$VAULT/logged.txt"\n')
    run(["scan"])
    assert door.load_state()["docs"][d].get("logged") is not True  # the scan never logs
    assert run(["log-flush"]) == 0
    assert door.load_state()["docs"][d]["logged"] is True
    assert run(["log-flush"]) == 0
    assert capsys.readouterr().out.strip().endswith("no log line pending")
    assert (door.VAULT / "logged.txt").read_text().count(d) == 1


def test_log_flush_waits_for_the_model_pass(env, capsys):
    run(["scan"])
    d = doc_id()
    assert run(["report", d], GOOD) == 0
    lock = door.VAULT / ".model-pass"
    lock.touch()
    assert run(["log-flush"]) == 0
    assert "model pass running" in capsys.readouterr().out
    assert door.load_state()["docs"][d].get("logged") is not True
    old = time.time() - 2 * 3600  # a lock the pass left behind past its hour
    os.utime(lock, (old, old))
    assert run(["log-flush"]) == 0
    assert door.load_state()["docs"][d]["logged"] is True


@pytest.mark.parametrize(
    "mutate,needle",
    [
        (
            lambda r: r.replace(
                '"Start date: 4 January 2027" [L3]', '"Start date: 9 March 2027" [L3]'
            ),
            "not on L3",
        ),
        (lambda r: r.replace("[L5]", "[L99]"), "outside the document"),
        (
            lambda r: r.replace(
                '- Probation is six months | "Probation lasts six months" [L5]\n', ""
            ),
            "2 facts",
        ),
        (
            lambda r: r.replace("Two months of notice", "Account 1234 5678 9012 holds"),
            "identifier",
        ),
        (
            lambda r: r.replace(
                "Two months of notice are required", "Write to a@b.example"
            ),
            "identifier",
        ),
        (lambda r: r.replace("domains/career.md", "domains/nope.md"), "does not exist"),
        (lambda r: r.replace("Employment", "../Employment"), "Folder"),
        (lambda r: r.replace("Proposal:", "Note:"), "Proposal"),
    ],
)
def test_report_rejections(env, mutate, needle, capsys):
    run(["scan"])
    d = doc_id()
    assert run(["report", d], mutate(GOOD)) == 3
    assert needle in capsys.readouterr().err
    assert door.load_state()["docs"][d]["status"] == "converted"


def test_unreadable_attachment_is_not_stored(env, monkeypatch, capsys):
    monkeypatch.setattr(door, "MARKITDOWN", "/bin/false")
    run(["scan"])
    assert "conversion failed" in capsys.readouterr().out
    assert door.load_state()["docs"] == {}


def test_the_gate_script_fails_closed_and_the_manifest_pins_markitdown():
    text = ENSURE.read_text()
    assert 'JOB_TOOLS="exec"' in text
    assert "--no-deliver" in text and "refusing:" in text
    (venv, *_) = skill_install.row("doc-door")["setup"]
    assert venv["run"][-1] == "0.1.9" and "markitdown[" in venv["run"][2]


# --- Drive filing -----------------------------------------------------------------------


def reported(capsys):
    run(["scan"])
    d = doc_id()
    assert run(["report", d], GOOD) == 0
    capsys.readouterr()
    return d


def report_text(d):
    return (door.HOME / "reports" / f"{d}.md").read_text()


def test_filing_creates_the_folder_and_uploads_the_original_once(env, capsys):
    d = reported(capsys)
    assert FakeMcp.folders == {"Employment": "fold-1"}
    (up,) = FakeMcp.uploads
    assert up["file_name"] == "offer.pdf" and up["folder_id"] == "fold-1"
    assert base64.b64decode(up["base64_content"]) == PDF
    assert up["content_mime_type"] == "application/pdf"
    assert up["base64_sha256"] == door.hashlib.sha256(PDF).hexdigest()
    assert "Drive: filed in Employment (file-1)" in report_text(d)
    rec = door.load_state()["docs"][d]
    assert rec["drive"] == "filed" and rec["drive_ref"] == "file-1"
    # Later scans never upload it again.
    run(["scan"])
    run(["scan"])
    assert len(FakeMcp.uploads) == 1
    assert FakeMcp.calls.count("create_drive_file") == 1


def test_mail_goes_to_kits_connector_and_every_drive_call_to_the_fleet_one(env, capsys):
    reported(capsys)
    drive = {t: u for t, u in FakeMcp.routes if "drive" in t}
    assert set(drive) == {
        "search_drive_files",
        "create_drive_folder",
        "list_drive_items",
        "create_drive_file",
    }
    assert set(drive.values()) == {door.DRIVE_MCP_URL}
    mail = {u for t, u in FakeMcp.routes if "gmail" in t}
    assert mail == {door.MCP_URL}


def test_the_parent_folder_is_configurable_for_a_folder_the_owner_shared(
    env, capsys, monkeypatch
):
    monkeypatch.setattr(door, "DRIVE_PARENT", "shared-parent")
    seen = []
    real = FakeMcp.drive

    def spy(self, tool, args):
        seen.append((tool, args))
        return real(self, tool, args)

    monkeypatch.setattr(FakeMcp, "drive", spy)
    reported(capsys)
    (search,) = [a for t, a in seen if t == "search_drive_files"]
    assert "'shared-parent' in parents" in search["query"]
    (made,) = [a for t, a in seen if t == "create_drive_folder"]
    assert made["parent_folder_id"] == "shared-parent"


def test_a_folder_id_cached_from_another_drive_is_not_reused(env, capsys):
    run(["scan"])
    d = doc_id()
    state = door.load_state()
    state["folders"] = {"Employment": "kit-drive-folder"}  # the pre-fleet cache shape
    door.save_state(state)
    FakeMcp.folders["Employment"] = "fleet-folder"
    assert run(["report", d], GOOD) == 0
    assert FakeMcp.uploads[0]["folder_id"] == "fleet-folder"


def test_existing_folder_is_reused(env, capsys):
    FakeMcp.folders["Employment"] = "fold-existing"
    reported(capsys)
    assert "create_drive_folder" not in FakeMcp.calls
    assert FakeMcp.uploads[0]["folder_id"] == "fold-existing"


def test_name_collision_gets_a_hash_suffix_and_nothing_is_overwritten(env, capsys):
    FakeMcp.folders["Employment"] = "fold-existing"
    FakeMcp.files["fold-existing"] = ["offer.pdf"]
    d = reported(capsys)
    (up,) = FakeMcp.uploads
    assert up["file_name"] == f"offer-{d[:8]}.pdf"
    assert FakeMcp.files["fold-existing"][0] == "offer.pdf"


def test_suffixed_name_already_there_means_already_filed(env, capsys, monkeypatch):
    run(["scan"])
    d = doc_id()
    FakeMcp.folders["Employment"] = "fold-existing"
    FakeMcp.files["fold-existing"] = ["offer.pdf", f"offer-{d[:8]}.pdf"]
    assert run(["report", d], GOOD) == 0
    assert FakeMcp.uploads == []
    assert door.load_state()["docs"][d]["drive"] == "filed"


def test_refusal_leaves_pending_with_a_reason_and_the_scan_retries(env, capsys):
    FakeMcp.drive_error = "insufficient authentication scopes"
    d = reported(capsys)
    assert "Drive: pending (insufficient authentication scopes)" in report_text(d)
    assert door.load_state()["docs"][d]["status"] == "reported"
    # A scan during the refusal still succeeds and tries again.
    assert run(["scan"]) == 0
    assert "No new documents." in capsys.readouterr().out
    assert FakeMcp.calls.count("create_drive_file") == 0 and not FakeMcp.uploads
    # Consent lands: the next scan files it, exactly once.
    FakeMcp.drive_error = None
    run(["scan"])
    run(["scan"])
    assert len(FakeMcp.uploads) == 1
    assert "Drive: filed in Employment" in report_text(d)


def test_drive_outage_never_fails_report_or_scan(env, capsys, monkeypatch):
    def boom(*a, **k):
        raise OSError("connection refused")

    run(["scan"])
    d = doc_id()
    monkeypatch.setattr(door, "Mcp", boom)
    assert run(["report", d], GOOD) == 0
    assert "Drive: pending (connection refused)" in report_text(d)
    assert door.load_state()["docs"][d]["status"] == "reported"


def test_reason_carries_no_identifier_shaped_text(env, capsys):
    FakeMcp.drive_error = "quota for user a@b.example exceeded 123456789012"
    d = reported(capsys)
    line = [ln for ln in report_text(d).splitlines() if ln.startswith("Drive:")][0]
    assert "a@b.example" not in line and "123456789012" not in line


def test_only_create_and_lookup_drive_tools_are_allowed(env, capsys):
    assert {t for t in door.ALLOWED_TOOLS if "drive" in t} == {
        "search_drive_files",
        "list_drive_items",
        "create_drive_folder",
        "create_drive_file",
    }
    reported(capsys)
    assert {t for t in FakeMcp.calls if "drive" in t} <= door.ALLOWED_TOOLS
    real = object.__new__(REAL_MCP)
    for tool in (
        "update_drive_file",
        "manage_drive_access",
        "set_drive_file_permissions",
        "get_drive_shareable_link",
        "copy_drive_file",
        "send_gmail_message",
    ):
        with pytest.raises(RuntimeError, match="not allowed"):
            REAL_MCP.call(real, tool)


class _Stub(BaseHTTPRequestHandler):
    """Answers POST /mcp/ with 307 -> /mcp, like the Workspace server 2.1.0."""

    seen: list = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _Stub.seen.append((self.path, self.headers.get("Mcp-Session-Id"), body))
        if self.path == "/mcp/":
            self.send_response(307)
            self.send_header("Location", "/mcp")
            self.end_headers()
            return
        out = b""
        if "id" in body:
            result = {"content": [{"type": "text", "text": "pong"}]}
            if body["method"] == "initialize":
                result = {}
            out = json.dumps(
                {"jsonrpc": "2.0", "id": body["id"], "result": result}
            ).encode()
        self.send_response(200 if out else 202)
        self.send_header("Mcp-Session-Id", "sess-1")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


@pytest.mark.parametrize("path", ["/mcp", "/mcp/"])
def test_mcp_client_works_with_and_without_trailing_slash(path):
    _Stub.seen = []
    srv = HTTPServer(("127.0.0.1", 0), _Stub)
    serve(srv)
    try:
        mcp = REAL_MCP(f"http://127.0.0.1:{srv.server_port}{path}")
        assert mcp.call("search_gmail_messages", query="x") == "pong"
    finally:
        stop(srv)
    last = _Stub.seen[-1]
    assert last[0] == "/mcp" and last[1] == "sess-1"  # session header survives
    assert last[2]["params"]["name"] == "search_gmail_messages"


def test_default_url_has_no_trailing_slash():
    assert door.MCP_URL.endswith(":8000/mcp")


def test_default_drive_url_is_the_fleet_connector_not_kits():
    assert door.DRIVE_MCP_URL.endswith(":8000/mcp")
    assert "google-workspace-mcp-fleet" in door.DRIVE_MCP_URL
    assert door.DRIVE_MCP_URL != door.MCP_URL


def test_a_cut_document_names_the_full_path_to_read_the_rest(env, capsys):
    rec = {"subject": "s", "from": "f", "date": "d", "filename": "big.pdf"}
    text = "\n".join(f"line {n} " + "x" * 80 for n in range(1, 400))
    door.show("doc1", rec, text)
    out = capsys.readouterr().out
    cut = next(ln for ln in out.splitlines() if ln.startswith("[cut at L"))
    n = int(cut.split("--from ")[1].split("`")[0])
    assert f"`{SKILL / 'door.py'} show doc1 --from {n}`" in cut
    assert f"L{n - 1}:" in out and f"L{n}:" not in out.replace(cut, "")


# --- list --json: the open documents as fleet items ----------------------------------


def listed(capsys):
    assert run(["list", "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def test_list_of_an_empty_door_is_an_empty_json_list(env, capsys):
    assert not door.HOME.exists()
    assert listed(capsys) == []
    assert not door.HOME.exists()  # a read: nothing is created


def test_list_prints_one_envelope_per_open_document_and_never_its_content(env, capsys):
    run(["scan"])
    capsys.readouterr()
    d = doc_id()
    taken = int((door.HOME / "documents" / f"{d}.pdf").stat().st_mtime)
    [item] = listed(capsys)
    assert item == {
        "id": f"doc-door:{d}",
        "origin": "mail",
        "owner": "reader",
        "class": "life",
        "fingerprint": f"sha256:{d}",
        "acceptance": "a cited report is filed for the document (door.py report)",
        "store": "doc-door",
        "ref": d,
        "state": "report-pending",
        "since": taken,
        "title": None,  # no report yet: no title, and nothing from the mail
    }
    FakeMcp.drive_error = "quota exceeded"
    assert run(["report", d], GOOD) == 0
    capsys.readouterr()
    [item] = listed(capsys)
    assert item["state"] == "drive-pending" and item["title"] == "Offer letter"
    assert item["acceptance"] == "the original is filed in its Drive subject folder"
    assert item["since"] == taken
    text = json.dumps(item)
    for private in ("January", "two months", "offer.pdf", "Your offer", "hr@", "M1"):
        assert private not in text


def test_a_document_the_door_has_finished_is_not_listed(env, capsys):
    run(["scan"])
    assert run(["report", doc_id()], GOOD) == 0
    capsys.readouterr()
    [item] = listed(capsys)
    assert item["state"] == "log-pending"
    assert run(["log-flush"]) == 0
    capsys.readouterr()
    rec = door.load_state()["docs"][doc_id()]
    assert rec["drive"] == "filed" and rec["logged"] is True
    assert listed(capsys) == []


@pytest.mark.parametrize(
    "consent, rec, state",
    [
        (False, {"status": "converted"}, "report-pending"),
        (False, {"status": "reported"}, "drive-pending"),
        (False, {"status": "reported", "drive": "filed"}, "log-pending"),
        (False, {"status": "reported", "drive": "filed", "logged": True}, None),
        (True, {"status": "converted"}, "report-pending"),
        (True, {"status": "reported"}, "drive-pending"),
        (True, {"status": "reported", "drive": "filed"}, "copy-pending"),
        (
            True,
            {"status": "reported", "drive": "filed", "logged": True},
            "copy-pending",
        ),
        (
            True,
            {"status": "reported", "drive": "filed", "copy": "filed"},
            "log-pending",
        ),
        (
            True,
            {"status": "reported", "drive": "filed", "copy": "filed", "logged": True},
            None,
        ),
    ],
)
def test_open_state_follows_what_the_door_still_has_to_do(
    monkeypatch, consent, rec, state
):
    monkeypatch.setattr(drive_upload, "configured", lambda: consent)
    assert door.open_state(rec) == state


def test_list_takes_only_the_json_form():
    with pytest.raises(SystemExit):
        door.main(["door.py", "list"])


# Intent: repo map row C7 (iss-ls-1081) - count the reports the door files and reads
# over 30 days before deciding whether it keeps its own repo.


def test_usage_counts_documents_reports_filed_and_read_in_the_window(env, capsys):
    run(["scan"])
    d = doc_id()
    run(["usage"])
    assert (
        "documents taken in 1, reports filed 0, reports read 0"
        in capsys.readouterr().out
    )
    run(["report", d], GOOD)
    run(["log-flush"])
    capsys.readouterr()
    run(["usage"])
    out = capsys.readouterr().out
    assert "documents taken in 1, reports filed 1, reports read 1" in out
    assert "all time: documents 1, reports filed 1, reports read 1" in out


def test_usage_leaves_out_what_fell_before_the_window(env, capsys):
    run(["scan"])
    d = doc_id()
    run(["report", d], GOOD)
    run(["log-flush"])
    old = time.time() - 31 * 86400
    os.utime(door.HOME / "reports" / f"{d}.md", (old, old))
    state = door.load_state()
    state["docs"][d]["logged_at"] = int(old)
    door.save_state(state)
    capsys.readouterr()
    run(["usage"])
    assert "reports filed 0, reports read 0" in capsys.readouterr().out.splitlines()[0]
    run(["usage", "--days", "60"])
    assert "reports filed 1, reports read 1" in capsys.readouterr().out.splitlines()[0]


def test_usage_takes_only_the_days_option():
    with pytest.raises(SystemExit):
        door.main(["door.py", "usage", "--weeks", "4"])
