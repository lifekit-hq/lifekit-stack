"""Proof runs reach no chat (docs/runbook.md, "Proof runs").

Intent: the owner's ask that the system not need their eye on it, after proof
and smoke runs started to test changes posted test messages into the owner's live
Telegram chat (a forced run of a live automation, stand-in button taps in Kit's
own session, an exec approval prompt). Three parts hold it:

- intake-door's proof rule (proof-run.js) cancels every delivery of a proof
  session or of a run of a proof- job;
- the gateway image's `openclaw` (openclaw-door.sh) refuses, on the live
  gateway, the commands that put a test into the owner's chat;
- scripts/openclaw-proof.sh runs an automation or a turn as a proof, and
  deletes a proof turn's session once the turn ends, so no proof chat stays in
  the agent's session list (the owner's ask of 2027-01-01, after proof-kit-...
  chats piled up in Kit's list beside the deploy smoke's).

The session keys, events and CLI outputs below are real readings of an OpenClaw
2026.12.14 gateway run locally with a stand-in model and a stand-in Telegram Bot
API (fixtures/proof-runs); 123456789 is the placeholder owner chat there.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
PLUGIN = REPO / "compose/openclaw-gateway/plugins/intake-door"
DOOR = REPO / "compose/openclaw-gateway/openclaw-door.sh"
PROOF = REPO / "scripts/openclaw-proof.sh"
FIXTURES = REPO / "scripts/tests/fixtures/proof-runs"
# The live gateway's answers to `openclaw sessions delete` (OpenClaw 2026.12.14).
DELETE_ANSWERS = REPO / "scripts/tests/fixtures/openclaw-session-delete"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")

LIVE_ROW = json.loads((FIXTURES / "cron-get-live-row.json").read_text())
PROOF_COPY = json.loads((FIXTURES / "cron-add-proof-copy.json").read_text())
COPY_RUNS = json.loads((FIXTURES / "cron-runs-proof-copy.json").read_text())
PROOF_TURN = json.loads((FIXTURES / "agent-proof-turn.json").read_text())
GET_MISSING = (FIXTURES / "cron-get-missing.txt").read_text()
# What the plugin kept of a proof turn's message-tool send.
HELD_TURN = FIXTURES / "held-proof-turn.jsonl"
# The live row's latest run (delivered), and a real failed run of another row.
LIVE_ROW_RUNS = json.loads((FIXTURES / "cron-runs-live-row.json").read_text())
FAILED_RUNS = json.loads((FIXTURES / "cron-runs-model-not-found.json").read_text())
# That failed run with the error a live MCP-start failure records (the text
# docs/runbook.md "MCP-start failures" quotes): the alert remedy re-runs it once.
MCP_START_RUNS = json.loads((FIXTURES / "cron-runs-mcp-start-failure.json").read_text())

# Session keys the gateway gave these runs (message_sending's ctx.sessionKey).
PROOF_TURN_KEY = (
    "agent:kit:explicit:proof-kit-20261228t093320z"  # openclaw-proof.sh turn
)
PROOF_SESSION_ROW_KEY = "agent:kit:proof-row-x"  # a job's session:proof-row-x target
PROOF_COPY_RUN_KEY = "agent:kit:cron:fe2bfb8b-24e3-43a0-9a52-e154d8829056:run:cfc6da77-a1d8-4e3b-81ba-6a3f2c76027a"
LIVE_ROW_RUN_KEY = "agent:kit:cron:e64505a0-3f48-44d3-b8fa-5a6fe2c01176:run:f47d09f6-a9b9-4b01-a2dd-0024b3a29683"
APPROVAL_PROMPT = (
    "Approval required.\n\nRun:\n\n```txt\n/approve 7df75409-bfc7-4ddb-b27b-59d3999b9e5c allow-once\n```\n\n"
    "Pending command:\n\n```sh\nls /home/node\n```"
)


# --- the gateway's proof rule ----------------------------------------------

RUNNER = r"""
import { readFileSync } from "node:fs";
const req = JSON.parse(readFileSync(0, "utf8"));
const plugin = (await import(process.env.INDEX)).default;
const hooks = {}, logs = [];
plugin.register({
  registrationMode: "full",
  registerTool() {},
  registerService() {},
  on: (name, fn) => { hooks[name] = fn; },
  logger: { info: (m) => logs.push(m), warn: (m) => logs.push(m) },
  runtime: { config: { current: () => ({}) } },
});
for (const e of req.events || []) hooks.cron_changed(e);
const sent = [];
for (const m of req.messages) {
  const ctx = { channelId: "telegram", accountId: "default", conversationId: "telegram:123456789" };
  if (m.session) ctx.sessionKey = m.session;
  const res = hooks.message_sending({ to: "telegram:123456789", content: m.content }, ctx);
  sent.push(res === undefined ? null : res);
}
process.stdout.write(JSON.stringify({ sent, logs }));
"""


def started(job_id, name):
    # cron_changed as the gateway emits it when a run starts.
    return {"action": "started", "jobId": job_id, "job": {"id": job_id, "name": name}}


def deliver(messages, events=(), held=None):
    held = held or tempfile.mkdtemp(prefix="proof-held-")
    r = subprocess.run(
        [NODE, "--input-type=module", "-e", RUNNER],
        input=json.dumps({"events": list(events), "messages": messages}),
        env={
            **os.environ,
            "INDEX": (PLUGIN / "index.js").as_uri(),
            "INTAKE_DOOR_PROOF_HELD": str(held),
        },
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return json.loads(r.stdout)


def cancelled(result):
    return bool(result) and result.get("cancel") is True


@needs_node
@pytest.mark.parametrize(
    "session",
    [
        PROOF_TURN_KEY,
        PROOF_SESSION_ROW_KEY,
        # deploy-openclaw.sh's smoke turn: --session-id deploy-smoke-<agent>-<run>.
        "agent:kit:explicit:deploy-smoke-kit-20261228t091500z",
        # The runbook's probe turn: --session-key agent:kit:probe.
        "agent:kit:probe",
    ],
)
def test_every_delivery_of_a_proof_session_is_cancelled(session):
    out = deliver(
        [
            {"session": session, "content": "proof turn message tool"},
            {"session": session, "content": APPROVAL_PROMPT},
        ]
    )
    assert all(cancelled(r) for r in out["sent"]), out
    assert any(
        f"held back a delivery of proof session {session}" in line
        for line in out["logs"]
    )


@needs_node
def test_a_run_of_a_proof_job_is_cancelled_and_a_live_jobs_run_is_not():
    proof_job = PROOF_COPY_RUN_KEY.split(":")[3]
    live_job = LIVE_ROW_RUN_KEY.split(":")[3]
    out = deliver(
        [
            {"session": PROOF_COPY_RUN_KEY, "content": "brief card from the row"},
            {"session": LIVE_ROW_RUN_KEY, "content": "brief card from the row"},
        ],
        events=[
            started(proof_job, "proof-today-brief-20261228T094000Z"),
            started(live_job, "today-brief"),
        ],
    )
    assert cancelled(out["sent"][0]), out
    assert out["sent"][1] is None, out


@needs_node
def test_a_removed_proof_job_id_is_forgotten():
    proof_job = PROOF_COPY_RUN_KEY.split(":")[3]
    out = deliver(
        [{"session": PROOF_COPY_RUN_KEY, "content": "brief card from the row"}],
        events=[
            started(proof_job, "proof-today-brief-20261228T094000Z"),
            {"action": "removed", "jobId": proof_job},
        ],
    )
    assert out["sent"] == [None], out


@needs_node
def test_a_held_back_delivery_keeps_its_text_for_the_proof_and_not_its_chat(tmp_path):
    proof_job = PROOF_COPY_RUN_KEY.split(":")[3]
    deliver(
        [
            {"session": PROOF_TURN_KEY, "content": "proof turn card"},
            {"session": PROOF_COPY_RUN_KEY, "content": "brief card from the row"},
            {
                "session": "agent:kit:main",
                "content": "Morning brief: two things today.",
            },
        ],
        events=[started(proof_job, "proof-today-brief-20261228T094000Z")],
        held=tmp_path,
    )
    files = {
        f.name: [json.loads(line) for line in f.read_text().splitlines()]
        for f in tmp_path.iterdir()
    }
    assert sorted(files) == [
        f"job-{proof_job}.jsonl",
        "session-proof-kit-20261228t093320z.jsonl",
    ]
    assert [
        m["content"] for m in files["session-proof-kit-20261228t093320z.jsonl"]
    ] == ["proof turn card"]
    assert [m["content"] for m in files[f"job-{proof_job}.jsonl"]] == [
        "brief card from the row"
    ]
    assert all(m["channel"] == "telegram" for kept in files.values() for m in kept)
    assert "123456789" not in "".join(f.read_text() for f in tmp_path.iterdir())


@needs_node
def test_the_text_kept_of_a_proof_is_what_a_live_run_would_send(tmp_path):
    # The 27 Dec evening journal opened with a working note the gateway drops
    # (test_scheduled_working_notes.py owns that rule).
    journal = json.loads(
        (REPO / "scripts/tests/fixtures/scheduled-working-notes.json").read_text()
    )["evening_journal"]["delivered"]
    proof_job = PROOF_COPY_RUN_KEY.split(":")[3]
    out = deliver(
        [
            {"session": LIVE_ROW_RUN_KEY, "content": journal},
            {"session": PROOF_COPY_RUN_KEY, "content": journal},
        ],
        events=[started(proof_job, "proof-evening-journal-20261228T094000Z")],
        held=tmp_path,
    )
    live = out["sent"][0]["content"]
    assert live != journal
    (kept,) = [
        json.loads(line)
        for line in (tmp_path / f"job-{proof_job}.jsonl").read_text().splitlines()
    ]
    assert kept["content"] == live


@needs_node
@pytest.mark.parametrize(
    "session",
    [
        "agent:kit:main",  # Kit's own chat
        "agent:kit:explicit:ctl-1",  # an explicit session with another name
        "agent:main:explicit:portal-123",  # a portal session
        "agent:kit:explicit:proofreader-notes",  # proof as part of a longer word
        None,  # a command automation's announce and a CLI send carry no key
    ],
)
def test_the_owners_own_messages_are_not_touched(session):
    out = deliver([{"session": session, "content": "Morning brief: two things today."}])
    assert out["sent"] == [None], out


# --- the CLI door ------------------------------------------------------------

REAL_CLI = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["CLI_LOG"], "a") as f:
    f.write(json.dumps(args) + "\n")
jobs = json.loads(os.environ["CLI_JOBS"])
if args[:2] == ["cron", "get"]:
    job = jobs.get(args[2])
    if job is None:
        sys.stdout.write(os.environ["CLI_GET_MISSING"])
        sys.exit(1)
    print(json.dumps(job, indent=2))
if args[:2] == ["cron", "runs"]:
    runs = json.loads(os.environ["CLI_RUNS"]).get(args[2], {"entries": []})
    print(json.dumps(runs, indent=2))
"""


@pytest.fixture
def door(tmp_path):
    real = tmp_path / "openclaw.mjs"
    real.write_text(REAL_CLI)
    real.chmod(0o755)
    log = tmp_path / "cli.jsonl"
    env = {
        **os.environ,
        "OPENCLAW_LIVE_DOOR": "on",
        "OPENCLAW_DOOR_REAL": str(real),
        "CLI_LOG": str(log),
        "CLI_JOBS": json.dumps(
            {LIVE_ROW["id"]: LIVE_ROW, PROOF_COPY["id"]: PROOF_COPY}
        ),
        "CLI_GET_MISSING": GET_MISSING,
        "CLI_RUNS": json.dumps({LIVE_ROW["id"]: LIVE_ROW_RUNS}),
    }
    env.pop("OPENCLAW_LIVE_RUN", None)

    def run(*args, **extra):
        r = subprocess.run(
            ["sh", str(DOOR), *args],
            env={**env, **extra},
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        ran = (
            [json.loads(line) for line in log.read_text().splitlines()]
            if log.exists()
            else []
        )
        log.unlink(missing_ok=True)
        return r, ran

    return run


LIVE = LIVE_ROW["id"]
REFUSED = [
    # "--dry-run" as the text of the message sends it.
    ["message", "send", "--target", "123456789", "--message", "--dry-run"],
    # What the proofs that reached the owner's chat ran.
    ["cron", "run", LIVE, "--wait", "--expect-final", "--json"],
    ["automations", "run", LIVE],
    ["--log-level", "warn", "cron", "run", "--wait", LIVE],
    [
        "agent",
        "--agent",
        "kit",
        "--session-key",
        "agent:kit:main",
        "--message",
        "callback_data: brief:done",
    ],
    ["agent", "--agent", "kit", "-m", "callback_data: brief:done"],
    ["agent", "--agent", "kit", "--session-id", "proof-kit-1", "--deliver", "-m", "hi"],
    [
        "agent",
        "--agent",
        "kit",
        "--session-id",
        "proof-kit-1",
        "--to",
        "123456789",
        "-m",
        "hi",
    ],
    [
        "agent",
        "--agent",
        "kit",
        "--session-id",
        "proof-kit-1",
        "--reply-channel=telegram",
        "-m",
        "hi",
    ],
    ["agent", "exec", "-m", "hi"],
    [
        "message",
        "send",
        "--channel",
        "telegram",
        "--target",
        "123456789",
        "--message",
        "test",
    ],
    [
        "message",
        "--channel",
        "telegram",
        "edit",
        "--message-id",
        "101",
        "--message",
        "x",
    ],
    ["system", "event", "--text", "wake up", "--mode", "now"],
    ["system", "event", "--session-key", "agent:kit:main", "--text", "wake up"],
]


@pytest.mark.parametrize("args", REFUSED, ids=lambda a: " ".join(a)[:60])
def test_the_live_gateway_refuses_a_command_that_reaches_the_owners_chat(door, args):
    r, ran = door(*args)
    assert r.returncode == 77, r.stderr
    assert "refused on the live gateway" in r.stderr
    assert "scripts/openclaw-proof.sh" in r.stderr
    # The CLI itself never ran the command; only the door's lookups ran.
    assert all(call[:2] in (["cron", "get"], ["cron", "runs"]) for call in ran), ran


def test_a_refused_forced_run_names_the_row_and_its_proof(door):
    r, _ = door("cron", "run", LIVE, "--wait")
    assert f"cron run of the live automation today-brief ({LIVE})" in r.stderr
    assert f"scripts/openclaw-proof.sh row {LIVE}" in r.stderr


def test_a_row_the_gateway_cannot_find_is_refused(door):
    r, ran = door("cron", "run", "no-such-job")
    assert r.returncode == 77
    assert "could not be read" in r.stderr
    assert ran == [["cron", "get", "no-such-job", "--json"]]


def test_the_alert_remedys_rerun_of_an_mcp_start_failure_passes_and_says_so(door):
    # docs/runbook.md "Alert remedies", openclaw-run-failed: that run sent nothing.
    args = ["cron", "run", LIVE, "--wait", "--wait-timeout", "10m"]
    r, ran = door(*args, CLI_RUNS=json.dumps({LIVE: MCP_START_RUNS}))
    assert r.returncode == 0, r.stderr
    assert ran[-1] == args
    assert "failed at the MCP start and sent nothing" in r.stderr


def test_a_rerun_after_any_other_failure_is_refused(door):
    r, ran = door(
        "cron", "run", LIVE, "--wait", CLI_RUNS=json.dumps({LIVE: FAILED_RUNS})
    )
    assert r.returncode == 77
    assert f"cron run of the live automation today-brief ({LIVE})" in r.stderr
    assert ran[-1][:2] == ["cron", "runs"]


PASSED = [
    # OpenClaw 2026.12.14: "--dry-run  Print payload and skip sending".
    [
        "message",
        "send",
        "--channel",
        "telegram",
        "--target",
        "123456789",
        "--message",
        "test",
        "--dry-run",
    ],
    ["cron", "run", PROOF_COPY["id"], "--wait", "--wait-timeout", "15m", "--json"],
    ["cron", "run", LIVE, "--due", "--json"],
    ["cron", "list", "--all", "--json"],
    ["cron", "add", "--name", "today-brief", "--announce", "--to", "123456789"],
    # deploy-openclaw.sh's smoke turn.
    [
        "agent",
        "--agent",
        "kit",
        "--session-id",
        "deploy-smoke-kit-20261228T091500Z",
        "--model",
        "anthropic/claude-haiku-5-5",
        "--timeout",
        "150",
        "--json",
        "-m",
        "reply pong",
    ],
    [
        "agent",
        "--agent",
        "kit",
        "--session-key",
        "agent:kit:probe",
        "--message",
        "list your tools",
    ],
    [
        "agent",
        "--agent",
        "kit",
        "--session-id=proof-kit-2",
        "-m",
        "callback_data: brief:done",
    ],
    ["message", "read", "--channel", "telegram", "--target", "123456789"],
    ["system", "event", "--session-key", "agent:kit:proof-kit-3", "--text", "wake up"],
    ["system", "heartbeat", "last"],
    ["gateway", "call", "cron.add", "--params", "{}"],
    ["message", "send", "--help"],
]


@pytest.mark.parametrize("args", PASSED, ids=lambda a: " ".join(a)[:60])
def test_every_other_command_runs_unchanged(door, args):
    r, ran = door(*args)
    assert r.returncode == 0, r.stderr
    assert ran[-1] == args


def test_with_the_door_off_every_command_runs_unchanged(door):
    # A rehearsal or canary container of the same image has no live chat.
    args = ["cron", "run", LIVE, "--wait"]
    r, ran = door(*args, OPENCLAW_LIVE_DOOR="")
    assert r.returncode == 0 and ran == [args]


def test_a_live_run_the_owner_asked_for_passes_and_says_so(door):
    args = [
        "message",
        "send",
        "--channel",
        "telegram",
        "--target",
        "123456789",
        "--message",
        "x",
    ]
    r, ran = door(*args, OPENCLAW_LIVE_RUN="owner-asked")
    assert r.returncode == 0 and ran == [args]
    assert "OPENCLAW_LIVE_RUN=owner-asked" in r.stderr


# --- openclaw-proof.sh ---------------------------------------------------------

# `docker ps` names one gateway; `docker exec <gw> [timeout N] openclaw ...` runs
# the real door, in front of a stand-in CLI that serves the recorded outputs and
# keeps the jobs in a file.
FAKE_DOCKER = r"""#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
if args[0] == "ps":
    print("gw123")
    sys.exit(0)
assert args[:2] == ["exec", "gw123"], args
rest = args[2:]
if rest[0] == "timeout":
    with open(os.environ["TIMEOUT_LOG"], "a") as f:
        f.write(rest[1] + "\n")
    rest = rest[2:]
if rest[0] == "sh":
    os.execvp("sh", rest)
assert rest[0] == "openclaw", rest
os.execvp("sh", ["sh", os.environ["DOOR"], *rest[1:]])
"""

PROOF_CLI = r"""#!/usr/bin/env python3
import json, os, pathlib, subprocess, sys
root = pathlib.Path(os.environ["FAKE_ROOT"])
args = sys.argv[1:]
with (root / "cli.jsonl").open("a") as f:
    f.write(json.dumps(args) + "\n")
fx = pathlib.Path(os.environ["FIXTURES"])
jobs_file = root / "jobs.json"
jobs = json.loads(jobs_file.read_text())
def save():
    jobs_file.write_text(json.dumps(jobs))
def hold(session_key):
    # A held-back delivery, in the file the plugin's own heldFile names.
    if not os.environ.get("HOLD"):
        return
    name = subprocess.run(
        ["node", "--input-type=module", "-e",
         "const { heldFile } = await import(process.env.PROOF_RUN_JS); process.stdout.write(heldFile(process.argv[1]));",
         session_key],
        capture_output=True, text=True, check=True,
    ).stdout
    held = pathlib.Path(os.environ["OPENCLAW_PROOF_HELD"])
    held.mkdir(exist_ok=True)
    (held / name).write_text((fx / "held-proof-turn.jsonl").read_text())
if args[:2] == ["cron", "get"]:
    if args[2] not in jobs:
        sys.stdout.write((fx / "cron-get-missing.txt").read_text())
        sys.exit(1)
    print("[gateway] a log line before the json")
    print(json.dumps(jobs[args[2]], indent=2))
elif args[:2] == ["cron", "list"]:
    print(json.dumps({"jobs": list(jobs.values())}))
elif args[:3] == ["gateway", "call", "cron.add"]:
    params = json.loads(args[args.index("--params") + 1])
    # The gateway's cron.add refuses a trigger on a one-time schedule.
    if "trigger" in params and params["schedule"]["kind"] not in ("every", "cron", "stream"):
        print(json.dumps({"error": {"message": "invalid cron.add params: cron triggers require an every, cron, or stream schedule; schedule.kind=\"at\" cannot include trigger."}}))
        sys.exit(1)
    (root / "added.json").write_text(json.dumps(params))
    job = json.loads((fx / "cron-add-proof-copy.json").read_text())
    job.update(name=params["name"])
    jobs[job["id"]] = job
    save()
    print(json.dumps(job, indent=2))
elif args[:2] == ["cron", "run"]:
    hold(f"agent:kit:cron:{args[2]}:run:90bf2187-0429-46df-b639-c8927f125be4")
elif args[:2] == ["cron", "runs"]:
    runs = json.loads((fx / "cron-runs-proof-copy.json").read_text())
    if os.environ.get("RUN_FAILS"):
        runs["entries"][0].update(status="error", error="model call failed for chat 123456789")
    print(json.dumps(runs, indent=2))
elif args[:2] == ["cron", "rm"]:
    jobs.pop(args[2], None)
    save()
    print(json.dumps({"ok": True, "removed": True}, indent=2))
elif args[0] == "agent":
    # The gateway keys an explicit session id lowercased.
    hold("agent:kit:explicit:" + args[args.index("--session-id") + 1].lower())
    turn = "agent-reel-turn.json" if os.environ.get("SESSION") == "reel" else "agent-proof-turn.json"
    print(json.dumps(json.loads((fx / turn).read_text()), indent=2))
elif args[:2] == ["sessions", "delete"]:
    # The live gateway's answer (DELETE_ANSWER, default a deleted session), naming
    # the key it was asked for.
    path = pathlib.Path(os.environ["DELETE_ANSWERS"]) / os.environ.get("DELETE_ANSWER", "deleted.json")
    text = path.read_text()
    if path.suffix == ".json":
        answer = json.loads(text)
        answer["results"][0]["key"] = args[2]
        text = json.dumps(answer, indent=2)
    print(text)
    sys.exit(0 if '"status": "deleted"' in text else 1)
elif args[:2] == ["gateway", "call"] and args[2] in ("chat.history", "sessions.get"):
    # The proof session as the gateway reads it. SESSION=reel is the reel turn:
    # as it stood when the turn ended for the first WAKE_AFTER reads (unset:
    # every read), then once the command's exit had woken the session and that
    # turn had ended. Otherwise a turn whose one exec finished inside it.
    method = args[2]
    count = root / (method + ".count")
    n = int(count.read_text()) + 1 if count.exists() else 1
    count.write_text(str(n))
    if os.environ.get("SESSION") == "reel":
        woken = n > int(os.environ.get("WAKE_AFTER", sys.maxsize))
        name = method.replace(".", "-") + (
            "-reel-woken.json" if woken else "-reel-turn-ended.json"
        )
    else:
        name = "chat-history-foreground-exec.json" if method == "chat.history" else None
        if name is None:
            sys.exit("unexpected: " + " ".join(args))
    print("[gateway] a log line before the json")
    print(json.dumps(json.loads((fx / name).read_text()), indent=2))
else:
    sys.exit("unexpected: " + " ".join(args))
"""


@pytest.fixture
def box(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, text in (("docker", FAKE_DOCKER), ("openclaw.mjs", PROOF_CLI)):
        (bindir / name).write_text(text)
        (bindir / name).chmod(0o755)
    main_row = {
        **LIVE_ROW,
        "id": "main-row-1",
        "name": "morning-wake",
        "sessionTarget": "main",
    }
    (tmp_path / "jobs.json").write_text(
        json.dumps({LIVE_ROW["id"]: LIVE_ROW, "main-row-1": main_row})
    )
    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "DOOR": str(DOOR),
        "OPENCLAW_LIVE_DOOR": "on",
        "OPENCLAW_DOOR_REAL": str(bindir / "openclaw.mjs"),
        "FAKE_ROOT": str(tmp_path),
        "FIXTURES": str(FIXTURES),
        "DELETE_ANSWERS": str(DELETE_ANSWERS),
        "TIMEOUT_LOG": str(tmp_path / "timeouts.txt"),
        "OPENCLAW_PROOF_HELD": str(tmp_path / "held"),
        "OPENCLAW_PROOF_POLL": "0",
        "PROOF_RUN_JS": (PLUGIN / "proof-run.js").as_uri(),
    }
    env.pop("OPENCLAW_LIVE_RUN", None)

    def run(*args, **extra):
        return subprocess.run(
            ["bash", str(PROOF), *args],
            env={**env, **extra},
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

    def cli():
        f = tmp_path / "cli.jsonl"
        return (
            [json.loads(line) for line in f.read_text().splitlines()]
            if f.exists()
            else []
        )

    def reads(method):
        f = tmp_path / (method + ".count")
        return int(f.read_text()) if f.exists() else 0

    run.cli = cli
    run.reads = reads
    run.added = lambda: json.loads((tmp_path / "added.json").read_text())
    run.jobs = lambda: json.loads((tmp_path / "jobs.json").read_text())
    return run


def test_a_row_proof_runs_a_copy_that_delivers_nowhere_and_removes_it(box):
    r = box("row", "today-brief")
    assert r.returncode == 0, r.stdout + r.stderr
    added = box.added()
    assert added["name"].startswith("proof-today-brief-")
    assert added["delivery"] == {"mode": "none"} and added["failureAlert"] is False
    # What the run does is the live row's.
    for key in ("agentId", "sessionTarget", "wakeMode", "payload"):
        assert added[key] == LIVE_ROW[key]
    assert added["schedule"]["kind"] == "at" and added["deleteAfterRun"] is False
    # Only fields cron.add takes (it refused the read-only ones `cron get` adds).
    for key in (
        "id",
        "state",
        "scheduledToolPolicy",
        "ownerProfileId",
        "sessionKey",
        "lastRunStatus",
    ):
        assert key not in added
    ran = [c[:2] for c in box.cli()]
    assert ["cron", "run"] in ran, "the copy's forced run passed the door"
    assert "run: status=ok, delivery=not-requested" in r.stdout
    assert "text it would have delivered:\nproof done" in r.stdout
    copy_id = PROOF_COPY["id"]
    assert f"removed: proof copy {copy_id}" in r.stdout
    assert copy_id not in box.jobs() and LIVE_ROW["id"] in box.jobs()


def test_a_row_with_a_gate_proof_runs_a_copy_on_a_recurring_schedule(box, tmp_path):
    # needs-you-push is a cron row with a gate trigger: the gateway refuses a trigger
    # on a one-time copy, so the copy keeps the trigger on a schedule that is not due.
    gated = {**LIVE_ROW, "trigger": {"script": "return { fire: false };"}}
    (tmp_path / "jobs.json").write_text(json.dumps({LIVE_ROW["id"]: gated}))
    r = box("row", LIVE_ROW["id"])
    assert r.returncode == 0, r.stdout + r.stderr
    added = box.added()
    assert added["trigger"] == gated["trigger"]
    assert added["schedule"]["kind"] == "cron"
    assert added["schedule"]["expr"] == "0 0 1 1 *"


def test_a_failed_proof_run_exits_nonzero_masks_chats_and_still_removes_the_copy(box):
    r = box("row", LIVE_ROW["id"], RUN_FAILS="1")
    assert r.returncode == 1
    assert "run: status=error" in r.stdout
    assert "for chat <chat-id>" in r.stdout and "123456789" not in r.stdout
    assert PROOF_COPY["id"] not in box.jobs()


def test_a_main_session_row_is_not_copied(box):
    r = box("row", "main-row-1")
    assert r.returncode == 1
    assert "runs in the agent's main session, the owner's chat" in r.stderr
    assert "openclaw-proof.sh turn --agent kit" in r.stderr
    assert not [c for c in box.cli() if c[:2] == ["gateway", "call"]]


def test_an_unknown_row_is_named(box):
    r = box("row", "no-such-row")
    assert r.returncode == 1
    assert "no automation with the id or name 'no-such-row'" in r.stderr


def test_a_proof_turn_runs_in_a_proof_session_with_no_delivery(box):
    r = box("turn", "--agent", "kit", "callback_data: brief:done")
    assert r.returncode == 0, r.stdout + r.stderr
    (turn,) = [c for c in box.cli() if c[0] == "agent"]
    session = turn[turn.index("--session-id") + 1]
    assert session.startswith("proof-kit-")
    assert turn[turn.index("-m") + 1] == "callback_data: brief:done"
    for flag in ("--deliver", "--to", "--channel", "--reply-to", "--reply-channel"):
        assert flag not in turn
    assert "reply:\nproof done" in r.stdout and "tools called: message" in r.stdout
    # The learnclaw rehearsal reads the turn's token cost here (docs/runbook.md).
    assert (
        "tokens: input 10, output 5, cache read 0, cache write 0; total 15" in r.stdout
    )


def test_a_proof_turn_is_bounded_inside_the_container(box, tmp_path):
    # A held-back exec approval prompt leaves the turn waiting past --timeout.
    r = box("turn", "--timeout", "20", "run ls")
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "timeouts.txt").read_text().split() == ["50"]


@needs_node
@pytest.mark.parametrize(
    "args", [["row", "today-brief"], ["turn", "callback_data: brief:done"]]
)
def test_a_proof_prints_what_the_gateway_held_back_and_deletes_it(box, tmp_path, args):
    r = box(*args, HOLD="1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (
        "held back from a chat: 1\n--- to telegram at 2026-12-28T09:55:43.699Z\nbrief card from the row\n"
        in r.stdout
    )
    assert list((tmp_path / "held").iterdir()) == []


def test_a_proof_with_nothing_held_back_says_so(box):
    r = box("turn", "callback_data: brief:done")
    assert "held back from a chat: nothing" in r.stdout


# A long exec returns a handle after awaitResults' two minutes, and the agent
# answers in the turn the command's exit wakes (docs/runbook.md, "Watching a
# video"). A proof turn that printed only the first reply read a reel watch that
# had finished, with its transcript in that later reply, as one that returned
# none. The reel readings are the live gateway's chat.history and sessions.get of
# one Kit proof turn on a public reel: when the turn had ended, and once the turn
# the watch's exit woke had ended.
REEL_NOTE = "I'm watching the reel now. When it finishes I'll send you what it says and what's on screen."
REEL_HANDLE = "dawn-willow:5def313f760a"
# The turn the watch's exit woke answers with what the reel says.
REEL_WOKEN = (
    "woken by: Exec completed (dawn-wil, code 0, 2m57s)\n"
    "reply:\n**The reel is a farewell to Portugal's national team"
)


def test_a_proof_turn_waits_for_the_turn_its_commands_exit_wakes_and_prints_its_reply(
    box,
):
    r = box("turn", "watch the reel", SESSION="reel", WAKE_AFTER="2")
    assert r.returncode == 0, r.stdout + r.stderr
    # The handle says "times out in 58m": 3480 s, and the woken turn gets the
    # turn's --timeout, 300 s by default.
    steps = [
        "reply:\nI'll read the video-eval skill first.",
        REEL_NOTE,
        f"still running: {REEL_HANDLE}, whose exit wakes the session; waiting for that turn, at most 3780 s",
        REEL_WOKEN,
        "held back from a chat: nothing",
    ]
    at = [r.stdout.index(step) for step in steps]
    assert at == sorted(at), r.stdout
    # It read on past the two readings of the session as the turn left it.
    assert box.reads("sessions.get") > 2
    (turn,) = [c for c in box.cli() if c[0] == "agent"]
    key = "agent:kit:explicit:" + turn[turn.index("--session-id") + 1].lower()
    for call in [c for c in box.cli() if c[:2] == ["gateway", "call"]]:
        params = json.loads(call[call.index("--params") + 1])
        assert key in (params.get("sessionKey"), params.get("key")), call


def test_a_proof_turn_whose_commands_ended_inside_it_does_not_wait(box):
    r = box("turn", "the three newest open issues")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "still running" not in r.stdout
    assert box.reads("chat.history") == 1 and box.reads("sessions.get") == 0


def proof_session_key(box):
    (turn,) = [c for c in box.cli() if c[0] == "agent"]
    # The gateway keys an explicit session id lowercased.
    return "agent:kit:explicit:" + turn[turn.index("--session-id") + 1].lower()


def test_a_proof_turn_deletes_its_session_once_it_ends(box):
    r = box("turn", "callback_data: brief:done")
    assert r.returncode == 0, r.stdout + r.stderr
    key = proof_session_key(box)
    # The last call, after the turn and the read of its session.
    assert box.cli()[-1] == [
        "sessions",
        "delete",
        key,
        "--agent",
        "kit",
        "--yes",
        "--json",
    ]
    assert r.stdout.rstrip().endswith(f"deleted: proof session {key}")


def test_a_proof_turn_stops_waiting_at_its_limit_fails_and_still_deletes_its_session(
    box,
):
    r = box("turn", "watch the reel", SESSION="reel", OPENCLAW_PROOF_FOLLOW="1")
    assert r.returncode == 1
    assert REEL_NOTE in r.stdout and "held back from a chat: nothing" in r.stdout
    assert (
        f"openclaw-proof: no turn woken by the exit of {REEL_HANDLE} had ended in 1 s; "
        "OPENCLAW_PROOF_FOLLOW=<seconds> waits longer"
    ) in r.stderr
    key = proof_session_key(box)
    assert box.cli()[-1][:3] == ["sessions", "delete", key]
    assert f"deleted: proof session {key}" in r.stdout


def test_a_proof_turn_whose_session_cannot_be_deleted_fails_naming_the_command(box):
    r = box("turn", "callback_data: brief:done", DELETE_ANSWER="unreachable.txt")
    assert r.returncode == 1
    assert "reply:\nproof done" in r.stdout
    key = proof_session_key(box)
    assert (
        f"openclaw-proof: could not delete the session {key} (Gateway not reachable at "
        f"ws://127.0.0.1:9 (ECONNREFUSED).); it stays in kit's chat list until: "
        f"openclaw sessions delete {key} --agent kit --yes"
    ) in r.stderr


@pytest.mark.parametrize("args", [[], ["row"], ["turn"], ["turn", "--agent"], ["nope"]])
def test_usage_errors_exit_2(box, args):
    assert box(*args).returncode == 2
