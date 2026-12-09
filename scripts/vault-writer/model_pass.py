#!/usr/bin/env python3
"""The weekly vault model pass on the host (issue 917).

Run by lifekit-vault-model-pass.timer as the admin account, 20 minutes after
the weekly vault audit (docs/runbook.md "Vault writer (host timers)"). It runs
the vault's model jobs M1-M4 and M6 on the findings that audit just wrote, as
one `claude -p` turn in the vault with the prompt in model-pass.md beside it.
It succeeds the `memory-vault-cleanup` cron, which could not write once the
gateway mounted the vault read-only (issue 801).

    model_pass.py           the turn (lifekit-vault-model-pass.service, which
                            has no docker socket)
    model_pass.py relay     the owner calls the turn listed, to Kit
                            (lifekit-vault-owner-calls.service, started when
                            the turn's unit succeeds)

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
            vault's log.md and write audits/m6-calls.json; a turn that errors,
            times out or leaves either out is exit 1, which fails the unit (the
            unit gauge and the "host systemd unit is down or failed" rule
            report it) and sends no owner call.

The turn never reaches Kit: it lists its owner calls in audits/m6-calls.json,
one {"key", "envelope"} per call, and commits it. `relay` then sends each call
that audits/m6-decided.json does not hold as settled through kit.py beside it
(the relay `decide` over `docker exec` into the gateway), records each `filed`
one in Kit's needs-you ledger the same way, and commits audits/m6-decided.json:
one {"key", "verdict", "id"} per call of this run that a decide settled (plus
the envelope's "answer" for a recorded one), the earlier object for a key the
file held settled, and one {"key", "verdict":
"refused", "message"} per call refused, whose envelope the next week's turn
fixes from the message before it is sent once more. A call unreachable or not
well formed is left out, so the next week's run sends it again. A self call's
edit waits for its `recorded` here: the turn makes the stored answer's edit on
the next run. The
turn's reply goes to the journal.

Environment: MODEL_PASS_VAULT (default /srv/memory), MODEL_PASS_CLAUDE (the
Claude Code binary, default `claude`), MODEL_PASS_MODEL (default sonnet),
MODEL_PASS_CMD (an argv that replaces the whole model call, for tests),
MODEL_PASS_TIMEOUT (seconds, default 1500; the unit allows 1800),
MODEL_PASS_TODAY (a YYYY-MM-DD that replaces today's UTC date, for tests).
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROMPT = HERE / "model-pass.md"
KIT = HERE / "kit.py"
LOCK = ".model-pass"
CALLS = "audits/m6-calls.json"
DECIDED = "audits/m6-decided.json"
SETTLED = ("filed", "recorded", "refused-ruled", "refused-repeat")
AUTHOR = {
    "GIT_AUTHOR_NAME": "memory-model",
    "GIT_AUTHOR_EMAIL": "memory-model@lifekit.invalid",
    "GIT_COMMITTER_NAME": "memory-model",
    "GIT_COMMITTER_EMAIL": "memory-model@lifekit.invalid",
}
TOOLS = "Bash,Read,Edit,Write,Glob,Grep"
MAX_TURNS = "300"


def say(msg: str) -> None:
    print(f"vault-model-pass: {msg}", flush=True)


def today() -> str:
    pinned = os.environ.get("MODEL_PASS_TODAY")
    return pinned or datetime.now(timezone.utc).strftime("%Y-%m-%d")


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


def prompt(vault: Path) -> str:
    return PROMPT.read_text().replace("__VAULT__", str(vault))


def model_argv() -> list[str]:
    custom = shlex.split(os.environ.get("MODEL_PASS_CMD") or "")
    if custom:
        return custom
    return [
        os.environ.get("MODEL_PASS_CLAUDE") or "claude",
        "-p", "--model", os.environ.get("MODEL_PASS_MODEL") or "sonnet",
        "--output-format", "json",
        "--tools", TOOLS, "--allowedTools", TOOLS,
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


def wrote_calls(vault: Path, since: float) -> bool:
    try:
        return (vault / CALLS).stat().st_mtime >= since
    except OSError:
        return False


def read_json_list(path: Path) -> list:
    try:
        doc = json.loads(path.read_text())
    except FileNotFoundError:
        return []
    return doc if isinstance(doc, list) else []


def kit(argv: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            [sys.executable, str(KIT), *argv],
            capture_output=True,
            text=True,
            timeout=300,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            argv, 124, "", "kit.py: no answer within 300s"
        )


def verdict_line(stdout: str) -> dict:
    for raw in reversed(stdout.splitlines()):
        try:
            doc = json.loads(raw)
        except ValueError:
            continue
        if isinstance(doc, dict) and doc.get("schema") == "kit-relay-decide.v1":
            return doc
    return {}


def well_formed(call: object) -> str:
    """Why a listed call cannot be sent, or "" when it can."""
    if not isinstance(call, dict) or not isinstance(call.get("key"), str):
        return "not a {key, envelope} object"
    env = call.get("envelope")
    if not isinstance(env, dict) or env.get("kind") not in ("call", "self"):
        return "its envelope is not a call or self envelope"
    if env.get("subject") != f"memory-vault: {call['key']}":
        return "its envelope subject is not `memory-vault: <key>`"
    return ""


def decide(env: dict) -> tuple[dict, str]:
    """(the relay's verdict line, why it settled nothing or "")."""
    with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
        json.dump(env, f)
        f.flush()
        res = kit(["decide", f.name])
    line = verdict_line(res.stdout)
    verdict = line.get("verdict")
    if verdict in SETTLED and isinstance(line.get("id"), str):
        return line, ""
    why = line.get("message") or res.stderr.strip() or f"exit {res.returncode}"
    return line, f"{verdict or 'error'}: {str(why)[:300]}"


def needs_you(env: dict, line: dict) -> str:
    """Record a filed call in Kit's needs-you ledger; why it failed, or ""."""
    options = env.get("options") if isinstance(env.get("options"), dict) else {}
    rows = line.get("rows") or env.get("rows") or ""
    res = kit([
        "needs-you", "open", "--id", line["id"], "--ask", str(env.get("title") or ""),
        "--option", str(options.get("a") or ""), "--option", str(options.get("b") or ""),
        "--origin", "main", "--context", f"call {line['id']}, rows {rows}",
    ])  # fmt: skip
    try:
        ok = json.loads(res.stdout.strip().splitlines()[-1]).get("ok") is True
    except (ValueError, IndexError, AttributeError):
        ok = False
    return (
        "" if res.returncode == 0 and ok else (res.stderr.strip() or res.stdout.strip())
    )


def commit_decided(vault: Path, env: dict, decided: list[dict]) -> None:
    path = vault / DECIDED
    text = json.dumps(sorted(decided, key=lambda d: d["key"]), indent=2) + "\n"
    if path.is_file() and path.read_text() == text:
        return
    path.write_text(text)
    for argv in (
        ["git", "add", "--", DECIDED],
        ["git", "commit", "--no-verify", "-m", "model: M6 owner calls", "--", DECIDED],
    ):
        subprocess.run(
            argv, cwd=vault, env=env, check=True, capture_output=True, timeout=120
        )


def relay(vault: Path, env: dict) -> int:
    """Send the turn's owner calls to Kit and commit what they settled."""
    try:
        calls = read_json_list(vault / CALLS)
        earlier = {
            d["key"]: d
            for d in read_json_list(vault / DECIDED)
            if isinstance(d, dict) and isinstance(d.get("key"), str)
        }
    except (OSError, ValueError) as exc:
        say(f"FAIL: cannot read the owner calls: {exc}")
        return 1
    decided, seen, failed = [], set(), False
    for call in calls:
        why = well_formed(call)
        key = call.get("key") if isinstance(call, dict) else None
        if not why and key in seen:
            why = "its key is listed twice"
        if why:
            say(f"left out {key!r}: {why}")
            continue
        seen.add(key)
        if earlier.get(key, {}).get("verdict") in SETTLED:
            decided.append(earlier[key])
            continue
        line, why = decide(call["envelope"])
        if why:
            say(f"left out {key!r}: decide {why}")
            if line.get("verdict") == "refused":
                message = str(line.get("message") or "")[:300]
                decided.append({"key": key, "verdict": "refused", "message": message})
            continue
        if line["verdict"] == "filed" and not line.get("replay"):
            why = needs_you(call["envelope"], line)
            if why:
                say(
                    f"FAIL: {key!r} filed as {line['id']} but not recorded for Kit: {why[:300]}"
                )
                failed = True
                continue
        say(f"{key!r}: {line['verdict']} {line['id']}")
        record = {"key": key, "verdict": line["verdict"], "id": line["id"]}
        answer = call["envelope"].get("answer")
        if line["verdict"] == "recorded" and isinstance(answer, str):
            record["answer"] = answer
        decided.append(record)
    try:
        commit_decided(vault, env, decided)
    except (OSError, subprocess.SubprocessError) as exc:
        say(f"FAIL: cannot commit {DECIDED}: {exc}")
        return 1
    return 1 if failed else 0


def locked(vault: Path, fn, *args):
    lock = vault / LOCK
    lock.touch()
    try:
        return fn(*args)
    finally:
        lock.unlink(missing_ok=True)


def main(argv: list[str]) -> int:
    vault = Path(os.environ.get("MODEL_PASS_VAULT") or "/srv/memory")
    if not (vault / "bin" / "log.sh").is_file():
        say(f"no vault harness at {vault}/bin/log.sh; the clone is missing or behind")
        return 1
    env = {**os.environ, **AUTHOR, "VAULT": str(vault)}
    if argv[1:] not in ([], ["relay"]):
        say("usage: model_pass.py [relay]")
        return 64

    date = findings_date(vault)
    if argv[1:] == ["relay"]:
        if date != today():
            say(f"no owner calls: audits/findings.json is stale ({date})")
            return 0
        return locked(vault, relay, vault, env)
    if date != today():
        text = f"skipped: audits/findings.json is stale ({date})"
        try:
            log_line(vault, env, text)
        except (OSError, subprocess.SubprocessError) as exc:
            say(f"{text}; the log line failed: {exc}")
            return 1
        say(text)
        return 0

    start = time.time() - 1
    ok, reply = locked(vault, run_turn, vault, env)
    print(reply, flush=True)
    if not ok:
        say(f"FAIL: {reply}")
        return 1
    if not logged_today(vault):
        say("FAIL: the turn left no `audit | model pass:` line for today in log.md")
        return 1
    if not wrote_calls(vault, start):
        say(f"FAIL: the turn wrote no {CALLS}")
        return 1
    say("done")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
