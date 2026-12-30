"""Kit's push of another agent's decision (skills/kit-cards/card.py push, the
needs-you-push cron row and its gate, scripts/needs-you-push-gate/gate.js).

Intent: the owner's ask of 30 Dec 2026, after the finance agent asked Kit for a
decision that needed the owner and nothing reached their chat until they asked:
a decision another agent needs reaches the owner's Telegram chat as it opens,
with the Decide button, so the owner submits the decision there. Decisions only,
never single tool calls; between 22:00 and 08:00 Dublin it waits for the morning
brief. The entry below has the shape of that day's A2A entry in Kit's ledger.
"""

from __future__ import annotations

import datetime
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO = Path(__file__).resolve().parents[2]
CARD = REPO / "skills/kit-cards/card.py"
NEEDS_YOU = REPO / "skills/needs-you/needs_you.py"
GATE = REPO / "scripts/needs-you-push-gate/gate.js"
sys.path.insert(0, str(REPO / "skills/kit-cards"))
import cardshape  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_cron_reconcile as rc  # noqa: E402

TODAY = "2026-12-30"
# Winter: Dublin keeps UTC, so these moments read the same on the owner's clock.
OPENED_AT = "2026-12-30T17:28:49Z"
NOW = "2026-12-30T17:29:30Z"
LEDGER_ASK = {
    "id": "tool-rule-for-every-agent",
    "ask": "Apply the new tool rule to every agent, not only Ledger?",
    "options": ["Every agent (Recommended)", "Only Ledger"],
    "origin": "a2a:finance",
    "context": "Ledger asked in an A2A ask; the rule is live for Ledger since this morning",
    "opened": TODAY,
    "opened_at": OPENED_AT,
}
OLDER = {
    "id": "renew-gym-membership",
    "ask": "Renew the gym membership for 2027?",
    "options": ["Renew (Recommended)", "Let it lapse"],
    "origin": "main",
    "opened": "2026-12-28",
    "asked": ["2026-12-28", "2026-12-29"],
}


@pytest.fixture
def ws(tmp_path):
    (tmp_path / "state").mkdir()
    (tmp_path / "needs-you").mkdir()
    write_ledger(tmp_path, [LEDGER_ASK])
    return tmp_path


def write_ledger(ws, rows):
    (ws / "needs-you/open.json").write_text(json.dumps(rows))


def ledger(ws):
    return json.loads((ws / "needs-you/open.json").read_text())


def env(ws):
    return {
        **os.environ,
        "KIT_WORKSPACE": str(ws),
        "NEEDS_YOU_DIR": str(ws / "needs-you"),
    }


def card(ws, *args):
    res = subprocess.run(
        [sys.executable, str(CARD), *args], capture_output=True, text=True, env=env(ws)
    )
    assert res.returncode == 0, res.stderr
    return res.stdout.strip()


def check(ws, now=NOW):
    return card(ws, "push", "--check", "--now", now)


def push(ws, now=NOW):
    return json.loads(card(ws, "push", "--now", now))


def buttons(out):
    return [
        [(b["label"], b["action"]["value"]) for b in blk["buttons"]]
        for blk in out["presentation"]["blocks"]
    ]


def test_a_decision_another_agent_asked_for_is_pushed_with_the_decide_button(ws):
    assert check(ws) == "PUSH wake tool-rule-for-every-agent"
    out = push(ws)
    assert out["send"] is True
    assert out["content"].splitlines() == [
        "New decision from finance",
        "1. Apply the new tool rule to every agent, not only Ledger?",
    ]
    assert buttons(out) == [[("Decide (1)", "ny:decide")]]


def test_the_push_counts_as_the_days_ask_so_it_goes_once(ws):
    push(ws)
    assert ledger(ws)[0]["asked"] == [TODAY]
    assert push(ws) == {"send": False}
    assert check(ws) == "PUSH idle"


def test_the_gates_check_writes_nothing(ws):
    before = (ws / "needs-you/open.json").read_bytes()
    assert check(ws).startswith("PUSH wake")
    assert (ws / "needs-you/open.json").read_bytes() == before


# A subagent's decision comes up in Kit's Telegram chat, where the owner is, and a
# main or telegram one was asked where it opened: only an A2A ask needs the push.
@pytest.mark.parametrize("origin", ["main", "telegram", "subagent"])
def test_only_a_decision_from_another_agent_is_pushed(ws, origin):
    write_ledger(ws, [{**LEDGER_ASK, "origin": origin}])
    assert check(ws) == "PUSH idle"
    assert push(ws) == {"send": False}


@pytest.mark.parametrize(
    "extra",
    [
        {"asked": ["2026-12-30"]},  # a digest or a push listed it already
        {"moved": "2026-12-29"},  # it waits on the Monday card
    ],
)
def test_a_decision_already_listed_or_moved_is_not_pushed(ws, extra):
    write_ledger(ws, [{**LEDGER_ASK, **extra}])
    assert check(ws) == "PUSH idle"


def test_an_entry_without_its_opening_moment_is_not_pushed(ws):
    # Entries written before the ledger kept the moment, and mail replies.
    old = {k: v for k, v in LEDGER_ASK.items() if k != "opened_at"}
    write_ledger(ws, [old])
    assert check(ws) == "PUSH idle"


@pytest.mark.parametrize(
    "opened_at,now,pushed",
    [
        # Winter, Dublin on UTC.
        ("2026-12-30T07:40:00Z", "2026-12-30T08:01:00Z", False),  # opened at 07:40
        ("2026-12-30T08:00:00Z", "2026-12-30T08:00:30Z", True),
        ("2026-12-30T21:58:00Z", "2026-12-30T21:59:00Z", True),
        ("2026-12-30T21:30:00Z", "2026-12-30T22:00:00Z", False),  # seen at 22:00
        # Summer, Dublin on UTC+1: the owner's clock decides, not the server's.
        ("2026-07-01T06:50:00Z", "2026-07-01T07:01:00Z", False),  # opened at 07:50
        ("2026-07-01T07:05:00Z", "2026-07-01T07:06:00Z", True),  # 08:05 in Dublin
        ("2026-07-01T20:55:00Z", "2026-07-01T21:01:00Z", False),  # seen at 22:01
    ],
)
def test_a_decision_opened_or_seen_at_night_waits_for_the_morning_brief(
    ws, opened_at, now, pushed
):
    write_ledger(ws, [{**LEDGER_ASK, "opened": opened_at[:10], "opened_at": opened_at}])
    want = "PUSH wake tool-rule-for-every-agent" if pushed else "PUSH idle"
    assert check(ws, now=now) == want


@pytest.mark.parametrize(
    "now,pushed",
    [("2026-12-30T11:00:00Z", True), ("2026-12-30T11:01:00Z", False)],
)
def test_a_decision_is_pushed_only_within_the_hour_it_opened(ws, now, pushed):
    # A row that failed or was paused for longer leaves old news to the digest.
    write_ledger(ws, [{**LEDGER_ASK, "opened_at": "2026-12-30T10:00:00Z"}])
    assert check(ws, now=now).startswith("PUSH wake") is pushed


def test_the_push_lists_only_new_decisions_and_its_button_counts_what_a_tap_asks(ws):
    career = {
        **LEDGER_ASK,
        "id": "interview-slot",
        "ask": "Take the Thursday 15:00 interview slot?",
        "origin": "a2a:career",
        "opened_at": "2026-12-30T17:29:05Z",
    }
    write_ledger(ws, [OLDER, LEDGER_ASK, career])
    out = push(ws)
    text = out["content"]
    assert text.splitlines() == [
        "2 new decisions from career, finance",
        "1. Apply the new tool rule to every agent, not only Ledger?",
        "2. Take the Thursday 15:00 interview slot?",
        "+ 1 waiting from before",
    ]
    assert buttons(out) == [[("Decide (3)", "ny:decide")]]
    assert cardshape.message_faults(text) == []
    assert cardshape.presentation_faults(out["presentation"]) == []
    # The older decision keeps its own days: only a digest lists it.
    older = next(e for e in ledger(ws) if e["id"] == OLDER["id"])
    assert older["asked"] == OLDER["asked"]


def digest(ws, today=TODAY, hour=17):
    facts = {"date": "Wed 30 Dec", "mail": [], "checks": []}
    out = card(
        ws, "digest", "--today", today, "--hour", str(hour), "--json", json.dumps(facts)
    )
    return json.loads(out)


def test_the_evening_digest_counts_a_pushed_decision_as_asked_earlier_today(ws):
    write_ledger(ws, [{**LEDGER_ASK, "opened_at": "2026-12-30T10:00:00Z"}])
    push(ws, now="2026-12-30T10:01:00Z")
    out = digest(ws, hour=17)
    assert out["content"].splitlines() == [
        "Wed 30 Dec · Needs you (1)",
        "1 asked earlier today",
    ]
    assert buttons(out) == [[("Decide (1)", "ny:decide")]]


def test_the_morning_digest_sends_nothing_when_a_push_sent_what_the_brief_missed(ws):
    write_ledger(ws, [])
    card(ws, "brief", "--today", TODAY, "--json", '{"mail": [], "mail_checked": true}')
    write_ledger(ws, [{**LEDGER_ASK, "opened_at": "2026-12-30T08:40:00Z"}])
    push(ws, now="2026-12-30T08:41:00Z")
    assert digest(ws, hour=9) == {"send": False}


def test_the_moment_needs_you_writes_is_the_one_the_push_reads(ws):
    write_ledger(ws, [])
    res = subprocess.run(
        [sys.executable, str(NEEDS_YOU), "open", "--id", LEDGER_ASK["id"]]
        + ["--ask", LEDGER_ASK["ask"], "--origin", "a2a:finance"]
        + ["--option", "Every agent", "--option", "Only Ledger"],
        capture_output=True,
        text=True,
        env=env(ws),
    )
    assert res.returncode == 0, res.stdout + res.stderr
    at = ledger(ws)[0]["opened_at"]
    opened = datetime.datetime.strptime(at, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=datetime.timezone.utc
    )
    seen = (opened + datetime.timedelta(seconds=30)).isoformat()
    waking = 8 <= opened.astimezone(ZoneInfo("Europe/Dublin")).hour < 22
    want = f"PUSH wake {LEDGER_ASK['id']}" if waking else "PUSH idle"
    assert check(ws, now=seen) == want


# The gate as OpenClaw runs it: the script's body is an async function of `exec`,
# whose `aggregated` is what the command wrote. This stand-in runs the repo's
# card.py for the gate's one command, at a fixed `--now`, on the test's ledger.
GATE_RUNNER = r"""
const fs = require("fs");
const { spawnSync } = require("child_process");
const [src, python, card, now] = process.argv.slice(1).map((a, i) =>
  i === 0 ? fs.readFileSync(a, "utf8") : a,
);
const PREFIX =
  "python3 /home/node/.openclaw/agents/kit/workspace/skills/kit-cards/card.py ";
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const exec = async ({ command }) => {
  process.stderr.write(command + "\n");
  if (!command.startsWith(PREFIX)) return { aggregated: "" };
  const args = command.slice(PREFIX.length).split(" ");
  const r = spawnSync(python, [card, ...args, "--now", now], { encoding: "utf8" });
  return { aggregated: (r.stdout || "") + (r.stderr || "") };
};
new AsyncFunction("exec", src)(exec).then(
  (r) => process.stdout.write(JSON.stringify(r)),
  (e) => process.stdout.write("THROW " + e.message),
);
"""
GATE_CMD = (
    "python3 /home/node/.openclaw/agents/kit/workspace/skills/kit-cards/card.py"
    " push --check"
)


def gate(ws):
    r = subprocess.run(
        ["node", "-e", GATE_RUNNER, str(GATE), sys.executable, str(CARD), NOW],
        capture_output=True,
        text=True,
        env=env(ws),
        check=True,
    )
    out = json.loads(r.stdout) if r.stdout.startswith("{") else r.stdout
    return out, r.stderr.splitlines()


needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="no node")


@needs_node
def test_the_gate_fires_with_the_new_decision_as_its_wake_reason(ws):
    assert gate(ws) == (
        {
            "fire": True,
            "message": "Gate wake reason: new decision tool-rule-for-every-agent",
        },
        [GATE_CMD],
    )


@needs_node
def test_the_gate_stays_quiet_with_nothing_new(ws):
    write_ledger(ws, [{**LEDGER_ASK, "asked": [TODAY]}])
    assert gate(ws) == ({"fire": False}, [GATE_CMD])


@needs_node
def test_the_gate_throws_on_an_answer_it_cannot_read(ws):
    # A broken ledger file: the row shows the error and its failure alert fires,
    # instead of a silent gate that never pushes.
    (ws / "needs-you/open.json").write_text("[{")
    out, ran = gate(ws)
    assert ran == [GATE_CMD]
    assert out.startswith("THROW card.py push --check: Traceback"), out


# The row the deploy creates for this: per minute in the waking hours, Kit's own
# isolated turn with only exec and message, delivering to the owner, gated by the
# repo's gate file.
def test_the_push_row_is_created_gated_and_announcing_to_the_owner(tmp_path):
    box = rc.Box(tmp_path, manifest=None)
    box.run("apply")
    push = box.jobs()["needs-you-push"]
    owner_route = {"channel": "telegram", "accountId": "default", "to": rc.OWNER}
    assert push["agentId"] == "kit" and push["sessionTarget"] == "isolated"
    assert push["schedule"]["expr"] == "* 8-21 * * *"
    assert push["schedule"]["tz"] == "Europe/Dublin"
    assert push["delivery"] == {"mode": "announce", **owner_route, "bestEffort": False}
    assert push["failureAlert"] == {"after": 3, "mode": "announce", **owner_route}
    assert set(push["payload"]["toolsAllow"]) == {"exec", "message"}
    assert push["trigger"] == {"script": GATE.read_text()}
