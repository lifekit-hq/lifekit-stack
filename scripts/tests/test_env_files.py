"""Each env file the render writes holds what its reader reads, and no more.

Intent: one env file per compose project in place of the one shared
stack.env, the last gap the deploy-split plan names against the ecosystem
decoupling page. scripts/secrets/env-files.txt routes each key of the master
file; this test holds it to the master file's key names and to what each
reader reads, so a compose file that starts reading a master key fails here
until its project's file gets it, and a file never keeps a key its reader
dropped. No value is read: key names are plaintext in a sops dotenv file.
"""

from __future__ import annotations

import functools
import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts/lib"))
import env_files  # noqa: E402

MASTER = REPO / "secrets/lifekit.env.sops"
MANIFEST = REPO / "scripts/secrets/env-files.txt"
OFFBOX = REPO / "scripts/offbox-backup/offbox_backup.py"

# The render drops these whatever the manifest says (render-stack-env.sh).
NEVER_RENDERED = re.compile(r"^(PARKED_|GITHUB_APP_PRIVATE_KEY$)")
# `$${X}` is compose's escape for a literal `${X}`, not an interpolation.
INTERPOLATION_RE = re.compile(r"(?<!\$)\$\{([A-Z][A-Z0-9_]*)")


class _TagTolerantLoader(yaml.SafeLoader):
    """Reads compose's `!reset` / `!override` as their plain values."""


_TagTolerantLoader.add_multi_constructor(
    "!",
    lambda loader, suffix, node: (
        loader.construct_sequence(node)
        if isinstance(node, yaml.SequenceNode)
        else loader.construct_mapping(node)
        if isinstance(node, yaml.MappingNode)
        else loader.construct_scalar(node)
    ),
)


def compose_reads(text: str) -> set[str]:
    """Names one compose file reads from its env file: every `${NAME}`
    interpolation outside a comment line, and the variable a top-level secret
    or config takes with `environment:`."""
    names = {
        name
        for line in text.splitlines()
        if not line.lstrip().startswith("#")
        for name in INTERPOLATION_RE.findall(line)
    }
    doc = yaml.load(text, Loader=_TagTolerantLoader) or {}
    for section in ("secrets", "configs"):
        for entry in (doc.get(section) or {}).values():
            if isinstance(entry, dict) and entry.get("environment"):
                names.add(entry["environment"])
    return names


def compose_project(path: Path) -> str:
    """The compose project a file belongs to: its own `name:`; for an overlay,
    the name of docker-compose.yml beside it; else the folder's name, which
    is compose's default for a file without one."""
    for candidate in (path, path.with_name("docker-compose.yml")):
        if candidate.is_file():
            m = re.search(r"^name:\s*(\S+)", candidate.read_text(), re.M)
            if m:
                return m.group(1)
    return path.parent.name


def compose_files() -> list[Path]:
    tracked = subprocess.run(
        ["git", "ls-files", "compose"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    return [
        REPO / p
        for p in tracked
        if p.endswith((".yml", ".yaml"))
        and re.search(r"^services:", (REPO / p).read_text(), re.M)
    ]


def master_keys() -> list[str]:
    return [
        line.split("=", 1)[0]
        for line in MASTER.read_text().splitlines()
        if line and not line.startswith("#") and not line.startswith("sops_")
    ]


def manifest() -> dict[str, list[str]]:
    routes: dict[str, list[str]] = {}
    for n, line in enumerate(MANIFEST.read_text().splitlines(), 1):
        words = line.split("#", 1)[0].split()
        if not words:
            continue
        key, files = words[0], words[1:]
        assert key not in routes, f"env-files.txt:{n}: {key} has a second line"
        assert files, f"env-files.txt:{n}: {key} names no env file (`-` for none)"
        assert (
            files == ["-"] or "-" not in files
        ), f"env-files.txt:{n}: `-` stands alone"
        routes[key] = [] if files == ["-"] else files
    return routes


def offbox_reads() -> set[str]:
    spec = importlib.util.spec_from_file_location("offbox_backup", OFFBOX)
    ob = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ob)
    return {*ob.R2_KEYS, ob.IDENTITY_KEY, *ob.SETTING_KEYS}


def readers() -> dict[str, set[str]]:
    """Env file name -> the names its reader reads."""
    reads: dict[str, set[str]] = {"offbox-backup": offbox_reads()}
    for path in compose_files():
        reads.setdefault(compose_project(path), set()).update(
            compose_reads(path.read_text())
        )
    return reads


@functools.cache
def _routes() -> tuple[dict[str, list[str]], dict[str, set[str]]]:
    return manifest(), readers()


def write_env_files(secrets: Path, text: str) -> Path:
    """Write `text` the way scripts/secrets/render-stack-env.sh does: each line
    into the env files scripts/secrets/env-files.txt routes its key to, and
    every routed file, empty or not. A key the master file does not hold today
    goes where scripts/tests/test_env_files.py would require its line to send
    it: to each project that reads it."""
    routes, reads = _routes()
    files: dict[str, str] = {n: "" for names in routes.values() for n in names}
    for line in text.splitlines():
        key = line.split("=", 1)[0]
        to = routes.get(key) or [n for n, names in reads.items() if key in names]
        assert to, f"{key}: no env file would hold it"
        for name in to:
            files[name] += line + "\n"
    (secrets / "env").mkdir(parents=True, exist_ok=True)
    for name, body in files.items():
        (secrets / "env" / f"{name}.env").write_text(body)
    return secrets


def test_every_rendered_master_key_has_one_line():
    rendered = [k for k in master_keys() if not NEVER_RENDERED.match(k)]
    routes = manifest()
    assert not (set(rendered) - set(routes)), (
        "keys of secrets/lifekit.env.sops with no line in scripts/secrets/env-files.txt: "
        f"{sorted(set(rendered) - set(routes))}"
    )
    assert not (set(routes) - set(rendered)), (
        "lines in scripts/secrets/env-files.txt for keys the master file does not "
        f"hold or the render never writes: {sorted(set(routes) - set(rendered))}"
    )


def test_each_env_file_holds_what_its_reader_reads():
    reads = readers()
    routes = manifest()
    wrong = []
    for key, files in sorted(routes.items()):
        want = sorted(name for name, names in reads.items() if key in names)
        if sorted(files) != want:
            wrong.append(f"{key}: listed for {files or '-'}, read by {want or '-'}")
    assert not wrong, (
        "scripts/secrets/env-files.txt disagrees with what each reader reads:\n  "
        + "\n  ".join(wrong)
    )
    named = {f for files in routes.values() for f in files}
    without = sorted(set(reads) - named)
    assert (
        not without
    ), f"readers with no env file (no master key routed to them): {without}"


def test_compose_reads_sees_interpolations_and_environment_secrets():
    # Lines copied from compose/docker-compose.yml and compose/identity's: a
    # nested default, a reference inside a comment, and the secret prometheus
    # takes from the environment rather than from a `${NAME}`.
    text = (
        "services:\n"
        "  grafana:\n"
        "    environment:\n"
        "      TELEGRAM_BOT_TOKEN: ${DEVCLAW_BOT_TOKEN:-${TELEGRAM_BOT_TOKEN:-}}\n"
        "      # ${IDENTITY_ENDPOINT}/oidc. Set by scripts/deploy.sh; empty here\n"
        "      TZ: ${OPENCLAW_TZ:-UTC}\n"
        "secrets:\n"
        "  openclaw_gateway_token:\n"
        "    environment: OPENCLAW_GATEWAY_TOKEN\n"
    )
    assert compose_reads(text) == {
        "DEVCLAW_BOT_TOKEN",
        "TELEGRAM_BOT_TOKEN",
        "OPENCLAW_TZ",
        "OPENCLAW_GATEWAY_TOKEN",
    }


def test_a_reader_falls_back_to_the_shared_file_only_while_its_own_is_missing(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("LIFEKIT_SECRETS_DIR", str(tmp_path))
    own = tmp_path / "env/wger.env"
    # A fresh host, before any render.
    assert env_files.env_file_of("wger") == own
    # The deploy of the merge, before the first render that splits the file.
    (tmp_path / "stack.env").write_text("WGER_SECRET_KEY=k\n")
    assert env_files.env_file_of("wger") == tmp_path / "stack.env"
    # Once the project's own file exists, a shared file beside it (an undo's
    # render writes one again) is never read.
    own.parent.mkdir()
    own.write_text("WGER_SECRET_KEY=k\n")
    assert env_files.env_file_of("wger") == own
