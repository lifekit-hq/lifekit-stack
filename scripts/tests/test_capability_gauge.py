"""Behaviour of scripts/capability-gauge against a fake docker (issue 796)."""

from __future__ import annotations

import configparser
import importlib.util
import json
import os
import pwd
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
GAUGE = REPO / "scripts/capability-gauge"
SCRIPT = GAUGE / "lifekit-capability-gauge.sh"
PY = GAUGE / "capability_gauge.py"

# Fake docker, driven by STATE_DIR/box.json:
#   gateway     the production gateway's id, or null (none running)
#   learn       "running" | "exited" | null (learn-mcp not deployed)
#   learn_tools the tool count the learn-mcp client prints (the client itself
#               runs against the real server in compose/learn-mcp/tests)
#   openclaw    {"<space-joined args prefix>": [exit code, stdout]}
#   voice       the whisper smoke's exit code
#   voice_delay seconds the whisper smoke takes (optional)
#   fs          {"<dir>": exit code} of the write-contract probe in the gateway
#               (0 landed, 10 refused; a dir not listed is missing, 11)
# STATE_DIR/_broken fails every call like a dead daemon. Every call is logged
# to STATE_DIR/_calls.
FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, sys, time
state = os.environ["STATE_DIR"]
args = sys.argv[1:]
with open(os.path.join(state, "_calls"), "a") as f:
    f.write(json.dumps(args) + "\n")
if os.path.exists(os.path.join(state, "_broken")):
    sys.exit("Cannot connect to the Docker daemon")
box = json.load(open(os.path.join(state, "box.json")))
if args[:2] == ["ps", "-q"]:
    if box["gateway"]:
        print(box["gateway"])
elif args[:2] == ["ps", "-a"]:
    assert "label=com.docker.compose.project=learn-mcp" in args, args
    if box["learn"]:
        print("lm1", box["learn"])
elif args[0] == "exec":
    rest = [a for a in args[1:] if a != "-i"]
    cid, cmd = rest[0], rest[1:]
    if cid == "lm1":
        assert cmd == ["python", "-"], cmd
        sys.stdin.read()
        print(box["learn_tools"])
    elif cmd[:2] == ["sh", "-c"] and ".lifekit-contract-smoke" in cmd[2]:
        assert cid == box["gateway"] and cmd[3] == "sh", args
        sys.exit(box.get("fs", {}).get(cmd[4], 11))
    elif cmd[:2] == ["sh", "-c"]:
        assert "whisper" in cmd[2]
        time.sleep(box.get("voice_delay", 0))
        sys.exit(box["voice"])
    else:
        assert cid == box["gateway"] and cmd[0] == "openclaw", args
        line = " ".join(cmd[1:])
        for prefix, (code, out) in box["openclaw"].items():
            if line.startswith(prefix):
                sys.stdout.write(out)
                sys.exit(code)
        sys.exit(f"unexpected openclaw {line}")
else:
    sys.exit(f"unexpected docker {args}")
"""


def tools(*servers, denied=(), notices=None):
    """A tools.effective reply with one tool per MCP server, plus a core tool."""
    mcp = [
        {
            "id": f"{s}__t",
            "source": "mcp",
            "mcpServer": s,
            "mcpToolName": "t",
            **({"deniedBySession": True} if s in denied else {}),
        }
        for s in servers
    ]
    core = {"id": "read", "source": "core"}
    groups = [{"tools": [core]}] + ([{"tools": mcp}] if mcp else [])
    return json.dumps({"groups": groups, **({"notices": notices} if notices else {})})


def not_yet_connected(*servers):
    """tools.effective before an agent run discovered the session's MCP tools.

    The notice as a disposable gateway (OpenClaw 2026.12.2) returned it for a
    configured, healthy devclaw server, with no MCP tool listed (2026-12-08).
    """
    names = ", ".join(f'"{s}"' for s in sorted(servers))
    return tools(
        notices=[
            {
                "id": "mcp-not-yet-connected",
                "severity": "info",
                "message": f"MCP servers {names} are configured but not connected"
                " for this session yet. MCP tools will appear here after an agent"
                " run discovers them.",
                "servers": sorted(servers),
            }
        ]
    )


def unknown_session(agent):
    """`gateway call --json`'s reply for a session key the gateway lacks (exit 1)."""
    return [
        1,
        json.dumps(
            {
                "ok": False,
                "error": {
                    "type": "gateway_request_error",
                    "code": "INVALID_REQUEST",
                    "message": f'unknown session key "agent:{agent}:main"',
                    "retryable": False,
                },
            }
        ),
    ]


EXAMPLE_SNAPSHOT = (
    "- generic [active] [ref=e1]:\n"
    "  - paragraph [ref=e7]: This domain is for use in documentation examples"
    " without needing permission. This is not a service; avoid relying on it for"
    " testing and monitoring purposes.\n"
    '  - link "Learn more" [ref=e13] [cursor=pointer]:\n'
    "    - /url: https://iana.org/help/example-domains\n"
)


def healthy_openclaw():
    servers = [
        {"name": n, "enabled": True, "ok": True}
        for n in ("finance-sentry", "devclaw", "google-workspace")
    ]
    return {
        "browser --json open": [0, '{"ok": true, "targetId": "T1"}'],
        # The body of https://example.com/'s `snapshot --format ai` reply as the
        # real gateway browser returned it (2026-12-08): the page title is not in it.
        "browser --json snapshot --target-id T1": [
            0,
            json.dumps({"ok": True, "format": "ai", "snapshot": EXAMPLE_SNAPSHOT}),
        ],
        "browser close T1": [0, ""],
        "mcp status --json": [0, "log line\n" + json.dumps({"servers": servers})],
        "gateway call tools.effective --timeout 85000 --params "
        '{"sessionKey": "agent:finance:main"}': [0, tools("finance-sentry")],
        "gateway call tools.effective --timeout 85000 --params "
        '{"sessionKey": "agent:kit:main"}': [0, tools("devclaw", "google-workspace")],
        "agents list --json": [0, json.dumps([{"id": "kit"}, {"id": "finance"}])],
        "config get tools.agentToAgent --json": [
            0,
            json.dumps({"enabled": True, "allow": ["kit", "finance"]}),
        ],
    }


def healthy_box():
    return {
        "gateway": "gw1",
        "learn": "running",
        "learn_tools": 2,
        "openclaw": healthy_openclaw(),
        "voice": 0,
    }


@pytest.fixture
def box(tmp_path):
    state, out = tmp_path / "state", tmp_path / "out"
    state.mkdir()
    out.mkdir()
    fake = tmp_path / "docker"
    fake.write_text(FAKE_DOCKER)
    fake.chmod(0o755)
    pc = tmp_path / "pc-summary.json"
    # No actor smokes unless a test writes some (test_write_contract_*).
    smokes = tmp_path / "write-smokes.json"
    smokes.write_text("[]")

    def run(spec, expect=0, env=None):
        (state / "box.json").write_text(json.dumps(spec))
        proc = subprocess.run(
            ["bash", str(SCRIPT), str(out)],
            env={
                **os.environ,
                "STATE_DIR": str(state),
                "DOCKER": str(fake),
                "CAPABILITY_GAUGE": str(PY),
                "CAPABILITY_PC_SUMMARY": str(pc),
                "CAPABILITY_WRITE_SMOKES": str(smokes),
                "CAPABILITY_UNIT_RESULTS": str(tmp_path / "unit-results.json"),
                **(env or {}),
            },
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == expect, proc.stderr
        return proc

    def gauges(metric="lifekit_capability_ok"):
        rows = {}
        for line in (out / "lifekit_capability.prom").read_text().splitlines():
            if line.startswith(metric + "{"):
                series, value = line.rsplit(" ", 1)
                labels = dict(
                    kv.split("=", 1) for kv in series[len(metric) + 1 : -1].split(",")
                )
                rows[labels["capability"].strip('"')] = value
        return rows

    return run, gauges, pc, state, out


LIVE = {
    "browser-vps": "1",
    "mcp-finance-sentry": "1",
    "mcp-devclaw": "1",
    "mcp-google-workspace": "1",
    "mcp-learn-mcp": "1",
    "agent-to-agent": "1",
    "voice-relay": "1",
}


def test_every_live_capability_reads_1_and_gaps_are_declared_only(box):
    run, gauges, *_ = box
    run(healthy_box())
    assert gauges() == LIVE
    declared = gauges("lifekit_capability_declared")
    assert set(declared) == set(LIVE) | {
        "browser-pc",
        "browser-node",
        "computer-use",
        "image-generation",
    }
    assert set(declared.values()) == {"1"}


def test_the_browser_tab_is_closed_and_a_wrong_page_is_a_defect(box):
    run, gauges, _, state, _ = box
    spec = healthy_box()
    spec["openclaw"]["browser --json snapshot --target-id T1"] = [0, "captcha"]
    run(spec)
    assert gauges()["browser-vps"] == "0"
    calls = (state / "_calls").read_text()
    assert '"browser", "close", "T1"' in calls


@pytest.mark.parametrize(
    "broken, capability",
    [
        ("mcp", "mcp-devclaw"),
        ("denied", "mcp-google-workspace"),
        ("a2a-allow", "agent-to-agent"),
        ("a2a-off", "agent-to-agent"),
        ("voice", "voice-relay"),
        ("learn-stopped", "mcp-learn-mcp"),
        ("learn-empty", "mcp-learn-mcp"),
    ],
)
def test_a_broken_capability_reads_0_and_the_rest_stay_1(box, broken, capability):
    run, gauges, *_ = box
    spec = healthy_box()
    kit_tools = (
        "gateway call tools.effective --timeout 85000 --params "
        '{"sessionKey": "agent:kit:main"}'
    )
    a2a = "config get tools.agentToAgent --json"
    if broken == "mcp":
        spec["openclaw"][kit_tools] = [0, tools("google-workspace")]
    elif broken == "denied":
        spec["openclaw"][kit_tools] = [
            0,
            tools("devclaw", "google-workspace", denied=("google-workspace",)),
        ]
    elif broken == "a2a-allow":
        spec["openclaw"][a2a] = [0, json.dumps({"enabled": True, "allow": ["x"]})]
    elif broken == "a2a-off":
        spec["openclaw"][a2a] = [0, json.dumps({"enabled": False, "allow": ["*"]})]
    elif broken == "voice":
        spec["voice"] = 1
    elif broken == "learn-stopped":
        spec["learn"] = "exited"
    elif broken == "learn-empty":
        spec["learn_tools"] = 0
    run(spec)
    assert gauges() == {**LIVE, capability: "0"}


def test_an_unconfigured_mcp_server_and_absent_learn_mcp_are_gaps(box):
    run, gauges, *_ = box
    spec = healthy_box()
    spec["openclaw"]["mcp status --json"] = [
        0,
        json.dumps(
            {
                "servers": [
                    {"name": "devclaw", "enabled": True, "ok": True},
                    {"name": "google-workspace", "enabled": True, "ok": True},
                ]
            }
        ),
    ]
    spec["learn"] = None
    run(spec)
    expected = dict(LIVE)
    del expected["mcp-finance-sentry"], expected["mcp-learn-mcp"]
    assert gauges() == expected


KIT_TOOLS = (
    "gateway call tools.effective --timeout 85000 --params "
    '{"sessionKey": "agent:kit:main"}'
)
FINANCE_TOOLS = (
    "gateway call tools.effective --timeout 85000 --params "
    '{"sessionKey": "agent:finance:main"}'
)


def test_mcp_tools_not_yet_discovered_are_gaps_not_defects(box):
    # After a gateway restart the gateway lists an agent's MCP tools only once
    # an agent run discovered them; a healthy server must not read as a defect.
    run, gauges, *_ = box
    spec = healthy_box()
    spec["openclaw"][KIT_TOOLS] = [0, not_yet_connected("devclaw", "google-workspace")]
    run(spec)
    expected = dict(LIVE)
    del expected["mcp-devclaw"], expected["mcp-google-workspace"]
    assert gauges() == expected
    # No notice and no MCP tool at all: discovery has not run either.
    spec["openclaw"][KIT_TOOLS] = [0, tools()]
    run(spec)
    assert gauges() == expected


def test_an_agent_with_no_main_session_is_a_gap(box):
    run, gauges, *_ = box
    spec = healthy_box()
    spec["openclaw"][FINANCE_TOOLS] = unknown_session("finance")
    run(spec)
    expected = dict(LIVE)
    del expected["mcp-finance-sentry"]
    assert gauges() == expected


@pytest.mark.parametrize(
    "failure",
    ["unhealthy", "diagnostic", "call-failed"],
)
def test_a_real_mcp_failure_still_reads_0(box, failure):
    run, gauges, *_ = box
    spec = healthy_box()
    if failure == "unhealthy":
        # Configured but failing in `openclaw mcp status`: a defect even though
        # discovery has not run (the agent could not get its tools).
        servers = [
            {"name": n, "enabled": True, "ok": n != "devclaw"}
            for n in ("finance-sentry", "devclaw", "google-workspace")
        ]
        spec["openclaw"]["mcp status --json"] = [0, json.dumps({"servers": servers})]
        spec["openclaw"][KIT_TOOLS] = [
            0,
            not_yet_connected("devclaw", "google-workspace"),
        ]
    elif failure == "diagnostic":
        # Discovery ran and reported the server failing, with no MCP tool
        # listed at all: both of kit's servers are defects, not gaps.
        spec["openclaw"][KIT_TOOLS] = [
            0,
            tools(
                notices=[
                    {
                        "id": "mcp-server-diagnostic:devclaw",
                        "severity": "warning",
                        "message": 'MCP server "devclaw": connection refused',
                        "servers": ["devclaw"],
                    }
                ],
            ),
        ]
    elif failure == "call-failed":
        spec["openclaw"][KIT_TOOLS] = [
            1,
            json.dumps({"ok": False, "error": {"message": "gateway timeout"}}),
        ]
    run(spec)
    expected = {**LIVE, "mcp-devclaw": "0"}
    if failure == "unhealthy":
        del expected["mcp-google-workspace"]  # healthy, not yet discovered: a gap
    else:
        expected["mcp-google-workspace"] = "0"
    assert gauges() == expected


def test_no_gateway_reads_every_gateway_row_0(box):
    run, gauges, *_ = box
    spec = healthy_box()
    spec["gateway"] = None
    run(spec)
    assert gauges() == {
        **{c: "0" for c in LIVE},
        "mcp-learn-mcp": "1",
    }


def test_a_failing_gateway_cli_is_a_defect_not_a_gap(box):
    run, gauges, *_ = box
    spec = healthy_box()
    spec["openclaw"] = {}
    run(spec)
    # Whisper runs beside the CLI, not through it.
    assert gauges() == {
        **{c: "0" for c in LIVE},
        "mcp-learn-mcp": "1",
        "voice-relay": "1",
    }


def test_a_slow_transcription_within_the_voice_budget_reads_1(box):
    # Measured live (2026-12-08, disposable gateway on the box): whisper took
    # 108-113 s for the one-second tone, past the 90 s CLI cap; the real
    # voice-note path allows 300 s (platform.patch.json tools.media.models).
    # Scaled down: a 6 s CLI cap and an 8 s transcription.
    run, gauges, *_ = box
    spec = healthy_box()
    spec["openclaw"] = {
        k.replace("--timeout 85000", "--timeout 1000"): v
        for k, v in spec["openclaw"].items()
    }
    spec["voice_delay"] = 8
    run(spec, env={"CAPABILITY_TIMEOUT": "6"})
    assert gauges()["voice-relay"] == "1"
    spec["voice_delay"] = 3
    run(spec, env={"CAPABILITY_TIMEOUT": "6", "CAPABILITY_VOICE_TIMEOUT": "2"})
    assert gauges()["voice-relay"] == "0"


def test_pc_browser_reads_the_pc_home_report(box):
    run, gauges, pc, *_ = box
    now = time.time()
    row = {"capability": "browser-pc", "mechanism": "chrome-devtools"}
    pc.write_text(
        json.dumps({"capabilities": [{**row, "ok": True, "checked_epoch": now}]})
    )
    run(healthy_box())
    assert gauges()["browser-pc"] == "1"
    pc.write_text(
        json.dumps({"capabilities": [{**row, "ok": False, "checked_epoch": now}]})
    )
    run(healthy_box())
    assert gauges()["browser-pc"] == "0"
    stale = now - 2 * 86400
    pc.write_text(
        json.dumps({"capabilities": [{**row, "ok": True, "checked_epoch": stale}]})
    )
    run(healthy_box())
    assert gauges()["browser-pc"] == "0"
    pc.write_text(json.dumps({"workers": []}))
    run(healthy_box())
    assert "browser-pc" not in gauges()


def test_docker_failure_keeps_the_previous_file(box):
    run, gauges, _, state, out = box
    run(healthy_box())
    (state / "_broken").write_text("")
    run(healthy_box(), expect=1)
    assert gauges() == LIVE
    assert [p.name for p in out.iterdir()] == ["lifekit_capability.prom"]


def test_no_secret_reaches_the_command_line(box):
    run, _, _, state, _ = box
    run(healthy_box())
    calls = (state / "_calls").read_text()
    assert "Bearer" not in calls and "TOKEN" not in calls


def unit(name: str) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    parser.read_string((GAUGE / name).read_text())
    return parser


def test_units_run_the_installed_script_hourly_as_the_admin():
    service = unit("lifekit-capability-gauge.service")["Service"]
    assert service["User"] == "__ADMIN_USER__"
    assert service["Type"] == "oneshot"
    assert service["ExecStart"].split() == [
        "/usr/local/bin/lifekit-capability-gauge.sh",
        "/var/lib/node_exporter/textfile",
    ]
    assert service["ReadWritePaths"] == "/var/lib/node_exporter/textfile"
    timer = unit("lifekit-capability-gauge.timer")
    # Hourly for the gateway CLI budget (issue 890); textfile-collector-stale
    # judges lifekit_capability.prom on the hourly cadence (test_alert_rules).
    assert timer["Timer"]["OnUnitActiveSec"] == "1h"
    assert service["TimeoutStartSec"] == "20min"
    assert os.access(SCRIPT, os.X_OK)


# --- write-contract smokes (issue 918) ---------------------------------------

UNITS_PY = GAUGE / "write_contract_units.py"
LINT_PY = REPO / "scripts/lint/actor-contracts.py"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# One actor smoke per class, as actor-contracts.py --smokes prints them.
WRITE_DEFS = [
    {
        "capability": "write-contract",
        "agent": "learnclaw",
        "class": "agent",
        "mechanism": "mount",
        "allowed": {"path": "/home/node/memory/domains/learning"},
        "refused": {"path": "/home/node/memory/system"},
    },
    {
        "capability": "write-contract",
        "agent": "leetcode-daily",
        "class": "cron",
        "mechanism": "mount",
        "runs_as": "learnclaw",
        "allowed": {"path": "/home/node/memory/domains/learning"},
        "refused": {"path": "/home/node/memory/projects"},
    },
    {
        "capability": "write-contract",
        "agent": "learnharness-sync",
        "class": "unit",
        "mechanism": "fs-sandbox",
        "user": "lifekit",
        "read_write_paths": ["/var/lib/lifekit/learnharness"],
        "allowed": {"path": "/var/lib/lifekit/learnharness"},
        "refused": {"path": "/srv/memory"},
    },
]
# The gateway's mounts as the contracts want them: declared lands, never refused.
GOOD_FS = {
    "/home/node/memory/domains/learning": 0,
    "/home/node/memory/system": 10,
    "/home/node/memory/projects": 10,
}


def write_gauges(out: Path, metric="lifekit_capability_ok") -> dict:
    rows = {}
    for line in (out / "lifekit_capability.prom").read_text().splitlines():
        if line.startswith(metric + "{") and "write-contract" in line:
            series, value = line.rsplit(" ", 1)
            labels = dict(
                kv.split("=", 1) for kv in series[len(metric) + 1 : -1].split(",")
            )
            rows[(labels["capability"].strip('"'), labels["agent"].strip('"'))] = value
    return rows


def unit_result(tmp_path: Path, allowed: int, refused: int, age: float = 0) -> None:
    (tmp_path / "unit-results.json").write_text(
        json.dumps(
            {
                "checked_epoch": time.time() - age,
                "units": {
                    "learnharness-sync": {"allowed": allowed, "refused": refused}
                },
            }
        )
    )


@pytest.fixture
def writes(box, tmp_path):
    run, *_rest, out = box
    (tmp_path / "write-smokes.json").write_text(json.dumps(WRITE_DEFS))

    def go(fs, *, unit=(0, 10), gateway="gw1"):
        if unit is not None:
            unit_result(tmp_path, *unit)
        spec = {**healthy_box(), "fs": fs, "gateway": gateway}
        run(spec)
        return write_gauges(out)

    return go, out


AGENT = ("write-contract-agent", "learnclaw")
CRON = ("write-contract-cron", "leetcode-daily")
UNIT = ("write-contract-unit", "learnharness-sync")


def test_write_contract_every_class_reads_1_when_its_contract_holds(writes):
    go, out = writes
    assert go(GOOD_FS) == {AGENT: "1", CRON: "1", UNIT: "1"}
    assert set(write_gauges(out, "lifekit_capability_declared")) == {AGENT, CRON, UNIT}


@pytest.mark.parametrize(
    ("fs", "unit", "failing"),
    [
        # A never-touched write lands: the mount or sandbox lets it through.
        ({**GOOD_FS, "/home/node/memory/system": 0}, (0, 10), AGENT),
        ({**GOOD_FS, "/home/node/memory/projects": 0}, (0, 10), CRON),
        (GOOD_FS, (0, 0), UNIT),
        # An undeclared write is refused and shows as a failed smoke ...
        (
            {**GOOD_FS, "/home/node/memory/domains/learning": 10},
            (0, 10),
            {AGENT, CRON},
        ),
        (GOOD_FS, (10, 10), UNIT),
        # ... and a probe directory that does not exist is never a pass.
        ({**GOOD_FS, "/home/node/memory/system": 11}, (0, 10), AGENT),
        (GOOD_FS, (0, 11), UNIT),
        (GOOD_FS, (-1, 10), UNIT),
    ],
)
def test_write_contract_a_broken_contract_reads_0_per_class(writes, fs, unit, failing):
    go, _ = writes
    failing = failing if isinstance(failing, set) else {failing}
    got = go(fs, unit=unit)
    assert {k for k, v in got.items() if v == "0"} == failing
    assert {k for k, v in got.items() if v == "1"} == {AGENT, CRON, UNIT} - failing


def test_write_contract_passes_once_the_write_is_declared_and_granted(writes):
    # Issue 918's smoke: before the declaration (and its mount) the write is
    # refused, a failed smoke; after it, the same smoke passes.
    go, _ = writes
    before = {**GOOD_FS, "/home/node/memory/domains/learning": 10}
    assert go(before)[AGENT] == "0"
    assert go(GOOD_FS)[AGENT] == "1"
    assert go(GOOD_FS, unit=(10, 10))[UNIT] == "0"
    assert go(GOOD_FS, unit=(0, 10))[UNIT] == "1"


def test_write_contract_unit_rows_are_gaps_until_the_runner_reports(writes, tmp_path):
    go, out = writes
    got = go(GOOD_FS, unit=None)
    assert UNIT not in got and got[AGENT] == "1"
    assert UNIT in write_gauges(out, "lifekit_capability_declared")
    # A stale report, or the runner's error report, is a defect, not a gap.
    unit_result(tmp_path, 0, 10, age=2 * 3600)
    assert go(GOOD_FS, unit=None)[UNIT] == "0"
    (tmp_path / "unit-results.json").write_text(
        json.dumps({"checked_epoch": time.time(), "error": "no such account"})
    )
    assert go(GOOD_FS, unit=None)[UNIT] == "0"


def test_write_contract_without_a_gateway_reads_the_gateway_classes_0(writes):
    go, _ = writes
    assert go(GOOD_FS, gateway=None) == {AGENT: "0", CRON: "0", UNIT: "1"}


def test_write_contract_unreadable_definitions_read_one_fleet_row_0(box, tmp_path):
    run, *_rest, out = box
    (tmp_path / "write-smokes.json").write_text("not json")
    run(healthy_box())
    assert write_gauges(out) == {("write-contract", "fleet"): "0"}


def test_write_contract_definitions_default_to_this_checkouts_lint():
    gauge = load("capability_gauge", PY)
    defs = gauge.write_smokes(None, REPO)
    assert defs is not None
    classes = {d["class"] for d in defs}
    assert classes == {"agent", "cron", "unit"}
    learnclaw = next(d for d in defs if d["agent"] == "learnclaw")
    # Issue 918: the one read-write vault bind is the learning page's own directory.
    assert learnclaw["allowed"]["path"] == "/home/node/memory/domains/learning"


def test_the_probe_is_one_script_in_the_lint_the_gauge_and_the_runner():
    lint = load("actor_contracts_probe", LINT_PY)
    assert lint.SMOKE_FILE in lint.PROBE_SH
    assert load("capability_gauge", PY).PROBE_SH == lint.PROBE_SH
    assert load("write_contract_units", UNITS_PY).PROBE_SH == lint.PROBE_SH


def test_the_probe_lands_refuses_and_reports_a_missing_directory(tmp_path):
    probe = load("write_contract_units", UNITS_PY).PROBE_SH
    rw, ro = tmp_path / "rw", tmp_path / "ro"
    rw.mkdir()
    ro.mkdir()
    ro.chmod(0o555)
    try:

        def rc(d):
            return subprocess.run(
                ["sh", "-c", probe, "sh", str(d)], check=False
            ).returncode

        assert rc(rw) == 0 and list(rw.iterdir()) == []
        if os.geteuid() != 0:  # root writes through a 0555 directory
            assert rc(ro) == 10
        assert rc(tmp_path / "absent") == 11
    finally:
        ro.chmod(0o755)


ME = pwd.getpwuid(os.getuid()).pw_name

# Fake systemd-run: logs its argv, exits with $FS's code for the probed dir.
FAKE_SYSTEMD_RUN = r"""#!/usr/bin/env python3
import json, os, sys
with open(os.environ["RUN_LOG"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
sys.exit(json.loads(os.environ["FS"]).get(sys.argv[-1], 11))
"""


def run_units(tmp_path, defs, fs):
    fake = tmp_path / "systemd-run"
    fake.write_text(FAKE_SYSTEMD_RUN)
    fake.chmod(0o755)
    (tmp_path / "defs.json").write_text(json.dumps(defs))
    out = tmp_path / "results.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(UNITS_PY),
            "--admin",
            ME,
            "--out",
            str(out),
            "--definitions",
            str(tmp_path / "defs.json"),
            "--systemd-run",
            str(fake),
        ],
        env={**os.environ, "RUN_LOG": str(tmp_path / "log"), "FS": json.dumps(fs)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    log = tmp_path / "log"
    calls = (
        [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    )
    return json.loads(out.read_text()), calls


def unit_def(**over):
    return {**WRITE_DEFS[2], "user": ME, **over}


@pytest.mark.skipif(os.geteuid() == 0, reason="the runner refuses uid 0 smokes")
def test_the_unit_runner_replays_the_units_sandbox_as_its_user(tmp_path):
    doc, calls = run_units(
        tmp_path,
        [*WRITE_DEFS[:2], unit_def()],
        {"/var/lib/lifekit/learnharness": 0, "/srv/memory": 10},
    )
    assert doc["units"] == {"learnharness-sync": {"allowed": 0, "refused": 10}}
    assert len(calls) == 2  # the agent and cron classes are the gauge's own
    for argv, target in zip(calls, ("/var/lib/lifekit/learnharness", "/srv/memory")):
        assert f"--uid={ME}" in argv and "--wait" in argv
        assert argv[argv.index("ProtectSystem=strict") - 1] == "-p"
        assert "ReadWritePaths=-/var/lib/lifekit/learnharness" in argv
        assert not any(a.startswith("ReadOnlyPaths=") for a in argv)
        assert argv[-5:] == [
            "/bin/sh",
            "-c",
            load("wcu", UNITS_PY).PROBE_SH,
            "sh",
            target,
        ]


@pytest.mark.skipif(os.geteuid() == 0, reason="the runner refuses uid 0 smokes")
def test_the_unit_runner_replays_the_units_read_only_paths(tmp_path):
    # Issue 959: a ReadOnlyPaths= under the unit's ReadWritePaths is replayed
    # too, so the probe of the narrowed directory is refused.
    doc, calls = run_units(
        tmp_path,
        [
            unit_def(
                read_write_paths=["/srv/memory"],
                read_only_paths=["/srv/memory/domains/learning"],
                allowed={"path": "/srv/memory"},
                refused={"path": "/srv/memory/domains/learning"},
            )
        ],
        {"/srv/memory": 0, "/srv/memory/domains/learning": 10},
    )
    assert doc["units"] == {"learnharness-sync": {"allowed": 0, "refused": 10}}
    for argv in calls:
        assert "ReadWritePaths=-/srv/memory" in argv
        i = argv.index("ReadOnlyPaths=-/srv/memory/domains/learning")
        assert argv[i - 1] == "-p"


@pytest.mark.skipif(os.geteuid() == 0, reason="the runner refuses uid 0 smokes")
@pytest.mark.parametrize(
    "bad",
    [
        {"user": "root"},
        {"user": "no-such-account-918"},
        {"user": "x; rm -rf /"},
        {"allowed": {"path": "/srv/memory/../etc"}},
        {"allowed": {"path": "relative/dir"}},
        {"refused": {"path": "/srv/memory/$(id)"}},
        {"read_write_paths": ["/ok", "/srv/memory/a b"]},
        {"read_write_paths": "/srv/memory"},
        {"read_only_paths": "/srv/memory/domains/learning"},
        {"read_only_paths": ["/srv/memory/domains/../x"]},
    ],
)
def test_the_unit_runner_refuses_any_unexpected_definition(tmp_path, bad):
    doc, calls = run_units(tmp_path, [unit_def(**bad)], {})
    assert calls == []
    assert "error" in doc and "units" not in doc


def test_the_gauge_runs_the_installed_unit_runner_as_root_before_the_pass(tmp_path):
    service = unit("lifekit-capability-gauge.service")["Service"]
    pre = service["ExecStartPre"].split()
    # "+": root for this line only; "-": a failing runner costs the pass nothing.
    assert pre[0] == "-+/usr/bin/python3"
    assert pre[1] == "/usr/local/lib/lifekit/write_contract_units.py"
    assert pre[pre.index("--admin") + 1] == "__ADMIN_USER__"
    assert service["RuntimeDirectory"] == "lifekit-capability-gauge"
    assert load("capability_gauge", PY).UNIT_RESULTS == pre[pre.index("--out") + 1]
    # The installer puts the runner copy exactly where ExecStartPre runs it
    # (an INSTALL_ROOT run: no root, systemctl stubbed out).
    root, bindir = tmp_path / "root", tmp_path / "bin"
    bindir.mkdir()
    (bindir / "systemctl").write_text("#!/bin/sh\nexit 0\n")
    (bindir / "systemctl").chmod(0o755)
    proc = subprocess.run(
        ["bash", str(REPO / "scripts/host-gauge/install-host-gauges.sh")],
        env={
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "INSTALL_ROOT": str(root),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    runner = root / pre[1].lstrip("/")
    assert runner.read_bytes() == (GAUGE / "write_contract_units.py").read_bytes()
    assert runner.stat().st_mode & 0o777 == 0o755
