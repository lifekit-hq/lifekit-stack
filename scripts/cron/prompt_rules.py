"""The rules reconcile.py holds every model-turn prompt in the cron store to:
the vault-read rule (memory_path_agents, memory_paths.py), and the exec rule
(exec_grant_agents) and the message target rule (message_target) here.

The message target rule: each message tool send or edit a prompt asks for names
a target. A cron run's message tool refuses one that does not ("Explicit
message target required for this run", OpenClaw 2026.12.14), so the call fails
and only a retry the model happens to make delivers it: Kit's 08:30 brief and
the 09:00 digest each failed their first call on Dec 27, 2026, because their
prompts said to leave the target out.

The exec rule: each command a prompt runs is one its agent's exec grants
(scripts/agents/manifest.yaml) cover. Those agents' exec asks on a miss or runs
an allowlist, and a cron run cannot wait for an approval, so a command no grant
covers is denied in every run while the rest of the turn carries on, and
nothing says so. The owner edits some prompts live, so the check reads the
live store, not the repo's copy: Kit's sunday-review ran mealprep.js, a step
added live, and its shopping list never printed.

A prompt runs a command where it quotes one (in backticks or single quotes)
that starts with an interpreter, an executable some agent is granted, or a
script path; where it quotes one right after run (run, runs, Run exactly:)
that starts with a lowercase name or a path, whatever that executable is; and
where it names a script path bare, with or without its interpreter. The second
reading catches a CLI no agent is granted: Kit's Sunday review quoted
`life-state week` before Kit had a grant for it, and the rule said nothing.
The finding names the line, the executable and the script, never an argument
or other prompt text: the check table is printed into the public deploy log.
"""

from __future__ import annotations

import re
import shlex

import yaml
from memory_paths import (
    AGENTS_MANIFEST,
    command_granted,
    exec_grants,
    unreachable_memory_lines,
)

INTERPRETERS = ("python3", "python", "node", "bash", "sh")
SCRIPT = r"[^\s`'\"<>|;&,()]+\.(?:py|js|mjs|cjs|sh)(?![\w.])"
# An apostrophe inside a word (owner's) opens and closes no quote.
SPAN = re.compile(r"`([^`\n]+)`|(?<!\w)'([^'\n]+)'(?!\w)")
BARE = re.compile(
    rf"(?<![\w./-])(?:({'|'.join(INTERPRETERS)})((?: +-[A-Za-z]+)*) +({SCRIPT})"
    rf"|(/{SCRIPT}))"
)
OPERATOR = set(";&|()<>")
# Only the verb right before the opening quote: in "for an old run, 'reader
# reply unreadable'" (the needs-you digest) run is a noun.
ASKED = re.compile(r"(?i)\bruns?(?: exactly)?:? *$")
# A capitalised first word is prose ('Dentist on Friday'), and printing it
# would put prompt text in the deploy log.
COMMAND_NAME = re.compile(r"[a-z0-9][\w.+-]*|[~.]?/\S+")


def granted_names() -> set[str]:
    """Every executable some agent's exec grants name."""
    data = yaml.safe_load(AGENTS_MANIFEST.read_text())
    return {
        g["pattern"]
        for row in data.get("agents") or []
        for g in exec_grants(row.get("name"))
    }


def _segments(command: str) -> list[list[str]] | None:
    lex = shlex.shlex(command, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    try:
        tokens = list(lex)
    except ValueError:
        return None
    out: list[list[str]] = [[]]
    for tok in tokens:
        if set(tok) <= OPERATOR:
            out.append([])
        else:
            out[-1].append(tok)
    return [s for s in out if s]


def _runner(segment: list[str], known: set[str]) -> bool:
    """Whether a shell segment runs something: a script path, or a known
    executable with an argument (a lone name in quotes is a mention)."""
    return bool(re.fullmatch(SCRIPT, segment[0])) or (
        segment[0] in known and len(segment) > 1
    )


def _named(segment: list[str]) -> str:
    script = next((t for t in segment if re.fullmatch(SCRIPT, t)), None)
    return segment[0] if script in (None, segment[0]) else f"{segment[0]} {script}"


def _bare_granted(m: re.Match, grants: list[dict]) -> bool:
    """Whether a script named bare runs unasked: run by its interpreter or as
    the executable itself. Its arguments are not read, so a grant that pins
    them counts when it names the script followed by them."""
    if m.group(4):
        return command_granted(m.group(4), grants)
    exe, path = m.group(1), m.group(3)
    if command_granted(" ".join([exe, *m.group(2).split(), path]), grants):
        return True
    return any(
        g["pattern"] == exe
        and f"{path} " in re.sub(r"\\(.)", r"\1", g.get("argPattern") or "")
        for g in grants
    )


def _fill_placeholders(text: str) -> str:
    """Each placeholder the run fills in, such as <7 days ago> or
    <template>=<count>, as the one word x. A < or > with a space on its inner
    side stays: that is a redirect."""
    # A string scan, not a regex: CodeQL reads a <...> regex as an HTML tag
    # filter (py/bad-tag-filter).
    out, i = [], 0
    while (start := text.find("<", i)) != -1:
        ends = [
            k for k in (text.find("<", start + 1), text.find(">", start + 1)) if k != -1
        ]
        end = min(ends, default=-1)
        inner = text[start + 1 : end] if end != -1 and text[end] == ">" else ""
        if inner and inner == inner.strip() and "\n" not in inner:
            out.append(text[i:start] + "x")
            i = end + 1
        else:
            out.append(text[i : start + 1])
            i = start + 1
    out.append(text[i:])
    return "".join(out)


def ungranted_commands(
    message: str, grants: list[dict], known: set[str]
) -> list[tuple[int, str]]:
    """(line number, executable and script) for each command the prompt runs
    that the grants do not cover, as OpenClaw's allowlist reads them."""
    out = []
    for no, ln in enumerate(message.splitlines(), 1):
        rest = list(ln)
        for m in SPAN.finditer(ln):
            text = _fill_placeholders(m.group(1) or m.group(2))
            segments = _segments(text)
            if segments is None:  # quotes that do not close: no shell parses it
                segments = [text.split()]
            runs = [s for s in segments if _runner(s, known)]
            if not runs and ASKED.search(ln[: m.start()]):
                runs = [s for s in segments[:1] if COMMAND_NAME.fullmatch(s[0])]
            if not runs:
                continue
            rest[m.start() : m.end()] = " " * (m.end() - m.start())
            if not command_granted(text, grants):
                plain = len(segments) == 1 and not set(text) & set("<>")
                how = "" if plain else " in a chained or redirected command"
                out.append((no, _named(runs[0]) + how))
        for m in BARE.finditer("".join(rest)):
            if not _bare_granted(m, grants):
                out.append((no, m.group(4) or f"{m.group(1)} {m.group(3)}"))
    return out


MESSAGE_TOOL = re.compile(r"(?i)\bmessage`?\s+tool\b")
# A clause ends at a semicolon or a full stop before a space: the digest's one
# line holds its edit and its send in two clauses.
CLAUSE_END = re.compile(r";|\.(?=\s|$)")
CALL_ACTION = re.compile(r"(?i)\baction\W{0,3}(send|edit)\b")
TARGET = re.compile(r"\btarget\b")
# The words that sent the cards with no target until Dec 27, 2026.
NO_TARGET = re.compile(r"(?i)\bno\s+`?(?:to|target)`?(?![\w-])")


def untargeted_message_calls(message: str) -> list[tuple[int, str]]:
    """(line number, action) for each message tool send or edit the prompt asks
    for that names no target, or says to leave it out."""
    out = []
    for no, ln in enumerate(message.splitlines(), 1):
        for m in MESSAGE_TOOL.finditer(ln):
            rest = ln[m.end() :]
            end = CLAUSE_END.search(rest)
            clause = rest[: end.start()] if end else rest
            action = CALL_ACTION.search(clause)
            if action and (not TARGET.search(clause) or NO_TARGET.search(clause)):
                out.append((no, action.group(1).lower()))
    return out


def prompt_findings(message: str, agent: str | None, rules: dict) -> list[str]:
    """The detail of each prompt rule a model-turn row of the agent fails."""
    out = []
    grants = exec_grants(agent) if agent else []
    if agent in (rules.get("memory_path_agents") or []):
        bad = unreachable_memory_lines(message, grants)
        if bad:
            out.append(
                f"line {bad[0][0]} names {bad[0][1]} with neither memory_get"
                " nor a granted command (rule memory_path_agents)"
            )
    if agent in (rules.get("exec_grant_agents") or []):
        bad = ungranted_commands(message, grants, set(INTERPRETERS) | granted_names())
        if bad:
            runs = "; ".join(f"line {no} runs {what}" for no, what in bad)
            out.append(
                f"{runs}, which no exec grant of agent {agent} in"
                " scripts/agents/manifest.yaml covers: a cron run cannot ask, so"
                " it is denied (rule exec_grant_agents)"
            )
    if rules.get("message_target"):
        bad = untargeted_message_calls(message)
        if bad:
            calls = "; ".join(f"line {no} has a message {what}" for no, what in bad)
            out.append(
                f"{calls} with no target, which a cron run's message tool refuses"
                " (Explicit message target required): a send takes the run's"
                " Message delivery destination metadata, an edit the target"
                " card.py prints (rule message_target)"
            )
    return out
