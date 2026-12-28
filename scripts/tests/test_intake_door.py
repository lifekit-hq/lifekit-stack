"""The intake-door gateway plugin and its ensure script (docs/runbook.md,
"Intake door"): every agent files through `file_intake`, the item becomes one
note in the Infinitary Inbox, a hand-off that fails lands in the spool and the
retry files it.

Intent: the owner's ask to replace the terminal firstmate with Infinitary; the
door files to the Infinitary Inbox and keeps never refusing. The owner's ruling
on a repeat: one new Inbox item per item per UTC day.

The plugin runs under node. Its `ssh` is a stand-in for sshd's forced command:
it sets SSH_ORIGINAL_COMMAND and execs the repo's rendered kit-relay as the
`openclaw` sender, against test_kit_relay's stand-in infinitary-axi.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from test_kit_relay import Relay, write_exec

REPO = Path(__file__).resolve().parents[2]
PLUGIN = REPO / "compose/openclaw-gateway/plugins/intake-door"
ENSURE = REPO / "scripts/ensure-intake-door.sh"
PATCH = json.loads((REPO / "compose/openclaw-gateway/platform.patch.json").read_text())
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")

CONF = "/run/lifekit/oc-relay/ssh_config"
FORCED_SSH = f"""#!{sys.executable}
import os, sys, time
args = sys.argv[1:]
assert args[:6] == ["-F", "{CONF}", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6"], args
assert args[6] == "relay", args
mode = os.environ.get("SSH_TEST_MODE")
if mode == "unreachable":
    print("ssh: connect to host host.docker.internal port 22: Connection refused", file=sys.stderr)
    sys.exit(255)
if mode == "hangs":
    time.sleep(30)
os.environ["SSH_ORIGINAL_COMMAND"] = " ".join(args[7:])
os.execv(os.environ["KIT_RELAY_SCRIPT"], [os.environ["KIT_RELAY_SCRIPT"], "openclaw"])
"""


@pytest.fixture
def relay(tmp_path):
    r = Relay(tmp_path)
    r.env["INTAKE_DOOR_SSH"] = str(write_exec(tmp_path / "forced-ssh", FORCED_SSH))
    return r


# Runs one step against door.js / the plugin; stdin = {op, ...}, stdout = JSON.
RUNNER = r"""
import { readFileSync } from "node:fs";
const req = JSON.parse(readFileSync(0, "utf8"));
if (req.now) Date.now = () => Date.parse(req.now);
const door = await import(process.env.DOOR);
let out;
if (req.op === "file") out = await door.file(req.params, req.agent);
else if (req.op === "retry") out = await door.retry();
else if (req.op === "count") out = door.count();
else if (req.op === "plugin") {
  const plugin = (await import(process.env.INDEX)).default;
  const tools = [], services = [];
  plugin.register({
    registrationMode: "full",
    registerTool: (t, opts) => tools.push({ t, opts }),
    registerService: (s) => services.push(s),
    logger: { info() {}, warn() {} },
  });
  const tool = tools[0].t({ agentId: req.agent });
  const res = await tool.execute("call-1", req.params);
  const scheduled = [];
  services[0].start({ scheduler: { schedule: (j) => scheduled.push({ id: j.id, everyMs: j.everyMs }) } });
  out = {
    name: tool.name, opts: tools[0].opts, required: tool.parameters.required,
    props: Object.keys(tool.parameters.properties), result: res,
    service: services[0].id, scheduled,
  };
} else if (req.op === "replay") {
  // A run's exec results, as the gateway's MCP handler hands them to
  // after_tool_call: a thrown denial is `error` (its message) with `result`
  // the Error; a command that ran is `result` with its output as text.
  // `config` is the gateway's live config, which the plugin reads per message.
  const plugin = (await import(process.env.INDEX)).default;
  const hooks = {};
  plugin.register({
    registrationMode: "full",
    registerTool() {},
    registerService() {},
    on: (name, fn) => { hooks[name] = fn; },
    logger: { info() {}, warn() {} },
    runtime: { config: { current: () => req.config } },
  });
  const ctx = { agentId: req.agent, sessionKey: req.session, toolName: "exec" };
  for (const c of req.calls) {
    Date.now = () => Date.parse(c.at);
    const event = { toolName: "exec", params: { command: c.command } };
    if (c.error) Object.assign(event, { error: c.error, result: new Error(c.error) });
    else event.result = { content: [{ type: "text", text: c.output }] };
    hooks.after_tool_call(event, ctx);
  }
  out = { sent: [] };
  for (const m of req.messages || []) {
    const ctx = { channelId: m.channel || "telegram", accountId: m.account, sessionKey: m.session };
    const res = hooks.message_sending({ content: m.content, to: "123456789" }, ctx);
    out.sent.push(res === undefined ? null : res);
  }
  if (req.wait_ms) await new Promise((r) => setTimeout(r, req.wait_ms));
}
process.stdout.write(JSON.stringify(out));
"""


def step(relay, op, ssh_mode="", timeout_ms=20_000, quiet_ms=20_000, **req):
    tmp_path = Path(relay.env["HOME"])
    env = {
        **os.environ,
        **relay.env,
        "DOOR": (PLUGIN / "door.js").as_uri(),
        "INDEX": (PLUGIN / "index.js").as_uri(),
        "INTAKE_DOOR_SPOOL": str(tmp_path / "spool"),
        "INTAKE_DOOR_TIMEOUT_MS": str(timeout_ms),
        "INTAKE_DOOR_DENIAL_QUIET_MS": str(quiet_ms),
        "SSH_TEST_MODE": ssh_mode,
    }
    r = subprocess.run(
        [NODE, "--input-type=module", "-e", RUNNER],
        input=json.dumps({"op": op, **req}),
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def item(
    project, fp="deploy-red", title="Deploy went red on the gateway phase", **envelope
):
    return {
        "project": project,
        "title": title,
        "body": "error text and time",
        "fingerprint": fp,
        "envelope": {"class": "ops", "acceptance": "deploy green", **envelope},
    }


def spool_dir(relay):
    return Path(relay.env["HOME"]) / "spool"


def spooled(relay):
    d = spool_dir(relay)
    return sorted(p.name for p in d.glob("*.json")) if d.is_dir() else []


@needs_node
def test_a_filing_is_one_inbox_event_and_the_receipt_is_its_id(relay):
    params = {
        "project": "finance-sentry",
        "title": "EDGAR full-text search answers 403 for the filings pull",
        "body": "403 Forbidden from efts.sec.gov at 07:00 UTC",
        "fingerprint": "edgar-403",
        "blocked_on": "SEC EDGAR",
        "envelope": {
            "class": "dev",
            "owner": "finance-sentry",
            "acceptance": "the filings pull reads EDGAR",
            "thread": "ledger/telegram/2026-12-17",
        },
    }
    got = step(relay, "file", now="2026-12-17T07:00:00Z", params=params, agent="ledger")
    (event,) = relay.events()
    assert got == {"id": event["id"], "url": "", "state": "submitted", "spooled": False}
    assert event["source"] == "openclaw"
    # sha256("finance-sentry|edgar-403"), first 16 hex digits.
    assert event["request_id"] == "oc-intake-09b6a66f30e0d96e-2026-12-17"
    assert event["text"] == "\n".join(
        [
            "Filed through the lifekit intake door.",
            "",
            "project: finance-sentry",
            "title: EDGAR full-text search answers 403 for the filings pull",
            "blocked_on: SEC EDGAR",
            "envelope:",
            "  origin: ledger",
            "  owner: finance-sentry",
            "  class: dev",
            "  acceptance: the filings pull reads EDGAR",
            "  thread: ledger/telegram/2026-12-17",
            "  fingerprint: edgar-403",
            "body:",
            "403 Forbidden from efts.sec.gov at 07:00 UTC",
        ]
    )
    assert spooled(relay) == []


@needs_node
def test_a_repeat_the_same_utc_day_answers_with_that_days_event(relay):
    params = item("lifekit-stack")
    first = step(relay, "file", now="2026-12-14T09:00:00Z", params=params, agent="kit")
    relay.handle(first["id"])
    again = step(
        relay, "file", now="2026-12-14T23:59:00Z", params=params, agent="finance"
    )
    assert again["id"] == first["id"] and again["state"] == "working"
    assert len(relay.events()) == 1


@needs_node
def test_a_problem_that_returns_on_a_later_day_is_a_new_event(relay):
    params = item("lifekit-stack")
    first = step(relay, "file", now="2026-12-14T09:00:00Z", params=params, agent="kit")
    relay.handle(first["id"])
    back = step(relay, "file", now="2026-12-18T00:01:00Z", params=params, agent="kit")
    assert back["state"] == "submitted" and back["id"] != first["id"]
    assert len(relay.events()) == 2


@needs_node
def test_a_spooled_occurrence_is_filed_under_the_day_it_was_filed_on(relay):
    params = item("lifekit-stack")
    relay.set_mode("off")
    step(relay, "file", now="2026-12-14T23:50:00Z", params=params, agent="kit")
    later = step(relay, "file", now="2026-12-15T00:10:00Z", params=params, agent="kit")
    # Another day's occurrence waiting is not a repeat of this one.
    assert later["state"] == "submitted"
    relay.set_mode("on")
    assert step(relay, "retry", now="2026-12-17T08:00:00Z")["filed"] == 2
    assert [e["request_id"][-10:] for e in relay.events()] == [
        "2026-12-14",
        "2026-12-15",
    ]


@needs_node
def test_another_project_is_another_event(relay):
    first = step(relay, "file", params=item("lifekit-stack"), agent="kit")
    other = step(relay, "file", params=item("career"), agent="career")
    assert other["state"] == "submitted" and other["id"] != first["id"]
    assert len(relay.events()) == 2


@needs_node
def test_a_missing_envelope_is_filled_not_refused(relay):
    got = step(relay, "file", params={"project": "vault", "title": "x"}, agent="career")
    assert got["state"] == "submitted"
    text = relay.events()[0]["text"]
    assert "  origin: career\n  owner: vault\n  class: unclear\n" in text
    assert "  acceptance: unclear: the filer gave no done-when" in text
    assert "blocked_on" not in text


@needs_node
def test_a_body_over_the_relay_limit_is_cut_and_filed(relay):
    # Two bytes a character, so the cut has to land on a character boundary.
    params = {**item("lifekit-stack"), "body": "ї" * 40_000}
    got = step(relay, "file", params=params, agent="kit")
    assert got["spooled"] is False
    text = relay.events()[0]["text"]
    assert text.endswith("ї\n[cut: the rest is over the relay's note size]")
    assert len(text.encode()) <= 32_000


@needs_node
def test_a_nul_in_the_evidence_does_not_hold_the_item_back(relay):
    params = {**item("lifekit-stack"), "body": "before\x00after"}
    assert step(relay, "file", params=params, agent="kit")["spooled"] is False
    assert relay.events()[0]["text"].endswith("body:\nbeforeafter")


@needs_node
@pytest.mark.parametrize(
    ("axi_mode", "why"),
    [
        ("closed", "Infinitary is not open"),
        ("off", "infinitary-axi is off in Settings"),
    ],
)
def test_a_closed_app_or_an_inbox_switched_off_spools_with_the_relay_reason(
    relay, axi_mode, why
):
    relay.set_mode(axi_mode)
    got = step(relay, "file", params=item("finance-sentry"), agent="finance")
    assert got["spooled"] is True and got["id"].startswith("spool:")
    assert got["state"] == "submitted" and why in got["reason"]
    assert "never hand it to the owner" in got["next"]
    assert len(spooled(relay)) == 1
    assert relay.events() == []


@needs_node
def test_the_retry_files_what_waited_and_empties_the_spool(relay):
    relay.set_mode("off")
    params = item("finance-sentry")
    got = step(
        relay, "file", now="2026-12-17T09:00:00Z", params=params, agent="finance"
    )
    again = step(relay, "file", now="2026-12-17T09:05:00Z", params=params, agent="kit")
    assert again["id"] == got["id"] and again["state"] == "working"
    assert step(relay, "count")["pending"] == 2

    # Still off: the retry keeps both, counting the attempt.
    out = step(relay, "retry")
    assert out["filed"] == 0 and out["failed"] == 2
    held = [json.loads((spool_dir(relay) / n).read_text()) for n in spooled(relay)]
    assert [h["attempts"] for h in held] == [1, 1]

    relay.set_mode("on")
    out = step(relay, "retry")
    assert out["filed"] == 2 and out["failed"] == 0
    assert spooled(relay) == []
    # One event: the oldest occurrence filed it, the repeat answered with it.
    (event,) = relay.events()
    assert "  origin: finance\n" in event["text"]
    assert [(r["id"], r["state"]) for r in out["receipts"]] == [
        (event["id"], "submitted"),
        (event["id"], "working"),
    ]
    assert step(relay, "retry")["filed"] == 0
    assert step(relay, "count") == {
        "schema": "intake-spool-count.v1",
        "pending": 0,
        "oldest_epoch": None,
    }


@needs_node
def test_a_report_spooled_by_the_devclaw_door_is_filed_to_the_inbox(relay):
    # An occurrence exactly as the door wrote it while it still filed to devclaw.
    spool_dir(relay).mkdir()
    key = hashlib.sha256(b"fleet|ledger-pulse-timeout").hexdigest()[:16]
    name = f"01797400000000-{key}-9c2e4d10.json"
    (spool_dir(relay) / name).write_text(
        json.dumps(
            {
                "schema": "intake-spool.v1",
                "key": key,
                "spooled_at": 1797400000000,
                "attempts": 41,
                "last_reason": "devclaw unreachable: ENOTFOUND",
                "item": {
                    "project": "fleet",
                    "title": "ledger-pulse times out repeatedly",
                    "body": "cron run exceeded its timeout",
                    "fingerprint": "ledger-pulse-timeout",
                    "blocked_on": "",
                    "envelope": {
                        "origin": "ledger",
                        "owner": "",
                        "class": "ops",
                        "acceptance": "ledger-pulse finishes inside its timeout",
                        "thread": "",
                    },
                },
            }
        )
    )
    assert step(relay, "retry")["filed"] == 1
    assert spooled(relay) == []
    (event,) = relay.events()
    assert "title: ledger-pulse times out repeatedly\n" in event["text"]
    # spooled_at 1797400000000 is 2026-12-16 05:46 UTC.
    assert event["request_id"].endswith("-2026-12-16")


@needs_node
def test_an_unreachable_host_is_spooled_and_kept_through_failed_retries(relay):
    got = step(
        relay, "file", ssh_mode="unreachable", params=item("devclaw"), agent="kit"
    )
    assert got["spooled"] is True and "Connection refused" in got["reason"]
    for _ in range(3):
        assert step(relay, "retry", ssh_mode="unreachable")["failed"] == 1
    (held,) = spool_dir(relay).glob("*.json")
    assert json.loads(held.read_text())["attempts"] == 3


@needs_node
def test_a_relay_that_does_not_answer_is_spooled_at_the_timeout(relay):
    got = step(
        relay,
        "file",
        ssh_mode="hangs",
        timeout_ms=500,
        params=item("vault"),
        agent="kit",
    )
    assert got["spooled"] is True and got["reason"] == "relay timed out after 500 ms"


@needs_node
def test_an_answer_with_no_event_id_is_not_a_receipt(relay):
    relay.set_mode("garbage")
    got = step(relay, "file", params=item("vault"), agent="kit")
    assert got["spooled"] is True and "unreadable answer" in got["reason"]


@needs_node
def test_the_plugin_registers_the_tool_and_the_retry_service(relay):
    got = step(relay, "plugin", params=item("vault"), agent="career")
    assert got["name"] == "file_intake" and got["opts"] == {"name": "file_intake"}
    assert got["required"] == ["project", "title"]
    assert got["props"] == [
        "project",
        "title",
        "body",
        "fingerprint",
        "blocked_on",
        "envelope",
    ]
    receipt = json.loads(got["result"]["content"][0]["text"])
    assert receipt["id"] == relay.events()[0]["id"]
    assert got["result"]["details"]["receipt"] == receipt
    assert got["service"] == "intake-spool-retry"
    assert got["scheduled"] == [{"id": "retry", "everyMs": 600000}]


@needs_node
def test_the_spool_cli_prints_the_count(relay):
    relay.set_mode("off")
    step(relay, "file", params=item("lifekit-common"), agent="kit")
    env = {**os.environ, "INTAKE_DOOR_SPOOL": str(spool_dir(relay))}
    r = subprocess.run(
        [NODE, str(PLUGIN / "spool.mjs"), "count"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    doc = json.loads(r.stdout)
    assert doc["schema"] == "intake-spool-count.v1" and doc["pending"] == 1
    assert set(doc) == {"schema", "pending", "oldest_epoch"}


# --- exec denials in scheduled runs ----------------------------------------------
# Intent: the fault of Kit's sunday-review of 27 Dec. It was denied six exec
# calls, its message to the owner passed on OpenClaw's fix list (add python3,
# node and cat to the exec allowlist, or set tools.exec.mode="full"), and the run
# filed nothing. In a scheduled run the gateway files the denials through this
# door itself, and the run's message keeps only the routine's own lines.

SUNDAY = json.loads(
    (REPO / "scripts/tests/fixtures/kit-sunday-review-2026-12-27.json").read_text()
)
SUNDAY_MESSAGE = "\n".join(SUNDAY["delivered"])
# The owner's own chat with Kit, never a scheduled run.
CHAT = "agent:kit:telegram:direct:123456789"


def replay(relay, messages=(), **kw):
    return step(
        relay,
        "replay",
        agent=SUNDAY["agent"],
        session=SUNDAY["session_key"],
        calls=SUNDAY["calls"],
        messages=list(messages),
        **kw,
    )


def denied_commands(event):
    body = event["text"].split("body:\n", 1)[1]
    return [ln.split(" ", 2)[2] for ln in body.splitlines() if ln.startswith("- 2026-")]


@needs_node
def test_the_27_dec_sunday_review_files_once_and_delivers_no_exec_policy(relay):
    got = replay(
        relay,
        messages=[
            {"session": SUNDAY["session_key"], "content": SUNDAY_MESSAGE},
            {"session": CHAT, "content": SUNDAY_MESSAGE},
        ],
    )
    scheduled, chat = got["sent"]
    assert scheduled == {
        "content": "\n".join(
            [
                "**Sunday review (27 Dec): partial. The card was not sent.**",
                "- **Body:** `life-state week` found 0 check-ins since 20 Dec, so there is no energy, sleep or mood number.",
            ]
        )
    }
    # The same words in the owner's chat go out as written.
    assert chat is None

    # One Inbox event for the run, filed when its message went out.
    (event,) = relay.events()
    assert event["source"] == "openclaw"
    assert event["request_id"].endswith("-2026-12-27")
    text = event["text"]
    assert "project: lifekit-stack" in text
    assert (
        "title: Scheduled run of kit (cron job 3f9d2b14) was denied exec:"
        " gym.py, wger.py, meal.js, deadlines.json and 2 more"
    ) in text
    assert "  class: dev" in text
    assert "  fingerprint: exec-denied.kit.3f9d2b14" in text
    # The six OpenClaw denied; neither exec-single's refusal of the chain nor
    # life-state week, which ran.
    assert denied_commands(event) == [
        "python3 skills/workout-log/gym.py week",
        "python3 skills/workout-log/wger.py meals --from 2026-12-20 --to 2026-12-26",
        "node scripts/meal.js --list",
        "cat state/deadlines.json",
        "python3 scripts/standing-intents-ending.py",
        "python3 skills/lens-replies/lens.py week",
    ]
    assert (
        "OpenClaw: exec denied: Automation runs cannot wait for interactive exec approval."
        " Effective host exec policy: security=allowlist ask=on-miss askFallback=deny"
    ) in text


@needs_node
def test_a_denied_runs_message_with_only_the_routines_lines_goes_out_as_written(relay):
    routine = "\n".join([SUNDAY["delivered"][0], SUNDAY["delivered"][2]])
    got = replay(
        relay, messages=[{"session": SUNDAY["session_key"], "content": routine}]
    )
    assert got["sent"] == [None]
    assert len(relay.events()) == 1


@needs_node
def test_a_scheduled_run_that_sends_no_message_still_files_its_denials(relay):
    # A run can end with no message, as two ledger-pulse runs that held the same
    # fix list did. Its denials are filed once the quiet time has passed.
    replay(relay, quiet_ms=100, wait_ms=1000)
    (event,) = relay.events()
    assert "  fingerprint: exec-denied.kit.3f9d2b14" in event["text"]
    assert len(denied_commands(event)) == 6


# --- platform patch, manifest, install --------------------------------------------


def test_the_platform_patch_allows_and_enables_the_plugin():
    assert "intake-door" in PATCH["plugins"]["allow"]
    assert PATCH["plugins"]["entries"]["intake-door"] == {"enabled": True}


def test_the_manifest_declares_the_tool():
    manifest = json.loads((PLUGIN / "openclaw.plugin.json").read_text())
    assert manifest["id"] == "intake-door"
    assert manifest["contracts"]["tools"] == ["file_intake"]
    pkg = json.loads((PLUGIN / "package.json").read_text())
    assert pkg["openclaw"]["extensions"] == ["./index.js"]
    # Every module the plugin folder holds ships, or its import fails at load.
    assert set(pkg["files"]) == {p.name for p in PLUGIN.iterdir()} - {"package.json"}
    (installs,) = [
        line.split('"')[1].split()
        for line in ENSURE.read_text().splitlines()
        if line.startswith("FILES=")
    ]
    assert set(installs) == set(pkg["files"]) | {"package.json"}


LIVE = {
    "tools.allow": ["read", "devclaw__*"],
    "agents.entries": {
        "kit": {"tools": {"profile": "coding", "alsoAllow": ["message"]}},
        "career": {
            "tools": {"profile": "coding", "alsoAllow": ["message", "sessions_send"]}
        },
        "learnclaw": {"tools": {"profile": "coding"}},
        "ledger": {"tools": {"profile": "coding"}},
        "reader": {"tools": {"allow": ["read"], "deny": ["devclaw__*"]}},
    },
}


def _ensure(tmp_path, live, *args):
    """Runs the ensure script against a docker stub that serves `live` to
    `config get` and applies `config patch --stdin` (a deep merge) to it."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    state = tmp_path / "live.json"
    state.write_text(json.dumps(live))
    docker = bindir / "docker"
    docker.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "a = sys.argv[1:]\n"
        "open(os.environ['DOCKER_LOG'], 'a').write(' '.join(a) + '\\n')\n"
        "if a[0] == 'ps':\n"
        "    print(os.environ['GATEWAY']); sys.exit(0)\n"
        "live = json.load(open(os.environ['LIVE']))\n"
        "if a[-3:-1] == ['config', 'get'] or a[-4:-2] == ['config', 'get']:\n"
        "    key = a[a.index('get') + 1]\n"
        "    if key not in live: print('Config path not found: ' + key); sys.exit(1)\n"
        "    print(json.dumps(live[key])); sys.exit(0)\n"
        "if 'patch' in a:\n"
        "    p = json.load(sys.stdin)\n"
        "    open(os.environ['PATCHES'], 'a').write(json.dumps(p) + '\\n')\n"
        "    if 'allow' in p.get('tools', {}): live['tools.allow'] = p['tools']['allow']\n"
        "    for i, e in p.get('agents', {}).get('entries', {}).items():\n"
        "        live['agents.entries'].setdefault(i, {}).setdefault('tools', {}).update(e['tools'])\n"
        "    json.dump(live, open(os.environ['LIVE'], 'w'))\n"
        "sys.exit(0)\n"
    )
    docker.chmod(0o755)
    config = tmp_path / "config"
    (config / "extensions").mkdir(parents=True, exist_ok=True)
    for f in ("docker.log", "patches.jsonl"):
        (tmp_path / f).write_text("")
    r = subprocess.run(
        ["bash", str(ENSURE), *args],
        env={
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "OPENCLAW_CONFIG_DIR": str(config),
            "DOCKER_LOG": str(tmp_path / "docker.log"),
            "PATCHES": str(tmp_path / "patches.jsonl"),
            "LIVE": str(state),
            "GATEWAY": "gw1",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return r, json.loads(state.read_text()), (tmp_path / "docker.log").read_text()


def test_ensure_installs_the_plugin_and_gives_every_agent_with_a_door_the_tool(
    tmp_path,
):
    r, live, docker = _ensure(tmp_path, LIVE)
    assert r.returncode == 0, r.stderr + r.stdout
    dest = tmp_path / "config/extensions/intake-door"
    for f in sorted(p.name for p in PLUGIN.iterdir()):
        assert (dest / f).read_bytes() == (PLUGIN / f).read_bytes()
        assert stat.S_IMODE((dest / f).stat().st_mode) == 0o644
    assert "exec gw1 openclaw plugins reload intake-door" in docker
    assert live["tools.allow"] == ["read", "devclaw__*", "file_intake"]
    e = live["agents.entries"]
    assert e["kit"]["tools"]["alsoAllow"] == ["message", "file_intake"]
    assert e["career"]["tools"]["alsoAllow"] == [
        "message",
        "sessions_send",
        "file_intake",
    ]
    assert e["learnclaw"]["tools"]["alsoAllow"] == ["file_intake"]
    assert e["ledger"]["tools"]["alsoAllow"] == ["file_intake"]
    # The doorless reader keeps its cap exactly.
    assert e["reader"] == LIVE["agents.entries"]["reader"]

    # Converged: a second run patches nothing and reloads nothing.
    r, live2, docker = _ensure(tmp_path, live)
    assert r.returncode == 0, r.stderr
    assert live2 == live and "reload" not in docker and "patch" not in docker
    r, _, _ = _ensure(tmp_path, live, "--check")
    assert r.returncode == 0, r.stderr


def test_ensure_files_installs_and_reloads_without_touching_the_allow_lists(
    tmp_path,
):
    r, live, docker = _ensure(tmp_path, LIVE, "--files")
    assert r.returncode == 0, r.stderr + r.stdout
    dest = tmp_path / "config/extensions/intake-door"
    assert (dest / "door.js").read_bytes() == (PLUGIN / "door.js").read_bytes()
    assert "exec gw1 openclaw plugins reload intake-door" in docker
    assert "config" not in docker and live == LIVE
    # The plain run after it only converges the allow lists.
    r, live, docker = _ensure(tmp_path, LIVE)
    assert r.returncode == 0, r.stderr
    assert "reload" not in docker
    assert live["agents.entries"]["learnclaw"]["tools"]["alsoAllow"] == ["file_intake"]


def test_ensure_check_names_each_list_without_the_tool(tmp_path):
    _ensure(tmp_path, LIVE)  # install the files
    r, live, docker = _ensure(tmp_path, LIVE, "--check")
    assert r.returncode == 1
    assert (
        "tools.allow" in r.stderr
        and "agents.entries.learnclaw.tools.alsoAllow" in r.stderr
    )
    assert "reader" not in r.stderr and "patch" not in docker
    assert live == LIVE


def test_ensure_leaves_an_unset_global_allow_list_unset(tmp_path):
    live = {k: v for k, v in LIVE.items() if k != "tools.allow"}
    r, got, _ = _ensure(tmp_path, live)
    assert r.returncode == 0, r.stderr
    assert "tools.allow" not in got
    assert got["agents.entries"]["kit"]["tools"]["alsoAllow"][-1] == "file_intake"
