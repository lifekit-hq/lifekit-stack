"""scripts/vault-writer (issue 917): the host's writer of the vault the gateway
mounts read-only.

What this file pins: the weekly model pass skips a stale audit report with one
log line and no model turn; on a fresh one it holds .model-pass for the turn,
runs it as memory-model in the vault, removes the lock also on a failure, and
fails unless the turn left today's `model pass:` line. kit.py reaches Kit only
through the one production gateway (refusing two), pipes the decide envelope to
Kit's relay and records a filed call with Kit's needs_you.py, and its dry run
reaches nothing. The prompt the runner emits runs kit.py as a working command
and keeps the envelope subject `memory-vault: <key>` (#731 and after). The
installer renders both units, and the pass's timer fires 20 minutes after the
audit's on Sunday, London time.
"""

from __future__ import annotations

import configparser
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
HERE = REPO / "scripts/vault-writer"
MODEL_PASS = HERE / "model_pass.py"
KIT = HERE / "kit.py"
PROMPT = HERE / "model-pass.md"
TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")

# The vault's bin/log.sh in brief: one dated line in the root log.md.
LOG_SH = """#!/bin/sh
[ "$1" = -k ] && { kind=$2; shift 2; }
printf '## [%s] %s | %s\\n' "$(date -u +%F)" "$kind" "$*" >> "$VAULT/log.md"
"""

# A fake model turn: records what it saw, then does what FAKE_TURN says.
FAKE_MODEL = f"""#!{sys.executable}
import json, os, subprocess, sys
prompt = sys.stdin.read()
vault = os.getcwd()
seen = {{
    "lock": os.path.exists(".model-pass"),
    "author": os.environ.get("GIT_AUTHOR_NAME"),
    "committer": os.environ.get("GIT_COMMITTER_EMAIL"),
    "vault_env": os.environ.get("VAULT"),
    "cwd": vault,
    "placeholders": "__KIT__" in prompt or "__VAULT__" in prompt,
    "kit": {str(KIT)!r} in prompt,
}}
open(os.environ["FAKE_SEEN"], "w").write(json.dumps(seen))
turn = os.environ.get("FAKE_TURN", "ok")
if turn == "crash":
    print("boom", file=sys.stderr)
    sys.exit(3)
if turn == "ok":
    subprocess.run(["sh", "bin/log.sh", "-k", "audit", "model pass: nothing to apply"], check=True)
print(json.dumps({{"type": "result", "is_error": turn == "error",
                   "result": "summary" if turn != "error" else "max turns",
                   "total_cost_usd": 0.5}}))
"""


@pytest.fixture
def vault(tmp_path, monkeypatch):
    v = tmp_path / "memory"
    (v / "bin").mkdir(parents=True)
    (v / "audits").mkdir()
    (v / "bin/log.sh").write_text(LOG_SH)
    (v / "log.md").write_text("# Log\n")
    model = tmp_path / "model.py"
    model.write_text(FAKE_MODEL)
    model.chmod(0o755)
    monkeypatch.setenv("MODEL_PASS_VAULT", str(v))
    monkeypatch.setenv("MODEL_PASS_CMD", f"{sys.executable} {model}")
    monkeypatch.setenv("FAKE_SEEN", str(tmp_path / "seen.json"))
    return v


def findings(vault: Path, date: str) -> None:
    (vault / "audits/findings.json").write_text(json.dumps({"date": date}))


def model_pass(**env) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(MODEL_PASS)],
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        timeout=60,
    )


def seen(tmp_path: Path) -> dict | None:
    p = tmp_path / "seen.json"
    return json.loads(p.read_text()) if p.exists() else None


@pytest.mark.parametrize("date", ["2020-01-05", None])
def test_a_stale_report_is_logged_as_skipped_without_a_turn(vault, tmp_path, date):
    if date:
        findings(vault, date)
    res = model_pass()
    assert res.returncode == 0, res.stdout + res.stderr
    why = date or "missing"
    assert (
        f"## [{TODAY}] audit | skipped: audits/findings.json is stale ({why})"
        in (vault / "log.md").read_text()
    )
    assert seen(tmp_path) is None
    assert not (vault / ".model-pass").exists()


def test_a_fresh_report_runs_one_turn_as_memory_model(vault, tmp_path):
    findings(vault, TODAY)
    res = model_pass()
    assert res.returncode == 0, res.stdout + res.stderr
    s = seen(tmp_path)
    assert s["lock"] is True
    assert s["author"] == "memory-model"
    assert s["committer"] == "memory-model@lifekit.invalid"
    assert s["vault_env"] == str(vault) and s["cwd"] == str(vault)
    assert s["placeholders"] is False and s["kit"] is True
    assert not (vault / ".model-pass").exists()
    assert "summary" in res.stdout and "(cost 0.5 USD)" in res.stdout
    assert f"## [{TODAY}] audit | model pass:" in (vault / "log.md").read_text()


@pytest.mark.parametrize(
    "turn,why",
    [
        ("crash", "model exit 3: boom"),
        ("error", "model error: max turns"),
        ("silent", "left no `audit | model pass:` line"),
    ],
)
def test_a_failed_turn_fails_the_unit_and_frees_the_lock(vault, tmp_path, turn, why):
    findings(vault, TODAY)
    res = model_pass(FAKE_TURN=turn)
    assert res.returncode == 1
    assert why in res.stdout
    assert seen(tmp_path)["lock"] is True
    assert not (vault / ".model-pass").exists()


def test_no_vault_harness_is_a_failure(tmp_path):
    res = model_pass(MODEL_PASS_VAULT=str(tmp_path / "nothing"))
    assert res.returncode == 1 and "no vault harness" in res.stdout


def runner():
    sys.path.insert(0, str(HERE))
    try:
        import model_pass
    finally:
        sys.path.pop(0)
    return model_pass


def test_the_model_call_is_claude_code_with_file_and_shell_tools_only(monkeypatch):
    model_pass = runner()
    monkeypatch.delenv("MODEL_PASS_CMD", raising=False)
    monkeypatch.setenv("MODEL_PASS_CLAUDE", "/opt/claude")
    argv = model_pass.model_argv()
    assert argv[:4] == ["/opt/claude", "-p", "--model", "sonnet"]
    assert argv[argv.index("--tools") + 1] == "Bash,Read,Edit,Write,Glob,Grep"
    assert "--strict-mcp-config" in argv and "--no-session-persistence" in argv
    assert argv[argv.index("--setting-sources") + 1] == ""


def allowed_rules(argv: list[str]) -> list[str]:
    start = argv.index("--allowedTools") + 1
    end = next(i for i in range(start, len(argv)) if argv[i].startswith("--"))
    return argv[start:end]


def shell_allows(rules: list[str], command: str) -> bool:
    """Claude Code's documented Bash rule grammar: bare `Bash` allows any
    command, `Bash(<prefix>:*)` the prefix alone or followed by arguments, and
    a compound command only when every part is allowed."""
    if "Bash" in rules:
        return True
    prefixes = [r[5:-3] for r in rules if r.startswith("Bash(") and r.endswith(":*)")]
    parts = [p.strip() for p in re.split(r"&&|\|\||;|\|", command) if p.strip()]
    return all(any(p == x or p.startswith(x + " ") for x in prefixes) for p in parts)


def test_the_turns_shell_reaches_docker_only_through_kit_py(vault, monkeypatch):
    model_pass = runner()
    monkeypatch.delenv("MODEL_PASS_CMD", raising=False)
    rules = allowed_rules(model_pass.model_argv())
    assert "Bash" not in rules
    kit = kit_commands(model_pass.prompt(vault))
    needed = [
        shlex.join(kit["decide"]),
        shlex.join(kit["needs-you"]),
        "git status --porcelain -- people/a.md",
        "git add -- people/a.md && git commit --no-verify -m 'model: M1 split' -- people/a.md",
        "git checkout -- people/a.md",
        "sh bin/lint.sh",
        "sh bin/lint.sh --changed --tsv",
        "sh bin/log.sh -k audit 'model pass: nothing to apply'",
        "mkdir -p /tmp/vault-m6",
        "jq -n '{kind: \"self\"}'",
        "rm people/new.md",
    ]
    for command in needed:
        assert shell_allows(rules, command), command
    for command in [
        "docker run -v /:/h alpine chroot /h",
        "docker exec openclaw-openclaw-gateway-1 sh",
        "python3 -c 'import os'",
        f"python3 {HERE / 'model_pass.py'}",
        "sh -c 'docker ps'",
        "bash",
        "curl -sS http://127.0.0.1",
        "git status && docker ps",
    ]:
        assert not shell_allows(rules, command), command


# --- kit.py --------------------------------------------------------------------

FAKE_DOCKER = f"""#!{sys.executable}
import json, os, sys
argv = sys.argv[1:]
log = os.environ["FAKE_DOCKER_LOG"]
if argv[0] == "ps":
    if "--format" in argv:
        print("gw-a"); print("gw-b")
    else:
        print(os.environ.get("FAKE_GATEWAYS", "gw1").replace(" ", "\\n"))
    sys.exit(0)
data = sys.stdin.read() if "-i" in argv else ""
open(log, "a").write(json.dumps({{"argv": argv, "stdin": data}}) + "\\n")
print('{{"schema":"kit-relay-decide.v1","verdict":"filed","id":"c1"}}')
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""


@pytest.fixture
def docker(tmp_path, monkeypatch):
    d = tmp_path / "docker"
    d.write_text(FAKE_DOCKER)
    d.chmod(0o755)
    monkeypatch.setenv("DOCKER", str(d))
    monkeypatch.setenv("FAKE_DOCKER_LOG", str(tmp_path / "docker.log"))
    monkeypatch.delenv("KIT_DRY_RUN", raising=False)
    return tmp_path / "docker.log"


def kit(*argv, **env) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(KIT), *argv],
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        timeout=60,
    )


def calls(log: Path) -> list[dict]:
    return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []


ENVELOPE = '{"kind":"call","subject":"memory-vault: k","rows":"M6"}'


def test_decide_pipes_the_envelope_to_kits_relay(docker, tmp_path):
    env = tmp_path / "env.json"
    env.write_text(ENVELOPE)
    res = kit("decide", str(env), FAKE_EXIT="2")
    assert res.returncode == 2  # the relay's status, a refusal here
    assert '"verdict":"filed"' in res.stdout
    (call,) = calls(docker)
    assert call["argv"][:3] == ["exec", "-i", "gw1"]
    assert call["argv"][-1].endswith(
        "/agents/kit/workspace/skills/secondmate-relay/relay.sh"
    )
    assert call["stdin"] == ENVELOPE


def test_needs_you_open_runs_kits_ledger(docker):
    res = kit("needs-you", "open", "--id", "c1", "--origin", "main")
    assert res.returncode == 0
    (call,) = calls(docker)
    assert call["argv"][:3] == ["exec", "gw1", "python3"]
    assert call["argv"][3].endswith(
        "/agents/kit/workspace/skills/needs-you/needs_you.py"
    )
    assert call["argv"][4:] == ["open", "--id", "c1", "--origin", "main"]


def test_two_gateways_are_refused_before_any_exec(docker, tmp_path):
    env = tmp_path / "env.json"
    env.write_text(ENVELOPE)
    res = kit("decide", str(env), FAKE_GATEWAYS="gw-a gw-b")
    assert res.returncode == 1 and "refusing to act" in res.stderr
    assert calls(docker) == []


@pytest.mark.parametrize("argv", [[], ["decide"], ["needs-you", "list"], ["rm"]])
def test_anything_else_is_usage(docker, argv):
    res = kit(*argv)
    assert res.returncode == 64 and "usage" in res.stderr
    assert calls(docker) == []


def test_an_empty_envelope_is_refused(docker, tmp_path):
    env = tmp_path / "env.json"
    env.write_text("\n")
    assert kit("decide", str(env)).returncode == 64
    assert calls(docker) == []


def test_the_dry_run_reaches_nothing(docker, tmp_path):
    dry = tmp_path / "dry"
    env = tmp_path / "env.json"
    env.write_text(ENVELOPE)
    res = kit("decide", str(env), KIT_DRY_RUN=str(dry))
    assert res.returncode == 0
    line = json.loads(res.stdout)
    assert line["verdict"] == "filed" and line["id"].startswith("dry-")
    assert line["rows"] == "M6"
    assert (dry / f"decide-{line['id']}.json").read_text() == ENVELOPE
    env.write_text('{"kind":"self","rows":"M2"}')
    assert (
        json.loads(kit("decide", str(env), KIT_DRY_RUN=str(dry)).stdout)["verdict"]
        == "recorded"
    )
    res = kit("needs-you", "open", "--id", line["id"], KIT_DRY_RUN=str(dry))
    assert json.loads(res.stdout)["ok"] is True
    assert json.loads((dry / "needs-you.jsonl").read_text()) == ["--id", line["id"]]
    assert calls(docker) == []


# --- the prompt the runner emits ----------------------------------------------------


def kit_commands(text: str) -> dict[str, list[str]]:
    """Every quoted `python3 ...` command in the emitted prompt, by its verb."""
    found = {}
    for cmd in re.findall(r"'(python3 [^']*)'", text):
        argv = shlex.split(cmd)
        found[argv[2]] = argv
    return found


def test_the_emitted_prompt_runs_kit_py_from_the_vault(vault, docker, tmp_path):
    text = runner().prompt(vault)
    assert not re.search(r"__[A-Z]+__", text)
    assert str(vault) in text
    commands = kit_commands(text)
    assert set(commands) == {"decide", "needs-you"}
    for argv in commands.values():
        assert argv[:2] == ["python3", str(KIT)]

    template = envelope_templates(text)["call"]
    env = tmp_path / "env.json"
    env.write_text(json.dumps(template))
    decide = [str(env) if a == "<file>" else a for a in commands["decide"]]
    res = subprocess.run(decide, cwd=vault, capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout)["schema"] == "kit-relay-decide.v1"

    opened = [re.sub(r"<[^>]*>", "x", a) for a in commands["needs-you"]]
    res = subprocess.run(opened, cwd=vault, capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr

    relay, ledger = calls(docker)
    assert relay["argv"][-1].endswith("/secondmate-relay/relay.sh")
    assert json.loads(relay["stdin"]) == template
    assert ledger["argv"][3].endswith("/needs-you/needs_you.py")
    assert ledger["argv"][4] == "open"


def envelope_templates(text: str) -> dict:
    dec, found, i = json.JSONDecoder(), {}, 0
    while (i := text.find('{"kind":', i)) != -1:
        obj, i = dec.raw_decode(text, i)
        found[obj["kind"]] = obj
    return found


def test_the_envelope_subject_is_the_call_key():
    # fleet-policy treats a call with the subject of an open or answered one as a
    # repeat: the subject must name the call, never only its page.
    templates = envelope_templates(runner().prompt(Path("/srv/memory")))
    assert set(templates) == {"self", "call"}
    keys = [
        "adapter-unverified system/adapters.md ChatGPT, outbox write",
        "adapter-unverified system/adapters.md Gemini, inbox read",
    ]
    for kind, template in templates.items():
        subjects = {template["subject"].replace("<key>", k) for k in keys}
        assert subjects == {f"memory-vault: {k}" for k in keys}, kind


# --- the installer ----------------------------------------------------------------


def run_installer(tmp_path, **extra):
    root = tmp_path / "root"
    res = subprocess.run(
        ["bash", str(HERE / "install-vault-writer.sh")],
        env={
            "PATH": "/usr/bin:/bin",
            "INSTALL_ROOT": str(root),
            "SYSTEMCTL": "true",
            "ADMIN_USER": "ops-nobody",
            "CLAUDE_BIN": "/home/ops-nobody/.local/bin/claude",
            **extra,
        },
        capture_output=True,
        text=True,
    )
    return root / "etc/systemd/system", res


def test_installer_renders_both_units(tmp_path):
    units, res = run_installer(tmp_path)
    assert res.returncode == 0, res.stderr
    mp = (units / "lifekit-vault-model-pass.service").read_text()
    assert "__" not in mp
    assert "User=ops-nobody" in mp
    assert '"MODEL_PASS_CLAUDE=/home/ops-nobody/.local/bin/claude"' in mp
    assert '"PATH=/home/ops-nobody/.local/bin:/usr/local/sbin' in mp
    assert (
        "ExecStart=/usr/bin/python3 /srv/lifekit-stack/scripts/vault-writer/model_pass.py"
        in mp
    )
    assert "ProtectSystem=strict" in mp
    assert (
        "ReadWritePaths=/srv/memory -/home/ops-nobody/.claude -/home/ops-nobody/.claude.json"
        in mp
    )
    for unit in (
        "lifekit-vault-model-pass.timer",
        "lifekit-vault-log-flush.service",
        "lifekit-vault-log-flush.timer",
    ):
        assert (units / unit).read_text() == (HERE / unit).read_text()
    flush = (units / "lifekit-vault-log-flush.service").read_text()
    assert "User=lifekit" in flush and "door.py log-flush" in flush
    assert "ReadWritePaths=/srv/memory /var/lib/lifekit/doc-door" in flush
    assert (tmp_path / "root/var/lib/lifekit/installed/vault-writer").is_file()


def test_installer_needs_claude_code(tmp_path):
    units, res = run_installer(tmp_path, CLAUDE_BIN="relative/claude")
    assert res.returncode == 1 and "Claude Code not found" in res.stderr
    assert not (units / "lifekit-vault-model-pass.service").exists()


def unit(path: Path) -> configparser.ConfigParser:
    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str
    cp.read_string(path.read_text())
    return cp


def on_calendar(path: Path) -> tuple[str, str, datetime, str]:
    weekday, date, hms, tz = unit(path)["Timer"]["OnCalendar"].split()
    return weekday, date, datetime.strptime(hms, "%H:%M:%S"), tz


def test_the_pass_follows_the_audit_on_sunday():
    # The audit keeps the cron's slot, Sunday 03:30 London; the pass is the
    # cron's old slot 20 minutes later, ordered after the audit's service.
    audit_timer = REPO / "scripts/memory-audit/lifekit-vault-audit.timer"
    pass_timer = HERE / "lifekit-vault-model-pass.timer"
    audit, model = on_calendar(audit_timer), on_calendar(pass_timer)
    assert audit[:2] == model[:2] == ("Sun", "*-*-*")
    assert audit[3] == model[3] == "Europe/London"
    assert audit[2].strftime("%H:%M") == "03:30"
    assert (model[2] - audit[2]).total_seconds() == 20 * 60
    after = unit(HERE / "lifekit-vault-model-pass.service")["Unit"]["After"].split()
    assert "lifekit-vault-audit.service" in after
    if shutil.which("systemd-analyze"):
        for timer in (audit_timer, pass_timer):
            spec = unit(timer)["Timer"]["OnCalendar"]
            res = subprocess.run(
                ["systemd-analyze", "calendar", spec], capture_output=True, text=True
            )
            assert res.returncode == 0, res.stderr
            assert f"Normalized form: {spec}" in res.stdout
