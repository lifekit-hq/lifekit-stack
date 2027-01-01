"""auth-mode.sh deletes its verification turn's session once the turn ends.

The owner asked that no check leave a chat in Kit's session list, after deploy
smoke and proof chats piled up there (the auth check's own auth-check-... chats
among them). Every switch runs a real turn per check agent in a fresh
agent:<id>:proof-auth-check-<time> session; auth-mode.sh deletes it right after
the turn, whatever the turn answered. A failed delete is said on stderr and
leaves the switch to the turn's verdict. These tests use test_openclaw_auth.py's
`box` fixture, whose fake `docker` answers `sessions delete` with the live
gateway's answers (fixtures/openclaw-session-delete).
"""

from __future__ import annotations

import test_openclaw_auth as auth

# pytest finds a fixture by module attribute; importing it by name trips ruff F811.
box = auth.box


def check_turns_and_deletes(calls):
    turns, deletes = [], []
    for i, call in enumerate(calls):
        words = call.split()
        if "openclaw" not in words:
            continue
        cmd = words[words.index("openclaw") + 1 :]
        if cmd[0] == "agent":
            turns.append(
                (i, cmd[cmd.index("--agent") + 1], cmd[cmd.index("--session-key") + 1])
            )
        elif cmd[:2] == ["sessions", "delete"]:
            deletes.append((i, cmd[2:]))
    return turns, deletes


def test_each_check_turns_session_is_deleted_right_after_it(box):
    proc = box.auth("subscription")
    turns, deletes = check_turns_and_deletes(box.calls())
    assert [agent for _, agent, _ in turns] == ["kit", "finance"]  # AUTH_CHECK_AGENTS
    assert len(deletes) == 2
    for (turn_at, agent, key), (delete_at, args) in zip(turns, deletes):
        assert key.startswith(f"agent:{agent}:proof-auth-check-")
        assert args == [key.lower(), "--agent", agent, "--yes", "--json"]
        assert turn_at < delete_at
    assert deletes[0][0] < turns[1][0]
    assert "could not delete" not in proc.stderr


def test_a_failed_check_turns_session_is_deleted_too(box):
    box.flag("_turn_fails_on_claude-cli")
    box.auth("subscription", expect=1)
    turns, deletes = check_turns_and_deletes(box.calls())
    ((turn_at, agent, key),) = turns  # the first failed turn ends the check
    assert agent == "kit"
    ((delete_at, args),) = deletes
    assert args[0] == key.lower() and turn_at < delete_at


def test_a_session_it_cannot_delete_is_said_and_the_switch_stands(box):
    box.flag("_delete_unreachable")
    proc = box.auth("subscription")
    turns, _ = check_turns_and_deletes(box.calls())
    key = turns[0][2].lower()
    assert (
        f"auth-mode: could not delete the session {key} (Gateway not reachable at "
        f"ws://127.0.0.1:9 (ECONNREFUSED).); it stays in kit's chat list until: "
        f"openclaw sessions delete {key} --agent kit --yes"
    ) in proc.stderr
    assert "verification turn on kit: ok on claude-cli" in proc.stderr
