"""scripts/skills/reconcile.py, its install wrapper and its deploy check (issues 842, 912).

`docker` is fake_skill_gateway.py: one gateway that lists each agent's skills from
the host state dir and an openclaw.json-like file, the way `openclaw skills
--agent <id> list --json` does. Most tests run a small manifest of their own
(SKILLS_MANIFEST) over the repo's real skill files; the last ones read the
repo's manifest itself.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
RECONCILE = REPO / "scripts/skills/reconcile.py"
MANIFEST = REPO / "scripts/skills/manifest.yaml"
CHECK = REPO / "scripts/check-skill-declarations.sh"
ENSURE = REPO / "scripts/ensure-skills.sh"
FAKE = Path(__file__).resolve().parent / "fake_skill_gateway.py"

SMALL = """
skills:
  - name: needs-you
    agent: kit
    source: workspace
    enabled: true
    files:
      SKILL.md: "0644"
      needs_you.py: "0755"
  - name: video-eval
    agent: [kit, career]
    source: managed
    enabled: true
    files:
      SKILL.md: "0644"
      video.py: "0755"
"""


class Box:
    def __init__(self, tmp_path: Path, manifest: str = SMALL, agents=("kit", "career")):
        self.tmp = tmp_path
        bindir = tmp_path / "bin"
        bindir.mkdir()
        docker = bindir / "docker"
        docker.write_text(f'#!/bin/sh\nexec {sys.executable} {FAKE} "$@"\n')
        docker.chmod(0o755)
        self.state = tmp_path / "state"
        for a in agents:
            (self.state / "agents" / a / "workspace").mkdir(parents=True)
        self.calls = tmp_path / "calls.jsonl"
        self.config = tmp_path / "openclaw.json"
        self.set_config({})
        self.manifest = tmp_path / "manifest.yaml"
        self.manifest.write_text(manifest)
        self.env = {
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "FAKE_STATE": str(self.state),
            "FAKE_CONFIG": str(self.config),
            "FAKE_CALLS": str(self.calls),
            "OPENCLAW_CONFIG_DIR": str(self.state),
            "SKILLS_MANIFEST": str(self.manifest),
            "LIFEKIT_INSTALLED_DIR": str(tmp_path / "installed"),
        }
        self.env.pop("DOCKER", None)

    def set_config(self, cfg: dict) -> None:
        self.config.write_text(json.dumps(cfg))

    def allow(self, **lists) -> None:
        self.set_config(
            {"agents": {"entries": {a: {"skills": s} for a, s in lists.items()}}}
        )

    def run(self, *args, script=None, **env) -> subprocess.CompletedProcess:
        argv = ["bash", str(script)] if script else [sys.executable, str(RECONCILE)]
        return subprocess.run(
            [*argv, *args], env={**self.env, **env}, capture_output=True, text=True
        )

    def ws(self, agent: str, skill: str) -> Path:
        return self.state / "agents" / agent / "workspace" / "skills" / skill

    def snapshot(self) -> dict:
        return {
            str(p.relative_to(self.state)): (p.read_bytes(), p.stat().st_mode)
            for p in sorted(self.state.rglob("*"))
            if p.is_file()
        }

    def execs(self) -> list[list[str]]:
        if not self.calls.exists():
            return []
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        return [c[2:] for c in calls if c[:1] == ["exec"] and c[2:3] != ["openclaw"]]


def mode(p: Path) -> str:
    return f"0{p.stat().st_mode & 0o777:o}"


# --- install and check --------------------------------------------------------


def test_apply_installs_every_declared_copy_and_the_check_agrees(tmp_path):
    box = Box(tmp_path)
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    nd = box.ws("kit", "needs-you")
    assert (nd / "needs_you.py").read_bytes() == (
        REPO / "skills/needs-you/needs_you.py"
    ).read_bytes()
    assert mode(nd / "needs_you.py") == "0755" and mode(nd / "SKILL.md") == "0644"
    jq = box.state / "skills/video-eval"
    assert mode(jq / "video.py") == "0755" and mode(jq / "SKILL.md") == "0644"
    assert not box.ws("career", "needs-you").exists()
    assert "all 4 skill declarations match live" in r.stdout
    for line in (
        "needs-you @kit",
        "video-eval (shared copy)",
        "video-eval @kit",
        "video-eval @career",
    ):
        assert line in r.stdout


def test_a_second_apply_writes_nothing(tmp_path):
    box = Box(tmp_path)
    assert box.run("apply", "--no-check").returncode == 0
    before = {p: p.stat().st_mtime_ns for p in box.state.rglob("*") if p.is_file()}
    r = box.run("apply", "--no-check")
    assert r.returncode == 0
    assert "updated" not in r.stdout and r.stdout.count("in place") == 2
    assert {
        p: p.stat().st_mtime_ns for p in box.state.rglob("*") if p.is_file()
    } == before


def test_check_reports_file_drift_and_writes_nothing(tmp_path):
    box = Box(tmp_path)
    assert box.run("apply", "--no-check").returncode == 0
    (box.ws("kit", "needs-you") / "needs_you.py").write_text("# edited by hand\n")
    (box.state / "skills/video-eval/video.py").chmod(0o644)
    before = box.snapshot()
    r = box.run("--check")
    assert r.returncode == 1
    assert "needs_you.py differs from the repo" in r.stdout
    assert "video.py mode 0644, want 0755" in r.stdout
    assert "2 skill declaration(s) do not match live" in r.stdout
    assert box.snapshot() == before
    # apply converges it again
    assert box.run("apply").returncode == 0


def test_check_on_an_empty_box_names_what_is_missing(tmp_path):
    box = Box(tmp_path)
    r = box.run("--check")
    assert r.returncode == 1
    assert "not installed at" in r.stdout
    assert "agent kit does not load it" in r.stdout


def test_an_agent_without_a_workspace_is_skipped_by_apply_and_drift_for_the_check(
    tmp_path,
):
    box = Box(tmp_path, agents=("career",))
    r = box.run("apply", "--no-check")
    assert r.returncode == 0
    assert "skip, no workspace for agent kit" in r.stdout
    assert not box.ws("kit", "needs-you").exists()
    r = box.run("--check")
    assert r.returncode == 1
    assert "no workspace for agent kit" in r.stdout
    assert "no skills list for agent kit" in r.stdout  # video-eval @kit: unknown agent


def test_allowlist_drift_prints_the_whole_list_patch(tmp_path):
    box = Box(tmp_path)
    box.allow(kit=["github", "video-eval"], career=["video-eval"])
    r = box.run("apply")
    assert r.returncode == 1
    assert (
        "needs-you @kit" in r.stdout
        and "not on agent kit's skills allowlist" in r.stdout
    )
    assert "video-eval @kit" in r.stdout
    patch = {
        "agents": {
            "entries": {"kit": {"skills": ["github", "video-eval", "needs-you"]}}
        }
    }
    assert json.dumps(patch) in r.stdout
    assert "openclaw config patch --stdin --dry-run" in r.stdout
    assert "career" not in r.stdout.split("allowlist:")[1]
    # the reconciler never writes the allowlist
    assert json.loads(box.config.read_text())["agents"]["entries"]["kit"]["skills"] == [
        "github",
        "video-eval",
    ]


def test_an_unset_allowlist_reads_as_a_hand_edit(tmp_path):
    box = Box(tmp_path)
    assert box.run("apply", "--no-check").returncode == 0
    box.allow(career=["video-eval"])
    # kit has no entry list now, career is fine: both see everything they need.
    assert box.run("--check").returncode == 0
    box.set_config({"agents": {"entries": {"kit": {"skills": []}, "career": {}}}})
    r = box.run("--check")
    assert r.returncode == 1
    assert (
        '{"agents": {"entries": {"kit": {"skills": ["needs-you", "video-eval"]}}}}'
        in r.stdout
    )


def test_a_shadowing_copy_disabled_entry_and_missing_bin_are_drift(tmp_path):
    box = Box(tmp_path)
    assert box.run("apply", "--no-check").returncode == 0
    shadow = box.ws("career", "video-eval")
    shadow.mkdir(parents=True)
    (shadow / "SKILL.md").write_text("---\nname: video-eval\n---\n")
    box.set_config({"skills": {"entries": {"needs-you": {"enabled": False}}}})
    r = box.run("--check", FAKE_INELIGIBLE="video-eval")
    assert r.returncode == 1
    lines = {
        ln.split()[0] + " " + ln.split()[1]: ln
        for ln in r.stdout.splitlines()
        if "@" in ln
    }
    assert (
        "loaded from openclaw-workspace, want openclaw-managed"
        in lines["video-eval @career"]
    )
    assert "disabled (skills.entries.needs-you.enabled)" in lines["needs-you @kit"]
    assert "not eligible (missing bins whisper)" in lines["video-eval @kit"]


def test_a_skill_declared_off_is_drift_while_an_agent_sees_it(tmp_path):
    box = Box(tmp_path, SMALL.replace("enabled: true", "enabled: false", 1))
    assert box.run("apply", "--no-check").returncode == 0
    r = box.run("--check")
    assert r.returncode == 1 and "agent kit sees it, want off" in r.stdout
    box.allow(kit=["video-eval"], career=["video-eval"])
    r = box.run("--check")
    assert r.returncode == 0, r.stdout
    assert "installed, off" in r.stdout


# --- fetches, upstream copies, setup and probes ------------------------------


def fetch_manifest(url: str, sha: str) -> str:
    return f"""
skills:
  - name: youtube-transcript
    agent: [kit, career]
    source: managed
    enabled: true
    files:
      SKILL.md: "0644"
    fetch:
      - file: yt-dlp
        url: {url}
        sha256: "{sha}"
        mode: "0755"
"""


def test_a_fetch_is_checked_and_downloaded_only_when_its_sum_differs(tmp_path):
    blob = tmp_path / "yt-dlp.bin"
    blob.write_bytes(b"#!/bin/sh\necho pinned\n")
    sha = hashlib.sha256(blob.read_bytes()).hexdigest()
    box = Box(tmp_path, fetch_manifest(blob.as_uri(), sha))
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    got = box.state / "skills/youtube-transcript/yt-dlp"
    assert got.read_bytes() == blob.read_bytes() and mode(got) == "0755"
    blob.unlink()  # the pinned copy is in place: nothing is downloaded again
    assert box.run("apply").returncode == 0
    got.write_bytes(b"tampered")
    r = box.run("--check")
    assert r.returncode == 1 and "yt-dlp is not the pinned one" in r.stdout
    r = box.run("apply")
    assert r.returncode == 4 and "FAILED youtube-transcript: fetch yt-dlp" in r.stderr
    assert got.read_bytes() == b"tampered"  # a failed fetch keeps the installed copy


def test_a_fetch_whose_sum_does_not_match_is_refused(tmp_path):
    blob = tmp_path / "yt-dlp.bin"
    blob.write_bytes(b"not the pinned one")
    box = Box(tmp_path, fetch_manifest(blob.as_uri(), "0" * 64))
    r = box.run("apply", "--no-check")
    assert r.returncode == 4 and "does not match its pinned sha256" in r.stderr
    assert not (box.state / "skills/youtube-transcript/yt-dlp").exists()


COMMIT = "a" * 40
UP_FILES = {
    "SKILL.md": b"---\nname: learnharness\n---\n",
    "scripts/graph.py": b"print(1)\n",
}


def upstream_tarball(tmp_path: Path, files: dict[str, bytes]) -> Path:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for rel, data in {**files, "../README.md": b"outside the prefix"}.items():
            info = tarfile.TarInfo(
                f"repo-{COMMIT}/skills/learnharness/{rel}".replace(
                    "learnharness/../", ""
                )
            )
            info.size, info.mode = len(data), 0o755 if rel.endswith(".py") else 0o644
            tar.addfile(info, io.BytesIO(data))
    path = tmp_path / "upstream.tar.gz"
    path.write_bytes(buf.getvalue())
    return path


def upstream_manifest(url: str, files: dict[str, bytes]) -> str:
    sums = "".join(
        f"\n          {rel}: {hashlib.sha256(d).hexdigest()}"
        for rel, d in files.items()
    )
    return f"""
skills:
  - name: learnharness
    agent: kit
    source: workspace
    enabled: true
    upstream:
      url: {url}
      prefix: repo-{COMMIT}/skills/learnharness
      commit: {COMMIT}
      files:{sums}
"""


def test_an_upstream_copy_is_pinned_file_by_file(tmp_path):
    tarball = upstream_tarball(tmp_path, UP_FILES)
    box = Box(tmp_path, upstream_manifest(tarball.as_uri(), UP_FILES))
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    dest = box.ws("kit", "learnharness")
    assert (dest / ".commit").read_text().strip() == COMMIT
    assert (dest / "scripts/graph.py").read_bytes() == UP_FILES["scripts/graph.py"]
    assert mode(dest / "scripts/graph.py") == "0755"
    assert not (dest.parent / "README.md").exists()
    # Python's own cache is not drift; a file upstream does not ship is.
    (dest / "scripts/__pycache__").mkdir()
    (dest / "scripts/__pycache__/graph.cpython-313.pyc").write_bytes(b"x")
    assert box.run("--check").returncode == 0
    (dest / "notes.md").write_text("local edit")
    r = box.run("--check")
    assert r.returncode == 1 and "files upstream does not ship: notes.md" in r.stdout


def test_an_upstream_that_ships_other_files_is_refused_and_the_old_copy_kept(tmp_path):
    tarball = upstream_tarball(tmp_path, UP_FILES)
    box = Box(tmp_path, upstream_manifest(tarball.as_uri(), UP_FILES))
    assert box.run("apply", "--no-check").returncode == 0
    dest = box.ws("kit", "learnharness")
    (dest / ".commit").write_text("b" * 40 + "\n")  # pretend an older pin
    upstream_tarball(tmp_path, {**UP_FILES, "scripts/extra.py": b"x"})
    r = box.run("apply", "--no-check")
    assert r.returncode == 4 and "the manifest pins" in r.stderr
    assert (dest / ".commit").read_text().strip() == "b" * 40
    upstream_tarball(tmp_path, {**UP_FILES, "SKILL.md": b"changed upstream"})
    r = box.run("apply", "--no-check")
    assert r.returncode == 4 and "upstream SKILL.md does not match" in r.stderr


SETUP = """
skills:
  - name: doc-door
    agent: reader
    source: workspace
    enabled: true
    files:
      SKILL.md: "0644"
      door.py: "0755"
    setup:
      - why: the venv
        run: [sh, -c, "echo venv", sh, /home/node/.life-state/doc-door]
      - why: rclone
        run: [python3, "{skill}/door.py", install-rclone]
        optional: true
    probe:
      - why: the ledger reads back
        run: [python3, "{skill}/door.py", list]
        if_exists: "{workspace}/needs-you"
"""


def test_setup_and_probes_run_in_the_gateway_with_container_paths(tmp_path):
    box = Box(tmp_path, SETUP, agents=("reader",))
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    skill = "/home/node/.openclaw/agents/reader/workspace/skills/doc-door"
    execs = box.execs()
    assert ["sh", "-c", "echo venv", "sh", "/home/node/.life-state/doc-door"] in execs
    assert ["python3", f"{skill}/door.py", "install-rclone"] in execs
    assert [
        "sh",
        "-c",
        '[ -e "$0" ] || exit 0; exec "$@"',
        "/home/node/.openclaw/agents/reader/workspace/needs-you",
        "python3",
        f"{skill}/door.py",
        "list",
    ] in execs
    # the check runs the probe, never the setup
    box.calls.unlink()
    assert box.run("--check").returncode == 0
    assert all("install-rclone" not in c and "echo venv" not in c for c in box.execs())


def test_a_failed_setup_fails_apply_unless_optional_and_a_failed_probe_is_drift(
    tmp_path,
):
    box = Box(tmp_path, SETUP, agents=("reader",))
    r = box.run("apply", FAKE_EXEC_FAIL="install-rclone")
    assert r.returncode == 0 and "optional setup failed (rclone)" in r.stdout
    r = box.run("apply", FAKE_EXEC_FAIL="echo venv")
    assert r.returncode == 4 and "setup (the venv) failed" in r.stderr
    r = box.run("--check", FAKE_EXEC_FAIL="list")
    assert r.returncode == 1 and "probe failed: the ledger reads back" in r.stdout


# --- the gateway, the manifest and the wrappers ------------------------------


def test_no_gateway_is_exit_3_for_the_check_but_files_still_install(tmp_path):
    box = Box(tmp_path)
    r = box.run("--check", FAKE_NO_GATEWAY="1")
    assert r.returncode == 3 and "no openclaw-gateway container" in r.stderr
    r = box.run("apply", "--no-check", FAKE_NO_GATEWAY="1")
    assert r.returncode == 0 and (box.ws("kit", "needs-you") / "SKILL.md").is_file()
    (tmp_path / "setup").mkdir()
    box = Box(tmp_path / "setup", SETUP, agents=("reader",))
    r = box.run("apply", "--no-check", FAKE_NO_GATEWAY="1")
    assert r.returncode == 4 and "no gateway container to run it in" in r.stderr


@pytest.mark.parametrize(
    "manifest, why",
    [
        ("skills: []\nextra: 1\n", None),
        (
            "skills:\n  - {name: needs-you, agent: kit, source: workspace, enabled: true, files: {SKILL.md: '0644'}, colour: red}\n",
            "unknown keys",
        ),
        (
            "skills:\n  - {name: needs-you, agent: kit, source: bundled, enabled: true, files: {SKILL.md: '0644'}}\n",
            "source wants",
        ),
        (
            "skills:\n  - {name: needs-you, agent: kit, source: workspace, enabled: true, files: {gone.py: '0755'}}\n",
            "is not in skills/needs-you/",
        ),
        (
            "skills:\n  - {name: needs-you, agent: kit, source: workspace, enabled: true, files: {SKILL.md: 644}}\n",
            "mode 644",
        ),
        (
            "skills:\n  - {name: needs-you, agent: kit, source: workspace, enabled: yes-please, files: {SKILL.md: '0644'}}\n",
            "enabled wants",
        ),
        (
            "skills:\n  - {name: needs-you, agent: kit, source: workspace, enabled: true}\n",
            "files, an upstream or a clawhub pin",
        ),
        (
            "skills:\n  - {name: needs-you, agent: kit, source: workspace, enabled: true, files: {SKILL.md: '0644'}}\n  - {name: needs-you, agent: kit, source: workspace, enabled: true, files: {SKILL.md: '0644'}}\n",
            "declared twice",
        ),
        (
            "skills:\n  - {name: github, agent: kit, source: workspace, enabled: true, clawhub: {ref: '@steipete/weather', version: '1.0.0'}}\n",
            "clawhub.ref wants @owner/github",
        ),
        (
            "skills:\n  - {name: github, agent: kit, source: workspace, enabled: true, clawhub: {ref: '@steipete/github', version: latest}}\n",
            "exact version",
        ),
        (
            "skills:\n  - {name: github, agent: kit, source: managed, enabled: true, clawhub: {ref: '@steipete/github', version: '1.0.0'}}\n",
            "workspace copy",
        ),
        (
            "skills:\n  - {name: video-eval, agent: kit, source: managed, enabled: true, files: {SKILL.md: '0644'}, probe: [{why: x, run: [ls, '{workspace}']}]}\n",
            "no {workspace}",
        ),
    ],
)
def test_a_bad_manifest_is_exit_2(tmp_path, manifest, why):
    box = Box(tmp_path, manifest)
    r = box.run("--list")
    if why is None:
        assert r.returncode == 0  # extra top-level keys are the header's business
        return
    assert r.returncode == 2, r.stdout
    assert why in r.stderr


def test_the_check_wrapper_passes_exit_codes_through(tmp_path):
    box = Box(tmp_path)
    r = box.run(script=CHECK)
    assert r.returncode == 1 and "run bash scripts/ensure-skills.sh" in r.stderr
    assert box.run("apply", "--no-check").returncode == 0
    assert box.run(script=CHECK).returncode == 0
    assert box.run(script=CHECK, FAKE_NO_GATEWAY="1").returncode == 3
    r = box.run("--list", script=CHECK)
    assert r.returncode == 0
    assert r.stdout.splitlines() == [
        "needs-you\tkit\tworkspace\tenabled",
        "video-eval\tkit,career\tmanaged\tenabled",
    ]
    assert box.run("--bogus", script=CHECK).returncode == 2


def test_ensure_skills_stamps_only_a_whole_install(tmp_path):
    blob = tmp_path / "missing.bin"
    box = Box(tmp_path, fetch_manifest(blob.as_uri(), "0" * 64))
    stamp = tmp_path / "installed/skills"
    assert box.run(script=ENSURE).returncode == 4
    assert not stamp.exists()
    box.manifest.write_text(SMALL)
    r = box.run(script=ENSURE)
    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads(stamp.read_text())["commit"]


# --- the repo's manifest -----------------------------------------------------


def test_the_repo_manifest_loads_and_declares_every_skill_dir():
    r = subprocess.run(
        [sys.executable, str(RECONCILE), "--list"],
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if k != "SKILLS_MANIFEST"},
    )
    assert r.returncode == 0, r.stderr
    rows = [ln.split("\t") for ln in r.stdout.splitlines()]
    # upstream and ClawHub skills are not directories of skills/
    clawhub = {
        r["name"]
        for r in yaml.safe_load(MANIFEST.read_text())["skills"]
        if "clawhub" in r
    }
    names = {row[0] for row in rows} - {"learnharness"} - clawhub
    assert names == {d.name for d in (REPO / "skills").iterdir() if d.is_dir()}


def test_every_repo_skill_file_is_declared():
    """A file added to a skill dir but not to its row would never be installed."""
    rows = yaml.safe_load(MANIFEST.read_text())["skills"]
    for row in rows:
        if "files" not in row:
            continue
        src = REPO / "skills" / row["name"]
        shipped = {
            str(p.relative_to(src))
            for p in src.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and p.name != "README.md"
        }
        assert set(row["files"]) == shipped, row["name"]


def test_the_repo_manifest_installs_into_a_scratch_state_dir(tmp_path):
    """Every row with only repo files (no network) installs and checks clean."""
    rows = yaml.safe_load(MANIFEST.read_text())["skills"]
    local = [r for r in rows if not r.get("fetch") and not r.get("upstream")]
    agents = sorted(
        {
            a
            for r in local
            for a in ([r["agent"]] if isinstance(r["agent"], str) else r["agent"])
        }
    )
    box = Box(tmp_path, yaml.safe_dump({"skills": local}), agents=agents)
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr


# --- the pinned ClawHub list --------------------------------------------------

PINNED = """
skills:
  - name: github
    agent: kit
    source: workspace
    enabled: true
    clawhub:
      ref: "@steipete/github"
      version: "1.0.0"
"""


def installs(box: Box) -> list[list[str]]:
    calls = [json.loads(line) for line in box.calls.read_text().splitlines()]
    return [c[2:] for c in calls if c[2:5] == ["openclaw", "skills", "install"]]


def lock(box: Box, agent="kit") -> dict:
    path = box.state / "agents" / agent / "workspace" / ".clawhub" / "lock.json"
    return json.loads(path.read_text())["skills"]


def test_a_listed_clawhub_skill_is_verified_installed_pinned_and_checks_clean(tmp_path):
    box = Box(tmp_path, PINNED)
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "installed, verified, pinned" in r.stdout
    assert lock(box)["github"] == {
        "version": "1.0.0",
        "ownerHandle": "steipete",
        "pinned": True,
    }
    calls = [json.loads(line)[2:] for line in box.calls.read_text().splitlines()]
    steps = [
        c[2] for c in calls if c[:2] == ["openclaw", "skills"] and c[2] != "--agent"
    ]
    # a pass gates the install; the check apply ends with asks ClawHub once more
    assert steps == ["verify", "install", "verify", "verify"]
    verifies = [c for c in calls if c[:3] == ["openclaw", "skills", "verify"]]
    assert "--json" in verifies[-1] and "--json" not in verifies[-2]
    # with several agents the real CLI refuses a verify that names none
    assert all(c[c.index("--agent") + 1] == "kit" for c in verifies)
    assert box.run("--check").returncode == 0


def test_a_second_apply_of_the_pinned_list_installs_nothing(tmp_path):
    box = Box(tmp_path, PINNED)
    assert box.run("apply").returncode == 0
    before = len(installs(box))
    assert box.run("apply").returncode == 0
    assert len(installs(box)) == before


def test_a_failed_verify_installs_nothing_and_fails_apply(tmp_path):
    box = Box(tmp_path, PINNED)
    r = box.run("apply", FAKE_VERIFY_FAIL="github")
    assert r.returncode == 4
    assert "verify before install failed" in r.stderr
    assert installs(box) == []
    assert not box.ws("kit", "github").exists()


def test_apply_writes_the_policy_list_from_the_manifest_over_a_stale_one(tmp_path):
    box = Box(tmp_path, PINNED)
    listing = box.state / "install-policy" / "allowed.json"
    listing.parent.mkdir(parents=True)
    listing.write_text('[{"owner": "x", "slug": "old", "version": "9.9.9"}]')
    assert box.run("apply").returncode == 0
    assert json.loads(listing.read_text()) == [
        {"owner": "steipete", "slug": "github", "version": "1.0.0"}
    ]
    assert mode(box.state / "install-policy" / "install-policy.py") == "0755"


def test_the_check_names_an_unpinned_or_wrong_version_lock(tmp_path):
    box = Box(tmp_path, PINNED)
    box.run("apply")
    path = box.state / "agents/kit/workspace/.clawhub/lock.json"
    data = json.loads(path.read_text())
    data["skills"]["github"].update(version="0.9.0", pinned=False)
    path.write_text(json.dumps(data))
    r = box.run("--check")
    assert r.returncode == 1
    assert "locked at 0.9.0, want 1.0.0" in r.stdout
    assert "not pinned" in r.stdout


def test_apply_prunes_lock_records_whose_skill_folder_is_gone_and_keeps_them(tmp_path):
    box = Box(tmp_path, PINNED)
    box.run("apply")
    path = box.state / "agents/kit/workspace/.clawhub/lock.json"
    data = json.loads(path.read_text())
    data["skills"]["gog"] = {"version": "1.0.0", "installedAt": 1}
    path.write_text(json.dumps(data))
    r = box.run("--check")
    assert r.returncode == 1 and "lock records skills with no folder: gog" in r.stdout
    assert box.run("apply").returncode == 0
    assert set(lock(box)) == {"github"}
    kept = json.loads((path.parent / "lock.pruned.json").read_text())
    assert kept == {"gog": {"version": "1.0.0", "installedAt": 1}}
    # The undo: merge the kept records back and the lock is as it was before the prune.
    restored = json.loads(path.read_text())
    restored["skills"].update(kept)
    assert restored == data
    assert box.run("--check").returncode == 0


# The stdin OpenClaw 2026.12.14 gave the policy for `skills install @steipete/github
# --version 1.0.0` (captured in a scratch gateway container).
def policy(tmp_path: Path, allowed: list[dict], request: dict) -> dict:
    (tmp_path / "allowed.json").write_text(json.dumps(allowed))
    shutil.copy(
        REPO / "scripts/skills/install-policy.py", tmp_path / "install-policy.py"
    )
    out = subprocess.run(
        [sys.executable, str(tmp_path / "install-policy.py")],
        input=json.dumps(request),
        capture_output=True,
        text=True,
    )
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


CLAWHUB_ASK = {
    "protocolVersion": 1,
    "openclawVersion": "2026.12.14",
    "targetName": "github",
    "targetType": "skill",
    "origin": {
        "type": "clawhub",
        "registry": "https://clawhub.ai",
        "slug": "github",
        "ownerHandle": "steipete",
        "version": "1.0.0",
    },
    "request": {
        "kind": "skill-install",
        "requestedSpecifier": "clawhub:@steipete/github@1.0.0",
    },
}
LISTED = [{"owner": "steipete", "slug": "github", "version": "1.0.0"}]


@pytest.mark.parametrize(
    "allowed, change, decision",
    [
        (LISTED, {}, "allow"),
        ([], {}, "block"),  # no list allows nothing
        (LISTED, {"origin": {**CLAWHUB_ASK["origin"], "version": "1.0.1"}}, "block"),
        (
            LISTED,
            {"origin": {**CLAWHUB_ASK["origin"], "ownerHandle": "someone"}},
            "block",
        ),
        (LISTED, {"origin": {"type": "git", "slug": "github"}}, "block"),
        (
            LISTED,
            {"targetType": "plugin", "origin": {"type": "npm"}},
            "allow",
        ),  # plugins have their own list
    ],
)
def test_the_install_policy_allows_only_the_pinned_list(
    tmp_path, allowed, change, decision
):
    got = policy(tmp_path, allowed, {**CLAWHUB_ASK, **change})
    assert got["protocolVersion"] == 1 and got["decision"] == decision
    assert decision == "allow" or got["reason"]


def test_a_pin_that_times_out_is_an_error_for_that_skill_not_a_crash(
    tmp_path, monkeypatch
):
    # scripts/cron has a reconcile.py too, so a bare import can return that one.
    spec = importlib.util.spec_from_file_location(
        "skills_reconcile", REPO / "scripts/skills/reconcile.py"
    )
    reconcile = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reconcile)

    box = Box(tmp_path, PINNED)
    monkeypatch.setattr(reconcile, "MANIFEST", box.manifest)
    monkeypatch.setattr(reconcile, "state_dir", lambda: box.state)
    real = reconcile.gw_exec

    def slow_pin(gw, argv, timeout=180):
        if argv[:2] == ["sh", "-c"] and "clawhub pin" in argv[2]:
            raise subprocess.TimeoutExpired(argv, timeout)
        return real(gw, argv, timeout)

    monkeypatch.setattr(reconcile, "gw_exec", slow_pin)
    monkeypatch.setattr(reconcile, "gateway_id", lambda: "gw1")
    monkeypatch.setenv("PATH", box.env["PATH"])
    monkeypatch.setenv("FAKE_STATE", box.env["FAKE_STATE"])
    monkeypatch.setenv("FAKE_CONFIG", box.env["FAKE_CONFIG"])
    rows = reconcile.load_manifest(box.manifest)
    reconcile.write_policy(rows)
    assert reconcile.install_clawhub(rows[0], "kit", "gw1") == [
        "@steipete/github@1.0.0: clawhub pin timed out"
    ]


@pytest.mark.parametrize(
    "mode, code, said",
    [
        ("pass", 0, "installed, the agent sees it"),
        (
            "flag",
            1,
            "ClawHub verify now says fail for @steipete/github@1.0.0 (malware)",
        ),
        ("gone", 1, "ClawHub no longer verifies @steipete/github@1.0.0"),
        (
            "offline",
            0,
            "ClawHub unreachable, not re-verified",
        ),  # a registry outage is a note
        ("silent", 1, "ClawHub verify gave no answer for @steipete/github@1.0.0"),
    ],
)
def test_the_check_asks_clawhub_again_about_each_pinned_skill(
    tmp_path, mode, code, said
):
    box = Box(tmp_path, PINNED)
    assert box.run("apply").returncode == 0
    r = box.run("--check", FAKE_REVERIFY=mode)
    assert r.returncode == code, r.stdout
    assert said in r.stdout


def put_by_hand(box: Box, name: str, managed: bool = False) -> None:
    """A skill folder on the server with no lock record and no manifest row."""
    root = (
        box.state / "skills" if managed else box.state / "agents/kit/workspace/skills"
    )
    (root / name).mkdir(parents=True)
    (root / name / "SKILL.md").write_text(f"# {name}\n")


@pytest.mark.parametrize("where", ["workspace", "managed", "agents-dir"])
def test_the_check_flags_a_skill_the_agent_sees_that_no_row_names(tmp_path, where):
    box = Box(tmp_path, PINNED)
    box.run("apply")
    if where == "agents-dir":  # a root OpenClaw loads above the bundled skills
        root = box.state / "agents/kit/workspace/.agents/skills/skill-vetter"
        root.mkdir(parents=True)
        (root / "SKILL.md").write_text("# skill-vetter\n")
    else:
        put_by_hand(box, "skill-vetter", where == "managed")
    r = box.run("--check")
    assert r.returncode == 1
    assert "skill-vetter @kit (unlisted skill)" in r.stdout


def test_a_skill_the_manifest_lists_as_unmanaged_is_not_flagged(tmp_path):
    box = Box(
        tmp_path,
        PINNED
        + "unmanaged:\n  - {name: flat-pdf-form-fill, agent: kit, why: placed by hand}\n",
    )
    box.run("apply")
    put_by_hand(box, "flat-pdf-form-fill")
    r = box.run("--check")
    assert r.returncode == 0, r.stdout


def test_an_unlisted_clawhub_skill_the_agent_cannot_see_is_not_flagged(tmp_path):
    box = Box(tmp_path, PINNED)
    box.run("apply")
    put_by_hand(box, "life-state")
    box.set_config({"skills": {"entries": {"life-state": {"enabled": False}}}})
    r = box.run("--check")
    assert r.returncode == 0, r.stdout


def test_the_policy_directory_is_not_group_writable_under_the_deploy_umask(tmp_path):
    """OpenClaw refuses a policy command whose parent directory a group can write."""
    box = Box(tmp_path, PINNED)
    r = subprocess.run(
        [sys.executable, str(RECONCILE), "apply", "--no-check"],
        env=box.env,
        capture_output=True,
        text=True,
        preexec_fn=lambda: os.umask(0o002),
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert mode(box.state / "install-policy") == "0755"
