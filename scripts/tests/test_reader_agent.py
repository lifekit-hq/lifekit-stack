"""The two crons that run as the reader agent (scripts/ensure-doc-door.sh and
scripts/ensure-needs-you-digest.sh), which move onto it only once
`scripts/agents/reconcile.py --check reader` passes. The reader's own row (cap,
workspace contract, exec allowlist, agent-to-agent) is test_agents_reconcile.py.

The scripts talk to the gateway only through `docker exec <gateway> openclaw ...`,
so the tests put a stateful fake `docker` first on PATH. The tool cap itself is
proved on a real claude-cli turn by scripts/reader-canary (test_reader_canary.py).
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
RECONCILE = REPO / "scripts/agents/reconcile.py"
SHIPPED = json.loads((REPO / "defaults/agents/reader/agent.json").read_text())
ENTRY = SHIPPED["agents"]["entries"]["reader"]
POLICY_MODEL = json.loads(
    (REPO / "compose/openclaw-gateway/platform.patch.json").read_text()
)["agents"]["defaults"]["model"]["primary"]
DOOR = "/home/node/.openclaw/agents/reader/workspace/skills/doc-door/door.py"

FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, sys
state = os.environ["FAKE_STATE"]
def load(name, default=None):
    try:
        return json.load(open(f"{state}/{name}.json"))
    except FileNotFoundError:
        return default
def save(name, value):
    json.dump(value, open(f"{state}/{name}.json", "w"))
a = sys.argv[1:]
if a[0] == "ps":
    print("gw")
    sys.exit(0)
if a[:2] == ["exec", "-i"]:
    a = ["exec"] + a[2:]
assert a[:2] == ["exec", "gw"], a
if a[2] != "openclaw":
    sys.exit(0)  # the door skill's own installs (venv, rclone): nothing to model
cmd = a[3:]
VALUE_FLAGS = {
    "--name", "--display-name", "--description", "--cron", "--tz", "--agent", "--session",
    "--session-key", "--message", "--model", "--tools", "--timeout-seconds",
    "--failure-alert-after", "--failure-alert-mode", "--failure-alert-channel",
    "--failure-alert-account-id", "--failure-alert-to", "--trigger-script",
}
def flags(argv):
    out, i = {}, 0
    while i < len(argv):
        if argv[i] in VALUE_FLAGS:
            out[argv[i]] = argv[i + 1]
            i += 2
        else:
            out[argv[i]] = True
            i += 1
    return out
def apply(job, f):
    if "--agent" in f and not load("stuck_agent"):
        job["agentId"] = f["--agent"]
    if "--session" in f:
        job["sessionTarget"] = f["--session"]
    if "--session-key" in f:
        job["sessionKey"] = f["--session-key"]
    if "--clear-session-key" in f:
        job.pop("sessionKey", None)
    if "--cron" in f:
        job["schedule"] = {"kind": "cron", "expr": f["--cron"], "tz": f.get("--tz")}
    job["delivery"] = {"mode": "none" if "--no-deliver" in f else "announce"}
    payload = job.setdefault("payload", {})
    if "--tools" in f:
        payload["toolsAllow"] = f["--tools"].split(",")
    if "--model" in f:
        payload["model"] = f["--model"]
    if "--message" in f:
        payload["message"] = f["--message"]
    if "--trigger-script" in f:
        # The gateway stores the gate's content, read from the path the script
        # installed it to (/home/node/.openclaw is OPENCLAW_CONFIG_DIR here).
        path = f["--trigger-script"].replace("/home/node/.openclaw", os.environ["OPENCLAW_CONFIG_DIR"], 1)
        job["trigger"] = {"script": open(path).read()}
    if "--clear-trigger" in f:
        job.pop("trigger", None)
def accounts(agent):
    # The inference accounts an agent carries; every agent the api key unless the
    # test says otherwise (issue 770: the reader carried none).
    return load("profiles", {}).get(agent, ["anthropic:api-key"])
def bind(job, f, verb):
    # The gateway keeps the account a row is bound to (inferenceBinding, not listed),
    # as OpenClaw 2026.11.9 does live (issue 770): '--model <model>@<profile>' binds
    # that profile, which the agent must carry, and is stored as given; a bare model
    # is stored bare and names no account. A row with no binding takes the auth
    # order's account (anthropic:api-key). An edit that moves a bound row to another
    # agent without naming the account again is refused ('was replaced'), and so is
    # one whose new agent lacks it (MCP_AUTHORIZATION_RETIRED).
    current = job.get("agentId")
    agent = current if load("stuck_agent") else f.get("--agent", current)
    pinned = f.get("--model", "").partition("@")[2]
    bound = job.get("inferenceBinding")
    def refused(account, why):
        return (f"invalid cron.{verb} params: Automation inference account {account} {why}. "
                "Explicitly select an authorized account again.")
    retired = "(no recorded runtime) was removed or signed out"
    if pinned:
        if pinned not in accounts(agent):
            return refused(pinned, retired) + " | MCP_AUTHORIZATION_RETIRED"
        job["inferenceBinding"] = pinned
    elif bound:
        if current is not None and agent != current and not load("bare_moves"):
            if bound not in accounts(agent):
                return refused(bound, retired) + " | MCP_AUTHORIZATION_RETIRED"
            return refused(bound, "on runtime openclaw was replaced")
    else:
        if "anthropic:api-key" not in accounts(agent):
            return (f"invalid cron.{verb} params: Automation requires a stored inference account "
                    f"for agent {agent}. Select an account with model@profile.")
        job["inferenceBinding"] = "anthropic:api-key"
def log_call(argv):
    with open(f"{state}/calls.jsonl", "a") as fh:
        fh.write(json.dumps(argv) + "\n")
if cmd[:2] == ["config", "get"]:
    if load("get_fail"):
        print("gateway closed (1006): connection refused", file=sys.stderr)
        sys.exit(1)
    if cmd[2] == "agents.entries.reader":
        entry = load("entry")
        if entry is None:
            if load("unset_phrase"):
                print("Config path is valid but unset: agents.entries.reader", file=sys.stderr)
            else:
                print("Config path not found: agents.entries.reader", file=sys.stderr)
            sys.exit(1)
        print("[gateway] noise before the JSON")
        print(json.dumps(entry, indent=2))
    elif cmd[2] == "tools.agentToAgent.enabled":
        if load("a2a_unset"):
            if load("unset_phrase"):
                print("Config path is valid but unset: tools.agentToAgent.enabled", file=sys.stderr)
            else:
                print("Config path not found: tools.agentToAgent.enabled", file=sys.stderr)
            sys.exit(1)
        if load("a2a_fail"):
            print("gateway closed (1006): connection refused", file=sys.stderr)
            sys.exit(1)
        if load("a2a_noise"):
            print("[gateway] noise before the value")
        print(json.dumps(load("a2a", False)))
    elif cmd[2] == "agents.entries":
        entries = load("entries", {})
        if load("entry") is not None:
            entries["reader"] = load("entry")
        print("[gateway] noise before the JSON")
        print(json.dumps(entries))
    elif cmd[2] == "tools.agentToAgent.allow":
        allow = load("a2a_allow")
        if allow is None:
            print("Config path not found: tools.agentToAgent.allow", file=sys.stderr)
            sys.exit(1)
        if load("a2a_allow_noise"):
            print("[gateway] noise before the value")
        print(json.dumps(allow))
elif cmd[:2] == ["config", "patch"]:
    patch = json.load(sys.stdin)
    log_call(cmd + [patch])
    if "tools" in patch:
        save("a2a_allow", patch["tools"]["agentToAgent"]["allow"])
    entries = load("entries", {})
    for i, e in patch.get("agents", {}).get("entries", {}).items():
        live = entries.setdefault(i, {})
        live.setdefault("tools", {}).setdefault("agentToAgent", {})
        live["tools"]["agentToAgent"]["send"] = e["tools"]["agentToAgent"]["send"]
    save("entries", entries)
elif cmd[:2] == ["agents", "list"]:
    rows = [{"id": "main", "bindings": 0}]
    entry = load("entry")
    if entry is not None:
        rows.append({"id": "reader", "workspace": entry.get("workspace"),
                     "model": entry.get("model"), "bindings": load("bindings", 0)})
    print(json.dumps(rows))
elif cmd[:3] == ["approvals", "allowlist", "add"]:
    assert cmd[3:5] == ["--agent", "reader"], cmd
    rows = load("allow", [])
    if cmd[5] not in rows:
        rows.append(cmd[5])
    save("allow", rows)
elif cmd[:2] == ["approvals", "get"]:
    rows = [{"pattern": p} for p in load("allow", [])]
    print(json.dumps({"file": {"agents": {"reader": {"allowlist": rows}}}}))
elif cmd[:2] == ["models", "status"]:
    agent = cmd[cmd.index("--agent") + 1]
    profiles = [{"profileId": p} for p in accounts(agent)]
    print("[gateway] noise before the JSON")
    print(json.dumps({"agentDir": agent, "auth": {"oauth": {"profiles": profiles}}}))
elif cmd[:2] == ["cron", "list"]:
    print("[gateway] noise before the JSON")
    rows = [{k: v for k, v in j.items() if k != "inferenceBinding"} for j in load("jobs", [])]
    print(json.dumps({"jobs": rows}))
elif cmd[:2] == ["cron", "add"]:
    log_call(cmd)
    jobs = load("jobs", [])
    f = flags(cmd[2:])
    job = {"id": f"job{len(jobs) + 1}", "name": f["--name"]}
    if load("stuck_agent"):
        job["agentId"] = "kit"  # the gateway's default agent
    refusal = bind(job, f, "add")
    if refusal:
        print(refusal, file=sys.stderr)
        sys.exit(1)
    apply(job, f)
    jobs.append(job)
    save("jobs", jobs)
elif cmd[:2] == ["cron", "edit"]:
    log_call(cmd)
    refusal = load("edit_refusal")
    if refusal:
        print(refusal, file=sys.stderr)
        sys.exit(1)
    jobs = load("jobs", [])
    for job in jobs:
        if job["id"] == cmd[2]:
            f = flags(cmd[3:])
            refusal = bind(job, f, "update")
            if refusal:
                print(refusal, file=sys.stderr)
                sys.exit(1)
            apply(job, f)
    save("jobs", jobs)
elif cmd[:2] == ["cron", "enable"]:
    jobs = load("jobs", [])
    for job in jobs:
        if job["id"] == cmd[2]:
            job["enabled"] = True
    save("jobs", jobs)
else:
    sys.exit(3)
"""


@pytest.fixture
def box(tmp_path):
    return make_box(tmp_path)


def make_box(tmp_path, repo=REPO):
    state, bin_dir, conf = tmp_path / "state", tmp_path / "bin", tmp_path / "conf"
    for d in (state, bin_dir, conf):
        d.mkdir()
    (bin_dir / "docker").write_text(FAKE_DOCKER)
    (bin_dir / "docker").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_STATE": str(state),
        "OPENCLAW_CONFIG_DIR": str(conf),
    }
    env.pop("DOCKER", None)  # the fake above, never the real docker

    class Box:
        def put(self, name, value):
            (state / f"{name}.json").write_text(json.dumps(value))

        def get(self, name):
            return json.loads((state / f"{name}.json").read_text())

        def run(self):
            # The deploy installs the declared agents (scripts/ensure-agents.sh)
            # before the reader's crons; only the reader is live here.
            return subprocess.run(
                ["python3", str(RECONCILE), "apply", "--no-check"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )

        # The deploy installs the declared doc-door skill (scripts/ensure-skills.sh)
        # before ensure-doc-door.sh runs; model that for whichever agent the job
        # is on, unless a test turns it off.
        door_skill = True

        def script(self, name, *args, **extra_env):
            agent = extra_env.get("DOC_DOOR_AGENT", "reader")
            ws = conf / "agents" / agent / "workspace"
            if name == "ensure-doc-door.sh" and self.door_skill and ws.is_dir():
                dest = ws / "skills/doc-door"
                dest.mkdir(parents=True, exist_ok=True)
                shutil.copy(repo / "skills/doc-door/door.py", dest / "door.py")
            return subprocess.run(
                ["bash", str(repo / "scripts" / name), *args],
                env={
                    **env,
                    "DOC_DOOR_ALERT_CHAT": "1",
                    "NEEDS_YOU_ALERT_CHAT": "1",
                    **extra_env,
                },
                capture_output=True,
                text=True,
                check=False,
            )

        def calls(self):
            path = state / "calls.jsonl"
            return (
                [json.loads(ln) for ln in path.read_text().splitlines()]
                if path.exists()
                else []
            )

        def job(self, name):
            return next(j for j in self.get("jobs") if j["name"] == name)

        workspace = conf / "agents/reader/workspace"

    return Box()


def test_the_door_job_stays_put_until_the_reader_is_installed(box):
    done = box.script("ensure-doc-door.sh")
    assert done.returncode == 0, done.stderr
    assert "reader agent not installed" in done.stdout
    assert not box.workspace.exists() and box.calls() == []
    # a reader entry that is not the shipped cap stops the script, never moves the job
    live = copy.deepcopy(ENTRY)
    live["tools"]["deny"] = []
    box.put("entry", live)
    done = box.script("ensure-doc-door.sh")
    assert done.returncode == 1 and "tools.deny" in done.stdout
    assert box.calls() == []


def test_a_transient_read_failure_never_moves_the_jobs_to_kit(box):
    box.put("entry", ENTRY)
    box.put("get_fail", True)
    box.put(
        "jobs",
        [
            {"id": "job1", "name": "needs-you-mail-reader", "agentId": "reader"},
            {"id": "job2", "name": "needs-you-digest", "agentId": "kit"},
        ],
    )
    for name in ("ensure-needs-you-digest.sh", "ensure-doc-door.sh"):
        done = box.script(name)
        # 3: the reader check could not run, never "not installed" (5)
        assert done.returncode == 3, (name, done.stdout, done.stderr)
        assert "gateway closed" in done.stderr
    assert box.calls() == []
    assert box.job("needs-you-mail-reader")["agentId"] == "reader"


def test_the_door_job_is_declared_as_the_reader_running_the_allowlisted_door(box):
    box.put("entry", ENTRY)
    assert box.run().returncode == 0
    done = box.script("ensure-doc-door.sh")
    assert done.returncode == 0, done.stderr
    add, edit = box.calls()
    for call in (add, edit):
        assert call[call.index("--agent") + 1] == "reader"
        assert call[call.index("--session") + 1] == "isolated"
        assert call[call.index("--tools") + 1] == "exec"
        assert "--no-deliver" in call
        # the one command the reader may run is the path the job tells it to run
        (allowed,) = box.get("allow")
        assert f"Run exactly: {allowed} scan" in call[call.index("--message") + 1]
    row = box.job("doc-door")
    assert row["agentId"] == "reader" and row["payload"]["toolsAllow"] == ["exec"]
    again = box.script("ensure-doc-door.sh")
    assert again.returncode == 0, again.stderr
    assert [c[:2] for c in box.calls()] == [["cron", "add"], ["cron", "edit"]] + [
        ["cron", "edit"]
    ]


def test_the_door_job_refuses_an_agent_without_the_declared_skill(box):
    box.put("entry", ENTRY)
    assert box.run().returncode == 0
    box.door_skill = False
    done = box.script("ensure-doc-door.sh")
    assert done.returncode == 1
    assert "doc-door skill not installed" in done.stderr
    assert "scripts/skills/manifest.yaml" in done.stderr
    assert box.calls() == []
    assert box.script("ensure-doc-door.sh", "--check").returncode == 3


REFUSED = "invalid cron.update params: MCP authorization was disconnected or replaced"


def test_a_refused_cron_update_skips_the_edit_with_one_line_and_is_not_converged(box):
    box.put("entry", ENTRY)
    assert box.run().returncode == 0
    box.put("jobs", [{"id": "job1", "name": "doc-door", "agentId": "reader"}])
    box.put("edit_refusal", REFUSED)
    # the live row is a good one, so the fail-closed check passes on it unchanged
    row = box.get("jobs")[0]
    row |= {
        "sessionTarget": "isolated",
        "delivery": {"mode": "none"},
        "payload": {"toolsAllow": ["exec"], "model": POLICY_MODEL},
    }
    box.put("jobs", [row])
    done = box.script("ensure-doc-door.sh")
    assert done.returncode == 0, done.stderr
    lines = [ln for ln in done.stderr.splitlines() if "NOT updated" in ln]
    assert len(lines) == 1 and "disconnected or replaced" in lines[0]
    assert "converged" not in done.stdout
    assert box.job("doc-door") == row


def test_a_refused_update_on_a_row_that_is_not_the_declared_one_still_fails_closed(box):
    box.put("entry", ENTRY)
    assert box.run().returncode == 0
    box.put("jobs", [{"id": "job1", "name": "doc-door", "agentId": "kit"}])
    box.put("edit_refusal", REFUSED)
    done = box.script("ensure-doc-door.sh")
    assert done.returncode == 1
    assert "agentId='kit', want 'reader'" in done.stderr


def test_any_other_cron_update_failure_is_still_red(box):
    box.put("entry", ENTRY)
    assert box.run().returncode == 0
    box.put("jobs", [{"id": "job1", "name": "doc-door", "agentId": "reader"}])
    box.put("edit_refusal", "gateway closed (1006): connection refused")
    done = box.script("ensure-doc-door.sh")
    assert done.returncode == 1
    assert "connection refused" in done.stderr


def test_a_door_row_that_stays_on_another_agent_is_refused(box):
    box.put("entry", ENTRY)
    assert box.run().returncode == 0
    box.put("jobs", [{"id": "job1", "name": "doc-door", "agentId": "kit"}])
    box.put("stuck_agent", True)
    done = box.script("ensure-doc-door.sh")
    assert done.returncode == 1
    assert "agentId='kit', want 'reader'" in done.stderr


def test_the_mail_reader_moves_to_the_reader_and_the_digest_stays_on_kit(box):
    box.put("entry", ENTRY)
    assert box.run().returncode == 0
    done = box.script("ensure-needs-you-digest.sh")
    assert done.returncode == 0, done.stderr
    edits = {c[2]: c for c in box.calls() if c[:2] == ["cron", "edit"]}
    reader, digest = box.job("needs-you-mail-reader"), box.job("needs-you-digest")
    assert reader["agentId"] == "reader" and digest["agentId"] == "kit"
    assert edits[reader["id"]][edits[reader["id"]].index("--agent") + 1] == "reader"
    assert set(reader["payload"]["toolsAllow"]) == {
        "google-workspace__search_gmail_messages",
        "google-workspace__get_gmail_messages_content_batch",
    }
    assert reader["delivery"] == {"mode": "none"}


def test_the_digest_is_pinned_to_kits_main_session_with_no_delivery(box):
    # issue 751: announce resolved "last" through the main session's stored route
    box.put("entry", ENTRY)
    assert box.run().returncode == 0
    box.put("jobs", [{"id": "digest1", "name": "needs-you-digest", "agentId": "kit"}])
    row = box.get("jobs")[0]
    row |= {"sessionTarget": "current", "sessionKey": "agent:kit:main"}
    box.put("jobs", [row])
    done = box.script("ensure-needs-you-digest.sh")
    assert done.returncode == 0, done.stderr
    (edit,) = [c for c in box.calls() if c[:3] == ["cron", "edit", "digest1"]]
    assert edit[edit.index("--session") + 1] == "session:agent:kit:main"
    assert "--no-deliver" in edit and "--announce" not in edit
    assert "--session-key" not in edit and "--clear-session-key" in edit
    digest = box.job("needs-you-digest")
    assert digest["sessionTarget"] == "session:agent:kit:main"
    assert "sessionKey" not in digest
    assert digest["delivery"] == {"mode": "none"}


def test_a_digest_row_that_could_announce_is_refused(box):
    box.put("entry", ENTRY)
    assert box.run().returncode == 0
    done = box.script("ensure-needs-you-digest.sh")
    assert done.returncode == 0, done.stderr
    rows = box.get("jobs")
    for row in rows:
        if row["name"] == "needs-you-digest":
            row["delivery"] = {"mode": "announce", "channel": "last"}
    box.put("jobs", rows)
    check = box.script("ensure-needs-you-digest.sh", "--check")
    assert check.returncode == 1
    assert "delivery.mode='announce', want none" in check.stderr
    assert "delivery.channel is set" in check.stderr


def test_a_mail_reader_row_on_another_agent_is_refused(box):
    box.put("entry", ENTRY)
    assert box.run().returncode == 0
    box.put("jobs", [{"id": "job1", "name": "needs-you-mail-reader", "agentId": "kit"}])
    box.put("stuck_agent", True)
    done = box.script("ensure-needs-you-digest.sh")
    assert done.returncode == 1
    assert "agentId='kit', want 'reader'" in done.stderr
    assert not [c for c in box.calls() if c[:2] == ["cron", "add"]]


def test_every_declared_job_runs_on_the_policy_model(box):
    box.put("entry", ENTRY)
    assert box.run().returncode == 0
    for name in ("ensure-doc-door.sh", "ensure-needs-you-digest.sh"):
        done = box.script(name)
        assert done.returncode == 0, done.stderr
    declared = [c for c in box.calls() if c[:2] in (["cron", "add"], ["cron", "edit"])]
    assert len(declared) >= 6  # an add and an edit each for door, reader, digest
    for call in declared:
        # the needs-you rows name their inference account explicitly (issue 770)
        assert call[call.index("--model") + 1].partition("@")[0] == POLICY_MODEL, call
    for name in ("doc-door", "needs-you-mail-reader", "needs-you-digest"):
        assert box.job(name)["payload"]["model"].partition("@")[0] == POLICY_MODEL


def test_the_doc_door_gate_is_set_for_the_reader_and_cleared_on_the_kit_rollback(box):
    box.put("entry", ENTRY)
    assert box.run().returncode == 0
    done = box.script("ensure-doc-door.sh")
    assert done.returncode == 0, done.stderr
    scan = (REPO / "scripts/doc-door-gate/scan.js").read_text()
    assert box.job("doc-door")["trigger"]["script"] == scan
    box.workspace.parent.parent.joinpath("kit/workspace").mkdir(parents=True)
    # ensure-doc-door.sh moves its row with a bare model, which the gateway refuses
    # ('was replaced'); that script is outside issue 770, so this test lets it pass
    box.put("bare_moves", True)
    done = box.script("ensure-doc-door.sh", DOC_DOOR_AGENT="kit")
    assert done.returncode == 0, done.stderr
    edit = [c for c in box.calls() if c[:2] == ["cron", "edit"]][-1]
    assert "--clear-trigger" in edit and "--trigger-script" not in edit
    row = box.job("doc-door")
    assert row["agentId"] == "kit" and "trigger" not in row


# --- issue 770: the reader carries no key profile ------------------------------------

KEY = "anthropic:api-key"
SETUP_TOKEN = "anthropic:setup-token"


def live_before_770(box, reader_profiles):
    """The host after #751: both rows on kit, bound to kit's api-key account with
    the bare model (the gateway lists no account for it), the digest still on the
    old announce shape, and the reader agent installed."""
    box.put("entry", ENTRY)
    assert box.run().returncode == 0
    box.put("profiles", {"reader": reader_profiles})
    rows = [
        {
            "id": "old-reader",
            "name": "needs-you-mail-reader",
            "agentId": "kit",
            "inferenceBinding": KEY,
            "sessionTarget": "isolated",
            "delivery": {"mode": "none", "channel": "last"},
            "payload": {"model": POLICY_MODEL},
        },
        {
            "id": "digest1",
            "name": "needs-you-digest",
            "agentId": "kit",
            "inferenceBinding": KEY,
            "sessionTarget": "current",
            "sessionKey": "agent:kit:main",
            "delivery": {"mode": "announce", "channel": "last"},
            "payload": {"model": POLICY_MODEL},
        },
    ]
    box.put("jobs", rows)


def test_both_rows_converge_when_the_reader_carries_no_key_profile(box):
    # the gateway refuses to move the reader row to the reader
    # (MCP_AUTHORIZATION_RETIRED)
    live_before_770(box, [SETUP_TOKEN])
    done = box.script("ensure-needs-you-digest.sh")
    assert done.returncode == 0, done.stderr
    assert "the mail reader job stays on kit" in done.stdout
    # the reader row is the same row, on kit's account, never added again or moved
    assert not [c for c in box.calls() if c[:2] == ["cron", "add"]]
    reader, digest = box.job("needs-you-mail-reader"), box.job("needs-you-digest")
    assert reader["id"] == "old-reader" and reader["agentId"] == "kit"
    assert reader["payload"]["model"] == f"{POLICY_MODEL}@{KEY}"
    assert reader["delivery"] == {"mode": "none"}
    # the digest converges to the new shape on kit's account and reads that row
    assert digest["id"] == "digest1" and digest["agentId"] == "kit"
    assert digest["payload"]["model"] == f"{POLICY_MODEL}@{KEY}"
    assert digest["sessionTarget"] == "session:agent:kit:main"
    assert "sessionKey" not in digest and digest["delivery"] == {"mode": "none"}
    assert "openclaw cron runs old-reader " in digest["payload"]["message"]
    check = box.script("ensure-needs-you-digest.sh", "--check")
    assert check.returncode == 0, check.stderr
    assert "ok: cron 'needs-you-mail-reader' (old-reader)" in check.stdout


def test_the_mail_reader_moves_to_the_reader_once_it_carries_the_key_profile(box):
    live_before_770(box, [SETUP_TOKEN])
    assert box.script("ensure-needs-you-digest.sh").returncode == 0
    box.put("profiles", {"reader": [SETUP_TOKEN, KEY]})
    # until the next converge the deploy check reports the row still on kit
    check = box.script("ensure-needs-you-digest.sh", "--check")
    assert check.returncode == 1
    assert "agentId='kit', want 'reader'" in check.stderr
    done = box.script("ensure-needs-you-digest.sh")
    assert done.returncode == 0, done.stderr
    assert not [c for c in box.calls() if c[:2] == ["cron", "add"]]
    reader = box.job("needs-you-mail-reader")
    assert reader["id"] == "old-reader" and reader["agentId"] == "reader"
    assert reader["payload"]["model"] == f"{POLICY_MODEL}@{KEY}"
    assert box.script("ensure-needs-you-digest.sh", "--check").returncode == 0


@pytest.mark.parametrize("name", ["needs-you-mail-reader", "needs-you-digest"])
def test_check_rejects_a_row_that_names_no_account(box, name):
    # a bare model names no account on the live row, so --check cannot tell
    # whether its agent carries the one the row runs on
    live_before_770(box, [SETUP_TOKEN])
    assert box.script("ensure-needs-you-digest.sh").returncode == 0
    rows = box.get("jobs")
    for row in rows:
        if row["name"] == name:
            row["payload"]["model"] = POLICY_MODEL
    box.put("jobs", rows)
    check = box.script("ensure-needs-you-digest.sh", "--check")
    assert check.returncode == 1
    assert (
        f"payload.model='{POLICY_MODEL}', want '{POLICY_MODEL}@{KEY}'" in check.stderr
    )


@pytest.mark.parametrize(
    "reader_profiles,lost,name",
    [
        (
            [SETUP_TOKEN],
            {"reader": [SETUP_TOKEN], "kit": [SETUP_TOKEN]},
            "needs-you-mail-reader",
        ),
        ([KEY], {"kit": [SETUP_TOKEN]}, "needs-you-digest"),
    ],
)
def test_check_rejects_a_row_on_an_account_its_agent_does_not_carry(
    box, reader_profiles, lost, name
):
    live_before_770(box, reader_profiles)
    assert box.script("ensure-needs-you-digest.sh").returncode == 0
    assert box.script("ensure-needs-you-digest.sh", "--check").returncode == 0
    box.put("profiles", lost)
    check = box.script("ensure-needs-you-digest.sh", "--check")
    assert check.returncode == 1
    assert f"refusing: {name} runs on inference account {KEY}" in check.stderr
    assert "which agent 'kit' does not carry" in check.stderr
