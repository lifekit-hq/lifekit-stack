"""kit-relay's `connector` sender (MEMO-26): memory-mcp's key, the chat apps' one door
into the Infinitary Inbox. The sender's rules are the other senders' (test_kit_relay.py);
only what is its own is pinned here: its source, its request-id prefix and that no
other key can use it.
"""

# ruff: noqa: F401, F811 - the shared fixtures are imported, then named as arguments
import hashlib

import pytest
from test_kit_relay import lines, relay


def test_the_connector_notes_the_inbox_under_its_own_source(relay):
    body = b"Remember: the owner prefers answers in two sentences.\n"
    result = relay.run("note cn-20261224-0a1b2c3d4e5f6a7b", body, ("connector",))
    assert result.returncode == 0, result.stderr
    received, note = lines(result)
    assert received["sha256"] == hashlib.sha256(body).hexdigest()
    assert note["outcome"] == "created"
    [call] = relay.calls()
    assert call["argv"][:-1] == [
        "note",
        "--request-id",
        "cn-20261224-0a1b2c3d4e5f6a7b",
        "--source",
        "connector",
        "--json",
        "--",
    ]


@pytest.mark.parametrize(
    "sender, rid, must_match",
    [
        (("connector",), "kit-1", "cn-"),
        (("connector",), "oc-1", "cn-"),
        ((), "cn-1", "kit-"),
        (("openclaw",), "cn-1", "oc-"),
    ],
)
def test_the_connector_and_every_other_key_refuse_each_others_prefix(
    relay,
    sender,
    rid,
    must_match,
):
    result = relay.run(f"note {rid}", b"body\n", sender)
    assert result.returncode == 64
    assert f"must match {must_match}" in result.stderr.decode()
    assert relay.calls() == []
