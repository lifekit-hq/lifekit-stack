"""The owner's lens routines (docs/runbook.md, "Kit's lens routines").

The owner asked for their lens in the today brief, the Sunday review, a
nightly journal prompt and a first-Sunday monthly review, with the words on the
vault lens page so a page edit changes the next run with no deploy. The repo
carries only the hooks, and these tests hold the reconciler to them, through
test_cron_reconcile's Box and fake_cron_gateway.py.
"""

from __future__ import annotations

import yaml
from test_cron_reconcile import MODEL, OWNER, REPO, Box, reconcile, table

LENS_PAGE = "/home/node/memory/concepts/gavin-cook-lens.md"


def lens_file(name: str) -> str:
    return (REPO / "scripts/cron/messages" / name).read_text().rstrip("\n")


def test_reapplying_the_today_brief_keeps_one_lens_block_and_replaces_an_old_one():
    declared = yaml.safe_load(reconcile.MANIFEST.read_text())
    (row,) = [j for j in declared["jobs"] if j["name"] == "today-brief"]
    blocks = row["turn"]["message_block"]
    ctx = {"model": MODEL, "live": {}}
    prompt = "Today brief (Kit).\n\nIf all are empty, reply exactly NO_REPLY.\n"
    watch = lens_file("today-brief/watch-block.md")
    lens = lens_file("today-brief/lens-block.md")
    card = lens_file("today-brief/rich-block.md")
    step = lens_file("today-brief/goal-step-block.md")
    new, why = reconcile.block_message(prompt, blocks, ctx)
    assert why == ""
    assert new == (
        prompt.rstrip("\n")
        + "\n\n"
        + watch
        + "\n\n"
        + lens
        + "\n\n"
        + step
        + "\n\n"
        + card
    )
    again, _ = reconcile.block_message(new, blocks, ctx)
    assert again == new
    # A stale lens block holding the routine's own words: apply swaps in the
    # declared hook and leaves the watch list alone.
    old = (
        "<<LENS\nLens line: read the owner's lens page " + LENS_PAGE + " with"
        " memory_get. Add one line directly under the Plan section.\nLENS>>"
    )
    fixed, _ = reconcile.block_message(new.replace(lens, old), blocks, ctx)
    assert fixed == new
    broken, why = reconcile.block_message(prompt + "<<LENS\n", blocks, ctx)
    assert broken is None and "<<LENS" in why


SUNDAY_PROMPT = (
    "Sunday week review + meal prep for Denys (Kit). Europe/Dublin. One Telegram message,"
    " max 14 lines, no preamble, no closing line. Read-only except where stated.\n\n"
    "{step}\n"
    "2. Meal prep for the coming week: run `node /home/node/.openclaw/agents/kit/"
    "workspace/scripts/meal.js --list`.\n"
    "3. Coming week: deadlines due in the next 7 days.\n\n"
    "{intents}"
)


def test_apply_adds_the_lens_block_after_the_standing_intents_in_the_sunday_review(
    tmp_path,
):
    # The live Sunday review carries the gym step and the standing intents
    # block already; apply adds only the lens hook, after them.
    declared = yaml.safe_load(reconcile.MANIFEST.read_text())
    (row,) = [j for j in declared["jobs"] if j["name"] == "sunday-review"]
    box = Box(tmp_path, manifest=yaml.safe_dump({**declared, "jobs": [row]}))
    intents = lens_file("sunday-review-intents-block.md")
    prompt = SUNDAY_PROMPT.format(
        step=lens_file("sunday-review/gym-food-step.md"), intents=intents
    )
    box.add_raw(
        {
            "id": "sr1",
            "name": "sunday-review",
            "agentId": "kit",
            "enabled": True,
            "payload": {
                "kind": "agentTurn",
                "message": prompt,
                "model": MODEL,
                "toolsAllow": ["*"],
            },
        }
    )
    state, detail = table(box.run("--check"))["sunday-review"]
    assert state == "drift" and "lacks the declared block" in detail, detail
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    msg = box.jobs()["sunday-review"]["payload"]["message"]
    # The 14-line sentence gives way to the rich message's, and the RICH block follows the lens block.
    assert msg == (
        prompt.replace(
            "One Telegram message, max 14 lines, no preamble, no closing line.",
            lens_file("sunday-review/rich-head.md"),
        )
        + "\n\n"
        + lens_file("sunday-review/lens-block.md")
        + "\n\n"
        + lens_file("sunday-review-rich-block.md")
    )
    assert "max 14 lines" not in msg
    assert "message" not in box.jobs()["sunday-review"]["payload"]["toolsAllow"]
    assert "file_intake" in box.jobs()["sunday-review"]["payload"]["toolsAllow"]
    r = box.run("--check")
    assert r.returncode == 0, r.stdout + r.stderr
    assert table(r)["sunday-review"] == ("ok", "agrees (sr1)")


def test_apply_creates_the_evening_journal_prompt_worded_by_the_lens_page(tmp_path):
    declared = yaml.safe_load(reconcile.MANIFEST.read_text())
    (row,) = [j for j in declared["jobs"] if j["name"] == "evening-journal"]
    box = Box(tmp_path, manifest=yaml.safe_dump({**declared, "jobs": [row]}))
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    job = box.jobs()["evening-journal"]
    assert job["agentId"] == "kit"
    assert job["schedule"]["expr"] == "30 21 * * *"
    assert job["schedule"]["tz"] == "Europe/Dublin"
    assert job["delivery"]["channel"] == "telegram" and job["delivery"]["to"] == OWNER
    payload = job["payload"]
    assert payload["toolsAllow"] == ["memory_get", "exec", "file_intake"]
    assert payload["message"] == lens_file("evening-journal.md")
    assert f"{LENS_PAGE} with memory_get" in payload["message"]
    assert '"Evening journal" section' in payload["message"]
    box.calls.unlink()
    r = box.run("--check")
    assert r.returncode == 0, r.stdout + r.stderr
    assert box.writes() == []


def test_apply_creates_the_first_sunday_monthly_review_worded_by_the_lens_page(
    tmp_path,
):
    # Intent (the owner's lens-loop spec, Dec 25, 2026): on the first Sunday of
    # the month, last month against the month before, with the counts from
    # lens.py and the words from the page's Monthly review section.
    declared = yaml.safe_load(reconcile.MANIFEST.read_text())
    (row,) = [j for j in declared["jobs"] if j["name"] == "monthly-review"]
    box = Box(tmp_path, manifest=yaml.safe_dump({**declared, "jobs": [row]}))
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    job = box.jobs()["monthly-review"]
    assert job["agentId"] == "kit"
    # croner's n-th weekday: the first Sunday of every month.
    assert job["schedule"]["expr"].split()[2:] == ["*", "*", "0#1"]
    assert job["schedule"]["tz"] == "Europe/Dublin"
    assert job["delivery"]["channel"] == "telegram" and job["delivery"]["to"] == OWNER
    payload = job["payload"]
    assert payload["toolsAllow"] == ["memory_get", "exec"]
    message = payload["message"]
    assert message == lens_file("monthly-review.md")
    assert f"{LENS_PAGE} with memory_get" in message
    assert '"Monthly review" section' in message
    # The check holds the row's commands to Kit's exec grants and its vault
    # reads to memory_get: lens.py, wger.py and relay.sh steps run unasked in a
    # cron run.
    box.calls.unlink()
    r = box.run("--check")
    assert r.returncode == 0, r.stdout + r.stderr
    assert box.writes() == []


LIVE_PLAN_STEP = (
    "7. Plan: read the day's note. Learning is not yours: it reaches Denys only from"
    " learnclaw, in its own chat. Never add a learning objective, practical output,"
    ' goal, topic or exercise; learning blocks stay labelled "learning (learnclaw)".'
    ' If the note is missing, say once "Plan note'
    " missing\" and build a short plan from today's calendar alone (mark assumed"
    ' blocks "(assumed)"). Never ask him anything; never add reminders.\n\n'
)


def test_the_owners_today_brief_prompt_becomes_the_rich_message_prompt():
    # LIS-585 part kit-brief-rich: the live prompt's Message section (12 lines,
    # "(assumed)" blocks) gives way to the RICH block; the row's other words stay.
    declared = yaml.safe_load(reconcile.MANIFEST.read_text())
    (row,) = [j for j in declared["jobs"] if j["name"] == "today-brief"]
    spec = row["turn"]["message_patch"]
    ctx = {"model": MODEL, "live": {}}
    prompt = (
        "Today brief for the owner (Kit).\n\n2. Gym: run gym.py plan.\n"
        + lens_file("today-brief/google-rule.md")
        + "\n"
        + LIVE_PLAN_STEP
        + "Message (Telegram, max 12 lines, no preamble, no closing line):\n"
        'Line 1: "Today, <Weekday D Mon>" + gym split on gym days.\n'
        "If calendar, mail, deadlines-within-7-days and non-bot PRs are all empty, reply exactly NO_REPLY.\n"
    )
    new, why = reconcile.patch_message(prompt, spec, ctx)
    assert why == "" and new is not None
    assert "max 12 lines" not in new and "(assumed)" not in new
    assert lens_file("today-brief/rich-head.md") in new
    assert "Never ask him anything; never add reminders." in new
    # LIS-816: the Step line is the learning rule's one exception, wherever the rule stands.
    assert "The one exception is the Step line" in new
    assert "Learning is not yours: it reaches" not in new
    blocked, why = reconcile.block_message(new, row["turn"]["message_block"], ctx)
    assert why == "" and blocked.endswith(lens_file("today-brief/rich-block.md"))
    assert blocked.index("<<GOAL-STEP") < blocked.index("<<RICH")


# Step 4 of the owner's today-brief prompt, as the live row words it.
LIVE_DEADLINES_STEP = (
    "4. Deadlines: read /home/node/.openclaw/agents/kit/workspace/state/deadlines.json."
    ' Show items due within 7 days, plus undated items older than 14 days (as "still open").'
    " If mail in step 3 carries a new dated obligation, append it there ({id, what, due,"
    ' since, source:"gmail"}). Remove items whose due date has passed by more than 1 day.\n'
)


def test_the_brief_keeps_an_overdue_deadline_until_the_owner_says_done_or_snooze():
    # The 08:30 run of Dec 27, 2026 deleted a deadline due Dec 25 under step 4's
    # removal rule, so the brief, whose Do list holds overdue deadlines until the
    # owner says done or snooze, never showed it.
    declared = yaml.safe_load(reconcile.MANIFEST.read_text())
    (row,) = [j for j in declared["jobs"] if j["name"] == "today-brief"]
    spec = row["turn"]["message_patch"]
    ctx = {"model": MODEL, "live": {}}
    prompt = (
        "Today brief for the owner (Kit).\n\n2. Gym: run gym.py plan.\n"
        + LIVE_DEADLINES_STEP
        + lens_file("today-brief/google-rule.md")
        + "\n"
        + LIVE_PLAN_STEP
        + "Message (Telegram, max 12 lines, no preamble, no closing line):\n"
        "If calendar, mail, deadlines-within-7-days and non-bot PRs are all empty, reply exactly NO_REPLY.\n"
    )
    new, why = reconcile.patch_message(prompt, spec, ctx)
    assert why == "" and new is not None
    (step,) = [ln for ln in new.splitlines() if ln.startswith("4. Deadlines:")]
    assert step == (
        "4. Deadlines: read /home/node/.openclaw/agents/kit/workspace/state/deadlines.json."
        ' Show items due within 7 days, plus undated items older than 14 days (as "still open").'
        " If mail in step 3 carries a new dated obligation, append it there ({id, what, due,"
        ' since, source:"gmail"}). Keep an item whose due date has passed: it stays in the'
        " message as an overdue to-do until the owner says it is done, which removes it, or snoozes it."
    )
    assert reconcile.patch_message(new, spec, ctx) == (new, "")


def test_the_documented_undo_returns_the_applied_brief_row_to_its_saved_state(tmp_path):
    # docs/runbook.md "Kit's morning message", Undo: `cron edit <id> --message <saved>
    # --tools <saved list>` restores what apply changed, since a revert never does.
    import subprocess

    declared = yaml.safe_load(reconcile.MANIFEST.read_text())
    (row,) = [j for j in declared["jobs"] if j["name"] == "today-brief"]
    box = Box(tmp_path, manifest=yaml.safe_dump({**declared, "jobs": [row]}))
    saved = (
        "Today brief for the owner (Kit).\n\n2. Gym: run gym.py plan.\n"
        + LIVE_DEADLINES_STEP
        + lens_file("today-brief/google-rule.md")
        + "\n"
        + LIVE_PLAN_STEP
        + "Message (Telegram, max 12 lines, no preamble, no closing line):\n"
        "If calendar, mail, deadlines-within-7-days and non-bot PRs are all empty, reply exactly NO_REPLY.\n"
    )
    box.add_raw(
        {
            "id": "tb1",
            "name": "today-brief",
            "agentId": "kit",
            "enabled": True,
            "payload": {
                "kind": "agentTurn",
                "message": saved,
                "model": MODEL,
                "toolsAllow": ["read", "exec"],
                "lightContext": True,
            },
        }
    )
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    applied = box.jobs()["today-brief"]["payload"]
    assert applied["message"] != saved and "message" in applied["toolsAllow"]
    undo = subprocess.run(
        [
            "docker",
            "exec",
            "gw1",
            "openclaw",
            "cron",
            "edit",
            "tb1",
            "--message",
            saved,
            "--tools",
            "read,exec",
        ],
        env=box.env,
        capture_output=True,
        text=True,
    )
    assert undo.returncode == 0, undo.stderr
    back = box.jobs()["today-brief"]["payload"]
    assert (back["message"], back["toolsAllow"]) == (saved, ["read", "exec"])


def test_the_goal_check_in_becomes_a_rich_message_and_keeps_the_leetcode_count_block(
    tmp_path,
):
    # The check-in prompt keeps its words; only the message phrase, the RICH block and the tools change.
    declared = yaml.safe_load(reconcile.MANIFEST.read_text())
    (row,) = [j for j in declared["jobs"] if j["name"] == "goal-weekly-checkin"]
    box = Box(tmp_path, manifest=yaml.safe_dump({**declared, "jobs": [row]}))
    prompt = (
        "Goal check-in for the owner. Send the owner ONE short Telegram message: the goal.\n\n"
        + lens_file("goal-weekly-checkin-block.md")
    )
    box.add_raw(
        {
            "id": "gc1",
            "name": "goal-weekly-checkin",
            "agentId": "kit",
            "enabled": True,
            "payload": {
                "kind": "agentTurn",
                "message": prompt,
                "model": MODEL,
                "toolsAllow": ["*", "exec"],
            },
        }
    )
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    job = box.jobs()["goal-weekly-checkin"]["payload"]
    assert "ONE short Telegram message:" not in job["message"]
    assert lens_file("goal-weekly-checkin-head.md") in job["message"]
    assert lens_file("goal-weekly-checkin-block.md") in job["message"]
    assert job["message"].endswith(lens_file("goal-weekly-checkin-rich-block.md"))
    assert job["message"].startswith("Goal check-in for the owner. Send the owner ")
    assert "message" not in job["toolsAllow"] and "file_intake" in job["toolsAllow"]
    r = box.run("--check")
    assert r.returncode == 0, r.stdout + r.stderr


OLD_CARD = "<<CARD\nCard: one short card, built with card.py build and sent with the message tool.\nCARD>>"


def test_a_row_carrying_the_old_card_block_loses_it_and_the_message_tool(tmp_path):
    # LIS-585 part kit-weekly-rich: the live rows still hold the card's block and
    # the message tool when the deploy first applies the rich message.
    declared = yaml.safe_load(reconcile.MANIFEST.read_text())
    (row,) = [j for j in declared["jobs"] if j["name"] == "goal-weekly-checkin"]
    box = Box(tmp_path, manifest=yaml.safe_dump({**declared, "jobs": [row]}))
    head = "Goal check-in for the owner. Send the owner ONE short Telegram message: the goal."
    box.add_raw(
        {
            "id": "gc1",
            "name": "goal-weekly-checkin",
            "agentId": "kit",
            "enabled": True,
            "payload": {
                "kind": "agentTurn",
                "message": f"{head}\n\n{lens_file('goal-weekly-checkin-block.md')}\n\n{OLD_CARD}",
                "model": MODEL,
                "toolsAllow": ["*", "exec", "message"],
            },
        }
    )
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    job = box.jobs()["goal-weekly-checkin"]["payload"]
    assert "<<CARD" not in job["message"] and "CARD>>" not in job["message"]
    assert job["message"].endswith(lens_file("goal-weekly-checkin-rich-block.md"))
    assert job["toolsAllow"] == ["*", "exec", "file_intake"]
    r = box.run("--check")
    assert r.returncode == 0, r.stdout + r.stderr


OLD_CARD_HEAD = (
    "Message: the card of the CARD block at the end of this prompt; its rules"
    " replace the format lines below it.\n"
)


def test_a_today_brief_row_still_on_the_card_converges_to_the_rich_message():
    # The live row of Dec 27 carried the CARD block and its head; apply cuts the
    # block, swaps the head and leaves no button instruction behind.
    declared = yaml.safe_load(reconcile.MANIFEST.read_text())
    (row,) = [j for j in declared["jobs"] if j["name"] == "today-brief"]
    ctx = {"model": MODEL, "live": {}}
    live = (
        "Today brief for the owner (Kit).\n\n2. Gym: run gym.py plan.\n"
        + lens_file("today-brief/google-rule.md")
        + "\n"
        + LIVE_PLAN_STEP
        + OLD_CARD_HEAD
        + "If calendar, mail, deadlines-within-7-days and non-bot PRs are all empty, reply exactly NO_REPLY.\n\n"
        + "<<CARD\nCard: one short card with buttons, built with card.py build.\nCARD>>"
    )
    new, why = reconcile.patch_message(live, row["turn"]["message_patch"], ctx)
    assert why == "" and new is not None
    new, why = reconcile.block_message(new, row["turn"]["message_block"], ctx)
    assert why == "" and "<<CARD" not in new and "card.py build" not in new
    assert "the card of the CARD block" not in new
    assert lens_file("today-brief/rich-head.md") in new
    assert new.endswith(lens_file("today-brief/rich-block.md"))
