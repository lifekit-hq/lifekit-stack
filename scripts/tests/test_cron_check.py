"""`--check` on every cron-installing ensure-*.sh, and the deploy sweep over them (#678).

Each script's own test module already stubs `docker` with a fake gateway whose
`cron list` prints a state file and whose `cron add`/`edit`/`enable` apply their
flags to it; these tests reuse those fakes. For every declaration:

- drift: on a box without the row (or with a row that differs), `--check` exits 1,
  names the drift, and writes nothing;
- agreement: after a converge, `--check` exits 0 and writes nothing.

The deploy's check is scripts/cron/reconcile.py now (test_cron_reconcile.py); the
old scripts stay until it is clean on the box, and their `--check` with them.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_cron_reconcile as rc  # noqa: E402
import test_finance_pulse as fp  # noqa: E402
import test_ai_brief as ab  # noqa: E402
import test_learnclaw_morning as lm  # noqa: E402
import test_leetcode_daily as lc  # noqa: E402
import test_reader_agent as ra  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"
SWEEP = SCRIPTS / "check-cron-declarations.sh"
WRITES = (["cron", "add"], ["cron", "edit"], ["cron", "enable"], ["cron", "rm"])


def run(script: Path, env: dict, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(script), *args], env=env, capture_output=True, text=True
    )


def writes(log: Path) -> list[list[str]]:
    if not log.exists():
        return []
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    return [c for c in calls if c[:2] in WRITES]


def assert_drift(r: subprocess.CompletedProcess, needle: str) -> None:
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert needle in r.stderr, r.stderr


def assert_agrees(r: subprocess.CompletedProcess, job: str) -> None:
    assert r.returncode == 0, r.stderr
    assert f"ok: cron '{job}'" in r.stdout, r.stdout


# --- the full declarations: one fake each, from the script's own tests -------------

FULL = [
    # (module, script, job name, env for the fake box)
    (ab, SCRIPTS / "ensure-ai-brief.sh", "ai-brief", {}),
    (lm, SCRIPTS / "ensure-learnclaw-morning.sh", "learnclaw-morning", {}),
    (lc, SCRIPTS / "ensure-leetcode-daily.sh", "leetcode-daily", {}),
]


@pytest.mark.parametrize("mod,script,job,extra", FULL, ids=[f[2] for f in FULL])
def test_a_missing_row_is_drift_and_nothing_is_written(
    tmp_path, mod, script, job, extra
):
    state, env = mod.fake_box(tmp_path, [], extra)
    r = run(script, env, "--check")
    assert_drift(r, f"drift: cron '{job}' is declared by {script.name} but not live")
    assert json.loads(state.read_text())["jobs"] == []
    assert writes(tmp_path / "calls.jsonl") == []


@pytest.mark.parametrize("mod,script,job,extra", FULL, ids=[f[2] for f in FULL])
def test_a_converged_row_agrees_and_check_writes_nothing(
    tmp_path, mod, script, job, extra
):
    state, env = mod.fake_box(tmp_path, [], extra)
    assert run(script, env).returncode == 0
    before, logged = state.read_text(), len(writes(tmp_path / "calls.jsonl"))
    assert_agrees(run(script, env, "--check"), job)
    assert state.read_text() == before
    assert len(writes(tmp_path / "calls.jsonl")) == logged


@pytest.mark.parametrize("mod,script,job,extra", FULL, ids=[f[2] for f in FULL])
def test_a_paused_row_is_drift_and_check_leaves_it_paused(
    tmp_path, mod, script, job, extra
):
    state, env = mod.fake_box(tmp_path, [], extra)
    assert run(script, env).returncode == 0
    data = json.loads(state.read_text())
    data["jobs"][0]["enabled"] = False
    state.write_text(json.dumps(data))
    assert_drift(run(script, env, "--check"), "enabled=False, want enabled")
    assert json.loads(state.read_text())["jobs"][0]["enabled"] is False


@pytest.mark.parametrize(
    "field,value,needle",
    [
        ("expr", "0 3 * * 0", "schedule '0 3 * * 0', want"),
        ("tz", "Pacific/Auckland", "schedule.tz='Pacific/Auckland', want"),
    ],
)
@pytest.mark.parametrize("mod,script,job,extra", FULL, ids=[f[2] for f in FULL])
def test_a_hand_moved_schedule_is_drift(
    tmp_path, mod, script, job, extra, field, value, needle
):
    state, env = mod.fake_box(tmp_path, [], extra)
    assert run(script, env).returncode == 0
    data = json.loads(state.read_text())
    data["jobs"][0]["schedule"][field] = value
    state.write_text(json.dumps(data))
    assert_drift(run(script, env, "--check"), needle)


MODEL_TURNS = [f for f in FULL if f[2] != "leetcode-daily"]


# The Console key is removed from the gateway, so a row on the cron model must read
# bare: one still pinned to the key's account is drift, not agreement.
@pytest.mark.parametrize(
    "mod,script,job,extra", MODEL_TURNS, ids=[f[2] for f in MODEL_TURNS]
)
def test_a_row_pinned_to_the_console_account_is_drift(
    tmp_path, mod, script, job, extra
):
    state, env = mod.fake_box(tmp_path, [], extra)
    assert run(script, env).returncode == 0
    data = json.loads(state.read_text())
    data["jobs"][0]["payload"]["model"] += "@anthropic:api-key"
    state.write_text(json.dumps(data))
    assert_drift(run(script, env, "--check"), "payload.model=")


def test_an_agent_turn_leetcode_row_is_drift_not_replaced(tmp_path):
    old = {
        "id": "old1",
        "name": "leetcode-daily",
        "agentId": "learnclaw",
        "payload": {"kind": "agentTurn", "message": "x", "model": lc.MODEL},
    }
    state, env = lc.fake_box(tmp_path, [old])
    r = run(SCRIPTS / "ensure-leetcode-daily.sh", env, "--check")
    assert_drift(r, "payload.kind='agentTurn', want command")
    assert json.loads(state.read_text())["jobs"] == [old]
    assert writes(tmp_path / "calls.jsonl") == []


def test_a_bad_argument_is_a_usage_error_not_drift(tmp_path):
    state, env = lc.fake_box(tmp_path, [])
    r = run(SCRIPTS / "ensure-leetcode-daily.sh", env, "--chek")
    assert r.returncode == 2 and "usage:" in r.stderr


# --- the reader's declaration: doc-door ----------------------------------------------


@pytest.fixture
def reader_box(tmp_path):
    box = ra.make_box(tmp_path)
    box.put("entry", ra.ENTRY)
    assert box.run().returncode == 0
    return box


@pytest.mark.parametrize(
    "script,job",
    [
        ("ensure-doc-door.sh", "doc-door"),
    ],
)
def test_the_reader_jobs_check_drift_then_agreement(reader_box, script, job):
    r = reader_box.script(script, "--check")
    assert r.returncode == 1 and "drift:" in r.stderr, r.stderr
    assert reader_box.calls() == [
        c for c in reader_box.calls() if c[:2] == ["config", "patch"]
    ]
    assert reader_box.script(script).returncode == 0
    before, calls = reader_box.get("jobs"), len(reader_box.calls())
    assert_agrees(reader_box.script(script, "--check"), job)
    assert reader_box.get("jobs") == before and len(reader_box.calls()) == calls


def test_a_doc_door_row_left_on_kit_is_drift(reader_box):
    assert reader_box.script("ensure-doc-door.sh").returncode == 0
    jobs = reader_box.get("jobs")
    (row,) = [j for j in jobs if j["name"] == "doc-door"]
    row["agentId"] = "kit"
    reader_box.put("jobs", jobs)
    r = reader_box.script("ensure-doc-door.sh", "--check")
    assert_drift(r, "agentId='kit', want 'reader'")


# The Console key is removed from the gateway, so a row on the cron model must read
# bare: one still pinned to the key's account is drift, not agreement.
def test_a_reader_row_pinned_to_the_console_account_is_drift(reader_box):
    assert reader_box.script("ensure-doc-door.sh").returncode == 0
    jobs = reader_box.get("jobs")
    (live,) = [j for j in jobs if j["name"] == "doc-door"]
    live["payload"]["model"] = ra.POLICY_MODEL + "@anthropic:api-key"
    reader_box.put("jobs", jobs)
    r = reader_box.script("ensure-doc-door.sh", "--check")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "payload.model" in r.stdout + r.stderr


@pytest.mark.parametrize(
    "field,value,needle",
    [
        ("expr", "0 3 * * 0", "schedule '0 3 * * 0', want"),
        ("tz", "Pacific/Auckland", "schedule.tz='Pacific/Auckland', want"),
    ],
)
@pytest.mark.parametrize(
    "script,row",
    [
        ("ensure-doc-door.sh", "doc-door"),
    ],
)
def test_a_hand_moved_reader_row_schedule_is_drift(
    reader_box, script, row, field, value, needle
):
    assert reader_box.script("ensure-doc-door.sh").returncode == 0
    assert reader_box.script(script).returncode == 0
    jobs = reader_box.get("jobs")
    (live,) = [j for j in jobs if j["name"] == row]
    live["schedule"][field] = value
    reader_box.put("jobs", jobs)
    assert_drift(reader_box.script(script, "--check"), needle)


def test_a_refused_door_edit_is_still_drift_under_check(reader_box):
    # converge tolerates the refusal (next deploy retries); --check names the drift
    reader_box.put(
        "jobs",
        [
            {
                "id": "job1",
                "name": "doc-door",
                "agentId": "reader",
                "sessionTarget": "isolated",
                "delivery": {"mode": "none"},
                "payload": {"toolsAllow": ["exec"], "model": ra.POLICY_MODEL},
            }
        ],
    )
    assert reader_box.script("ensure-doc-door.sh", "--check").returncode == 1


# --- the marker editors: finance pulse, goal check-in -------------------


def test_finance_pulse_check(tmp_path):
    r, state = fp.run(tmp_path, "old checklist")
    assert r.returncode == 0, r.stderr
    edits = len(fp.edits(tmp_path))
    env = fp_env(tmp_path)
    assert_agrees(run(fp.SCRIPT, env, "--check"), "ledger-pulse")
    data = json.loads(state.read_text())
    data["jobs"][1]["payload"]["timeoutSeconds"] = 180
    state.write_text(json.dumps(data))
    assert_drift(run(fp.SCRIPT, env, "--check"), "payload.timeoutSeconds")
    assert len(fp.edits(tmp_path)) == edits


def test_finance_pulse_check_reports_the_model_pinned_to_the_console_account(tmp_path):
    r, state = fp.run(tmp_path, "x")
    assert r.returncode == 0, r.stderr
    data = json.loads(state.read_text())
    model = data["jobs"][1]["payload"]["model"]
    data["jobs"][1]["payload"]["model"] = model + "@anthropic:api-key"
    state.write_text(json.dumps(data))
    assert_drift(run(fp.SCRIPT, fp_env(tmp_path), "--check"), "payload.model")


def fp_env(tmp_path):
    return {
        **os.environ,
        "ENV_FILE": str(tmp_path / "stack.env"),
        "FINANCE_PULSE_ALERT_CHAT": "",
        "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
        "FAKE_STATE": str(tmp_path / "state.json"),
        "GATE_FILE": str(fp.GATE / "gate.js"),
        "OPENCLAW_CONFIG_DIR": str(tmp_path / "config"),
    }


def test_goal_checkin_check(tmp_path):
    state, env = lc.fake_box(tmp_path, [lc.CHECKIN])
    assert_drift(
        run(lc.CHECKIN_SCRIPT, env, "--check"), "does not carry the solved-count block"
    )
    assert writes(tmp_path / "calls.jsonl") == []
    assert run(lc.CHECKIN_SCRIPT, env).returncode == 0
    assert_agrees(run(lc.CHECKIN_SCRIPT, env, "--check"), "goal-weekly-checkin")
    state.write_text(json.dumps({"jobs": []}))
    assert_drift(run(lc.CHECKIN_SCRIPT, env, "--check"), "declared by")


# --- the deploy check ---------------------------------------------------------------
#
# deploy.sh runs scripts/check-cron-declarations.sh, which since issue 842 is
# scripts/cron/reconcile.py --check over scripts/cron/manifest.yaml; its own
# tests are test_cron_reconcile.py, and test_deploy_openclaw.py runs the deploy
# with that check failing. What stays here: every row an ensure-*.sh still
# declares is in the manifest, so retiring the scripts loses no row.

# The rows the cron-installing ensure-*.sh scripts create or edit, read off
# each script's `cron add --name` and declared job names when the manifest was
# written (issue 842): the migration must keep every one of them.
SCRIPT_ROWS = {
    "ai-brief": "ensure-ai-brief.sh",
    "doc-door": "ensure-doc-door.sh",
    "ledger-pulse": "ensure-finance-pulse.sh",
    "goal-weekly-checkin": "ensure-goal-checkin-solved.sh",
    "learnclaw-morning": "ensure-learnclaw-morning.sh",
    "leetcode-daily": "ensure-leetcode-daily.sh",
}


def test_every_row_a_script_declares_is_in_the_manifest():
    listed = subprocess.run(
        ["bash", str(SWEEP), "--list"], capture_output=True, text=True, check=True
    ).stdout
    names = {line.split("\t")[0] for line in listed.splitlines()}
    missing = {n: s for n, s in SCRIPT_ROWS.items() if n not in names}
    assert missing == {}, missing


# Retired rows (issue 840): the workout nudge (decision D3a), the rows found
# disabled live, and two declared jobs that never ran. The operator removes the
# live rows (docs/runbook.md, "Retired cron rows"); the repo must not declare
# any of them.
RETIRED_ROWS = (
    "workout-nudge",
    "Proactive check (career)",
    "evening-day-plan",
    "evening_log_sweep",
    "heartbeat-finance",
    "revisit-0016-queue-mechanics",
    "learnclaw-weekcount",
    "planning-reminder",
    # Issue 917: the weekly vault model pass runs from a host timer
    # (scripts/vault-writer); the operator removes its paused live row.
    "memory-vault-cleanup",
    # Issue 1078: the shared job queue's drain.
    "job-queue-drain",
)

# The seven retired rows the gateway held before the operator step, with their
# enabled state: the live workout-nudge and the six disabled ones (issue 840).
LIVE_RETIRED = (
    ("workout-nudge", True),
    ("workout-nudge", False),
    ("Proactive check (career)", False),
    ("evening-day-plan", False),
    ("evening_log_sweep", False),
    ("heartbeat-finance", False),
    ("revisit-0016-queue-mechanics", False),
    ("memory-vault-cleanup", False),
)

# The today-brief prompt as the gateway held it before the fix: the Fleet step
# (line 6) carries the Google rule, and the fleet sentence stands where the
# NO_REPLY sentence belongs (test_cron_reconcile.py pins the converged text).
_TB = REPO / "scripts/cron/messages/today-brief"
_GYM_JS_STEP = (
    "2. Gym: if today is Mon/Wed/Fri run `node /home/node/.openclaw/agents/kit/"
    "workspace/scripts/gym.js plan` and keep its first line.\n"
)
TODAY_BRIEF_BEFORE_THE_FIX = (
    "Brief.\n"
    + _GYM_JS_STEP
    + "6. Fleet: run `sh /home/node/.openclaw/agents/kit/workspace/skills/"
    "secondmate-relay/relay.sh status` (read-only). "
    + (_TB / "google-rule.md").read_text().rstrip("\n")
    + "\n7. Plan: Learning is not yours: it reaches Denys only from learnclaw, in its own chat."
    " Never add a learning objective, practical output, goal, topic or exercise;"
    ' learning blocks stay labelled "learning (learnclaw)". build a short plan from today\'s calendar alone (mark assumed blocks "(assumed)").'
    + "\n\nMessage (Telegram, max 12 lines before the fleet section, no preamble, "
    "no closing line):\nLine 1: today.\n\n"
    + (_TB / "retired-fleet.md").read_text().rstrip("\n")
)

# The rows the owner created by hand, as stubs apply can bring to their
# declaration (apply never creates them).
HAND_MADE_ROWS = (
    ("ledger-pulse", {"kind": "agentTurn", "message": "Pulse."}),
    (
        "goal-weekly-checkin",
        {
            "kind": "agentTurn",
            "message": "Weekly check-in. Send the owner ONE short Telegram message: the goal.",
            "toolsAllow": ["exec"],
        },
    ),
    (
        "today-brief",
        {"kind": "agentTurn", "message": TODAY_BRIEF_BEFORE_THE_FIX},
    ),
    ("evening-plan-note", {"kind": "agentTurn", "message": "Evening note."}),
    ("ledger-opportunity", {"kind": "agentTurn", "message": "Opportunity."}),
    (
        "sunday-review",
        {
            "kind": "agentTurn",
            "message": "Sunday review. One Telegram message, max 14 lines, no preamble, no closing line.\n1. Food last 7 days: run `wger.py meals`.\n",
        },
    ),
)

PLANNING_REMINDER = """
  - name: planning-reminder
    agent: kit
    enabled: true
    schedule: {cron: "0 10 * * 1", tz: Europe/Dublin, exact: true}
    session: isolated
    command:
      argv: [echo, "Monday planning session."]
      timeout_seconds: 60
    delivery: {channel: telegram, account: default, to: owner}
"""


def after_the_operator_step(tmp_path: Path) -> rc.Box:
    """The repo manifest applied to a store that held the retired rows, then the
    runbook's step 2: one `cron rm` per retired row."""
    box = rc.Box(tmp_path, manifest=None)
    for name, payload in HAND_MADE_ROWS:
        box.add_raw(
            {
                "id": f"id-{name}",
                "name": name,
                "agentId": "kit",
                "enabled": True,
                "payload": payload,
                "delivery": {"mode": "none"},
            }
        )
    for n, (name, enabled) in enumerate(LIVE_RETIRED):
        box.add_raw(
            {
                "id": f"retired-{n}",
                "name": name,
                "agentId": "kit",
                "enabled": enabled,
                "payload": {"kind": "agentTurn", "message": "x", "model": rc.MODEL},
                "delivery": {"mode": "none"},
            }
        )
    box.converged()
    for job in json.loads(box.store.read_text())["jobs"]:
        if job["name"] in RETIRED_ROWS:
            subprocess.run(
                ["docker", "exec", "gw1", "openclaw", "cron", "rm", job["id"]],
                env=box.env,
                check=True,
            )
    box.calls.unlink()
    return box


def test_no_retired_row_is_declared():
    listed = subprocess.run(
        ["bash", str(SWEEP), "--list"], capture_output=True, text=True, check=True
    ).stdout
    names = {line.split("\t")[0] for line in listed.splitlines()}
    assert names.isdisjoint(RETIRED_ROWS), names & set(RETIRED_ROWS)


def test_declared_and_live_agree_after_the_operator_step(tmp_path):
    box = after_the_operator_step(tmp_path)
    assert set(box.jobs()).isdisjoint(RETIRED_ROWS), set(box.jobs())
    r = box.run(script=SWEEP)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "not live" not in r.stdout, r.stdout
    assert box.writes() == []


@pytest.mark.parametrize(
    "scratch,fails", [(rc.RETIRED_PULSE_LINE, True), ("", False)], ids=["text", "blank"]
)
def test_scratch_text_on_a_declared_row_fails_the_deploy_check(
    tmp_path, scratch, fails
):
    # OpenClaw puts a row's scratch into each run's prompt, so text there is a
    # second checklist; ledger-pulse carried the retired one for four weeks.
    box = after_the_operator_step(tmp_path)
    box.set_scratch("ledger-pulse", scratch)
    r = box.run(script=SWEEP)
    t = rc.table(r)
    assert r.returncode == (1 if fails else 0), r.stdout + r.stderr
    if fails:
        state, detail = t["ledger-pulse"]
        want = f"scratch holds {len(rc.RETIRED_PULSE_LINE)} characters (revision 1)"
        assert state == "drift" and want in detail, r.stdout
        assert "Silence is the default" not in r.stdout + r.stderr
    assert {n for n, (s, _) in t.items() if s != "ok"} == (
        {"ledger-pulse"} if fails else set()
    )
    assert box.writes() == []


def test_a_declared_row_never_created_live_fails_the_check(tmp_path):
    box = after_the_operator_step(tmp_path)
    manifest = tmp_path / "with-planning-reminder.yaml"
    manifest.write_text(
        (REPO / "scripts/cron/manifest.yaml").read_text() + PLANNING_REMINDER
    )
    r = box.run(script=SWEEP, CRON_MANIFEST=str(manifest))
    assert r.returncode == 1, r.stdout + r.stderr
    state, detail = rc.table(r)["planning-reminder"]
    assert state == "drift" and "not live" in detail, r.stdout
