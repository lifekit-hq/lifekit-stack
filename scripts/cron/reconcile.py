#!/usr/bin/env python3
"""Reconcile the OpenClaw cron rows with scripts/cron/manifest.yaml (issue 842).

    reconcile.py --check   compare every declared row, and the store-wide rules,
                           with the live cron store; writes nothing
    reconcile.py apply     converge the declared rows, then check again
    reconcile.py --list    print "<row>\t<declarer>\t<agent>" per declared row,
                           with no gateway

--check prints one line per declared row and per rule finding (name, state,
detail) and a summary line. Exit codes: 0 every row agrees; 1 drift (a row is
missing or differs, or a rule fails); 2 bad usage or a bad manifest; 3 the
check could not run (no gateway, an unreadable cron list, no owner chat id).
deploy.sh runs --check (through scripts/check-cron-declarations.sh) and fails
on any non-zero exit. apply is an operator step (docs/runbook.md, "Cron
declarations check"), never run by the deploy.

The live rows are read with `openclaw cron list --all --json` inside the gateway
container that scripts/lib/openclaw-gateway.sh picks; apply changes them only
through `openclaw cron add|edit|enable|disable|rm`. The owner chat id
(LIFEKIT_TELEGRAM_CHAT in ENV_FILE) and session keys are never printed.

Environment: ENV_FILE (default /srv/lifekit-secrets/stack.env),
OPENCLAW_CONFIG_DIR (the gateway state dir on the host, default
/srv/openclaw/config), DOCKER (the docker binary), CRON_MANIFEST (another
manifest, for tests), CRON_MODEL_PATCH (as in scripts/lib/cron-model.sh).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
MANIFEST = Path(os.environ.get("CRON_MANIFEST") or REPO / "scripts/cron/manifest.yaml")
DECLARER = "scripts/cron/manifest.yaml"
CONTAINER_STATE = "/home/node/.openclaw"
PLACEHOLDER = re.compile(r"\{\{(file:[^}]+|job_id:[^}]+|cron_model)\}\}")

JOB_KEYS = {
    "name",
    "create",
    "agent",
    "enabled",
    "display_name",
    "description",
    "schedule",
    "session",
    "command",
    "turn",
    "delivery",
    "failure_alert",
    "trigger",
}
TURN_KEYS = {
    "message",
    "model",
    "tools",
    "light_context",
    "timeout_seconds",
    "message_block",
    "message_patch",
    "tools_include",
}
COMMAND_KEYS = {
    "argv",
    "timeout_seconds",
    "no_output_timeout_seconds",
    "output_max_bytes",
}


class Unavailable(Exception):
    """The check cannot run: exit 3."""


class BadManifest(Exception):
    """The manifest is wrong: exit 2."""


def safe(text: object) -> str:
    """A value fit to print: long digit runs (chat ids) are masked."""
    return re.sub(r"\d{7,}", "<n>", str(text))


# --- the manifest -----------------------------------------------------------


def load_manifest(path: Path = MANIFEST) -> dict:
    try:
        data = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as e:
        raise BadManifest(f"cannot read {path}: {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise BadManifest(f"{path}: want a mapping with a jobs list")
    seen = set()
    for job in data["jobs"]:
        name = job.get("name") if isinstance(job, dict) else None
        if not name:
            raise BadManifest(f"{path}: a job has no name")
        if name in seen:
            raise BadManifest(f"{path}: {name} is declared twice")
        seen.add(name)
        unknown = set(job) - JOB_KEYS
        unknown |= {f"turn.{k}" for k in set(job.get("turn") or {}) - TURN_KEYS}
        unknown |= {
            f"command.{k}" for k in set(job.get("command") or {}) - COMMAND_KEYS
        }
        if unknown:
            raise BadManifest(f"{path}: {name}: unknown keys {sorted(unknown)}")
        if "turn" in job and "command" in job:
            raise BadManifest(
                f"{path}: {name}: a row has a turn or a command, not both"
            )
        if job.get("create", True) and not job.get("agent"):
            raise BadManifest(f"{path}: {name}: a row the repo creates names its agent")
        trig, tools = job.get("trigger"), (job.get("turn") or {}).get("tools")
        if isinstance(trig, dict) and tools is not None:
            gaps = trigger_tool_gaps(repo_text(trig["source"]), tools)
            if gaps:
                raise BadManifest(
                    f"{path}: {name}: trigger {trig['source']} calls"
                    f" {', '.join(gaps)}, which turn.tools {tools} does not grant"
                )
    data.setdefault("rules", {})
    return data


# --- the tools a trigger script calls -----------------------------------------
#
# OpenClaw 2026.12.14 gives a trigger script only the tools its row's toolsAllow
# grants (docs/runbook.md, "What gating the mail reader takes"), but its save
# check lets any built-in tool through, so a gate calling exec on a row without
# exec saves and then fails on every tick. A tool call is what that save check
# reads as one, a bare name(...) the script does not declare and JavaScript
# does not define, and MCP.<server>.<tool>(...); unlike the save check, a call
# in a branch counts too, since it fails on every tick that takes the branch.

JS_SKIP = re.compile(
    r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`",
    re.S,
)
JS_NAME = r"[A-Za-z_$][\w$]*"
JS_WORDS = set(
    "async await case catch class const delete do else for function if import in"
    " instanceof let new of return super switch throw typeof var void while with"
    " yield".split()
)
# CODE_MODE_RESERVED_GLOBAL_NAMES in OpenClaw 2026.12.14, then the Node globals
# a script may call bare that are not tools.
JS_GLOBALS = set(
    "ALL_TOOLS API MCP agents catalog clearTimeout globalThis json load log"
    " namespaces nodes phase results setTimeout skills store text tools"
    " yield_control AggregateError Array ArrayBuffer Atomics BigInt BigInt64Array"
    " BigUint64Array Boolean DataView Date Error EvalError FinalizationRegistry"
    " Float32Array Float64Array Function Infinity Int16Array Int32Array Int8Array"
    " Intl JSON Map Math NaN Number Object Promise Proxy RangeError ReferenceError"
    " Reflect RegExp Set SharedArrayBuffer String Symbol SyntaxError TextDecoder"
    " TextEncoder TypeError URIError Uint16Array Uint32Array Uint8Array"
    " Uint8ClampedArray WeakMap WeakRef WeakSet WebAssembly console decodeURI"
    " decodeURIComponent encodeURI encodeURIComponent escape eval isFinite isNaN"
    " parseFloat parseInt undefined unescape"
    " atob btoa clearImmediate clearInterval fetch queueMicrotask setImmediate"
    " setInterval structuredClone".split()
)


def trigger_calls(source: str) -> tuple[set[str], set[tuple[str, str | None]], bool]:
    """(bare tool names, (MCP server, tool or None) pairs, whether MCP is used
    other than as MCP.<server>) in a trigger script."""
    code = JS_SKIP.sub(lambda m: " " if m.group().startswith("/") else '""', source)
    declared = set(
        re.findall(rf"\b(?:const|let|var|function\*?|class)\s+({JS_NAME})", code)
    )
    for group in re.findall(
        r"\b(?:const|let|var)\s*([{\[][^=;]*)=|\bfunction\b[^(]*\(([^)]*)\)"
        rf"|\(([^()]*)\)\s*=>|\bcatch\s*\(([^)]*)\)|({JS_NAME})\s*=>",
        code,
    ):
        declared.update(re.findall(JS_NAME, "".join(group)))
    known, bare = JS_WORDS | JS_GLOBALS | declared, set()
    for m in re.finditer(rf"({JS_NAME})\s*\(", code):
        if m.group(1) not in known and not code[: m.start()].rstrip().endswith("."):
            bare.add(m.group(1))
    mcp, unread = set(), False
    for m in re.finditer(rf"(?<![\w$.])MCP\b(\s*\??\.\s*({JS_NAME}))?", code):
        if not m.group(2):
            unread = True
            continue
        tool = re.match(rf"\s*\??\.\s*({JS_NAME})\s*\(", code[m.end() :])
        mcp.add((m.group(2), tool.group(1) if tool else None))
    return bare, mcp, unread


def trigger_tool_gaps(source: str, allow: list[str] | None) -> list[str]:
    """The calls in a trigger script that `allow` (a row's toolsAllow) does not
    grant. Entries are read as OpenClaw reads them: any letter case, `*` globs,
    and `<server>__<tool>` naming an MCP tool, whose server and tool match the
    script's MCP.<server>.<tool> with dashes and underscores ignored. No list
    or a `*` grants every bare tool, and so does a `group:` entry, which this
    check does not expand; only a `<server>__` entry grants an MCP call, as at
    run time."""

    def glob(pat: str) -> re.Pattern:
        return re.compile(".*".join(map(re.escape, pat.split("*"))), re.I)

    def squash(s: str) -> str:
        return re.sub(r"[-_]", "", s).lower()

    bare, mcp, unread = trigger_calls(source)
    entries = [str(e) for e in allow or []]
    gaps = []
    if allow is not None and not any(
        e == "*" or e.startswith("group:") for e in entries
    ):
        pats = [glob(re.sub(r"[^A-Za-z0-9_$*:]", "_", e)) for e in entries]
        pats += [glob(e) for e in entries]
        gaps += sorted(n for n in bare if not any(p.fullmatch(n) for p in pats))
    servers = [e.split("__", 1) for e in entries if "__" in e]
    for server, tool in sorted(mcp, key=str):
        if not any(
            squash(s) == squash(server)
            and (tool is None or glob(squash(t)).fullmatch(squash(tool)))
            for s, t in servers
        ):
            gaps.append(f"MCP.{server}" + (f".{tool}" if tool else ""))
    if unread:
        gaps.append("MCP other than as MCP.<server>")
    return gaps


def cron_model() -> str:
    """agents.defaults.model.primary, as scripts/lib/cron-model.sh reads it."""
    patch = (
        os.environ.get("CRON_MODEL_PATCH")
        or REPO / "compose/openclaw-gateway/platform.patch.json"
    )
    d = json.loads(Path(patch).read_text())["agents"]["defaults"]
    model, allow = d["model"]["primary"], d["modelPolicy"]["allow"]
    if model not in allow:
        raise BadManifest(f"cron model {model} is not in modelPolicy.allow {allow}")
    return model


def repo_text(rel: str) -> str:
    try:
        return (REPO / rel).read_text().rstrip("\n")
    except OSError as e:
        raise BadManifest(f"cannot read {rel}: {e}") from e


class Missing(Exception):
    """A {{job_id:<name>}} names a row that is not live."""


def text(value, ctx: dict) -> str:
    """A manifest text: a string or {file: <repo path>}, placeholders expanded."""
    if isinstance(value, dict):
        value = repo_text(value["file"])

    def sub(m: re.Match) -> str:
        kind, _, arg = m.group(1).partition(":")
        if kind == "file":
            return repo_text(arg)
        if kind == "cron_model":
            return ctx["model"]
        job = ctx["live"].get(arg)
        if job is None:
            raise Missing(arg)
        return job["id"]

    return PLACEHOLDER.sub(sub, str(value))


def every_ms(spec: str) -> int:
    m = re.fullmatch(r"(\d+)([smh])", str(spec))
    if not m:
        raise BadManifest(f"schedule.every {spec!r}: want <n>s, <n>m or <n>h")
    return int(m.group(1)) * {"s": 1000, "m": 60_000, "h": 3_600_000}[m.group(2)]


# --- the live store ---------------------------------------------------------


def docker() -> str:
    return os.environ.get("DOCKER", "docker")


def gateway_id() -> str:
    lib = REPO / "scripts/lib/openclaw-gateway.sh"
    r = subprocess.run(
        ["bash", "-c", 'source "$1" && openclaw_gateway_id', "_", str(lib)],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        raise Unavailable(
            r.stderr.strip() or "cannot pick the openclaw-gateway container"
        )
    if not r.stdout.strip():
        raise Unavailable("no openclaw-gateway container is running")
    return r.stdout.strip()


def openclaw(gw: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [docker(), "exec", gw, "openclaw", *args],
        capture_output=True,
        text=True,
        timeout=180,
    )


def pick_json(out: str) -> dict:
    """The first JSON object with a jobs key: the CLI may print log lines too."""
    dec = json.JSONDecoder()
    for i, ch in enumerate(out):
        if ch != "{":
            continue
        try:
            obj, _ = dec.raw_decode(out, i)
        except ValueError:
            continue
        if isinstance(obj, dict) and "jobs" in obj:
            return obj
    raise Unavailable("the cron list printed no JSON with a jobs key")


def live_rows(gw: str) -> list[dict]:
    try:
        r = openclaw(gw, "cron", "list", "--all", "--json")
    except subprocess.TimeoutExpired as e:
        raise Unavailable("the cron list timed out") from e
    if r.returncode != 0:
        raise Unavailable(
            f"could not read the cron list from {gw}: {safe(r.stderr.strip()[-300:])}"
        )
    return pick_json(r.stdout)["jobs"]


def owner_chat() -> str:
    env = Path(os.environ.get("ENV_FILE") or "/srv/lifekit-secrets/stack.env")
    try:
        body = env.read_text()
    except OSError as e:
        raise Unavailable(f"no owner chat id: cannot read {env}") from e
    m = re.search(r"^\s*LIFEKIT_TELEGRAM_CHAT=[\"']?([0-9-]+)[\"']?\s*$", body, re.M)
    if not m:
        raise Unavailable(
            f"no owner chat id: LIFEKIT_TELEGRAM_CHAT is not set in {env}"
        )
    return m.group(1)


# --- comparing one row ------------------------------------------------------


def patch_pair(msg: str, edit: dict, ctx: dict) -> tuple[str, str]:
    """(old, new) for one edit of a fix. `line: <prefix>` takes the whole line
    that starts with it, so a line holding the owner's values is never quoted
    in git; no such line, or two, leaves the prefix, which the count refuses."""
    new = text(edit["new"], ctx)
    if "line" not in edit:
        return text(edit["old"], ctx), new
    prefix = text(edit["line"], ctx)
    found = [ln for ln in msg.splitlines(keepends=True) if ln.startswith(prefix)]
    return (found[0], new) if len(found) == 1 else ("\0" + prefix, new)


def patch_message(msg: str, spec: dict, ctx: dict) -> tuple[str | None, str]:
    """(the message carrying the declared texts, "") or (None, why it cannot)."""

    def fits(m: str) -> bool:
        return all(text(t, ctx) in m for t in spec.get("require", [])) and not any(
            text(t, ctx) in m for t in spec.get("forbid", [])
        )

    if fits(msg):
        return msg, ""
    for fix in spec.get("fixes", []):
        if any(text(u, ctx) in msg for u in fix.get("unless", [])):
            continue
        pairs = [patch_pair(msg, r, ctx) for r in fix["replace"]]
        if all(msg.count(old) == 1 for old, _ in pairs):
            for old, new in pairs:
                msg = msg.replace(old, new, 1)
            if fits(msg):
                return msg, ""
    return (
        None,
        "the prompt has none of the anchors a fix needs: place the declared text by hand",
    )


def block_message(msg: str, spec: dict, ctx: dict) -> tuple[str | None, str]:
    start, end = spec["start"], spec["end"]
    block = text(spec["text"], ctx)
    has_start, has_end = start in msg, end in msg
    if has_start != has_end:
        return None, f"only one of the {start} / {end} markers is in the prompt"
    if not has_start:
        return msg.rstrip("\n") + "\n\n" + block, ""
    a = msg.index(start)
    b = msg.index(end, a) + len(end)
    return msg[:a] + block + msg[b:], ""


def compare(
    job: dict, live: dict, ctx: dict
) -> tuple[list[tuple[str, str]], list[str]]:
    """(drift as (group, detail), refusals): the groups name what apply sets."""
    drift: list[tuple[str, str]] = []
    refusals: list[str] = []
    payload = live.get("payload") or {}

    def bad(group: str, detail: str) -> None:
        drift.append((group, detail))

    if "agent" in job and (live.get("agentId") or live.get("agent")) != job["agent"]:
        bad(
            "agent",
            f"agent {live.get('agentId') or live.get('agent')!r}, want {job['agent']!r}",
        )
    if "enabled" in job and (live.get("enabled") is not False) != job["enabled"]:
        bad(
            "enabled",
            "disabled, want enabled" if job["enabled"] else "enabled, want disabled",
        )
    if "display_name" in job and live.get("displayName") != job["display_name"]:
        bad("display_name", "display name differs")
    if "description" in job and live.get("description") != job["description"]:
        bad("description", "description differs")

    sched = job.get("schedule")
    if sched:
        ls = live.get("schedule") or {}
        if "every" in sched:
            if ls.get("kind") != "every" or ls.get("everyMs") != every_ms(
                sched["every"]
            ):
                bad(
                    "schedule",
                    f"schedule {ls.get('kind')} {ls.get('everyMs') or ls.get('expr')!r}, want every {sched['every']}",
                )
        else:
            if (ls.get("expr") or ls.get("cron")) != sched["cron"] or ls.get(
                "tz"
            ) != sched.get("tz"):
                bad(
                    "schedule",
                    f"schedule {ls.get('expr')!r} @ {ls.get('tz')}, want {sched['cron']!r} @ {sched.get('tz')}",
                )
            elif sched.get("exact") and ls.get("staggerMs") != 0:
                bad("schedule", "schedule is staggered, want exact")

    session = job.get("session")
    if session:
        target, key = live.get("sessionTarget"), live.get("sessionKey")
        if session == "isolated":
            if target != "isolated" or key:
                bad(
                    "session",
                    f"session {safe(target)!r}{' with a session key' if key else ''}, want isolated",
                )
        elif target != session or key not in (
            None,
            "",
            session.removeprefix("session:"),
        ):
            bad("session", f"session {safe(target)!r}, want {session!r}")

    cmd = job.get("command")
    if cmd:
        if payload.get("kind") != "command":
            bad("kind", f"payload {payload.get('kind')!r}, want command")
        else:
            for key, live_key in (
                ("argv", "argv"),
                ("timeout_seconds", "timeoutSeconds"),
                ("no_output_timeout_seconds", "noOutputTimeoutSeconds"),
                ("output_max_bytes", "outputMaxBytes"),
            ):
                if key in cmd and payload.get(live_key) != cmd[key]:
                    bad("command", f"command {live_key} differs")

    turn = job.get("turn")
    if turn:
        if payload.get("kind") != "agentTurn":
            bad("kind", f"payload {payload.get('kind')!r}, want agentTurn")
        else:
            msg = payload.get("message") or ""
            if "message" in turn:
                try:
                    want = text(turn["message"], ctx)
                except Missing as e:
                    refusals.append(f"its message names row {e} , which is not live")
                else:
                    if msg != want:
                        bad("message", "message differs from the declared one")
            # Each fixer works on the text the one before it left, so a row
            # declaring both gets one message carrying the block and the patch.
            cur = msg
            for key in ("message_block", "message_patch"):
                if key in turn:
                    fixer = block_message if key == "message_block" else patch_message
                    new, why = fixer(cur, turn[key], ctx)
                    if new is None:
                        bad("refuse", f"message: {why}")
                        refusals.append(why)
                    elif new != cur:
                        cur = new
                        ctx.setdefault("new_message", {})[job["name"]] = new
                        bad(
                            "message",
                            f"message lacks the declared {'block' if key == 'message_block' else 'text'}",
                        )
            if "model" in turn and payload.get("model") != text(turn["model"], ctx):
                bad(
                    "model",
                    f"model {payload.get('model')!r}, want {text(turn['model'], ctx)!r}",
                )
            allow = payload.get("toolsAllow")
            if "tools" in turn and (
                not isinstance(allow, list) or sorted(allow) != sorted(turn["tools"])
            ):
                bad("tools", f"tools {allow!r}, want {turn['tools']!r}")
            if "tools_include" in turn and isinstance(allow, list):
                missing = [t for t in turn["tools_include"] if t not in allow]
                if missing:
                    bad("tools", f"tools lack {missing!r}")
            if (
                "light_context" in turn
                and bool(payload.get("lightContext")) != turn["light_context"]
            ):
                bad(
                    "light_context",
                    f"light context {bool(payload.get('lightContext'))}, want {turn['light_context']}",
                )
            if (
                "timeout_seconds" in turn
                and payload.get("timeoutSeconds") != turn["timeout_seconds"]
            ):
                bad(
                    "timeout",
                    f"timeout {payload.get('timeoutSeconds')!r}, want {turn['timeout_seconds']}",
                )

    delivery = job.get("delivery")
    if delivery is not None:
        d = live.get("delivery") or {}
        if delivery == "none":
            set_keys = [k for k in ("to", "accountId", "target") if d.get(k)]
            if d.get("mode", "none") != "none" or set_keys:
                extra = f" ({', '.join(set_keys)} set)" if set_keys else ""
                bad(
                    "delivery",
                    f"delivery {d.get('mode')!r} via {d.get('channel')!r}{extra}, want none",
                )
        else:
            why = []
            if d.get("mode") != "announce":
                why.append(f"mode {d.get('mode')!r}")
            if d.get("channel") != delivery["channel"]:
                why.append(f"channel {d.get('channel')!r}")
            if d.get("accountId") != delivery["account"]:
                why.append(f"account {d.get('accountId')!r}")
            if d.get("to") != ctx["owner"]:
                why.append("to is not the owner chat")
            if d.get("bestEffort") is True:
                why.append("best-effort")
            if why:
                bad(
                    "delivery",
                    "delivery "
                    + ", ".join(why)
                    + f", want announce via {delivery['channel']}:{delivery['account']}",
                )

    alert = job.get("failure_alert")
    if alert is not None:
        fa = live.get("failureAlert")
        fa = fa if isinstance(fa, dict) else {}
        why = []
        if fa.get("after") != alert["after"]:
            why.append(f"after {fa.get('after')!r}")
        if (
            fa.get("mode", "announce") != "announce"
            or fa.get("channel") != alert["channel"]
        ):
            why.append(f"{fa.get('mode')!r} via {fa.get('channel')!r}")
        if fa.get("accountId") != alert["account"]:
            why.append(f"account {fa.get('accountId')!r}")
        if fa.get("to") != ctx["owner"]:
            why.append("to is not the owner chat")
        if why:
            bad(
                "failure_alert",
                "failure alert "
                + ", ".join(why)
                + f", want after {alert['after']} via {alert['channel']}",
            )

    trig = job.get("trigger")
    if trig is not None:
        live_script = ((live.get("trigger") or {}).get("script") or "").strip()
        if trig == "none":
            if live_script:
                bad("trigger", "a trigger script is set, want none")
        else:
            if live_script != repo_text(trig["source"]).strip():
                bad("trigger", f"trigger script is not {trig['source']}")
            # A row that declares its tools was held to them when the manifest
            # loaded; any other row keeps the live list, with tools_include.
            want = job.get("turn") or {}
            if "tools" not in want:
                allow = payload.get("toolsAllow")
                if isinstance(allow, list):
                    include = want.get("tools_include") or []
                    allow = allow + [t for t in include if t not in allow]
                else:
                    allow = None
                gaps = trigger_tool_gaps(repo_text(trig["source"]), allow)
                if gaps:
                    why = (
                        f"trigger {trig['source']} calls {', '.join(gaps)}, which"
                        f" toolsAllow {allow} does not grant: grant it"
                        " (turn.tools_include) or change the gate"
                    )
                    bad("refuse", why)
                    refusals.append(why)
    return drift, refusals


def rule_findings(
    rows: list[dict], rules: dict, declared: dict, ctx: dict
) -> list[tuple[str, str, str, dict]]:
    """(row name, state, detail, row) for each live row a store-wide rule flags."""
    out = []
    channels = rules.get("delivery_channels")
    retired = rules.get("retired_names") or []
    agents = rules.get("cron_model_agents") or []
    for row in rows:
        name = row.get("name") or row.get("id")
        enabled = row.get("enabled") is not False
        if channels:
            d = row.get("delivery") or {}
            fa = row.get("failureAlert")
            used = []
            if d.get("mode") == "announce":
                used.append(("delivery", d.get("channel") or "last"))
            if isinstance(fa, dict) and fa.get("mode", "announce") == "announce":
                fallback = d.get("channel") if d.get("mode") == "announce" else None
                used.append(("failure alert", fa.get("channel") or fallback or "last"))
            for what, ch in used:
                if ch not in channels:
                    detail = f"{what} channel {ch!r} is not supported (want one of {', '.join(channels)})"
                    out.append(
                        (
                            name,
                            "drift" if enabled else "note",
                            detail + ("" if enabled else "; the row is disabled"),
                            row,
                        )
                    )
        payload = row.get("payload") or {}
        run = "\n".join(
            str(x) for x in [payload.get("message") or "", *(payload.get("argv") or [])]
        )
        # A whole name: "nudge.sh" is not part of "gym-nudge.sh".
        named = [
            n for n in retired if re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", run)
        ]
        if named:
            detail = f"names retired {', '.join(named)} (rule retired_names)"
            out.append((name, "drift", detail, row))
        agent = (
            row.get("agentId") or row.get("agent") or (agents[0] if agents else None)
        )
        own_model = "model" in ((declared.get(name) or {}).get("turn") or {})
        if agent in agents and payload.get("kind") == "agentTurn" and not own_model:
            if payload.get("model") != ctx["model"]:
                out.append(
                    (
                        name,
                        "drift",
                        f"model {payload.get('model')!r}, want {ctx['model']!r} (rule cron_model_agents)",
                        row,
                    )
                )
    return out


# --- applying ---------------------------------------------------------------


def edit_flags(job: dict, groups: set[str], ctx: dict) -> list[str]:
    """The `cron edit` flags that set the drifted groups."""
    f: list[str] = []
    if "agent" in groups:
        f += ["--agent", job["agent"]]
    if "display_name" in groups:
        f += ["--display-name", job["display_name"]]
    if "description" in groups:
        f += ["--description", job["description"]]
    if "schedule" in groups:
        s = job["schedule"]
        if "every" in s:
            f += ["--every", s["every"]]
        else:
            f += ["--cron", s["cron"], "--tz", s["tz"]] + (
                ["--exact"] if s.get("exact") else []
            )
    if "session" in groups:
        f += ["--session", job["session"], "--clear-session-key"]
    cmd = job.get("command") or {}
    if "command" in groups:
        f += ["--command-argv", json.dumps(cmd["argv"])]
        for key, flag in (
            ("timeout_seconds", "--timeout-seconds"),
            ("no_output_timeout_seconds", "--no-output-timeout-seconds"),
            ("output_max_bytes", "--output-max-bytes"),
        ):
            if key in cmd:
                f += [flag, str(cmd[key])]
    turn = job.get("turn") or {}
    if "message" in groups:
        new = ctx.get("new_message", {}).get(job["name"])
        f += ["--message", new if new is not None else text(turn["message"], ctx)]
    if "model" in groups:
        f += ["--model", text(turn["model"], ctx)]
    if "tools" in groups:
        if "tools" in turn:
            f += ["--tools", ",".join(turn["tools"])]
        else:
            allow = (ctx["live"][job["name"]].get("payload") or {}).get(
                "toolsAllow"
            ) or []
            f += [
                "--tools",
                ",".join(allow + [t for t in turn["tools_include"] if t not in allow]),
            ]
    if "light_context" in groups:
        f += ["--light-context" if turn["light_context"] else "--no-light-context"]
    if "timeout" in groups:
        f += ["--timeout-seconds", str(turn["timeout_seconds"])]
    if "delivery" in groups:
        d = job["delivery"]
        if d == "none":
            f += ["--no-deliver", "--clear-channel", "--clear-to", "--clear-account"]
        else:
            f += [
                "--announce",
                "--no-best-effort-deliver",
                "--channel",
                d["channel"],
                "--account",
                d["account"],
                "--to",
                ctx["owner"],
            ]
    if "failure_alert" in groups:
        a = job["failure_alert"]
        f += [
            "--failure-alert",
            "--failure-alert-after",
            str(a["after"]),
            "--failure-alert-mode",
            "announce",
            "--failure-alert-channel",
            a["channel"],
            "--failure-alert-account-id",
            a["account"],
            "--failure-alert-to",
            ctx["owner"],
        ]
    if "trigger" in groups:
        t = job["trigger"]
        f += ["--clear-trigger"] if t == "none" else ["--trigger-script", t["script"]]
    return f


ALL_GROUPS = {
    "agent",
    "display_name",
    "description",
    "schedule",
    "session",
    "command",
    "message",
    "model",
    "tools",
    "light_context",
    "timeout",
    "delivery",
    "failure_alert",
    "trigger",
}


def declared_groups(job: dict) -> set[str]:
    turn = job.get("turn") or {}
    have = {
        k
        for k in (
            "agent",
            "display_name",
            "description",
            "schedule",
            "session",
            "command",
        )
        if k in job
    }
    have |= {
        k for k in ("delivery", "failure_alert", "trigger") if job.get(k) is not None
    }
    have |= {
        g
        for k, g in (("message", "message"), ("model", "model"), ("tools", "tools"))
        if k in turn
    }
    have |= {
        g
        for k, g in (("light_context", "light_context"), ("timeout_seconds", "timeout"))
        if k in turn
    }
    return have


def install_gate_files(job: dict) -> None:
    state = Path(os.environ.get("OPENCLAW_CONFIG_DIR") or "/srv/openclaw/config")
    for item in (
        (job.get("trigger") or {}).get("install", [])
        if isinstance(job.get("trigger"), dict)
        else []
    ):
        src, dest = REPO / item["source"], state / item["path"]
        if dest.exists() and dest.read_bytes() == src.read_bytes():
            continue
        subprocess.run(
            ["install", "-D", "-m", item.get("mode", "0644"), str(src), str(dest)],
            check=True,
        )
        print(f"installed {item['source']} -> {dest}")


def run_cli(gw: str, *args: str) -> None:
    r = openclaw(gw, *args)
    if r.returncode != 0:
        raise RuntimeError(
            f"openclaw {' '.join(args[:2])} failed: {safe(r.stderr.strip()[-400:])}"
        )


def add_row(gw: str, job: dict, ctx: dict) -> None:
    flags = edit_flags(job, declared_groups(job) - {"failure_alert", "session"}, ctx)
    flags = [
        x
        for x in flags
        if x
        not in (
            "--clear-channel",
            "--clear-to",
            "--clear-account",
            "--clear-trigger",
            "--no-best-effort-deliver",
        )
    ]
    run_cli(
        gw,
        "cron",
        "add",
        "--name",
        job["name"],
        "--session",
        job.get("session", "isolated"),
        *flags,
        "--json",
    )
    rows = {r.get("name"): r for r in live_rows(gw)}
    if job["name"] not in rows:
        raise RuntimeError(f"{job['name']} is not listed after cron add")
    ctx["live"][job["name"]] = rows[job["name"]]
    rest = edit_flags(job, declared_groups(job) & {"failure_alert", "delivery"}, ctx)
    if rest:
        run_cli(gw, "cron", "edit", rows[job["name"]]["id"], *rest)


# --- the modes --------------------------------------------------------------


def context(rows: list[dict], need_owner: bool) -> dict:
    live: dict[str, dict] = {}
    dupes = set()
    for row in rows:
        name = row.get("name")
        if name in live:
            dupes.add(name)
        live[name] = row
    return {
        "model": cron_model(),
        "owner": owner_chat() if need_owner else None,
        "live": live,
        "dupes": dupes,
    }


def needs_owner(manifest: dict) -> bool:
    return any(
        isinstance(j.get("delivery"), dict) or j.get("failure_alert") is not None
        for j in manifest["jobs"]
    )


def check(
    manifest: dict, rows: list[dict], ctx: dict
) -> tuple[list[tuple[str, str, str]], dict]:
    """(table lines, per-row results) for every declared row and rule."""
    lines: list[tuple[str, str, str]] = []
    results: dict[str, dict] = {}
    declared = {j["name"]: j for j in manifest["jobs"]}
    for job in manifest["jobs"]:
        name = job["name"]
        live = ctx["live"].get(name)
        if name in ctx["dupes"]:
            lines.append(
                (
                    name,
                    "error",
                    "more than one live row has this name: remove the extra one by hand",
                )
            )
            results[name] = {"state": "error"}
            continue
        if live is None:
            how = (
                "apply creates it"
                if job.get("create", True)
                else "created by hand (docs/runbook.md), apply never creates it"
            )
            lines.append((name, "drift", f"not live ({how})"))
            results[name] = {"state": "missing"}
            continue
        drift, refusals = compare(job, live, ctx)
        state = "drift" if drift or refusals else "ok"
        detail = (
            safe("; ".join(d for _, d in drift) or "; ".join(refusals))
            or f"agrees ({live.get('id')})"
        )
        lines.append((name, state, detail))
        results[name] = {"state": state, "drift": drift, "refusals": refusals}
    for name, state, detail, _ in rule_findings(rows, manifest["rules"], declared, ctx):
        lines.append((f"{name} (rule)", state, safe(detail)))
    return lines, results


def print_table(lines: list[tuple[str, str, str]]) -> int:
    for name, state, detail in lines:
        print(f"{name:<34} {state:<6} {detail}")
    bad = sum(1 for _, state, _ in lines if state in ("drift", "error"))
    if bad:
        print(
            f"{bad} cron declaration(s) do not match live (scripts/cron/manifest.yaml)"
        )
        return 1
    print(
        f"all {sum(1 for _, s, _ in lines if s == 'ok')} cron declarations match live"
    )
    return 0


def cmd_list(manifest: dict) -> int:
    for job in manifest["jobs"]:
        print(f"{job['name']}\t{DECLARER}\t{job.get('agent') or ''}")
    return 0


def cmd_check(manifest: dict) -> int:
    gw = gateway_id()
    rows = live_rows(gw)
    ctx = context(rows, needs_owner(manifest))
    lines, _ = check(manifest, rows, ctx)
    return print_table(lines)


def cmd_apply(manifest: dict) -> int:
    gw = gateway_id()
    rows = live_rows(gw)
    ctx = context(rows, needs_owner(manifest))
    _, results = check(manifest, rows, ctx)
    declared = {j["name"]: j for j in manifest["jobs"]}
    for job in manifest["jobs"]:
        name, res = job["name"], results[job["name"]]
        install_gate_files(job)
        if res["state"] in ("ok", "error"):
            continue
        if res["state"] == "missing":
            if job.get("create", True):
                add_row(gw, job, ctx)
                print(f"added {name}")
                res = {
                    "drift": [("enabled", "")]
                    if job.get("enabled") is not None
                    else [],
                    "refusals": [],
                }
            else:
                print(f"skip {name}: not live, and it is created by hand")
                continue
        groups = {g for g, _ in res["drift"]}
        if res["refusals"] or "refuse" in groups:
            print(f"skip {name}: {'; '.join(res['refusals'])}")
            continue
        if "kind" in groups:
            if not job.get("create", True):
                print(
                    f"skip {name}: its payload kind differs and it is created by hand"
                )
                continue
            run_cli(gw, "cron", "rm", ctx["live"][name]["id"])
            add_row(gw, job, ctx)
            print(f"replaced {name} (payload kind)")
            groups = {"enabled"} if job.get("enabled") is not None else set()
        flags = edit_flags(job, groups & ALL_GROUPS, ctx)
        job_id = ctx["live"][name]["id"]
        if flags:
            run_cli(gw, "cron", "edit", job_id, *flags)
            print(f"edited {name}: {', '.join(sorted(groups & ALL_GROUPS))}")
        if "enabled" in groups:
            run_cli(gw, "cron", "enable" if job["enabled"] else "disable", job_id)
            print(f"{'enabled' if job['enabled'] else 'disabled'} {name}")
    # The rules run over the store as apply left it, so a row it just added is covered.
    rows = live_rows(gw)
    ctx = context(rows, needs_owner(manifest))
    for name, state, detail, row in rule_findings(
        rows, manifest["rules"], declared, ctx
    ):
        if state == "drift" and "rule cron_model_agents" in detail:
            run_cli(gw, "cron", "edit", row["id"], "--model", ctx["model"])
            print(f"edited {name}: model (rule cron_model_agents)")
    print("--- check after apply")
    rows = live_rows(gw)
    ctx = context(rows, needs_owner(manifest))
    return print_table(check(manifest, rows, ctx)[0])


def main(argv: list[str]) -> int:
    modes = {"--check": cmd_check, "apply": cmd_apply, "--list": cmd_list}
    if len(argv) != 1 or argv[0] not in modes:
        print("usage: reconcile.py --check | apply | --list", file=sys.stderr)
        return 2
    try:
        return modes[argv[0]](load_manifest())
    except BadManifest as e:
        print(f"manifest: {e}", file=sys.stderr)
        return 2
    except Unavailable as e:
        print(f"cannot check the cron rows: {e}", file=sys.stderr)
        return 3
    except (RuntimeError, subprocess.CalledProcessError) as e:
        print(f"apply stopped: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
