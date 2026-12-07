"""Kit's AGENTS.md default runs the relay's `decide` before any question to the
owner (lifekit-stack#728): a self or ruled verdict is acted on, only a filed call
is asked, and every confirm line cites its decision-matrix row.

The checks read the repo default only; the live copy is host state, merged by
the operator step in docs/runbook.md ("Kit decides before it asks").
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
AGENTS = REPO / "defaults/agents/kit/workspace/AGENTS.md"
KIT_DECIDE = REPO / "scripts/kit-relay/kit_decide.py"
NEEDS_YOU = REPO / "skills/needs-you/needs_you.py"
RELAY = REPO / "skills/secondmate-relay/relay.sh"
PLATFORM_PATCH = REPO / "compose/openclaw-gateway/platform.patch.json"

# fleet-policy's rows (system/decision-matrix.md): M1-M20 less M3, M6, M9, M19; H1-H4.
ROWS = {f"M{n}" for n in range(1, 21)} - {"M3", "M6", "M9", "M19"} | {
    f"H{n}" for n in range(1, 5)
}


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def text() -> str:
    return AGENTS.read_text(encoding="utf-8")


def section(heading: str) -> str:
    """From `heading` to the next heading of the same or a higher level."""
    t = text()
    level = heading.split(" ", 1)[0]
    start = t.index(heading + "\n")
    rest = t[start + len(heading) + 1 :]
    stop = re.search(rf"^#{{1,{len(level)}}} ", rest, re.M)
    return heading + "\n" + (rest[: stop.start()] if stop else rest)


def envelopes() -> list[dict]:
    return [json.loads(m) for m in re.findall(r"`(\{\"kind\".*?\})`", text())]


def test_needs_you_decides_before_the_ledger_and_the_ask():
    s = section("### Needs you — decisions waiting on Denys")
    first = s.index("**Decide first.**")
    assert first < s.index("**The ledger is the one record.**")
    assert first < s.index("**Ask in your main session, with `ask_user`.**")
    assert "Before any question to Denys" in s
    assert "relay.sh decide <file>" in s
    assert "kit-relay-decide.v1" in s


def test_each_verdict_says_what_kit_does():
    s = section("### Needs you — decisions waiting on Denys")
    act = s[
        s.index("Act on the verdict:") : s.index("**The ledger is the one record.**")
    ]
    for verdict in (
        "recorded",
        "refused-ruled",
        "refused-repeat",
        "filed",
        "refused",
        "error",
    ):
        assert f"`{verdict}`" in act, verdict
    assert "`filed`: the only verdict you ask about" in act
    # a self or ruled verdict is acted on and recorded, never asked
    ruled = act[act.index("`recorded`") : act.index("`refused-repeat`")]
    assert "never ask" in ruled and "daily note" in ruled and "rows" in ruled


def test_the_ask_quotes_the_filed_calls_id_and_rows():
    s = section("### Needs you — decisions waiting on Denys")
    assert "--id <call id>" in s and "close --id <call id>" in s
    assert '--context "call <call id>, rows <rows>"' in s
    assert "`ask` followed by `(call <id>, rows <rows>)`" in s


def test_the_relays_call_id_is_a_ledger_id():
    """The ledger entry takes the filed call's id, so relay.sh's request id must
    pass needs_you.py's slug rule."""
    src = RELAY.read_text(encoding="utf-8")
    assert 'rid="kit-dec-$(date -u +%Y%m%d)-$(sha256sum "$2" | cut -c1-16)"' in src
    rid = "kit-dec-20261207-" + hashlib.sha256(b"{}").hexdigest()[:16]
    assert load("needs_you_ids", NEEDS_YOU).ID_RE.match(rid)


def test_example_envelopes_are_ones_the_decide_verb_accepts():
    kit_decide = load("kit_decide_under_test", KIT_DECIDE)
    found = envelopes()
    assert {e["kind"] for e in found} == {"self", "call"}
    for env in found:
        argv, fields = kit_decide.argv_of(env, "/fp", "kit", "/home/x", "kit-dec-1")
        assert f"--kind={env['kind']}" in argv
        assert fields["rows"]
    call = next(e for e in found if e["kind"] == "call")
    assert {"boundary", "step", "checked", "options", "rec", "title"} <= set(call)
    assert call["rec"] in call["options"]


def test_every_cited_row_is_a_matrix_row():
    cited = set(re.findall(r"\b([MH]\d+)\b", text()))
    assert cited, "no row cited"
    assert cited <= ROWS, sorted(cited - ROWS)


def test_google_writes_cite_their_rows_and_sign_in_is_an_h3_call():
    s = section("### Google Workspace (email, calendar, docs, sheets, drive, tasks)")
    assert "confirm the parameters" not in s
    sched = next(line for line in s.splitlines() if line.startswith("- Scheduling"))
    assert "M2" in sched and "Never ask" in sched
    other = next(line for line in s.splitlines() if "message to another person" in line)
    assert "H1" in other and "H4" in other and "deleting an event" in other
    sign_in = next(line for line in s.splitlines() if "start_google_auth" in line)
    assert '"boundary":"H3"' in sign_in and "--boundary H3" in sign_in
    assert "docs/google-mcp-setup.md" in sign_in


def test_hard_rules_have_no_blanket_confirm():
    s = section("## Hard rules")
    assert "Confirm sensitive actions" not in s
    rule = next(line for line in s.splitlines() if "No blanket confirms" in line)
    for row in ("H1", "H2", "H3", "H4", "M2", "M4"):
        assert row in rule, row
    assert "never asked" in rule


def test_no_open_ask_on_the_food_targets():
    t = text()
    assert "and ask which one stands" not in t
    assert "the health page's targets stand" in t


def test_fits_the_bootstrap_limit():
    limit = json.loads(PLATFORM_PATCH.read_text())["agents"]["defaults"][
        "bootstrapMaxChars"
    ]
    assert len(text()) < limit
