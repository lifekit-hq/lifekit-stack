#!/usr/bin/env python3
"""The capability register as a smoke gauge (issue 796, slice S-07).

One smoke per capability the fleet's agents can use, written to node-exporter's
textfile directory as lifekit_capability.prom:

  lifekit_capability_declared{capability,agent,mechanism} 1
      every row of REGISTER below, probed or not: the list a domain case reads.
  lifekit_capability_ok{capability,agent,mechanism} 1|0
      the row's smoke passed (1) or failed (0). A 0 is a defect.
      No series when the row has no smoke yet, or its piece is not installed
      on this box: a declared row with no ok series is a gap, and a gap is not
      an issue until a domain case pulls it.

The mechanism label names the upstream tool the capability rides on. Smokes
make no model call and write no agent session:

  browser-vps       `openclaw browser --json open <url>`, a snapshot of that tab
                    must hold CAPABILITY_BROWSER_EXPECT, then the tab is closed:
                    a login-free fetch through the gateway's own browser.
  browser-pc        the PC home's own report, read from the copy of its home
                    summary the fleet publisher keeps (`capabilities[]`, see
                    pc_rows); no report reads absent, a report older than
                    CAPABILITY_PC_MAX_AGE reads 0.
  mcp-<server>      `openclaw gateway call tools.effective` for the agent's main
                    session: 1 when the agent's effective tool list holds at
                    least one tool from that MCP server, 0 when the server is
                    unhealthy in `openclaw mcp status --json` or the agent's MCP
                    tools are discovered without one from it. Absent when the
                    server is not configured, or the agent has not discovered
                    its MCP tools yet (no main session, or no run since the
                    gateway started: the gateway lists them only after a run).
  mcp-learn-mcp     learn-mcp is the claude.ai study coach's connector, not a
                    gateway server: an MCP initialize + tools/list inside its own
                    container with its own bearer (the value never leaves it).
                    Absent when the learn-mcp project is not deployed.
  agent-to-agent    kit is in the gateway's agent list and
                    tools.agentToAgent is enabled with kit allowed: a peer can
                    address kit with sessions_send. No message is sent.
  voice-relay       ffmpeg makes a one-second tone and whisper transcribes it
                    offline with the image's prefetched `base` model, inside the
                    gateway: the Telegram voice-note path minus Telegram.
  write-contract-*  one row per actor smoke of `actor-contracts.py --smokes`
                    (issue 918; the rows follow the contracts, not REGISTER): a
                    probe file created and removed where the actor's contract
                    declares a write (it must land) and where it says never (it
                    must be refused). 1 only when both hold. Class `agent` and
                    `cron` (mechanism mount): inside the gateway with docker exec.
                    Class `unit` (fs-sandbox): replayed as the unit's User in its
                    sandbox by write_contract_units.py, the unit's root
                    ExecStartPre, whose results file this pass reads; no file
                    (the runner is not installed) leaves the unit rows absent.
                    When the definitions cannot be read, one write-contract row
                    for the fleet reads 0.

The gateway is the production one (scripts/lib/openclaw-gateway.sh, resolved by
lifekit-capability-gauge.sh). With no gateway running, every gateway row reads 0.
If docker itself fails the pass exits 1 without writing, so the oneshot goes
failed and textfile-collector-stale fires instead of a stale file reading as
current. Stdlib only; no secret value is read or printed by this process.

Installed by scripts/host-gauge/install-host-gauges.sh as
lifekit-capability-gauge.timer (hourly); docs/runbook.md "Capability gauge".
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

PROM_NAME = "lifekit_capability.prom"
OK = "lifekit_capability_ok"
DECLARED = "lifekit_capability_declared"


@dataclass(frozen=True)
class Row:
    capability: str
    agent: str
    mechanism: str
    # How the row is probed; None = no smoke yet (always a gap).
    probe: str | None
    # The MCP server id for probe "mcp", the agent's session for "mcp" too.
    server: str = ""


# The register. Adding a capability is a row here plus its smoke; a row with
# probe None is declared as a gap until a domain case pulls it.
REGISTER: tuple[Row, ...] = (
    Row("browser-vps", "kit", "openclaw-browser", "browser"),
    Row("browser-pc", "pc-secondmate", "chrome-devtools", "pc"),
    # Kit's node host browser (issue 797, slice S-08) adds its smoke here.
    Row("browser-node", "kit", "openclaw-node-host", None),
    Row("mcp-finance-sentry", "finance", "finance-sentry-mcp", "mcp", "finance-sentry"),
    Row("mcp-devclaw", "kit", "devclaw-mcp", "mcp", "devclaw"),
    Row(
        "mcp-google-workspace",
        "kit",
        "google-workspace-mcp",
        "mcp",
        "google-workspace",
    ),
    Row("mcp-learn-mcp", "study-coach", "learn-mcp", "learn-mcp"),
    Row("agent-to-agent", "kit", "openclaw-sessions_send", "a2a"),
    Row("voice-relay", "kit", "openai-whisper", "voice"),
    Row("computer-use", "kit", "cua-computer", None),
    Row("image-generation", "kit", "image-generation-core", None),
)

TIMEOUT_S = int(os.environ.get("CAPABILITY_TIMEOUT", "90"))
# The whisper smoke gets the voice-note path's own budget (tools.media.models
# timeoutSeconds in compose/openclaw-gateway/platform.patch.json): a one-second
# tone measured 108-113 s on this box under its usual load, past TIMEOUT_S.
VOICE_TIMEOUT_S = int(os.environ.get("CAPABILITY_VOICE_TIMEOUT", "300"))
BROWSER_URL = os.environ.get("CAPABILITY_BROWSER_URL", "https://example.com/")
# Body text, not the title: the `--format ai` snapshot carries no page title.
BROWSER_EXPECT = os.environ.get(
    "CAPABILITY_BROWSER_EXPECT", "for use in documentation examples"
)
PC_MAX_AGE_S = int(os.environ.get("CAPABILITY_PC_MAX_AGE", "86400"))
REPO = Path(__file__).resolve().parents[2]
# The write-contract probe, a copy of scripts/lint/actor-contracts.py PROBE_SH
# (test_capability_gauge keeps them equal), run in the gateway with docker exec:
# exit 0 the write landed, 10 it was refused, 11 no such directory.
PROBE_SH = (
    'd="$1"; f="$d/.lifekit-contract-smoke"; [ -d "$d" ] || exit 11; '
    'if touch "$f" 2>/dev/null; then rm -f "$f"; exit 0; fi; exit 10'
)
LANDED, REFUSED = 0, 10
# The unit results write_contract_units.py leaves for this pass (the gauge
# unit's RuntimeDirectory); older than an hour is stale.
UNIT_RESULTS = "/run/lifekit-capability-gauge/write-contract.json"
UNIT_RESULTS_MAX_AGE_S = 3600


class DockerDown(Exception):
    """docker itself failed: the pass writes nothing."""


def run(cmd: list[str], *, stdin: str | None = None, timeout: int = TIMEOUT_S):
    """(returncode, stdout); a timeout reads as returncode 124."""
    try:
        proc = subprocess.run(
            cmd,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 124, ""
    return proc.returncode, proc.stdout


def first_json(text: str, want: type = dict):
    """The first JSON value of type `want` in CLI output that may carry log lines."""
    dec = json.JSONDecoder()
    opener = "{" if want is dict else "["
    i = text.find(opener)
    while i != -1:
        try:
            obj, _ = dec.raw_decode(text, i)
        except ValueError:
            i = text.find(opener, i + 1)
            continue
        if isinstance(obj, want):
            return obj
        i = text.find(opener, i + 1)
    return None


class Gateway:
    def __init__(self, docker: str, cid: str):
        self.docker, self.cid = docker, cid

    def exec(self, *cmd: str, stdin: str | None = None, timeout: int = TIMEOUT_S):
        flags = ["-i"] if stdin is not None else []
        return run(
            [self.docker, "exec", *flags, self.cid, *cmd], stdin=stdin, timeout=timeout
        )

    def openclaw_json(self, *args: str, want: type = dict):
        rc, out = self.exec("openclaw", *args)
        return first_json(out, want) if rc == 0 else None


# --- smokes ------------------------------------------------------------------


def smoke_browser(gw: Gateway) -> int:
    opened = gw.openclaw_json("browser", "--json", "open", BROWSER_URL)
    target = (opened or {}).get("targetId")
    if not isinstance(target, str) or not target:
        return 0
    try:
        rc, out = gw.exec(
            "openclaw",
            "browser",
            "--json",
            "snapshot",
            "--target-id",
            target,
            "--format",
            "ai",
            "--limit",
            "200",
        )
        return int(rc == 0 and BROWSER_EXPECT in out)
    finally:
        gw.exec("openclaw", "browser", "close", target)


def configured_mcp_servers(gw: Gateway) -> dict[str, bool] | None:
    """Enabled MCP server name -> healthy (`ok`), from `openclaw mcp status`."""
    status = gw.openclaw_json("mcp", "status", "--json")
    servers = (status or {}).get("servers")
    if not isinstance(servers, list):
        return None
    return {
        str(s.get("name")): s.get("ok") is True
        for s in servers
        if isinstance(s, dict) and s.get("name") and s.get("enabled") is not False
    }


@dataclass(frozen=True)
class Effective:
    """The MCP part of an agent's tools.effective reply."""

    # Servers with at least one tool the session may use.
    usable: frozenset[str]
    # Servers a finished discovery reported: a tool listed (usable or denied),
    # or an `mcp-server-diagnostic:<server>` notice. Empty until an agent run
    # discovered the session's MCP tools: the gateway then lists none and
    # says why in an mcp-not-yet-connected (or -listed, or stale) notice.
    discovered: frozenset[str]


UNKNOWN_SESSION = "unknown session key"


def effective_mcp(gw: Gateway, agent: str) -> Effective | None:
    """The agent main session's MCP tools; None when the call fails.

    An agent with no main session yet (the gateway's `unknown session key`
    request error, which `--json` prints on stdout) has discovered nothing.
    """
    params = json.dumps({"sessionKey": f"agent:{agent}:main"})
    rc, out = gw.exec(
        "openclaw",
        "gateway",
        "call",
        "tools.effective",
        "--timeout",
        str(TIMEOUT_S * 1000 - 5000),
        "--params",
        params,
        "--json",
    )
    reply = first_json(out) or {}
    if rc != 0:
        error = reply.get("error")
        message = error.get("message") if isinstance(error, dict) else None
        if isinstance(message, str) and UNKNOWN_SESSION in message:
            return Effective(frozenset(), frozenset())
        return None
    groups = reply.get("groups")
    if not isinstance(groups, list):
        return None
    mcp = [
        tool
        for group in groups
        if isinstance(group, dict)
        for tool in group.get("tools") or []
        if isinstance(tool, dict)
        and tool.get("source") == "mcp"
        and tool.get("mcpServer")
    ]
    notices = reply.get("notices")
    diagnosed = {
        str(server)
        for n in (notices if isinstance(notices, list) else [])
        if isinstance(n, dict)
        and str(n.get("id", "")).startswith("mcp-server-diagnostic:")
        for server in n.get("servers") or []
    }
    return Effective(
        usable=frozenset(
            str(t["mcpServer"]) for t in mcp if not t.get("deniedBySession")
        ),
        discovered=frozenset({str(t["mcpServer"]) for t in mcp} | diagnosed),
    )


def smoke_mcp(eff: Effective | None, server: str) -> int | None:
    """1|0 for a configured, healthy server; None (a gap) until discovery ran."""
    if eff is None:
        return 0
    if server in eff.usable:
        return 1
    return 0 if eff.discovered else None


def smoke_a2a(gw: Gateway, agent: str) -> int:
    agents = gw.openclaw_json("agents", "list", "--json", want=list)
    if not agents or not any(
        isinstance(a, dict) and a.get("id") == agent for a in agents
    ):
        return 0
    a2a = gw.openclaw_json("config", "get", "tools.agentToAgent", "--json")
    if not a2a or a2a.get("enabled") is not True:
        return 0
    allow = a2a.get("allow")
    return int(isinstance(allow, list) and (agent in allow or "*" in allow))


VOICE_SCRIPT = r"""
set -eu
d="$(mktemp -d)"
trap 'rm -rf "$d"' EXIT
ffmpeg -nostdin -loglevel error -f lavfi -i sine=frequency=440:duration=1 "$d/tone.wav"
XDG_CACHE_HOME="${XDG_CACHE_HOME:-/home/node/.cache}" whisper "$d/tone.wav" \
  --model base --language en --fp16 False --output_format txt --output_dir "$d" >/dev/null 2>&1
test -f "$d/tone.txt"
"""


def smoke_voice(gw: Gateway) -> int:
    rc, _ = gw.exec("sh", "-c", VOICE_SCRIPT, timeout=VOICE_TIMEOUT_S)
    return int(rc == 0)


# Runs inside the learn-mcp container with its own python: initialize, then
# tools/list (the server is stateless JSON, no session to carry) on its own
# port with its own bearer. Prints the tool count, nothing else.
LEARN_MCP_CLIENT = r"""
import json, os, sys, urllib.request
url = "http://127.0.0.1:%s/mcp" % os.environ.get("LEARN_MCP_PORT", "8099")
base = {"Authorization": "Bearer " + os.environ.get("LEARN_MCP_TOKEN", ""),
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream"}
def call(body):
    req = urllib.request.Request(url, json.dumps(body).encode(), base, method="POST")
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read().decode()
    return json.loads(raw) if raw.strip() else {}
call({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {},
    "clientInfo": {"name": "lifekit-capability-gauge", "version": "1"}}})
reply = call({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
print(len((reply.get("result") or {}).get("tools") or []))
"""


def learn_mcp_container(docker: str) -> tuple[str, bool] | None:
    """(id, running) of the learn-mcp service container, None when not deployed."""
    rc, out = run(
        [
            docker,
            "ps",
            "-a",
            "--filter",
            "label=com.docker.compose.project=learn-mcp",
            "--filter",
            "label=com.docker.compose.service=learn-mcp",
            "--filter",
            "label=com.docker.compose.oneoff=False",
            "--format",
            "{{.ID}} {{.State}}",
        ]
    )
    if rc != 0:
        raise DockerDown("docker ps failed")
    rows = [line.split() for line in out.splitlines() if line.strip()]
    if not rows:
        return None
    running = [r for r in rows if len(r) > 1 and r[1] == "running"]
    pick = (running or rows)[0]
    return pick[0], bool(running)


def smoke_learn_mcp(docker: str) -> int | None:
    found = learn_mcp_container(docker)
    if found is None:
        return None
    cid, running = found
    if not running:
        return 0
    rc, out = run(
        [docker, "exec", "-i", cid, "python", "-"],
        stdin=LEARN_MCP_CLIENT,
    )
    try:
        return int(rc == 0 and int(out.strip().splitlines()[-1]) > 0)
    except (ValueError, IndexError):
        return 0


def pc_rows(path: Path, now: float) -> dict[tuple[str, str], int]:
    """(capability, mechanism) -> 1|0 from the PC home's own report.

    The PC home reports in its home summary, as
    `capabilities: [{capability, mechanism, ok, checked_epoch}]`; the fleet
    publisher keeps the latest copy (pc-summary.json in its state directory).
    A missing file or field reports nothing (absent); a report older than
    CAPABILITY_PC_MAX_AGE reads 0, since the reporter stopped.
    """
    try:
        summary = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    items = summary.get("capabilities") if isinstance(summary, dict) else None
    out: dict[tuple[str, str], int] = {}
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        cap, mech = item.get("capability"), item.get("mechanism")
        checked = item.get("checked_epoch")
        if not isinstance(cap, str) or not isinstance(mech, str):
            continue
        fresh = (
            isinstance(checked, (int, float))
            and not isinstance(checked, bool)
            and now - checked <= PC_MAX_AGE_S
        )
        out[(cap, mech)] = int(fresh and item.get("ok") is True)
    return out


def write_smokes(source: str | None, repo: Path) -> list[dict] | None:
    """The actor smoke definitions; None when they cannot be read.

    From `source` (a JSON file) when given, else the checkout's own lint.
    """
    try:
        if source:
            defs = json.loads(Path(source).read_text())
        else:
            rc, out = run(
                [
                    sys.executable,
                    str(repo / "scripts/lint/actor-contracts.py"),
                    "--repo",
                    str(repo),
                    "--smokes",
                ]
            )
            if rc != 0:
                return None
            defs = json.loads(out)
    except (OSError, ValueError):
        return None
    if not isinstance(defs, list):
        return None
    return [
        d
        for d in defs
        if isinstance(d, dict)
        and d.get("class") in ("agent", "cron", "unit")
        and isinstance(d.get("agent"), str)
        and isinstance(d.get("mechanism"), str)
        and isinstance((d.get("refused") or {}).get("path"), str)
    ]


def write_row(d: dict) -> Row:
    return Row(f"write-contract-{d['class']}", d["agent"], d["mechanism"], "write")


# Stands for every write-contract row when the definitions cannot be read.
WRITE_UNREADABLE = Row("write-contract", "fleet", "actor-contracts", "write")


def smoke_write_gateway(gw: Gateway, d: dict) -> int:
    """1 when the declared write lands and the never-touched one is refused."""

    def probe(path: str) -> int:
        return gw.exec("sh", "-c", PROBE_SH, "sh", path)[0]

    allowed = (d.get("allowed") or {}).get("path")
    if isinstance(allowed, str) and probe(allowed) != LANDED:
        return 0
    return int(probe(d["refused"]["path"]) == REFUSED)


def unit_results(path: Path, now: float) -> dict | None:
    """{unit: {allowed, refused}} from the root runner; None when it left no file.

    A file with an error, or older than an hour, reads as {} (every unit row 0).
    """
    try:
        doc = json.loads(path.read_text())
    except OSError:
        return None
    except ValueError:
        return {}
    checked = doc.get("checked_epoch") if isinstance(doc, dict) else None
    if not isinstance(checked, (int, float)) or now - checked > UNIT_RESULTS_MAX_AGE_S:
        return {}
    units = doc.get("units")
    return units if isinstance(units, dict) else {}


def smoke_write_unit(results: dict, name: str) -> int:
    r = results.get(name)
    if not isinstance(r, dict):
        return 0
    return int(r.get("allowed") == LANDED and r.get("refused") == REFUSED)


# --- the pass ----------------------------------------------------------------


def probe_writes(
    gw: Gateway | None, defs: list[dict] | None, units: dict | None
) -> dict[Row, int]:
    """The write-contract rows: Row -> 1|0, unit rows absent without a results file."""
    if defs is None:
        return {WRITE_UNREADABLE: 0}
    results: dict[Row, int] = {}
    for d in defs:
        row = write_row(d)
        if d["class"] == "unit":
            if units is not None:
                results[row] = smoke_write_unit(units, d["agent"])
        else:
            results[row] = smoke_write_gateway(gw, d) if gw else 0
    return results


def probe_all(
    docker: str, gateway: str | None, pc_summary: Path, now: float
) -> dict[Row, int]:
    """Row -> 1|0 for every applicable probed row of REGISTER; rows left out are gaps."""
    results: dict[Row, int] = {}
    gw = Gateway(docker, gateway) if gateway else None
    configured = configured_mcp_servers(gw) if gw else None
    effective: dict[str, Effective | None] = {}
    pc = pc_rows(pc_summary, now)
    for row in REGISTER:
        if row.probe is None:
            continue
        if row.probe == "pc":
            if (row.capability, row.mechanism) in pc:
                results[row] = pc[(row.capability, row.mechanism)]
            continue
        if row.probe == "learn-mcp":
            value = smoke_learn_mcp(docker)
            if value is not None:
                results[row] = value
            continue
        if gw is None:
            results[row] = 0
            continue
        if row.probe == "mcp":
            if configured is not None and row.server not in configured:
                continue  # not configured on this box: a gap, not a defect
            if configured is None or not configured[row.server]:
                results[row] = 0
                continue
            if row.agent not in effective:
                effective[row.agent] = effective_mcp(gw, row.agent)
            value = smoke_mcp(effective[row.agent], row.server)
            if value is not None:
                results[row] = value
        elif row.probe == "browser":
            results[row] = smoke_browser(gw)
        elif row.probe == "a2a":
            results[row] = smoke_a2a(gw, row.agent)
        elif row.probe == "voice":
            results[row] = smoke_voice(gw)
    return results


def labels(row: Row) -> str:
    return (
        f'capability="{row.capability}",agent="{row.agent}",'
        f'mechanism="{row.mechanism}"'
    )


def render_prom(results: dict[Row, int], rows: tuple[Row, ...] = REGISTER) -> str:
    lines = [
        f"# HELP {DECLARED} A capability row of the register (scripts/capability-gauge); "
        f"a row with no {OK} series is a gap.",
        f"# TYPE {DECLARED} gauge",
    ]
    lines += sorted(f"{DECLARED}{{{labels(r)}}} 1" for r in rows)
    lines += [
        f"# HELP {OK} 1 when the capability's smoke passed, 0 when it failed (a defect); "
        "absent when it has no smoke or is not installed.",
        f"# TYPE {OK} gauge",
    ]
    lines += sorted(f"{OK}{{{labels(r)}}} {v}" for r, v in results.items())
    return "\n".join(lines) + "\n"


def write_atomic(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as out:
            out.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--textfile", required=True, help="node-exporter textfile directory"
    )
    parser.add_argument(
        "--gateway",
        default="",
        help="the production gateway's id; empty when none runs",
    )
    parser.add_argument(
        "--pc-summary",
        default=os.environ.get(
            "CAPABILITY_PC_SUMMARY",
            str(Path.home() / ".local/state/lifekit-fleet-publisher/pc-summary.json"),
        ),
        help="the fleet publisher's copy of the PC home summary",
    )
    parser.add_argument("--docker", default=os.environ.get("DOCKER", "docker"))
    parser.add_argument(
        "--write-smokes",
        default=os.environ.get("CAPABILITY_WRITE_SMOKES", ""),
        help="the actor smoke definitions as JSON; default: the checkout's "
        "actor-contracts.py --smokes",
    )
    parser.add_argument(
        "--unit-results",
        default=os.environ.get("CAPABILITY_UNIT_RESULTS", UNIT_RESULTS),
        help="the unit smokes' results, left by write_contract_units.py",
    )
    args = parser.parse_args(argv)
    now = time.time()
    defs = write_smokes(args.write_smokes or None, REPO)
    try:
        results = probe_all(
            args.docker, args.gateway or None, Path(args.pc_summary), now
        )
        writes = probe_writes(
            Gateway(args.docker, args.gateway) if args.gateway else None,
            defs,
            unit_results(Path(args.unit_results), now),
        )
    except DockerDown as exc:
        print(f"capability gauge: {exc}; not writing", file=sys.stderr)
        return 1
    rows = REGISTER + (
        tuple(write_row(d) for d in defs) if defs is not None else (WRITE_UNREADABLE,)
    )
    results.update(writes)
    write_atomic(Path(args.textfile) / PROM_NAME, render_prom(results, rows))
    bad = sorted(
        f"{r.capability}/{r.agent}" if r.probe == "write" else r.capability
        for r, v in results.items()
        if v == 0
    )
    print(
        f"capability gauge: {sum(results.values())}/{len(results)} ok"
        + (f", failing: {','.join(bad)}" if bad else ""),
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
