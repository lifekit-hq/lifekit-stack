"""scripts/vault-writer (issue 917): the host's writer of the vault the gateway
mounts read-only.

What this file pins: the weekly model pass skips a stale audit report with one
log line and no model turn; on a fresh one it holds .model-pass for the turn,
runs it as memory-model in the vault, removes the lock also on a failure, and
fails unless the turn, following the emitted prompt's own log command, left
today's `model pass:` line and wrote audits/m6-calls.json. The relay step
records each listed call whose key is not yet settled in Kit's needs-you
ledger, once, through kit.py and commits audits/m6-decided.json; the call shape
the prompt gives passes its checks. kit.py reaches Kit only through
the one production gateway (refusing two), and its dry run reaches nothing.
The installer renders the units, enables a timer new to the host but never
turns back on one already installed and disabled or masked, the turn's unit hides the docker socket and
the user-manager bus and hands off to the owner-calls unit, and the pass's timer fires 20 minutes after
the audit's on Sunday, London time.

The date the scripts read is pinned through MODEL_PASS_TODAY for the whole
test, never read from the wall clock: every test that reads it runs on two
pinned dates a day apart, neither of them today, so a run that crosses
00:00 UTC sees the same date its fixtures were written with.
"""

from __future__ import annotations

import configparser
import json
import os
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
# Two pinned dates a day apart, so no test hangs on which day it is.
PINNED = ["2001-02-03", "2001-02-04"]

# The vault's bin/log.sh in brief: one dated line in the root log.md, dated
# with the pinned date as the scripts read it.
LOG_SH = """#!/bin/sh
[ "$1" = -k ] && { kind=$2; shift 2; }
printf '## [%s] %s | %s\\n' "$MODEL_PASS_TODAY" "$kind" "$*" >> "$VAULT/log.md"
"""

# A fake model turn: records what it saw, then does what FAKE_TURN says. Its
# closing log line is the command and text the emitted prompt quotes, run as
# written, and its call list goes where the prompt says.
FAKE_MODEL = f"""#!{sys.executable}
import json, os, re, shlex, subprocess, sys
prompt = sys.stdin.read()
vault = os.getcwd()
seen = {{
    "lock": os.path.exists(".model-pass"),
    "author": os.environ.get("GIT_AUTHOR_NAME"),
    "committer": os.environ.get("GIT_COMMITTER_EMAIL"),
    "vault_env": os.environ.get("VAULT"),
    "cwd": vault,
    "placeholders": re.search(r"__[A-Z]+__", prompt) is not None,
}}
open(os.environ["FAKE_SEEN"], "w").write(json.dumps(seen))
turn = os.environ.get("FAKE_TURN", "ok")
if turn == "crash":
    print("boom", file=sys.stderr)
    sys.exit(3)
if turn in ("ok", "nocalls"):
    log = re.search(r"one line with '([^']*-k audit <line>)'", prompt).group(1)
    line = re.search(r"or '(model pass: nothing to apply)'", prompt).group(1)
    argv = [line if a == "<line>" else a for a in shlex.split(log)]
    subprocess.run(argv, check=True)
if turn == "ok":
    calls = re.search(r"List every call of this run in (\\S+) ", prompt).group(1)
    open(calls, "w").write(os.environ.get("FAKE_CALLS", "[]\\n"))
print(json.dumps({{"type": "result", "is_error": turn == "error",
                   "result": "summary" if turn != "error" else "max turns",
                   "total_cost_usd": 0.5}}))
"""


@pytest.fixture(params=PINNED)
def today(request, monkeypatch) -> str:
    monkeypatch.setenv("MODEL_PASS_TODAY", request.param)
    return request.param


@pytest.fixture
def vault(tmp_path, monkeypatch, today):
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


def model_pass(*argv, **env) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(MODEL_PASS), *argv],
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        timeout=60,
    )


def seen(tmp_path: Path) -> dict | None:
    p = tmp_path / "seen.json"
    return json.loads(p.read_text()) if p.exists() else None


@pytest.mark.parametrize("date", ["2020-01-05", None])
def test_a_stale_report_is_logged_as_skipped_without_a_turn(
    vault, tmp_path, today, date
):
    if date:
        findings(vault, date)
    res = model_pass()
    assert res.returncode == 0, res.stdout + res.stderr
    why = date or "missing"
    assert (
        f"## [{today}] audit | skipped: audits/findings.json is stale ({why})"
        in (vault / "log.md").read_text()
    )
    assert seen(tmp_path) is None
    assert not (vault / ".model-pass").exists()


def test_a_fresh_report_runs_one_turn_as_memory_model(vault, tmp_path, today):
    findings(vault, today)
    res = model_pass()
    assert res.returncode == 0, res.stdout + res.stderr
    s = seen(tmp_path)
    assert s["lock"] is True
    assert s["author"] == "memory-model"
    assert s["committer"] == "memory-model@lifekit.invalid"
    assert s["vault_env"] == str(vault) and s["cwd"] == str(vault)
    assert s["placeholders"] is False
    assert not (vault / ".model-pass").exists()
    assert "summary" in res.stdout and "(cost 0.5 USD)" in res.stdout
    assert f"## [{today}] audit | model pass:" in (vault / "log.md").read_text()
    assert json.loads((vault / "audits/m6-calls.json").read_text()) == []


@pytest.mark.parametrize(
    "turn,why",
    [
        ("crash", "model exit 3: boom"),
        ("error", "model error: max turns"),
        ("silent", "left no `audit | model pass:` line"),
        ("nocalls", "wrote no audits/m6-calls.json"),
    ],
)
def test_a_failed_turn_fails_the_unit_and_frees_the_lock(
    vault, tmp_path, today, turn, why
):
    findings(vault, today)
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


def test_unpinned_today_is_the_utc_date(monkeypatch):
    # Production sets no MODEL_PASS_TODAY: the date is the wall clock's, in UTC.
    model_pass = runner()
    monkeypatch.delenv("MODEL_PASS_TODAY", raising=False)
    before = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    got = model_pass.today()
    after = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    assert got in (before, after)
    monkeypatch.setenv("MODEL_PASS_TODAY", "2001-02-03")
    assert model_pass.today() == "2001-02-03"


def test_the_model_call_is_claude_code_with_file_and_shell_tools_only(monkeypatch):
    model_pass = runner()
    monkeypatch.delenv("MODEL_PASS_CMD", raising=False)
    monkeypatch.setenv("MODEL_PASS_CLAUDE", "/opt/claude")
    argv = model_pass.model_argv()
    assert argv[:4] == ["/opt/claude", "-p", "--model", "sonnet"]
    assert argv[argv.index("--tools") + 1] == "Bash,Read,Edit,Write,Glob,Grep"
    assert argv[argv.index("--allowedTools") + 1] == "Bash,Read,Edit,Write,Glob,Grep"
    assert "--strict-mcp-config" in argv and "--no-session-persistence" in argv
    assert argv[argv.index("--setting-sources") + 1] == ""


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
open(log, "a").write(json.dumps({{"argv": argv}}) + "\\n")
mode = os.environ.get("FAKE_LEDGER", "ok")
cid = argv[argv.index("--id") + 1]
out = {{
    "ok": {{"ok": True}},
    "fail": {{"ok": False, "error": "ledger is read-only"}},
    "open": {{"ok": False, "error": f"id '{{cid}}' is already open; pick another id"}},
}}[mode]
print(json.dumps(out))
sys.exit(0 if out["ok"] else 1)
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


def test_needs_you_open_runs_kits_ledger(docker):
    res = kit("needs-you", "open", "--id", "c1", "--origin", "main")
    assert res.returncode == 0
    (call,) = calls(docker)
    assert call["argv"][:3] == ["exec", "gw1", "python3"]
    assert call["argv"][3].endswith(
        "/agents/kit/workspace/skills/needs-you/needs_you.py"
    )
    assert call["argv"][4:] == ["open", "--id", "c1", "--origin", "main"]


def test_two_gateways_are_refused_before_any_exec(docker):
    res = kit("needs-you", "open", "--id", "c1", FAKE_GATEWAYS="gw-a gw-b")
    assert res.returncode == 1 and "refusing to act" in res.stderr
    assert calls(docker) == []


@pytest.mark.parametrize(
    "argv", [[], ["decide", "env.json"], ["needs-you", "list"], ["rm"]]
)
def test_anything_else_is_usage(docker, argv):
    res = kit(*argv)
    assert res.returncode == 64 and "usage" in res.stderr
    assert calls(docker) == []


def test_the_dry_run_reaches_nothing(docker, tmp_path):
    dry = tmp_path / "dry"
    res = kit("needs-you", "open", "--id", "c1", KIT_DRY_RUN=str(dry))
    assert json.loads(res.stdout)["ok"] is True
    assert json.loads((dry / "needs-you.jsonl").read_text()) == ["--id", "c1"]
    assert calls(docker) == []


# --- the owner calls (model_pass.py relay) -------------------------------------------


def git(vault: Path, *argv: str) -> str:
    return subprocess.run(
        ["git", "-C", str(vault), "-c", "user.name=t", "-c", "user.email=t@t", *argv],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


@pytest.fixture
def repo(vault):
    git(vault, "init", "-q")
    git(vault, "add", "-A")
    git(vault, "commit", "-qm", "init")
    return vault


def listed(key: str, ask: str = "Which figure wins on people/a.md?") -> dict:
    return {"key": key, "ask": ask, "options": ["the newer one", "keep both"]}


def relay(vault: Path, listed_calls: list, decided: list | None = None, **env):
    findings(vault, os.environ["MODEL_PASS_TODAY"])
    (vault / "audits/m6-calls.json").write_text(json.dumps(listed_calls))
    if decided is not None:
        (vault / "audits/m6-decided.json").write_text(json.dumps(decided))
    return model_pass("relay", **env)


def decided(vault: Path) -> list:
    return json.loads((vault / "audits/m6-decided.json").read_text())


def ledger(log: Path) -> list[list[str]]:
    return [c["argv"][4:] for c in calls(log)]


def contexts(log: Path) -> list[str]:
    return [a[a.index("--context") + 1] for a in ledger(log)]


# sha256("new one")[:16]
NEW_ONE_ID = "vault-20a96de1d7f9c250"


def test_relay_records_each_new_call_in_kits_ledger_and_commits_it(repo, docker):
    res = relay(
        repo,
        [listed("old a"), listed("old self"), listed("new one", ask="Split X?")],
        [
            {"key": "old a", "verdict": "filed", "id": "c0"},
            {"key": "old self", "verdict": "recorded", "id": "s0", "answer": "X wins"},
            {"key": "gone b", "verdict": "filed", "id": "c9"},
        ],
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert ledger(docker) == [[
        "open", "--id", NEW_ONE_ID, "--ask", "Split X?",
        "--option", "the newer one", "--option", "keep both",
        "--origin", "main", "--context", "vault new one",
    ]]  # fmt: skip
    assert decided(repo) == [
        {"key": "new one", "verdict": "filed", "id": NEW_ONE_ID},
        {"key": "old a", "verdict": "filed", "id": "c0"},
        {"key": "old self", "verdict": "recorded", "id": "s0", "answer": "X wins"},
    ]
    assert (repo / "audits/m6-decided.json").read_text().endswith("]\n")
    head = git(repo, "log", "-1", "--format=%an|%s", "--", "audits/m6-decided.json")
    assert head.strip() == "memory-model|model: M6 owner calls"
    assert git(repo, "status", "--porcelain", "--", "audits/m6-decided.json") == ""
    assert not (repo / ".model-pass").exists()


@pytest.mark.parametrize(
    "bad",
    [
        listed("a", ask="listed twice"),
        {"key": "b", "options": ["x", "y"]},
        {"key": "c", "ask": "one way only?", "options": ["x"]},
        {"key": "d", "envelope": {"kind": "call"}},
        "e",
    ],
)
def test_relay_sends_no_malformed_or_repeated_call(repo, docker, bad):
    res = relay(repo, [listed("a"), bad])
    assert res.returncode == 0, res.stdout + res.stderr
    assert contexts(docker) == ["vault a"]
    assert [d["key"] for d in decided(repo)] == ["a"]


def test_a_call_refused_by_the_retired_verb_is_recorded_now(repo, docker):
    res = relay(
        repo,
        [listed("a")],
        [{"key": "a", "verdict": "refused", "message": "no options"}],
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert contexts(docker) == ["vault a"]
    assert [d["verdict"] for d in decided(repo)] == ["filed"]


def test_a_call_kit_cannot_record_fails_and_is_left_out(repo, docker):
    res = relay(repo, [listed("a")], FAKE_LEDGER="fail")
    assert res.returncode == 1 and "not recorded for Kit" in res.stdout
    assert "ledger is read-only" in res.stdout
    assert decided(repo) == []


def test_a_call_already_open_in_the_ledger_counts_as_recorded(repo, docker):
    # A run that recorded the call and died before its commit sends it again.
    res = relay(repo, [listed("new one")], FAKE_LEDGER="open")
    assert res.returncode == 0, res.stdout + res.stderr
    assert decided(repo) == [{"key": "new one", "verdict": "filed", "id": NEW_ONE_ID}]


def test_relay_sends_nothing_on_a_stale_report(repo, docker):
    (repo / "audits/m6-calls.json").write_text(json.dumps([listed("a")]))
    findings(repo, "2020-01-05")
    res = model_pass("relay")
    assert res.returncode == 0, res.stdout + res.stderr
    assert calls(docker) == []
    assert not (repo / "audits/m6-decided.json").exists()


def test_the_prompts_call_shape_reaches_kit_through_the_relay(repo, docker, tmp_path):
    text = runner().prompt(repo)
    template, _ = json.JSONDecoder().raw_decode(text, text.index('{"key": "<key>"'))
    call = {**template, "key": "page-too-long people/b.md"}
    dry = tmp_path / "dry"
    res = relay(repo, [call], KIT_DRY_RUN=str(dry))
    assert res.returncode == 0, res.stdout + res.stderr
    assert [d["key"] for d in decided(repo)] == ["page-too-long people/b.md"]
    (opened,) = [
        json.loads(x) for x in (dry / "needs-you.jsonl").read_text().splitlines()
    ]
    assert opened[opened.index("--ask") + 1] == template["ask"]
    assert opened.count("--option") == len(template["options"]) == 2
    assert calls(docker) == []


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


def test_installer_renders_the_units(tmp_path):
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
    calls_unit = (units / "lifekit-vault-owner-calls.service").read_text()
    assert "__" not in calls_unit and "User=ops-nobody" in calls_unit
    assert (
        "ExecStart=/usr/bin/python3 /srv/lifekit-stack/scripts/vault-writer/model_pass.py relay"
        in calls_unit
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
    assert "ReadOnlyPaths=-/srv/memory/domains/learning" in flush
    assert (tmp_path / "root/var/lib/lifekit/installed/vault-writer").is_file()


def test_the_turns_unit_hides_docker_and_the_user_bus_and_hands_off_the_calls(tmp_path):
    units, res = run_installer(tmp_path)
    assert res.returncode == 0, res.stderr
    turn = unit(units / "lifekit-vault-model-pass.service")
    hidden = [p.lstrip("-") for p in turn["Service"]["InaccessiblePaths"].split()]
    assert "/run/docker.sock" in hidden
    # the admin's lingering user manager listens on /run/user/<uid>/bus: a
    # `systemd-run --user` there would start docker outside the sandbox.
    assert "/run/user" in hidden
    # the admin's key is in its own authorized_keys: a loopback ssh session
    # would run docker outside the sandbox.
    assert "/home/ops-nobody/.ssh" in hidden
    assert turn["Unit"]["OnSuccess"] == "lifekit-vault-owner-calls.service"
    owner = unit(units / "lifekit-vault-owner-calls.service")
    assert "InaccessiblePaths" not in owner["Service"]
    assert owner["Service"]["User"] == turn["Service"]["User"]
    assert "lifekit-vault-model-pass.service" in owner["Unit"]["After"].split()


def test_installer_needs_claude_code(tmp_path):
    units, res = run_installer(tmp_path, CLAUDE_BIN="relative/claude")
    assert res.returncode == 1 and "Claude Code not found" in res.stderr
    assert not (units / "lifekit-vault-model-pass.service").exists()


MODEL_TIMER = "lifekit-vault-model-pass.timer"
FLUSH_TIMER = "lifekit-vault-log-flush.timer"


def fake_systemctl(tmp_path: Path, states: dict[str, str]) -> tuple[Path, Path]:
    """A systemctl that logs every call and answers `is-enabled` from `states`
    (a unit it does not know is not-found), exiting 0 only for enabled, as
    systemctl does."""
    log = tmp_path / "systemctl.log"
    table = tmp_path / "systemctl.states"
    table.write_text("".join(f"{u} {s}\n" for u, s in states.items()))
    stub = tmp_path / "systemctl"
    stub.write_text(
        "#!/bin/bash\n"
        f'echo "$*" >> "{log}"\n'
        'if [ "$1" = is-enabled ]; then\n'
        f'  state=$(awk -v u="$2" \'$1 == u {{print $2}}\' "{table}")\n'
        '  echo "${state:-not-found}"\n'
        '  [ "$state" = enabled ]\n'
        "fi\n"
    )
    stub.chmod(0o755)
    return stub, log


def enables(log: Path) -> list[str]:
    return [
        line.removeprefix("enable --now ")
        for line in log.read_text().splitlines()
        if line.startswith("enable")
    ]


def test_a_first_install_enables_both_timers(tmp_path):
    # Nothing installed yet: even a timer systemd would call disabled is new here.
    stub, log = fake_systemctl(tmp_path, {MODEL_TIMER: "disabled"})
    _, res = run_installer(tmp_path, SYSTEMCTL=str(stub))
    assert res.returncode == 0, res.stderr
    assert enables(log) == [f"{MODEL_TIMER} {FLUSH_TIMER}"]
    assert "stays off" not in res.stdout


@pytest.mark.parametrize("off_state", ["disabled", "masked"])
def test_a_rerun_keeps_a_timer_that_was_turned_off(tmp_path, off_state):
    units, res = run_installer(tmp_path)
    assert res.returncode == 0, res.stderr
    stub, log = fake_systemctl(
        tmp_path, {MODEL_TIMER: off_state, FLUSH_TIMER: "enabled"}
    )
    units, res = run_installer(tmp_path, SYSTEMCTL=str(stub))
    assert res.returncode == 0, res.stderr
    assert enables(log) == [FLUSH_TIMER]
    assert f"{MODEL_TIMER} stays off" in res.stdout
    # the units are still rewritten, so a merged unit change lands either way
    assert (units / MODEL_TIMER).read_text() == (HERE / MODEL_TIMER).read_text()
    assert (tmp_path / "root/var/lib/lifekit/installed/vault-writer").is_file()


def test_a_rerun_with_both_timers_on_enables_both(tmp_path):
    run_installer(tmp_path)
    stub, log = fake_systemctl(
        tmp_path, {MODEL_TIMER: "enabled", FLUSH_TIMER: "enabled"}
    )
    _, res = run_installer(tmp_path, SYSTEMCTL=str(stub))
    assert res.returncode == 0, res.stderr
    assert enables(log) == [f"{MODEL_TIMER} {FLUSH_TIMER}"]


def test_a_rerun_with_both_timers_off_enables_none(tmp_path):
    run_installer(tmp_path)
    stub, log = fake_systemctl(
        tmp_path, {MODEL_TIMER: "disabled", FLUSH_TIMER: "disabled"}
    )
    _, res = run_installer(tmp_path, SYSTEMCTL=str(stub))
    assert res.returncode == 0, res.stderr
    assert enables(log) == []
    assert "daemon-reload" in log.read_text().splitlines()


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
