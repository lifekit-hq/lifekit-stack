"""Read and validate scripts/skills/manifest.yaml for reconcile.py.

Split out of reconcile.py to keep both under the repository's file-length limit.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
SOURCES = {"workspace": "openclaw-workspace", "managed": "openclaw-managed"}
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


def load_manifest(path: Path) -> list[dict]:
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


def load_unmanaged(path: Path) -> set[tuple[str, tuple[str, ...]]]:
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
