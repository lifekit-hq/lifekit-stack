"""Kit's line cap at the gateway (docs/runbook.md, "Kit's line cap at the
gateway"): the intake-door plugin's message_sending hook folds what Kit sends on
Telegram past its 10th visible line into one closed `More` section.

Intent: the daily unrouted check's acceptance for Kit's messages of 27 Dec,
"Kit's message keeps the card shape: at most 10 lines, the answer first". That
day's Sunday review reached the owner as 11 lines: its run was denied exec, and
the shape check a run makes on its draft is itself an exec call. The message is
the real one of fixtures/kit-sunday-review-2026-12-27.json, replayed through the
plugin as the gateway calls it, and the result is counted by the rule's owner,
skills/kit-cards/cardshape.py.
"""

# ruff: noqa: F401, F811 - the shared fixture is imported, then named as an argument
from __future__ import annotations

import json
import subprocess
import sys

from test_intake_door import CHAT, NODE, PATCH, PLUGIN, REPO, needs_node, relay, step

sys.path.insert(0, str(REPO / "skills/kit-cards"))
import cardshape  # noqa: E402

SUNDAY = json.loads(
    (REPO / "scripts/tests/fixtures/kit-sunday-review-2026-12-27.json").read_text()
)
LINES = SUNDAY["message"]
MESSAGE = "\n".join(LINES)
# The live config's Telegram keys as the deploy applies them: rich messages on
# for Kit's account only.
LIVE = {"channels": {"telegram": PATCH["channels"]["telegram"]}}
KIT_ACCOUNT = "default"


def sent(relay, *messages, calls=(), config=LIVE, account=KIT_ACCOUNT):
    got = step(
        relay,
        "replay",
        agent="kit",
        session=SUNDAY["session_key"],
        calls=list(calls),
        config=config,
        messages=[
            {"session": s, "content": c, "account": account} for s, c in messages
        ],
    )
    return got["sent"]


def visible(text):
    return len(cardshape.text_lines(text))


@needs_node
def test_the_27_dec_sunday_review_reaches_telegram_in_ten_lines_with_none_lost(relay):
    # A run whose calls the gateway never saw denied (exec-single refuses a
    # line before OpenClaw sees it) keeps all 11 lines up to the cap.
    (out,) = sent(relay, (SUNDAY["session_key"], MESSAGE))
    assert out == {
        "content": "\n".join(
            LINES[:12]
            + [
                "<details><summary>More</summary>",
                "",
                "The fault note to the crew also needs exec, so it wasn't sent either.",
                "",
                "To fix it, add `python3`, `node` and `cat` for these workspace"
                ' scripts to the exec allowlist. Or set `tools.exec.mode="full"`'
                " for trusted automation.",
                "",
                "</details>",
            ]
        )
    }
    assert visible(MESSAGE) == 11
    assert cardshape.message_faults(out["content"]) == []
    assert out["content"].startswith(LINES[0])


@needs_node
def test_the_cap_counts_what_the_exec_policy_rule_left(relay):
    # The run as it happened: OpenClaw denied six calls, so the lines that carry
    # its exec policy go first, and the eight left fit the cap unfolded.
    (out,) = sent(relay, (SUNDAY["session_key"], MESSAGE), calls=SUNDAY["calls"])
    assert out == {"content": "\n".join([LINES[0], ""] + LINES[4:11])}
    assert "<details>" not in out["content"]


@needs_node
def test_a_message_at_the_cap_goes_out_as_written(relay):
    ten = "\n".join(LINES[:13])
    assert visible(ten) == 10
    assert sent(relay, (SUNDAY["session_key"], ten)) == [None]


@needs_node
def test_kits_chat_replies_are_folded_too(relay):
    (out,) = sent(relay, (CHAT, MESSAGE))
    assert visible(out["content"]) == 10
    assert "<summary>More</summary>" in out["content"]


@needs_node
def test_only_kit_on_an_account_that_renders_sections_is_folded(relay):
    # Every job's failure alert goes out through Kit's account
    # (scripts/cron/manifest.yaml, failure_alert), the reader's doc-door too.
    reader = "agent:reader:cron:4a0e3c25-5555-4666-8777-a88899990000:run:9d7f2b16-6666-4777-8888-b99900001111"
    other_agent = sent(relay, (reader, MESSAGE))
    # With rich messages off, a <details> tag would reach the owner as text.
    off = {"channels": {"telegram": {"accounts": {"default": {"richMessages": False}}}}}
    plain = sent(relay, (CHAT, MESSAGE), config=off)
    ledger = "agent:finance:telegram:direct:123456789"
    own_account = sent(relay, (ledger, MESSAGE), account="finance")
    assert other_agent == [None] and plain == [None] and own_account == [None]


@needs_node
def test_sections_past_the_cap_open_inside_the_fold(relay):
    # The rich Sunday review's shape (scripts/cron/messages/sunday-review-rich-block.md)
    # with three lines too many above its folded sections.
    facts = [
        "**Sunday review · Sun 27 Dec**",
        "Gym: 2/3 sessions",
        "Food: 5/7 days logged",
        "Floors: interview 3/7, learning 4/7, body 2/7, fleet 6/7",
        "Body: energy 3.4, sleep 5 good, mood 4 good",
        "Meals: 7 lunches, 7 dinners, 5 breakfasts",
        "Week: dentist Tue clashes with gym",
        "Intents: 1 ends this week",
        "Experiments: 1 due",
        "Journal: 4 lines",
        "Mail: 2 replies waiting",
        "Learning: 3 lessons",
    ]
    shopping = [
        "<details><summary>Shopping list</summary>",
        "",
        "- chicken 2 kg, rice 1 kg",
        "- buckwheat 1 kg, eggs 20",
        "",
        "</details>",
    ]
    (out,) = sent(relay, (SUNDAY["session_key"], "\n".join(facts + shopping)))
    assert out == {
        "content": "\n".join(
            facts[:9]
            + [
                "",
                "<details><summary>More</summary>",
                "",
                *facts[9:],
                "Shopping list",
                "- chicken 2 kg, rice 1 kg",
                "- buckwheat 1 kg, eggs 20",
                "",
                "</details>",
            ]
        )
    }
    assert visible(out["content"]) == 10


@needs_node
def test_a_code_block_cut_by_the_fold_is_closed_and_opened_again(relay):
    reply = "\n".join(
        ["The digest's cron row runs at 09:00 and 17:00:", "```"]
        + [f"line {n}" for n in range(1, 12)]
        + ["```"]
    )
    (out,) = sent(relay, (CHAT, reply))
    head, fold = out["content"].split("<details><summary>More</summary>")
    assert head.rstrip().endswith("line 6\n```")
    assert fold.strip().startswith("```\nline 7")
    assert fold.count("```") == 2
    assert visible(out["content"]) == 10


# The plugin's own count of visible lines, run on the messages above.
COUNT = r"""
import { readFileSync } from "node:fs";
const shape = await import(process.env.SHAPE);
const texts = JSON.parse(readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify({
  max: shape.MAX_LINES,
  counts: texts.map((t) => shape.textLines(t).length),
}));
"""


@needs_node
def test_the_plugin_counts_lines_as_cardshape_does():
    texts = [
        MESSAGE,
        "\r\n".join(LINES),
        "Today\n<details><summary>Day plan</summary>\n\n- 09:00 a\n- 10:00 b\n\n</details>\nNext",
        "One two\x85three\n\n\n",
        "<details>no summary</details>\nafter",
    ]
    r = subprocess.run(
        [NODE, "--input-type=module", "-e", COUNT],
        input=json.dumps(texts),
        env={"SHAPE": (PLUGIN / "card-shape.js").as_uri()},
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    got = json.loads(r.stdout)
    assert got == {
        "max": cardshape.MAX_LINES,
        "counts": [len(cardshape.text_lines(t)) for t in texts],
    }
