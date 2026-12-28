"""kit-relay's `errors` sender: the error door's key, one note per new or returning problem.

The sender's rules are the other senders' (test_kit_relay.py); only what is its own is
pinned here: its source, its request-id prefix and that no other key can use it.
Source: the approved plan for LIS-295 (a kit-relay sender `errors`, source `errors`,
request ids err-<project>-<issue>-<reason>).
"""

# ruff: noqa: F401, F811 - the shared fixtures are imported, then named as arguments
import pytest
from test_kit_relay import lines, relay


def test_the_errors_sender_notes_the_inbox_under_its_own_source(relay):
    body = b"Error tracker: new problem in basket: KeyError\nproject: basket\n"
    result = relay.run("note err-basket-12-new", body, ("errors",))
    assert result.returncode == 0, result.stderr
    _, note = lines(result)
    assert note["outcome"] == "created"
    [call] = relay.calls()
    assert call["argv"][:-1] == [
        "note",
        "--request-id",
        "err-basket-12-new",
        "--source",
        "errors",
        "--json",
        "--",
    ]


def test_a_repeated_request_id_is_a_replay_the_inbox_records_once(relay):
    relay.run("note err-basket-12-regressed", b"first\n", ("errors",))
    again = relay.run("note err-basket-12-regressed", b"first\n", ("errors",))
    assert again.returncode == 0
    _, note = lines(again)
    assert note["outcome"] == "replay"


@pytest.mark.parametrize(
    "sender, rid, must_match",
    [
        (("errors",), "cn-1", "err-"),
        (("errors",), "kit-1", "err-"),
        (("connector",), "err-x-1-new", "cn-"),
        ((), "err-x-1-new", "kit-"),
    ],
)
def test_the_errors_key_and_every_other_key_refuse_each_others_prefix(
    relay, sender, rid, must_match
):
    result = relay.run(f"note {rid}", b"body\n", sender)
    assert result.returncode == 64
    assert f"must match {must_match}" in result.stderr.decode()
    assert relay.calls() == []
