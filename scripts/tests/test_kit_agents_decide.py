"""Kit runs the relay's `decide` before any question to the owner
(lifekit-stack#728): a self or ruled verdict is acted on, only a filed call is
asked, and every confirm line cites its decision-matrix row. The rule is in the
AGENTS.md default, the procedure in the `needs-you` skill it points to.

The checks read the repo copies only; the live AGENTS.md is host state (the
operator step in docs/runbook.md, "Persona layer check").
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
AGENTS = REPO / "defaults/agents/kit/workspace/AGENTS.md"
SKILL = REPO / "skills/needs-you/SKILL.md"
KIT_DECIDE = REPO / "scripts/kit-relay/kit_decide.py"
NEEDS_YOU = REPO / "skills/needs-you/needs_you.py"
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
    return AGENTS.read_text(encoding="utf-8") + SKILL.read_text(encoding="utf-8")


def envelopes() -> list[dict]:
    return [json.loads(m) for m in re.findall(r"`(\{\"kind\".*?\})`", text())]


def test_the_relays_call_id_is_a_ledger_id():
    """The ledger entry takes the filed call's id, so relay.sh's request id must
    pass needs_you.py's slug rule."""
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


def test_fits_the_bootstrap_limit():
    limit = json.loads(PLATFORM_PATCH.read_text())["agents"]["defaults"][
        "bootstrapMaxChars"
    ]
    assert len(AGENTS.read_text(encoding="utf-8")) < limit


def test_agents_md_sends_kit_to_the_skill_before_any_decision():
    rules = AGENTS.read_text(encoding="utf-8")
    assert "Read the `needs-you` skill before asking any decision" in rules
    assert "Decide first" in rules and "`decide`" in rules
