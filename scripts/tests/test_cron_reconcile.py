"""scripts/cron/reconcile.py and its deploy check (issues 842, 896, 889, 899).

`docker` is fake_cron_gateway.py: one gateway whose cron store is a JSON file and
whose `cron add`/`edit`/`enable`/`disable`/`rm` store the flags the reconciler
sends. Most tests run a small manifest of their own (CRON_MANIFEST); the last
ones run the repo's manifest itself.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
RECONCILE = REPO / "scripts/cron/reconcile.py"
CHECK = REPO / "scripts/check-cron-declarations.sh"
FAKE = Path(__file__).resolve().parent / "fake_cron_gateway.py"
OWNER = "987654321"
WRITES = {"add", "edit", "enable", "disable", "rm"}

sys.path.insert(0, str(REPO / "scripts/cron"))
import reconcile  # noqa: E402

MODEL = reconcile.cron_model()

MANIFEST = """
rules: {delivery_channels: [telegram], cron_model_agents: [kit]}
jobs:
  - name: nightly
    agent: kit
    enabled: true
    description: Nightly note.
    schedule: {cron: "0 21 * * *", tz: Europe/Dublin}
    session: isolated
    turn:
      message: Say hello.
      model: "{{cron_model}}"
      timeout_seconds: 120
    delivery: {channel: telegram, account: default, to: owner}
    failure_alert: {after: 3, channel: telegram, account: default, to: owner}
  - name: quiet
    agent: kit
    enabled: true
    schedule: {every: 2m}
    session: session:agent:kit:main
    turn:
      message: Look around.
    delivery: none
"""


class Box:
    def __init__(self, tmp_path: Path, manifest: str | None = MANIFEST):
        self.tmp = tmp_path
        bindir = tmp_path / "bin"
        bindir.mkdir()
        docker = bindir / "docker"
        docker.write_text(f'#!/bin/sh\nexec {sys.executable} {FAKE} "$@"\n')
        docker.chmod(0o755)
        self.store = tmp_path / "store.json"
        self.store.write_text(json.dumps({"jobs": []}))
        self.calls = tmp_path / "calls.jsonl"
        self.state = tmp_path / "state"
        self.state.mkdir()
        (tmp_path / "stack.env").write_text(f"LIFEKIT_TELEGRAM_CHAT={OWNER}\n")
        self.env = {
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "FAKE_STORE": str(self.store),
            "FAKE_CALLS": str(self.calls),
            "FAKE_STATE": str(self.state),
            "ENV_FILE": str(tmp_path / "stack.env"),
            "OPENCLAW_CONFIG_DIR": str(self.state),
        }
        self.env.pop("DOCKER", None)
        if manifest is not None:
            path = tmp_path / "manifest.yaml"
            path.write_text(manifest)
            self.env["CRON_MANIFEST"] = str(path)

    def run(self, *args: str, script: Path = RECONCILE, **env: str):
        cmd = (
            ["bash", str(script)]
            if script.suffix == ".sh"
            else [sys.executable, str(script)]
        )
        return subprocess.run(
            [*cmd, *args],
            env={**self.env, **env},
            capture_output=True,
            text=True,
            check=False,
        )

    def jobs(self) -> dict[str, dict]:
        return {j["name"]: j for j in json.loads(self.store.read_text())["jobs"]}

    def edit(self, name: str, **fields) -> None:
        store = json.loads(self.store.read_text())
        for job in store["jobs"]:
            if job["name"] == name:
                job.update(fields)
        self.store.write_text(json.dumps(store))

    def add_raw(self, job: dict) -> None:
        store = json.loads(self.store.read_text())
        store["jobs"].append(job)
        self.store.write_text(json.dumps(store))

    def writes(self) -> list[list[str]]:
        if not self.calls.exists():
            return []
        out = []
        for argv in map(json.loads, self.calls.read_text().splitlines()):
            if argv[:1] == ["exec"] and argv[4:5] and argv[4] in WRITES:
                out.append(argv)
        return out

    def converged(self) -> None:
        r = self.run("apply")
        assert r.returncode == 0, r.stdout + r.stderr
        self.calls.unlink()


def table(r: subprocess.CompletedProcess) -> dict[str, tuple[str, str]]:
    out = {}
    for line in r.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2 and parts[1] in ("ok", "drift", "error", "note"):
            out[parts[0]] = (parts[1], parts[2] if len(parts) > 2 else "")
        elif len(parts) >= 3 and parts[1] == "(rule)":
            state, _, detail = parts[2].partition(" ")
            out[f"{parts[0]} (rule)"] = (state, detail.strip())
    return out


# --- check ----------------------------------------------------------------------


def test_missing_rows_are_drift_and_check_writes_nothing(tmp_path):
    box = Box(tmp_path)
    r = box.run("--check")
    assert r.returncode == 1, r.stdout + r.stderr
    t = table(r)
    assert t["nightly"][0] == "drift" and "not live" in t["nightly"][1]
    assert t["quiet"][0] == "drift"
    assert box.writes() == []
    assert list(box.state.iterdir()) == []


def test_apply_converges_and_the_check_then_agrees(tmp_path):
    box = Box(tmp_path)
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "--- check after apply" in r.stdout
    jobs = box.jobs()
    assert jobs["nightly"]["payload"]["model"] == MODEL
    assert jobs["nightly"]["delivery"] == {
        "mode": "announce",
        "channel": "telegram",
        "accountId": "default",
        "to": OWNER,
        "bestEffort": False,
    }
    assert jobs["nightly"]["failureAlert"]["after"] == 3
    assert jobs["quiet"]["sessionTarget"] == "session:agent:kit:main"
    assert jobs["quiet"]["delivery"]["mode"] == "none"
    box.calls.unlink()
    r = box.run("--check")
    assert r.returncode == 0, r.stdout
    assert "all 2 cron declarations match live" in r.stdout
    assert box.writes() == []


def test_the_owner_chat_id_is_never_printed(tmp_path):
    box = Box(tmp_path)
    for args in (["--check"], ["apply"], ["--check"]):
        r = box.run(*args)
        assert OWNER not in r.stdout + r.stderr
    box.edit(
        "nightly",
        delivery={"mode": "announce", "channel": "telegram", "to": "123456789"},
    )
    r = box.run("--check")
    assert r.returncode == 1
    assert OWNER not in r.stdout + r.stderr and "123456789" not in r.stdout + r.stderr


@pytest.mark.parametrize(
    "fields,needle",
    [
        ({"enabled": False}, "enabled"),
        ({"agentId": "reader"}, "agent"),
        (
            {"schedule": {"kind": "cron", "expr": "0 22 * * *", "tz": "Europe/Dublin"}},
            "schedule",
        ),
        ({"description": "edited by hand"}, "description"),
    ],
)
def test_a_hand_edited_row_is_drift_and_apply_puts_it_back(tmp_path, fields, needle):
    box = Box(tmp_path)
    box.converged()
    box.edit("nightly", **fields)
    r = box.run("--check")
    assert r.returncode == 1
    state, detail = table(r)["nightly"]
    assert state == "drift" and needle in detail, r.stdout
    assert box.writes() == []
    assert box.run("apply").returncode == 0
    assert box.run("--check").returncode == 0


def test_a_changed_message_or_model_is_drift(tmp_path):
    box = Box(tmp_path)
    box.converged()
    job = box.jobs()["nightly"]
    box.edit(
        "nightly",
        payload={**job["payload"], "message": "Say goodbye.", "model": "other/model"},
    )
    state, detail = table(box.run("--check"))["nightly"]
    assert state == "drift" and "message" in detail and "model" in detail


# The Console key is removed from the gateway, so a row declared on the bare cron
# model must read bare: a row still pinned to the key's account would stop before
# inference once that account is gone.
def test_a_bare_row_still_pinned_to_the_console_account_is_drift_and_apply_unpins_it(
    tmp_path,
):
    box = Box(tmp_path)
    box.converged()
    job = box.jobs()["nightly"]
    pinned = MODEL + "@anthropic:api-key"
    box.edit("nightly", payload={**job["payload"], "model": pinned})
    r = box.run("--check")
    state, detail = table(r)["nightly"]
    assert r.returncode == 1
    assert state == "drift" and pinned in detail, r.stdout
    assert box.run("apply").returncode == 0
    assert box.jobs()["nightly"]["payload"]["model"] == MODEL


# --- the delivery channel rule (issue 896) ---------------------------------------


def test_an_enabled_row_announcing_on_last_fails_the_check(tmp_path):
    box = Box(tmp_path, manifest="rules: {delivery_channels: [telegram]}\njobs: []\n")
    box.add_raw(
        {
            "id": "x1",
            "name": "hand-made",
            "enabled": True,
            "payload": {"kind": "agentTurn", "message": "hi"},
            "delivery": {"mode": "announce", "channel": "last"},
        }
    )
    r = box.run("--check")
    assert r.returncode == 1, r.stdout
    state, detail = table(r)["hand-made (rule)"]
    assert state == "drift" and "'last' is not supported" in detail
    r = box.run(script=CHECK)
    assert r.returncode == 1
    assert "reconcile.py apply" in r.stderr


def test_an_announce_with_no_channel_reads_as_last(tmp_path):
    box = Box(tmp_path, manifest="rules: {delivery_channels: [telegram]}\njobs: []\n")
    box.add_raw(
        {"id": "x1", "name": "bare", "enabled": True, "delivery": {"mode": "announce"}}
    )
    state, detail = table(box.run("--check"))["bare (rule)"]
    assert state == "drift" and "'last'" in detail


def test_a_failure_alert_on_last_fails_the_check(tmp_path):
    box = Box(tmp_path, manifest="rules: {delivery_channels: [telegram]}\njobs: []\n")
    box.add_raw(
        {
            "id": "x1",
            "name": "alerting",
            "enabled": True,
            "delivery": {"mode": "none", "channel": "last"},
            "failureAlert": {"after": 1, "mode": "announce"},
        }
    )
    r = box.run("--check")
    assert r.returncode == 1
    assert "failure alert channel 'last'" in table(r)["alerting (rule)"][1]


def test_a_disabled_row_on_last_and_a_none_delivery_on_last_are_not_drift(tmp_path):
    box = Box(tmp_path, manifest="rules: {delivery_channels: [telegram]}\njobs: []\n")
    box.add_raw(
        {
            "id": "x1",
            "name": "off",
            "enabled": False,
            "delivery": {"mode": "announce", "channel": "last"},
        }
    )
    box.add_raw(
        {
            "id": "x2",
            "name": "silent",
            "enabled": True,
            "delivery": {"mode": "none", "channel": "last"},
        }
    )
    r = box.run("--check")
    assert r.returncode == 0, r.stdout
    t = table(r)
    assert t["off (rule)"][0] == "note"
    assert "silent (rule)" not in t


def test_a_kit_row_off_the_cron_model_is_drift_and_apply_sets_it(tmp_path):
    box = Box(tmp_path, manifest="rules: {cron_model_agents: [kit]}\njobs: []\n")
    box.add_raw(
        {
            "id": "x1",
            "name": "kit-row",
            "agentId": "kit",
            "payload": {"kind": "agentTurn", "message": "hi"},
        }
    )
    box.add_raw(
        {
            "id": "x2",
            "name": "other",
            "agentId": "reader",
            "payload": {"kind": "agentTurn", "message": "hi"},
        }
    )
    r = box.run("--check")
    assert r.returncode == 1
    assert "kit-row (rule)" in table(r) and "other (rule)" not in table(r)
    assert box.run("apply").returncode == 0
    assert box.jobs()["kit-row"]["payload"]["model"] == MODEL
    assert "model" not in box.jobs()["other"]["payload"]


def test_a_kit_row_pinned_to_the_console_account_breaks_the_rule_and_apply_unpins_it(
    tmp_path,
):
    box = Box(tmp_path, manifest="rules: {cron_model_agents: [kit]}\njobs: []\n")
    pinned = MODEL + "@anthropic:api-key"
    box.add_raw(
        {
            "id": "x1",
            "name": "kit-row",
            "agentId": "kit",
            "payload": {"kind": "agentTurn", "message": "hi", "model": pinned},
        }
    )
    r = box.run("--check")
    state, detail = table(r)["kit-row (rule)"]
    assert r.returncode == 1
    assert state == "drift" and pinned in detail, r.stdout
    assert box.run("apply").returncode == 0
    assert box.jobs()["kit-row"]["payload"]["model"] == MODEL


@pytest.mark.parametrize(
    "payload",
    [
        {"kind": "agentTurn", "message": "1. Run sh skills/workout-log/day-check.sh."},
        {"kind": "agentTurn", "message": "Day check: workout-claw summary."},
        {"kind": "command", "argv": ["sh", "/x/workout-log/nudge.sh"]},
    ],
)
@pytest.mark.parametrize("enabled", [True, False])
def test_a_row_naming_a_retired_script_is_drift(tmp_path, payload, enabled):
    repo = reconcile.load_manifest(REPO / "scripts/cron/manifest.yaml")
    names = ", ".join(repo["rules"]["retired_names"])
    box = Box(tmp_path, manifest=f"rules: {{retired_names: [{names}]}}\njobs: []\n")
    box.add_raw(
        {"id": "x1", "name": "hand-made", "enabled": enabled, "payload": payload}
        | {"agentId": "reader"}
    )
    r = box.run("--check")
    assert r.returncode == 1, r.stdout + r.stderr
    state, detail = table(r)["hand-made (rule)"]
    assert state == "drift" and "rule retired_names" in detail, r.stdout


def test_a_longer_name_is_not_a_retired_one(tmp_path):
    box = Box(tmp_path, manifest="rules: {retired_names: [nudge.sh]}\njobs: []\n")
    box.add_raw(
        {
            "id": "x1",
            "name": "gym",
            "payload": {"kind": "command", "argv": ["sh", "gym-nudge.sh"]},
        }
    )
    assert box.run("--check").returncode == 0


EVENING_NOTE = (
    "Evening note.\n\nGather:\n"
    "1. Day check: run `sh skills/workout-log/day-check.sh 1 2` (read-only).\n"
    "2. Calendar: read it.\n\n"
    'Note format: "## Day check" (the one line), "## Plan" (blocks).'
)
EVENING_NOTE_FIXED = (
    "Evening note.\n\nGather:\n"
    "2. Calendar: read it.\n\n"
    'Note format: "## Plan" (blocks).'
)


def evening_box(tmp_path: Path, message: str) -> Box:
    """The repo's evening-plan-note declaration alone, over one live row."""
    repo = reconcile.load_manifest(REPO / "scripts/cron/manifest.yaml")
    job = next(j for j in repo["jobs"] if j["name"] == "evening-plan-note")
    box = Box(tmp_path, manifest=json.dumps({"rules": repo["rules"], "jobs": [job]}))
    box.add_raw(
        {
            "id": "x1",
            "name": "evening-plan-note",
            "agentId": "reader",
            "payload": {
                "kind": "agentTurn",
                "message": message,
                "model": reconcile.cron_model(),
            },
        }
    )
    return box


def test_apply_removes_only_the_day_check_from_the_evening_note(tmp_path):
    box = evening_box(tmp_path, EVENING_NOTE)
    r = box.run("--check")
    assert r.returncode == 1, r.stdout + r.stderr
    assert table(r)["evening-plan-note"][0] == "drift"
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    payload = box.jobs()["evening-plan-note"]["payload"]
    assert payload["message"] == EVENING_NOTE_FIXED


@pytest.mark.parametrize(
    "message",
    [
        EVENING_NOTE.replace("1. Day check:", "1) Day check:"),
        EVENING_NOTE + "\n1. Day check: again.",
    ],
)
def test_an_evening_note_without_one_day_check_line_is_left_alone(tmp_path, message):
    box = evening_box(tmp_path, message)
    r = box.run("apply")
    assert r.returncode == 1, r.stdout + r.stderr
    assert box.writes() == []


EVENING_FLEET = (
    "Evening note.\n\nGather:\n"
    "5. Fleet and week: run `sh /home/node/.openclaw/agents/kit/workspace/"
    "skills/secondmate-relay/relay.sh status` (read-only, send no relay note, "
    "never ask_user). Keep only the number of open calls and the week sheet "
    "pointer if present.\n\n"
    'Note format: "## Plan" (blocks).'
)
EVENING_FLEET_WEEK = (
    "Evening note.\n\nGather:\n"
    "5. Week: keep the week sheet pointer if present.\n\n"
    'Note format: "## Plan" (blocks).'
)
EVENING_FLEET_FIXED = "Evening note.\n\nGather:\n\n" 'Note format: "## Plan" (blocks).'


@pytest.mark.parametrize("message", [EVENING_FLEET, EVENING_FLEET_WEEK])
def test_apply_takes_the_fleet_and_week_step_out_of_the_evening_note(tmp_path, message):
    # Two shapes reach the live gateway: main's step 5 calls relay.sh status, and
    # the earlier fix left a line that kept only the week sheet pointer. The
    # pointer came with the retired call, so both shapes lose the whole step.
    box = evening_box(tmp_path, message)
    r = box.run("--check")
    assert r.returncode == 1, r.stdout + r.stderr
    assert table(r)["evening-plan-note"][0] == "drift"
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    payload = box.jobs()["evening-plan-note"]["payload"]
    assert payload["message"] == EVENING_FLEET_FIXED
    (tmp_path / "again").mkdir()
    again = evening_box(tmp_path / "again", EVENING_FLEET_FIXED)
    assert again.run("--check").returncode == 0


# --- the check cannot run ---------------------------------------------------------


@pytest.mark.parametrize("env", [{"FAKE_NO_GATEWAY": "1"}, {"FAKE_LIST_FAILS": "1"}])
def test_no_gateway_or_an_unreadable_list_exits_3(tmp_path, env):
    box = Box(tmp_path)
    r = box.run("--check", **env)
    assert r.returncode == 3, r.stdout + r.stderr
    assert "cannot check the cron rows" in r.stderr
    r = box.run(script=CHECK, **env)
    assert r.returncode == 3
    assert box.writes() == []


def test_no_owner_chat_id_exits_3(tmp_path):
    box = Box(tmp_path)
    (tmp_path / "stack.env").write_text("OTHER=1\n")
    r = box.run("--check")
    assert r.returncode == 3 and "LIFEKIT_TELEGRAM_CHAT" in r.stderr


@pytest.mark.parametrize(
    "manifest,needle",
    [
        ("jobs:\n  - name: a\n    agent: kit\n    bogus: 1\n", "bogus"),
        ("jobs:\n  - {name: a, create: false}\n  - {name: a, create: false}\n", "a"),
        ("jobs:\n  - name: a\n    turn: {message: hi}\n", "agent"),
    ],
)
def test_a_bad_manifest_is_a_usage_error(tmp_path, manifest, needle):
    box = Box(tmp_path, manifest=manifest)
    r = box.run("--check")
    assert r.returncode == 2, r.stdout + r.stderr
    assert r.stderr.startswith("manifest:") and needle in r.stderr
    assert box.writes() == []


def test_a_bad_argument_is_a_usage_error(tmp_path):
    box = Box(tmp_path)
    assert box.run("--converge").returncode == 2
    assert box.run("--bogus", script=CHECK).returncode == 2


def test_list_reads_no_gateway(tmp_path):
    box = Box(tmp_path)
    r = box.run("--list", FAKE_NO_GATEWAY="1")
    assert r.returncode == 0
    assert r.stdout.splitlines() == [
        "nightly\tscripts/cron/manifest.yaml\tkit",
        "quiet\tscripts/cron/manifest.yaml\tkit",
    ]
    assert box.run("--list", script=CHECK).stdout == r.stdout
    assert not box.calls.exists()


# --- the repo's manifest ------------------------------------------------------------


HAND_MADE = {
    "ledger-pulse",
    "goal-weekly-checkin",
    "today-brief",
    "evening-plan-note",
    "ledger-opportunity",
    "sunday-review",
}

# The seven rows the captain chose (2026-12-20) to move off the Console key before
# it was removed: each is declared on the bare cron model, which runs on the
# subscription runtime, not on the `@anthropic:api-key` account.
MOVED_TO_SUBSCRIPTION = [
    "today-brief",
    "needs-you-mail-reader",
    "needs-you-digest",
    "ledger-opportunity",
    "ledger-pulse",
    "sunday-review",
    "evening-plan-note",
]


def test_the_moved_rows_are_declared_on_the_bare_cron_model():
    jobs = {
        j["name"]: j
        for j in reconcile.load_manifest(REPO / "scripts/cron/manifest.yaml")["jobs"]
    }
    for name in MOVED_TO_SUBSCRIPTION:
        assert (jobs[name].get("turn") or {}).get("model") == "{{cron_model}}", name


def test_the_repo_manifest_lists_every_row_with_its_agent(tmp_path):
    box = Box(tmp_path, manifest=None)
    rows = [line.split("\t") for line in box.run("--list").stdout.splitlines()]
    names = [r[0] for r in rows]
    assert len(names) == len(set(names))
    assert HAND_MADE <= set(names)
    agents = {r[0]: r[2] for r in rows}
    # Both rows that read untrusted mail run as the reader agent (issue 528).
    assert agents["needs-you-mail-reader"] == "reader"
    assert agents["doc-door"] == "reader"
    assert agents["ledger-pulse"] == ""


def test_the_repo_manifest_applies_to_an_empty_store(tmp_path):
    box = Box(tmp_path, manifest=None)
    r = box.run("apply")
    jobs = box.jobs()
    created = {
        line.split()[1] for line in r.stdout.splitlines() if line.startswith("added ")
    }
    assert created == set(jobs) and not (HAND_MADE & set(jobs)), r.stdout
    # Only the rows created by hand stay missing after apply.
    after = r.stdout.split("--- check after apply", 1)[1]
    t = table(subprocess.CompletedProcess([], 0, after, ""))
    assert {n for n, (s, _) in t.items() if s != "ok"} == HAND_MADE, after
    assert r.returncode == 1
    assert OWNER not in r.stdout + r.stderr
    # The gate files the manifest names are installed into the state dir, the
    # hand-made rows' too.
    assert (box.state / "gates/doc-door/scan.js").is_file()
    assert (box.state / "gates/ledger-pulse/gate.js").is_file()


def test_both_needs_you_rows_are_created_on_an_empty_store(tmp_path):
    box = Box(tmp_path, manifest=None)
    r = box.run("apply")
    jobs = box.jobs()
    reader, digest = jobs["needs-you-mail-reader"], jobs["needs-you-digest"]
    owner_route = {"channel": "telegram", "accountId": "default", "to": OWNER}
    assert reader["delivery"] == {"mode": "none"}
    assert "failureAlert" not in reader  # none declared
    assert digest["delivery"] == {
        "mode": "announce",
        **owner_route,
        "bestEffort": False,
    }
    assert digest["failureAlert"] == {"after": 1, "mode": "announce", **owner_route}
    assert set(reader["payload"]["toolsAllow"]) == {
        "google-workspace__search_gmail_messages",
        "google-workspace__get_gmail_messages_content_batch",
    }
    assert set(digest["payload"]["toolsAllow"]) == {"read", "exec", "process"}
    # the digest reads the reader row this run created
    assert (
        f"openclaw cron runs {reader['id']} --limit 1" in digest["payload"]["message"]
    )
    t = table(subprocess.CompletedProcess([], 0, r.stdout.split("after apply")[1], ""))
    assert t["needs-you-mail-reader"][0] == t["needs-you-digest"][0] == "ok"


def test_a_live_gate_that_is_not_the_repo_file_is_drift_and_apply_puts_it_back(
    tmp_path,
):
    # The doc-door row as the repo declares it: scan.js on a row that allows exec.
    declared = yaml.safe_load(reconcile.MANIFEST.read_text())
    (row,) = [j for j in declared["jobs"] if j["name"] == "doc-door"]
    box = Box(tmp_path, manifest=yaml.safe_dump({**declared, "jobs": [row]}))
    box.converged()
    gate = (REPO / "scripts/doc-door-gate/scan.js").read_text()
    assert box.jobs()["doc-door"]["trigger"] == {"script": gate}
    box.edit("doc-door", trigger={"script": "// an older scan.js"})
    state, detail = table(box.run("--check"))["doc-door"]
    assert state == "drift" and "scripts/doc-door-gate/scan.js" in detail, detail
    box.run("apply")
    assert box.jobs()["doc-door"]["trigger"] == {"script": gate}


# --- the tools a trigger calls ----------------------------------------------------
#
# OpenClaw gives a trigger script only the tools its row's toolsAllow grants, and
# its save check lets built-in tools such as exec through, so a gate the row does
# not grant saves and fails on every tick (docs/runbook.md, "What gating the mail
# reader takes"). The reconciler refuses such a row.


def test_the_mail_gate_on_the_gmail_only_reader_row_is_a_bad_manifest(tmp_path):
    # The pairing the runbook rules out: mail.js runs door.py through exec, and
    # the reader row allows only its two Gmail reads.
    declared = yaml.safe_load(reconcile.MANIFEST.read_text())
    (row,) = [j for j in declared["jobs"] if j["name"] == "needs-you-mail-reader"]
    path, source = "gates/needs-you-mail/mail.js", "scripts/doc-door-gate/mail.js"
    row["trigger"] = {
        "script": f"/home/node/.openclaw/{path}",
        "source": source,
        "install": [{"source": source, "path": path}],
    }
    box = Box(tmp_path, manifest=yaml.safe_dump({**declared, "jobs": [row]}))
    for mode in ("--check", "apply"):
        r = box.run(mode)
        assert r.returncode == 2, r.stdout + r.stderr
        assert (
            "needs-you-mail-reader: trigger scripts/doc-door-gate/mail.js calls exec,"
            " which turn.tools" in r.stderr
        ), r.stderr
    assert box.writes() == []
    assert list(box.state.iterdir()) == []


@pytest.mark.parametrize(
    "allow,include,refused",
    [
        (["read"], None, True),
        (["read"], ["exec"], False),
        (["*"], None, False),
        (None, None, False),
    ],
)
def test_a_hand_made_row_whose_live_tools_do_not_grant_its_gate_is_refused(
    tmp_path, allow, include, refused
):
    # ledger-pulse declares gate.js, which calls exec, and leaves its tools to
    # the live row. A live list without exec, and no tools_include adding it,
    # is drift that apply leaves alone; no list, or "*", grants exec.
    declared = yaml.safe_load(reconcile.MANIFEST.read_text())
    (row,) = [j for j in declared["jobs"] if j["name"] == "ledger-pulse"]
    if include:
        row["turn"]["tools_include"] = include
    box = Box(tmp_path, manifest=yaml.safe_dump({**declared, "jobs": [row]}))
    payload = {"kind": "agentTurn", "message": "Pulse.", "model": MODEL}
    if allow is not None:
        payload["toolsAllow"] = allow
    box.add_raw({"id": "lp1", "name": "ledger-pulse", "payload": payload})
    why = (
        "trigger scripts/finance-pulse-gate/gate.js calls exec, which toolsAllow"
        " ['read'] does not grant"
    )
    r = box.run("apply")
    if refused:
        assert r.returncode == 1, r.stdout + r.stderr
        assert f"skip ledger-pulse: {why}" in r.stdout, r.stdout
        assert [w for w in box.writes() if "lp1" in w] == []
        state, detail = table(box.run("--check"))["ledger-pulse"]
        assert state == "drift" and why in detail, detail
    else:
        assert r.returncode == 0, r.stdout + r.stderr
        gate = (REPO / "scripts/finance-pulse-gate/gate.js").read_text()
        assert box.jobs()["ledger-pulse"]["trigger"] == {"script": gate}


# Two trigger scripts from OpenClaw 2026.12.14's docs
# (docs/automation/cron-jobs/schedules.md, "Event triggers (condition watchers)").
DOCS_CI_GATE = """
const repo = "owner/repo";
const pr = 123;
async function readJson(command) {
  const response = await exec({ command });
  if (response.status !== "completed" || response.exitCode !== 0) {
    // A failed evaluation records only this message, so say what failed in it.
    const output = String(response.message || response.aggregated || "").slice(-200);
    throw new Error("CI observation failed (exit " + response.exitCode + "): " + output);
  }
  return JSON.parse(response.aggregated);
}
const { headRefOid: head } = await readJson(
  "gh pr view " + pr + " --repo " + repo + " --json headRefOid",
);
const pages = await readJson(
  "gh api repos/" + repo + "/commits/" + head + "/check-runs --paginate --slurp",
);
const checks = pages
  .flatMap((page) => page.check_runs)
  .map((check) => ({
    id: check.id,
    name: check.name,
    appId: check.app.id,
    head: check.head_sha,
    status: check.status,
    conclusion: check.conclusion,
  }))
  .sort((a, b) => a.id - b.id);
const commitStatus = await readJson("gh api repos/" + repo + "/commits/" + head + "/status");
const contexts = commitStatus.statuses
  .map((status) => ({
    id: status.id,
    context: status.context,
    state: status.state,
  }))
  .sort((a, b) => a.context.localeCompare(b.context));
const observed = { head, checks, contexts };
const changed = JSON.stringify(observed) !== JSON.stringify(trigger.state);
return {
  fire: changed,
  ...(changed
    ? { message: "PR " + pr + " CI observation changed: " + JSON.stringify(observed) }
    : {}),
  state: observed,
};
"""
DOCS_MCP_GATE = """
const { structuredContent } = await MCP.wisprFlow.searchMeetings({
  since: trigger.state?.cursor,
});
const meetings = structuredContent?.meetings ?? [];
if (meetings.length === 0) return { fire: false };
return {
  fire: true,
  message: `${meetings.length} new meetings`,
  state: { cursor: meetings.at(-1).id },
};
"""


@pytest.mark.parametrize(
    "script,allow,gaps",
    [
        # readJson is the script's own function; its exec is the one tool call.
        (DOCS_CI_GATE, ["exec"], []),
        (DOCS_CI_GATE, ["EXEC"], []),
        (DOCS_CI_GATE, ["read"], ["exec"]),
        (DOCS_CI_GATE, [], ["exec"]),
        # MCP reaches only a server toolsAllow names by prefix, and a "*" or a
        # missing list opens none.
        (DOCS_MCP_GATE, ["wispr-flow__search_meetings"], []),
        (DOCS_MCP_GATE, ["wispr-flow__*"], []),
        (
            DOCS_MCP_GATE,
            ["wispr-flow__list_meetings"],
            ["MCP.wisprFlow.searchMeetings"],
        ),
        (DOCS_MCP_GATE, ["*"], ["MCP.wisprFlow.searchMeetings"]),
        (DOCS_MCP_GATE, None, ["MCP.wisprFlow.searchMeetings"]),
        (
            DOCS_MCP_GATE.replace("MCP.wisprFlow", 'MCP["wispr-flow"]'),
            ["wispr-flow__*"],
            ["MCP other than as MCP.<server>"],
        ),
    ],
)
def test_the_calls_a_trigger_makes_are_read_against_tools_allow(script, allow, gaps):
    assert reconcile.trigger_tool_gaps(script, allow) == gaps


def test_the_digest_announces_to_the_owner_on_telegram(tmp_path):
    # Issue 896: the digest's announce resolved the unsupported route "last";
    # it declares an explicit telegram route to the owner chat, so a run can
    # read "delivered", and a row on "last" is drift the deploy check fails on.
    box = Box(tmp_path, manifest=None)
    box.run("apply")
    digest = box.jobs()["needs-you-digest"]
    assert digest["sessionTarget"] == "session:agent:kit:main"
    assert digest["delivery"] == {
        "mode": "announce",
        "channel": "telegram",
        "accountId": "default",
        "to": OWNER,
        "bestEffort": False,
    }
    box.edit("needs-you-digest", delivery={"mode": "announce", "channel": "last"})
    r = box.run(script=CHECK)
    assert r.returncode == 1
    rows = [line for line in r.stdout.splitlines() if "needs-you-digest" in line]
    assert any("'last' is not supported" in line for line in rows), r.stdout
    assert any("want announce via telegram:default" in line for line in rows)
    box.run("apply")
    assert box.jobs()["needs-you-digest"]["delivery"] == digest["delivery"]
    assert table(box.run("--check"))["needs-you-digest"][0] == "ok"


def test_no_command_row_runs_on_a_20_s_cap(tmp_path):
    # Issue 899: workout-nudge, a command row on a 20 s timeout (retired by
    # issue 840, still live until the operator step), delivered at 13 s on a
    # gateway at load average 17.6 on 10 cores, then timed out and alerted;
    # the retry finished in 4.6 s. Every declared command row keeps at least
    # 60 s, three times that cap, and the deploy check holds it.
    box = Box(tmp_path, manifest=None)
    box.run("apply")
    commands = {
        name: job["payload"]
        for name, job in box.jobs().items()
        if job["payload"].get("kind") == "command"
    }
    assert set(commands) == {"leetcode-daily"}
    assert {n: p["timeoutSeconds"] for n, p in commands.items()} == {
        "leetcode-daily": 60
    }
    assert table(box.run(script=CHECK))["leetcode-daily"][0] == "ok"
    box.edit(
        "leetcode-daily", payload={**commands["leetcode-daily"], "timeoutSeconds": 20}
    )
    state, detail = table(box.run(script=CHECK))["leetcode-daily"]
    assert state == "drift" and "timeoutSeconds differs" in detail


# --- today-brief: a prompt from before the status verb was retired ------------


# The gym step as the live prompt held it: the script read a retired log folder.
GYM_JS_STEP = (
    "2. Gym: if today is Mon/Wed/Fri run `node /home/node/.openclaw/agents/kit/"
    "workspace/scripts/gym.js plan` and keep its first line.\n"
)


def _today_brief_patch():
    rows = reconcile.load_manifest()["jobs"]
    return next(j for j in rows if j["name"] == "today-brief")["turn"]["message_patch"]


def test_today_brief_converges_the_main_shaped_prompt_to_the_google_rule(tmp_path):
    # The prompt as it stood on main: the Fleet step (line 6) carried the Google
    # rule, the outcome and problems lines, and the fleet sentence took the
    # place of the NO_REPLY sentence at the end. The fix must take the fleet
    # texts out, keep the Google rule and the lines before and after, and leave
    # the reply rule back in place.
    t = reconcile.repo_text
    base = "scripts/cron/messages/today-brief/"
    old = (
        "Today brief (Kit).\n\n"
        + GYM_JS_STEP
        + "5. PRs: `gh search prs --owner lifekit-hq`.\n"
        "6. Fleet: run `sh /home/node/.openclaw/agents/kit/workspace/skills/"
        "secondmate-relay/relay.sh status` (read-only). "
        + t(base + "google-rule.md")
        + t(base + "retired-outcome.md")
        + t(base + "retired-problems.md")
        + "\n7. Plan: write the day.\n\n"
        "Message (Telegram, max 12 lines before the fleet section, no preamble, "
        "no closing line, bullets only):\nLine 1: today.\n\n"
        + t("scripts/cron/messages/today-brief/retired-fleet.md")
    )
    new, why = reconcile.patch_message(
        old, _today_brief_patch(), {"model": "m", "live": {}}
    )
    assert why == "" and new is not None, why
    assert t(base + "google-rule.md") in new
    assert "7. Plan: write the day." in new and "Line 1: today." in new
    assert (
        "If calendar, mail, deadlines-within-7-days and non-bot PRs are all empty, reply exactly NO_REPLY."
        in new
    )
    assert (
        "Message (Telegram, max 12 lines, no preamble, no closing line, bullets only):"
        in new
    )
    for gone in ("relay.sh status", "Fleet", "fleet", "Decision outcome", "Problems:"):
        assert gone not in new, gone
    again, why = reconcile.patch_message(
        new, _today_brief_patch(), {"model": "m", "live": {}}
    )
    assert again == new and why == ""


def test_apply_numbers_the_google_rule_on_a_row_the_first_fix_left_unnumbered(tmp_path):
    # The live row as the earlier fix left it: the Google rule sits unnumbered
    # between step 5 and step 7, so the brief has no step 6. The fix numbers it.
    t = reconcile.repo_text
    rule = t("scripts/cron/messages/today-brief/google-rule.md")
    old = (
        "Today brief (Kit).\n\n"
        + GYM_JS_STEP
        + "5. PRs: `gh search prs --owner lifekit-hq`.\n"
        + rule.replace("6. Never call", "Never call", 1)
        + "7. Plan: write the day.\n\n"
        "Message (Telegram, max 12 lines before the fleet section, no preamble, "
        "no closing line, bullets only):\nLine 1: today.\n"
        "If calendar, mail, deadlines-within-7-days and non-bot PRs are all empty, "
        "reply exactly NO_REPLY.\n"
    )
    new, why = reconcile.patch_message(
        old, _today_brief_patch(), {"model": "m", "live": {}}
    )
    assert why == "" and new is not None, why
    assert (
        new.index("5. PRs")
        < new.index("6. Never call")
        < new.index("7. Plan: write the day.")
    )
    again, why = reconcile.patch_message(
        new, _today_brief_patch(), {"model": "m", "live": {}}
    )
    assert again == new and why == ""


# --- the gym and food steps (the owner, 2026-12-21: weekly health tracking) ----


@pytest.mark.parametrize(
    ("row", "before", "gone", "step"),
    [
        (
            "today-brief",
            GYM_JS_STEP
            + "{{file:scripts/cron/messages/today-brief/google-rule.md}}\n"
            + "If calendar, mail, deadlines-within-7-days and non-bot PRs are all "
            "empty, reply exactly NO_REPLY.\n",
            "gym.js",
            "today-brief/gym-step.md",
        ),
        (
            "sunday-review",
            "Sunday week review (Kit).\n\n"
            "1. Food last 7 days: run `wger.py meals`; targets: grep the health page.\n"
            "2. Meal prep for the coming week.\n",
            "1. Food last 7 days",
            "sunday-review/gym-food-step.md",
        ),
    ],
)
def test_the_step_is_replaced_in_the_owners_prompt(row, before, gone, step):
    spec = next(j for j in reconcile.load_manifest()["jobs"] if j["name"] == row)
    patch = spec["turn"]["message_patch"]
    ctx = {"model": "m", "live": {}}
    new, why = reconcile.patch_message(reconcile.text(before, ctx), patch, ctx)
    assert new is not None, why
    assert reconcile.repo_text(f"scripts/cron/messages/{step}") + "\n" in new
    assert gone not in new
    again, _ = reconcile.patch_message(new, patch, ctx)
    assert again == new


# --- a block and a patch on one row (the watch list, docs/runbook.md) ---------


def test_apply_writes_the_watch_block_and_the_gym_step_into_one_today_brief_prompt(
    tmp_path,
):
    # The today brief declares the watch list block and the gym step patch. The
    # live prompt below has neither (gym.js is the retired step), so apply must
    # write one message carrying both and the next check must agree.
    declared = yaml.safe_load(reconcile.MANIFEST.read_text())
    (row,) = [j for j in declared["jobs"] if j["name"] == "today-brief"]
    box = Box(tmp_path, manifest=yaml.safe_dump({**declared, "jobs": [row]}))
    prompt = (
        "Today brief (Kit).\n\n"
        + GYM_JS_STEP
        + reconcile.repo_text("scripts/cron/messages/today-brief/google-rule.md")
        + "\nIf calendar, mail, deadlines-within-7-days and non-bot PRs are all empty,"
        " reply exactly NO_REPLY.\n"
    )
    box.add_raw(
        {
            "id": "tb1",
            "name": "today-brief",
            "agentId": "kit",
            "enabled": True,
            "payload": {
                "kind": "agentTurn",
                "message": prompt,
                "model": MODEL,
                "toolsAllow": ["read", "exec"],
                "lightContext": True,
            },
        }
    )
    state, detail = table(box.run("--check"))["today-brief"]
    assert state == "drift" and "lacks the declared block" in detail, detail
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    msg = box.jobs()["today-brief"]["payload"]["message"]
    gym = reconcile.repo_text("scripts/cron/messages/today-brief/gym-step.md")
    block = reconcile.repo_text("scripts/cron/messages/today-brief/watch-block.md")
    assert gym in msg and "gym.js" not in msg
    assert msg.endswith("NO_REPLY.\n\n" + block)
    assert table(box.run("--check"))["today-brief"] == ("ok", "agrees (tb1)")
