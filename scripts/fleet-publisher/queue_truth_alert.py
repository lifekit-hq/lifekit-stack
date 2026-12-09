#!/usr/bin/env python3
"""Queue truth notice (issue 1020): warn the owner through notify-relay when
either count of the published `status_page.queue_truth` has been above zero
for a day.

Run by fleet-publisher.sh after each publish (installed as
lifekit-fleet-queue-truth-alert.py; README "Queue truth"). It reads the summary
the run just published and keeps one small state file
(--state, STATE_DIR/queue-truth-alert.json): for each side (`rows`, `issues`)
the epoch its count was first seen above zero, and when the last notice went.

  count above zero   the side's clock starts, or keeps running
  count zero         the side's clock stops
  side unread        the clock is left as it was: an unread source is never a
                     zero, and never a day more of offenders either

Once a clock has run DAY seconds and its side was read this run with a count
above zero, one `wait` envelope goes through notify-relay
(docs/message-format.md), then again each DAY while any clock still runs. When
both clocks stop, the next run of offenders waits a full day again.

notify-relay is internal to the compose network, so the envelope is POSTed from
inside its own container with `docker exec`, as scripts/ledger-persona/
drift-alert.py does; no port is published and no secret is read.
FLEET_NOTIFY_DOCKER overrides the docker binary (tests); empty, the clocks are
kept and no notice is sent. Writes only the state file; reads nothing but the
summary. A failure goes to stderr and exit 1, which the publisher logs.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

DAY = 86400
SIDES = ("rows", "issues")
POST_TIMEOUT = 60
NAMED = 10  # offenders named in the notice; the rest are counted
# Runs inside the notify-relay container (node, no curl): envelope on stdin.
POST_JS = (
    "let b='';"
    "process.stdin.on('data',d=>b+=d).on('end',async()=>{"
    "const r=await fetch('http://127.0.0.1:'+(process.env.NOTIFY_RELAY_PORT||8090)+'/notify',"
    "{method:'POST',headers:{'content-type':'application/json'},body:b});"
    "console.log(r.status+' '+await r.text());process.exit(r.ok?0:1)})"
)
WHAT = {
    "rows": "queued build rows with no ready issue and no hold",
    "issues": "ready issues with no open row",
}


def load(path: Path) -> dict[str, Any]:
    try:
        got = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def save(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".queue-truth-alert.")
    with os.fdopen(fd, "w") as fh:
        json.dump(state, fh)
    os.replace(tmp, path)


def step(
    state: dict[str, Any], section: dict[str, Any] | None, now: int
) -> tuple[dict[str, Any], list[str]]:
    """The next state, and the sides whose count has been above zero for a day
    when a notice is due (empty: no notice)."""
    since = {s: state.get(f"{s}_since") for s in SIDES}
    above = []
    for side in SIDES:
        got = (section or {}).get(side)
        if not isinstance(got, dict) or got.get("read") is not True:
            continue
        count = got.get("count")
        if isinstance(count, int) and count > 0:
            since[side] = since[side] if isinstance(since[side], int) else now
            above.append(side)
        else:
            since[side] = None
    notified = state.get("notified")
    if all(v is None for v in since.values()):
        notified = None
    due = [s for s in above if now - since[s] >= DAY]
    if due and isinstance(notified, int) and now - notified < DAY:
        due = []
    nxt = {f"{s}_since": since[s] for s in SIDES} | {"notified": notified}
    return nxt, due


def name(side: str, item: dict[str, Any]) -> str:
    if side == "rows":
        what = f"{item.get('home_id')}/{item.get('id')}"
        issue = f" ({item['issue']})" if item.get("issue") else ""
        return f"{what}{issue}: {item.get('reason')}"
    return f"{item.get('issue')}: {item.get('reason')}"


def envelope(
    section: dict[str, Any], due: list[str], state: dict[str, Any], now: int
) -> dict:
    counts, detail = [], []
    for side in SIDES:
        got = section.get(side) or {}
        if got.get("read") is not True or not got.get("count"):
            continue
        days = (now - state[f"{side}_since"]) // DAY if side in due else 0
        age = f" for {days} day{'s' if days != 1 else ''}" if days else ""
        counts.append(f"{got['count']} {WHAT[side]}{age}")
        offenders = got.get("offenders") or []
        detail.append(f"{WHAT[side]}:")
        detail += [f"- {name(side, o)}" for o in offenders[:NAMED]]
        if len(offenders) > NAMED:
            detail.append(f"- and {len(offenders) - NAMED} more")
    return {
        "level": "wait",
        "source": "fleet",
        "subject": "queue-truth",
        "headline": ("The queue and the ready issues disagree: " + "; ".join(counts))[
            :780
        ],
        "body": (
            "A queued build row should mean an open issue labelled ready, or carry "
            "its real wait as a hold; a ready issue should have an open row. The "
            "dashboard's queue truth section lists every offender."
        ),
        "detail": "\n".join(detail),
        "action": "hold, re-label or close each listed row or issue, or file its row",
    }


def post(env: dict, docker: str) -> None:
    """POST the envelope to notify-relay; raise RuntimeError on any refusal."""
    ps = subprocess.run(
        [
            docker,
            "ps",
            "-q",
            "--filter",
            "label=com.docker.compose.project=compose",
            "--filter",
            "label=com.docker.compose.service=notify-relay",
        ],
        capture_output=True,
        text=True,
        timeout=POST_TIMEOUT,
    )
    cid = ps.stdout.split()[0] if ps.returncode == 0 and ps.stdout.split() else ""
    if not cid:
        raise RuntimeError(
            "no running notify-relay container in compose project compose"
        )
    out = subprocess.run(
        [docker, "exec", "-i", cid, "node", "-e", POST_JS],
        input=json.dumps(env),
        capture_output=True,
        text=True,
        timeout=POST_TIMEOUT,
    )
    if out.returncode != 0:
        raise RuntimeError(
            f"notify-relay refused the envelope: {(out.stdout + out.stderr).strip()}"
        )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--summary", type=Path, required=True)
    ap.add_argument("--state", type=Path, required=True)
    ap.add_argument("--now", type=int, required=True)
    args = ap.parse_args(argv)
    try:
        summary = json.loads(args.summary.read_text())
    except (OSError, ValueError) as exc:
        print(
            f"queue truth: the summary is unreadable ({exc.__class__.__name__})",
            file=sys.stderr,
        )
        return 1
    page = summary.get("status_page") if isinstance(summary, dict) else None
    section = page.get("queue_truth") if isinstance(page, dict) else None
    if not isinstance(section, dict):
        return 0  # no section published this run: the clocks stay as they were
    old = load(args.state)
    state, due = step(old, section, args.now)
    docker = os.environ.get("FLEET_NOTIFY_DOCKER", "docker")
    if due and docker:
        try:
            post(envelope(section, due, state, args.now), docker)
        except (RuntimeError, subprocess.TimeoutExpired, OSError) as exc:
            print(f"queue truth: the notice was not delivered: {exc}", file=sys.stderr)
            save(
                args.state, state
            )  # the clocks still move; the notice retries next run
            return 1
        state["notified"] = args.now
    try:
        save(args.state, state)
    except OSError as exc:
        print(
            f"queue truth: the state is not saved ({exc.__class__.__name__})",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
