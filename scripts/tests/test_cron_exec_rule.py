"""The exec rule of scripts/cron/reconcile.py (exec_grant_agents): a command a
live cron prompt runs that no exec grant of its agent covers is drift.

The bug it guards: Kit's sunday-review prompt, edited live, ran mealprep.js,
which no grant covered. A cron run cannot ask, so every run was denied it and
printed no shopping list, while the repo's copy of the live commands
(fixtures/kit-cron-commands.txt) never named it."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml
from test_cron_reconcile import REPO, Box, table

sys.path.insert(0, str(REPO / "scripts/cron"))
import reconcile  # noqa: E402

KIT_WS = "/home/node/.openclaw/agents/kit/workspace"
MEALPREP = f"{KIT_WS}/scripts/mealprep.js"
# The meal prep step's commands as the live sunday-review prompt words them.
MEALPREP_STEP = (
    f"2. Meal prep for the coming week: run `node {KIT_WS}/scripts/meal.js --list`."
    " Pick template counts for 7 days. Run"
    f" `node {MEALPREP} <template>=<count> ...`. Output: the plan line, the"
    " per-day line, then the shopping list."
)


def check(tmp_path: Path, message: str, agent: str = "kit", **env: str):
    """The deploy's cron check over one live row of the agent."""
    box = Box(
        tmp_path,
        manifest="rules: {exec_grant_agents: [kit, reader, career]}\njobs: []\n",
    )
    box.add_raw(
        {
            "id": "x1",
            "name": "probe",
            "agentId": agent,
            "payload": {"kind": "agentTurn", "message": message},
        }
    )
    return box.run("--check", **env)


def agents_manifest_without(tmp_path: Path, script: str) -> str:
    """The repo's agents manifest with Kit's grant of the script taken out."""
    data = yaml.safe_load((REPO / "scripts/agents/manifest.yaml").read_text())
    kit = next(a for a in data["agents"] if a["name"] == "kit")
    kept = [
        g
        for g in kit["exec_grants"]
        if script.replace(".", r"\.") not in g["argPattern"]
    ]
    assert len(kept) == len(kit["exec_grants"]) - 1
    kit["exec_grants"] = kept
    path = tmp_path / "agents-manifest.yaml"
    path.write_text(yaml.safe_dump(data))
    return str(path)


def test_the_meal_prep_step_with_no_grant_for_mealprep_is_drift(tmp_path):
    # The bug: with no grant, the deploy check said nothing and a sunday-review
    # run was denied mealprep.js.
    r = check(
        tmp_path,
        f"Sunday review.\n{MEALPREP_STEP}\n",
        AGENTS_MANIFEST=agents_manifest_without(tmp_path, "mealprep.js"),
    )
    assert r.returncode == 1, r.stdout + r.stderr
    state, detail = table(r)["probe (rule)"]
    assert state == "drift"
    # One finding: meal.js on the same line is granted.
    assert detail.startswith(f"line 2 runs node {MEALPREP}, which")
    assert "rule exec_grant_agents" in detail


def test_the_lens_step_quoting_life_state_before_its_grant_is_drift(tmp_path):
    # The bug: Kit's Sunday review quoted `life-state week` while no agent was
    # granted life-state, the deploy check said nothing, and a run would have
    # been denied it.
    data = yaml.safe_load((REPO / "scripts/agents/manifest.yaml").read_text())
    for row in data["agents"]:
        if "exec_grants" in row:
            row["exec_grants"] = [
                g for g in row["exec_grants"] if g["pattern"] != "life-state"
            ]
    manifest = tmp_path / "agents-manifest.yaml"
    manifest.write_text(yaml.safe_dump(data))
    lens = f"{KIT_WS}/skills/lens-replies/lens.py"
    step = (
        f"Lens: run `python3 {lens} week` (one command, nothing else). Then run"
        " `life-state week` (one command, nothing else, read-only)."
    )
    r = check(tmp_path, f"Sunday review.\n{step}\n", AGENTS_MANIFEST=str(manifest))
    assert r.returncode == 1, r.stdout + r.stderr
    state, detail = table(r)["probe (rule)"]
    assert state == "drift"
    # One finding: lens.py on the same line is granted.
    assert detail.startswith("line 2 runs life-state, which"), detail


def test_the_meal_prep_step_agrees_with_the_repo_grants(tmp_path):
    r = check(tmp_path, f"Sunday review.\n{MEALPREP_STEP}\n")
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize(
    "line, named",
    [
        # How Kit chained the Sunday steps in a real run; OpenClaw refused it
        # (approval cannot bind commands after cwd changes).
        (
            f"Run `cd {KIT_WS}; python3 skills/workout-log/gym.py week`.",
            "python3 skills/workout-log/gym.py in a chained or redirected command",
        ),
        (
            "Run `python3 skills/workout-log/gym.py week`.",
            "python3 skills/workout-log/gym.py",
        ),
        (
            f"Run `node {KIT_WS}/scripts/health-weekly-summary.js`.",
            f"node {KIT_WS}/scripts/health-weekly-summary.js",
        ),
        (
            f"run 'python3 {KIT_WS}/scripts/standing-intents-ending.py > /tmp/out'",
            f"python3 {KIT_WS}/scripts/standing-intents-ending.py in a chained"
            " or redirected command",
        ),
        ("Then run 'gh pr merge 1143 --squash'.", "gh"),
        # An executable no agent is granted, asked for by run.
        ("Run exactly: `curl -s https://wttr.in/Dublin?format=3`.", "curl"),
        (
            f"Run `python3 {KIT_WS}/scripts/standing-intents-ending.py 'unclosed`.",
            f"python3 {KIT_WS}/scripts/standing-intents-ending.py",
        ),
        (
            f"Run node {KIT_WS}/scripts/scout-pipeline.js and read it.",
            f"node {KIT_WS}/scripts/scout-pipeline.js",
        ),
        (
            f"Run exactly: {KIT_WS}/skills/workout-log/gym.py week.",
            f"{KIT_WS}/skills/workout-log/gym.py",
        ),
    ],
)
def test_a_kit_row_running_a_command_no_grant_covers_is_drift(tmp_path, line, named):
    r = check(tmp_path, f"Steps:\n{line}\n")
    assert r.returncode == 1, r.stdout + r.stderr
    state, detail = table(r)["probe (rule)"]
    assert state == "drift"
    assert f"line 2 runs {named}," in detail


@pytest.mark.parametrize(
    "line",
    [
        f"run `python3 {KIT_WS}/skills/workout-log/wger.py meals --from <7 days ago> --to <yesterday>`;"
        " it prints one `total` line per logged day.",
        "5. PRs: `gh search prs --owner lifekit-hq --state open --json repository,number,title,isDraft,author`.",
        "Watch list: run 'python3 /home/node/.openclaw/gates/watch-list/watch.py' (one command, read-only).",
        f"only with 'python3 {KIT_WS}/skills/needs-you/needs_you.py reply' or '... appointment' as step (2) says",
        f"run python3 {KIT_WS}/skills/needs-you/needs_you.py reply --json '<one JSON object>'.",
        "Read `/home/node/.openclaw/agents/kit/workspace/state/deadlines.json` with read; never use `grep`.",
        "Read the owner's lens page with memory_get; a page that cannot be read adds 'Lens unavailable: '.",
        "the reason ('the mail read last ran at <its runAtMs as HH:MM Europe/Dublin>' for an old run,"
        " 'reader reply unreadable' for a missing marker)",
        "Run 'Friday works for me' by the owner before sending it.",
    ],
)
def test_a_kit_row_running_only_granted_commands_agrees(tmp_path, line):
    # Granted commands as live Kit prompts word them, and quoted words that run
    # nothing, after the word run too.
    r = check(tmp_path, f"Steps:\n{line}\n")
    assert r.returncode == 0, r.stdout + r.stderr


def test_the_reader_runs_its_door_script_bare_and_nothing_else(tmp_path):
    door = "/home/node/.openclaw/agents/reader/workspace/skills/doc-door/door.py"
    msg = f"Document door. Run exactly: {door} scan - it prints the documents.\n"
    (tmp_path / "door").mkdir()
    assert check(tmp_path / "door", msg, agent="reader").returncode == 0
    (tmp_path / "other").mkdir()
    r = check(
        tmp_path / "other", msg + "Then run `python3 /tmp/x.py`.\n", agent="reader"
    )
    assert r.returncode == 1
    assert "line 2 runs python3 /tmp/x.py," in table(r)["probe (rule)"][1]


def test_an_agent_with_no_grants_is_held_to_none(tmp_path):
    r = check(
        tmp_path, "Run `gh pr list -R lifekit-hq/lifekit-stack`.\n", agent="career"
    )
    assert r.returncode == 1
    assert "line 1 runs gh," in table(r)["probe (rule)"][1]


def test_a_finding_prints_no_argument_or_other_prompt_text(tmp_path):
    # The check table is printed into the public deploy log.
    line = "Run `python3 /tmp/notes.py add 'Dentist on Friday at 10'` for the owner."
    r = check(tmp_path, f"Steps:\n{line}\n")
    assert r.returncode == 1
    assert "Dentist" not in r.stdout + r.stderr
    assert "for the owner" not in r.stdout


def test_the_rule_covers_every_agent_whose_exec_asks_or_runs_an_allowlist():
    # A cron run cannot wait for an approval only on these agents; an agent on
    # full exec runs any command.
    rules = reconcile.load_manifest(REPO / "scripts/cron/manifest.yaml")["rules"]
    asking = []
    for f in (REPO / "defaults/agents").glob("*/agent.json"):
        entry = json.loads(f.read_text())["agents"]["entries"][f.parent.name]
        if ((entry.get("tools") or {}).get("exec") or {}).get("mode") in (
            "ask",
            "allowlist",
        ):
            asking.append(f.parent.name)
    assert asking  # a renamed key finds none
    assert sorted(rules["exec_grant_agents"]) == sorted(asking)
