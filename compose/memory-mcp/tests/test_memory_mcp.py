"""memory-mcp (compose/memory-mcp/, MEMO-26): the chat apps' one door into Infinitary.

Intent (MEMO-26's answer, the owner's "send and read" choice): a chat app sends
what to remember into the Infinitary Inbox and reads vault pages, and the vault
stays read-only for it. The gate is compose/mcp-gate/gate.py, tested through
learn-mcp's suite; here only that this service is wired to it.

The vault is a fixture shaped like the real one (root pages, the four knowledge
folders, and the closed folders: agents' notes, archive, audits, sources). The
relay is a stub `ssh` on PATH that records its arguments and stdin, as the host's
kit-relay answers with the result line.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import stat
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SERVICE = HERE.parent
REPO = SERVICE.parents[1]
sys.path.insert(0, str(SERVICE))
sys.path.insert(0, str(REPO / "compose/mcp-gate"))
sys.path.insert(0, str(REPO / "compose/errors-report"))

import memory_server as server  # noqa: E402
import vault  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

TOKEN = "m" * 64
AUTH = {"authorization": f"Bearer {TOKEN}"}
MCP_HEADERS = {
    "accept": "application/json, text/event-stream",
    "content-type": "application/json",
    "mcp-protocol-version": "2025-06-18",
}

PAGES = {
    "CORE.md": "# CORE\nAgents read this first.\n",
    "index.md": "# Index\n- [[domains/profile]]\n- [[domains/health]]\n",
    "log.md": "# Log\n2026-12-20 decision: Portfolio Construction removed.\n",
    "README.md": "# The contract\nOne store per kind.\n",
    "domains/profile.md": "# Profile\nLives in Dublin. Prefers short answers.\n",
    "domains/health.md": "# Health\nTrains three days a week; sleep target 7.5 hours.\n",
    "concepts/no-overengineering.md": "# No overengineering\nBuild the smallest thing; sleep on big designs.\n",
    "system/fleet-openclaw.md": "# Fleet\nKit runs on the VPS.\n",
    "projects/memory/plan.md": "# Memory plan\nThe vault is read-only for chat apps.\n",
    # Closed on purpose: none of these may be searched or read.
    "agents/kit/memory/2026-12-23.md": "- 09:00 owner said the bank PIN hint is sleep\n",
    "archive/old.md": "# Old\nsleep archive\n",
    "audits/2026-12-20.md": "# Audit\nsleep audit\n",
    "sources/paper.md": "# Source\nsleep source\n",
    "inbox.md": "# Inbox\nsleep unsorted\n",
}

# What kit-relay prints on success, the second line being the note result.
RELAY_OK = (
    '{"schema":"kit-relay-received.v1","bytes":40,"sha256":"ab"}\n'
    '{"schema":"kit-relay-note.v1","outcome":"created","id":"evt-1","announced":true}\n'
)
RELAY_REPLAY = RELAY_OK.replace('"created"', '"replay"')

SSH_STUB = """#!/bin/sh
printf '%s\\n' "$*" >"$STUB_DIR/argv"
cat >"$STUB_DIR/stdin"
printf '%s' "$STUB_STDOUT"
printf '%s' "$STUB_STDERR" >&2
exit "${STUB_EXIT:-0}"
"""


@pytest.fixture
def box(tmp_path, monkeypatch):
    root = tmp_path / "vault"
    for rel, text in PAGES.items():
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    secret = tmp_path / "outside.md"
    secret.write_text("# Outside the vault\nsleep secret\n")
    (root / "domains/linked-out.md").symlink_to(secret)
    (root / "domains/linked-in.md").symlink_to(root / "agents/kit/memory/2026-12-23.md")
    stub_dir = tmp_path / "stub"
    stub_dir.mkdir()
    ssh = tmp_path / "bin/ssh"
    ssh.parent.mkdir()
    ssh.write_text(SSH_STUB)
    ssh.chmod(ssh.stat().st_mode | stat.S_IXUSR)
    config = tmp_path / "ssh_config"
    config.write_text("Host relay\n")
    env = {
        "MEMORY_VAULT": str(root),
        "MEMORY_MCP_TOKEN": TOKEN,
        "MEMORY_MCP_SSH_CONFIG": str(config),
        "PATH": f"{ssh.parent}:{os.environ['PATH']}",
        "STUB_DIR": str(stub_dir),
        "STUB_STDOUT": RELAY_OK,
        "STUB_STDERR": "",
        "STUB_EXIT": "0",
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return {"root": root, "stub": stub_dir, "config": config}


@pytest.fixture
def client(box):
    with TestClient(server.build_app(), client=("10.0.0.5", 50000)) as c:
        yield c


def rpc(client, method, params=None, headers=AUTH):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return client.post("/mcp", json=body, headers={**MCP_HEADERS, **headers})


def call(client, tool, **args):
    r = rpc(client, "tools/call", {"name": tool, "arguments": args})
    assert r.status_code == 200, r.text
    return r.json()["result"]


def hits_of(result):
    """A list result arrives as one JSON content block per item."""
    return [json.loads(c["text"]) for c in result["content"]]


def text_of(result):
    return "".join(c["text"] for c in result["content"])


# --- the surface -------------------------------------------------------------------------


def test_the_tools_are_send_search_and_read_and_the_two_reads_are_read_only(client):
    tools = rpc(client, "tools/list").json()["result"]["tools"]
    by_name = {t["name"]: t for t in tools}
    assert set(by_name) == {"send_to_infinitary", "vault_search", "vault_read"}
    assert by_name["vault_search"]["annotations"]["readOnlyHint"] is True
    assert by_name["vault_read"]["annotations"]["readOnlyHint"] is True
    assert by_name["send_to_infinitary"]["annotations"]["readOnlyHint"] is False


def test_a_request_without_the_bearer_gets_401_and_nothing_is_sent(client, box):
    r = rpc(
        client,
        "tools/call",
        {"name": "send_to_infinitary", "arguments": {"note": "remember x"}},
        headers={},
    )
    assert r.status_code == 401
    assert not (box["stub"] / "argv").exists()


# --- send --------------------------------------------------------------------------------


def test_a_note_goes_to_the_relay_under_a_day_and_digest_request_id_with_its_words_unchanged(
    client, box
):
    note = "Remember: the owner prefers answers in two sentences, since Dec 22."
    out = text_of(call(client, "send_to_infinitary", note=note))
    today = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d")
    argv = (box["stub"] / "argv").read_text().split()
    assert argv[:3] == ["-F", str(box["config"]), "relay"]
    assert argv[3] == "note"
    rid = argv[4]
    assert rid.startswith(f"cn-{today}-") and len(rid) == len(f"cn-{today}-") + 16
    assert (box["stub"] / "stdin").read_text() == note
    assert f"Sent to the Infinitary Inbox as {rid}" in out


def test_the_same_note_the_same_day_has_the_same_request_id(box):
    a = server.request_id("same words", dt.date(2026, 12, 24))
    b = server.request_id("same words", dt.date(2026, 12, 24))
    c = server.request_id("same words", dt.date(2026, 12, 25))
    d = server.request_id("other words", dt.date(2026, 12, 24))
    assert a == b and len({a, c, d}) == 3


def test_a_replay_is_reported_as_already_sent(client, box, monkeypatch):
    monkeypatch.setenv("STUB_STDOUT", RELAY_REPLAY)
    out = text_of(call(client, "send_to_infinitary", note="remember y"))
    assert "Already in the Infinitary Inbox" in out and "not sent twice" in out


@pytest.mark.parametrize("note", ["", "   \n", "x" * 8001, "a\x00b"])
def test_an_empty_oversized_or_nul_note_is_refused_before_the_relay_runs(
    client, box, note
):
    result = call(client, "send_to_infinitary", note=note)
    assert result["isError"] is True
    assert not (box["stub"] / "argv").exists()


@pytest.mark.parametrize(
    "code, stderr",
    [
        (75, "kit-relay: refused: rate limit: 30 notes in the last hour"),
        (65, "kit-relay: refused: the Inbox refused the note: too long"),
        (255, "Permission denied (publickey)."),
    ],
)
def test_a_relay_failure_is_an_error_naming_why_and_never_a_success(
    client, box, monkeypatch, code, stderr
):
    monkeypatch.setenv("STUB_EXIT", str(code))
    monkeypatch.setenv("STUB_STDERR", stderr + "\n")
    result = call(client, "send_to_infinitary", note="remember z")
    assert result["isError"] is True
    assert stderr[:40] in text_of(result)
    assert "Sent to" not in text_of(result)


# --- read --------------------------------------------------------------------------------


def test_search_finds_pages_holding_every_word(client):
    hits = hits_of(call(client, "vault_search", query="sleep target"))
    assert [h["path"] for h in hits] == ["domains/health.md"]
    assert hits[0]["line"] == 2 and "sleep target 7.5 hours" in hits[0]["snippet"]


def test_search_ranks_a_page_whose_path_matches_above_one_that_only_mentions_it(client):
    paths = [h["path"] for h in hits_of(call(client, "vault_search", query="health"))]
    assert paths == ["domains/health.md", "index.md"]


def test_search_never_reaches_a_closed_folder_or_a_link_out_of_the_allowlist(client):
    hits = hits_of(call(client, "vault_search", query="sleep"))
    assert hits
    for h in hits:
        assert h["path"].split("/")[0] in ("domains", "concepts", "system", "projects")
    joined = json.dumps(hits)
    for closed in ("agents/", "archive/", "audits/", "sources/", "inbox.md", "linked-"):
        assert closed not in joined


def test_search_needs_one_to_eight_words(client):
    assert call(client, "vault_search", query="   ")["isError"] is True
    assert call(client, "vault_search", query="a " * 9)["isError"] is True


@pytest.mark.parametrize(
    "path, first_line",
    [
        ("CORE.md", "# CORE"),
        ("domains/profile.md", "# Profile"),
        ("projects/memory/plan.md", "# Memory plan"),
        (" domains/health.md ", "# Health"),
    ],
)
def test_a_knowledge_page_reads_whole(client, path, first_line):
    assert text_of(call(client, "vault_read", path=path)).startswith(first_line)


@pytest.mark.parametrize(
    "path",
    [
        "agents/kit/memory/2026-12-23.md",
        "archive/old.md",
        "audits/2026-12-20.md",
        "sources/paper.md",
        "inbox.md",
        "../outside.md",
        "domains/../agents/kit/memory/2026-12-23.md",
        "/etc/passwd",
        "domains/linked-out.md",
        "domains/linked-in.md",
        "domains/missing.md",
        "domains",
        "CORE.md/../../etc/passwd",
        ".git/config",
        "",
    ],
)
def test_a_closed_missing_or_escaping_path_reads_nothing(client, path):
    result = call(client, "vault_read", path=path)
    assert result["isError"] is True
    assert "sleep" not in text_of(result) and "PIN" not in text_of(result)


def test_a_long_page_is_cut_with_a_marker(client, box):
    (box["root"] / "domains/long.md").write_text("x" * (vault.MAX_READ + 500))
    out = text_of(call(client, "vault_read", path="domains/long.md"))
    assert out.endswith("[truncated]\n") and len(out) < vault.MAX_READ + 50


# --- ready -------------------------------------------------------------------------------


def test_ready_names_what_is_missing(box, monkeypatch):
    assert server.ready() == ""
    box["config"].unlink()
    assert server.ready() == "no relay key"
    monkeypatch.setenv("MEMORY_VAULT", str(box["root"] / "nowhere"))
    assert server.ready() == "no vault"
    monkeypatch.setenv("MEMORY_MCP_TOKEN", "")
    assert server.ready() == "no MEMORY_MCP_TOKEN"
