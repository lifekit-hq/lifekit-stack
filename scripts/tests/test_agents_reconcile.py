"""scripts/agents/reconcile.py, its install wrapper and its deploy check (issues 842, 913).

`docker` is fake_agent_gateway.py: one gateway whose config is a JSON file the
tests write, read and patched the way `openclaw config get/patch`, `agents list`
and `approvals` see it. Most tests run the repo's manifest over a scratch state
dir; the manifest tests write their own (AGENTS_MANIFEST). The real docker is
never reached: the fake is first on PATH and DOCKER is unset.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
RECONCILE = REPO / "scripts/agents/reconcile.py"
MANIFEST = REPO / "scripts/agents/manifest.yaml"
CHECK = REPO / "scripts/check-agent-declarations.sh"
ENSURE = REPO / "scripts/ensure-agents.sh"
POLICY = REPO / "scripts/agents/policy.jsonc"
FAKE = Path(__file__).resolve().parent / "fake_agent_gateway.py"
DEFS = REPO / "defaults/agents"
DOOR = "/home/node/.openclaw/agents/reader/workspace/skills/doc-door/door.py"
ROWS = {r["name"]: r for r in yaml.safe_load(MANIFEST.read_text())["agents"]}

sys.path.insert(0, str(REPO / "scripts/cron"))
from memory_paths import grant_matches  # noqa: E402

# The owner's rule (2026-11-25, #683): every agent can message Kit and no other
# agent, Kit keeps its exchange with each of them, and the reader stays
# unreachable. The agents that run today, by name: the oracle the derived list
# and the converged sends are held to.
GLOBAL_TOOLS = json.loads((REPO / "scripts/agent-canary/global-tools.json").read_text())
ALLOW = ["career", "finance", "kit", "learnclaw"]
SEND = {
    "kit": ["*"],
    "finance": ["kit"],
    "learnclaw": ["kit"],
    "career": ["kit"],
    "reader": [],
}


GRANTED = {n: r["exec_grants"] for n, r in ROWS.items() if r.get("exec_grants")}


def entry(name: str) -> dict:
    """The live entry an operator gets by applying the agent's tools file."""
    e = copy.deepcopy(
        json.loads((DEFS / name / "agent.json").read_text())["agents"]["entries"][name]
    )
    e.setdefault("workspace", ROWS[name]["workspace"])
    e.setdefault("model", ROWS[name]["model"])
    return e


def declared_live() -> dict:
    """Every declared agent live as its tools file ships it; agent-to-agent on."""
    return {
        "agents": {"entries": {n: entry(n) for n in ROWS}},
        "tools": {
            **GLOBAL_TOOLS,
            "agentToAgent": {"enabled": True, "allow": list(ALLOW)},
        },
        "bindings": [{"agentId": "kit", "match": {"channel": "telegram"}}],
        "_approvals": copy.deepcopy(GRANTED),
    }


class Box:
    def __init__(
        self, tmp_path: Path, config: dict | None = None, workspaces=tuple(ROWS)
    ):
        self.tmp = tmp_path
        bindir = tmp_path / "bin"
        bindir.mkdir()
        docker = bindir / "docker"
        docker.write_text(f'#!/bin/sh\nexec {sys.executable} {FAKE} "$@"\n')
        docker.chmod(0o755)
        self.state = tmp_path / "state"
        self.state.mkdir()
        # the policy file a deploy has installed: a clean box passes the policy check
        shutil.copyfile(POLICY, self.state / "policy.jsonc")
        self.policy = tmp_path / "policy.json"
        self.policy.write_text(
            json.dumps({"ok": True, "checksRun": 68, "findings": []})
        )
        for a in workspaces:
            (self.state / "agents" / a / "workspace").mkdir(parents=True)
        self.calls = tmp_path / "calls.jsonl"
        self.config = tmp_path / "openclaw.json"
        self.set(declared_live() if config is None else config)
        self.env = {
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "FAKE_CONFIG": str(self.config),
            "FAKE_CALLS": str(self.calls),
            "FAKE_POLICY": str(self.policy),
            "OPENCLAW_CONFIG_DIR": str(self.state),
            "LIFEKIT_INSTALLED_DIR": str(tmp_path / "installed"),
        }
        self.env.pop("DOCKER", None)
        self.env.pop("AGENTS_MANIFEST", None)

    def set(self, cfg: dict) -> None:
        self.config.write_text(json.dumps(cfg))

    def findings(self, *findings: dict) -> None:
        """What `openclaw policy check` answers: the given findings."""
        self.policy.write_text(
            json.dumps({"ok": not findings, "findings": list(findings)})
        )

    def get(self) -> dict:
        return json.loads(self.config.read_text())

    def edit(self, fn) -> None:
        cfg = self.get()
        fn(cfg)
        self.set(cfg)

    def run(self, *args, script=None, **env) -> subprocess.CompletedProcess:
        argv = ["bash", str(script)] if script else [sys.executable, str(RECONCILE)]
        return subprocess.run(
            [*argv, *args], env={**self.env, **env}, capture_output=True, text=True
        )

    def ws(self, agent: str) -> Path:
        return self.state / "agents" / agent / "workspace"

    def snapshot(self) -> dict:
        return {
            str(p.relative_to(self.state)): (
                None if p.is_dir() else p.read_bytes(),
                p.stat().st_mode,
            )
            for p in sorted(self.state.rglob("*"))
        }

    def openclaw(self) -> list[list[str]]:
        """The openclaw commands run in the gateway, without the exec prefix."""
        if not self.calls.exists():
            return []
        out = []
        for line in self.calls.read_text().splitlines():
            c = json.loads(line)
            if c[:1] == ["exec"]:
                c = c[1:]
                c = c[1:] if c[:1] == ["-i"] else c
                out.append(c[2:])
        return out

    def writes(self) -> list[list[str]]:
        return [
            c
            for c in self.openclaw()
            if c[:2] == ["config", "patch"]
            or c[:3] == ["approvals", "allowlist", "add"]
            or c[:2] == ["approvals", "set"]
        ]


def line(out: str, name: str) -> str:
    """The check table's row for name (the last line it starts: apply prints first)."""
    return [ln for ln in out.splitlines() if ln.split()[:1] == [name]][-1]


def mode(p: Path) -> str:
    return f"0{p.stat().st_mode & 0o777:o}"


# --- install and check --------------------------------------------------------


def test_apply_installs_the_repo_part_and_the_check_agrees(tmp_path):
    box = Box(tmp_path)
    box.edit(lambda c: c["tools"]["agentToAgent"].update(allow=["kit", "finance"]))
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "all 8 agent declarations match live" in r.stdout
    for name in ("learnclaw", "reader"):
        for f in ROWS[name]["contract"]:
            src = (DEFS / name / "workspace" / f).read_text()
            have = (box.ws(name) / f).read_text()
            # SOUL.md is the git persona plus the shared persona blocks
            # (scripts/ensure-dev-problem-block.sh); the doorless reader gets none.
            assert have.startswith(src.rstrip("\n")) if f == "SOUL.md" else have == src
            assert mode(box.ws(name) / f) == "0644"
    shared = "\n\n".join(
        (DEFS / f"shared/{n}.md").read_text().strip("\n")
        for n in ("dev-problems", "a2a-envelope", "receipts")
    )
    soul = (DEFS / "learnclaw/workspace/SOUL.md").read_text().rstrip("\n")
    assert (box.ws("learnclaw") / "SOUL.md").read_text() == f"{soul}\n\n{shared}\n"
    assert "lifekit:" not in (box.ws("reader") / "SOUL.md").read_text()
    assert mode(box.ws("learnclaw") / "learnharness-mirror") == "0750"
    cfg = box.get()
    assert cfg["_approvals"] == {
        **GRANTED,
        "reader": [DOOR],
    }
    assert cfg["tools"]["agentToAgent"]["allow"] == ALLOW
    # Kit, finance and career have no repo-owned workspace files.
    assert list(box.ws("kit").iterdir()) == []


def test_a_second_apply_writes_nothing(tmp_path):
    box = Box(tmp_path)
    assert box.run("apply").returncode == 0
    before, config = box.snapshot(), box.get()
    box.calls.unlink()
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    assert box.snapshot() == before and box.get() == config
    assert "learnclaw/workspace: in place" in r.stdout
    assert not [c for c in box.writes() if c[:2] == ["config", "patch"]]


def test_check_writes_nothing_and_names_what_differs(tmp_path):
    box = Box(tmp_path)
    before = box.snapshot()
    r = box.run("--check")
    assert r.returncode == 1
    assert box.snapshot() == before and box.writes() == []
    assert "AGENTS.md missing" in line(r.stdout, "learnclaw")
    assert "learnharness-mirror/ missing" in line(r.stdout, "learnclaw")
    assert "exec allowlist [], want exactly" in line(r.stdout, "reader")
    assert line(r.stdout, "kit").split()[1] == "ok"
    assert "do not match live (scripts/agents/manifest.yaml)" in r.stdout


def test_a_changed_contract_file_is_drift_and_apply_puts_git_back(tmp_path):
    box = Box(tmp_path)
    assert box.run("apply").returncode == 0
    (box.ws("reader") / "AGENTS.md").write_text("edited live\n")
    (box.ws("reader") / "memory").mkdir()
    (box.ws("reader") / "memory/notes.md").write_text("kept\n")
    r = box.run("--check")
    assert r.returncode == 1 and "AGENTS.md differs from git" in line(
        r.stdout, "reader"
    )
    assert box.run("apply").returncode == 0
    assert (box.ws("reader") / "AGENTS.md").read_bytes() == (
        DEFS / "reader/workspace/AGENTS.md"
    ).read_bytes()
    assert (box.ws("reader") / "memory/notes.md").read_text() == "kept\n"


def test_a_shared_block_is_not_contract_drift(tmp_path):
    box = Box(tmp_path)
    assert box.run("apply").returncode == 0
    soul = box.ws("learnclaw") / "SOUL.md"
    soul.write_text(
        re.sub(
            r"(<!-- lifekit:receipts:begin -->).*?(<!-- lifekit:receipts:end -->)",
            r"\1\nanother text\n\2",
            soul.read_text(),
            flags=re.S,
        )
    )
    # the block's text is ensure-dev-problem-block.sh --check's to report
    assert box.run("--check").returncode == 0


def test_an_agent_with_no_entry_or_workspace_is_skipped_by_apply(tmp_path):
    cfg = declared_live()
    del cfg["agents"]["entries"]["learnclaw"]
    box = Box(tmp_path, cfg, workspaces=("kit", "reader"))
    r = box.run("apply", "--no-check")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "learnclaw: skip, no live entry and no workspace" in r.stdout
    assert not box.ws("learnclaw").exists()


def test_a_live_entry_gets_its_workspace_made(tmp_path):
    box = Box(tmp_path, workspaces=("kit", "finance", "career"))
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (box.ws("reader") / "IDENTITY.md").is_file()


# --- live entries -------------------------------------------------------------


@pytest.mark.parametrize("unset_phrase", [False, True])
def test_a_named_agent_with_no_live_entry_is_exit_5(tmp_path, unset_phrase):
    cfg = declared_live()
    del cfg["agents"]["entries"]["reader"]
    box = Box(tmp_path, cfg)
    env = {"FAKE_UNSET_PHRASE": "1"} if unset_phrase else {}
    r = box.run("--check", "reader", **env)
    assert r.returncode == 5, r.stdout + r.stderr
    assert "not installed on this box: reader" in r.stdout
    r = box.run("--check", **env)
    assert r.returncode == 1 and "no live entry: apply" in line(r.stdout, "reader")
    # apply grants nothing to an agent that is not here
    assert box.run("apply", "--no-check", **env).returncode == 0
    assert box.get()["_approvals"] == GRANTED


def test_an_undeclared_name_is_exit_2(tmp_path):
    r = Box(tmp_path).run("--check", "nobody")
    assert r.returncode == 2 and "not declared: nobody" in r.stderr


@pytest.mark.parametrize(
    "mutate, needle",
    [
        (lambda e: e["tools"]["allow"].append("group:web"), "tools.allow"),
        (lambda e: e["tools"].update(profile="coding"), "tools.profile"),
        (lambda e: e["sandbox"].update(mode="all"), "sandbox.mode"),
    ],
)
def test_a_reader_entry_wider_than_its_cap_is_drift_and_gets_no_command(
    tmp_path, mutate, needle
):
    box = Box(tmp_path)
    box.edit(lambda c: mutate(c["agents"]["entries"]["reader"]))
    r = box.run("--check", "reader")
    assert r.returncode == 1 and needle in line(r.stdout, "reader")
    r = box.run("apply", "--no-check")
    assert r.returncode == 4
    assert "reader: refusing to allowlist its exec command" in r.stderr
    assert not [c for c in box.writes() if c[:2] == ["approvals", "allowlist"]]


def test_a_channel_binding_on_the_reader_is_drift_and_gets_no_command(tmp_path):
    box = Box(tmp_path)
    box.edit(lambda c: c["bindings"].append({"agentId": "reader", "match": {}}))
    r = box.run("--check")
    assert r.returncode == 1 and "1 channel binding(s), want none" in line(
        r.stdout, "reader"
    )
    assert box.run("apply", "--no-check").returncode == 4
    assert box.get()["_approvals"] == GRANTED


def test_kits_binding_is_not_drift(tmp_path):
    box = Box(tmp_path)
    assert box.run("apply").returncode == 0  # kit carries the telegram binding


@pytest.mark.parametrize(
    "mutate, needle",
    [
        (lambda e: e["kit"].update(model="anthropic/claude-haiku-5-5"), "model"),
        (lambda e: e["finance"].update(model={"primary": "x/y"}), "model 'x/y'"),
        (
            lambda e: e["career"].update(workspace="/elsewhere"),
            "workspace '/elsewhere'",
        ),
    ],
)
def test_a_model_or_workspace_that_differs_is_drift(tmp_path, mutate, needle):
    box = Box(tmp_path)
    box.edit(lambda c: mutate(c["agents"]["entries"]))
    assert box.run("apply", "--no-check").returncode == 0
    r = box.run("--check")
    assert r.returncode == 1 and needle in r.stdout


def test_a_model_mapping_with_the_declared_primary_is_as_declared(tmp_path):
    box = Box(tmp_path)
    box.edit(
        lambda c: c["agents"]["entries"]["finance"].update(
            model={"primary": ROWS["finance"]["model"]}
        )
    )
    assert box.run("apply").returncode == 0


def test_an_extra_allowlisted_command_is_drift_with_the_remove_hint(tmp_path):
    box = Box(tmp_path)
    box.edit(lambda c: c.update(_approvals={"reader": [DOOR, "/usr/bin/python3"]}))
    r = box.run("apply")
    assert r.returncode == 1
    assert (
        "openclaw approvals allowlist remove --agent reader <pattern> for /usr/bin/python3"
        in line(r.stdout, "reader")
    )
    assert box.get()["_approvals"]["reader"] == [DOOR, "/usr/bin/python3"]


# --- Kit asks the owner on a miss (SCR-131 approvals, CORE rule 8) -------------


KIT_CRON = REPO / "scripts/tests/fixtures/kit-cron-commands.txt"


def kit_cron_commands() -> list[str]:
    """The commands Kit's cron prompts run: the live ones in the fixture and every
    `python3|node <path>` the repo's prompt fragments name."""
    found = {
        ln
        for ln in KIT_CRON.read_text().splitlines()
        if ln.strip() and not ln.startswith("#")
    }
    for f in (REPO / "scripts/cron/messages").rglob("*.md"):
        found |= {
            m.group(0)
            for m in re.finditer(
                r"\b(?:python3|node) /home/node/[^\s'\"`]+", f.read_text()
            )
        }
    return sorted(found)


def granted(command: str, agent: str = "kit") -> bool:
    """Whether Kit's grants cover the command as OpenClaw's allowlist reads it:
    each shell segment's executable by name, its shell-split arguments as
    memory_paths.arg_subject renders them. A redirect or heredoc is never
    analyzable, so it is not granted."""
    lex = shlex.shlex(command, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    segments: list[list[str]] = [[]]
    for tok in lex:
        if set(tok) <= set(";&|()<>"):
            if set(tok) & set("<>"):
                return False
            segments.append([])
        else:
            segments[-1].append(tok)
    return all(_segment_granted(seg, agent) for seg in segments if seg)


def _segment_granted(tokens: list[str], agent: str) -> bool:
    exe, *args = tokens
    return any(grant_matches(g, exe, args) for g in ROWS[agent]["exec_grants"])


def test_no_exec_grant_names_a_retired_script():
    # Intent (LIS-392): a grant on a retired path lets a file Kit writes there run
    # unasked. The retired names are the cron rules' own list (rules.retired_names).
    cron = yaml.safe_load((REPO / "scripts/cron/manifest.yaml").read_text())
    retired = cron["rules"]["retired_names"]
    named = [
        (agent, g["argPattern"])
        for agent, row in ROWS.items()
        for g in row.get("exec_grants") or []
        for name in retired
        if re.escape(name) in g["argPattern"]
    ]
    assert named == []


def test_kit_asks_on_a_miss_and_its_scheduled_commands_stay_granted():
    assert entry("kit")["tools"]["exec"] == {"mode": "ask"}
    cmds = kit_cron_commands()
    assert len(cmds) >= 12  # a regex gone stale finds none
    for command in cmds:
        assert granted(command), command


def test_no_kit_cron_prompt_needs_a_heredoc_or_redirect_the_allowlist_cannot_read():
    # OpenClaw's allowlist mode always sends a heredoc or redirect for approval,
    # and a cron run's approval is denied (docs/runbook.md, "Kit's exec asks").
    for f in (REPO / "scripts/cron/messages").rglob("*.md"):
        text = f.read_text().replace("<<<MAIL-SECTION", "")
        assert not re.search(r"<<-?\s*'?[A-Z_]+'?\s*\(newline\)", text), f
        assert not re.search(r"<<'", text), f
        assert not re.search(r"\s2?>>?\s*/", text), f


@pytest.mark.parametrize(
    "command",
    [
        "python3 /tmp/evil.py",
        "python3 /home/node/.openclaw/gates/../../../tmp/x.py",
        "python3 /home/node/.openclaw/agents/kit/workspace/skills/../../../x.py",
        "python3 /home/node/.openclaw/gates/watch-list/watch.py.sh",
        "python3 /home/node/.openclaw/gates/watch-list/watch.py; rm x",
        "bash /home/node/.openclaw/gates/watch-list/watch.py",
        "node /home/node/.openclaw/agents/kit/workspace/skills/x/../../y.js",
        "openclaw cron runs 64e7272e-b6d3-482f-a9de-00fe796cfbb9 --limit 1 --sort desc --json --token x",
        "openclaw cron remove 64e7272e-b6d3-482f-a9de-00fe796cfbb9",
        "python3 /home/node/.openclaw/agents/kit/workspace/skills/video-eval/video_eval.py",
        "python3 /home/node/.openclaw/agents/kit/workspace/skills/new-skill/written_by_kit.py",
        "node /home/node/.openclaw/agents/kit/workspace/skills/new-skill/index.js",
        "python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/gym.py/../../x.py",
        "summarize /home/node/.openclaw/openclaw.json",
        "summarize file:///etc/passwd",
        "summarize http://169.254.169.254/latest/meta-data/",
        "summarize http://localhost:18789/",
        "summarize http://localhost.localdomain/",
        "summarize http://127.0.0.1:18789/",
        "summarize http://2130706433/",
        "summarize http://0x7f.0.0.1/",
        "summarize http://[::1]:18789/",
        "summarize http://openclaw-gateway:18789/",
        "summarize http://user@169.254.169.254/",
        "summarize http://host.docker.internal:18081/",
        "summarize http://HOST.DOCKER.INTERNAL:18081/",
        "summarize http://METADATA.GOOGLE.INTERNAL/computeMetadata/v1/",
        "summarize http://gateway.docker.internal/",
        "summarize http://metadata.google.internal/computeMetadata/v1/",
        "summarize -",
        "clawhub install some-skill",
        "clawhub publish ./skill",
        "gh api -X DELETE repos/lifekit-hq/lifekit-stack",
        "gh pr merge 1",
        "gh pr comment 1 -b hi",
        "gh issue create -t x",
        "gh repo delete lifekit-hq/lifekit-stack",
        "gh pr view 1; rm x",
        "python3 /home/node/.openclaw/agents/kit/workspace/scripts/standing-intents-ending.py --days 3; rm x",
        "python3 /home/node/.openclaw/agents/kit/workspace/scripts/standing-intents-ending.py > /home/node/.openclaw/openclaw.json",
        "gh pr merge 1",
        "grep x /etc/passwd",
        "grep -r x /home/node/.openclaw /home/node/memory/domains/health.md",
        "grep -a . /proc/1/environ /home/node/memory/domains/health.md",
        "gh release download v1.0.0 -R lifekit-hq/lifekit",
        "gh release create v9.9.9",
        "gh release delete v1.0.0 -R lifekit-hq/lifekit --yes",
        "gh release edit v1.0.0 --draft",
        "python3 /home/node/.openclaw/skills/youtube-transcript/transcript.py abc > /tmp/x.txt",
        "python3 /home/node/.openclaw/skills/youtube-transcript/../../x.py",
        "python3 /home/node/.openclaw/skills/other-skill/transcript.py",
        "python3 /home/node/.openclaw/agents/kit/workspace/skills/video-eval/video.py link --origin kit <<'R'",
        "sh /home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh note /home/node/.openclaw/openclaw.json",
        "sh /home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh note ../../openclaw.json",
        "sh /home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh hold ../held.txt --origin x",
        "sh /home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh receipts; rm x",
        "sh /home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/relay.sh steps ../body.txt",
        "sh /home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/other.sh receipts",
        # The Sunday review's life-state grant is read-only: a check-in write asks.
        "life-state set --energy 7 --sleep ok",
        "life-state week; life-state set --energy 1",
    ],
)
def test_a_grant_does_not_cover_an_off_list_command(command):
    assert not granted(command)


@pytest.mark.parametrize(
    "command",
    [
        "summarize https://example.com/opening-hours",
        "summarize https://www.youtube.com/watch?v=abc123 --length short",
        "summarize http://example.com:8080/page?x=1#top",
        'python3 /home/node/.openclaw/agents/kit/workspace/skills/workout-log/wger.py meal-log \'[{"name":"Oats","kcal":350}]\'',
        "python3 /home/node/.openclaw/agents/kit/workspace/skills/needs-you/needs_you.py list",
        'python3 /home/node/.openclaw/agents/kit/workspace/skills/needs-you/needs_you.py open --ask "Book the table?"',
        "python3 /home/node/.openclaw/agents/kit/workspace/skills/needs-you/needs_you.py close abc123",
        "clawhub search calendar sync",
        "gh pr list -R lifekit-hq/lifekit-stack --state open",
        "gh pr view 1143 -R lifekit-hq/lifekit-stack --json title,state",
        "gh issue list -R lifekit-hq/lifekit-stack",
        "gh run view 123456 -R lifekit-hq/lifekit-stack",
        "gh repo view lifekit-hq/lifekit",
        "gh search issues openclaw approvals --limit 5",
        "gh release list -R openclaw/openclaw --limit 20",
        "gh release view v2026.12.16 -R openclaw/openclaw",
    ],
)
def test_the_routine_reads_the_owner_chose_run_unasked(command):
    # The owner's choice on the review of this change: summarize on a web
    # address, ClawHub search and read-only gh are not worth a tap each.
    # gh release list and view joined on Dec 23, 2026: a real Kit turn asked for
    # this week's OpenClaw releases and its only read of them was denied.
    assert granted(command)


def test_a_kit_with_neither_grants_nor_the_ask_policy_gets_the_grants_first(tmp_path):
    box = Box(tmp_path)
    box.edit(lambda c: c["agents"]["entries"]["kit"]["tools"].pop("exec"))
    box.edit(lambda c: c["_approvals"].pop("kit"))
    r = box.run("--check")
    assert r.returncode == 1
    assert "exec grants missing: python3" in line(r.stdout, "kit")
    box.findings(
        {
            "checkId": "policy/tools-exec-security-unapproved",
            "message": "agent 'kit' uses unapproved exec security 'full'.",
            "ocPath": "oc://openclaw.config/agents/entries/kit/tools/exec/mode",
        }
    )
    assert "policy/tools-exec-security-unapproved" in line(
        box.run("--check").stdout, "kit"
    )
    box.findings()  # the policy check answers clean once kit's exec is set
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    order = [c[:2] for c in box.writes()]
    assert order.index(["approvals", "set"]) < order.index(["config", "patch"])
    assert box.get()["agents"]["entries"]["kit"]["tools"]["exec"] == {"mode": "ask"}
    assert box.get()["_approvals"]["kit"] == ROWS["kit"]["exec_grants"]
    before = len(box.writes())
    assert box.run("apply").returncode == 0
    assert [c[:2] for c in box.writes()[before:]] == [["approvals", "allowlist"]]


def test_a_grant_that_cannot_be_set_leaves_kit_on_its_old_policy(tmp_path):
    box = Box(tmp_path)
    box.edit(lambda c: c["agents"]["entries"]["kit"]["tools"].pop("exec"))
    box.edit(lambda c: c["_approvals"].pop("kit"))
    r = box.run("apply", FAKE_SET_FAIL="1")
    assert r.returncode == 4 and "kit: exec grants not set" in r.stderr
    assert "exec" not in box.get()["agents"]["entries"]["kit"]["tools"]


# --- the tool posture, which openclaw policy checks (scripts/agents/policy.jsonc) ---


def finding(check_id: str, agent: str | None, message: str = "x") -> dict:
    where = f"agents/entries/{agent}/tools" if agent else "tools"
    return {
        "checkId": check_id,
        "severity": "error",
        "message": message,
        "ocPath": f"oc://openclaw.config/{where}",
    }


@pytest.mark.parametrize(
    "mutate, check_id",
    [
        (
            lambda e: e["tools"]["deny"].remove("google-workspace__send_*"),
            "policy/tools-required-deny-missing",
        ),
        (
            lambda e: e["tools"]["exec"].update(mode="full"),
            "policy/tools-exec-security-unapproved",
        ),
    ],
)
def test_a_policy_finding_on_the_reader_is_drift_and_gets_no_command(
    tmp_path, mutate, check_id
):
    box = Box(tmp_path)
    box.edit(lambda c: mutate(c["agents"]["entries"]["reader"]))
    box.findings(finding(check_id, "reader"))
    r = box.run("--check", "reader")
    assert r.returncode == 1 and check_id in line(r.stdout, "reader")
    assert box.run("apply", "--no-check").returncode == 4
    assert not [c for c in box.writes() if c[:2] == ["approvals", "allowlist"]]


def test_a_finding_with_no_agent_is_the_policy_rows_drift(tmp_path):
    box = Box(tmp_path)
    box.findings(finding("policy/policy-jsonc-invalid", None, "bad policy.jsonc"))
    r = box.run("--check")
    assert r.returncode == 1
    assert "policy/policy-jsonc-invalid: bad policy.jsonc" in line(r.stdout, "policy")
    assert (
        line(r.stdout, "kit").split()[1] == "ok"
    )  # the agents' rows are not the policy's


def test_a_policy_check_that_does_not_answer_is_exit_3(tmp_path):
    box = Box(tmp_path)
    r = box.run("--check", FAKE_POLICY_DOWN="1")
    assert r.returncode == 3, r.stdout + r.stderr
    assert "no policy check answer" in r.stderr


def test_a_missing_or_stale_policy_file_is_drift_and_apply_installs_it(tmp_path):
    box = Box(tmp_path)
    (box.state / "policy.jsonc").unlink()
    r = box.run("--check")
    assert r.returncode == 1 and "policy.jsonc missing" in line(r.stdout, "policy")
    assert box.run("apply", "--no-check").returncode == 0
    assert (box.state / "policy.jsonc").read_bytes() == POLICY.read_bytes()
    assert box.run("--check").returncode == 0
    (box.state / "policy.jsonc").write_text("{}")
    r = box.run("--check")
    assert r.returncode == 1 and "differs from scripts/agents/policy.jsonc" in line(
        r.stdout, "policy"
    )


def test_a_deny_the_tools_file_does_not_ship_is_drift(tmp_path):
    box = Box(tmp_path)
    box.edit(lambda c: c["agents"]["entries"]["reader"]["tools"]["deny"].append("exec"))
    r = box.run("--check", "reader")
    assert r.returncode == 1
    assert "tools.deny ['exec'], which the tools file does not ship" in line(
        r.stdout, "reader"
    )
    assert box.run("apply", "--no-check").returncode == 4


def test_what_the_owner_allows_always_is_not_drift_and_survives_apply(tmp_path):
    box = Box(tmp_path)
    extra = {
        "pattern": "/usr/bin/gh",
        "argPattern": "sha256:argv:x",
        "source": "allow-always",
    }
    box.edit(lambda c: c["_approvals"]["kit"].append(extra))
    assert box.run("--check", "kit").returncode == 0
    box.edit(lambda c: c["_approvals"]["kit"].pop(0))
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    assert extra in box.get()["_approvals"]["kit"]


def test_a_grant_the_manifest_no_longer_declares_comes_off_live_at_apply(tmp_path):
    # Reverting the pull request that added a grant undoes it live at the next
    # deploy, and the owner's allow-always rows stay (docs/runbook.md, "Kit's
    # exec asks the owner on Telegram").
    grants = ROWS["kit"]["exec_grants"]
    (release,) = [g for g in grants if g["argPattern"].startswith("^release ")]
    (transcript,) = [g for g in grants if "/transcript\\.py" in g["argPattern"]]
    # Rows as OpenClaw stores them: each with an id, a used one with its last
    # command, which the deploy log must not show (docs/PRIVATE.md).
    used = "gh release view v2026.12.14 --repo openclaw/openclaw"
    live = [
        {"id": str(uuid.uuid5(uuid.NAMESPACE_URL, g["argPattern"])), **g}
        for g in grants
        if g is not transcript
    ]
    for row in live:
        if row["argPattern"] == release["argPattern"]:
            row.update(
                lastUsedAt=1798003200000,
                lastUsedCommand=used,
                lastResolvedPath="/usr/bin/gh",
            )
    owners = {
        "id": "0b5e1c7a-3f0d-4d55-9a57-2f0a8e6c1d94",
        "pattern": "/usr/bin/ls",
        "argPattern": "sha256:argv:9f2c4e",
        "source": "allow-always",
        "lastUsedAt": 1798003500000,
        "lastResolvedPath": "/usr/bin/ls",
    }
    box = Box(tmp_path)
    box.edit(lambda c: c["_approvals"].update(kit=[*live, owners]))
    reverted = manifest_with(
        tmp_path, kit={"exec_grants": [g for g in grants if g is not release]}
    )
    r = box.run("--check", "kit", AGENTS_MANIFEST=str(reverted))
    assert r.returncode == 1
    assert (
        f"exec grants no longer declared: gh {release['argPattern']} "
        "(scripts/ensure-agents.sh removes them)" in line(r.stdout, "kit")
    )
    assert used not in r.stdout + r.stderr
    r = box.run("apply", AGENTS_MANIFEST=str(reverted))
    assert r.returncode == 0, r.stdout + r.stderr
    assert line(r.stdout, "kit").split()[1] == "ok"
    assert used not in r.stdout + r.stderr
    kept = [row for row in live if row["argPattern"] != release["argPattern"]]
    assert box.get()["_approvals"]["kit"] == [*kept, owners, transcript]
    # The grant that was missing and the row no grant declares: one write.
    assert [c[:2] for c in box.writes()].count(["approvals", "set"]) == 1
    before = len(box.writes())
    assert box.run("apply", AGENTS_MANIFEST=str(reverted)).returncode == 0
    assert ["approvals", "set"] not in [c[:2] for c in box.writes()[before:]]


def test_an_agents_last_grant_comes_off_live_when_a_revert_drops_it(tmp_path):
    # Reverting the pull request that gave career its grants (youtube-transcript's two
    # scripts) leaves its row with no exec_grants key; the next deploy still takes the
    # grants off live and keeps the owner's allow-always rows.
    grants = ROWS["career"]["exec_grants"]
    owners = {
        "id": "4d2f7a91-8c3e-4b6a-9f1d-0e5c2b7a6d83",
        "pattern": "/usr/bin/ls",
        "argPattern": "sha256:argv:9f2c4e",
        "source": "allow-always",
    }
    box = Box(tmp_path)
    box.edit(lambda c: c["_approvals"].update(career=[*map(dict, grants), owners]))
    rows = yaml.safe_load(MANIFEST.read_text())["agents"]
    next(r for r in rows if r["name"] == "career").pop("exec_grants")
    reverted = tmp_path / "manifest.yaml"
    reverted.write_text(yaml.safe_dump({"agents": rows}))
    r = box.run("--check", "career", AGENTS_MANIFEST=str(reverted))
    assert r.returncode == 1
    for grant in grants:
        assert f"python3 {grant['argPattern']}" in line(r.stdout, "career")
    assert "exec grants no longer declared" in line(r.stdout, "career")
    r = box.run("apply", AGENTS_MANIFEST=str(reverted))
    assert r.returncode == 0, r.stdout + r.stderr
    assert line(r.stdout, "career").split()[1] == "ok"
    assert box.get()["_approvals"]["career"] == [owners]


# --- agent-to-agent -----------------------------------------------------------


def sends(box: Box) -> dict:
    return {
        i: e.get("tools", {}).get("agentToAgent", {}).get("send")
        for i, e in box.get()["agents"]["entries"].items()
    }


def test_every_running_agent_reaches_kit_and_only_kit(tmp_path):
    box = Box(tmp_path)
    box.edit(
        lambda c: c["agents"]["entries"]["career"]["tools"]["agentToAgent"].update(
            send=["kit", "finance"]
        )
    )
    r = box.run("--check")
    assert r.returncode == 1
    assert 'tools.agentToAgent.send=["kit", "finance"], shipped ["kit"]' in line(
        r.stdout, "career"
    )
    assert box.run("apply").returncode == 0
    assert sends(box) == SEND
    assert box.get()["tools"]["agentToAgent"]["allow"] == ALLOW


@pytest.mark.parametrize(
    "allow, needle",
    [
        (None, "with no allow list: every agent is reachable"),
        ([], "with no allow list: every agent is reachable"),
        (["*"], "reaches reader"),
        (ALLOW + ["reader"], "reaches reader"),
        (["kit"], f"allow ['kit'], want {ALLOW}"),
    ],
)
def test_an_allow_list_that_is_not_the_declared_one_is_drift_and_apply_narrows_it(
    tmp_path, allow, needle
):
    box = Box(tmp_path)

    def put(c):
        if allow is None:
            del c["tools"]["agentToAgent"]["allow"]
        else:
            c["tools"]["agentToAgent"]["allow"] = allow

    box.edit(put)
    r = box.run("--check")
    assert r.returncode == 1 and needle in line(r.stdout, "agent-to-agent")
    assert box.run("apply").returncode == 0
    assert box.get()["tools"]["agentToAgent"]["allow"] == ALLOW


@pytest.mark.parametrize("unset", [False, True])
def test_agent_to_agent_off_passes_and_is_not_turned_on(tmp_path, unset):
    box = Box(tmp_path)

    def off(c):
        if unset:
            del c["tools"]["agentToAgent"]
        else:
            c["tools"]["agentToAgent"] = {"enabled": False, "allow": ["kit"]}

    box.edit(off)
    r = box.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "off: no agent can message another" in line(r.stdout, "agent-to-agent")
    assert box.get()["tools"].get("agentToAgent") == (
        None if unset else {"enabled": False, "allow": ["kit"]}
    )


def test_the_reader_never_joins_the_allow_list_and_a_send_to_it_is_cut(tmp_path):
    box = Box(tmp_path)
    box.edit(
        lambda c: c["agents"]["entries"]["reader"]["tools"]["agentToAgent"].update(
            send=["kit"]
        )
    )
    r = box.run("apply")
    # the send is converged first, so the door command still goes in
    assert r.returncode == 0, r.stdout + r.stderr
    assert sends(box)["reader"] == [] and box.get()["_approvals"] == {
        **GRANTED,
        "reader": [DOOR],
    }
    assert "reader" not in box.get()["tools"]["agentToAgent"]["allow"]


def test_a_failed_patch_is_exit_4(tmp_path):
    box = Box(tmp_path)
    box.edit(lambda c: c["tools"]["agentToAgent"].update(allow=["kit"]))
    r = box.run("apply", FAKE_PATCH_FAIL="1")
    assert r.returncode == 4 and "agent-to-agent: config patch failed" in r.stderr


# --- reading the gateway ------------------------------------------------------


def test_log_noise_before_the_json_is_read_through(tmp_path):
    box = Box(tmp_path)
    assert box.run("apply", FAKE_NOISE="1").returncode == 0
    assert box.run("--check", FAKE_NOISE="1").returncode == 0


def test_a_failed_read_is_exit_3_never_an_absent_agent(tmp_path):
    box = Box(tmp_path)
    for args in (("--check",), ("--check", "reader")):
        r = box.run(*args, FAKE_GET_FAIL="1")
        assert r.returncode == 3, args
        assert "gateway closed" in r.stderr


def test_no_gateway_is_exit_3_for_the_check_but_files_still_install(tmp_path):
    box = Box(tmp_path)
    r = box.run("--check", FAKE_NO_GATEWAY="1")
    assert r.returncode == 3 and "no openclaw-gateway container" in r.stderr
    r = box.run("apply", "--no-check", FAKE_NO_GATEWAY="1")
    assert r.returncode == 4
    assert (box.ws("learnclaw") / "AGENTS.md").is_file()


def test_two_matching_gateways_touch_nothing(tmp_path):
    box = Box(tmp_path)
    before = box.snapshot()
    r = box.run("apply", FAKE_TWO_GATEWAYS="1")
    assert r.returncode == 3 and "refusing to act" in r.stderr
    assert box.snapshot() == before
    assert box.openclaw() == []


# --- the manifest -------------------------------------------------------------


def manifest_with(tmp_path: Path, **change) -> Path:
    rows = yaml.safe_load(MANIFEST.read_text())["agents"]
    for name, fields in change.items():
        row = next(r for r in rows if r["name"] == name)
        if fields is None:
            rows.remove(row)
        else:
            row.update(fields)
    path = tmp_path / "manifest.yaml"
    path.write_text(yaml.safe_dump({"agents": rows}))
    return path


def test_a_retired_agent_is_drift_while_it_is_live(tmp_path):
    box = Box(tmp_path)
    path = manifest_with(tmp_path, career={"enabled": False})
    r = box.run("--check", AGENTS_MANIFEST=str(path))
    assert "retired, but live: openclaw agents delete career" in line(
        r.stdout, "career"
    )
    box.edit(lambda c: c["agents"]["entries"].pop("career"))
    assert box.run("apply", AGENTS_MANIFEST=str(path)).returncode == 0
    # a retired agent leaves the allow list
    assert box.get()["tools"]["agentToAgent"]["allow"] == [
        "finance",
        "kit",
        "learnclaw",
    ]


@pytest.mark.parametrize(
    "change, why",
    [
        ({"kit": {"colour": "red"}}, "unknown keys"),
        ({"kit": {"enabled": "yes"}}, "enabled wants true or false"),
        ({"kit": {"workspace": "/srv/kit"}}, "workspace wants a path under"),
        ({"kit": {"tools": "defaults/agents/finance/agent.json"}}, "tools wants"),
        ({"reader": {"model": "anthropic/claude-opus-5-5"}}, "ships model"),
        ({"reader": {"contract": ["GONE.md"]}}, "GONE.md is not in"),
        ({"learnclaw": {"dirs": {"m": 750}}}, "mode 750"),
        ({"reader": {"exec_allowlist": ["door.py"]}}, "absolute paths"),
        ({"career": None}, "career}/agent.json has no row"),
    ],
)
def test_a_bad_manifest_is_exit_2(tmp_path, change, why):
    box = Box(tmp_path)
    r = box.run("--list", AGENTS_MANIFEST=str(manifest_with(tmp_path, **change)))
    assert r.returncode == 2, r.stdout
    assert why in r.stderr


def test_a_row_declared_twice_is_exit_2(tmp_path):
    rows = yaml.safe_load(MANIFEST.read_text())["agents"]
    path = tmp_path / "manifest.yaml"
    path.write_text(yaml.safe_dump({"agents": rows + rows[:1]}))
    r = Box(tmp_path).run("--check", AGENTS_MANIFEST=str(path))
    assert r.returncode == 2 and "kit is declared twice" in r.stderr


def test_the_repo_manifest_declares_every_agent_definition_and_the_owners_rule():
    defined = sorted(f.parent.name for f in DEFS.glob("*/agent.json"))
    assert sorted(ROWS) == defined
    # Ledger (its persona installer's default workspace) is a declared agent.
    ledger = (REPO / "scripts/ledger-persona/ledger-persona.py").read_text()
    (ledger_id,) = re.findall(
        r'^DEFAULT_WORKSPACE = "[^"]*/agents/([^/"]+)/workspace"$', ledger, re.M
    )
    assert ledger_id in ROWS
    for name in ROWS:
        assert entry(name)["tools"]["agentToAgent"]["send"] == SEND[name], name
    assert sorted(n for n in ROWS if SEND[n]) == ALLOW


# --- the wrappers -------------------------------------------------------------


def test_the_check_wrapper_passes_exit_codes_through(tmp_path):
    box = Box(tmp_path)
    r = box.run(script=CHECK)
    assert r.returncode == 1 and "run bash scripts/ensure-agents.sh" in r.stderr
    assert box.run("apply", "--no-check").returncode == 0
    assert box.run(script=CHECK).returncode == 0
    assert box.run(script=CHECK, FAKE_NO_GATEWAY="1").returncode == 3
    r = box.run("--list", script=CHECK)
    assert r.returncode == 0
    assert r.stdout.splitlines()[0] == (
        "kit\t/home/node/.openclaw/agents/kit/workspace\t"
        f"{ROWS['kit']['model']}\tdefaults/agents/kit/agent.json\tenabled"
    )
    assert [ln.split("\t")[0] for ln in r.stdout.splitlines()] == list(ROWS)
    assert box.run("--bogus", script=CHECK).returncode == 2


def test_ensure_agents_stamps_only_a_whole_install(tmp_path):
    box = Box(tmp_path)
    stamp = tmp_path / "installed/agents"
    assert (
        box.run(script=ENSURE, FAKE_PATCH_FAIL="1", FAKE_NO_GATEWAY="1").returncode == 4
    )
    assert not stamp.exists()
    r = box.run(script=ENSURE)
    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads(stamp.read_text())["commit"]


# --- the global tool list the agent canaries prove their caps against ------------


def test_a_live_tools_allow_wider_than_the_canarys_copy_is_drift(tmp_path):
    """The goal: a config drift that widens an agent's tools fails a check. An agent's tools
    are its entry's cut of the global list, so a tool added there must fail the deploy's check."""
    box = Box(tmp_path)
    box.edit(lambda c: c["tools"]["allow"].append("terminal"))
    out = box.run("--check")
    assert out.returncode == 1
    assert "extra ['terminal']" in line(out.stdout, "global-tools")


def test_a_live_tools_profile_that_differs_is_drift(tmp_path):
    box = Box(tmp_path)
    box.edit(lambda c: c["tools"].update(profile="full"))
    out = box.run("--check")
    assert out.returncode == 1
    assert "tools.profile 'full'" in line(out.stdout, "global-tools")


def test_the_live_tools_list_the_canaries_copy_names_is_not_drift(tmp_path):
    out = Box(tmp_path).run("--check")
    assert line(out.stdout, "global-tools").split()[1] == "ok"
