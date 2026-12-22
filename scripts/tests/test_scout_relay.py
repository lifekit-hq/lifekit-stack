"""The scout's sender on the Kit relay (scripts/kit-relay, scripts/scout).

Intent: the owner's ask to point the scout at the Infinitary Inbox before firstmate's
inbox is deleted: the scout's alerts arrive as notes from its own sender, and no key
can decide them. The relay's general sender tests live in test_kit_relay.py; these
cases sit here so that file stays within its line ratchet.
"""

from __future__ import annotations

import hashlib

import pytest
import test_kit_relay as kit

lines = kit.lines
# Re-exported so pytest finds the fixture in this module.
relay = kit.relay


@pytest.mark.parametrize(
    "rid, source",
    [
        ("scout-broken-harness-2026-11-16", "scout"),
        ("scout-copy-failed-2026-11-16", "scout"),
    ],
)
def test_scout_alerts_reach_the_inbox_under_the_scout_source(relay, rid, source):
    body = b"Lens harness is broken; the scout skipped it.\n"
    result = relay.run(f"note {rid}", body, ("scout",))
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
    assert event["text"] == "Lens harness is broken; the scout skipped it."
    assert f"rid={rid} source={source}" in relay.logged()


def test_no_key_can_decide_for_the_scout(relay):
    """The owner's ask to retire decide with firstmate: the scout's sender has no decide verb."""
    result = relay.run("decide scout-1", b'{"kind":"self"}', ("scout",))
    assert result.returncode == 64
    assert result.stderr.decode() == "kit-relay: refused: unknown verb: decide\n"
    assert relay.calls() == []
