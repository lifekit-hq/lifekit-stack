"""Each command a skill teaches an agent that asks on exec runs unasked as written.

Intent (Kit's Telegram chat, Dec 26, 2026): taps on a Kit card asked the owner on
Telegram before they ran. kit-cards taught `python3 {baseDir}/card.py tap ...`, Kit
worked the path out as `skills/kit-cards/card.py`, and its grant names the script by
its absolute path only, so each call waited for the owner's approval. A skill names
each script it runs by the path the gateway installs it at, never `{baseDir}`,
`<this skill's dir>` or a bare name, and each command it teaches is one the agent's
grants cover.

Intent (Kit's persona, Dec 27, 2026): Kit's AGENTS.md taught `wger.py meals --from
<d>`, `wger.py foods <word>`, `needs_you.py list` and `relay.sh hold` by bare name,
which the same grants do not match. The persona texts the repo writes for such an
agent are read the same way as its skills: its workspace defaults, from which Kit's
live persona is installed by hand, and the shared blocks the deploy puts into its
SOUL.md.
"""

from __future__ import annotations

import re
import shlex

import yaml
from test_agents_reconcile import REPO, ROWS, entry, granted

SKILLS = yaml.safe_load((REPO / "scripts/skills/manifest.yaml").read_text())["skills"]
TRANSCRIPT = "/home/node/.openclaw/skills/youtube-transcript/transcript.py"
CARD = f"{ROWS['kit']['workspace']}/skills/kit-cards/card.py"
DEFAULTS = REPO / "defaults/agents"
KIT_PERSONA = "defaults/agents/kit/workspace/AGENTS.md"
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


def persona(agent: str) -> list[tuple[str, str]]:
    """(file, text) of each persona text the repo writes for the agent: the files
    of its workspace default and every shared block. Ledger's AGENTS.md is composed
    from finance-sentry, so the shared blocks are all of its persona read here."""
    paths = sorted((DEFAULTS / agent / "workspace").glob("*.md"))
    paths += sorted((DEFAULTS / "shared").glob("*.md"))
    return [(str(f.relative_to(REPO)), f.read_text()) for f in paths]


def commands(text: str, files: dict[str, str]) -> list[str]:
    """Each command the text teaches: a fenced line or inline code span that is an
    interpreter then one of the agent's skill scripts, or such a script then an
    argument; placeholders such as `<one line>` filled in. A script named alone
    (`card.py`) is a mention."""
    fence = re.compile(r"^\s*```[^\n]*\n(.*?)^\s*```", re.M | re.S)
    lines = [ln.strip() for b in fence.findall(text) for ln in b.splitlines()]
    spans = re.findall(r"`([^`\n]+)`", fence.sub("", text))
    found = []
    for span in lines + spans:
        cmd = re.sub(r"<[^<>\n]+>", "x", span)
        w = words(cmd)
        runs = w[1:2] if w and w[0] in INTERPRETERS else w[:1] if len(w) > 1 else []
        if runs and runs[0].rsplit("/", 1)[-1] in files:
            found.append(cmd)
    return found


def taught(agent: str) -> list[tuple[str, str]]:
    """(source, command) for each command a SKILL.md or persona text the repo
    writes for the agent teaches; the source is the skill's name or the persona
    file's path. A ClawHub or upstream skill brings its own SKILL.md."""
    files = scripts(agent)
    found = []
    for row, _ in seen(agent):
        if "SKILL.md" in (row.get("files") or {}):
            text = (REPO / "skills" / row["name"] / "SKILL.md").read_text()
            found += [(row["name"], cmd) for cmd in commands(text, files)]
    for path, text in persona(agent):
        found += [(path, cmd) for cmd in commands(text, files)]
    return found


def script_of(command: str, files: dict[str, str]) -> str:
    """The installed path of the skill script a taught command runs."""
    w = words(command)
    name = (w[1] if w[0] in INTERPRETERS else w[0]).rsplit("/", 1)[-1]
    return files[name]


def test_a_skill_or_persona_names_each_script_it_runs_by_its_installed_path():
    wrong = []
    for agent in ASKING:
        files = scripts(agent)
        cmds = taught(agent)
        assert cmds, f"no command found for {agent}: a stale read"
        for source, cmd in cmds:
            spelled = [w for w in words(cmd) if w.rsplit("/", 1)[-1] in files]
            if any(w != files[w.rsplit("/", 1)[-1]] for w in spelled):
                wrong.append((agent, source, cmd))
    assert KIT_PERSONA in {source for source, _ in taught("kit")}  # not stale
    assert wrong == []


def _script_named(arg_pattern: str) -> str:
    """The literal path an argPattern starts with: the script its grant names."""
    m = re.match(r"\^((?:\\.|[^\\()\[\]{}?*+|$^ ])*)", arg_pattern)
    return re.sub(r"\\(.)", r"\1", m.group(1)) if m else ""


def test_each_command_a_skill_or_persona_teaches_runs_unasked():
    # A redirect, heredoc or chain never matches a grant, and a grant that pins
    # its arguments must fit what the text says to run. An agent that holds no
    # grant for a script asks however the command is written (Ledger and career
    # with youtube-transcript before they held one).
    checked, asking = [], []
    for agent in ASKING:
        for source, cmd in taught(agent):
            checked.append((agent, source, cmd))
            if not (ROWS[agent].get("exec_grants") and granted(cmd, agent)):
                asking.append((agent, source, cmd))
    assert any(
        c.startswith(f"python3 {CARD} check ") for _, _, c in checked
    )  # not stale
    assert KIT_PERSONA in {source for _, source, _ in checked}
    for agent in ("finance", "career"):
        assert any(
            a == agent and c == f'python3 {TRANSCRIPT} "x"' for a, _, c in checked
        )
    assert asking == []


def test_every_script_of_a_skill_an_asking_agent_sees_has_a_grant():
    # Intent (a real Kit turn, Dec 23, 2026): youtube-transcript's transcript.py was
    # refused because no grant named it. Ledger and career saw the same skill with
    # no grant, so each chat use would wait for the owner's approval on Telegram.
    # Each script runs by its shebang's interpreter. A fetch (yt-dlp) is a tool the
    # skill's script runs, never the agent.
    named = {
        (agent, g["pattern"], _script_named(g["argPattern"]))
        for agent in ASKING
        for g in ROWS[agent].get("exec_grants") or []
    }
    run = []
    for agent in ASKING:
        for name, path in scripts(agent).items():
            skill = path.rsplit("/", 2)[-2]
            with (REPO / "skills" / skill / name).open() as f:
                interpreter = f.readline().split()[-1].rsplit("/", 1)[-1]
            run.append((agent, interpreter, path))
    for agent in ("kit", "finance", "career"):  # a stale read finds none
        assert (agent, "python3", TRANSCRIPT) in run
    assert [s for s in run if s not in named] == []
