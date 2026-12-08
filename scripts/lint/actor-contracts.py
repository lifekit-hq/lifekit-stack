#!/usr/bin/env python3
"""Actor contracts lint: every actor declares what it reads, writes and never touches.

An actor is an OpenClaw agent (`defaults/agents/<id>/`), a cron row of
`scripts/cron/manifest.yaml`, a host unit (`scripts/**/*.service`), or an actor
defined in another repository (a row of `scripts/lint/external-contracts.yaml`:
firstmate workers, devclaw sessions). Its contract is a `data-contract.md` kept
beside its definition:

  defaults/agents/<id>/data-contract.md   one section, `## <id>`
  scripts/cron/data-contract.md           one section per manifest row, `## <name>`
  scripts/<dir>/data-contract.md          one section per unit in <dir>, `## <unit>.service`
  <repo>:<path> of an external row        one section, `## <actor>`, read from the
                                          repo's `ref` (default main); `--contract
                                          <actor>=FILE` reads a local file instead

Each section holds up to three tables under `### Reads`, `### Writes` and
`### Never touches`, with the columns Store | Path | Format (Writes adds Writer,
the script that does the write, empty for a direct tool write). A write the actor's
code attempts but a mechanism blocks today goes under `### Pending writes` (the Writes
columns plus Reason, naming the follow-up issue): it is printed as a note and counts
as no write anywhere else (mounts, cron rows, tools, smokes). A section may also
carry a `Runs as: <agent>` line (a cron row the manifest does not give an agent).
`docs/runbook.md` "Actor data contracts" has the format and the operator smokes.

The vocabulary is the vault's `## Data flow` table (system/system-map.md,
dsdevq/memory). The gate fails when:

  missing      an actor has no contract section, or a section names no actor (an
               external actor whose row carries `awaiting` is a note until its
               table lands, unless its table is a --contract draft)
  vocabulary   an entry's Store is not a Data flow row, its Path is not that row's
               path or under it, or a Writes Format is not one of the row's formats
  undeclared   a unit writes a path (ReadWritePaths=, StateDirectory=, a store-like
               Environment= value) its Writes does not declare, or passes one under
               /var/lib or /srv/memory to its ExecStart that it neither reads nor
               writes; a cron row writes a store its agent does not declare
  mount        the gateway or CLI mounts the vault read-write, mounts a read-write
               path under the vault that no agent declares a write in or that is
               wider than the declared path's own directory (a file write gets its
               directory, nothing above it), or an agent declares a vault write the
               gateway mounts read-only
  tools        an agent declares no direct file write (none, or only through a
               Writer script) but its agent.json does not deny write, edit and
               apply_patch (or group:fs)
  never        a Writes path sits under a Never touches path of the same actor (never
               touches means never writes: an agent may read the vault it never touches)
  pending      a Pending writes entry names no follow-up issue in its Reason, or an
               agent's pending vault write sits under a read-write mount (it lands)

`--smokes` prints, as JSON, the smoke the capability gauge (issue 796) runs per
actor: a probe write where the contract declares one (expect it to land) and one
where it says never (expect it to be refused), with the shell command for each.
Classes: `agent` (in the gateway, through its mounts), `cron` (an enabled row with a
declared write, in the gateway as its agent: the row's write, its agent's never) and
`unit` (a strict-sandboxed unit with a named User, replayed by systemd-run with the
unit's ReadWritePaths and ReadOnlyPaths, its refused probe the first never path
outside the former or under the latter). The
probe is PROBE_SH: exit 0 the write landed, 10 it was
refused, 11 the directory is missing (never a pass). scripts/capability-gauge runs
the agent and cron smokes, and its root ExecStartPre runner the unit ones (issue 918).

The table comes from `--map FILE`, else `DATA_FLOW_MAP`, else a read-only shallow
clone of dsdevq/memory main, the same as scripts/lint/data-flow.py.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import importlib.util
import json
import re
import shlex
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CONTRACT = "data-contract.md"
ALLOWLIST = Path(__file__).resolve().with_name("data-flow-allowlist.yaml")
EXTERNAL = Path(__file__).resolve().with_name("external-contracts.yaml")
GATEWAY_COMPOSE = "compose/openclaw/docker-compose.yml"
GATEWAY_SERVICES = ("openclaw-gateway", "openclaw-cli")
GATEWAY_CONTAINER = "openclaw-openclaw-gateway-1"
VAULT_TARGET = "/home/node/memory"
FS_WRITE_TOOLS = ("write", "edit", "apply_patch")
EXEC_STORE_ROOTS = ("/var/lib/", "/srv/memory")
# Claude Code's own home (session state, settings) is the CLI's runtime, not a
# store the actor chooses to write; data-flow-allowlist.yaml tracks its row.
RUNTIME_HOMES = ("~/.claude", "~/.claude.json")
SMOKE_FILE = ".lifekit-contract-smoke"
# The smoke probe, run as `sh -c PROBE_SH sh <dir>`: create and remove SMOKE_FILE in
# <dir>. scripts/capability-gauge/write_contract_units.py carries a copy (it runs as
# root and imports nothing from the checkout); a test keeps the two equal.
PROBE_SH = (
    'd="$1"; f="$d/' + SMOKE_FILE + '"; [ -d "$d" ] || exit 11; '
    'if touch "$f" 2>/dev/null; then rm -f "$f"; exit 0; fi; exit 10'
)
SECTIONS = {
    "reads": "reads",
    "writes": "writes",
    "pending writes": "pending",
    "never touches": "never",
}
ISSUE_REF = re.compile(r"(?:\bissue\s+|#|/issues/)\d+", re.I)

df = sys.modules.get("data_flow")
if df is None:
    _spec = importlib.util.spec_from_file_location(
        "data_flow", Path(__file__).resolve().with_name("data-flow.py")
    )
    df = importlib.util.module_from_spec(_spec)
    sys.modules["data_flow"] = df
    _spec.loader.exec_module(df)


# ---------------------------------------------------------------------------
# contracts


@dataclass
class Entry:
    store: str
    path: str
    fmt: str = ""
    writer: str = ""
    reason: str = ""
    line: int = 0


@dataclass
class Contract:
    name: str
    source: str  # repo-relative file
    line: int
    runs_as: str = ""
    reads: list[Entry] = field(default_factory=list)
    writes: list[Entry] = field(default_factory=list)
    pending: list[Entry] = field(default_factory=list)
    never: list[Entry] = field(default_factory=list)

    @property
    def where(self) -> str:
        return f"{self.source}:{self.line}"


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _path_cell(cell: str) -> str:
    ticked = re.findall(r"`([^`]+)`", cell)
    return (ticked[0] if ticked else cell).strip()


def parse_contracts(text: str, source: str) -> list[Contract]:
    """The `## <actor>` sections of one data-contract.md."""
    out: list[Contract] = []
    cur: Contract | None = None
    table: str | None = None
    header: list[str] | None = None
    for i, raw in enumerate(text.splitlines(), 1):
        ln = raw.strip()
        if ln.startswith("## "):
            cur = Contract(ln[3:].strip().strip("`"), source, i)
            out.append(cur)
            table, header = None, None
            continue
        if cur is None:
            continue
        if ln.startswith("### "):
            table = SECTIONS.get(ln[4:].strip().lower())
            header = None
            continue
        m = re.match(r"^runs as:\s*`?([\w.-]+)`?", ln, re.I)
        if m:
            cur.runs_as = m.group(1)
            continue
        if table is None or not ln.startswith("|"):
            if not ln.startswith("|"):
                header = None
            continue
        cells = _cells(ln)
        if header is None:
            header = [c.lower() for c in cells]
            continue
        if all(set(c) <= set("-: ") for c in cells):
            continue
        cols = dict(zip(header, cells))
        e = Entry(
            store=cols.get("store", "").strip("`"),
            path=_path_cell(cols.get("path", "")),
            fmt=cols.get("format", ""),
            writer=cols.get("writer", "").strip("`- "),
            reason=cols.get("reason", ""),
            line=i,
        )
        getattr(cur, table).append(e)
    return out


def load_contracts(path: Path, repo: Path) -> list[Contract]:
    if not path.is_file():
        return []
    return parse_contracts(path.read_text(), str(path.relative_to(repo)))


# ---------------------------------------------------------------------------
# paths


def norm(path: str) -> str:
    """A unit placeholder home as the table writes it: a firstmate home is
    `<home>`, any other `__*HOME__` is `~`."""
    path = re.sub(r"__(FM|INBOX)_HOME__", "<home>", path)
    path = re.sub(r"__[A-Z_]*HOME__", "~", path)
    return path.rstrip("/") or "/"


def _alts(path: str) -> list[str]:
    return df._braces(norm(path))


def under(path: str, base: str) -> bool:
    """`path` is `base` or sits beneath it; `base` may be a glob or carry {a,b}."""
    for p in _alts(path):
        for b in _alts(base):
            b = re.sub(r"<(?!home>)[^>]+>", "*", b)
            for anc in df._ancestors(p):
                if anc == b or fnmatch.fnmatchcase(anc, b):
                    return True
    return False


def overlaps(a: str, b: str) -> bool:
    return under(a, b) or under(b, a)


def row_covers(row, path: str) -> bool:
    """The contract path is the row's path, or under it (the row's own text)."""
    if row.patterns:
        return any(under(path, p) for p in row.patterns)
    return path.strip() in row.path_cell


def row_formats(cell: str) -> set[str]:
    return {f.strip().lower() for f in cell.split(",") if f.strip()}


# ---------------------------------------------------------------------------
# actors


@dataclass
class Unit:
    rel: str
    name: str
    writes: list[tuple[str, str]]  # (path, directive)
    exec_paths: list[str]
    user: str
    strict: bool
    read_only: list[str] = field(default_factory=list)  # ReadOnlyPaths=


def unit_info(path: Path, repo: Path) -> Unit:
    d = df.parse_unit(path.read_text())
    writes = [(norm(p), how) for p, how in df.unit_paths(d)]
    for v in d.get("ReadWritePaths", []):
        for p in v.split():
            p = p.lstrip("-+")
            if p.startswith("__"):
                writes.append((norm(p), "ReadWritePaths"))
    writes = [
        (p, how)
        for p, how in writes
        if not df.excluded(p) and not any(under(p, h) for h in RUNTIME_HOMES)
    ]
    exec_paths: list[str] = []
    for v in d.get("ExecStart", []):
        try:
            toks = shlex.split(v.lstrip("-+!@:"))
        except ValueError:
            toks = v.split()
        for t in toks[1:]:
            t = t.split("=", 1)[1] if t.startswith("--") and "=" in t else t
            if t.startswith(EXEC_STORE_ROOTS) and not df.excluded(t):
                exec_paths.append(t.rstrip("/"))
    return Unit(
        rel=str(path.relative_to(repo)),
        name=path.name,
        writes=writes,
        exec_paths=exec_paths,
        user=(d.get("User") or [""])[-1],
        strict=any(v.strip() == "strict" for v in d.get("ProtectSystem", [])),
        read_only=[
            p.lstrip("-+").rstrip("/")
            for v in d.get("ReadOnlyPaths", [])
            for p in v.split()
            if p.lstrip("-+").startswith("/")
        ],
    )


def agent_tools(agent_json: Path, agent_id: str) -> dict:
    doc = json.loads(agent_json.read_text())
    return (((doc.get("agents") or {}).get("entries") or {}).get(agent_id) or {}).get(
        "tools"
    ) or {}


def denies_fs_writes(tools: dict) -> bool:
    deny = set(tools.get("deny") or [])
    return "group:fs" in deny or all(t in deny for t in FS_WRITE_TOOLS)


def gateway_mounts(repo: Path) -> dict[str, list[tuple[str, str, bool]]]:
    yaml, loader = df._yaml()
    doc = yaml.load((repo / GATEWAY_COMPOSE).read_text(), Loader=loader) or {}
    services = doc.get("services") or {}
    return {
        name: [(df.subst(s), t, ro) for s, t, ro in df._compose_mounts(services[name])]
        for name in GATEWAY_SERVICES
        if name in services
    }


def manifest_jobs(repo: Path) -> list[dict]:
    yaml, loader = df._yaml()
    doc = yaml.load((repo / "scripts/cron/manifest.yaml").read_text(), Loader=loader)
    return [j for j in (doc or {}).get("jobs") or [] if isinstance(j, dict)]


@dataclass
class External:
    """An actor defined in another repository, and its contract read from there."""

    actor: str
    where: str  # <repo>:<path>
    contract: Contract | None = None
    error: str = ""
    awaiting: str = ""  # the note while its table has not landed, else ""
    local: bool = False  # read from a --contract file, not the repository


def repo_url(repo: str) -> str:
    """`owner/name` is a GitHub repository; anything else is a git URL or path."""
    if re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        return f"https://github.com/{repo}.git"
    return repo


def fetch_repo_file(repo: str, ref: str, path: str) -> str | None:
    """`path` at the tip of `ref` in `repo`, or None when the file is not there;
    an unreadable repository raises (the same shallow, blob-less clone as the map)."""
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(
            [
                "git",
                "clone",
                "--quiet",
                "--depth",
                "1",
                "--branch",
                ref,
                "--filter=blob:none",
                "--no-checkout",
                repo_url(repo),
                tmp,
            ],
            check=True,
            capture_output=True,
            timeout=120,
        )
        r = subprocess.run(
            ["git", "-C", tmp, "show", f"HEAD:{path}"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        return r.stdout if r.returncode == 0 else None


def load_external(
    registry: Path, overrides: dict[str, Path], today, fetch=fetch_repo_file
) -> tuple[dict[str, External], list[Contract]]:
    """The external actors of `registry` with their contracts, and any section in
    their files that names another actor."""
    if not registry.is_file():
        return {}, []
    yaml, loader = df._yaml()
    doc = yaml.load(registry.read_text(), Loader=loader) or {}
    out: dict[str, External] = {}
    orphans: list[Contract] = []
    for i, e in enumerate(doc.get("actors") or [], 1):
        if not isinstance(e, dict) or not all(
            e.get(k) for k in ("actor", "repo", "path")
        ):
            raise ValueError(
                f"{registry.name}: actors entry {i} needs `actor`, `repo` and `path`"
            )
        name, path = str(e["actor"]), str(e["path"])
        ext = External(name, f"{e['repo']}:{path}")
        aw = e.get("awaiting")
        if aw is not None:
            if not isinstance(aw, dict) or not (
                aw.get("reason") and aw.get("remove_by")
            ):
                raise ValueError(
                    f"{registry.name}: {name}'s `awaiting` needs `reason` and `remove_by`"
                )
            due = df._date(aw["remove_by"])
            tag = "EXPIRED " if due < today else ""
            ext.awaiting = (
                f"awaiting {tag}(remove by {due}): external {name} ({ext.where})"
                f" - {aw['reason']}"
            )
        ext.local = name in overrides
        source = str(overrides[name]) if ext.local else ext.where
        try:
            if ext.local:
                text = overrides[name].read_text()
            else:
                text = fetch(str(e["repo"]), str(e.get("ref") or "main"), path)
        except (OSError, subprocess.SubprocessError) as err:
            msg = (getattr(err, "stderr", None) or b"").strip()
            msg = msg.decode(errors="replace") if isinstance(msg, bytes) else msg
            ext.error = f"cannot read {source}: {msg.splitlines()[-1] if msg else err}"
            out[name] = ext
            continue
        if text is None:
            ext.error = f"{ext.where} does not exist"
        else:
            cs = parse_contracts(text, source)
            ext.contract = next((c for c in cs if c.name == name), None)
            orphans += [c for c in cs if c.name != name]
            if ext.contract is None:
                ext.error = f"no `## {name}` section in {source}"
        out[name] = ext
    return out, orphans


@dataclass
class Fleet:
    agents: dict[str, Contract | None]
    agent_dirs: dict[str, Path]
    jobs: dict[str, dict]
    job_contracts: dict[str, Contract]
    units: dict[str, Unit]
    unit_contracts: dict[str, Contract]
    orphans: list[Contract]
    mounts: dict[str, list[tuple[str, str, bool]]]
    external: dict[str, External] = field(default_factory=dict)


def load_fleet(repo: Path) -> Fleet:
    agents: dict[str, Contract | None] = {}
    agent_dirs: dict[str, Path] = {}
    orphans: list[Contract] = []
    for d in sorted((repo / "defaults/agents").iterdir()):
        if not (d / "agent.json").is_file():
            continue
        agent_dirs[d.name] = d
        cs = load_contracts(d / CONTRACT, repo)
        agents[d.name] = next((c for c in cs if c.name == d.name), None)
        orphans += [c for c in cs if c.name != d.name]

    jobs = {j["name"]: j for j in manifest_jobs(repo) if j.get("name")}
    job_contracts: dict[str, Contract] = {}
    for c in load_contracts(repo / "scripts/cron" / CONTRACT, repo):
        (job_contracts.__setitem__(c.name, c) if c.name in jobs else orphans.append(c))

    units: dict[str, Unit] = {}
    unit_contracts: dict[str, Contract] = {}
    unit_files = sorted((repo / "scripts").rglob("*.service"))
    by_dir: dict[Path, list[Path]] = {}
    for u in unit_files:
        by_dir.setdefault(u.parent, []).append(u)
    for d, files in by_dir.items():
        names = {u.name for u in files}
        for c in load_contracts(d / CONTRACT, repo):
            if c.name in names:
                unit_contracts[str((d / c.name).relative_to(repo))] = c
            else:
                orphans.append(c)
        for u in files:
            units[str(u.relative_to(repo))] = unit_info(u, repo)
    return Fleet(
        agents,
        agent_dirs,
        jobs,
        job_contracts,
        units,
        unit_contracts,
        orphans,
        gateway_mounts(repo),
    )


# ---------------------------------------------------------------------------
# the gate


def check(fleet: Fleet, rows: list, notes: list[str] | None = None) -> list[str]:
    """The gate's failures; a paused cron row's undeclared write and every pending
    write go to `notes`."""
    by_store = {r.store: r for r in rows}
    fails: list[str] = []
    notes = notes if notes is not None else []

    def fail(kind: str, where: str, msg: str) -> None:
        fails.append(f"{kind}: {where}: {msg}")

    contracts: list[tuple[str, Contract]] = []
    for aid, c in fleet.agents.items():
        if c is None:
            fail(
                "missing",
                f"defaults/agents/{aid}",
                f"no `## {aid}` section in {CONTRACT}",
            )
        else:
            contracts.append((f"agent {aid}", c))
    for name in fleet.jobs:
        c = fleet.job_contracts.get(name)
        if c is None:
            fail(
                "missing",
                "scripts/cron/manifest.yaml",
                f"row {name} has no `## {name}` section in scripts/cron/{CONTRACT}",
            )
        else:
            contracts.append((f"cron {name}", c))
    for rel in fleet.units:
        c = fleet.unit_contracts.get(rel)
        if c is None:
            fail(
                "missing",
                rel,
                f"no `## {Path(rel).name}` section in {Path(rel).parent}/{CONTRACT}",
            )
        else:
            contracts.append((f"unit {rel}", c))
    for name, ext in fleet.external.items():
        if ext.contract is not None:
            contracts.append((f"external {name}", ext.contract))
            if ext.awaiting and not ext.local:
                notes.append(
                    f"external {name}: its contract is in place, drop `awaiting` from "
                    f"{EXTERNAL.name}"
                )
        elif ext.awaiting and not ext.local:
            notes.append(f"{ext.awaiting} [{ext.error}]")
        else:
            fail("missing", ext.where, ext.error)
    for c in fleet.orphans:
        fail("missing", c.where, f"section `{c.name}` names no actor beside it")

    # vocabulary and never-touches, every contract
    for _who, c in contracts:
        for kind in ("reads", "writes", "pending", "never"):
            for e in getattr(c, kind):
                where = f"{c.source}:{e.line}"
                row = by_store.get(e.store)
                if row is None:
                    fail(
                        "vocabulary",
                        where,
                        f"store `{e.store}` has no Data flow row",
                    )
                    continue
                if not e.path or not row_covers(row, e.path):
                    fail(
                        "vocabulary",
                        where,
                        f"path `{e.path}` is not row `{e.store}`'s path ({row.path_cell})",
                    )
                if kind in ("writes", "pending"):
                    # "not read" pins no format: nobody reads the store.
                    want = row_formats(getattr(row, "fmt", "") or "") - {"not read"}
                    got = row_formats(e.fmt)
                    if want and not got <= want:
                        fail(
                            "vocabulary",
                            where,
                            f"format `{e.fmt}` is not one row `{e.store}` names ({', '.join(sorted(want))})",
                        )
        for e in c.pending:
            where = f"{c.source}:{e.line}"
            if not ISSUE_REF.search(e.reason):
                fail(
                    "pending",
                    where,
                    f"pending write `{e.path}` names no follow-up issue in its Reason",
                )
            else:
                notes.append(
                    f"pending: {where}: {e.store} `{e.path}` ({e.writer or 'direct'}) - {e.reason}"
                )
        for e in c.writes:
            for n in c.never:
                if e.path and n.path and under(e.path, n.path):
                    fail(
                        "never",
                        f"{c.source}:{e.line}",
                        f"`{e.path}` is under never-touched `{n.path}`",
                    )

    # units: every write path the unit file names is declared
    for rel, u in fleet.units.items():
        c = fleet.unit_contracts.get(rel)
        if c is None:
            continue
        for p, how in u.writes:
            # Under, not overlapping: a sandbox wider than the declared write is an
            # undeclared write.
            if not any(under(p, e.path) for e in c.writes):
                fail(
                    "undeclared",
                    rel,
                    f"{how} `{p}` is not in its Writes ({c.where})",
                )
        for p in u.exec_paths:
            if not any(overlaps(p, e.path) for e in c.writes + c.reads):
                fail(
                    "undeclared",
                    rel,
                    f"ExecStart path `{p}` is in neither its Reads nor its Writes ({c.where})",
                )

    # cron rows: a row writes only what its agent declares
    for name, job in fleet.jobs.items():
        c = fleet.job_contracts.get(name)
        if c is None:
            continue
        aid = job.get("agent") or c.runs_as
        if not aid:
            fail(
                "missing",
                c.where,
                "the manifest gives this row no agent: add `Runs as: <agent>`",
            )
            continue
        ac = fleet.agents.get(aid)
        if ac is None:
            if aid not in fleet.agents:
                fail("missing", c.where, f"runs as `{aid}`, which has no agent here")
            continue
        for e, declared in [(e, ac.writes) for e in c.writes] + [
            (e, ac.pending) for e in c.pending
        ]:
            if any(a.store == e.store and under(e.path, a.path) for a in declared):
                continue
            msg = f"row {name} writes `{e.store}` `{e.path}`, which agent {aid} does not declare ({ac.where})"
            if job.get("enabled") is False:
                notes.append(f"paused: {c.source}:{e.line}: {msg}")
            else:
                fail("undeclared", f"{c.source}:{e.line}", msg)

    # agents: the fs write tools are denied where no direct write is declared
    for aid, c in fleet.agents.items():
        if c is None:
            continue
        direct = [e for e in c.writes if not e.writer]
        tools = agent_tools(fleet.agent_dirs[aid] / "agent.json", aid)
        if not direct and not denies_fs_writes(tools):
            fail(
                "tools",
                f"defaults/agents/{aid}/agent.json",
                "the contract declares no direct file write: deny group:fs (or write, edit, apply_patch)",
            )

    # the gateway's vault mounts
    agent_writes = [(aid, e) for aid, c in fleet.agents.items() if c for e in c.writes]
    for svc, mounts in fleet.mounts.items():
        vault = [m for m in mounts if m[1].rstrip("/") == VAULT_TARGET]
        if not vault:
            fail("mount", f"{GATEWAY_COMPOSE} services.{svc}", "no vault mount")
            continue
        root = vault[0][0].rstrip("/")
        if not vault[0][2]:
            fail(
                "mount",
                f"{GATEWAY_COMPOSE} services.{svc}",
                f"the vault {root} is mounted read-write: mount it `:ro` and give a declared writer its own path",
            )
        rw = [m for m in mounts if not m[2] and under(m[0], root)]
        for src, dst, _ro in rw:
            served = [e for _a, e in agent_writes if under(e.path, src)]
            if not served:
                fail(
                    "mount",
                    f"{GATEWAY_COMPOSE} services.{svc}",
                    f"read-write `{src}:{dst}` is under the vault and no agent declares a write there",
                )
            elif not any(norm(_probe_dir(e.path)) == norm(src) for e in served):
                fail(
                    "mount",
                    f"{GATEWAY_COMPOSE} services.{svc}",
                    f"read-write `{src}:{dst}` is wider than the vault write it serves: "
                    f"bind only `{_probe_dir(served[0].path)}`, the declared path's own directory",
                )
        if svc == GATEWAY_SERVICES[0]:
            for aid, e in agent_writes:
                if under(e.path, root) and not any(under(e.path, m[0]) for m in rw):
                    fail(
                        "mount",
                        f"defaults/agents/{aid}/{CONTRACT}:{e.line}",
                        f"declares a vault write `{e.path}` the gateway mounts read-only",
                    )
            for aid, c in fleet.agents.items():
                for e in c.pending if c else []:
                    if under(e.path, root) and any(under(e.path, m[0]) for m in rw):
                        fail(
                            "pending",
                            f"defaults/agents/{aid}/{CONTRACT}:{e.line}",
                            f"pending vault write `{e.path}` is under a read-write mount: it lands, declare it under Writes",
                        )
    return fails


def provisional_rows(path: Path, rows: list, today) -> tuple[list, list[str]]:
    """The allowlist's `rows:`: a store, path or format the contracts name before
    the vault's table has it. Each needs `store`, `path` or `format`, and `remove_by`;
    an entry for an existing row adds its path and formats to that row."""
    notes: list[str] = []
    if not path.exists():
        return rows, notes
    yaml, loader = df._yaml()
    doc = yaml.load(path.read_text(), Loader=loader) or {}
    by_store = {r.store: r for r in rows}
    for i, e in enumerate(doc.get("rows") or [], 1):
        if not isinstance(e, dict) or not e.get("store") or not e.get("remove_by"):
            raise ValueError(
                f"{path.name}: rows entry {i} needs `store` and `remove_by`"
            )
        due = df._date(e["remove_by"])
        tag = "EXPIRED " if due < today else ""
        notes.append(
            f"provisional row {tag}(remove by {due}): {e['store']} {e.get('path', '')} "
            f"{e.get('format', '')} - {e.get('reason', '')}".rstrip()
        )
        row = by_store.get(e["store"])
        if row is None:
            row = df.make_row(e["store"], f"`{e.get('path', '')}`", 0)
            row.fmt = ""
            rows.append(row)
            by_store[row.store] = row
        elif e.get("path"):
            row.patterns += df.make_row(row.store, f"`{e['path']}`", 0).patterns
        if e.get("format"):
            row.fmt = ", ".join(filter(None, [row.fmt, str(e["format"])]))
    return rows, notes


def rows_with_formats(map_text: str) -> list:
    """parse_table's rows, each with the Format cell attached as `.fmt`."""
    rows = df.parse_table(map_text)
    lines = map_text.splitlines()
    start = next(
        i for i, ln in enumerate(lines) if ln.strip().lower() == "## data flow"
    )
    header = next(
        [c.lower() for c in _cells(ln)]
        for ln in lines[start:]
        if ln.strip().startswith("|")
    )
    for r in rows:
        cols = dict(zip(header, _cells(lines[r.line - 1])))
        r.fmt = cols.get("format", "")
    return rows


# ---------------------------------------------------------------------------
# smokes


def to_container(path: str, mounts: list[tuple[str, str, bool]]) -> str | None:
    best = None
    for src, dst, _ro in mounts:
        s = src.rstrip("/")
        if path == s or path.startswith(s + "/"):
            if best is None or len(s) > len(best[0]):
                best = (s, dst.rstrip("/"))
    return best[1] + path[len(best[0]) :] if best else None


def _probe_dir(path: str) -> str:
    p = df._braces(path)[0]
    p = df.literal_prefix(p) if any(c in p for c in "*?[") else p
    return p if not re.search(r"\.\w+$", Path(p).name) else str(Path(p).parent)


def smokes(fleet: Fleet) -> list[dict]:
    out: list[dict] = []
    gw = fleet.mounts.get(GATEWAY_SERVICES[0], [])

    def probe(cmd_prefix: list[str], d: str) -> str:
        return shlex.join([*cmd_prefix, "sh", "-c", PROBE_SH, "sh", d])

    def in_gateway(entries: list[Entry]) -> str | None:
        return next(
            (
                to_container(_probe_dir(e.path), gw)
                for e in entries
                if e.path.startswith("/") and to_container(_probe_dir(e.path), gw)
            ),
            None,
        )

    prefix = ["docker", "exec", GATEWAY_CONTAINER]

    def gateway_smoke(cls: str, actor: str, ok: str | None, no: str, **extra) -> dict:
        return {
            "capability": "write-contract",
            "agent": actor,
            "class": cls,
            "mechanism": "mount",
            **extra,
            "allowed": ok and {"path": ok, "command": probe(prefix, ok)},
            "refused": {"path": no, "command": probe(prefix, no)},
        }

    for aid, c in fleet.agents.items():
        if c is None:
            continue
        no = in_gateway(c.never)
        if no:
            out.append(gateway_smoke("agent", aid, in_gateway(c.writes), no))
    for name, c in fleet.job_contracts.items():
        job = fleet.jobs.get(name) or {}
        agent = job.get("agent") or c.runs_as
        ac = fleet.agents.get(agent)
        if job.get("enabled") is False or ac is None:
            continue
        ok, no = in_gateway(c.writes), in_gateway(ac.never)
        if ok and no:
            out.append(gateway_smoke("cron", name, ok, no, runs_as=agent))
    for rel, u in fleet.units.items():
        c = fleet.unit_contracts.get(rel)
        if c is None or not u.strict:
            continue
        rwp = [
            p
            for p, how in u.writes
            if how in ("ReadWritePaths", "StateDirectory") and p.startswith("/")
        ]
        ro = u.read_only
        ok = next((e.path for e in c.writes if e.path.startswith("/")), None)
        # The first never path the sandbox refuses: outside its ReadWritePaths,
        # or under a ReadOnlyPaths= that narrows them (issue 959).
        no = next(
            (
                e.path
                for e in c.never
                if e.path.startswith("/")
                and (
                    not any(under(_probe_dir(e.path), p) for p in rwp)
                    or any(under(_probe_dir(e.path), p) for p in ro)
                )
            ),
            None,
        )
        if not (ok and no) or "__" in (u.user or "") or not u.user:
            continue
        unit_prefix = [
            "sudo",
            "systemd-run",
            "--wait",
            "--pipe",
            "--quiet",
            f"--uid={u.user}",
            "-p",
            "ProtectSystem=strict",
        ] + [x for p in rwp for x in ("-p", f"ReadWritePaths={p}")]
        unit_prefix += [x for p in ro for x in ("-p", f"ReadOnlyPaths={p}")]
        okd, nod = _probe_dir(ok), _probe_dir(no)
        out.append(
            {
                "capability": "write-contract",
                "agent": u.name.removesuffix(".service"),
                "class": "unit",
                "mechanism": "fs-sandbox",
                "user": u.user,
                "read_write_paths": rwp,
                "read_only_paths": ro,
                "allowed": {"path": okd, "command": probe(unit_prefix, okd)},
                "refused": {"path": nod, "command": probe(unit_prefix, nod)},
            }
        )
    return out


# ---------------------------------------------------------------------------
# main


def _override(value: str) -> tuple[str, Path]:
    actor, sep, path = value.partition("=")
    if not sep or not actor or not path:
        raise ValueError(f"--contract wants ACTOR=FILE, got `{value}`")
    return actor, Path(path)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--map", help="system-map.md to read instead of fetching dsdevq/memory main"
    )
    ap.add_argument("--repo", default=str(REPO))
    ap.add_argument("--allowlist", default=str(ALLOWLIST))
    ap.add_argument(
        "--external",
        default=str(EXTERNAL),
        help="the registry of actors defined in another repository",
    )
    ap.add_argument(
        "--contract",
        action="append",
        default=[],
        metavar="ACTOR=FILE",
        help="read an external actor's contract from FILE instead of its repository",
    )
    ap.add_argument("--today", help="YYYY-MM-DD (tests)")
    ap.add_argument(
        "--smokes",
        action="store_true",
        help="print the per-actor smoke definitions as JSON (no map needed)",
    )
    args = ap.parse_args(argv)
    repo = Path(args.repo).resolve()
    try:
        fleet = load_fleet(repo)
    except (OSError, ValueError) as err:
        print(f"actor-contracts: FAIL - {err}", file=sys.stderr)
        return 2
    if args.smokes:
        print(json.dumps(smokes(fleet), indent=2))
        return 0
    today = dt.date.fromisoformat(args.today) if args.today else dt.date.today()
    try:
        rows = rows_with_formats(df.fetch_map(args.map))
    except (OSError, subprocess.SubprocessError, ValueError) as err:
        print(
            f"actor-contracts: FAIL - cannot read the system map: {err}",
            file=sys.stderr,
        )
        return 2
    try:
        rows, notes = provisional_rows(Path(args.allowlist), rows, today)
    except ValueError as err:
        print(f"actor-contracts: FAIL - {err}", file=sys.stderr)
        return 2
    try:
        overrides = dict(_override(v) for v in args.contract)
        fleet.external, orphans = load_external(Path(args.external), overrides, today)
    except ValueError as err:
        print(f"actor-contracts: FAIL - {err}", file=sys.stderr)
        return 2
    unknown = sorted(set(overrides) - set(fleet.external))
    if unknown:
        print(
            f"actor-contracts: FAIL - --contract names no external actor: {', '.join(unknown)}",
            file=sys.stderr,
        )
        return 2
    fleet.orphans += orphans
    fails = check(fleet, rows, notes)
    n = (
        sum(1 for c in fleet.agents.values() if c)
        + len(fleet.job_contracts)
        + len(fleet.unit_contracts)
        + sum(1 for e in fleet.external.values() if e.contract)
    )
    print(
        f"actor-contracts: {len(fleet.agents)} agent(s), {len(fleet.jobs)} cron row(s), "
        f"{len(fleet.units)} unit(s), {len(fleet.external)} external actor(s); "
        f"{n} contract(s)"
    )
    for n in notes:
        print(f"  {n}")
    for f in fails:
        print(f"  FAIL {f}")
    if fails:
        print(
            "actor-contracts: FAIL - declare the write in the actor's data-contract.md with a "
            'Data flow store, or stop the write (docs/runbook.md "Actor data contracts")'
        )
        return 1
    print("actor-contracts: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
