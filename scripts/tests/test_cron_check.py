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
import test_learnclaw_morning as lm  # noqa: E402
import test_leetcode_daily as lc  # noqa: E402
import test_reader_agent as ra  # noqa: E402
import test_today_brief_fleet as tb  # noqa: E402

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


# --- the reader's two declarations: doc-door and the needs-you mail pair ------------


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
        ("ensure-needs-you-digest.sh", "needs-you-digest"),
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


def test_a_mail_reader_without_its_gate_is_drift(reader_box):
    # the gate needs door.py in the reader's workspace, which ensure-doc-door.sh installs
    assert reader_box.script("ensure-doc-door.sh").returncode == 0
    assert reader_box.script("ensure-needs-you-digest.sh").returncode == 0
    assert_agrees(
        reader_box.script("ensure-needs-you-digest.sh", "--check"), "needs-you-digest"
    )
    jobs = reader_box.get("jobs")
    (row,) = [j for j in jobs if j["name"] == "needs-you-mail-reader"]
    row.pop("trigger", None)
    reader_box.put("jobs", jobs)
    r = reader_box.script("ensure-needs-you-digest.sh", "--check")
    assert_drift(r, "trigger is not the mail.js gate")


@pytest.mark.parametrize(
    "script,row,job",
    [
        ("ensure-doc-door.sh", "doc-door", "doc-door"),
        ("ensure-needs-you-digest.sh", "needs-you-mail-reader", "needs-you-digest"),
        ("ensure-needs-you-digest.sh", "needs-you-digest", "needs-you-digest"),
    ],
)
def test_a_reader_row_on_the_model_with_its_account_agrees(
    reader_box, script, row, job
):
    # cron_model_account (scripts/lib/cron-model.sh): the same model, account recorded
    assert reader_box.script("ensure-doc-door.sh").returncode == 0
    assert reader_box.script(script).returncode == 0
    jobs = reader_box.get("jobs")
    (live,) = [j for j in jobs if j["name"] == row]
    live["payload"]["model"] = ra.POLICY_MODEL + "@anthropic:api-key"
    reader_box.put("jobs", jobs)
    assert_agrees(reader_box.script(script, "--check"), job)
    live["payload"]["model"] = ra.POLICY_MODEL + "@anthropic:other"
    reader_box.put("jobs", jobs)
    assert reader_box.script(script, "--check").returncode == 1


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
        ("ensure-needs-you-digest.sh", "needs-you-mail-reader"),
        ("ensure-needs-you-digest.sh", "needs-you-digest"),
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


def test_the_digest_without_an_owner_chat_id_cannot_check(reader_box, tmp_path):
    env_file = tmp_path / "no-chat.env"
    env_file.write_text("SOMETHING_ELSE=1\n")
    no_chat = {"NEEDS_YOU_ALERT_CHAT": "", "ENV_FILE": str(env_file)}
    r = reader_box.script("ensure-needs-you-digest.sh", "--check", **no_chat)
    assert r.returncode == 3, (r.stdout, r.stderr)
    assert "no owner chat id for the failure alert" in r.stderr
    assert reader_box.script("ensure-needs-you-digest.sh", **no_chat).returncode == 1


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


# --- the marker editors: finance pulse, today brief, goal check-in -------------------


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


def test_finance_pulse_check_accepts_the_model_with_its_account(tmp_path):
    r, state = fp.run(tmp_path, "x")
    assert r.returncode == 0, r.stderr
    data = json.loads(state.read_text())
    model = data["jobs"][1]["payload"]["model"]
    data["jobs"][1]["payload"]["model"] = model + "@anthropic:api-key"
    state.write_text(json.dumps(data))
    assert_agrees(run(fp.SCRIPT, fp_env(tmp_path), "--check"), "ledger-pulse")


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


def tb_env(tmp_path):
    return {
        **os.environ,
        "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
        "FAKE_STATE": str(tmp_path / "state.json"),
    }


def test_today_brief_check(tmp_path):
    r, _ = tb.run(tmp_path)  # the prompt lacks the step: the run adds it
    assert r.returncode == 0, r.stderr
    assert_agrees(run(tb.SCRIPT, tb_env(tmp_path), "--check"), "today-brief")
    # a fresh box whose prompt lacks the step: drift, and nothing is edited
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    (fresh / "bin").mkdir()
    (fresh / "bin/docker").write_text(tb.FAKE_DOCKER)
    (fresh / "bin/docker").chmod(0o755)
    (fresh / "state.json").write_text(
        json.dumps(
            {
                "jobs": [
                    {
                        "id": "job1",
                        "name": "today-brief",
                        "enabled": True,
                        "payload": {"kind": "agentTurn", "message": tb.PROMPT},
                    }
                ]
            }
        )
    )
    r = run(tb.SCRIPT, tb_env(fresh), "--check")
    assert_drift(r, "drift: cron 'today-brief' (job1)")
    assert tb.edits(fresh) == []


def test_today_brief_check_without_the_row_is_drift(tmp_path):
    tb.run(tmp_path, name="something-else")
    r = run(tb.SCRIPT, tb_env(tmp_path), "--check")
    assert_drift(r, "drift: cron 'today-brief' is declared by")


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


# --- memory-vault-cleanup: a fake of its own (it reads the list with jq) -------------

MVC = SCRIPTS / "ensure-memory-vault-cleanup.sh"

# A fake gateway: `cron list` prints the state file, `cron add`/`edit`/`enable`/`rm`
# apply their flags to it, and every call is logged to calls.jsonl.
MVC_FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, pathlib, sys
state = pathlib.Path(os.environ["FAKE_STATE"])
args = sys.argv[1:]
if args[0] == "ps":
    print("gw123")
    sys.exit(0)
cmd = args[args.index("openclaw") + 1:]
data = json.loads(state.read_text())
log = state.parent / "calls.jsonl"
def flag(name):
    return cmd[cmd.index(name) + 1] if name in cmd else None
def apply(job):
    p = job.setdefault("payload", {})
    if flag("--command-argv") is not None:
        p["argv"] = json.loads(flag("--command-argv"))
        p["kind"] = "command"
    if flag("--session") is not None:
        job["sessionTarget"] = flag("--session")
    if flag("--agent") is not None:
        job["agentId"] = flag("--agent")
    if flag("--cron") is not None:
        job["schedule"] = {"expr": flag("--cron"), "tz": flag("--tz")}
    d = job.setdefault("delivery", {})
    if "--announce" in cmd:
        d["mode"] = "announce"
    for f, k in (("--channel", "channel"), ("--account", "accountId"), ("--to", "to")):
        if flag(f) is not None:
            d[k] = flag(f)
with log.open("a") as f:
    f.write(json.dumps(cmd) + "\n")
if cmd[:2] == ["cron", "list"]:
    print(json.dumps(data))
elif cmd[:2] == ["cron", "add"]:
    job = {"id": "new1", "name": flag("--name")}
    apply(job)
    data["jobs"].append(job)
    state.write_text(json.dumps(data))
elif cmd[:2] == ["cron", "rm"]:
    data["jobs"] = [j for j in data["jobs"] if j["id"] != cmd[2]]
    state.write_text(json.dumps(data))
elif cmd[:2] == ["cron", "edit"]:
    for job in data["jobs"]:
        if job["id"] == cmd[2]:
            apply(job)
    state.write_text(json.dumps(data))
elif cmd[:2] == ["cron", "enable"]:
    for job in data["jobs"]:
        if job["id"] == cmd[2]:
            job["enabled"] = True
    state.write_text(json.dumps(data))
else:
    sys.exit("unexpected: " + " ".join(cmd))
"""


@pytest.fixture
def mvc_env(tmp_path):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"jobs": []}))
    (tmp_path / "bin").mkdir(exist_ok=True)
    env = {
        **os.environ,
        "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
        "FAKE_STATE": str(state),
        "ENV_FILE": str(tmp_path / "absent.env"),
    }
    # The fake models add/edit/enable; it does not keep --message or --description,
    # so extend it here.
    docker = tmp_path / "bin/docker"
    docker.write_text(
        MVC_FAKE_DOCKER.replace(
            '    if flag("--session") is not None:',
            '    for f, k in (("--message", "message"),):\n'
            "        if flag(f) is not None:\n"
            "            p[k] = flag(f)\n"
            '    if flag("--description") is not None:\n'
            '        job["description"] = flag("--description")\n'
            '    if "--no-deliver" in cmd:\n'
            '        job["delivery"] = {"mode": "none"}\n'
            '    if flag("--session") is not None:',
            1,
        ).replace(
            '    d = job.setdefault("delivery", {})',
            '    d = job.setdefault("delivery", {"mode": "none"})',
            1,
        )
    )
    docker.chmod(0o755)
    return state, env


def test_memory_vault_cleanup_check(tmp_path, mvc_env):
    state, env = mvc_env
    assert_drift(run(MVC, env, "--check"), "drift: cron 'memory-vault-cleanup'")
    assert run(MVC, env).returncode == 0
    assert_agrees(run(MVC, env, "--check"), "memory-vault-cleanup")
    data = json.loads(state.read_text())
    data["jobs"][0]["payload"]["message"] = "an older prompt"
    state.write_text(json.dumps(data))
    logged = len(writes(tmp_path / "calls.jsonl"))
    assert_drift(
        run(MVC, env, "--check"), "payload.message is not the declared message"
    )
    assert len(writes(tmp_path / "calls.jsonl")) == logged
    # the converge puts the declared prompt back, and enables a paused row
    data["jobs"][0]["enabled"] = False
    state.write_text(json.dumps(data))
    assert run(MVC, env).returncode == 0
    assert_agrees(run(MVC, env, "--check"), "memory-vault-cleanup")


def installed_mvc_message(state: Path, env) -> str:
    assert run(MVC, env).returncode == 0
    (job,) = json.loads(state.read_text())["jobs"]
    return job["payload"]["message"]


def test_memory_vault_cleanup_first_run_decides_every_call(mvc_env):
    # The live vault's audits/needs-denys-state.json holds the calls the job used to
    # post through notify-relay; none of them went through decide. A prompt that
    # reads that list as "decided" would decide nothing on its first run (#731).
    state, env = mvc_env
    message = installed_mvc_message(state, env)
    assert "needs-denys-state" not in message
    assert "Read audits/m6-decided.json" in message
    assert "(a missing file is an empty array)" in message


def test_memory_vault_cleanup_keys_calls_not_wording(mvc_env):
    # The model rewords and recounts a call week to week; matching on the line text
    # decided and filed the same call a second time. The installed prompt keys the
    # state on the finding, never on counts or wording, and drops keys no longer
    # among the run's calls.
    state, env = mvc_env
    message = installed_mvc_message(state, env)
    assert "A finding's key is '<rule> <path>'" in message
    assert "A key never holds a count or the detail's other wording" in message
    assert "never decide it again, however you word it this week" in message
    assert '{"key", "verdict", "id"}' in message
    assert "a key that is not among this run's calls drops out" in message


def test_memory_vault_cleanup_keys_each_adapter_apart(mvc_env):
    # The audit flags adapter-unverified once per adapter on system/adapters.md. With
    # one '<rule> <path>' key for all of them, a newly unverified adapter matched the
    # key an older one had left in m6-decided.json and was never decided.
    state, env = mvc_env
    message = installed_mvc_message(state, env)
    assert "Make one call per finding and one per M3 subject" in message
    assert "'adapter-unverified system/adapters.md ChatGPT, outbox write'" in message
    assert "appears at most once in this run's calls" in message


def test_memory_vault_cleanup_keys_contradictions_on_subject(mvc_env):
    # latest.md lists contradiction candidates newest first under a subject heading;
    # keying on the first page named merged two subjects sharing that page and
    # re-filed a subject whose newest page changed.
    state, env = mvc_env
    message = installed_mvc_message(state, env)
    assert "An M3 case's key is 'contradiction <subject>'" in message
    assert "'contradiction career-target'" in message
    assert "first page its candidate line names" not in message


def mvc_envelope_templates(message: str) -> dict:
    dec, found, i = json.JSONDecoder(), {}, 0
    while (i := message.find('{"kind":', i)) != -1:
        obj, i = dec.raw_decode(message, i)
        found[obj["kind"]] = obj
    return found


def test_memory_vault_cleanup_envelope_subject_is_the_call_key(mvc_env):
    # fleet-policy treats a call with the class and subject of an open or answered one
    # as a repeat. With 'memory-vault: <page>' as the subject, the five
    # adapter-unverified calls on system/adapters.md collided: one was filed, the rest
    # came back refused-repeat and were recorded as decided without reaching the owner.
    state, env = mvc_env
    templates = mvc_envelope_templates(installed_mvc_message(state, env))
    assert set(templates) == {"self", "call"}
    keys = [
        "adapter-unverified system/adapters.md ChatGPT, outbox write",
        "adapter-unverified system/adapters.md Gemini, inbox read",
    ]
    for kind, template in templates.items():
        subjects = {template["subject"].replace("<key>", k) for k in keys}
        assert subjects == {f"memory-vault: {k}" for k in keys}, kind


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
    "doc-door": "ensure-doc-door.sh",
    "ledger-pulse": "ensure-finance-pulse.sh",
    "goal-weekly-checkin": "ensure-goal-checkin-solved.sh",
    "learnclaw-morning": "ensure-learnclaw-morning.sh",
    "leetcode-daily": "ensure-leetcode-daily.sh",
    "memory-vault-cleanup": "ensure-memory-vault-cleanup.sh",
    "needs-you-digest": "ensure-needs-you-digest.sh",
    "needs-you-mail-reader": "ensure-needs-you-digest.sh",
    "today-brief": "ensure-today-brief-fleet.sh",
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
)

# The rows the owner created by hand, as stubs apply can bring to their
# declaration (apply never creates them).
HAND_MADE_ROWS = (
    ("ledger-pulse", {"kind": "agentTurn", "message": "Pulse."}),
    (
        "goal-weekly-checkin",
        {"kind": "agentTurn", "message": "Weekly check-in.", "toolsAllow": ["exec"]},
    ),
    (
        "today-brief",
        {
            "kind": "agentTurn",
            "message": "Brief.\n\nMessage (Telegram) now. If calendar, mail, "
            "deadlines-within-7-days and non-bot PRs are all empty, reply exactly "
            "NO_REPLY.",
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
