#!/usr/bin/env python3
"""The weekly vault model pass on the host (issue 917).

Run by lifekit-vault-model-pass.timer as the admin account, 20 minutes after
the weekly vault audit (docs/runbook.md "Vault writer (host timers)"). It runs
the vault's model jobs M1-M4 and M6 on the findings that audit just wrote, as
one `claude -p` turn in the vault with the prompt in model-pass.md beside it.
It succeeds the `memory-vault-cleanup` cron, which could not write once the
gateway mounted the vault read-only (issue 801).

What the runner does itself, so a model turn never decides it:

  stale     `audits/findings.json` is not dated today (UTC): the audit did not
            run this week. One `skipped: ...` audit line through bin/log.sh,
            no model turn, exit 0.
  lock      `.model-pass` is held for the whole turn and removed afterwards,
            also on a failure: memory-sync, intake-to-vault and the vault log
            flush skip their ticks while it is under an hour old.
  author    every git commit and bin/log.sh call of the turn runs as
            memory-model (GIT_AUTHOR_* and GIT_COMMITTER_*), so
            `git log --author=memory-model` lists the pass.
  check     the turn must leave today's `audit | model pass:` line in the
            vault's log.md; a turn that errors, times out or leaves none is
            exit 1, which fails the unit (the unit gauge and the "host systemd
            unit is down or failed" rule report it).

The turn reaches Kit only through kit.py beside it (the relay `decide` and the
needs-you ledger, both over `docker exec` into the gateway). Its reply goes to
the journal.

Environment: MODEL_PASS_VAULT (default /srv/memory), MODEL_PASS_CLAUDE (the
Claude Code binary, default `claude`), MODEL_PASS_MODEL (default sonnet),
MODEL_PASS_CMD (an argv that replaces the whole model call, for tests),
MODEL_PASS_TIMEOUT (seconds, default 1500; the unit allows 1800).
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROMPT = HERE / "model-pass.md"
KIT = HERE / "kit.py"
LOCK = ".model-pass"
AUTHOR = {
    "GIT_AUTHOR_NAME": "memory-model",
    "GIT_AUTHOR_EMAIL": "memory-model@lifekit.invalid",
    "GIT_COMMITTER_NAME": "memory-model",
    "GIT_COMMITTER_EMAIL": "memory-model@lifekit.invalid",
}
TOOLS = "Bash,Read,Edit,Write,Glob,Grep"
SHELL = ("git", "sh bin/log.sh", "sh bin/lint.sh", "jq", "mkdir", "rm")
MAX_TURNS = "300"


def say(msg: str) -> None:
    print(f"vault-model-pass: {msg}", flush=True)


def today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def findings_date(vault: Path) -> str:
    """The date audits/findings.json carries, or a short reason it has none."""
    try:
        doc = json.loads((vault / "audits" / "findings.json").read_text())
    except FileNotFoundError:
        return "missing"
    except (OSError, ValueError):
        return "unreadable"
    date = doc.get("date") if isinstance(doc, dict) else None
    return date if isinstance(date, str) and date else "undated"


def log_line(vault: Path, env: dict, text: str) -> None:
    subprocess.run(
        ["sh", str(vault / "bin" / "log.sh"), "-k", "audit", text],
        cwd=vault,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=180,
    )


def kit_command() -> str:
    return f"python3 {shlex.quote(str(KIT))}"


def allowed_tools() -> list[str]:
    """The turn's permission rules: file tools, and Bash only for the commands
    the prompt runs, so kit.py is the one command that reaches docker."""
    shell = [f"Bash({cmd}:*)" for cmd in (*SHELL, kit_command())]
    return ["Read", "Edit", "Write", "Glob", "Grep", *shell]


def prompt(vault: Path) -> str:
    return (
        PROMPT.read_text()
        .replace("__KIT__", kit_command())
        .replace("__VAULT__", str(vault))
    )


def model_argv() -> list[str]:
    custom = shlex.split(os.environ.get("MODEL_PASS_CMD") or "")
    if custom:
        return custom
    return [
        os.environ.get("MODEL_PASS_CLAUDE") or "claude",
        "-p", "--model", os.environ.get("MODEL_PASS_MODEL") or "sonnet",
        "--output-format", "json",
        "--tools", TOOLS, "--allowedTools", *allowed_tools(),
        "--strict-mcp-config", "--setting-sources", "",
        "--no-session-persistence", "--max-turns", MAX_TURNS,
    ]  # fmt: skip


def run_turn(vault: Path, env: dict) -> tuple[bool, str]:
    """(ok, the turn's reply or why it failed)."""
    timeout = int(os.environ.get("MODEL_PASS_TIMEOUT") or 1500)
    try:
        res = subprocess.run(
            model_argv(),
            input=prompt(vault),
            cwd=vault,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return False, f"no result within {timeout}s"
    except OSError as exc:
        return False, f"cannot run the model: {exc}"
    out = res.stdout.strip()
    if res.returncode != 0:
        tail = (res.stderr.strip() or out).splitlines()[-1:] or [""]
        return False, f"model exit {res.returncode}: {tail[0][:300]}"
    try:
        doc = json.loads(out)
    except ValueError:
        return True, out
    if isinstance(doc, dict) and doc.get("type") == "result":
        if doc.get("is_error"):
            return False, f"model error: {str(doc.get('result'))[:300]}"
        cost = doc.get("total_cost_usd")
        reply = str(doc.get("result") or "")
        return True, reply + (f"\n(cost {cost} USD)" if cost is not None else "")
    return True, out


def logged_today(vault: Path) -> bool:
    """Today's `audit | model pass:` line is in the root log.md."""
    try:
        text = (vault / "log.md").read_text()
    except OSError:
        return False
    return f"## [{today()}] audit | model pass:" in text


def main() -> int:
    vault = Path(os.environ.get("MODEL_PASS_VAULT") or "/srv/memory")
    if not (vault / "bin" / "log.sh").is_file():
        say(f"no vault harness at {vault}/bin/log.sh; the clone is missing or behind")
        return 1
    env = {**os.environ, **AUTHOR, "VAULT": str(vault)}

    date = findings_date(vault)
    if date != today():
        text = f"skipped: audits/findings.json is stale ({date})"
        try:
            log_line(vault, env, text)
        except (OSError, subprocess.SubprocessError) as exc:
            say(f"{text}; the log line failed: {exc}")
            return 1
        say(text)
        return 0

    lock = vault / LOCK
    lock.touch()
    try:
        ok, reply = run_turn(vault, env)
    finally:
        lock.unlink(missing_ok=True)
    print(reply, flush=True)
    if not ok:
        say(f"FAIL: {reply}")
        return 1
    if not logged_today(vault):
        say("FAIL: the turn left no `audit | model pass:` line for today in log.md")
        return 1
    say("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
