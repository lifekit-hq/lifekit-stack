"""Kit's reply check at every stop: card.py stop, the gateway image's Claude Code
Stop hook (compose/openclaw-gateway/managed-settings.json).

Intent: the owner asked for short, sharp replies, and said yes to Kit's proposal: a
hook running the card check and the SOUL.md 75-word budget on every reply, sending
an overlong one back for one rewrite (docs/message-format.md, "Kit chat replies").

The fixtures are real readings from a scratch gateway-image container: one
`openclaw agent --local --agent kit` turn on the claude-cli runtime against a
stand-in model. stop-input*.json is what the Claude Code binary handed the hook at
the draft's stop and at the rewrite's; owner-turn.jsonl and owner-why-turn.jsonl are
that turn's transcript as it stood at the first stop (Claude Code's internal request
records left out), for "What should I eat before the gym tonight?" and "Why was the
brief late this morning?"; scheduled-turn.jsonl is a scheduled run's, from a
scratch gateway's `openclaw cron run`.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
CARD = REPO / "skills/kit-cards/card.py"
FIX = Path(__file__).resolve().parent / "fixtures/kit-reply-check"
SETTINGS = REPO / "compose/openclaw-gateway/managed-settings.json"
sys.path.insert(0, str(REPO / "skills/kit-cards"))
import cardshape  # noqa: E402

# The gym question's draft, as the stand-in model wrote it: an answer line of 11
# words, then 13 bullets of 19 ("-" is no word).
DRAFT_LINES, DRAFT_WORDS = 14, 11 + 13 * 19
# The "why" question's draft: an answer line of 15 words, then 7 bullets of 21.
WORDY_WORDS = 15 + 7 * 21


def records(name: str) -> list[dict]:
    return [json.loads(line) for line in (FIX / name).read_text().splitlines()]


def prompt_id(name: str) -> str:
    return next(r["promptId"] for r in records(name) if r.get("type") == "user")


def draft(name: str) -> str:
    (rec,) = [r for r in records(name) if r.get("type") == "assistant"]
    return "".join(b["text"] for b in rec["message"]["content"] if b["type"] == "text")


def stop(tmp_path, transcript: str | None, **fields):
    """card.py stop on the draft's real stop input, as the stop of the turn in
    the named transcript fixture (None: a missing file), in Kit's workspace
    (tmp_path) unless the fields say otherwise."""
    hook = json.loads((FIX / "stop-input.json").read_text())
    hook["cwd"] = str(tmp_path)
    if transcript:
        hook.update(
            transcript_path=str(FIX / transcript), prompt_id=prompt_id(transcript)
        )
    else:
        hook["transcript_path"] = str(tmp_path / "none.jsonl")
    hook.update(fields)
    return subprocess.run(
        [sys.executable, str(CARD), "stop"],
        input=json.dumps(hook),
        capture_output=True,
        text=True,
        env={**os.environ, "KIT_WORKSPACE": str(tmp_path)},
    )


def decision(r) -> dict | None:
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout) if r.stdout.strip() else None


def test_an_overlong_reply_goes_back_once_naming_each_fault(tmp_path):
    assert json.loads((FIX / "stop-input.json").read_text())[
        "last_assistant_message"
    ] == draft("owner-turn.jsonl")
    d = decision(stop(tmp_path, "owner-turn.jsonl"))
    assert d is not None and d["decision"] == "block"
    assert d["reason"].startswith(
        f"Kit's answer shape: this reply has {DRAFT_LINES} lines, at most 10;"
        f" {DRAFT_WORDS} words, at most 75. Rewrite it once:"
    )


def test_the_rewrite_reason_never_lets_an_overlong_reply_go_back_unchanged(tmp_path):
    # Intent: the owner's decision on the card "Kit's overlong drafts: remove the
    # hook's resend exception?" (LIS-778): a draft or plan gets one rewrite to the
    # budget like any other reply; the owner asks for detail to get the full text.
    d = decision(stop(tmp_path, "owner-turn.jsonl"))
    assert d is not None
    assert "unchanged" not in d["reason"]
    assert d["reason"].endswith(
        "Write only the new reply, with no word about this check."
    )


def test_the_rewrites_stop_lets_it_go_out(tmp_path):
    # Claude Code marks the stop that ends the rewrite (a real reading); the
    # check then lets even a still-long reply go, so a turn is sent back once.
    assert (
        json.loads((FIX / "stop-input-rewrite.json").read_text())["stop_hook_active"]
        is True
    )
    assert decision(stop(tmp_path, "owner-turn.jsonl", stop_hook_active=True)) is None


def test_a_reply_in_the_shape_goes_out(tmp_path):
    rewrite = json.loads((FIX / "stop-input-rewrite.json").read_text())
    r = stop(
        tmp_path,
        "owner-turn.jsonl",
        last_assistant_message=rewrite["last_assistant_message"],
    )
    assert decision(r) is None


def test_words_alone_send_a_reply_back(tmp_path):
    r = stop(
        tmp_path,
        "owner-turn.jsonl",
        last_assistant_message=draft("owner-why-turn.jsonl"),
    )
    d = decision(r)
    assert d is not None
    assert d["reason"].startswith(
        f"Kit's answer shape: this reply has {WORDY_WORDS} words, at most 75."
    )


def test_the_owner_asking_why_lifts_the_word_budget_but_not_the_line_cap(tmp_path):
    assert (
        decision(
            stop(
                tmp_path,
                "owner-why-turn.jsonl",
                last_assistant_message=draft("owner-why-turn.jsonl"),
            )
        )
        is None
    )
    d = decision(stop(tmp_path, "owner-why-turn.jsonl"))
    assert d is not None
    assert d["reason"].startswith(
        f"Kit's answer shape: this reply has {DRAFT_LINES} lines, at most 10. Rewrite"
    )


def test_a_scheduled_run_is_left_alone(tmp_path):
    assert decision(stop(tmp_path, "scheduled-turn.jsonl")) is None


def test_another_agents_stop_is_left_alone(tmp_path):
    other = tmp_path / "career"
    other.mkdir()
    assert decision(stop(tmp_path, "owner-turn.jsonl", cwd=str(other))) is None


def test_a_turn_it_cannot_read_stops_as_it_is(tmp_path):
    assert decision(stop(tmp_path, None)) is None
    assert decision(stop(tmp_path, "owner-turn.jsonl", prompt_id="")) is None


def test_a_folded_details_body_still_counts_toward_the_words():
    folded = "**Yes.**\n<details><summary>More</summary>\n- one two\n</details>"
    assert cardshape.word_count(folded) == 4


def kit_hook_command() -> str:
    (group,) = json.loads(SETTINGS.read_text())["hooks"]["Stop"]
    (hook,) = group["hooks"]
    return hook["command"]


def kit_card_path() -> str:
    rows = yaml.safe_load((REPO / "scripts/agents/manifest.yaml").read_text())["agents"]
    (kit,) = [r for r in rows if r["name"] == "kit"]
    return f"{kit['workspace']}/skills/kit-cards/card.py"


def run_hook(command: str, tmp_path):
    hook = json.loads((FIX / "stop-input.json").read_text())
    hook.update(cwd=str(tmp_path), transcript_path=str(FIX / "owner-turn.jsonl"))
    return subprocess.run(
        ["sh", "-c", command],
        input=json.dumps(hook),
        capture_output=True,
        text=True,
        env={**os.environ, "KIT_WORKSPACE": str(tmp_path)},
    )


def test_the_image_runs_kits_installed_check_at_every_stop(tmp_path):
    command = kit_hook_command()
    assert kit_card_path() in command
    r = run_hook(command.replace(kit_card_path(), str(CARD)), tmp_path)
    assert decision(r)["decision"] == "block"


def test_a_missing_check_never_blocks_a_stop(tmp_path):
    # An image run with no Kit workspace (a canary, a rehearsal) still stops:
    # python3 exits 2 on a missing script, which Claude Code reads as a block.
    missing = str(tmp_path / "gone/card.py")
    r = run_hook(kit_hook_command().replace(kit_card_path(), missing), tmp_path)
    assert r.returncode == 0 and r.stdout == ""
    assert re.search(r"can't open file|No such file", r.stderr)
