#!/usr/bin/env python3
"""unrouted - the daily check that every ask and promise in the agents' chats has
a receipt (lifekit-stack#687, docs/runbook.md "Daily unrouted check").

The receipts block (defaults/agents/shared/receipts.md) asks every agent to file
an owner ask or its own promise in the turn it is said and show the receipt id.
This job is the mechanical safety net behind it. Once a day it:

  1. reads every agent's chat of each UTC day from the one after the last day
     processed (`last_day` in the state file) up to yesterday, at most
     MAX_BACKFILL_DAYS of them, read-only from the gateway session store (chats.mjs, run in the gateway
     through `docker exec`; the text stays in memory on the host);
  2. keeps the conversations the owner took part in (a message the gateway
     marked senderIsOwner), leaving out cron runs and deploy smoke turns;
  3. has a model list the owner's asks and the agent's promises in each
     conversation (`claude -p`, no tools, no MCP, no settings; the cheapest
     model that passes the replay test, docs/runbook.md);
  4. looks for each one's receipt: the id the model saw cited, when an agent
     reply of the item's turn shows it from the item's own message on (an ask
     from the owner's message, a promise from the agent's), or a reply of a
     later turn shows it and no other item of the conversation cites it, else
     an id an agent reply of the item's turn shows from there that the model
     did not cite for another item of the conversation (a promise linked to an
     ask of an earlier turn has that ask's turn); an id the agent showed in one
     turn's replies routes one piece of work, the item said first that claims
     it; checked where it lives - an Infinitary Inbox event (`ev-<12 hex>`,
     read from `infinitary-axi receipts`), an intake spool receipt
     (`spool:<key>`), a GitHub issue or pull request (gh), or a line of a
     receipt file (the intake index);
  5. files each ask or promise with no receipt through the intake door
     (`file_intake` in the gateway, project `fleet`, redacted to the agent, the
     day and the thread - no chat words; one fingerprint and one filing per
     turn, from the conversation and the time of the owner message that
     opened the turn, so a rerun files nothing twice however the model splits
     or merges the turn's items, for example an ask and its promise as one
     item or two)
     and writes the state file at DEFAULT_STATE, the one place the quote is
     kept.

It never sends a chat message and never writes an agent's memory: a false
positive costs one line in the state file and one filing through the intake
door. A receipt it cannot check (gh erroring, the Infinitary app closed or its
Inbox off, a receipt file unreadable) counts as a receipt and is reported in
`errors`.

A day is processed once its chats were read and every extraction and filing of
it worked; `last_day` moves up only over such days, in order, so a day that
failed (or that a down gateway or host never reached) is read again by the next
run. A gap longer than MAX_BACKFILL_DAYS is not read: the run checks the newest
MAX_BACKFILL_DAYS days, moves `last_day` over the rest and records the cut days
in `gaps`, which the state file keeps (docs/runbook.md "A missed day"). The
first run, with no `last_day`, checks yesterday only.

The state dir holds `unrouted.json` (schema lifekit-unrouted.v1: the last run's
time, day, `last_day`, model, the unrouted items of the last WINDOW_DAYS days,
the cut gaps of those days and the run's errors) and `filed.json` (fingerprint
-> the door's receipt, so an item is filed once).

Usage:
  unrouted.py [--day YYYY-MM-DD] [--state DIR] [--model M]
              [--receipt-file FILE ...] [--chats FILE] [--no-file] [--now EPOCH]
  unrouted.py --check [--state DIR] [--hours H] [--now EPOCH]

--chats reads a JSONL file of chats.mjs lines instead of the gateway (the
replay test). --no-file lists and writes nothing to the door or the state dir
and prints the run's items as JSON (a dry run). --check is the dead-man: it
prints the last run's age and exits 1 when no run is recorded or the last one
is older than --hours (26), naming the first day not yet processed.

Environment: UNROUTED_MODEL_CMD (argv that takes the prompt on stdin and prints
the model's answer; default `claude -p ...` with UNROUTED_CLAUDE, default
`claude`), UNROUTED_DOOR_CMD (argv that takes one file_intake item as JSON on
stdin and prints the door's receipt; default `docker exec` into the gateway),
UNROUTED_CHATS_CMD (argv that prints chats.mjs lines for SINCE_MS/UNTIL_MS in
its environment; default `docker exec` into the gateway), UNROUTED_AXI (the
`infinitary-axi` command the Inbox receipts are read with; default
`infinitary-axi` on PATH).

Exit: 0 done; 1 a part failed (the chats unreadable, a model call or a filing
failed: the state file still records what was found, with `errors`); 64 bad
usage.
--day checks that one day only (a manual rerun); `last_day` moves to it only
when it is the day right after `last_day`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))
import openclaw_gateway  # noqa: E402

# The one owner of the card shape rules (skills/kit-cards/cardshape.py), so what
# Kit's card script refuses and what this check flags cannot drift apart.
sys.path.insert(0, str(HERE.parent.parent / "skills" / "kit-cards"))
import cardshape  # noqa: E402

SCHEMA = "lifekit-unrouted.v1"
DEFAULT_STATE = "/var/lib/lifekit-fleet/unrouted"
DEFAULT_MODEL = "haiku"
DEAD_HOURS = 26
WINDOW_DAYS = 7
MAX_BACKFILL_DAYS = 7
MSG_CUT = 1500
CHUNK_CHARS = 60_000
QUOTE_CUT = 160
MODEL_TIMEOUT = 600
DOOR_TIMEOUT = 60
AXI_TIMEOUT = 30
DOOR_JS = (
    'import { file } from "/home/node/.openclaw/extensions/intake-door/door.js";'
    'let s = ""; for await (const c of process.stdin) s += c;'
    'const got = await file(JSON.parse(s), "unrouted-check");'
    'process.stdout.write(JSON.stringify(got) + "\\n");'
)
# Not conversations with the owner: scheduled runs and the deploy smoke turn.
SKIP_SESSION_RE = re.compile(r":cron:|:explicit:deploy-smoke-")
SMOKE_SESSION_RE = re.compile(r":explicit:deploy-smoke-")
CRON_SESSION_RE = re.compile(r":cron:")
# A button tap reaches the agent as an owner message; it is not an ask.
TAP_RE = re.compile(r"^\s*callback_data:")

EVENT_RE = re.compile(r"\bev-[0-9a-f]{12}\b")
SPOOL_RE = re.compile(r"\bspool:[0-9a-f]{16}\b")
ISSUE_URL_RE = re.compile(
    r"https://github\.com/([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)/(?:issues|pull)/([0-9]+)"
)
ISSUE_REF_RE = re.compile(r"(?<![\w/])([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)#([0-9]+)\b")
SHORT_REF_RE = re.compile(r"(?<![\w/#])([A-Za-z][A-Za-z0-9._-]*)#([0-9]+)\b")

SYSTEM_PROMPT = """You audit one chat between the owner and an AI agent for work that could be lost.

Messages are numbered: [n] <time> <who>: <text>. <who> is `owner`, `agent` or `other`.

List every item of these two kinds:
- ask: the owner asks the agent (or the fleet: the first mate, another agent) for work that outlives the turn - build, fix, change, file, research, remind, follow up, "do this", "every agent should ...". Leave out what the agent fully answered or did in its reply, chit-chat, and plain questions answered in place, but list an ask the agent filed, held or handed on instead of doing it.
- promise: the agent commits to later work - "I will file ...", "saved for tomorrow", "added to tomorrow's task note", "goes out when you say go", "I'll look into it".

One item per piece of work: when an agent promise answers an owner ask, give one item of kind `promise` with `about` set to the ask's message number.
An agent reply that reports work as already filed, held or handed on ("Filed acme/x#12") is not a promise: it is the receipt of the ask it answers. Put that id in the ask's `receipt` and do not list the reply as an item. A reply that promises the work and shows its receipt ("I'll renew it, tracked as acme/x#12") is the one promise item, with `about` and that `receipt`.

For each item give:
- kind: "ask" or "promise"
- msg: the number of the message where it was said
- about: for a promise, the number of the owner message it answers, else null
- quote: the shortest exact words from that message that say it (max 25 words)
- receipt: the id the agent showed for this item as filed (an issue URL or repo#number, spool:<key>, an Inbox event id like ev-1a2b3c4d5e6f), or null. Never an id the agent showed for another piece of work.

Answer with one JSON object and nothing else: {"items": [...]}. No items: {"items": []}."""


def one_line(text: str) -> str:
    return " ".join(re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", text).split())


def log(msg: str) -> None:
    print(f"unrouted: {msg}", file=sys.stderr)


class Errors(list):
    """The run's error lines. `retry` counts those a rerun of the day would
    fix (a failed extraction or filing); a receipt lookup that could not answer
    counts as a receipt, so it is listed but never holds a day back."""

    retry = 0

    def failed(self, msg: str) -> None:
        self.append(msg)
        self.retry += 1


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def parse_ts(value: Any) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        t = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return t.timestamp()


def day_window(day: str) -> tuple[int, int]:
    start = dt.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc)
    since = int(start.timestamp())
    return since, since + 86400


# --- reading the chats ---------------------------------------------------------


def gateway_container() -> str:
    try:
        gw = openclaw_gateway.gateway_id(timeout=20)
    except openclaw_gateway.GatewayLookupError as exc:
        raise OSError(str(exc)) from exc
    if not gw:
        raise OSError("0 running openclaw-gateway containers, want one")
    return gw


def chats_from_gateway(since: int, until: int) -> list[dict[str, Any]]:
    env = {**os.environ, "SINCE_MS": str(since * 1000), "UNTIL_MS": str(until * 1000)}
    custom = shlex.split(os.environ.get("UNROUTED_CHATS_CMD") or "")
    if custom:
        argv, stdin = custom, None
    else:
        gw = gateway_container()
        argv = [
            "docker", "exec", "-i",
            "-e", f"SINCE_MS={since * 1000}", "-e", f"UNTIL_MS={until * 1000}",
            gw, "node", "--input-type=module", "-",
        ]  # fmt: skip
        stdin = (HERE / "chats.mjs").read_text(encoding="utf-8")
    res = subprocess.run(
        argv, input=stdin, env=env, capture_output=True, text=True, timeout=300
    )
    if res.returncode != 0:
        raise OSError(
            f"chat reader exit {res.returncode}: {one_line(res.stderr)[:200]}"
        )
    return [json.loads(line) for line in res.stdout.splitlines() if line.strip()]


def chats_from_file(path: Path, since: int, until: int) -> list[dict[str, Any]]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        msg = json.loads(line)
        t = parse_ts(msg.get("ts"))
        if t is not None and since <= t < until:
            out.append(msg)
    return out


@dataclass
class Conversation:
    agent: str
    session_key: str
    channel: str
    messages: list[dict[str, Any]] = field(default_factory=list)

    def who(self, i: int) -> str:
        m = self.messages[i]
        if m.get("role") == "assistant":
            return "agent"
        return "owner" if m.get("owner") is True else "other"


def conversations(messages: list[dict[str, Any]]) -> list[Conversation]:
    """The day's conversations the owner took part in, one per agent session,
    messages in time order."""
    by_key: dict[tuple[str, str], Conversation] = {}
    for m in messages:
        agent = str(m.get("agent") or "")
        key = str(m.get("session_key") or "")
        if not agent or SKIP_SESSION_RE.search(key) or parse_ts(m.get("ts")) is None:
            continue
        if m.get("role") == "user" and TAP_RE.match(str(m.get("text") or "")):
            continue
        conv = by_key.setdefault(
            (agent, key), Conversation(agent, key, str(m.get("channel") or ""))
        )
        conv.messages.append(m)
    out = []
    for conv in by_key.values():
        conv.messages.sort(key=lambda m: parse_ts(m["ts"]) or 0)
        if any(
            m.get("role") == "user" and m.get("owner") is True for m in conv.messages
        ):
            out.append(conv)
    return sorted(out, key=lambda c: (c.agent, c.session_key))


def render(conv: Conversation, lo: int, hi: int) -> str:
    rows = []
    for i in range(lo, hi):
        m = conv.messages[i]
        t = dt.datetime.fromtimestamp(parse_ts(m["ts"]) or 0, dt.timezone.utc)
        text = " ".join(str(m.get("text") or "").split())
        if len(text) > MSG_CUT:
            text = text[: MSG_CUT - 3] + "..."
        rows.append(f"[{i}] {t:%Y-%m-%d %H:%M:%S} {conv.who(i)}: {text}")
    return "\n".join(rows)


def chunks(conv: Conversation) -> list[tuple[int, int]]:
    """Consecutive message ranges of at most CHUNK_CHARS rendered characters."""
    out, lo, size = [], 0, 0
    for i, m in enumerate(conv.messages):
        n = min(len(str(m.get("text") or "")), MSG_CUT) + 40
        if size and size + n > CHUNK_CHARS:
            out.append((lo, i))
            lo, size = i, 0
        size += n
    if lo < len(conv.messages):
        out.append((lo, len(conv.messages)))
    return out


# --- the model -----------------------------------------------------------------


def model_argv(model: str) -> list[str]:
    custom = shlex.split(os.environ.get("UNROUTED_MODEL_CMD") or "")
    if custom:
        return custom
    return [
        os.environ.get("UNROUTED_CLAUDE") or "claude",
        "-p", "--model", model, "--output-format", "json",
        "--tools", "", "--strict-mcp-config", "--setting-sources", "",
        "--no-session-persistence", "--max-turns", "1",
        "--system-prompt", SYSTEM_PROMPT,
    ]  # fmt: skip


def ask_model(model: str, transcript: str) -> tuple[str, float | None]:
    """The model's answer text and its cost in USD when the CLI reports one."""
    with tempfile.TemporaryDirectory() as work:  # no project CLAUDE.md is read
        res = subprocess.run(
            model_argv(model),
            input=f"The chat:\n\n{transcript}\n",
            cwd=work,
            capture_output=True,
            text=True,
            timeout=MODEL_TIMEOUT,
        )
    if res.returncode != 0:
        raise OSError(f"model exit {res.returncode}: {one_line(res.stderr)[:200]}")
    out = res.stdout.strip()
    try:
        env = json.loads(out)
    except ValueError:
        return out, None
    if isinstance(env, dict) and env.get("type") == "result":
        if env.get("is_error"):
            raise OSError(f"model error: {one_line(str(env.get('result')))[:200]}")
        cost = env.get("total_cost_usd")
        return str(env.get("result") or ""), cost if isinstance(
            cost, (int, float)
        ) else None
    return out, None


def parse_items(answer: str, lo: int, hi: int) -> list[dict[str, Any]]:
    """The model's items, kept only when they point at a message of the chunk."""
    start, end = answer.find("{"), answer.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in the model's answer")
    doc = json.loads(answer[start : end + 1])
    items = doc.get("items") if isinstance(doc, dict) else None
    if not isinstance(items, list):
        raise ValueError("the model's answer has no items list")
    out = []
    for it in items:
        if not isinstance(it, dict) or it.get("kind") not in ("ask", "promise"):
            continue
        msg, about = it.get("msg"), it.get("about")
        if not isinstance(msg, int) or isinstance(msg, bool) or not lo <= msg < hi:
            continue
        if (
            not isinstance(about, int)
            or isinstance(about, bool)
            or not lo <= about < hi
        ):
            about = None
        receipt = it.get("receipt")
        out.append(
            {
                "kind": it["kind"],
                "msg": msg,
                "about": about,
                "quote": one_line(str(it.get("quote") or "")),
                "receipt": one_line(receipt) if isinstance(receipt, str) else None,
            }
        )
    return out


# --- receipts ------------------------------------------------------------------


def inbox_events() -> set[str]:
    """The id of every event the Infinitary Inbox has recorded."""
    axi = os.environ.get("UNROUTED_AXI") or "infinitary-axi"
    events: set[str] = set()
    after = 0
    while True:
        res = subprocess.run(
            [axi, "receipts", "--after", str(after), "--json"],
            capture_output=True,
            text=True,
            timeout=AXI_TIMEOUT,
        )
        if res.returncode != 0:
            said = [x[7:] for x in res.stdout.splitlines() if x.startswith("error: ")]
            raise OSError(said[0] if said else f"exit {res.returncode}")
        page = json.loads(res.stdout)
        events.update(str(r["event"]) for r in page["receipts"])
        if not page["more"]:
            return events
        if page["cursor"] <= after:
            raise ValueError("the Inbox cursor did not move")
        after = page["cursor"]


class Receipts:
    """Where a receipt id is looked up. `check(text)` answers for the first id
    found in the text: (verdict, id) with verdict `found`, `missing` or
    `unchecked` (the lookup failed; counted as a receipt), or (None, None)
    when the text names no receipt id at all."""

    def __init__(self, receipt_files: list[str], errors: list[str]):
        self.receipt_files = receipt_files
        self.errors = errors
        self.cache: dict[str, str] = {}
        self.unreadable: set[str] = set()
        self.events: set[str] | None = None
        self.inbox_failed = False

    def ids(self, text: str) -> list[str]:
        found: list[str] = []
        for m in ISSUE_URL_RE.finditer(text):
            found.append(f"{m.group(1)}#{m.group(2)}")
        for m in ISSUE_REF_RE.finditer(text):
            found.append(f"{m.group(1)}#{m.group(2)}")
        for rx in (SPOOL_RE, EVENT_RE):
            found.extend(m.group(0) for m in rx.finditer(text))
        for m in SHORT_REF_RE.finditer(text):
            found.append(f"{m.group(1)}#{m.group(2)}")
        seen: set[str] = set()
        return [i for i in found if not (i in seen or seen.add(i))]

    def check(
        self, text: str | None, skip: set[str] | None = None
    ) -> tuple[str | None, str | None]:
        best: tuple[str | None, str | None] = (None, None)
        for rid in self.ids(text or ""):
            if skip and rid in skip:
                continue
            verdict = self.cache.get(rid) or self.lookup(rid)
            self.cache[rid] = verdict
            if verdict in ("found", "unchecked"):
                return verdict, rid
            best = (verdict, rid)
        return best

    def in_files(self, rid: str) -> str | None:
        """`found` when a receipt file names the id, `unchecked` when it does
        not but one of them could not be read, None otherwise."""
        unread = False
        for f in self.receipt_files:
            try:
                text = Path(f).read_text(encoding="utf-8", errors="replace")
            except FileNotFoundError:
                continue
            except OSError as exc:
                unread = True
                if f not in self.unreadable:
                    self.unreadable.add(f)
                    self.errors.append(
                        f"receipt file {f} unreadable: {exc.__class__.__name__}"
                    )
                continue
            if rid in text:
                return "found"
        return "unchecked" if unread else None

    def lookup(self, rid: str) -> str:
        filed = self.in_files(rid)
        if filed == "found":
            return "found"
        verdict = self.lookup_where_it_lives(rid)
        return filed if verdict == "missing" and filed else verdict

    def lookup_where_it_lives(self, rid: str) -> str:
        if rid.startswith("spool:"):
            return "found"  # the door's own receipt: the spool files it later
        if EVENT_RE.fullmatch(rid):
            if self.events is None and not self.inbox_failed:
                try:
                    self.events = inbox_events()
                except (
                    OSError,
                    ValueError,
                    KeyError,
                    TypeError,
                    subprocess.SubprocessError,
                ) as exc:
                    self.inbox_failed = True
                    self.errors.append(
                        f"Inbox receipts unreadable: {one_line(str(exc))[:200]}"
                    )
            if self.events is None:
                return "unchecked"
            return "found" if rid in self.events else "missing"
        repo, _, num = rid.rpartition("#")
        if "/" not in repo:
            return "unchecked"  # repo#N with no owner: trusted as shown
        try:
            res = subprocess.run(
                ["gh", "api", f"repos/{repo}/issues/{num}", "--jq", ".number"],
                capture_output=True,
                text=True,
                timeout=30,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            self.errors.append(f"gh check of {rid} failed: {exc.__class__.__name__}")
            return "unchecked"
        if res.returncode == 0:
            return "found"
        if "Not Found" in res.stderr or "404" in res.stderr:
            return "missing"
        self.errors.append(f"gh check of {rid} failed: {one_line(res.stderr)[:120]}")
        return "unchecked"


def turn_anchor(conv: Conversation, it: dict[str, Any]) -> int:
    """The owner message that opened the item's turn: the last one at or
    before the item's message or the message it is about, so the anchor does
    not depend on how the model linked the item. Messages before the
    conversation's first owner message are one turn, anchored on its first."""
    return turn_of(
        conv, it["msg"] if it["about"] is None else min(it["msg"], it["about"])
    )


def turn_of(conv: Conversation, msg: int) -> int:
    """The owner message that opened the turn message `msg` is in: the last
    one at or before it, else the first message."""
    for i in range(msg, -1, -1):
        if conv.who(i) == "owner":
            return i
    return 0


def turn_replies(conv: Conversation, start: int) -> str:
    """The agent replies of the turn an item was said in: from the item's own
    message to the next owner message after it."""
    out = []
    for i in range(start, len(conv.messages)):
        if i > start and conv.who(i) == "owner":
            break
        if conv.who(i) == "agent":
            out.append(str(conv.messages[i].get("text") or ""))
    return "\n".join(out)


# --- one run -------------------------------------------------------------------


def fingerprint(agent: str, day: str, session_key: str, ask_at: str) -> str:
    """Stable across reruns: built from the conversation and the time of the
    owner message that opened the item's turn, never from the model's quote,
    how it linked or split the item, how many items it listed for the turn or
    whether it listed a routed one: a turn's unrouted work is filed once."""
    key = f"{agent}|{day}|{session_key}|{ask_at}"
    h = hashlib.sha256(key.encode()).hexdigest()
    return f"unrouted-{agent}-{day}-{h[:10]}"


def extract(
    conv: Conversation, model: str, errors: Errors, costs: list[float]
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for lo, hi in chunks(conv):
        try:
            answer, cost = ask_model(model, render(conv, lo, hi))
            got = parse_items(answer, lo, hi)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            errors.failed(f"{conv.agent}: extraction failed ({exc})"[:240])
            continue
        if cost is not None:
            costs.append(cost)
        for it in got:
            it["anchor"] = turn_anchor(conv, it)
            items.append(it)
    return sorted(items, key=lambda it: (it["anchor"], it["msg"], it["kind"]))


def assess(
    conv: Conversation, items: list[dict[str, Any]], receipts: Receipts, day: str
) -> list[dict[str, Any]]:
    """Each item with its receipt verdict, its time and, when unrouted, its
    fingerprint. A cited id counts when an agent reply of the item's turn (its
    anchor's) shows it from the item's own message on, or any later reply shows
    it and no other item of the conversation cites it; a reply's receipt the
    model cited for another item of the conversation never routes this one;
    and an id the agent showed in one turn's replies routes one piece of work,
    the item said first that claims it, whatever turn the model linked each
    item to."""
    cited = [set(receipts.ids(it["receipt"] or "")) for it in items]
    ok = ("found", "unchecked")
    claimed: dict[int, set[str]] = {}  # turn whose replies showed an id -> claimed
    order = sorted(range(len(items)), key=lambda n: items[n]["msg"])
    verdicts: dict[int, tuple[str | None, str | None]] = {}
    for n in order:
        it = items[n]
        others = set().union(*(c for m, c in enumerate(cited) if m != n))
        turn = turn_of(conv, it["msg"])
        home = turn == turn_of(conv, it["anchor"])
        shown = {
            r: turn
            for r in receipts.ids(turn_replies(conv, it["msg"]))
            if home or r not in others
        }
        for j in range(it["msg"] + 1, len(conv.messages)):
            if conv.who(j) == "owner":
                for r in receipts.ids(turn_replies(conv, j)):
                    if r not in others:
                        shown.setdefault(r, j)
        own = [r for r in receipts.ids(it["receipt"] or "") if r in shown]
        taken = {r for r in own if r in claimed.get(shown[r], set())}
        verdict, rid = receipts.check(" ".join(own), taken)
        if verdict in ok and rid:
            claimed.setdefault(shown[rid], set()).add(rid)
        verdicts[n] = (verdict, rid)
    for n in order:
        it = items[n]
        verdict, rid = verdicts[n]
        if verdict not in ok:
            others = set().union(*(c for m, c in enumerate(cited) if m != n))
            turn = claimed.setdefault(turn_of(conv, it["msg"]), set())
            v2, r2 = receipts.check(turn_replies(conv, it["msg"]), others | turn)
            if v2 in ok and r2:
                turn.add(r2)
            if v2 in ok or verdict is None:
                verdicts[n] = (v2, r2)
    out = []
    for n, it in enumerate(items):
        anchor = it["anchor"]
        verdict, rid = verdicts[n]
        routed = verdict in ok
        quote = it["quote"] or one_line(str(conv.messages[it["msg"]].get("text") or ""))
        if len(quote) > QUOTE_CUT:
            quote = quote[: QUOTE_CUT - 3] + "..."
        out.append(
            {
                "agent": conv.agent,
                "channel": conv.channel,
                "day": day,
                "at": conv.messages[it["msg"]]["ts"],
                "ask_at": conv.messages[anchor]["ts"],
                "kind": it["kind"],
                "quote": quote,
                "receipt": rid if routed else None,
                "receipt_cited": rid if verdict == "missing" else None,
                "routed": routed,
                "fingerprint": None
                if routed
                else fingerprint(
                    conv.agent, day, conv.session_key, conv.messages[anchor]["ts"]
                ),
            }
        )
    return out


def shape_items(messages: list[dict[str, Any]], day: str) -> list[dict[str, Any]]:
    """Kit's messages of the day that break the message shape: more than
    cardshape.MAX_LINES lines, or opening with working notes. Cron runs count
    (the morning brief is one); the owner's own messages and other agents do not.
    A scheduled run delivers only its final reply, so only its last text counts,
    and a deploy smoke turn reaches no one. One item per Kit session and day, so a
    chatty session is filed once; its fingerprint is built from the session and
    the day, never from the words."""
    by_session: dict[str, list[tuple[str, str]]] = {}
    chan: dict[str, str] = {}
    last_cron: dict[str, dict[str, Any]] = {}
    for m in sorted(messages, key=lambda m: parse_ts(m.get("ts")) or 0):
        if m.get("agent") != "kit" or m.get("role") != "assistant":
            continue
        key = str(m.get("session_key") or "")
        if SMOKE_SESSION_RE.search(key):
            continue
        if CRON_SESSION_RE.search(key):
            last_cron[key] = m
    for m in messages:
        if m.get("agent") != "kit" or m.get("role") != "assistant":
            continue
        key = str(m.get("session_key") or "")
        if SMOKE_SESSION_RE.search(key) or (
            CRON_SESSION_RE.search(key) and last_cron.get(key) is not m
        ):
            continue
        faults = cardshape.message_faults(str(m.get("text") or ""))
        if not faults:
            continue
        chan.setdefault(key, str(m.get("channel") or ""))
        by_session.setdefault(key, []).append((str(m.get("ts") or ""), faults[0]))
    out = []
    for key, hits in sorted(by_session.items()):
        hits.sort()
        out.append(
            {
                "agent": "kit",
                "channel": chan[key],
                "day": day,
                "at": hits[0][0],
                "ask_at": hits[0][0],
                "kind": "shape",
                "quote": f"{len(hits)} message(s): {hits[0][1]}",
                "receipt": None,
                "receipt_cited": None,
                "routed": False,
                "fingerprint": fingerprint("kit", day, key, "shape"),
            }
        )
    return out


def one_per_turn(unrouted: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The unrouted items with one record per fingerprint, that is per turn:
    the turn's first item, its quote joined with the others'. The words
    differ between runs; the record that is filed and listed does not."""
    out: dict[str, dict[str, Any]] = {}
    for it in unrouted:
        first = out.get(it["fingerprint"])
        if first is None:
            out[it["fingerprint"]] = dict(it)
        elif it["quote"] not in first["quote"]:
            quote = f"{first['quote']} | {it['quote']}"
            first["quote"] = (
                quote if len(quote) <= QUOTE_CUT else quote[: QUOTE_CUT - 3] + "..."
            )
    return list(out.values())


def door_argv() -> tuple[list[str], bool]:
    custom = shlex.split(os.environ.get("UNROUTED_DOOR_CMD") or "")
    if custom:
        return custom, False
    gw = gateway_container()
    return [
        "docker",
        "exec",
        "-i",
        gw,
        "node",
        "--input-type=module",
        "-e",
        DOOR_JS,
    ], True


def door_item(item: dict[str, Any]) -> dict[str, Any]:
    """The file_intake arguments, redacted: a note's words are on a command line
    every local account can read while it is sent, and then leave the agents'
    store for the Infinitary Inbox. The title and body carry only the
    agent, the day and the thread; the quote stays in unrouted.json under the
    fingerprint. The thread names the agent, channel and day, never the session
    key, which carries the owner's chat id."""
    thread = f"{item['agent']}/{item['channel'] or 'chat'}/{item['day']}"
    where = f"this fingerprint in {DEFAULT_STATE}/unrouted.json"
    if item["kind"] == "shape":
        return {
            "project": "fleet",
            "title": f"Kit message too long or opening with working notes ({item['day']}):"
            " read the thread on the host",
            "body": "\n".join(
                [
                    "The daily unrouted check found Kit messages over"
                    f" {cardshape.MAX_LINES} lines or opening with working notes"
                    " (docs/message-format.md, Agent cards).",
                    f"The words stay on the host: read the thread, or {where}.",
                    "",
                    f"- agent: {item['agent']}",
                    f"- day: {item['day']}",
                    f"- thread: {thread}",
                ]
            ),
            "fingerprint": item["fingerprint"],
            "envelope": {
                "origin": f"unrouted-check/{item['agent']}",
                "owner": "firstmate",
                "class": "unclear",
                "acceptance": "Kit's message keeps the card shape: at most"
                f" {cardshape.MAX_LINES} lines, the answer first",
                "thread": thread,
            },
        }
    what = "ask" if item["kind"] == "ask" else "promise"
    return {
        "project": "fleet",
        "title": f"Unrouted {what} ({item['agent']}, {item['day']}):"
        " read the thread on the host",
        "body": "\n".join(
            [
                f"The daily unrouted check found an owner {what} with no receipt.",
                f"The words stay on the host: read the thread, or {where}.",
                "",
                f"- agent: {item['agent']}",
                f"- day: {item['day']}",
                f"- thread: {thread}",
            ]
        ),
        "fingerprint": item["fingerprint"],
        "envelope": {
            "origin": f"unrouted-check/{item['agent']}",
            "owner": "firstmate",
            "class": "unclear",
            "acceptance": "The ask or promise is done, or routed with a receipt the owner was shown",
            "thread": thread,
        },
    }


def file_unrouted(
    items: list[dict[str, Any]], filed: dict[str, Any], errors: Errors, now: int
) -> None:
    argv: list[str] | None = None
    for item in items:
        if item["routed"]:
            continue
        done = filed.get(item["fingerprint"])
        if isinstance(done, dict) and done.get("receipt"):
            item["filed"] = done["receipt"]
            continue
        try:
            if argv is None:
                argv, _ = door_argv()
            res = subprocess.run(
                argv,
                input=json.dumps(door_item(item)),
                capture_output=True,
                text=True,
                timeout=DOOR_TIMEOUT,
            )
            got = (
                json.loads(res.stdout.strip().splitlines()[-1])
                if res.stdout.strip()
                else {}
            )
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            errors.failed(
                f"filing {item['fingerprint']} failed ({exc.__class__.__name__})"
            )
            continue
        rid = got.get("id") if isinstance(got, dict) else None
        if res.returncode != 0 or not rid:
            why = (got.get("reason") if isinstance(got, dict) else None) or res.stderr
            errors.failed(
                f"filing {item['fingerprint']} failed: {one_line(str(why))[:160]}"
            )
            continue
        item["filed"] = rid
        filed[item["fingerprint"]] = {
            "receipt": rid,
            "url": got.get("url") or "",
            "at": now,
        }


def utc_day(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).strftime("%Y-%m-%d")


def add_days(day: str, n: int) -> str:
    return (dt.date.fromisoformat(day) + dt.timedelta(days=n)).isoformat()


def valid_day(value: Any) -> str | None:
    try:
        return dt.date.fromisoformat(str(value)).isoformat()
    except ValueError:
        return None


def plan_days(
    last_day: str | None, yesterday: str
) -> tuple[list[str], dict[str, Any] | None]:
    """The days a run checks, oldest first: every day after `last_day` up to
    yesterday; with no `last_day`, yesterday only. A gap of more than
    MAX_BACKFILL_DAYS keeps the newest ones and returns the cut days as
    {from, to, days}."""
    if last_day is None:
        return [yesterday], None
    first = add_days(last_day, 1)
    if first > yesterday:
        return [], None
    count = (dt.date.fromisoformat(yesterday) - dt.date.fromisoformat(first)).days + 1
    cut = max(count - MAX_BACKFILL_DAYS, 0)
    days = [add_days(first, n) for n in range(cut, count)]
    gap = {"from": first, "to": add_days(first, cut - 1), "days": cut} if cut else None
    return days, gap


def check_day(
    args: argparse.Namespace,
    day: str,
    receipts: Receipts,
    errors: Errors,
    costs: list[float],
) -> tuple[int, list[dict[str, Any]]]:
    """One day's conversation count and its asks and promises, each with its
    receipt verdict. Raises when the chats cannot be read."""
    since, until = day_window(day)
    if args.chats:
        messages = chats_from_file(Path(args.chats), since, until)
    else:
        messages = chats_from_gateway(since, until)
    convs = conversations(messages)
    found: list[dict[str, Any]] = shape_items(messages, day)
    for conv in convs:
        found.extend(
            assess(conv, extract(conv, args.model, errors, costs), receipts, day)
        )
    return len(convs), found


def run(args: argparse.Namespace) -> int:
    now = int(args.now or time.time())
    state = Path(args.state)
    prev = read_json(state / "unrouted.json", {})
    marker = valid_day(prev.get("last_day"))
    gap = None
    if args.day:
        days = [args.day]
    else:
        days, gap = plan_days(marker, utc_day(now - 86400))
    if gap:
        log(
            f"{gap['days']} day(s) {gap['from']}..{gap['to']} are beyond the"
            f" {MAX_BACKFILL_DAYS}-day bound and are not checked"
        )
    if not days:
        if not args.no_file:
            write_json(state / "unrouted.json", {**prev, "ran_at": now})
        print(f"unrouted: nothing to check after {marker}")
        return 0
    # `last_day` moves over a day only when the day right after it was
    # processed cleanly; the cut days of a gap count as passed, and a first run
    # that fails starts from the day before its own.
    last = gap["to"] if gap else (marker or add_days(days[0], -1))
    errors = Errors()
    receipts = Receipts(args.receipt_file, errors)
    costs: list[float] = []
    dry_items: list[dict[str, Any]] = []
    total_convs = 0
    filed = {} if args.no_file else read_json(state / "filed.json", {})
    gaps = [  # a cut gap stays on the page for the state's window, from its note
        g
        for g in (prev.get("gaps") or [])
        if isinstance(g, dict)
        and isinstance(g.get("noted_at"), int)
        and g["noted_at"] > now - WINDOW_DAYS * 86400
    ]
    if gap and not args.no_file:
        gaps.append({**gap, "noted_at": now})
    reached = True
    for day in days:
        before = errors.retry
        try:
            convs, found = check_day(args, day, receipts, errors, costs)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            log(f"chats of {day} unreadable: {exc}")
            reached = False
            break  # nothing recorded for it: the dead-man shows the missed run
        unrouted = one_per_turn([i for i in found if not i["routed"]])
        total_convs += convs
        if args.no_file:
            dry_items.extend(found)
            continue
        file_unrouted(unrouted, filed, errors, now)
        write_json(state / "filed.json", filed)
        if errors.retry == before and last == add_days(day, -1):
            last = day
        cutoff = add_days(day, -(WINDOW_DAYS - 1))
        kept = [
            i
            for i in (prev.get("items") or [])
            if isinstance(i, dict)
            and cutoff <= str(i.get("day"))
            and i.get("day") != day
        ]
        prev = {
            "schema": SCHEMA,
            "ran_at": now,
            "day": day,
            "last_day": last,
            "model": args.model,
            "conversations": convs,
            "asks_and_promises": len(found),
            "routed": sum(1 for i in found if i["routed"]),
            "items": sorted(
                kept
                + [{k: v for k, v in i.items() if k != "routed"} for i in unrouted],
                key=lambda i: (str(i.get("day")), str(i.get("at"))),
            ),
            "gaps": gaps,
            "errors": list(errors),
        }
        write_json(state / "unrouted.json", prev)
        print(
            f"unrouted: {day}: {convs} conversation(s), {len(found)} ask(s)/promise(s),"
            f" {len(unrouted)} unrouted, {len(errors)} error(s) so far"
        )
    if args.no_file:
        print(
            json.dumps(
                {
                    "day": days[-1],
                    "days": days,
                    "gap": gap,
                    "model": args.model,
                    "conversations": total_convs,
                    "cost_usd": round(sum(costs), 4),
                    "items": dry_items,
                    "errors": list(errors),
                },
                indent=1,
            )
        )
    for e in errors:
        log(e)
    return 1 if errors or not reached else 0


def next_day(day: Any) -> str | None:
    """The day after `last_day`, the last day processed: the first day a
    stalled check has not checked, where the next run starts."""
    last = valid_day(day)
    return add_days(last, 1) if last else None


def check(args: argparse.Namespace) -> int:
    now = int(args.now or time.time())
    try:
        doc = read_json(Path(args.state) / "unrouted.json", None)
    except (OSError, ValueError):
        doc = None
    ran = doc.get("ran_at") if isinstance(doc, dict) else None
    if not isinstance(ran, int) or isinstance(ran, bool):
        print(json.dumps({"ran_at": None, "stale": True, "reason": "no run recorded"}))
        return 1
    age = (now - ran) / 3600
    stale = age > args.hours
    print(
        json.dumps(
            {
                "ran_at": ran,
                "day": doc.get("day"),
                "last_day": doc.get("last_day"),
                "missed_day": next_day(doc.get("last_day")) if stale else None,
                "age_hours": round(age, 1),
                "stale": stale,
                "unrouted": len(doc.get("items") or []),
                "errors": len(doc.get("errors") or []),
            }
        )
    )
    return 1 if stale else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--check", action="store_true", help="dead-man: exit 1 when stale")
    ap.add_argument("--hours", type=float, default=DEAD_HOURS)
    ap.add_argument("--day", help="UTC day YYYY-MM-DD (default: yesterday)")
    ap.add_argument("--state", default=DEFAULT_STATE)
    ap.add_argument("--receipt-file", action="append", default=[])
    ap.add_argument(
        "--model", default=os.environ.get("UNROUTED_MODEL") or DEFAULT_MODEL
    )
    ap.add_argument("--chats", help="read chats.mjs JSONL from this file")
    ap.add_argument(
        "--no-file", action="store_true", help="dry run: print, file nothing"
    )
    ap.add_argument("--now", type=int)
    args = ap.parse_args(argv)
    if args.day:
        try:
            dt.date.fromisoformat(args.day)
        except ValueError:
            log("--day must be YYYY-MM-DD")
            return 64
    return check(args) if args.check else run(args)


if __name__ == "__main__":
    sys.exit(main())
