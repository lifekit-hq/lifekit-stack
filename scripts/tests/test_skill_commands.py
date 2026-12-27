"""Each command a skill teaches an agent that asks on exec runs unasked as written.

Intent (Kit's Telegram chat, Dec 26, 2026): three of that day's four Claude CLI
timeouts were one tap on a Kit card. kit-cards taught `python3 {baseDir}/card.py
tap ...`, Kit worked the path out as `skills/kit-cards/card.py`, and its grant names
the script by its absolute path only. So the call asked the owner on Telegram and
held the chat turn until the CLI killed it. A skill names each script it runs by the
path the gateway installs it at, never `{baseDir}`, `<this skill's dir>` or a bare
name, and each command it teaches is one the agent's grants cover.
"""

from __future__ import annotations

import re
import shlex

import yaml
from test_agents_reconcile import REPO, ROWS, entry, granted

SKILLS = yaml.safe_load((REPO / "scripts/skills/manifest.yaml").read_text())["skills"]
TRANSCRIPT = "/home/node/.openclaw/skills/youtube-transcript/transcript.py"
CARD = f"{ROWS['kit']['workspace']}/skills/kit-cards/card.py"
INTERPRETERS = {"python3", "node", "sh", "bash"}
# An agent whose exec asks the owner on a miss: the ask holds the turn it came from.
# The reader's allowlist refuses a miss at once, and it reads no skill file.
ASKING = [
    name
    for name, row in ROWS.items()
    if row["enabled"] and entry(name)["tools"].get("exec", {}).get("mode") == "ask"
]


def seen(agent: str) -> list[tuple[dict, str]]:
    """Each skill row the agent sees, with its directory in the gateway."""
    out = []
    for row in SKILLS:
        agents = row["agent"] if isinstance(row["agent"], list) else [row["agent"]]
        if agent in agents and row["enabled"]:
            base = (
                f"/home/node/.openclaw/skills/{row['name']}"
                if row["source"] == "managed"
                else f"{ROWS[agent]['workspace']}/skills/{row['name']}"
            )
            out.append((row, base))
    return out


def scripts(agent: str) -> dict[str, str]:
    """{file name: installed path} of each file with an execute bit in a skill the
    agent sees, as the manifest installs it."""
    out: dict[str, str] = {}
    for row, base in seen(agent):
        for name, mode in (row.get("files") or {}).items():
            if int(mode, 8) & 0o111:
                assert name not in out, f"two skills of {agent} ship {name}"
                out[name] = f"{base}/{name}"
    return out


def words(command: str) -> list[str]:
    try:
        return shlex.split(command)
    except ValueError:  # an unclosed quote in prose: its words still name the script
        return command.split()


def taught(agent: str) -> list[tuple[str, str]]:
    """(skill, command) for each command a SKILL.md the repo writes for the agent
    teaches: a fenced line or inline code span that is an interpreter then one of
    the agent's skill scripts, or such a script then an argument; placeholders such
    as `<one line>` filled in. A script named alone (`card.py`) is a mention. A
    ClawHub or upstream skill brings its own SKILL.md."""
    files = scripts(agent)
    fence = re.compile(r"^\s*```[^\n]*\n(.*?)^\s*```", re.M | re.S)
    found = []
    for row, _ in seen(agent):
        if "SKILL.md" not in (row.get("files") or {}):
            continue
        text = (REPO / "skills" / row["name"] / "SKILL.md").read_text()
        lines = [ln.strip() for b in fence.findall(text) for ln in b.splitlines()]
        spans = re.findall(r"`([^`\n]+)`", fence.sub("", text))
        for span in lines + spans:
            cmd = re.sub(r"<[^<>\n]+>", "x", span)
            w = words(cmd)
            runs = w[1:2] if w and w[0] in INTERPRETERS else w[:1] if len(w) > 1 else []
            if runs and runs[0].rsplit("/", 1)[-1] in files:
                found.append((row["name"], cmd))
    return found


def script_of(command: str, files: dict[str, str]) -> str:
    """The installed path of the skill script a taught command runs."""
    w = words(command)
    name = (w[1] if w[0] in INTERPRETERS else w[0]).rsplit("/", 1)[-1]
    return files[name]


def test_a_skill_names_each_script_it_runs_by_its_installed_path():
    wrong = []
    for agent in ASKING:
        files = scripts(agent)
        cmds = taught(agent)
        assert cmds, f"no command found for {agent}: a stale read"
        for skill, cmd in cmds:
            spelled = [w for w in words(cmd) if w.rsplit("/", 1)[-1] in files]
            if any(w != files[w.rsplit("/", 1)[-1]] for w in spelled):
                wrong.append((agent, skill, cmd))
    assert wrong == []


def _script_named(arg_pattern: str) -> str:
    """The literal path an argPattern starts with: the script its grant names."""
    m = re.match(r"\^((?:\\.|[^\\()\[\]{}?*+|$^ ])*)", arg_pattern)
    return re.sub(r"\\(.)", r"\1", m.group(1)) if m else ""


def test_each_command_a_skill_teaches_runs_unasked():
    # A redirect, heredoc or chain never matches a grant, and a grant that pins
    # its arguments must fit what the skill says to run. Only scripts the agent
    # holds a grant for: one it holds none for asks however it is written (Ledger
    # and career with youtube-transcript).
    checked, asking = [], []
    for agent in ASKING:
        files = scripts(agent)
        grants = ROWS[agent].get("exec_grants") or []
        named = {_script_named(g["argPattern"]) for g in grants}
        for skill, cmd in taught(agent):
            if script_of(cmd, files) in named:
                checked.append(cmd)
                if not granted(cmd, agent):
                    asking.append((agent, skill, cmd))
    assert any(c.startswith(f"python3 {CARD} tap ") for c in checked)  # not stale
    assert asking == []


def test_every_script_of_a_skill_kit_sees_has_a_grant():
    # Intent (a real Kit turn, Dec 23, 2026): youtube-transcript's transcript.py was
    # refused because no grant named it. Each script runs by its shebang's
    # interpreter. A fetch (yt-dlp) is a tool the skill's script runs, never Kit.
    named = {
        (g["pattern"], _script_named(g["argPattern"]))
        for g in ROWS["kit"]["exec_grants"]
    }
    run = []
    for name, path in scripts("kit").items():
        row = next(r for r, base in seen("kit") if path == f"{base}/{name}")
        with (REPO / "skills" / row["name"] / name).open() as f:
            interpreter = f.readline().split()[-1].rsplit("/", 1)[-1]
        run.append((interpreter, path))
    assert ("python3", TRANSCRIPT) in run  # a stale read finds none
    assert [s for s in run if s not in named] == []
