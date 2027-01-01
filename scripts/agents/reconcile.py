#!/usr/bin/env python3
"""Reconcile the OpenClaw agents with scripts/agents/manifest.yaml (issues 842, 913).

    reconcile.py --check [<agent> ...]
                                   compare every declared agent (or the named
                                   ones) with its live entry, workspace and exec
                                   allowlist, and agent-to-agent; the tool posture
                                   (profile, alsoAllow, deny, workspace-only files,
                                   exec mode) is `openclaw policy check`'s, against
                                   policy.jsonc; writes nothing
    reconcile.py apply [--no-check]
                                   install the repo-owned workspace files and
                                   dirs (of an agent with a live entry or a
                                   workspace), converge agent-to-agent,
                                   allowlist the declared exec paths (only on
                                   an entry that is the declared cap), converge
                                   the declared exec grants (add the missing
                                   ones, drop the rows they no longer declare),
                                   then check (unless --no-check)
    reconcile.py --list            print "<agent>\t<workspace>\t<model>\t<tools>\t<enabled>"
                                   per declared row, with no gateway

--check prints one line per declared agent, one for agent-to-agent and one for
global-tools (the live tools.profile and tools.allow against
scripts/agent-canary/global-tools.json), then a summary line. Exit codes: 0 everything
agrees; 1 drift (an entry that is missing, retired but live, or differs from its row or
its tools file; a workspace file that differs from git; an exec allowlist that is not
exactly the declared one, or one missing a declared grant or holding a row no grant
declares that is not the owner's allow-always; a binding on an unbound agent; an
agent-to-agent allow list or send that differs from the declarations; a live
tools.profile or tools.allow that differs from the canaries' copy, which apply never
writes: it is host state); 2 bad usage or a bad manifest (among them a tools file with
neither a tool cap, tools.allow, nor tools.fs.workspaceOnly true, and an exec grant on a
file outside the workspace of an agent whose file tools are not confined to it); 3 the
check could not run (no gateway, two matched, a read failed; apply then writes nothing
when two matched); 5 (with agent names only) a named agent has no live entry, so it is
not installed on this box: callers that move a job onto it (scripts/ensure-doc-door.sh)
leave the job where it is. apply exits 4 when an install step failed (what it could
install stays installed), else as --check.

The entries are read with `openclaw config get agents.entries --json`, the roster with
`openclaw agents list --json --bindings` and the exec allowlists with `openclaw
approvals get --json`, inside the gateway container that scripts/lib/openclaw-gateway.sh
picks. An entry is host state: apply writes only each live agent's
tools.agentToAgent.send, the global tools.agentToAgent.allow, tools.fs.workspaceOnly of
an agent whose tools file ships it (every agent but the reader), each tools.deny entry a
tools file ships that the live entry lacks (it adds, never removes: a deny a tools file
drops stays live and is drift until an operator removes it; never on an entry whose
tools file ships tools.allow, the reader's cap, which the operator applies whole), and,
for an agent with exec_grants or one that asks on exec with none, its allowlist (the
missing grants added, rows no grant declares removed, the owner's allow-always rows
kept) and then its tools.exec. Workspace files are compared and written on the host,
under OPENCLAW_CONFIG_DIR, the gateway state dir the container mounts.

deploy-openclaw.sh runs --check on every deploy (scripts/check-agent-declarations.sh); the
deploy's OpenClaw phase runs `apply --no-check` first, through scripts/ensure-agents.sh,
which stamps the install (docs/runbook.md, "Agent declarations check").

Environment: OPENCLAW_CONFIG_DIR (default /srv/openclaw/config), DOCKER (the
docker binary), AGENTS_MANIFEST (another manifest, for tests).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
MANIFEST = Path(
    os.environ.get("AGENTS_MANIFEST") or REPO / "scripts/agents/manifest.yaml"
)
DEFS = REPO / "defaults/agents"
CONTAINER_STATE = "/home/node/.openclaw"
GLOBAL_TOOLS = REPO / "scripts/agent-canary/global-tools.json"
# the file OpenClaw's Policy plugin checks
POLICY = REPO / "scripts/agents/policy.jsonc"
POLICY_HOST = "policy.jsonc"  # its copy in the state dir, which the gateway mounts
POLICY_OWNER = "kit"  # `openclaw policy check` wants an owner for a multi-agent roster
# The tool posture the Policy plugin checks (policy.jsonc): --check leaves these to it,
# except where its rules cannot say the same (residual_entry, deny_extra).
POLICY_KEYS = {"profile", "alsoAllow", "fs", "exec", "deny"}
RUNBOOK = 'docs/runbook.md, "Agent declarations check"'
CONTRACT_MODE = "0644"
NOT_INSTALLED = 5

ROW_KEYS = {
    "name",
    "enabled",
    "workspace",
    "model",
    "tools",
    "contract",
    "dirs",
    "exec_allowlist",
    "exec_grants",
    "unbound",
}
REQUIRED = {"name", "enabled", "workspace", "model", "tools"}
# Identity text in a tools file: shipped for the operator patch, not compared.
NOT_COMPARED = {"name", "description"}
NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")
MODE = re.compile(r"0[0-7]{3}")
LIST_MODES = ("allowlist", "ask", "auto")  # tools.exec modes that read the allowlist
# The only failures of `config get` that mean "not set" (OpenClaw 2026.11.4+);
# any other failure is an error, never an absent entry.
ABSENT = re.compile(r"not found|valid but unset", re.I)
# The shared persona blocks scripts/ensure-dev-problem-block.sh splices into a
# SOUL.md: not part of the git contract.
BLOCK = re.compile(
    r"<!-- lifekit:([a-z0-9-]+):begin -->.*?<!-- lifekit:\1:end -->", re.S
)


class Unavailable(Exception):
    """The check cannot run: exit 3."""


class GatewayRefused(Unavailable):
    """The gateway lookup refused (e.g. two matching containers): apply stops too."""


class BadManifest(Exception):
    """The manifest is wrong: exit 2."""


# --- the manifest -----------------------------------------------------------


def _relpath(where: str, p) -> str:
    if not isinstance(p, str) or not p or p.startswith("/") or ".." in p.split("/"):
        raise BadManifest(f"{where}: {p!r} is not a relative path")
    return p


def shipped(tools: dict, name: str) -> dict:
    """The entry a tools file ships for agent name."""
    entry = ((tools.get("agents") or {}).get("entries") or {}).get(name)
    return entry if isinstance(entry, dict) else {}


def send_of(entry: dict):
    return ((entry.get("tools") or {}).get("agentToAgent") or {}).get("send")


def fs_only_of(entry: dict):
    return ((entry.get("tools") or {}).get("fs") or {}).get("workspaceOnly")


def deny_of(entry: dict) -> list:
    return list((entry.get("tools") or {}).get("deny") or [])


# A path an argPattern names literally: regex-escaped dots, up to the first
# character a path here never holds (a URL's // is not one). An unescaped dot
# ends it early, which only makes the path read as outside the workspace (the
# safe side).
ARG_PATH = re.compile(r"(?<![\w.\\/~:-])/(?:[\w~-]|\\\.)(?:[\w~-]|\\\.|/)*")


def granted_paths(row: dict) -> list[str]:
    """Each absolute path the row's exec grants and allowlist name: what runs, or is
    read, without asking."""
    paths = list(row.get("exec_allowlist") or [])
    for g in row.get("exec_grants") or []:
        if g["pattern"].startswith("/"):
            paths.append(g["pattern"])
        paths += [
            m.replace("\\.", ".") for m in ARG_PATH.findall(g.get("argPattern", ""))
        ]
    return paths


def _check_row(path: Path, row) -> dict:
    name = row.get("name") if isinstance(row, dict) else None
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise BadManifest(f"{path}: an agent has no valid name ({name!r})")
    where = f"{path}: {name}"
    if unknown := set(row) - ROW_KEYS:
        raise BadManifest(f"{where}: unknown keys {sorted(unknown)}")
    if missing := REQUIRED - set(row):
        raise BadManifest(f"{where}: missing {sorted(missing)}")
    if not isinstance(row["enabled"], bool):
        raise BadManifest(f"{where}: enabled wants true or false")
    for key in ("workspace", "model"):
        if not isinstance(row[key], str) or not row[key]:
            raise BadManifest(f"{where}: {key} wants a string")
    if not row["workspace"].startswith(CONTAINER_STATE + "/"):
        raise BadManifest(f"{where}: workspace wants a path under {CONTAINER_STATE}/")
    _relpath(where, row["workspace"][len(CONTAINER_STATE) + 1 :])
    want_tools = f"defaults/agents/{name}/agent.json"
    if row["tools"] != want_tools:
        raise BadManifest(f"{where}: tools wants {want_tools}")
    try:
        tools = json.loads((REPO / row["tools"]).read_text())
    except (OSError, ValueError) as e:
        raise BadManifest(f"{where}: cannot read {row['tools']}: {e}") from e
    entry = shipped(tools, name) if isinstance(tools, dict) else {}
    if not entry:
        raise BadManifest(f"{where}: {row['tools']} ships no agents.entries.{name}")
    send = send_of(entry)
    if not isinstance(send, list) or not all(isinstance(s, str) for s in send):
        raise BadManifest(
            f"{where}: {row['tools']} ships no tools.agentToAgent.send list; "
            "every agent states whom it may message"
        )
    for key in ("workspace", "model"):
        if key in entry and entry[key] != row[key]:
            raise BadManifest(
                f"{where}: {row['tools']} ships {key} {entry[key]!r}, the row {row[key]!r}"
            )
    contract = row.get("contract") or []
    if not isinstance(contract, list):
        raise BadManifest(f"{where}: contract wants a list of files")
    for f in contract:
        if not (DEFS / name / "workspace" / _relpath(where, f)).is_file():
            raise BadManifest(
                f"{where}: {f} is not in defaults/agents/{name}/workspace/"
            )
    dirs = row.get("dirs") or {}
    if not isinstance(dirs, dict):
        raise BadManifest(f"{where}: dirs wants {{<dir>: <mode>}}")
    for d, mode in dirs.items():
        _relpath(where, d)
        if not MODE.fullmatch(str(mode)):
            raise BadManifest(f"{where}: {d}: mode {mode!r}, want a string like 0750")
    allow = row.get("exec_allowlist")
    if allow is not None and (
        not isinstance(allow, list)
        or not allow
        or not all(isinstance(p, str) and p.startswith("/") for p in allow)
    ):
        raise BadManifest(f"{where}: exec_allowlist wants a list of absolute paths")
    grants = row.get("exec_grants")
    reads = ((entry.get("tools") or {}).get("exec") or {}).get("mode") in LIST_MODES
    if grants is not None:
        if "exec_allowlist" in row:
            raise BadManifest(
                f"{where}: exec_allowlist (exactly these) and exec_grants (at least these) exclude each other"
            )
        if (
            not isinstance(grants, list)
            or not grants
            or not all(
                isinstance(g, dict)
                and set(g) <= {"pattern", "argPattern"}
                and isinstance(g.get("pattern"), str)
                and g["pattern"]
                and isinstance(g.get("argPattern", ""), str)
                for g in grants
            )
        ):
            raise BadManifest(
                f"{where}: exec_grants wants a list of {{pattern, argPattern?}}"
            )
        for g in grants:
            try:
                re.compile(g.get("argPattern", ""))
            except re.error as e:
                raise BadManifest(f"{where}: exec_grants {g['pattern']}: {e}") from e
        if not reads:
            raise BadManifest(
                f"{where}: exec_grants without a tools.exec.mode that reads the allowlist "
                f"in {row['tools']}"
            )
    # Unconfined, a profile's file tools open the gateway config and state-dir scripts.
    capped = "allow" in (entry.get("tools") or {})
    if row["enabled"] and not capped and fs_only_of(entry) is not True:
        raise BadManifest(
            f"{where}: {row['tools']} ships neither a tool cap (tools.allow) nor "
            "tools.fs.workspaceOnly true: its file tools reach files outside its workspace"
        )
    outside = [
        p for p in granted_paths(row) if not p.startswith(row["workspace"] + "/")
    ]
    # Ask-on-a-miss holds only while the agent cannot rewrite what its grants run.
    if outside and fs_only_of(entry) is not True:
        raise BadManifest(
            f"{where}: exec grants name {outside[0]}, outside the agent's workspace, "
            f"and {row['tools']} ships no tools.fs.workspaceOnly true: its file tools "
            "could rewrite what runs unasked"
        )
    if "unbound" in row and not isinstance(row["unbound"], bool):
        raise BadManifest(f"{where}: unbound wants true or false")
    # No exec_grants reads as none, so a reverted last grant comes off live too.
    none = {"exec_grants": []} if grants is None and allow is None and reads else {}
    return {**row, **none, "entry": entry}


def load_manifest(path: Path = MANIFEST) -> list[dict]:
    try:
        data = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as e:
        raise BadManifest(f"cannot read {path}: {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("agents"), list):
        raise BadManifest(f"{path}: want a mapping with an agents list")
    rows, seen = [], set()
    for raw in data["agents"]:
        row = _check_row(path, raw)
        if row["name"] in seen:
            raise BadManifest(f"{path}: {row['name']} is declared twice")
        seen.add(row["name"])
        rows.append(row)
    # An agent definition in git is a declared agent: a new one cannot sit
    # outside agent-to-agent unnoticed.
    defined = {f.parent.name for f in DEFS.glob("*/agent.json")}
    if undeclared := defined - seen:
        raise BadManifest(
            f"{path}: defaults/agents/{{{','.join(sorted(undeclared))}}}/agent.json "
            "has no row: declare the agent here"
        )
    return rows


def a2a_allow(rows: list[dict]) -> list[str]:
    """The global allow list: every enabled agent that may message someone."""
    return sorted(r["name"] for r in rows if r["enabled"] and send_of(r["entry"]))


def isolated(rows: list[dict]) -> list[str]:
    """The agents nothing may reach: they ship send []."""
    return sorted(r["name"] for r in rows if send_of(r["entry"]) == [])


# --- where an agent lives ---------------------------------------------------


def state_dir() -> Path:
    return Path(os.environ.get("OPENCLAW_CONFIG_DIR") or "/srv/openclaw/config")


def host_workspace(row: dict) -> Path:
    return state_dir() / row["workspace"][len(CONTAINER_STATE) + 1 :]


def mode_of(path: Path) -> str:
    return f"0{path.stat().st_mode & 0o777:o}"


def without_blocks(text: str) -> str:
    return BLOCK.sub("", text).rstrip()


def contract_same(have: Path, src: Path) -> bool:
    """The live file is the git one; in SOUL.md, its shared persona blocks aside."""
    if have.name == "SOUL.md":
        return without_blocks(have.read_text(encoding="utf-8")) == without_blocks(
            src.read_text(encoding="utf-8")
        )
    return have.read_bytes() == src.read_bytes()


def file_drift(row: dict) -> list[str]:
    ws = host_workspace(row)
    if not ws.is_dir():
        return [f"no workspace at {ws}"]
    drift = []
    for f in row.get("contract") or []:
        have, src = ws / f, DEFS / row["name"] / "workspace" / f
        if not have.is_file():
            drift.append(f"{f} missing")
        elif not contract_same(have, src):
            drift.append(f"{f} differs from git")
        elif mode_of(have) != CONTRACT_MODE:
            drift.append(f"{f} mode {mode_of(have)}, want {CONTRACT_MODE}")
    for d, mode in (row.get("dirs") or {}).items():
        have = ws / d
        if not have.is_dir():
            drift.append(f"{d}/ missing")
        elif mode_of(have) != mode:
            drift.append(f"{d}/ mode {mode_of(have)}, want {mode}")
    return drift


# --- the gateway ------------------------------------------------------------


def docker() -> str:
    return os.environ.get("DOCKER", "docker")


def gateway_id() -> str:
    lib = REPO / "scripts/lib/openclaw-gateway.sh"
    r = subprocess.run(
        ["bash", "-c", 'source "$1" && openclaw_gateway_id', "_", str(lib)],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        raise GatewayRefused(
            r.stderr.strip() or "cannot pick the openclaw-gateway container"
        )
    if not r.stdout.strip():
        raise Unavailable("no openclaw-gateway container is running")
    return r.stdout.strip()


def gw_exec(
    gw: str, argv: list[str], stdin: str | None = None, timeout: int = 180
) -> subprocess.CompletedProcess:
    cmd = [docker(), "exec", *(["-i"] if stdin is not None else []), gw, *argv]
    return subprocess.run(
        cmd, input=stdin, capture_output=True, text=True, timeout=timeout
    )


def pick_json(out: str, kind: type, key: str | None = None):
    """The first JSON value of kind (carrying key): the CLI may print log lines too."""
    dec = json.JSONDecoder()
    for i, ch in enumerate(out):
        if ch not in "{[":
            continue
        try:
            obj, _ = dec.raw_decode(out, i)
        except ValueError:
            continue
        if isinstance(obj, kind) and (key is None or key in obj):
            return obj
    return None


def config_get(gw: str, path: str, kind: type):
    """The live value at path, None when unset; Unavailable when the read fails."""
    try:
        r = gw_exec(gw, ["openclaw", "config", "get", path, "--json"])
    except subprocess.TimeoutExpired as e:
        raise Unavailable(f"reading {path} timed out") from e
    out = r.stdout + r.stderr
    if r.returncode != 0:
        if ABSENT.search(out):
            return None
        raise Unavailable(f"could not read {path}: {out.strip()[-200:]}")
    if kind is bool:
        return r.stdout.strip().strip('"').lower().endswith("true")
    value = pick_json(r.stdout, kind)
    if value is None:
        raise Unavailable(f"could not read {path}: {out.strip()[-200:]}")
    return value


class Live:
    """What the gateway holds, read once."""

    def __init__(self, gw: str):
        self.gw = gw
        self.tools = config_get(gw, "tools", dict) or {}
        self.entries = config_get(gw, "agents.entries", dict) or {}
        self.a2a_on = bool(config_get(gw, "tools.agentToAgent.enabled", bool))
        self.allow = config_get(gw, "tools.agentToAgent.allow", list)
        try:
            r = gw_exec(gw, ["openclaw", "agents", "list", "--json", "--bindings"])
        except subprocess.TimeoutExpired as e:
            raise Unavailable("the agents list timed out") from e
        roster = pick_json(r.stdout, list) if r.returncode == 0 else None
        if roster is None:
            why = (r.stderr.strip() or r.stdout.strip())[-200:]
            raise Unavailable(f"no agents list (exit {r.returncode}: {why})")
        self.roster = {a["id"]: a for a in roster if isinstance(a, dict) and "id" in a}
        self._approvals = None

    def approvals(self) -> dict:
        if self._approvals is None:
            try:
                r = gw_exec(self.gw, ["openclaw", "approvals", "get", "--json"])
            except subprocess.TimeoutExpired as e:
                raise Unavailable("the approvals read timed out") from e
            got = pick_json(r.stdout, dict, "file") if r.returncode == 0 else None
            if got is None:
                raise Unavailable(f"no approvals (exit {r.returncode})")
            self._approvals = got.get("file") or {}
        return self._approvals

    def allow_rows(self, agent: str) -> list[dict]:
        rows = ((self.approvals().get("agents") or {}).get(agent) or {}).get(
            "allowlist"
        ) or []
        return [r for r in rows if isinstance(r, dict)]

    def exec_allowlist(self, agent: str) -> list[str]:
        return sorted(str(r.get("pattern")) for r in self.allow_rows(agent))

    def missing_grants(self, agent: str, grants: list[dict]) -> list[dict]:
        have = {(r.get("pattern"), r.get("argPattern")) for r in self.allow_rows(agent)}
        return [g for g in grants if (g["pattern"], g.get("argPattern")) not in have]

    def undeclared_grants(self, agent: str, grants: list[dict]) -> list[dict]:
        """Live rows that neither the grants nor an owner's approval account for.
        OpenClaw stamps the rows allow-always writes with source "allow-always"
        (its store admits no other source) and leaves manual rows, which apply
        writes, without one; so a row without a source that no grant declares is
        one a removed or reverted grant left behind."""
        want = {(g["pattern"], g.get("argPattern")) for g in grants}
        return [
            r
            for r in self.allow_rows(agent)
            if not r.get("source")
            and (r.get("pattern"), r.get("argPattern")) not in want
        ]


# --- the check --------------------------------------------------------------


def _norm(v):
    return sorted(v, key=json.dumps) if isinstance(v, list) else v


def entry_drift(want: dict, live: dict, at: str = "") -> list[str]:
    """Each key the tools file ships that live does not hold the same."""
    drift = []
    for k, w in want.items():
        if not at and k in NOT_COMPARED | {"workspace", "model"}:
            continue
        h = live.get(k) if isinstance(live, dict) else None
        if isinstance(w, dict):
            drift += entry_drift(w, h if isinstance(h, dict) else {}, f"{at}{k}.")
        elif _norm(w) != _norm(h):
            drift.append(f"{at}{k}={json.dumps(h)}, shipped {json.dumps(w)}")
    return drift


def grant_list(rows: list[dict]) -> str:
    """Pattern and argPattern only: a live row's lastUsedCommand can hold what
    the agent ran, and this text reaches the deploy log."""
    return ", ".join(
        f"{r.get('pattern')} {r.get('argPattern') or ''}".strip() for r in rows
    )


def model_of(entry: dict):
    m = entry.get("model")
    return m.get("primary") if isinstance(m, dict) else m


def residual_entry(entry: dict) -> dict:
    """The entry without the tool posture the Policy plugin checks; its deny list
    is left to deny_extra, which the policy rules cannot say."""
    tools = (entry.get("tools") or {}).items()
    return {**entry, "tools": {k: v for k, v in tools if k not in POLICY_KEYS}}


def deny_extra(row: dict, entry: dict) -> list[str]:
    """Deny entries the live entry holds that the tools file does not ship. A deny the
    file ships and the entry lacks is the policy's (tools.denyTools), not this."""
    if "deny" not in (row["entry"].get("tools") or {}):
        return []
    extra = [d for d in deny_of(entry) if d not in deny_of(row["entry"])]
    return [f"tools.deny {extra}, which the tools file does not ship"] if extra else []


def cap_drift(row: dict, live: Live, policy_checks: bool = False) -> list[str]:
    """How a live entry's tool cap and bindings differ from the declared ones:
    apply grants a declared exec command only when this is empty. With policy_checks
    (the --check path), the tool posture the Policy plugin checks is left to it."""
    name, entry = row["name"], live.entries[row["name"]]
    if policy_checks:
        drift = entry_drift(residual_entry(row["entry"]), entry)
        drift += deny_extra(row, entry)
    else:
        drift = entry_drift(row["entry"], entry)
    if (
        "allow" in (row["entry"].get("tools") or {})
        and (entry.get("tools") or {}).get("profile") is not None
    ):
        drift.append("tools.profile is set: the cap is allow + deny, with no profile")
    listed = live.roster.get(name)
    if row.get("unbound") and listed and listed.get("bindings"):
        drift.append(
            f"{listed['bindings']} channel binding(s), want none "
            f"(openclaw agents unbind --agent {name} --all)"
        )
    return drift


def agent_drift(
    row: dict, live: Live, policy: list[str] = ()
) -> tuple[list[str], bool]:
    """Drift for one row, and whether its entry is live. policy: the Policy plugin's
    findings for this agent (policy_by_agent)."""
    name, entry = row["name"], live.entries.get(row["name"])
    if not row["enabled"]:
        if entry is not None or name in live.roster:
            return [f"retired, but live: openclaw agents delete {name}"], True
        return [], False
    if not isinstance(entry, dict):
        return [
            f"no live entry: apply {row['tools']} (operator step, {RUNBOOK})"
        ], False
    drift = []
    listed = live.roster.get(name)
    if listed is None:
        drift.append("in the config but not in `openclaw agents list`")
    elif listed.get("workspace") != row["workspace"]:
        drift.append(
            f"workspace {listed.get('workspace')!r}, want {row['workspace']!r}"
        )
    if model_of(entry) != row["model"]:
        drift.append(f"model {model_of(entry)!r}, want {row['model']!r}")
    drift += cap_drift(row, live, policy_checks=True)
    drift += list(policy)
    if "exec_allowlist" in row:
        have, want = live.exec_allowlist(name), sorted(row["exec_allowlist"])
        if have != want:
            extra = [p for p in have if p not in want]
            drift.append(
                f"exec allowlist {have}, want exactly {want}"
                + (
                    f" (openclaw approvals allowlist remove --agent {name} <pattern> "
                    f"for {', '.join(extra)})"
                    if extra
                    else ""
                )
            )
    if row.get("exec_grants") is not None:
        if missing := live.missing_grants(name, row["exec_grants"]):
            drift.append("exec grants missing: " + grant_list(missing))
        if stale := live.undeclared_grants(name, row["exec_grants"]):
            drift.append(
                "exec grants no longer declared: "
                + grant_list(stale)
                + " (scripts/ensure-agents.sh removes them)"
            )
    drift += file_drift(row)
    return drift, True


def a2a_drift(rows: list[dict], live: Live) -> list[str]:
    if not live.a2a_on:
        return []
    allow, want = live.allow, a2a_allow(rows)
    if not isinstance(allow, list) or not allow:
        return [
            "tools.agentToAgent.enabled is true with no allow list: every agent "
            f"is reachable; want {want}"
        ]
    shut = isolated(rows)
    if any(a in shut or a == "*" or a.endswith("*") for a in allow):
        return [f"tools.agentToAgent.allow {allow} reaches {', '.join(shut)}"]
    if sorted(allow) != want:
        return [f"tools.agentToAgent.allow {sorted(allow)}, want {want}"]
    return []


def global_tools_drift(live: Live) -> list[str]:
    """The global tools.profile and tools.allow are host state every agent's tools are
    cut from; the agent canary proves each cap against scripts/agent-canary/global-tools.json,
    so a live list that differs means the canary proves a list nobody runs."""
    want = json.loads(GLOBAL_TOOLS.read_text())
    drift = []
    if live.tools.get("profile") != want["profile"]:
        drift.append(
            f"tools.profile {live.tools.get('profile')!r}, want {want['profile']!r}"
        )
    have = live.tools.get("allow")
    if not isinstance(have, list) or sorted(have) != sorted(want["allow"]):
        have = have if isinstance(have, list) else []
        extra, gone = (
            sorted(set(have) - set(want["allow"])),
            sorted(set(want["allow"]) - set(have)),
        )
        drift.append(
            f"tools.allow differs from {GLOBAL_TOOLS.relative_to(REPO)}: extra {extra}, missing {gone}"
            " (refresh the file once the canaries pass on the new list)"
        )
    return drift


def policy_findings(live: Live) -> list[dict]:
    """OpenClaw's Policy plugin over the live config (`openclaw policy check`, which
    reads and writes nothing); Unavailable when it does not answer, as when the
    plugin is not in plugins.allow."""
    try:
        r = gw_exec(
            live.gw, ["openclaw", "policy", "check", "--agent", POLICY_OWNER, "--json"]
        )
    except subprocess.TimeoutExpired as e:
        raise Unavailable("the policy check timed out") from e
    got = pick_json(r.stdout, dict, "findings")
    if got is None:
        why = (r.stderr.strip() or r.stdout.strip())[-200:]
        raise Unavailable(f"no policy check answer (exit {r.returncode}: {why})")
    return got["findings"] or []


def policy_by_agent(findings: list[dict]) -> dict[str, list[str]]:
    """Each finding on its agent's row (its ocPath names the entry); one that names no
    entry is the policy row's."""
    by: dict[str, list[str]] = {}
    for f in findings:
        m = re.search(r"/agents/entries/([a-z0-9_-]+)/", str(f.get("ocPath") or ""))
        by.setdefault(m.group(1) if m else "policy", []).append(
            f"{f.get('checkId')}: {f.get('message')}"
        )
    return by


def policy_file_drift() -> list[str]:
    have = state_dir() / POLICY_HOST
    if not have.is_file():
        return [f"{POLICY_HOST} missing (ensure-agents.sh installs it)"]
    if have.read_bytes() != POLICY.read_bytes():
        return [f"{POLICY_HOST} differs from scripts/agents/policy.jsonc"]
    return []


def check(
    rows: list[dict],
    live: Live,
    every: list[dict],
    policy: dict[str, list[str]] | None = None,
) -> tuple[list[tuple[str, str, str]], list[str]]:
    """Table lines for rows, and those with no live entry; agent-to-agent is
    about every declared agent, whichever rows are checked. policy: the Policy
    plugin's findings by row (policy_by_agent)."""
    policy = policy or {}
    lines, absent = [], []
    for row in rows:
        drift, installed = agent_drift(row, live, policy.get(row["name"], []))
        if row["enabled"] and not installed:
            absent.append(row["name"])
        ok = "live, as declared" if row["enabled"] else "retired"
        lines.append((row["name"], "drift" if drift else "ok", "; ".join(drift) or ok))
    drift = a2a_drift(every, live)
    ok = (
        f"allow {a2a_allow(every)}"
        if live.a2a_on
        else "off: no agent can message another"
    )
    lines.append(("agent-to-agent", "drift" if drift else "ok", "; ".join(drift) or ok))
    drift = global_tools_drift(live)
    lines.append(
        (
            "global-tools",
            "drift" if drift else "ok",
            "; ".join(drift)
            or "tools.profile and tools.allow as the canaries prove them",
        )
    )
    drift = policy_file_drift() + policy.get("policy", [])
    lines.append(
        (
            "policy",
            "drift" if drift else "ok",
            "; ".join(drift) or "policy.jsonc as git, and no finding outside an agent",
        )
    )
    return lines, absent


def print_table(lines: list[tuple[str, str, str]]) -> int:
    for name, state, detail in lines:
        print(f"{name:<16} {state:<6} {detail}")
    bad = sum(1 for _, state, _ in lines if state != "ok")
    if bad:
        print(
            f"{bad} agent declaration(s) do not match live (scripts/agents/manifest.yaml)"
        )
        return 1
    print(f"all {len(lines)} agent declarations match live")
    return 0


def cmd_check(all_rows: list[dict], names: list[str] | None = None) -> int:
    rows = all_rows
    if names:
        known = {r["name"]: r for r in all_rows}
        if unknown := [n for n in names if n not in known]:
            print(f"not declared: {', '.join(unknown)}", file=sys.stderr)
            return 2
        rows = [known[n] for n in names]
    live = Live(gateway_id())
    lines, absent = check(rows, live, all_rows, policy_by_agent(policy_findings(live)))
    rc = print_table(lines)
    if names and absent:
        print(f"not installed on this box: {', '.join(absent)} ({RUNBOOK})")
        return NOT_INSTALLED
    return rc


# --- apply ------------------------------------------------------------------


def write_file(dest: Path, data: bytes, mode: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, int(mode, 8))
        os.replace(tmp, dest)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def install_files(row: dict) -> list[str]:
    """Write the contract files and dirs into the workspace; the failures."""
    ws, name, changed, failed = host_workspace(row), row["name"], [], []
    for f in row.get("contract") or []:
        have, src = ws / f, DEFS / name / "workspace" / f
        if have.is_file() and contract_same(have, src):
            if mode_of(have) != CONTRACT_MODE:
                os.chmod(have, int(CONTRACT_MODE, 8))
                changed.append(f"{f} mode")
            continue
        write_file(have, src.read_bytes(), CONTRACT_MODE)
        changed.append(f)
    for d, mode in (row.get("dirs") or {}).items():
        have = ws / d
        if not have.is_dir() or mode_of(have) != mode:
            have.mkdir(parents=True, exist_ok=True)
            os.chmod(have, int(mode, 8))
            changed.append(f"{d}/")
    if "SOUL.md" in changed:
        # The copy just replaced SOUL.md: put the shared persona blocks back.
        r = subprocess.run(
            ["bash", str(REPO / "scripts/ensure-dev-problem-block.sh"), name],
            capture_output=True,
            text=True,
        )
        print("\n".join(f"  {ln}" for ln in (r.stdout + r.stderr).strip().splitlines()))
        if r.returncode != 0:
            failed.append("shared persona blocks not restored into SOUL.md (above)")
    print(
        f"{name} -> {ws}: "
        + (f"updated {', '.join(changed)}" if changed else "in place")
    )
    return failed


def install_policy() -> list[str]:
    """Copy policy.jsonc into the state dir the gateway mounts; the failures."""
    dest = state_dir() / POLICY_HOST
    src = POLICY.read_bytes()
    if dest.is_file() and dest.read_bytes() == src and mode_of(dest) == CONTRACT_MODE:
        return []
    try:
        write_file(dest, src, CONTRACT_MODE)
    except OSError as e:
        return [f"{POLICY_HOST}: install: {e}"]
    print(f"{POLICY_HOST} -> {dest}: updated")
    return []


def a2a_patch(rows: list[dict], live: Live) -> dict:
    """The config patch for each live agent's send and, when on, the allow list;
    also tools.fs.workspaceOnly for an agent whose tools file ships it (every agent
    without a tool cap keeps its file tools in its workspace, issue 1096), and the
    tools.deny entries a tools file ships that its live entry lacks (every agent but
    Kit denies the calendar writer and Gmail send). A deny list is
    patched whole, as the live one plus the missing entries: a patch replaces arrays,
    and apply only narrows. An entry whose tools file ships tools.allow is a cap the
    operator applies whole after its canary, so a deny missing there stays drift and
    keeps its command ungranted (gateway_steps)."""
    patch = {}
    sends = {
        r["name"]: send_of(r["entry"])
        for r in rows
        if r["enabled"]
        and isinstance(live.entries.get(r["name"]), dict)
        and _norm(send_of(live.entries[r["name"]])) != _norm(send_of(r["entry"]))
    }
    if sends:
        patch["agents"] = {
            "entries": {
                n: {"tools": {"agentToAgent": {"send": s}}} for n, s in sends.items()
            }
        }
    for r in rows:
        want_fs = fs_only_of(r["entry"])
        live_entry = live.entries.get(r["name"])
        if (
            r["enabled"]
            and want_fs is not None
            and isinstance(live_entry, dict)
            and fs_only_of(live_entry) != want_fs
        ):
            tools = (
                patch.setdefault("agents", {"entries": {}})["entries"]
                .setdefault(r["name"], {})
                .setdefault("tools", {})
            )
            tools["fs"] = {"workspaceOnly": want_fs}
    for r in rows:
        live_entry = live.entries.get(r["name"])
        if (
            not r["enabled"]
            or not isinstance(live_entry, dict)
            or "allow" in (r["entry"].get("tools") or {})
        ):
            continue
        have = deny_of(live_entry)
        if missing := [d for d in deny_of(r["entry"]) if d not in have]:
            tools = (
                patch.setdefault("agents", {"entries": {}})["entries"]
                .setdefault(r["name"], {})
                .setdefault("tools", {})
            )
            tools["deny"] = have + missing
    want = a2a_allow(rows)
    if live.a2a_on and (not isinstance(live.allow, list) or sorted(live.allow) != want):
        patch["tools"] = {"agentToAgent": {"allow": want}}
    return patch


def exec_grant_steps(rows: list[dict], gw: str, live: Live) -> list[str]:
    """Add each declared grant an agent lacks and drop each row no grant declares
    any more, then set its tools.exec policy, in that order: an agent that asks on
    a miss before its scheduled commands are allowlisted would have every cron
    run denied (no chat receives an automation's approval)."""
    failed = []
    for row in rows:
        grants, name = row.get("exec_grants"), row["name"]
        if not row["enabled"] or grants is None:
            continue
        entry = live.entries.get(name)
        if not isinstance(entry, dict):
            print(
                f"{name}: no live entry, no exec grants (apply {row['tools']}: {RUNBOOK})"
            )
            continue
        missing = live.missing_grants(name, grants)
        stale = live.undeclared_grants(name, grants)
        if missing or stale:
            doc = json.loads(json.dumps(live.approvals()))
            doc.pop("socket", None)  # the client's own path, never policy
            agent = doc.setdefault("agents", {}).setdefault(name, {})
            # One write for both: `approvals set` replaces the whole document,
            # so an allow-always the owner gives between a read and its write is
            # lost; each extra write is one more such window.
            agent["allowlist"] = [
                r for r in agent.get("allowlist") or [] if r not in stale
            ] + [dict(g) for g in missing]
            r = gw_exec(
                gw,
                ["openclaw", "approvals", "set", "--gateway", "--stdin"],
                stdin=json.dumps(doc),
            )
            if r.returncode != 0:
                failed.append(
                    f"{name}: exec grants not set: "
                    + (r.stderr.strip() or r.stdout.strip())[-200:]
                )
                continue
            live._approvals = None
            if missing:
                print(f"{name}: exec grants added: {json.dumps(missing)}")
            if stale:
                print(f"{name}: exec grants removed: {grant_list(stale)}")
        want = row["entry"]["tools"]["exec"]
        if entry_drift({"tools": {"exec": want}}, entry, "agents.entries."):
            r = gw_exec(
                gw,
                ["openclaw", "config", "patch", "--stdin"],
                stdin=json.dumps(
                    {"agents": {"entries": {name: {"tools": {"exec": want}}}}}
                ),
            )
            if r.returncode != 0:
                failed.append(
                    f"{name}: tools.exec not set: "
                    + (r.stderr.strip() or r.stdout.strip())[-200:]
                )
                continue
            exec_live = entry.setdefault("tools", {}).setdefault("exec", {})
            exec_live.update(want)
            print(f"{name}: tools.exec converged: {json.dumps(want)}")
    return failed


def gateway_steps(rows: list[dict], gw: str, live: Live) -> list[str]:
    failed = []
    # Agent-to-agent first: a send it converges is then no reason to refuse below.
    if patch := a2a_patch(rows, live):
        r = gw_exec(
            gw, ["openclaw", "config", "patch", "--stdin"], stdin=json.dumps(patch)
        )
        if r.returncode != 0:
            failed.append(
                "agent-to-agent: config patch failed: "
                + (r.stderr.strip() or r.stdout.strip())[-200:]
            )
        else:
            print(f"agent-to-agent / fs / deny converged: {json.dumps(patch)}")
            for n, e in (patch.get("agents") or {}).get("entries", {}).items():
                tools = live.entries[n].setdefault("tools", {})
                for key, val in e["tools"].items():
                    tools[key] = (
                        {**(tools.get(key) or {}), **val}
                        if isinstance(val, dict)
                        else val
                    )
    failed += exec_grant_steps(rows, gw, live)
    for row in rows:
        if not row["enabled"] or not row.get("exec_allowlist"):
            continue
        if not isinstance(live.entries.get(row["name"]), dict):
            print(
                f"{row['name']}: no live entry, nothing to allowlist "
                f"(apply {row['tools']}: {RUNBOOK})"
            )
            continue
        if wide := cap_drift(row, live):
            # A command is granted only to the declared cap: never to a wider entry.
            failed.append(
                f"{row['name']}: refusing to allowlist its exec command, the live "
                f"entry is not the declared one ({'; '.join(wide)})"
            )
            continue
        for path in row["exec_allowlist"]:
            argv = ["openclaw", "approvals", "allowlist", "add", "--agent", row["name"]]
            if gw_exec(gw, [*argv, path]).returncode != 0:
                failed.append(f"{row['name']}: exec allowlist add {path} failed")
    return failed


def cmd_apply(rows: list[dict], run_check: bool = True) -> int:
    if not state_dir().is_dir():
        print(f"no gateway state dir at {state_dir()}", file=sys.stderr)
        return 4
    failed, gw, live = [], None, None
    try:
        gw = gateway_id()
        live = Live(gw)
    except GatewayRefused:
        raise  # two gateways match: touch nothing
    except (Unavailable, subprocess.TimeoutExpired) as e:
        # No gateway yet still installs the files of agents with a workspace.
        failed.append(f"gateway (live entries, exec allowlists, agent-to-agent): {e}")
    for row in rows:
        if not row["enabled"] or not (row.get("contract") or row.get("dirs")):
            continue
        # A live entry gets its workspace made; with neither, the agent is not here.
        entry = live is not None and isinstance(live.entries.get(row["name"]), dict)
        if not entry and not host_workspace(row).is_dir():
            print(
                f"{row['name']}: skip, no live entry and no workspace at {host_workspace(row)}"
            )
            continue
        try:
            failed += [f"{row['name']}: {e}" for e in install_files(row)]
        except OSError as e:
            failed.append(f"{row['name']}: install: {e}")
    failed += install_policy()
    if live is not None:
        try:
            failed += gateway_steps(rows, gw, live)
        except (Unavailable, subprocess.TimeoutExpired) as e:
            failed.append(f"gateway steps (exec allowlists, agent-to-agent): {e}")
    for f in failed:
        print(f"FAILED {f}", file=sys.stderr)
    if failed:
        return 4
    if not run_check:
        return 0
    print("--- check after apply")
    return cmd_check(rows)


def cmd_list(rows: list[dict]) -> int:
    for row in rows:
        enabled = "enabled" if row["enabled"] else "retired"
        print(
            f"{row['name']}\t{row['workspace']}\t{row['model']}\t{row['tools']}\t{enabled}"
        )
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["--check"] and all(NAME.fullmatch(a) for a in argv[1:]):
        mode = lambda rows: cmd_check(rows, argv[1:])  # noqa: E731
    else:
        mode = {
            ("apply",): cmd_apply,
            ("apply", "--no-check"): lambda rows: cmd_apply(rows, run_check=False),
            ("--list",): cmd_list,
        }.get(tuple(argv))
    if mode is None:
        print(
            "usage: reconcile.py --check [<agent> ...] | apply [--no-check] | --list",
            file=sys.stderr,
        )
        return 2
    try:
        return mode(load_manifest())
    except BadManifest as e:
        print(f"manifest: {e}", file=sys.stderr)
        return 2
    except Unavailable as e:
        print(f"cannot reconcile the agents: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
