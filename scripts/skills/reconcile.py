#!/usr/bin/env python3
"""Reconcile the OpenClaw skills with scripts/skills/manifest.yaml (issues 842, 912).

    reconcile.py --check           compare every declared skill with what is
                                   installed and what its agents see; writes nothing
    reconcile.py apply [--no-check]
                                   install the declared files, fetches, upstream
                                   copies and setup, write the install-policy list
                                   and install each pinned ClawHub skill, prune
                                   lock records of vanished skills, then check
                                   (unless --no-check)
    reconcile.py --list            print "<skill>\t<agents>\t<source>\t<enabled>" per
                                   declared row, with no gateway

--check prints one line per declared skill and agent (and one per shared copy),
then a summary line, and for an agent whose allowlist lacks a declared skill the
operator patch that adds it. Exit codes: 0 everything agrees; 1 drift (a file
differs from the repo, a skill is not loaded, comes from another copy, is not
on the agent's allowlist, is disabled, misses a requirement, is visible when
declared off, a ClawHub skill's lock record is not its pin (version, owner,
clawhub pin, verify decision), ClawHub's answer to a fresh verify is not pass,
a ClawHub skill an agent sees has no row, a lock names a skill with no folder,
or a probe fails); 2 bad usage or a bad manifest; 3 the check could
not run (no gateway). apply exits 4 when an install step failed (the files it
could install stay installed; a failed fetch keeps the old copy), else as --check.

What an agent sees is read with `openclaw skills --agent <id> list --json` inside
the gateway container that scripts/lib/openclaw-gateway.sh picks. An agent's
allowlist (agents.entries.<id>.skills) is host state: this never writes it, and
reads it only to print the patch. Files are compared and written on the host,
under OPENCLAW_CONFIG_DIR, the gateway state dir the container mounts.

deploy.sh runs --check on every deploy (scripts/check-skill-declarations.sh);
the deploy's OpenClaw phase runs `apply --no-check` first, through
scripts/ensure-skills.sh, which stamps the install (docs/runbook.md, "Skill
declarations check").

Environment: OPENCLAW_CONFIG_DIR (default /srv/openclaw/config), DOCKER (the
docker binary), SKILLS_MANIFEST (another manifest, for tests).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
MANIFEST = Path(
    os.environ.get("SKILLS_MANIFEST") or REPO / "scripts/skills/manifest.yaml"
)
CONTAINER_STATE = "/home/node/.openclaw"
SOURCES = {"workspace": "openclaw-workspace", "managed": "openclaw-managed"}
# The sources the check leaves alone: the bundled skills (switched by
# skills.allowBundled) and openclaw-extra, which carries plugin skills and every
# folder in skills.load.extraDirs. platform.patch.json pins extraDirs to the two
# reviewed plugin folders, so each deploy resets a hand-added one. Any other
# source is a folder someone put there.
TRUSTED_SOURCES = {"openclaw-bundled", "openclaw-extra"}
RUNBOOK = 'docs/runbook.md, "Skill declarations check"'

ROW_KEYS = {
    "name",
    "agent",
    "source",
    "enabled",
    "files",
    "fetch",
    "upstream",
    "clawhub",
    "setup",
    "probe",
}
FETCH_KEYS = {"file", "url", "sha256", "mode"}
UPSTREAM_KEYS = {"url", "prefix", "commit", "files"}
CLAWHUB_KEYS = {"ref", "version"}
CLAWHUB_REF = re.compile(r"@([a-z0-9][a-z0-9._-]*)/([a-z0-9][a-z0-9-]*)")
CLAWHUB_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?")
POLICY_DIR = "install-policy"
RUNBOOK_CLAWHUB = 'docs/runbook.md, "ClawHub skills"'
SETUP_KEYS = {"why", "run", "optional"}
PROBE_KEYS = {"why", "run", "if_exists"}
NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
MODE = re.compile(r"0[0-7]{3}")
SHA256 = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
COMMIT_FILE = ".commit"


class Unavailable(Exception):
    """The check cannot run: exit 3."""


class GatewayRefused(Unavailable):
    """The gateway lookup refused (e.g. two matching containers): apply stops too."""


class BadManifest(Exception):
    """The manifest is wrong: exit 2."""


# --- the manifest -----------------------------------------------------------


def _keys(where: str, value, allowed: set[str], required: set[str]) -> None:
    if not isinstance(value, dict):
        raise BadManifest(f"{where}: want a mapping")
    if unknown := set(value) - allowed:
        raise BadManifest(f"{where}: unknown keys {sorted(unknown)}")
    if missing := required - set(value):
        raise BadManifest(f"{where}: missing {sorted(missing)}")


def _argv(where: str, run) -> list[str]:
    if (
        not isinstance(run, list)
        or not run
        or not all(isinstance(a, (str, int, float)) for a in run)
    ):
        raise BadManifest(f"{where}: run wants a non-empty argv list")
    return [str(a) for a in run]


def _check_row(path: Path, row) -> dict:
    name = row.get("name") if isinstance(row, dict) else None
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise BadManifest(f"{path}: a skill has no valid name ({name!r})")
    where = f"{path}: {name}"
    _keys(where, row, ROW_KEYS, {"name", "agent", "source", "enabled"})
    agents = row["agent"] if isinstance(row["agent"], list) else [row["agent"]]
    if not agents or not all(isinstance(a, str) and NAME.fullmatch(a) for a in agents):
        raise BadManifest(f"{where}: agent wants an agent id or a list of them")
    if len(set(agents)) != len(agents):
        raise BadManifest(f"{where}: an agent is named twice")
    if row["source"] not in SOURCES:
        raise BadManifest(f"{where}: source wants one of {sorted(SOURCES)}")
    if not isinstance(row["enabled"], bool):
        raise BadManifest(f"{where}: enabled wants true or false")
    if sum(k in row for k in ("files", "upstream", "clawhub")) != 1:
        raise BadManifest(
            f"{where}: a skill has files, an upstream or a clawhub pin, one of them"
        )
    if ("upstream" in row or "clawhub" in row) and "fetch" in row:
        raise BadManifest(f"{where}: an upstream or clawhub skill fetches nothing else")
    if "clawhub" in row:
        ch = row["clawhub"]
        _keys(f"{where}: clawhub", ch, CLAWHUB_KEYS, CLAWHUB_KEYS)
        m = CLAWHUB_REF.fullmatch(str(ch["ref"]))
        if not m or m.group(2) != name:
            raise BadManifest(f"{where}: clawhub.ref wants @owner/{name}")
        if not CLAWHUB_VERSION.fullmatch(str(ch["version"])):
            raise BadManifest(
                f"{where}: clawhub.version wants an exact version like 1.0.0"
            )
        ch["version"] = str(ch["version"])
        if row["source"] != "workspace" or "setup" in row:
            raise BadManifest(
                f"{where}: a clawhub skill is a workspace copy with no setup steps"
            )
    files = row.get("files") or {}
    if "files" in row and (not isinstance(files, dict) or not files):
        raise BadManifest(f"{where}: files wants {{<file>: <mode>}}")
    for f, mode in files.items():
        if not MODE.fullmatch(str(mode)):
            raise BadManifest(f"{where}: {f}: mode {mode!r}, want a string like 0644")
        src = REPO / "skills" / name / f
        if not src.is_file():
            raise BadManifest(f"{where}: {f} is not in skills/{name}/")
    fetch = row.get("fetch") or []
    if not isinstance(fetch, list):
        raise BadManifest(f"{where}: fetch wants a list")
    for i, fe in enumerate(fetch):
        _keys(f"{where}: fetch[{i}]", fe, FETCH_KEYS, FETCH_KEYS)
        if not SHA256.fullmatch(str(fe["sha256"])) or not MODE.fullmatch(
            str(fe["mode"])
        ):
            raise BadManifest(f"{where}: fetch {fe['file']}: bad sha256 or mode")
        if fe["file"] in files:
            raise BadManifest(f"{where}: {fe['file']} is a file and a fetch")
    if "upstream" in row:
        up = row["upstream"]
        _keys(f"{where}: upstream", up, UPSTREAM_KEYS, UPSTREAM_KEYS)
        if not COMMIT.fullmatch(str(up["commit"])):
            raise BadManifest(f"{where}: upstream.commit wants a full commit sha")
        if not isinstance(up["files"], dict) or not up["files"]:
            raise BadManifest(f"{where}: upstream.files wants {{<path>: <sha256>}}")
        for p, s in up["files"].items():
            if (
                not SHA256.fullmatch(str(s))
                or p.startswith("/")
                or ".." in p.split("/")
            ):
                raise BadManifest(f"{where}: upstream file {p}: bad path or sha256")
    for kind, allowed, required in (
        ("setup", SETUP_KEYS, {"why", "run"}),
        ("probe", PROBE_KEYS, {"why", "run"}),
    ):
        steps = row.get(kind) or []
        if not isinstance(steps, list):
            raise BadManifest(f"{where}: {kind} wants a list")
        for i, step in enumerate(steps):
            _keys(f"{where}: {kind}[{i}]", step, allowed, required)
            step["run"] = _argv(f"{where}: {kind}[{i}]", step["run"])
            text = " ".join(step["run"]) + str(step.get("if_exists", ""))
            if row["source"] == "managed" and "{workspace}" in text:
                raise BadManifest(f"{where}: a managed skill has no {{workspace}}")
    row["agents"] = agents
    return row


def load_manifest(path: Path = MANIFEST) -> list[dict]:
    try:
        data = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as e:
        raise BadManifest(f"cannot read {path}: {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("skills"), list):
        raise BadManifest(f"{path}: want a mapping with a skills list")
    rows, seen = [], set()
    for raw in data["skills"]:
        row = _check_row(path, raw)
        if row["name"] in seen:
            raise BadManifest(f"{path}: {row['name']} is declared twice")
        seen.add(row["name"])
        rows.append(row)
    return rows


def load_unmanaged(path: Path = MANIFEST) -> set[tuple[str, tuple[str, ...]]]:
    """(name, agents) of the skills the manifest admits are put in by hand, not managed.

    Each says why; the unlisted-skill check leaves exactly these alone. An
    entry that is not a name, agents and a why is a bad manifest.
    """
    try:
        data = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as e:
        raise BadManifest(f"cannot read {path}: {e}") from e
    out = set()
    for e in data.get("unmanaged") or []:
        where = f"{path}: unmanaged"
        if not isinstance(e, dict) or set(e) != {"name", "agent", "why"}:
            raise BadManifest(f"{where}: each entry wants name, agent and why")
        agents = e["agent"] if isinstance(e["agent"], list) else [e["agent"]]
        if not (isinstance(e["name"], str) and NAME.fullmatch(e["name"])) or not all(
            isinstance(a, str) and NAME.fullmatch(a) for a in agents
        ):
            raise BadManifest(
                f"{where}: {e['name']!r} wants a skill name and agent ids"
            )
        out.add((e["name"], tuple(agents)))
    return out


# --- where a skill lives ----------------------------------------------------


def state_dir() -> Path:
    return Path(os.environ.get("OPENCLAW_CONFIG_DIR") or "/srv/openclaw/config")


def in_container(host: Path) -> str:
    return CONTAINER_STATE + "/" + str(host.relative_to(state_dir()))


def workspace(agent: str) -> Path:
    return state_dir() / "agents" / agent / "workspace"


def copies(row: dict) -> list[tuple[str | None, Path]]:
    """(agent, host dir) per installed copy: one per agent, or one shared."""
    if row["source"] == "managed":
        return [(None, state_dir() / "skills" / row["name"])]
    return [(a, workspace(a) / "skills" / row["name"]) for a in row["agents"]]


def expand(argv: list[str], dest: Path, agent: str | None) -> list[str]:
    subs = {"{skill}": in_container(dest)}
    if agent:
        subs["{workspace}"] = in_container(workspace(agent))
    out = []
    for a in argv:
        for k, v in subs.items():
            a = a.replace(k, v)
        out.append(a)
    return out


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def mode_of(path: Path) -> str:
    return f"0{path.stat().st_mode & 0o777:o}"


# --- comparing the files ----------------------------------------------------


def lock_path(agent_workspace: Path) -> Path:
    return agent_workspace / ".clawhub" / "lock.json"


def read_lock(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    skills = data.get("skills") if isinstance(data, dict) else None
    return skills if isinstance(skills, dict) else {}


def clawhub_drift(row: dict, dest: Path) -> list[str]:
    """The installed copy against its pin: version, owner, clawhub pin, verify."""
    ref, version = row["clawhub"]["ref"], row["clawhub"]["version"]
    owner = CLAWHUB_REF.fullmatch(ref).group(1)
    if not (dest / "SKILL.md").is_file():
        return [f"{ref}@{version} is not installed at {dest}"]
    entry = read_lock(lock_path(dest.parent.parent)).get(row["name"])
    if not isinstance(entry, dict):
        return [f"no .clawhub/lock.json entry for {row['name']}"]
    drift = []
    if entry.get("version") != version:
        drift.append(f"locked at {entry.get('version')}, want {version}")
    if entry.get("ownerHandle") != owner:
        drift.append(f"locked owner {entry.get('ownerHandle')}, want {owner}")
    if entry.get("pinned") is not True:
        drift.append("not pinned (clawhub pin)")
    verdict = (entry.get("verification") or {}).get("decision")
    if verdict is not None and verdict != "pass":
        drift.append(f"ClawHub verify says {verdict}")
    return drift


NETWORK_ERRORS = re.compile(
    r"EAI_AGAIN|ENOTFOUND|ECONNREFUSED|ECONNRESET|ETIMEDOUT|EHOSTUNREACH|ENETUNREACH|fetch failed"
)


def reverify(gw: str, row: dict, agent: str) -> tuple[list[str], str]:
    """Ask ClawHub again about a pinned skill: (drift, note).

    A decision that is not pass, or a registry answer that is an error other
    than the network failing (a withdrawn version is "not found"), is drift, and
    so is a run that printed no answer at all. Only a timeout or a network error
    is a note: the registry being down must not redden a deploy, and the
    install-time verify already passed.
    """
    ref, version = row["clawhub"]["ref"], row["clawhub"]["version"]
    unsure = "; ClawHub unreachable, not re-verified"
    try:
        r = gw_exec(
            gw,
            ["openclaw", "skills", "verify", ref, "--version", version]
            + ["--agent", agent, "--json"],
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        return [], unsure
    got = pick_json(r.stdout, "ok")
    if not isinstance(got, dict):
        tail = (r.stderr.strip() or r.stdout.strip())[-120:]
        return [
            f"ClawHub verify gave no answer for {ref}@{version} (exit {r.returncode}: {tail})"
        ], ""
    if isinstance(got.get("error"), dict):
        msg = str(got["error"].get("message", ""))
        if NETWORK_ERRORS.search(msg):
            return [], unsure
        return [f"ClawHub no longer verifies {ref}@{version}: {msg[:120]}"], ""
    if got.get("ok") is True and got.get("decision") == "pass":
        return [], ""
    why = "; ".join(map(str, got.get("reasons") or [])) or "no reason given"
    return [
        f"ClawHub verify now says {got.get('decision', 'fail')} for {ref}@{version} ({why[:120]})"
    ], ""


def unlisted_skills(rows, agent: str, live: dict | str, unmanaged) -> list[str]:
    """Skills the agent sees from any source but the trusted ones that nothing declares.

    Read from the agent's live list, so a folder put in by hand with no lock
    record, or in a root OpenClaw adds later (workspace .agents/skills, the
    personal .agents/skills, workshop-skills), is caught as well as one ClawHub
    installed.
    """
    if isinstance(live, str):
        return []
    declared = {r["name"] for r in rows if agent in r["agents"]}
    declared |= {n for n, agents in unmanaged if agent in agents}
    return sorted(
        n
        for n, s in live.items()
        if s.get("source") not in TRUSTED_SOURCES
        and n not in declared
        and not s.get("disabled")
        and not s.get("blockedByAgentFilter")
        and not s.get("blockedByAllowlist")
    )


def stale_locks(agent_workspace: Path) -> list[str]:
    """Names the workspace's clawhub lock records whose skill folder is gone."""
    return sorted(
        n
        for n in read_lock(lock_path(agent_workspace))
        if not (agent_workspace / "skills" / n).is_dir()
    )


def file_drift(row: dict, dest: Path) -> list[str]:
    if "clawhub" in row:
        return clawhub_drift(row, dest)
    if not dest.is_dir():
        return [f"not installed at {dest}"]
    drift = []
    for f, mode in (row.get("files") or {}).items():
        have = dest / f
        if not have.is_file():
            drift.append(f"{f} missing")
        elif have.read_bytes() != (REPO / "skills" / row["name"] / f).read_bytes():
            drift.append(f"{f} differs from the repo")
        elif mode_of(have) != mode:
            drift.append(f"{f} mode {mode_of(have)}, want {mode}")
    for fe in row.get("fetch") or []:
        have = dest / fe["file"]
        if not have.is_file():
            drift.append(f"{fe['file']} missing")
        elif sha256(have) != fe["sha256"]:
            drift.append(f"{fe['file']} is not the pinned one (sha256)")
        elif mode_of(have) != fe["mode"]:
            drift.append(f"{fe['file']} mode {mode_of(have)}, want {fe['mode']}")
    if up := row.get("upstream"):
        marker = dest / COMMIT_FILE
        at = marker.read_text().strip() if marker.is_file() else ""
        if at != up["commit"]:
            drift.append(f"upstream at {at[:12] or 'none'}, want {up['commit'][:12]}")
        for p, s in up["files"].items():
            have = dest / p
            if not have.is_file():
                drift.append(f"{p} missing")
            elif sha256(have) != s:
                drift.append(f"{p} differs from upstream {up['commit'][:12]}")
        # Python's bytecode cache is the interpreter's, not a shipped file.
        extra = sorted(
            str(p.relative_to(dest))
            for p in dest.rglob("*")
            if p.is_file()
            and "__pycache__" not in p.relative_to(dest).parts
            and str(p.relative_to(dest)) not in {*up["files"], COMMIT_FILE}
        )
        if extra:
            drift.append(f"files upstream does not ship: {', '.join(extra)}")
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
    gw: str, argv: list[str], timeout: int = 180
) -> subprocess.CompletedProcess:
    return subprocess.run(
        [docker(), "exec", gw, *argv], capture_output=True, text=True, timeout=timeout
    )


def pick_json(out: str, key: str):
    """The first JSON object carrying key: the CLI may print log lines too."""
    dec = json.JSONDecoder()
    for i, ch in enumerate(out):
        if ch not in "{[":
            continue
        try:
            obj, _ = dec.raw_decode(out, i)
        except ValueError:
            continue
        if key is None or (isinstance(obj, dict) and key in obj):
            return obj
    return None


def live_skills(gw: str, agent: str) -> dict | str:
    """{name: entry} as the agent sees its skills, or why that could not be read."""
    try:
        r = gw_exec(gw, ["openclaw", "skills", "--agent", agent, "list", "--json"])
    except subprocess.TimeoutExpired:
        return "the skills list timed out"
    listed = pick_json(r.stdout, "skills") if r.returncode == 0 else None
    if listed is None:
        why = (r.stderr.strip() or r.stdout.strip())[-200:]
        return f"no skills list for agent {agent} (exit {r.returncode}: {why})"
    return {
        s["name"]: s for s in listed["skills"] if isinstance(s, dict) and "name" in s
    }


def live_drift(row: dict, agent: str, live: dict | str) -> tuple[list[str], bool]:
    """Drift in what the agent sees, and whether the allowlist is the cause."""
    if isinstance(live, str):
        return [live], False
    s = live.get(row["name"])
    if s is None:
        return [f"agent {agent} does not load it"], False
    drift, allowlist = [], False
    want = SOURCES[row["source"]]
    if s.get("source") != want:
        drift.append(
            f"loaded from {s.get('source')}, want {want} (another copy shadows it)"
        )
    if row["enabled"]:
        if s.get("disabled"):
            drift.append(f"disabled (skills.entries.{row['name']}.enabled)")
        if s.get("blockedByAgentFilter"):
            drift.append(f"not on agent {agent}'s skills allowlist")
            allowlist = True
        if s.get("blockedByAllowlist"):
            drift.append("blocked by the bundled-skill allowlist")
        missing = s.get("missing") or {}
        need = "; ".join(
            f"{k} {', '.join(map(str, v))}"
            for k, v in missing.items()
            if v and isinstance(v, list)
        )
        # Not eligible for a reason named above is that reason, not a second line.
        if need or (not s.get("eligible") and not drift):
            drift.append(f"not eligible (missing {need or 'a requirement'})")
    elif s.get("eligible") and not (
        s.get("disabled")
        or s.get("blockedByAgentFilter")
        or s.get("blockedByAllowlist")
    ):
        drift.append(f"agent {agent} sees it, want off")
    return drift, allowlist


def probe_drift(gw: str, row: dict, dest: Path, agent: str | None) -> list[str]:
    drift = []
    for p in row.get("probe") or []:
        argv = expand(p["run"], dest, agent)
        if "if_exists" in p:
            (path,) = expand([p["if_exists"]], dest, agent)
            argv = ["sh", "-c", '[ -e "$0" ] || exit 0; exec "$@"', path, *argv]
        try:
            r = gw_exec(gw, argv)
        except subprocess.TimeoutExpired:
            drift.append(f"probe timed out: {p['why']}")
            continue
        if r.returncode != 0:
            tail = (r.stderr.strip() or r.stdout.strip())[-160:]
            drift.append(f"probe failed: {p['why']}" + (f" ({tail})" if tail else ""))
    return drift


# --- the check --------------------------------------------------------------


def check(
    rows: list[dict], gw: str, unmanaged=()
) -> tuple[list[tuple[str, str, str]], dict]:
    """Table lines, and {agent: [skill, ...]} missing from an allowlist."""
    lines, need_allow, cache = [], {}, {}

    def seen_by(agent):
        if agent not in cache:
            cache[agent] = live_skills(gw, agent)
        return cache[agent]

    for row in rows:
        name = row["name"]
        if row["source"] == "managed":
            ((_, dest),) = copies(row)
            drift = file_drift(row, dest)
            if not drift:
                drift = probe_drift(gw, row, dest, None)
            lines.append(
                (
                    f"{name} (shared copy)",
                    "drift" if drift else "ok",
                    "; ".join(drift) or f"installed at {dest}",
                )
            )
            for agent in row["agents"]:
                drift, allow = live_drift(row, agent, seen_by(agent))
                if allow:
                    need_allow.setdefault(agent, []).append(name)
                lines.append(
                    (
                        f"{name} @{agent}",
                        "drift" if drift else "ok",
                        "; ".join(drift) or state_word(row),
                    )
                )
            continue
        for agent, dest in copies(row):
            if not workspace(agent).is_dir():
                lines.append(
                    (
                        f"{name} @{agent}",
                        "drift",
                        f"no workspace for agent {agent} at {workspace(agent)}",
                    )
                )
                continue
            drift = file_drift(row, dest)
            live, allow = live_drift(row, agent, seen_by(agent))
            drift += live
            if allow:
                need_allow.setdefault(agent, []).append(name)
            note = ""
            if not file_drift(row, dest):
                drift += probe_drift(gw, row, dest, agent)
                if "clawhub" in row:
                    again, note = reverify(gw, row, agent)
                    drift += again
            lines.append(
                (
                    f"{name} @{agent}",
                    "drift" if drift else "ok",
                    "; ".join(drift) or state_word(row) + note,
                )
            )
    for agent in sorted(p.parent.name for p in state_dir().glob("agents/*/workspace")):
        for name in unlisted_skills(rows, agent, seen_by(agent), unmanaged):
            lines.append(
                (
                    f"{name} @{agent} (unlisted skill)",
                    "drift",
                    f"{agent} sees it, but no manifest row or unmanaged entry names it "
                    f"(remove it, or add a row: {RUNBOOK_CLAWHUB})",
                )
            )
    for ws in lock_workspaces():
        if stale := stale_locks(ws):
            lines.append(
                (
                    f"clawhub lock @{ws.parent.name if ws.parent != state_dir() else 'shared'}",
                    "drift",
                    f"lock records skills with no folder: {', '.join(stale)} (apply prunes them)",
                )
            )
    return lines, need_allow


def state_word(row: dict) -> str:
    return "installed, the agent sees it" if row["enabled"] else "installed, off"


def print_table(lines: list[tuple[str, str, str]]) -> int:
    for name, state, detail in lines:
        print(f"{name:<34} {state:<6} {detail}")
    bad = sum(1 for _, state, _ in lines if state != "ok")
    if bad:
        print(
            f"{bad} skill declaration(s) do not match live (scripts/skills/manifest.yaml)"
        )
        return 1
    print(f"all {len(lines)} skill declarations match live")
    return 0


def print_allowlist_patches(gw: str, need: dict) -> None:
    """The operator patch per agent: its live list plus the declared names."""
    for agent, names in need.items():
        try:
            r = gw_exec(
                gw,
                [
                    "openclaw",
                    "config",
                    "get",
                    f"agents.entries.{agent}.skills",
                    "--json",
                ],
            )
            have = pick_json(r.stdout, None) if r.returncode == 0 else None
        except subprocess.TimeoutExpired:
            have = None
        print(
            f"allowlist: agent {agent} does not see {', '.join(names)}; "
            f"agents.entries.{agent}.skills is host state ({RUNBOOK})."
        )
        if not isinstance(have, list):
            print(
                f"  could not read the live list: add {', '.join(names)} to it by hand"
            )
            continue
        patch = {
            "agents": {
                "entries": {
                    agent: {"skills": have + [n for n in names if n not in have]}
                }
            }
        }
        print("  The whole list (a config patch replaces arrays), dry-run first:")
        for flag in (" --dry-run", ""):
            print(
                f"  docker exec -i \"$G\" openclaw config patch --stdin{flag} <<'JSON'"
            )
            print(f"  {json.dumps(patch)}")
            print("  JSON")


def cmd_check(rows: list[dict]) -> int:
    gw = gateway_id()
    lines, need = check(rows, gw, load_unmanaged())
    rc = print_table(lines)
    print_allowlist_patches(gw, need)
    return rc


# --- apply ------------------------------------------------------------------


def lock_workspaces() -> list[Path]:
    """Every workspace that has a clawhub lock: the shared one and each agent's."""
    roots = [state_dir() / "workspace", *sorted(state_dir().glob("agents/*/workspace"))]
    return [w for w in roots if lock_path(w).is_file()]


def write_policy(rows: list[dict]) -> None:
    """The install-policy command and its list: the pinned ClawHub rows, nothing else."""
    allowed = sorted(
        {
            (
                CLAWHUB_REF.fullmatch(r["clawhub"]["ref"]).group(1),
                r["name"],
                r["clawhub"]["version"],
            )
            for r in rows
            if "clawhub" in r
        }
    )
    dest = state_dir() / POLICY_DIR
    dest.mkdir(parents=True, exist_ok=True)
    # The gateway fails closed on a policy directory a group can write, and the
    # deploy account runs with umask 002.
    dest.chmod(0o755)
    write_file(
        dest / "install-policy.py",
        (REPO / "scripts/skills/install-policy.py").read_bytes(),
        "0755",
    )
    write_file(
        dest / "allowed.json",
        (
            json.dumps(
                [{"owner": o, "slug": n, "version": v} for o, n, v in allowed],
                indent=2,
            )
            + "\n"
        ).encode(),
        "0644",
    )


def prune_locks() -> None:
    """Drop lock records whose skill folder is gone, keeping the dropped ones beside it."""
    for ws in lock_workspaces():
        stale = stale_locks(ws)
        if not stale:
            continue
        path = lock_path(ws)
        data = json.loads(path.read_text())
        dropped = {n: data["skills"].pop(n) for n in stale}
        kept = path.with_name("lock.pruned.json")
        try:
            old = json.loads(kept.read_text())
        except (OSError, ValueError):
            old = {}
        write_file(
            kept, (json.dumps({**old, **dropped}, indent=2) + "\n").encode(), "0644"
        )
        write_file(path, (json.dumps(data, indent=2) + "\n").encode(), "0644")
        print(f"pruned lock records with no skill folder in {ws}: {', '.join(stale)}")


def install_clawhub(row: dict, agent: str, gw: str | None) -> list[str]:
    """Install one pinned ClawHub skill for an agent: verify, install, verify, pin."""
    ref, version = row["clawhub"]["ref"], row["clawhub"]["version"]
    ws, name = workspace(agent), row["name"]
    if not clawhub_drift(row, ws / "skills" / name):
        print(f"{name} -> {ref}@{version} for {agent}: in place")
        return []
    if gw is None:
        return ["no gateway container to install in"]
    steps = [
        (
            "verify before install",
            [
                "openclaw",
                "skills",
                "verify",
                ref,
                "--version",
                version,
                "--agent",
                agent,
                "--card",
            ],
        ),
        (
            "install",
            [
                "openclaw",
                "skills",
                "install",
                ref,
                "--version",
                version,
                "--agent",
                agent,
                "--force",
            ],
        ),
        (
            "verify the installed copy",
            [
                "openclaw",
                "skills",
                "verify",
                ref,
                "--version",
                version,
                "--agent",
                agent,
                "--card",
            ],
        ),
    ]
    for why, argv in steps:
        try:
            r = gw_exec(gw, argv, timeout=300)
        except subprocess.TimeoutExpired:
            return [f"{ref}@{version}: {why} timed out"]
        if r.returncode != 0:
            tail = (r.stderr.strip() or r.stdout.strip())[-200:]
            return [f"{ref}@{version}: {why} failed (exit {r.returncode}: {tail})"]
    if any("not pinned" in d for d in clawhub_drift(row, ws / "skills" / name)):
        try:
            r = gw_exec(
                gw,
                [
                    "sh",
                    "-c",
                    'cd "$1" && exec clawhub pin "$2" --reason "pinned list"',
                    "sh",
                    in_container(ws),
                    name,
                ],
                timeout=120,
            )
        except subprocess.TimeoutExpired:
            return [f"{ref}@{version}: clawhub pin timed out"]
        if r.returncode != 0:
            return [f"{ref}@{version}: clawhub pin failed ({r.stderr.strip()[-200:]})"]
    if drift := clawhub_drift(row, ws / "skills" / name):
        return [f"{ref}@{version}: after install, {'; '.join(drift)}"]
    print(f"{name} -> {ref}@{version} for {agent}: installed, verified, pinned")
    return []


def write_file(dest: Path, data: bytes, mode: str) -> bool:
    """Write dest atomically with mode; False when it was already so."""
    if dest.is_file() and dest.read_bytes() == data and mode_of(dest) == mode:
        return False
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
    return True


def download(url: str) -> bytes:
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=60) as resp:
                return resp.read()
        except OSError as e:
            last = e
            time.sleep(2 * attempt)
    raise OSError(f"cannot fetch {url}: {last}")


def install_upstream(up: dict, dest: Path) -> bool:
    """Replace dest with the pinned upstream directory; False when in place."""
    marker = dest / COMMIT_FILE
    if (
        marker.is_file()
        and marker.read_text().strip() == up["commit"]
        and all(
            (dest / p).is_file() and sha256(dest / p) == s
            for p, s in up["files"].items()
        )
    ):
        return False
    body = download(up["url"])
    prefix = up["prefix"].rstrip("/") + "/"
    got: dict[str, tuple[bytes, int]] = {}
    with tarfile.open(fileobj=io.BytesIO(body), mode="r:gz") as tar:
        for m in tar.getmembers():
            if not m.name.startswith(prefix) or m.isdir():
                continue
            rel = m.name[len(prefix) :]
            if not m.isfile() or rel.startswith("/") or ".." in rel.split("/"):
                raise OSError(f"upstream member {m.name} is not a plain file")
            got[rel] = (tar.extractfile(m).read(), m.mode & 0o777)
    if set(got) != set(up["files"]):
        raise OSError(
            f"upstream ships {sorted(got)}, the manifest pins {sorted(up['files'])}"
        )
    for rel, (data, _) in got.items():
        if hashlib.sha256(data).hexdigest() != up["files"][rel]:
            raise OSError(f"upstream {rel} does not match its pinned sha256")
    dest.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(dir=dest.parent, prefix=f".{dest.name}."))
    try:
        for rel, (data, mode) in got.items():
            write_file(stage / rel, data, f"0{mode:o}")
        (stage / COMMIT_FILE).write_text(up["commit"] + "\n")
        os.chmod(stage, 0o755)
        if dest.exists():
            shutil.rmtree(dest)
        os.replace(stage, dest)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    return True


def install_copy(row: dict, dest: Path) -> list[str]:
    """Install one copy's files, fetches and upstream; the failures."""
    failed, changed = [], []
    for f, mode in (row.get("files") or {}).items():
        if write_file(dest / f, (REPO / "skills" / row["name"] / f).read_bytes(), mode):
            changed.append(f)
    for fe in row.get("fetch") or []:
        have = dest / fe["file"]
        if have.is_file() and sha256(have) == fe["sha256"]:
            if write_file(have, have.read_bytes(), fe["mode"]):
                changed.append(fe["file"])
            continue
        try:
            data = download(fe["url"])
            if hashlib.sha256(data).hexdigest() != fe["sha256"]:
                raise OSError(f"{fe['url']} does not match its pinned sha256")
            write_file(have, data, fe["mode"])
            changed.append(fe["file"])
        except OSError as e:
            failed.append(
                f"fetch {fe['file']}: {e} (the installed copy, if any, is kept)"
            )
    if up := row.get("upstream"):
        try:
            if install_upstream(up, dest):
                changed.append(f"upstream {up['commit'][:12]}")
        except (OSError, tarfile.TarError) as e:
            failed.append(
                f"upstream {up['commit'][:12]}: {e} (the installed copy, if any, is kept)"
            )
    print(
        f"{row['name']} -> {dest}: "
        + (f"updated {', '.join(changed)}" if changed else "in place")
    )
    return failed


def run_setup(row: dict, dest: Path, agent: str | None, gw: str | None) -> list[str]:
    failed = []
    for step in row.get("setup") or []:
        if gw is None:
            failed.append(f"setup ({step['why']}): no gateway container to run it in")
            continue
        try:
            r = gw_exec(gw, expand(step["run"], dest, agent), timeout=900)
            ok, out = r.returncode == 0, (r.stdout + r.stderr).strip()
        except subprocess.TimeoutExpired:
            ok, out = False, "timed out"
        if out:
            print("\n".join(f"  {ln}" for ln in out.splitlines()[-5:]))
        if ok:
            continue
        if step.get("optional"):
            print(
                f"  {row['name']}: optional setup failed ({step['why']}); the next apply retries"
            )
        else:
            failed.append(f"setup ({step['why']}) failed")
    return failed


def cmd_apply(rows: list[dict], run_check: bool = True) -> int:
    if not state_dir().is_dir():
        print(f"no gateway state dir at {state_dir()}", file=sys.stderr)
        return 4
    gw = None
    if any(row.get("setup") or "clawhub" in row for row in rows) or run_check:
        try:
            gw = gateway_id()
        except Unavailable as e:
            # No gateway yet still installs the files; a refused lookup (two
            # gateways match) touches nothing.
            if run_check or isinstance(e, GatewayRefused):
                raise
            print(f"no gateway: setup steps cannot run ({e})", file=sys.stderr)
    failed = []
    write_policy(rows)
    for row in rows:
        for agent, dest in copies(row):
            if agent and not workspace(agent).is_dir():
                print(
                    f"{row['name']}: skip, no workspace for agent {agent} at {workspace(agent)}"
                )
                continue
            try:
                if "clawhub" in row:
                    errs = install_clawhub(row, agent, gw)
                else:
                    errs = install_copy(row, dest)
            except OSError as e:
                errs = [f"install: {e}"]
            if not errs:
                errs = run_setup(row, dest, agent, gw)
            failed += [f"{row['name']}: {e}" for e in errs]
    prune_locks()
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
        enabled = "enabled" if row["enabled"] else "off"
        print(f"{row['name']}\t{','.join(row['agents'])}\t{row['source']}\t{enabled}")
    return 0


def main(argv: list[str]) -> int:
    modes = {
        ("--check",): cmd_check,
        ("apply",): cmd_apply,
        ("apply", "--no-check"): lambda rows: cmd_apply(rows, run_check=False),
        ("--list",): cmd_list,
    }
    mode = modes.get(tuple(argv))
    if mode is None:
        print(
            "usage: reconcile.py --check | apply [--no-check] | --list", file=sys.stderr
        )
        return 2
    try:
        return mode(load_manifest())
    except BadManifest as e:
        print(f"manifest: {e}", file=sys.stderr)
        return 2
    except Unavailable as e:
        print(f"cannot reconcile the skills: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
