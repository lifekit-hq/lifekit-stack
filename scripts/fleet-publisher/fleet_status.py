#!/usr/bin/env python3
"""fleet-status - the living status page's sections, for fleet-publisher.sh.

Prints one fleet-status-page.v1 JSON object to stdout, which the publisher puts
in the merged summary as `status_page` (contract: README.md "Status page
sections"). Everything is read from structured sources, never from prose:

  records       each on-host home's backlog, whole, through the home's own
                bin/fm-tasks-axi.sh (`list`, then `show --full` for a row whose
                cells the list truncated)
  projects      the records grouped by their `repo`, one group per project
                whatever spelling (short name, owner/name, FLEET_PLAN_MAP alias;
                none: the "no project" group), open PRs per repo from `gh`
                (cached), plan links
  queue         the open queued records, and the 7-day throughput from the
                fleet-metrics daily rows
  intake        the shared job queue's depth (`jobq.py depth` in the gateway)
  intake_spool  hand-offs the intake door holds for retry (its spool in the
                gateway, read as `spool.mjs count` does): pending, oldest_epoch
  ops_spool     Tier 2 calls the ops door has spooled for the host drainer
                (FLEET_OPS_SPOOL_DIR): pending, oldest_epoch
  how_it_works  one owner page per workflow, linked only once it exists
  stalled       items whose state has not changed for their queue's threshold
                (fleet-stalled.json beside this script): GitHub issues of the
                registered projects, backlog items, jobq jobs, A2A threads,
                devclaw goals and tasks, items left in the Shape stage
                (shaping items, owner-ask issues without `ready`) past
                `shape.days`, and the intake index's open rows (waiting to be
                evaluated, parked past their recheck date, accepted but never
                shaped) past the `intake` rules
  clip_queue    one row per clip channel from the clip queue's own outputs
                (daily-check.json, egress.json, queue-run.json, events.jsonl
                and the channel state directories, read-only): waiting, oldest
                age, buffer days, state counts, 7-day event counts, egress,
                stalled
  items         one record per open finance item (FLEET_FINANCE_CMD), per
                needs-you decision (Kit's ledger), per open intake-index row
                (FLEET_INTAKE_INDEX), per waiting or running job
                (`jobq.py list --json` in the gateway), per open doc-door
                document (`door.py list --json` in the gateway) and per open
                devclaw goal or task (FLEET_DEVCLAW_CMD), each with the item
                envelope (owner, class, store, ref, and acceptance when the
                source has one)
  goal_outcomes per goal of the vault goals page (fleet-goals.json maps
                repos, stores and classes to goals), in its rank order, what
                landed in the last 7 days: merged PRs (home ledgers) by their
                issue's Done when, finished jobs' acceptance, published clips,
                finance decisions; `landed_count: 0` when nothing did
  problems      the three oldest stalled items by first-seen age, one brief line
  external_waits the open issues of the registered projects whose fix waits on
                someone outside the fleet (the intake door's `blocked-on:`
                envelope line, or a `github.external_labels` label): a state on
                the page, never a stalled row, a problem or a message
  box_dashboard the Grafana box dashboard ("Box at a glance") as a plain link
                for the page header (FLEET_GRAFANA_URL); the host and quota
                series are drawn there, not on the page

Usage: fleet_status.py --home <id>=<path> [--home ...] --now <epoch>
         --state-dir <dir> [--daily <jsonl> ...]

Env: TASKS_AXI (absolute tasks-axi; its directory goes on PATH so the home's
wrapper finds it and node), CREDENTIAL_RE (a record whose text matches it is
withheld), FLEET_GH (default gh; empty skips open PRs), FLEET_PR_TTL (seconds,
default 600), FLEET_VAULT (default /srv/memory), FLEET_PLAN_MAP ("<repo>=<vault
project> ..." where the names differ), FLEET_INTAKE_CMD (overrides the gateway
`docker exec`; empty skips intake), FLEET_JOBS_CMD (the same for the job envelopes
the stalled check and the items read, `jobq.py list --json`; empty skips them, unset skips them too when
FLEET_INTAKE_CMD is set), FLEET_INTAKE_SPOOL_CMD (the same for the intake
door's spool count; empty skips it, unset skips it too when FLEET_INTAKE_CMD is
set), FLEET_OPS_SPOOL_DIR (the ops door's escalation spool on the host; unset or
empty: not read),
FLEET_A2A_CMD (prints the open A2A threads as JSON, a2a_threads.py; unset:
intentionally unread),
FLEET_FINANCE_CMD (prints finance's open items as JSON; unset: not read),
FLEET_DEVCLAW_CMD (prints `devclaw tasks --json`; unset: not read),
FLEET_MEASURES_CMD (prints the decision measures as JSON, decision_measures.py;
unset: decision_measures is `read: false`),
FLEET_NEEDS_YOU_LEDGER (Kit's needs-you/open.json; unset: not read),
FLEET_SCOUT_STATE (the scout's state dir, `candidates/<date>.txt` inside; unset:
the scout is not read),
FLEET_SCOUT_JUDGE (the firstmate home that judges the scout's candidates, its
`data/scout/judged.tsv` and `data/scout/digest/<day>.md`; unset: judging is not
read),
FLEET_KIT_HELD_CMD (prints the held fleet tasks in Kit's daily notes that have
no shaping item, as JSON - `kit_held.py check`; unset: not read),
FLEET_UNROUTED_STATE (the daily unrouted check's unrouted.json - the owner asks
and agent promises with no receipt, and the check's last run for its dead-man;
unset: not read),
FLEET_DOC_DOOR_CMD (the same for doc-door's open documents, `door.py list
--json`; empty skips them, unset skips them too when FLEET_INTAKE_CMD is set),
FLEET_INTAKE_INDEX (the intake index.md, written by skills/video-eval; unset: not
read),
FLEET_INSTALLED_PROM (the release gauge's lifekit_installed.prom, which says
per installed component whether it is behind main; unset: not read),
FLEET_DEPLOY_STATE (the deploy's deploy-state.json, which says how the last
deploy ended - ok, needs-host-step or failed; unset: not read),
FLEET_LEARNHARNESS_SYNCED (learnharness-sync's .synced-at, the UTC time of its
last pull from the PC that succeeded; unset: not read),
FLEET_STALLED_CONFIG (the thresholds file, else fleet-stalled.json beside this
script), FLEET_GOALS_CONFIG (the goal map, else fleet-goals.json beside this
script), FLEET_GRAFANA_URL (Grafana's root URL, the box dashboard link's base;
unset or empty: box_dashboard is null), OPENCLAW_GATEWAY_WORKDIR (the deploy checkout's compose dir that picks
the production gateway for the `docker exec` reads, default
/srv/lifekit-stack/compose/openclaw). The clip queue is read from clip's default ~/clip-data/queue; a
missing directory or input file is named in the clip source's reason, not in
`errors`. A source that fails empties its own part
and adds a line to `errors`; the helper itself only fails on bad arguments.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shlex
import subprocess
import sys
import time
import zoneinfo
from pathlib import Path
from typing import Any

SCHEMA = "fleet-status-page.v1"
NO_PROJECT = "no project"
TOP_QUEUE = 10
THROUGHPUT_DAYS = 7
LIST_LIMIT = 1000
PR_BUDGET = 15
SHOW_BUDGET = 20
RUN_BUDGET = 40  # seconds a run may spend before the goal PR reads start no more
LIST_FIELDS = (
    "held,hold_kind,hold_until,hold_reason,priority,closed,links,blocked,created"
)
ISSUE_LIMIT = 200
# The intake door's envelope block at the top of an issue it filed
# (compose/openclaw-gateway/plugins/intake-door/door.js), and its line naming
# who outside the fleet the fix waits on.
ENVELOPE_BLOCK_RE = re.compile(r"```intake-envelope\r?\n(.*?)```", re.S)
BLOCKED_ON_RE = re.compile(r"^blocked-on:[ \t]*(\S.*)$", re.M)
TITLE_CUT = 160
STATUS_AT_RE = re.compile(r"\[at=(\d+)\]")
STATUS_TAIL = 65536
A2A_CLOSED = ("completed", "failed", "canceled", "rejected")
# The id of an ops-door Tier 2 call (drain-escalations.py's own pattern).
OPS_CALL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,120}$")
STALLED_CONFIG = ("fleet-stalled.json", "lifekit-fleet-stalled.json")
DECISIONS_CONFIG = ("fleet-decisions.json", "lifekit-fleet-decisions.json")
DECISION_FILE_RE = re.compile(r"^(\d{4})-.+\.md$")
ITEM_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[0-9]+$")
TRUNCATED = "\n... (truncated, "
TOON_TABLE_RE = re.compile(r"^tasks\[\d+\]\{([^}]*)\}:$")
TOON_FIELD_RE = re.compile(r"^  ([a-z_]+): (.*)$")
PR_LINK_RE = re.compile(r"pr:(https://github\.com/[^\s,;\"]+)")
ISSUE_LINK_RE = re.compile(
    r"https://github\.com/([^/\s,;\"]+/[^/\s,;\"]+)/issues/([0-9]+)"
)
GITHUB_REMOTE_RE = re.compile(
    r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
    r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)
SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
# Who restarts a hold, by its hold kind: the captain answers a call, the
# outside world ends an external wait, and firstmate's own parked holds (and
# any kind it does not know) restart on its date.
HOLD_OWNER = {"captain": "captain", "external": "external"}
# The production gateway, as scripts/lib/openclaw-gateway.sh finds it (issue
# 716): the image carries the project and service labels itself, so any
# `docker run` of it (a canary, a rehearsal) matches those two. Only the
# container compose started from the deploy checkout also has these.
GATEWAY_LABELS = (
    "label=com.docker.compose.project=openclaw",
    "label=com.docker.compose.service=openclaw-gateway",
    "label=com.docker.compose.oneoff=False",
    "label=com.docker.compose.project.working_dir="
    + os.environ.get("OPENCLAW_GATEWAY_WORKDIR", "/srv/lifekit-stack/compose/openclaw"),
)
GATEWAY_JOBQ = "/home/node/.openclaw/skills/job-queue/jobq.py"
# doc-door runs as the reader agent (scripts/ensure-doc-door.sh); its state is the
# gateway's ~/.life-state/doc-door, readable only inside the container.
GATEWAY_DOOR = "/home/node/.openclaw/agents/reader/workspace/skills/doc-door/door.py"
# The workflows the page explains, each by its vault owner page. A page missing
# from the vault leaves the link out and lists it under `follow_ups`.
WORKFLOWS = (
    ("intake", "Reel and video intake", "system/workflows/intake.md"),
    (
        "queue-to-merge",
        "A task from queue to merge",
        "system/workflows/queue-to-merge.md",
    ),
)
# Repo spellings whose vault project is not their own name; FLEET_PLAN_MAP adds
# to and overrides these.
PLAN_MAP = {"vault": "memory"}
# The Grafana box dashboard the page header links to: it draws the host and
# quota series, so the page does not (its uid is fixed in
# compose/observability/grafana/provisioning/dashboards/lifekit/box.json).
BOX_DASHBOARD_UID = "lifekit-box"
BOX_DASHBOARD_TITLE = "Box at a glance"
GRAFANA_URL_RE = re.compile(r"https://[^\s?#]+")


def run(cmd: list[str], *, env: dict[str, str] | None = None, timeout: int = 20) -> str:
    return subprocess.run(
        cmd, env=env, capture_output=True, text=True, timeout=timeout, check=True
    ).stdout


# --- backlog records -----------------------------------------------------------


def toon_value(raw: str) -> str | None:
    """One TOON scalar as tasks-axi prints it: quoted JSON string, or bare; "-" is none."""
    raw = raw.strip()
    if raw.startswith('"'):
        raw = json.loads(raw)
    return None if raw in ("", "-") else raw


def split_row(line: str) -> list[str]:
    cells, cell, quoted, escaped = [], "", False, False
    for ch in line.strip():
        if escaped:
            cell, escaped = cell + ch, False
        elif ch == "\\" and quoted:
            cell, escaped = cell + ch, True
        elif ch == '"':
            cell, quoted = cell + ch, not quoted
        elif ch == "," and not quoted:
            cells.append(cell)
            cell = ""
        else:
            cell += ch
    cells.append(cell)
    return cells


def toon_rows(out: str) -> list[tuple[str, dict[str, str | None]]]:
    """(raw line, row) for each row of the `tasks[N]{cols}:` table `list` prints."""
    lines = out.splitlines()
    for at, line in enumerate(lines):
        if m := TOON_TABLE_RE.match(line):
            columns = m.group(1).split(",")
            break
    else:
        return []  # `list` prints no table when nothing matches
    rows = []
    for line in lines[at + 1 :]:
        if not line.startswith("  "):
            break
        cells = split_row(line)
        if len(cells) == len(columns):
            rows.append((line, dict(zip(columns, map(toon_value, cells)))))
    return rows


def toon_fields(out: str) -> dict[str, str | None]:
    """The `key: value` lines `tasks-axi show` prints under `task:`."""
    return {
        m.group(1): toon_value(m.group(2))
        for m in map(TOON_FIELD_RE.match, out.splitlines())
        if m
    }


def as_int(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def record(home_id: str, row: dict[str, str | None]) -> dict[str, Any]:
    held = row.get("held") == "yes"
    state = row.get("state")
    links = row.get("links") or ""
    pr = PR_LINK_RE.search(links)
    item: dict[str, Any] = {
        "id": row.get("id"),
        "home_id": home_id,
        "title": row.get("title"),
        "state": "held" if held and state == "queued" else state,
        "repo": row.get("repo"),
        "kind": row.get("kind"),
        "priority": as_int(row.get("priority")),
        "blocked": row.get("blocked") == "yes",
        "closed": row.get("closed"),
        "pr_url": pr.group(1) if pr else None,
        "issues": [f"{repo}#{n}" for repo, n in ISSUE_LINK_RE.findall(links)],
        "hold": None,
        "created": row.get("created"),
        "stalled": None,
    }
    if held:
        kind = row.get("hold_kind")
        item["hold"] = {
            "kind": kind,
            "owner": HOLD_OWNER.get(kind or "", "firstmate"),
            "until": row.get("hold_until"),
            "reason": row.get("hold_reason"),
        }
    return item


def read_records(
    home_id: str,
    home: str,
    tasks_axi: str,
    cache: dict[str, Any],
    now: int,
    errors: list[str],
    deadline: float,
    old_done: list[dict[str, Any]] | None = None,
    capped: set[str] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """The home's open backlog, whole, and the records done within the throughput
    window, with the count of cut rows left unresolved. The rows done before
    the window go to `old_done` when it is given, as listed (queue truth needs
    every done row's issue, never its full text); the home goes to `capped`
    when it is given and the list hit LIST_LIMIT. A row whose cells the
    list truncated is read again with `show --full`, unless the cache holds the
    same row already resolved (titles rarely change, and each show costs a node
    start), and only until `deadline`: a cut row past it, or whose show fails,
    keeps the list's cells and is not cached."""
    wrapper = Path(home) / "bin/fm-tasks-axi.sh"
    if not os.access(wrapper, os.X_OK):
        raise OSError("no bin/fm-tasks-axi.sh")
    env = {**os.environ, "FM_HOME": home}
    if tasks_axi:
        env["PATH"] = f"{os.path.dirname(tasks_axi)}:{env.get('PATH', '')}"

    def axi(*args: str, timeout: int = 30) -> str:
        return run([str(wrapper), *args], env=env, timeout=timeout)

    rows = toon_rows(axi("list", "--limit", str(LIST_LIMIT), "--fields", LIST_FIELDS))
    if len(rows) >= LIST_LIMIT:
        if capped is not None:
            capped.add(home_id)
        errors.append(
            f"{home_id}: backlog list hit its {LIST_LIMIT}-row limit; records may be missing"
        )
    since = (
        (
            dt.datetime.fromtimestamp(now, dt.timezone.utc)
            - dt.timedelta(days=THROUGHPUT_DAYS)
        )
        .date()
        .isoformat()
    )
    records = []
    unresolved = 0
    for line, row in rows:
        if not row.get("id"):
            continue
        if row.get("state") == "done" and (row.get("closed") or "")[:10] < since:
            if old_done is not None:
                old_done.append(record(home_id, row))
            continue
        key = f"{home_id}\t{row['id']}"
        if any(TRUNCATED in (v or "") for v in row.values()):
            hit = cache.get(key)
            left = deadline - time.monotonic()
            if isinstance(hit, dict) and hit.get("line") == line:
                full = hit.get("fields") or {}
            elif left < 1:
                unresolved += 1
                records.append(record(home_id, row))
                continue
            else:
                try:
                    out = axi(
                        "show", str(row["id"]), "--full", timeout=min(30, int(left))
                    )
                except (OSError, subprocess.SubprocessError):
                    unresolved += 1
                    records.append(record(home_id, row))
                    continue
                shown = toon_fields(out)
                full = {
                    k: shown[k]
                    for k, v in row.items()
                    if TRUNCATED in (v or "") and shown.get(k) is not None
                }
            cache[key] = {"line": line, "fields": full}
            row = {**row, **full}
        records.append(record(home_id, row))
    return records, unresolved


# --- projects --------------------------------------------------------------------


def github_slug(remote: str) -> str | None:
    m = GITHUB_REMOTE_RE.match(remote.strip())
    return m.group(1) if m else None


def repo_slug(repo: str, homes: list[tuple[str, str]]) -> str | None:
    """A record's repo as owner/name: as written when it is one, else the origin
    of the first home's projects/<repo> clone."""
    if SLUG_RE.match(repo):
        return repo
    for _, home in homes:
        clone = Path(home) / "projects" / repo
        if not clone.is_dir():
            continue
        try:
            remote = run(
                ["git", "-C", str(clone), "remote", "get-url", "origin"], timeout=5
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if slug := github_slug(remote):
            return slug
    return None


def open_prs(
    slugs: set[str],
    cache: dict[str, Any],
    now: int,
    errors: list[str],
    later: set[str] | frozenset[str] = frozenset(),
) -> None:
    """Refresh cache[slug] = {count, as_of, issues, issues_as_of} for slugs
    whose issues were read longer than FLEET_PR_TTL ago (or never), within
    PR_BUDGET seconds in all, `slugs` first and then `later`: the open PR
    count, then the open issues the stalled check ages. A failed or skipped
    refresh keeps the last count and issues, so one bad minute never blanks a
    row; `issues_as_of` is when the issues were last read, so a reader can tell
    a kept list from a current one (`current_issues`). A slug only `later`
    names whose refresh failed (`failed_at`) is not tried again for
    FLEET_PR_TTL, so a repo that never reads does not spend the budget each
    minute."""
    gh = os.environ.get("FLEET_GH", "gh")
    if not gh:
        return
    ttl = int(os.environ.get("FLEET_PR_TTL") or 600)
    deadline = time.monotonic() + PR_BUDGET
    for slug in [*sorted(slugs), *sorted(later - slugs)]:
        hit = cache.get(slug)
        if (
            isinstance(hit, dict)
            and "issues" in hit
            and all("created" in i and "blocked_on" in i for i in hit["issues"])
            and now - int(hit.get("issues_as_of") or 0) < ttl
        ) or (
            slug not in slugs
            and isinstance(hit, dict)
            and now - int(hit.get("failed_at") or 0) < ttl
        ):
            continue
        left = deadline - time.monotonic()
        if left < 1:
            errors.append("open PRs not refreshed: the time budget ran out")
            return
        kept = hit if isinstance(hit, dict) else {}
        try:
            out = run(
                [
                    gh,
                    "pr",
                    "list",
                    "-R",
                    slug,
                    "--state",
                    "open",
                    "--limit",
                    "200",
                    "--json",
                    "number",
                ],
                timeout=min(20, int(left)),
            )
            cache[slug] = {**kept, "count": len(json.loads(out)), "as_of": now}
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
            errors.append(f"open PRs of {slug} unreadable ({exc.__class__.__name__})")
            cache[slug] = {**kept, "failed_at": now}
            continue
        left = deadline - time.monotonic()
        if left < 1:
            errors.append("open issues not refreshed: the time budget ran out")
            return
        try:
            out = run(
                [
                    gh,
                    "issue",
                    "list",
                    "-R",
                    slug,
                    "--state",
                    "open",
                    "--limit",
                    str(ISSUE_LIMIT),
                    "--json",
                    "number,title,url,createdAt,updatedAt,labels,body",
                ],
                timeout=min(20, int(left)),
            )
            listed = json.loads(out)
            cache[slug]["issues"] = [i for i in map(slim_issue, listed) if i]
            cache[slug]["issues_as_of"] = now
            cache[slug].pop("failed_at", None)
            if len(listed) >= ISSUE_LIMIT:
                errors.append(
                    f"open issues of {slug} hit the {ISSUE_LIMIT}-issue limit; some are not aged"
                )
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
            errors.append(
                f"open issues of {slug} unreadable ({exc.__class__.__name__})"
            )
            cache[slug]["failed_at"] = now


def current_issues(hit: Any, now: int) -> list[dict[str, Any]] | None:
    """A project's cached open issues, or None when none were read or the last
    read is older than twice FLEET_PR_TTL (its refreshes failed or were skipped
    since): a kept list is not a current read."""
    ttl = int(os.environ.get("FLEET_PR_TTL") or 600)
    if not isinstance(hit, dict) or not isinstance(hit.get("issues"), list):
        return None
    if now - int(hit.get("issues_as_of") or 0) > 2 * ttl:
        return None
    return hit["issues"]


def issues_unread(missing: list[str], capped: list[str]) -> str | None:
    """Why the open issues of the registered projects are not all read: a
    project whose list was not read, or whose list hit ISSUE_LIMIT (the oldest
    are the ones dropped, so neither a count nor an oldest age is whole)."""
    parts = []
    if missing:
        parts.append(f"issues not read for {', '.join(missing)}")
    if capped:
        parts.append(
            f"open issues of {', '.join(capped)} hit the {ISSUE_LIMIT}-issue limit"
        )
    return "; ".join(parts) or None


def slim_issue(raw: Any) -> dict[str, Any] | None:
    """The fields of one `gh issue list` row the stalled check needs; None for a
    row without a number and an update time. The body is read only for its
    `blocked-on:` envelope line and is not kept."""
    if not isinstance(raw, dict):
        return None
    when = parse_time(raw.get("updatedAt"))
    if not isinstance(raw.get("number"), int) or when is None:
        return None
    labels = raw.get("labels") or []
    return {
        "number": raw["number"],
        "title": one_line(raw.get("title"), TITLE_CUT),
        "url": raw.get("url") if isinstance(raw.get("url"), str) else None,
        "updated": when,
        "created": parse_time(raw.get("createdAt")),
        "blocked_on": blocked_on(raw.get("body")),
        "labels": [
            str(label["name"]).lower()
            for label in labels
            if isinstance(label, dict) and label.get("name")
        ],
    }


def blocked_on(body: Any) -> str | None:
    """Who outside the fleet the issue's fix waits on, from the `blocked-on:`
    line of the intake door's envelope block; None when it names nobody."""
    block = ENVELOPE_BLOCK_RE.search(body) if isinstance(body, str) else None
    found = BLOCKED_ON_RE.search(block.group(1)) if block else None
    return one_line(found.group(1), TITLE_CUT) if found else None


def waits_outside(issue: dict[str, Any], cfg: dict[str, Any] | None) -> bool:
    """An open issue whose fix waits on someone outside the fleet: the intake
    door recorded on whom, or it carries one of `github.external_labels`."""
    if issue.get("blocked_on"):
        return True
    marks = (cfg or {}).get("github", {}).get("external_labels", [])
    return any(m.lower() in issue["labels"] for m in marks)


def external_waits(
    slugs: set[str], pr_cache: dict[str, Any], cfg: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """The open issues waiting outside the fleet, oldest first: an externally
    blocked item is a state on the page, never a stalled row or a message."""
    waits = []
    for slug in sorted(slugs):
        hit = pr_cache.get(slug)
        issues = hit.get("issues") if isinstance(hit, dict) else None
        for issue in issues if isinstance(issues, list) else []:
            if not waits_outside(issue, cfg):
                continue
            waits.append(
                {
                    "id": f"{slug}#{issue['number']}",
                    "github": slug,
                    "title": issue["title"],
                    "url": issue["url"],
                    "blocked_on": issue.get("blocked_on"),
                    "since": issue.get("created"),
                }
            )
    return sorted(waits, key=lambda w: (w["since"] is None, w["since"] or 0, w["id"]))


def parse_time(value: Any) -> int | None:
    """An epoch from a number or an ISO 8601 time, else None."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    if isinstance(value, str) and value:
        try:
            when = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=dt.timezone.utc)
        return int(when.timestamp())
    return None


def one_line(value: Any, cut: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text if len(text) <= cut else text[: cut - 1] + "…"


def vault_page_url(vault: Path, page: str) -> str | None:
    """The vault page's GitHub URL, when the page exists and the vault's origin
    is on GitHub."""
    if not (vault / page).is_file():
        return None
    try:
        remote = run(
            ["git", "-C", str(vault), "remote", "get-url", "origin"], timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return None
    slug = github_slug(remote)
    return f"https://github.com/{slug}/blob/HEAD/{page}" if slug else None


def box_dashboard() -> dict[str, Any] | None:
    """The page header's link to the Grafana box dashboard, from Grafana's root
    URL (FLEET_GRAFANA_URL); None when it is unset, empty or not an https URL."""
    root = os.environ.get("FLEET_GRAFANA_URL", "")
    if not GRAFANA_URL_RE.fullmatch(root):
        return None
    return {
        "title": BOX_DASHBOARD_TITLE,
        "link": f"{root.rstrip('/')}/d/{BOX_DASHBOARD_UID}",
    }


def plan_map() -> dict[str, str]:
    pairs = (
        p.split("=", 1)
        for p in os.environ.get("FLEET_PLAN_MAP", "").split()
        if "=" in p
    )
    return PLAN_MAP | {repo: project for repo, project in pairs if repo and project}


def canonical_repos(
    repos: list[str], slugs: dict[str, str | None], mapped: dict[str, str]
) -> dict[str, str]:
    """Each spelling of a repo -> the one spelling its row is published under.

    A project is its name (the repo part of owner/name, or the short name as
    written), or the FLEET_PLAN_MAP entry when the repo has one - so `x`,
    `owner/x` and a mapped alias of either are one project. Two known slugs that
    differ (owner/x, other/x) stay apart; a spelling with no slug joins the
    project's only slug. The row is named by its owner/name spelling when one
    exists, else its alphabetically first short name."""
    keys: dict[str, tuple[str, str | None]] = {
        repo: (mapped.get(repo, repo.rsplit("/", 1)[-1]), slugs.get(repo))
        for repo in repos
    }
    for project in {k[0] for k in keys.values()}:
        known = {k[1] for k in keys.values() if k[0] == project and k[1]}
        if len(known) == 1:
            (only,) = known
            keys = {r: (p, only if p == project else s) for r, (p, s) in keys.items()}
    best: dict[tuple[str, str | None], str] = {}
    for repo in sorted(repos):
        key = keys[repo]
        held = best.get(key)
        if held is None or ("/" in repo) > ("/" in held):
            best[key] = repo
    return {repo: best[keys[repo]] for repo in repos}


def projects(
    records: list[dict[str, Any]],
    homes: list[tuple[str, str]],
    pr_cache: dict[str, Any],
    now: int,
    errors: list[str],
    old_done: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """One row per project of `records`, and beside them `{repo, github}` for
    each repo only `old_done` names that resolves to a slug: it gets no row,
    but its open issues are refreshed after the rows' own, for queue truth."""
    spellings = sorted({r["repo"] for r in records if r["repo"]})
    spelt = {repo: repo_slug(repo, homes) for repo in spellings}
    mapped = plan_map()
    canon = canonical_repos(spellings, spelt, mapped)
    groups: dict[str | None, list[dict[str, Any]]] = {}
    for r in records:
        groups.setdefault(canon.get(r["repo"]), []).append(r)
    slugs: dict[str, str | None] = {
        repo: next((spelt[s] for s in spellings if canon[s] == repo and spelt[s]), None)
        for repo in groups
        if repo
    }
    old = {
        repo: slug
        for repo in sorted({r["repo"] for r in old_done if r["repo"]} - set(spellings))
        if (slug := repo_slug(repo, homes))
    }
    open_prs({s for s in slugs.values() if s}, pr_cache, now, errors, set(old.values()))
    vault = Path(os.environ.get("FLEET_VAULT") or "/srv/memory")
    rows = []
    for repo, items in groups.items():
        done = [r for r in items if r["state"] == "done" and r["closed"]]
        last = max(done, key=lambda r: r["closed"], default=None)
        slug = slugs.get(repo) if repo else None
        prs = pr_cache.get(slug) if slug else None
        project = mapped.get(repo or "", (repo or "").rsplit("/", 1)[-1])
        rows.append(
            {
                "repo": repo,
                "name": repo or NO_PROJECT,
                "github": slug,
                "in_flight": sum(r["state"] == "in_flight" for r in items),
                "queued": sum(r["state"] == "queued" for r in items),
                "held": sum(r["state"] == "held" for r in items),
                "held_external": held_external(items),
                "last_landed": None
                if last is None
                else {
                    k: last[k] for k in ("id", "home_id", "title", "closed", "pr_url")
                },
                "open_prs": prs.get("count") if isinstance(prs, dict) else None,
                "open_prs_as_of": prs.get("as_of") if isinstance(prs, dict) else None,
                "plan_url": vault_page_url(vault, f"projects/{project}/plan.md")
                if repo
                else None,
            }
        )
    # Busiest first; "no project" last, so a missing repo stays visible but apart.
    rows.sort(
        key=lambda p: (p["repo"] is None, -(p["in_flight"] + p["queued"]), p["name"])
    )
    return rows, [{"repo": repo, "github": slug} for repo, slug in old.items()]


# --- queue, intake ---------------------------------------------------------------


def daily_rows(paths: list[str]) -> dict[tuple[str, str], dict[str, Any]]:
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    for path in paths:
        try:
            lines = Path(path).read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and isinstance(row.get("date"), str):
                rows[(row["date"], str(row.get("home")))] = row
    return rows


def throughput(paths: list[str], now: int) -> dict[str, Any]:
    """Merged PRs and runs over the THROUGHPUT_DAYS whole UTC days before today."""
    today = dt.datetime.fromtimestamp(now, dt.timezone.utc).date()
    first = today - dt.timedelta(days=THROUGHPUT_DAYS)
    window = [
        r
        for (date, _), r in daily_rows(paths).items()
        if first.isoformat() <= date < today.isoformat()
    ]

    def total(key: str) -> int:
        return sum(r[key] for r in window if isinstance(r.get(key), int))

    return {
        "days": THROUGHPUT_DAYS,
        "from": first.isoformat(),
        "to": (today - dt.timedelta(days=1)).isoformat(),
        "days_with_data": len({r["date"] for r in window}),
        "merged_prs": total("merged_prs"),
        "runs": total("runs"),
    }


def held_external(records: list[dict[str, Any]]) -> int:
    """The held records waiting on the outside world: an externally blocked item
    is a state on the page, never a message to the owner."""
    return sum(
        r["state"] == "held" and (r["hold"] or {}).get("owner") == "external"
        for r in records
    )


def queue(records: list[dict[str, Any]], paths: list[str], now: int) -> dict[str, Any]:
    open_ = [r for r in records if r["state"] == "queued"]
    # The backlog's own order within a priority; unprioritised work last.
    ranked = sorted(
        enumerate(open_),
        key=lambda e: (e[1]["priority"] is None, e[1]["priority"] or 0, e[0]),
    )
    return {
        "count": len(open_),
        "held": sum(r["state"] == "held" for r in records),
        "held_external": held_external(records),
        "top": [
            {
                k: r[k]
                for k in (
                    "id",
                    "home_id",
                    "title",
                    "repo",
                    "priority",
                    "blocked",
                    "stalled",
                )
            }
            for _, r in ranked[:TOP_QUEUE]
        ],
        "throughput": throughput(paths, now),
    }


def gateway() -> str:
    """The production gateway's container id; more than one match is refused,
    never guessed between."""
    found = run(
        ["docker", "ps", "-q", *(a for f in GATEWAY_LABELS for a in ("--filter", f))],
        timeout=10,
    ).split()
    if not found:
        raise OSError("no running openclaw-gateway container")
    if len(found) > 1:
        raise OSError("more than one openclaw-gateway container")
    return found[0]


def intake() -> dict[str, Any]:
    cmd = os.environ.get("FLEET_INTAKE_CMD")
    if cmd is None:
        argv = ["docker", "exec", gateway(), "python3", GATEWAY_JOBQ, "depth"]
    else:
        argv = shlex.split(cmd)
    doc = json.loads(run(argv, timeout=15))
    keys = ("waiting", "running", "done_24h", "failed_24h")
    if not isinstance(doc, dict) or not all(
        isinstance(doc.get(k), int) and doc[k] >= 0 for k in keys
    ):
        raise ValueError("not a jobq depth document")
    return {k: doc[k] for k in keys}


def spool_cmd() -> list[str] | None:
    """FLEET_INTAKE_SPOOL_CMD as argv; [] for the gateway default; None to skip.
    Unset, it is the default only while FLEET_INTAKE_CMD is unset too, as for
    the job envelopes."""
    cmd = os.environ.get("FLEET_INTAKE_SPOOL_CMD")
    if cmd is None:
        return [] if "FLEET_INTAKE_CMD" not in os.environ else None
    return shlex.split(cmd) or None


# Reads the intake door's spool the way `spool.mjs count` does (door.js: one
# `*.json` per occurrence, its age from `spooled_at`, else the leading digits of
# the name) and adds the oldest occurrence's own fields, which `count` does not
# print. It runs in the gateway so the door's code stays as it is.
SPOOL_READER = r"""
import json, os, re
state = os.environ.get("OPENCLAW_STATE_DIR") or "/home/node/.openclaw"
d = os.environ.get("INTAKE_DOOR_SPOOL") or os.path.join(state, "intake-spool")
try:
    names = sorted(n for n in os.listdir(d) if n.endswith(".json"))
except OSError:
    names = []
oldest, at = None, None
for n in names:
    try:
        with open(os.path.join(d, n)) as f:
            doc = json.load(f)
    except (OSError, ValueError):
        doc = None
    if not isinstance(doc, dict):
        doc = {}
    lead = re.match(r"\d+", n)
    ms = doc.get("spooled_at") or (int(lead.group()) if lead else 0)
    ms = ms if isinstance(ms, (int, float)) and not isinstance(ms, bool) else 0
    epoch = int(ms // 1000)
    if epoch and (at is None or epoch < at):
        at = epoch
        item = doc.get("item") if isinstance(doc.get("item"), dict) else {}
        key = doc.get("key") or (n.split("-")[1] if n.count("-") >= 2 else None)
        oldest = {"key": key, "project": item.get("project"),
                  "attempts": doc.get("attempts"), "last_reason": doc.get("last_reason")}
print(json.dumps({"schema": "intake-spool-count.v1", "pending": len(names),
                  "oldest_epoch": at, "oldest": oldest}))
"""


def intake_spool(argv: list[str]) -> dict[str, Any]:
    """The intake door's spool: hand-offs that failed and wait for the retry
    (docs/runbook.md, "Intake door"). `pending` and `oldest_epoch` are the page
    field; `oldest` (the oldest occurrence's key, project, attempts and last
    reason; absent or null when the reader gives none) feeds the stalled row."""
    if not argv:
        argv = ["docker", "exec", gateway(), "python3", "-c", SPOOL_READER]
    doc = json.loads(run(argv, timeout=15))
    if not isinstance(doc, dict) or doc.get("schema") != "intake-spool-count.v1":
        raise ValueError("not an intake spool count")
    pending, oldest = doc.get("pending"), doc.get("oldest_epoch")
    if not isinstance(pending, int) or pending < 0:
        raise ValueError("not an intake spool count")
    if oldest is not None and not (isinstance(oldest, int) and oldest > 0):
        raise ValueError("not an intake spool count")
    first = doc.get("oldest")
    if isinstance(first, dict):
        project = one_line(first.get("project"), 80)
        first = {
            **first,
            "title": f"intake hand-off for {project}" if project else "intake hand-off",
        }
    return {
        "pending": pending,
        "oldest_epoch": oldest,
        "oldest": first if isinstance(first, dict) else None,
    }


def spool_field(spool: dict[str, Any] | None) -> dict[str, Any] | None:
    """The page's field for a spool: how many wait and since when."""
    if spool is None:
        return None
    return {"pending": spool["pending"], "oldest_epoch": spool["oldest_epoch"]}


def ops_spool_dir() -> Path | None:
    value = os.environ.get("FLEET_OPS_SPOOL_DIR", "")
    return Path(value) if value else None


def ops_spool(errors: list[str]) -> dict[str, Any] | None:
    """The ops door's escalation spool, read from the host directory the
    receiver writes (`ops-repeat-<fingerprint>-<issue>.json`, one per Tier 2
    call; drain-escalations.py moves a filed one to `done/`). `oldest` is the
    longest-waiting call, its age the file's modification time. The drainer
    keeps no attempt count, so `attempts` is null; the one reason a file shows
    for not being filed is that the drainer would refuse it, as `malformed
    request`. None when unset or the directory is missing, or (with an `errors`
    line) when unreadable."""
    spool = ops_spool_dir()
    if spool is None or not spool.is_dir():  # unset, or the installer has not run
        return None
    try:
        found = sorted(p for p in spool.glob("*.json") if p.is_file())
        stamped = [(int(p.stat().st_mtime), p) for p in found]
    except OSError as exc:
        errors.append(f"ops spool unreadable ({exc.__class__.__name__})")
        return None
    stamped.sort(key=lambda t: (t[0], t[1].name))
    oldest = None
    if stamped:
        path = stamped[0][1]
        title, reason = path.stem, None
        try:
            call = json.loads(path.read_text())
            assert call["id"] == path.stem and OPS_CALL_ID_RE.match(call["id"])
            assert call["title"]
            title = call["title"]
        except (OSError, ValueError, KeyError, TypeError, AssertionError):
            reason = "malformed request"
        oldest = {
            "key": path.stem,
            "title": title,
            "attempts": None,
            "last_reason": reason,
        }
    return {
        "pending": len(stamped),
        "oldest_epoch": stamped[0][0] if stamped else None,
        "oldest": oldest,
    }


# --- stalled ---------------------------------------------------------------------
#
# One mechanical check, no model: an item whose state has not changed for its
# queue's threshold is stalled, and carries its owner. The thresholds are the
# fleet-stalled.json beside this script, the one source (the dashboard reads
# the result, never decides).


def stalled_config(errors: list[str]) -> dict[str, Any] | None:
    """The thresholds, or None (with an `errors` line) when the file is missing
    or malformed: nothing is then marked, never guessed."""
    here = Path(__file__).resolve().parent
    named = os.environ.get("FLEET_STALLED_CONFIG")
    paths = [Path(named)] if named else [here / n for n in STALLED_CONFIG]
    path = next((p for p in paths if p.is_file()), None)
    if path is None:
        errors.append("stalled thresholds not found: no item is marked stalled")
        return None
    try:
        cfg = json.loads(path.read_text())
        owners = cfg["owners"]
        github, backlog = cfg["github"], cfg["backlog"]
        jobq, a2a = cfg["jobq"], cfg["a2a"]
        numbers = (
            github["days"],
            backlog["hours"],
            jobq["waiting_hours"],
            a2a["idle_hours"],
        )
        assert isinstance(owners, list) and owners
        assert all(isinstance(o, str) and o for o in owners)
        assert "firstmate" in owners and github["default_owner"] in owners
        assert all(
            isinstance(n, (int, float)) and not isinstance(n, bool) and n > 0
            for n in numbers
        )
        for key, fields in (
            ("clip", ("buffer_floor_days", "slot_window_hours")),
            ("scout", ("idle_hours",)),
            ("kit_held", ("hours",)),
            ("unrouted", ("hours",)),
            ("installed", ("behind_hours",)),
            ("deploy", ("hours",)),
            ("learnharness", ("hours",)),
            ("shape", ("days",)),
            ("doc_door", ("open_hours",)),
            ("needs_you", ("hours",)),
            ("finance", ("hours",)),
            ("devclaw", ("idle_hours",)),
            ("inbox", ("hours",)),
            ("cron", ("failed_runs", "late_hours")),
            ("intake_spool", ("hours",)),
            ("ops_spool", ("minutes",)),
        ):
            if key in cfg:  # optional: absent leaves that source unread
                block = cfg[key]
                assert all(
                    isinstance(block[f], (int, float))
                    and not isinstance(block[f], bool)
                    and block[f] > 0
                    for f in fields
                )
                assert block.get("owner", "firstmate") in owners
        if "judge_hours" in cfg.get("scout", {}):  # optional: absent, judging unread
            judge = cfg["scout"]["judge_hours"]
            assert isinstance(judge, (int, float)) and not isinstance(judge, bool)
            assert judge > 0
        for key in ("failed_hours", "running_hours", "pending_hours"):
            if key in cfg.get("clip", {}):  # optional: absent, that rule unread
                value = cfg["clip"][key]
                assert isinstance(value, (int, float)) and not isinstance(value, bool)
                assert value > 0
        if "shape" in cfg:
            shape = cfg["shape"]
            assert isinstance(shape.get("ready_label", "ready"), str)
            for key in ("ask_label_prefixes", "id_prefixes"):
                assert isinstance(shape.get(key, []), list)
                assert all(isinstance(v, str) and v for v in shape.get(key, []))
        if "intake" in cfg:
            check_intake_block(cfg["intake"], owners)
        assert isinstance(github["held_labels"], list)
        assert all(isinstance(v, str) and v for v in github.get("external_labels", []))
        assert isinstance(github["repo_owners"], dict)
        assert set(github["repo_owners"].values()) <= set(owners)
    except (OSError, ValueError, KeyError, TypeError, AssertionError):
        errors.append(f"stalled thresholds in {path.name} unreadable: nothing marked")
        return None
    return cfg


def stall(since: int, threshold: float, owner: str) -> dict[str, Any]:
    return {"since": int(since), "threshold": int(threshold), "owner": owner}


def last_status_epoch(home: str, rec_id: str) -> int | None:
    """The newest `[at=<epoch>]` in the task's status file under the home's
    state/, from the file's tail; None when it has none."""
    path = Path(home) / "state" / f"{rec_id}.status"
    if "/" in rec_id or not path.is_file():
        return None
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - STATUS_TAIL))
            tail = fh.read().decode("utf-8", "replace")
    except OSError:
        return None
    found = STATUS_AT_RE.findall(tail)
    return int(found[-1]) if found else None


def backlog_stalls(
    records: list[dict[str, Any]],
    homes: list[tuple[str, str]],
    cfg: dict[str, Any],
    now: int,
) -> list[dict[str, Any]]:
    """In-flight records with no status line (or, for one that has none yet,
    no creation) inside the threshold. A queued record has no worker to write
    a status line, so its wait is the queue's (the summary's `queue_runway`),
    never a silent row; held and done records keep their own buckets. Marks
    each record's `stalled` and returns the rows."""
    threshold = cfg["backlog"]["hours"] * 3600
    paths = dict(homes)
    rows = []
    for rec in records:
        if rec["state"] != "in_flight" or rec["home_id"] not in paths:
            continue
        created = parse_time(f"{rec['created']}T00:00:00Z") if rec["created"] else None
        seen = [
            t
            for t in (created, last_status_epoch(paths[rec["home_id"]], rec["id"]))
            if t is not None
        ]
        if not seen or now - max(seen) < threshold:
            continue
        rec["stalled"] = stall(max(seen), threshold, "firstmate")
        rows.append(
            {
                "source": "backlog",
                "id": rec["id"],
                "home_id": rec["home_id"],
                "title": rec["title"],
                "url": None,
                "reason": "no-status-line",
                **{k: rec["stalled"][k] for k in ("since", "threshold")},
                "owner": "firstmate",
            }
        )
    return rows


def issue_owner(slug: str, labels: list[str], cfg: dict[str, Any]) -> str:
    """The issue's class label (`ops` or `class:ops`) when it is an owner, else
    the repo's configured owner, else the default."""
    for label in labels:
        name = label.removeprefix("class:")
        if name in cfg["owners"]:
            return name
    return cfg["github"]["repo_owners"].get(slug) or cfg["github"]["default_owner"]


def issue_stalls(
    slugs: set[str], pr_cache: dict[str, Any], cfg: dict[str, Any], now: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Open, unheld issues of each registered project with no update inside the
    threshold, from the issues the open-PR refresh read (so within its budget).
    An issue waiting outside the fleet is an external wait, never a row."""
    gh = cfg["github"]
    threshold = gh["days"] * 86400
    held = {label.lower() for label in gh["held_labels"]}
    rows, missing = [], []
    for slug in sorted(slugs):
        hit = pr_cache.get(slug)
        issues = hit.get("issues") if isinstance(hit, dict) else None
        if not isinstance(issues, list):
            missing.append(slug)
            continue
        for issue in issues:
            if held & set(issue["labels"]) or now - issue["updated"] < threshold:
                continue
            if waits_outside(issue, cfg):
                continue
            if issue_in_shape(issue, cfg):  # the Shape clock ages it instead
                continue
            rows.append(
                {
                    "source": "issue",
                    "id": f"{slug}#{issue['number']}",
                    "home_id": None,
                    "title": issue["title"],
                    "url": issue["url"],
                    "reason": "no-update",
                    "since": issue["updated"],
                    "threshold": int(threshold),
                    "owner": issue_owner(slug, issue["labels"], cfg),
                }
            )
    if not os.environ.get("FLEET_GH", "gh"):
        source = {"read": False, "reason": "FLEET_GH is empty"}
    elif not slugs:
        source = {"read": False, "reason": "no registered project has a GitHub repo"}
    elif missing:
        source = {"read": False, "reason": f"issues not read for {', '.join(missing)}"}
    else:
        source = {"read": True, "reason": None}
    return rows, source


def jobs_cmd() -> list[str] | None:
    """FLEET_JOBS_CMD as argv; [] for the gateway default; None to skip. Unset, it
    is the default only while FLEET_INTAKE_CMD is unset too: an overridden intake
    command means the gateway is not the source here."""
    cmd = os.environ.get("FLEET_JOBS_CMD")
    if cmd is None:
        return [] if "FLEET_INTAKE_CMD" not in os.environ else None
    return shlex.split(cmd) or None


def read_jobs(errors: list[str]) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """The job queue's item envelopes, `jobq.py list --json` in the gateway
    (one per job: ids, states, times and the envelope, never a label, result or
    payload), read once for both the stalled check and the items. Returns (the
    document, the source's `{read, reason}`)."""
    argv = jobs_cmd()
    if argv is None:
        return None, {"read": False, "reason": "job queue skipped"}
    try:
        if not argv:
            argv = [
                "docker",
                "exec",
                gateway(),
                "python3",
                GATEWAY_JOBQ,
                "list",
                "--json",
            ]
        doc = json.loads(run(argv, timeout=15))
        assert isinstance(doc["jobs"], list) and isinstance(doc["max_attempts"], int)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AssertionError,
        subprocess.SubprocessError,
    ) as exc:
        errors.append(f"job queue unreadable ({exc.__class__.__name__})")
        return None, {"read": False, "reason": "job queue unreadable"}
    return doc, {"read": True, "reason": None}


def job_native(job: Any) -> str | None:
    """A listed job's own id in the queue (`ref`), or None for a malformed one."""
    if not isinstance(job, dict) or job.get("store") != "jobq":
        return None
    ref = job.get("ref")
    if not isinstance(ref, str) or not ref or job.get("id") != f"jobq:{ref}":
        return None
    return ref


def job_status(job: dict[str, Any]) -> Any:
    """The queue's own state of a listed job: `status` for an item whose `stage`
    is its pipeline stage (0019), else `stage` itself."""
    return job.get("status", job.get("stage"))


def job_stalls(
    cfg: dict[str, Any], now: int, doc: dict[str, Any]
) -> list[dict[str, Any]]:
    """Jobs whose attempts are used up, or that have waited past the threshold."""
    jobs, limit = doc["jobs"], doc["max_attempts"]
    threshold = cfg["jobq"]["waiting_hours"] * 3600
    owners = cfg["owners"]
    rows = []
    for job in jobs:
        native = job_native(job)
        if native is None:
            continue
        status, attempts = job_status(job), job.get("attempts")
        queued, finished = job.get("queued_at"), job.get("finished_at")
        if not all(isinstance(n, (int, float)) for n in (attempts, queued)):
            continue
        klass = job.get("class")
        owner = klass if klass in owners and klass != "unclear" else "firstmate"
        if status in ("queued", "failed") and attempts >= limit:
            since, reason, cut = finished or queued, "attempts-exhausted", 0
        elif status == "queued" and now - queued >= threshold:
            since, reason, cut = queued, "waiting", threshold
        else:
            continue
        rows.append(
            {
                "source": "job",
                "id": native,
                "home_id": None,
                "title": one_line(job.get("kind"), TITLE_CUT),
                "url": None,
                "reason": reason,
                "since": int(since),
                "threshold": int(cut),
                "owner": owner,
            }
        )
    return rows


JOB_OPEN = ("queued", "running")
JOB_CLASSES = ("dev", "ops", "finance", "life", "unclear")
JOB_ITEM_KEYS = ("type", "waiting_on", "waiting")


def job_items(doc: dict[str, Any] | None) -> list[dict[str, Any]]:
    """One item per job still waiting or running, from the queue's own envelopes:
    a job carries its envelope's owner and class when it has one (else the skill
    that answers it, and `unclear`), its stage (the pipeline stage it carries,
    else the queue's own), its type when it has one, its A2A state, and for a
    queued job what it waits on (the egress, today the PC relay, or its turn)."""
    items = []
    for job in (doc or {}).get("jobs", []):
        native = job_native(job)
        if native is None or job_status(job) not in JOB_OPEN:
            continue
        owner = job.get("owner") if isinstance(job.get("owner"), str) else ""
        klass = job.get("class") if job.get("class") in JOB_CLASSES else "unclear"
        item = envelope_item(
            {"owner": owner or "unclear", "class": klass, "store": "jobq"},
            "jobq",
            one_line(job.get("kind"), TITLE_CUT) or "job",
            native,
            title=native,
            since=job.get("since"),
            acceptance=job.get("acceptance"),
            origin=job.get("origin"),
            state=job.get("state"),
            fingerprint=job.get("fingerprint"),
            thread=job.get("thread"),
            stage=job.get("stage"),
            profile=job.get("profile"),
        )
        for key in JOB_ITEM_KEYS:
            if line := one_line(job.get(key), TITLE_CUT):
                item[key] = line
        items.append(item)
    return items


def thread_stalls(
    cfg: dict[str, Any], now: int, errors: list[str]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Open A2A threads past their own deadline, or with no turn inside the
    threshold, from FLEET_A2A_CMD (a JSON list of `{thread, owner, deadline,
    last_turn, state}`; a2a_threads.py reads them from the gateway's session
    records). Unset the page says why: a thread's age is never guessed."""
    argv = shlex.split(os.environ.get("FLEET_A2A_CMD") or "")
    if not argv:
        return [], {
            "read": False,
            "reason": "intentionally unread: FLEET_A2A_CMD is not set",
        }
    try:
        doc = json.loads(run(argv, timeout=15))
        assert isinstance(doc, list)
    except (OSError, ValueError, AssertionError, subprocess.SubprocessError) as exc:
        errors.append(f"A2A threads unreadable ({exc.__class__.__name__})")
        return [], {"read": False, "reason": "A2A threads unreadable"}
    idle = cfg["a2a"]["idle_hours"] * 3600
    owners = cfg["owners"]
    rows = []
    listed, turns = 0, []
    for t in doc:
        if not isinstance(t, dict) or not isinstance(t.get("thread"), str):
            continue
        if t.get("state") in A2A_CLOSED:
            continue
        listed += 1
        deadline, turn = parse_time(t.get("deadline")), parse_time(t.get("last_turn"))
        if turn is not None:
            turns.append(turn)
        if deadline is not None and now > deadline:
            since, reason, cut = deadline, "past-deadline", 0
        elif turn is not None and now - turn >= idle:
            since, reason, cut = turn, "no-turn", idle
        else:
            continue
        owner = t.get("owner") if t.get("owner") in owners else "firstmate"
        rows.append(
            {
                "source": "thread",
                "id": t["thread"],
                "home_id": None,
                "title": one_line(t.get("title"), TITLE_CUT),
                "url": None,
                "reason": reason,
                "since": int(since),
                "threshold": int(cut),
                "owner": owner,
            }
        )
    return rows, {
        "read": True,
        "reason": None,
        "open": listed,
        "oldest": min(turns, default=None),
    }


CLIP_CHANNELS = ("cosmos", "mind", "neural", "yc", "vice-footage")
CLIP_FILES = ("daily-check.json", "egress.json", "queue-run.json", "events.jsonl")
CLIP_STATES = ("pending", "running", "done", "failed")
CLIP_EVENT_KINDS = ("published", "judged", "failed")
CLIP_EVENT_WINDOW = 7 * 86400
CLIP_EVENTS_TAIL = 4 * 1024 * 1024  # the newest bytes of events.jsonl read per run
# The 0019 item envelope each adapter stamps on its records: who owns the next
# move, its class (0016), and the one store that owns the item. `ref` is the
# item's native id (or URL) in that store.
CLIP_ENVELOPE = {"owner": "clip", "class": "ops", "store": "clip-queue"}
FINANCE_ENVELOPE = {"owner": "finance", "class": "finance", "store": "finance-db"}
NEEDS_YOU_ENVELOPE = {"owner": "kit", "class": "life", "store": "needs-you"}
UNROUTED_ENVELOPE = {"owner": "firstmate", "class": "unclear", "store": "unrouted"}
FINANCE_KINDS = ("alert", "companion-event", "thesis-revision", "recommendation")
SCOUT_CANDIDATES = "candidates"
# learnharness-sync's stamp: `date -u +%Y-%m-%dT%H:%M:%SZ` (issue 691).
SYNCED_AT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
SCOUT_DAY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
ADDED_RE = re.compile(r"^added:\s*(\S+)\s*$", re.M)


def clip_dir() -> Path:
    """The clip queue's directory: clip's own default `~/clip-data/queue` of
    the account the publisher runs as."""
    return Path.home() / "clip-data" / "queue"


def clip_counts(queue: Path, channel: str) -> dict[str, int] | None:
    """The number of sources in each of the channel's state directories
    (pending, running, done, failed). A state directory the channel does not
    have yet holds none; an unreadable channel directory gives None."""
    if not CHANNEL_RE.match(channel) or not (queue / channel).is_dir():
        return None
    counts = {}
    try:
        for state in CLIP_STATES:
            d = queue / channel / state
            counts[state] = (
                sum(1 for f in d.iterdir() if f.is_file()) if d.is_dir() else 0
            )
    except OSError:
        return None
    return counts


def clip_event_rows(path: Path) -> list[dict[str, Any]] | None:
    """The events.jsonl rows (objects) in the newest CLIP_EVENTS_TAIL bytes;
    None when the file is missing or unreadable. A line that does not parse is
    skipped."""
    try:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - CLIP_EVENTS_TAIL))
            raw = f.read()
    except OSError:
        return None
    lines = raw.decode("utf-8", "replace").splitlines()
    if size > CLIP_EVENTS_TAIL and lines:
        lines = lines[1:]  # the first line may be cut mid-row
    rows = []
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict):
            rows.append(ev)
    return rows


def clip_events(path: Path, now: int) -> dict[str, dict[str, Any]] | None:
    """Per channel, the events.jsonl counts of the last 7 days by kind
    (published, judged, failed) and the newest `published` time (epoch), from
    clip_event_rows; None when the file is missing or unreadable."""
    rows = clip_event_rows(path)
    if rows is None:
        return None
    out: dict[str, dict[str, Any]] = {}
    for ev in rows:
        name, kind, at = ev.get("channel"), ev.get("kind"), feed_epoch(ev.get("at"))
        if not isinstance(name, str) or kind not in CLIP_EVENT_KINDS or at is None:
            continue
        rec = out.setdefault(
            name, {"week": dict.fromkeys(CLIP_EVENT_KINDS, 0), "last_published": None}
        )
        if 0 <= now - at <= CLIP_EVENT_WINDOW:
            rec["week"][kind] += 1
        if kind == "published" and at <= now:
            rec["last_published"] = max(rec["last_published"] or 0, at)
    return out


def read_json_object(path: Path) -> dict[str, Any] | None:
    """A JSON object file, or None when it is missing or unreadable. Never writes."""
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return doc if isinstance(doc, dict) else None


def clip_oldest_waiting(queue: Path, channel: str, now: int) -> tuple[bool, int | None]:
    """(readable, age in seconds of the oldest waiting source). The waiting
    sources are `<channel>/pending/<key>` files with an `added:` line; an empty
    directory reads as (True, None), an unreadable one as (False, None)."""
    if not CHANNEL_RE.match(channel):
        return False, None
    try:
        files = [f for f in (queue / channel / "pending").iterdir() if f.is_file()]
        added = []
        for f in files:
            m = ADDED_RE.search(f.read_text())
            if (at := feed_epoch(m.group(1)) if m else None) is not None:
                added.append(at)
    except (OSError, UnicodeDecodeError):
        return False, None
    if files and not added:
        return False, None
    return True, max(0, now - min(added)) if added else None


def clip_state_ages(
    queue: Path, channel: str, state: str, now: int
) -> list[int] | None:
    """The ages in seconds (oldest first) of the files in `<channel>/<state>/`,
    by modification time (clip moves a source in when it enters the state); a
    missing directory holds none, an unreadable one gives None."""
    d = queue / channel / state
    if not CHANNEL_RE.match(channel) or not d.is_dir():
        return [] if CHANNEL_RE.match(channel) else None
    try:
        return sorted(
            (max(0, now - int(f.stat().st_mtime)) for f in d.iterdir() if f.is_file()),
            reverse=True,
        )
    except OSError:
        return None


def clip_channel_row(
    name: str,
    check: dict[str, Any] | None,
    egress: str | None,
    events: dict[str, dict[str, Any]] | None,
    queue: Path,
    cfg: dict[str, Any] | None,
    now: int,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """One channel's published row and its stalled rows (none when it is not
    stalled; the slot and buffer rule gives at most one, the failed, running,
    pending-age and clip-reported hand-off rules one each).
    A number the inputs do not hold is None and named in `unavailable`: never 0."""
    rec = check.get("channels", {}).get(name) if check else None
    rec = rec if isinstance(rec, dict) else None
    unavailable = []
    waiting = buffer_days = None
    if rec is not None:
        waiting = feed_int(rec.get("buffer_waiting"))
        days = rec.get("buffer_days")
        if isinstance(days, (int, float)) and not isinstance(days, bool) and days >= 0:
            buffer_days = days
    if waiting is None:
        unavailable.append("count")
    if buffer_days is None:
        unavailable.append("buffer_days")
    readable, oldest = clip_oldest_waiting(queue, name, now)
    if not readable:
        unavailable.append("oldest")
    if egress is None:
        unavailable.append("egress")
    counts = clip_counts(queue, name)
    if counts is None:
        unavailable.append("counts")
    # What the pending items wait on: the egress while it is not up (clip posts
    # nothing then), else nothing. An unknown egress is not a wait.
    waiting_on = "none" if egress in (None, "up") else "egress"
    if events is None:
        unavailable += ["events_7d", "last_published_at"]
        week = last_published = None
    else:
        mine = events.get(name)
        week = dict(mine["week"]) if mine else dict.fromkeys(CLIP_EVENT_KINDS, 0)
        last_published = mine["last_published"] if mine else None
    stalled = reason = None
    since = cut = 0
    if rec is not None and cfg is not None and "clip" in cfg:
        last_post = rec.get("last_post")
        posted = feed_epoch(last_post)
        slot, checked = feed_epoch(rec.get("slot")), feed_epoch(rec.get("checked_at"))
        window = int(cfg["clip"]["slot_window_hours"] * 3600)
        post_ok: bool | None = None  # a post time that does not parse is unknown
        if last_post is None:
            post_ok, since = False, slot or checked or now
        elif posted is not None:
            post_ok, since = now - posted <= window, posted
        buffer_ok = (
            None
            if buffer_days is None
            else buffer_days >= cfg["clip"]["buffer_floor_days"]
        )
        if post_ok is False:
            reason, cut = "no-post", window
        elif buffer_ok is False:
            reason, since = "buffer-short", checked or now
        if reason:
            stalled = True
        elif post_ok is not None and buffer_ok is not None:
            stalled = False
    extra: list[tuple[str, int, int]] = []  # (reason, since, threshold in seconds)
    if cfg is not None and "clip" in cfg:
        ccfg = cfg["clip"]
        for state, why, key in (
            ("failed", "failed-old", "failed_hours"),
            ("running", "running-stuck", "running_hours"),
        ):
            if key not in ccfg:
                continue
            ages = clip_state_ages(queue, name, state, now)
            cut_s = int(ccfg[key] * 3600)
            if ages is None:
                unavailable.append(f"{state}_age")
            elif ages and ages[0] > cut_s:
                extra.append((why, now - ages[0], cut_s))
        if "pending_hours" in ccfg and waiting_on == "none" and readable:
            cut_s = int(ccfg["pending_hours"] * 3600)
            if oldest is not None and oldest > cut_s:
                extra.append(("pending-aged", now - oldest, cut_s))
        # Clip's own rule: a PC hand-off running past its `pc_handoff_hours` is
        # listed per channel as `handoffs_stalled`. The threshold is clip's, not
        # carried in the feed, so the row's is 0; the oldest hand-off is the row.
        fallback = (feed_epoch(rec.get("checked_at")) if rec else None) or now
        since_h = [
            feed_epoch(h.get("running_at")) or fallback
            for h in (rec.get("handoffs_stalled") if rec else None) or []
            if isinstance(h, dict)
        ]
        if since_h:
            extra.append(("handoff-stalled", min(since_h), 0))
        if extra:
            stalled = True
    if stalled is None:
        unavailable.append("stalled")
    row = {
        "queue": name,
        "status": "unavailable" if rec is None else "ok",
        "count": waiting,
        "oldest": oldest if readable else None,
        "waiting_on": waiting_on,
        "buffer_days": buffer_days,
        "counts": counts,
        "events_7d": week,
        "last_published_at": last_published,
        "egress": egress,
        "stalled": stalled,
        "stalled_reason": reason or (extra[0][0] if extra else None),
        "unavailable": unavailable,
        **CLIP_ENVELOPE,
        "ref": name,
    }
    out = []
    if cfg is not None and "clip" in cfg:
        owner = cfg["clip"].get("owner", "firstmate")
        hits = ([(reason, int(since), int(cut))] if reason else []) + extra
        for why, at, limit in hits:
            out.append(
                {
                    "source": "clip",
                    "id": name if why == reason else f"{name}:{why}",
                    "home_id": None,
                    "title": f"clip channel {name}",
                    "url": None,
                    "reason": why,
                    "since": int(at),
                    "threshold": int(limit),
                    "owner": owner,
                }
            )
    return row, out


def clip_queue(
    cfg: dict[str, Any] | None, now: int
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], dict[str, Any], bool]:
    """The clip queue's rows and its stalled rows, read-only from the queue's
    own outputs: `daily-check.json`, `egress.json`, `queue-run.json`,
    `events.jsonl` and each channel's state directories. Returns (section,
    stalled rows, the source's `{read, reason}`, whether the stall check read
    `daily-check.json` with its thresholds). An input that is missing or
    unreadable makes its own numbers unavailable (None), never zero, and is
    named once: in the section's `unavailable` and the source's reason (never
    an `errors` line, since a missing clip output is the clip pipeline's state,
    not a publisher fault)."""
    queue = clip_dir()
    if not queue.is_dir():
        return None, [], {"read": False, "reason": "no clip queue directory"}, False
    check = read_json_object(queue / CLIP_FILES[0])
    egress_doc = read_json_object(queue / CLIP_FILES[1])
    run_doc = read_json_object(queue / CLIP_FILES[2])
    events = clip_events(queue / CLIP_FILES[3], now)
    if check is not None and not isinstance(check.get("channels"), dict):
        check = None
    missing = [
        n
        for n, d in zip(CLIP_FILES, (check, egress_doc, run_doc, events), strict=True)
        if d is None
    ]
    state = egress_doc.get("state") if egress_doc else None
    egress = state if isinstance(state, str) and state else None
    names = list(CLIP_CHANNELS)
    if check:
        names += sorted(n for n in check["channels"] if n not in CLIP_CHANNELS)
    rows, stalled_rows = [], []
    for name in names:
        row, hits = clip_channel_row(name, check, egress, events, queue, cfg, now)
        rows.append(row)
        stalled_rows += hits
    ran = run_doc.get("at") if run_doc else None
    ran_at = feed_epoch(ran)
    section = {
        "schema": "fleet-clip-queue.v1",
        "channels": rows,
        "egress": {
            "state": egress,
            "since": feed_epoch(egress_doc.get("since")) if egress_doc else None,
        },
        "queue_run": {
            "at": ran_at,
            "age_s": None if ran_at is None else max(0, now - ran_at),
        },
        "unavailable": missing,
    }
    unread = f"unread: {', '.join(missing)}" if missing else None
    checked = cfg is not None and "clip" in cfg
    if not checked:
        source = {"read": False, "reason": "no clip thresholds in fleet-stalled.json"}
    else:
        source = {"read": not missing, "reason": unread}
    return section, stalled_rows, source, checked and check is not None


# The item record's optional fields (0019): every published item carries each,
# null when its source does not hold it.
RECORD_KEYS = (
    "acceptance",
    "origin",
    "state",
    "fingerprint",
    "thread",
    "stage",
    "profile",
)
# The A2A state names (0016); a source's own state is mapped to one of them.
A2A_STATES = (
    "submitted",
    "working",
    "input-required",
    "auth-required",
    "completed",
    "failed",
    "canceled",
    "rejected",
)
# Native state -> A2A name, per source. A native state not listed (and not an A2A
# name already) publishes `state` null with the native name in `native_state`.
NATIVE_A2A = {
    "doc-door": {
        "report-pending": "submitted",
        "drive-pending": "working",
        "copy-pending": "working",
        "log-pending": "working",
    },
    "unrouted": {"not filed": "submitted"},
    "intake-index": {
        "captured": "submitted",
        "parked": "submitted",
        "accepted": "submitted",
    },
    "devclaw": {
        "new": "submitted",
        "pending": "submitted",
        "running": "working",
        "in_progress": "working",
        "blocked": "input-required",
        "done": "completed",
        "cancelled": "canceled",
    },
}
# The flow profile (0019) each source's items belong to, with its version. jobq
# serves several flows, so its items carry a profile only when the job names one.
PROFILE_VERSION = "1"
SOURCE_PROFILES = {
    "finance": "finance",
    "needs-you": "life",
    "doc-door": "mail-doc",
    "devclaw": "build",
    "unrouted": "chat-ask",
}


def a2a_state(source: str, native: str) -> str | None:
    """The A2A name of a source's native state; None when it has none."""
    if native in A2A_STATES:
        return native
    if native.startswith("filed ") and source == "unrouted":
        return "working"
    return NATIVE_A2A.get(source, {}).get(native)


def item_profile(source: str, held: Any = None) -> dict[str, str] | None:
    """`{id, version}`: the profile the source's own record names (a `{id,
    version}` object or `id@version`), else the source's profile at the current
    version when the record names none. A named profile without a usable id
    and version is None, never a guessed version."""
    if held is None:
        pid = SOURCE_PROFILES.get(source, "")
        return {"id": pid, "version": PROFILE_VERSION} if pid else None
    if isinstance(held, dict):
        version = held.get("version")
        if isinstance(version, int) and not isinstance(version, bool):
            version = str(version)
        pid, ver = one_line(held.get("id"), TITLE_CUT), one_line(version, 40)
    elif isinstance(held, str):
        pid, _, ver = one_line(held, TITLE_CUT).partition("@")
    else:
        return None
    return {"id": pid, "version": ver} if pid and ver else None


def envelope_item(
    envelope: dict[str, str],
    source: str,
    kind: str,
    native: str,
    *,
    title: Any,
    ref: Any = None,
    since: Any = None,
    acceptance: Any = None,
    origin: Any = None,
    state: Any = None,
    fingerprint: Any = None,
    thread: Any = None,
    stage: Any = None,
    profile: Any = None,
) -> dict[str, Any]:
    """One item record (0019): `id` is `<store>:<native id>`, `ref` the item's URL
    when the source gives one, else its native id. `acceptance`, `origin`,
    `fingerprint`, `thread` and `stage` are carried as the source holds them,
    `state` as its A2A name (a native state with none is null, the native name in
    `native_state`), `profile` as `{id, version}`; each is null when the source
    does not hold it, so every item has every record key."""
    item = {
        "id": f"{envelope['store']}:{native}",
        "source": source,
        "kind": kind,
        "title": one_line(title, TITLE_CUT),
        **envelope,
        "ref": ref if isinstance(ref, str) and ref else native,
        "since": parse_time(since),
        "acceptance": one_line(acceptance, TITLE_CUT) or None,
        "origin": one_line(origin, TITLE_CUT) or None,
        "state": None,
        "fingerprint": one_line(fingerprint, TITLE_CUT) or None,
        "thread": one_line(thread, TITLE_CUT) or None,
        "stage": one_line(stage, TITLE_CUT) or None,
        "profile": item_profile(source, profile),
    }
    if native_state := one_line(state, TITLE_CUT):
        item["state"] = a2a_state(source, native_state)
        if item["state"] != native_state:
            item["native_state"] = native_state
    return item


def finance_feed(errors: list[str]) -> tuple[list[Any] | None, dict[str, Any]]:
    """FLEET_FINANCE_CMD's JSON list (finance_items.py: the open items, plus the
    owner's decisions of the last 7 days as `kind: decision`), or None with the
    source's `{read, reason}` when it is unset or unreadable."""
    argv = shlex.split(os.environ.get("FLEET_FINANCE_CMD") or "")
    if not argv:
        return None, {"read": False, "reason": "FLEET_FINANCE_CMD is not set"}
    try:
        doc = json.loads(run(argv, timeout=15))
        assert isinstance(doc, list)
    except (OSError, ValueError, AssertionError, subprocess.SubprocessError) as exc:
        errors.append(f"finance items unreadable ({exc.__class__.__name__})")
        return None, {"read": False, "reason": "finance items unreadable"}
    return doc, {"read": True, "reason": None}


def finance_items(errors: list[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Finance's open items (alerts, companion events, thesis revisions,
    recommendations) from FLEET_FINANCE_CMD, a command printing a JSON list of
    `{kind, id, title, acceptance, url, since}` (acceptance, url and since
    optional). Unset, the source says so: nothing is guessed."""
    return finance_items_from(*finance_feed(errors))


def finance_items_from(
    doc: list[Any] | None, source: dict[str, Any]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The open items of a finance_feed read; a `decision` row is not an item."""
    if doc is None:
        return [], source
    items = []
    for e in doc:
        if not isinstance(e, dict) or e.get("kind") not in FINANCE_KINDS:
            continue
        native = e.get("id")
        if isinstance(native, bool) or not isinstance(native, (str, int)):
            continue
        items.append(
            envelope_item(
                FINANCE_ENVELOPE,
                "finance",
                e["kind"],
                f"{e['kind']}/{native}",
                title=e.get("title"),
                ref=e.get("url"),
                since=e.get("since"),
                acceptance=e.get("acceptance"),
            )
        )
    return items, source


def finance_stalls(
    items: list[dict[str, Any]],
    source: dict[str, Any],
    cfg: dict[str, Any] | None,
    now: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """A pending finance item is stalled once it has waited `finance.hours`
    since its `since`. The threshold belongs to the item type (`finance`) at its
    stage (`evaluate`); the store (`finance-db`) is a detail field of the row.
    An item with no readable `since` is never a row; an unread feed or no
    `finance` block leaves the source unread."""
    if cfg is None or "finance" not in cfg:
        return [], {
            "read": False,
            "reason": "no finance thresholds in fleet-stalled.json",
        }
    if not source.get("read"):
        return [], source
    window = int(cfg["finance"]["hours"] * 3600)
    owner = cfg["finance"].get("owner", "finance")
    rows = []
    for item in items:
        since = item["since"]
        if since is None or now - since < window:
            continue
        rows.append(
            {
                "source": "finance",
                "id": item["id"].partition(":")[2],
                "home_id": None,
                "title": item["title"],
                "url": item["ref"] if item["ref"].startswith("https://") else None,
                "reason": "pending",
                "since": since,
                "threshold": window,
                "owner": owner,
                "kind": item["kind"],
                "stage": "evaluate",
                "store": item["store"],
            }
        )
    oldest = min((i["since"] for i in items if i["since"] is not None), default=None)
    return rows, {**source, "open": len(items), "oldest": oldest}


def needs_you_acceptance(entry: dict[str, Any]) -> str:
    """The ledger's done-when: the owner's answer closes it (Kit's AGENTS.md,
    "One answer closes its decision"), with the entry's options when it has them."""
    opts = entry.get("options")
    options = (
        [o for o in opts if isinstance(o, str) and o] if isinstance(opts, list) else []
    )
    if options:
        return "The owner answers in Kit's chat: " + " / ".join(options)
    return "The owner answers in Kit's chat"


def needs_you_read(
    errors: list[str],
) -> tuple[list[dict[str, Any]] | None, dict[str, Any]]:
    """Kit's open needs-you entries, read-only from its ledger file
    (`needs-you/open.json`, named by FLEET_NEEDS_YOU_LEDGER, the installer's
    read-only bind of it into the unit). Returns the entries with an id, or None
    when the ledger was not read."""
    path = os.environ.get("FLEET_NEEDS_YOU_LEDGER", "")
    if not path:
        return None, {"read": False, "reason": "FLEET_NEEDS_YOU_LEDGER is not set"}
    try:
        doc = json.loads(Path(path).read_text())
        assert isinstance(doc, list)
    except FileNotFoundError:
        return None, {"read": False, "reason": "needs-you ledger missing"}
    except (OSError, ValueError, AssertionError) as exc:
        errors.append(f"needs-you ledger unreadable ({exc.__class__.__name__})")
        return None, {"read": False, "reason": "needs-you ledger unreadable"}
    entries = [
        e
        for e in doc
        if isinstance(e, dict) and isinstance(e.get("id"), str) and e["id"]
    ]
    return entries, {"read": True, "reason": None}


def needs_you_entry_items(
    entries: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """One record per entry, the ledger's own `origin` kept, its options in the
    acceptance line."""
    return [
        envelope_item(
            NEEDS_YOU_ENVELOPE,
            "needs-you",
            "decision",
            e["id"],
            title=e.get("ask"),
            since=e.get("opened"),
            acceptance=needs_you_acceptance(e),
            origin=e.get("origin"),
        )
        for e in entries or []
    ]


def needs_you_items(errors: list[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    entries, source = needs_you_read(errors)
    return needs_you_entry_items(entries), source


def needs_you_stalls(
    entries: list[dict[str, Any]] | None,
    source: dict[str, Any],
    cfg: dict[str, Any] | None,
    now: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """An open needs-you entry is stalled once it has been open
    `needs_you.hours` since its `opened` date. An entry with no readable date is
    never a row; an unread ledger or no `needs_you` block leaves the source
    unread."""
    if cfg is None or "needs_you" not in cfg:
        return [], {
            "read": False,
            "reason": "no needs_you thresholds in fleet-stalled.json",
        }
    if entries is None:
        return [], source
    window = int(cfg["needs_you"]["hours"] * 3600)
    owner = cfg["needs_you"].get("owner", "firstmate")
    rows = []
    for e in entries:
        since = parse_time(e.get("opened"))
        if since is None or now - since < window:
            continue
        rows.append(
            {
                "source": "needs-you",
                "id": e["id"],
                "home_id": None,
                "title": one_line(e.get("ask"), TITLE_CUT),
                "url": None,
                "reason": "open",
                "since": since,
                "threshold": window,
                "owner": owner,
            }
        )
    return rows, {"read": True, "reason": None, "open": len(entries)}


DOOR_REF_RE = re.compile(r"^[0-9a-f]{16}$")


def door_cmd() -> list[str] | None:
    """FLEET_DOC_DOOR_CMD as argv; [] for the gateway default; None to skip.
    Unset, it is the default only while FLEET_INTAKE_CMD is unset too, as for
    the job ages."""
    cmd = os.environ.get("FLEET_DOC_DOOR_CMD")
    if cmd is None:
        return [] if "FLEET_INTAKE_CMD" not in os.environ else None
    return shlex.split(cmd) or None


def doc_door_read(
    errors: list[str],
) -> tuple[list[dict[str, Any]] | None, dict[str, Any]]:
    """doc-door's open documents, from `door.py list --json` in the gateway (the
    state is 0700 to its writer, so it is asked, never read as files): one
    envelope per document, the report's title and never the document. Returns
    the valid entries, or None when the source was not read."""
    argv = door_cmd()
    if argv is None:
        return None, {"read": False, "reason": "doc-door skipped"}
    try:
        if not argv:
            argv = ["docker", "exec", gateway(), "python3", GATEWAY_DOOR]
            argv += ["list", "--json"]
        doc = json.loads(run(argv, timeout=15))
        assert isinstance(doc, list)
    except (OSError, ValueError, AssertionError, subprocess.SubprocessError) as exc:
        errors.append(f"doc-door documents unreadable ({exc.__class__.__name__})")
        return None, {"read": False, "reason": "doc-door documents unreadable"}
    entries = [
        e
        for e in doc
        if isinstance(e, dict)
        and isinstance(e.get("ref"), str)
        and DOOR_REF_RE.match(e["ref"])
        and isinstance(e.get("state"), str)
    ]
    return entries, {"read": True, "reason": None}


def doc_door_items(entries: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """One item per open document, the store's own envelope kept (owner, origin,
    acceptance, fingerprint, state); `class` and `store` are the door's."""
    door = {"class": "life", "store": "doc-door"}
    return [
        envelope_item(
            {"owner": one_line(e.get("owner"), TITLE_CUT) or "reader", **door},
            "doc-door",
            "document",
            e["ref"],
            title=e.get("title"),
            since=e.get("since"),
            acceptance=e.get("acceptance"),
            origin=e.get("origin"),
            state=e["state"],
            fingerprint=e.get("fingerprint"),
        )
        for e in entries or []
    ]


def doc_door_stalls(
    entries: list[dict[str, Any]] | None,
    source: dict[str, Any],
    cfg: dict[str, Any] | None,
    now: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """An open document is stalled once it has been open `doc_door.open_hours`
    since the door took it in. A document with no intake time is never a row;
    an unread source or no `doc_door` block leaves the source unread."""
    if cfg is None or "doc_door" not in cfg:
        return [], {
            "read": False,
            "reason": "no doc_door thresholds in fleet-stalled.json",
        }
    if entries is None:
        return [], source
    window = int(cfg["doc_door"]["open_hours"] * 3600)
    owner = cfg["doc_door"].get("owner", "firstmate")
    rows = []
    for e in entries:
        since = e.get("since")
        if not isinstance(since, int) or isinstance(since, bool):
            continue
        if now - since < window:
            continue
        rows.append(
            {
                "source": "doc",
                "id": e["ref"],
                "home_id": None,
                "title": one_line(e.get("title"), TITLE_CUT),
                "url": None,
                "reason": "open",
                "since": since,
                "threshold": window,
                "owner": owner,
            }
        )
    return rows, {"read": True, "reason": None, "open": len(entries)}


DEVCLAW_ID_RE = re.compile(r"^devclaw:\S+$")
DEVCLAW_ITEM_KEYS = (
    "stage",
    "state",
    "origin",
    "acceptance",
    "fingerprint",
    "thread",
    "profile",
)


def devclaw_read(
    errors: list[str],
) -> tuple[list[dict[str, Any]] | None, dict[str, Any]]:
    """devclaw's open goals and tasks from FLEET_DEVCLAW_CMD, a command printing
    `devclaw tasks --json` (devclaw_items.py runs it in the devclaw container):
    a JSON list of envelopes `{id, kind, store, ref, refs, stage, state, since,
    owner, class}`. Returns the entries with a `devclaw:` id and store `devclaw`,
    or None when the source was not read. Unset, the source says so."""
    argv = shlex.split(os.environ.get("FLEET_DEVCLAW_CMD") or "")
    if not argv:
        return None, {"read": False, "reason": "FLEET_DEVCLAW_CMD is not set"}
    try:
        doc = json.loads(run(argv, timeout=15))
        assert isinstance(doc, list)
    except (OSError, ValueError, AssertionError, subprocess.SubprocessError) as exc:
        errors.append(f"devclaw tasks unreadable ({exc.__class__.__name__})")
        return None, {"read": False, "reason": "devclaw tasks unreadable"}
    entries = [
        e
        for e in doc
        if isinstance(e, dict)
        and isinstance(e.get("id"), str)
        and DEVCLAW_ID_RE.match(e["id"])
        and e.get("store") == "devclaw"
    ]
    return entries, {"read": True, "reason": None}


def decision_measures(errors: list[str]) -> dict[str, Any]:
    """The owner's decision measures from FLEET_MEASURES_CMD, a command printing
    one JSON object (decision_measures.py: this week and last week from
    fleet-policy's `register --json`, with the target and its date), published
    as given. Unset, or a command that fails or prints anything but an object,
    the key is `{read: false, reason}`: a missing source is never a zero."""
    argv = shlex.split(os.environ.get("FLEET_MEASURES_CMD") or "")
    if not argv:
        return {"read": False, "reason": "FLEET_MEASURES_CMD is not set"}
    try:
        doc = json.loads(run(argv, timeout=30))
        assert isinstance(doc, dict) and isinstance(doc.get("read"), bool)
    except (OSError, ValueError, AssertionError, subprocess.SubprocessError) as exc:
        errors.append(f"decision measures unreadable ({exc.__class__.__name__})")
        return {"read": False, "reason": "decision measures unreadable"}
    return doc


def devclaw_items(entries: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """One item per envelope, its fields published as given (`since` as the
    page's epoch). The export carries no issue text, so the title is the `ref`."""
    items = []
    for e in entries or []:
        ref = one_line(e.get("ref"), TITLE_CUT)
        item = envelope_item(
            {
                "owner": one_line(e.get("owner"), TITLE_CUT),
                "class": one_line(e.get("class"), TITLE_CUT),
                "store": "devclaw",
            },
            "devclaw",
            one_line(e.get("kind"), TITLE_CUT),
            e["id"].removeprefix("devclaw:"),
            title=ref,
            ref=ref,
            since=e.get("since"),
            **{k: e.get(k) for k in DEVCLAW_ITEM_KEYS},
        )
        refs = e.get("refs")
        if isinstance(refs, list) and all(isinstance(r, str) for r in refs):
            item["refs"] = refs
        items.append(item)
    return items


def devclaw_stalls(
    entries: list[dict[str, Any]] | None,
    source: dict[str, Any],
    cfg: dict[str, Any] | None,
    now: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """An open devclaw goal or task is stalled once its `since` (its latest
    session's start or end, else its creation) is `devclaw.idle_hours` old. Its
    owner is the envelope's `class` when that is an owner, else `devclaw.owner`.
    An entry with no time is never a row; an unread source or no `devclaw` block
    leaves the source unread."""
    if cfg is None or "devclaw" not in cfg:
        return [], {
            "read": False,
            "reason": "no devclaw thresholds in fleet-stalled.json",
        }
    if entries is None:
        return [], source
    window = int(cfg["devclaw"]["idle_hours"] * 3600)
    fallback = cfg["devclaw"].get("owner", "firstmate")
    rows = []
    for e in entries:
        since = parse_time(e.get("since"))
        if since is None or now - since < window:
            continue
        klass = e.get("class")
        rows.append(
            {
                "source": "devclaw",
                "id": e["id"],
                "home_id": None,
                "title": one_line(e.get("ref"), TITLE_CUT),
                "url": None,
                "reason": "idle",
                "since": since,
                "threshold": window,
                "owner": klass if klass in cfg["owners"] else fallback,
            }
        )
    return rows, {"read": True, "reason": None, "open": len(entries)}


INBOX_DIR = ("state", "inbox")
INBOX_HEAD = 4096
INBOX_FIELD_RE = re.compile(r"^([a-z_]+)=(.*)$")


def note_head(path: Path) -> dict[str, str]:
    """A note's `key=value` header (up to the `--` line), never its body."""
    with path.open("rb") as fh:
        head = fh.read(INBOX_HEAD).decode("utf-8", "replace")
    fields: dict[str, str] = {}
    for line in head.splitlines():
        if line == "--":
            break
        if m := INBOX_FIELD_RE.match(line):
            fields[m.group(1)] = m.group(2)
    return fields


def inbox_stalls(
    homes: list[tuple[str, str]],
    cfg: dict[str, Any] | None,
    now: int,
    errors: list[str],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Each home's pending fm-inbox notes (`<home>/state/inbox/*.note`; an
    acknowledged note has moved to `handled/`). A note is stalled once it has
    waited `inbox.hours` since its `at`; `open` counts every pending note and
    `oldest` is the oldest `at` (null with none). A home with no inbox
    directory has no notes; an unreadable one leaves the source unread."""
    if cfg is None or "inbox" not in cfg:
        return [], {
            "read": False,
            "reason": "no inbox thresholds in fleet-stalled.json",
        }
    window = int(cfg["inbox"]["hours"] * 3600)
    owner = cfg["inbox"].get("owner", "firstmate")
    rows: list[dict[str, Any]] = []
    listed, oldest, unread = 0, None, []
    for home_id, home in homes:
        inbox = Path(home).joinpath(*INBOX_DIR)
        if not inbox.is_dir():
            continue
        try:
            heads = []
            # iterdir, not glob: glob swallows a PermissionError and would
            # read an unreadable inbox as an empty one.
            names = sorted(
                p
                for p in inbox.iterdir()
                if p.name.endswith(".note") and not p.name.startswith(".")
            )
            for path in names:
                try:
                    heads.append(note_head(path))
                except FileNotFoundError:  # acknowledged while this run read
                    continue
        except OSError as exc:
            errors.append(f"{home_id}: fm-inbox unreadable ({exc.__class__.__name__})")
            unread.append(home_id)
            continue
        for head in heads:
            listed += 1
            at = parse_time(head.get("at"))
            if at is None:
                continue
            oldest = at if oldest is None else min(oldest, at)
            if now - at < window:
                continue
            rows.append(
                {
                    "source": "note",
                    "id": head.get("id") or str(at),
                    "home_id": home_id,
                    "title": one_line(
                        f"fm-inbox note from {head.get('source') or 'unknown'}",
                        TITLE_CUT,
                    ),
                    "url": None,
                    "reason": "unacknowledged",
                    "since": at,
                    "threshold": window,
                    "owner": owner,
                }
            )
    source: dict[str, Any] = {
        "read": not unread,
        "reason": f"fm-inbox unreadable in {', '.join(unread)}" if unread else None,
        "open": listed,
        "oldest": oldest,
        # The stalled notes alone (past inbox.hours) and the oldest one's
        # epoch: fleet_stalled_items / fleet_stalled_oldest_age_seconds
        # {source="note"} for the inbox-notes-stalled alert.
        "stalled": len(rows),
        "oldest_stalled": min((r["since"] for r in rows), default=None),
    }
    return rows, source


def scout_stalls(
    cfg: dict[str, Any] | None, now: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The scout is stalled when its newest candidates file (`candidates/<date>.txt`
    in FLEET_SCOUT_STATE) is older than `scout.idle_hours`. A state dir that is not
    set, unreadable or holds no candidates yet is unread: an age is never guessed."""
    state = os.environ.get("FLEET_SCOUT_STATE", "")
    if cfg is None or "scout" not in cfg:
        return [], {
            "read": False,
            "reason": "no scout thresholds in fleet-stalled.json",
        }
    if not state:
        return [], {"read": False, "reason": "FLEET_SCOUT_STATE is not set"}
    try:
        newest = max(
            f.stat().st_mtime
            for f in (Path(state) / SCOUT_CANDIDATES).glob("*.txt")
            if f.is_file()
        )
    except (OSError, ValueError):
        return [], {"read": False, "reason": "scout output unreadable or none yet"}
    window = int(cfg["scout"]["idle_hours"] * 3600)
    if now - int(newest) < window:
        return [], {"read": True, "reason": None}
    return [
        {
            "source": "scout",
            "id": "scout",
            "home_id": None,
            "title": "scout candidates",
            "url": None,
            "reason": "no-output",
            "since": int(newest),
            "threshold": window,
            "owner": cfg["scout"].get("owner", "firstmate"),
        }
    ], {"read": True, "reason": None}


def scout_judge_stalls(
    cfg: dict[str, Any] | None, now: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """A candidates day the scout announced (`candidates/<day>.sent` beside
    `<day>.txt` in FLEET_SCOUT_STATE) is judged once the judging home
    (FLEET_SCOUT_JUDGE) holds a `data/scout/judged.tsv` row dated that day or a
    `data/scout/digest/<day>.md`. A day announced longer than
    `scout.judge_hours` ago and not judged is stalled, from its `.sent` time, with
    the day's line count per lens. `.sent` is the announcement, not the judge's
    claim, so only the judge's own record clears it. Unset paths, a missing
    threshold or a judging home with neither record: unread, never guessed."""
    if cfg is None or "judge_hours" not in cfg.get("scout", {}):
        return [], {
            "read": False,
            "reason": "no scout.judge_hours in fleet-stalled.json",
        }
    state = os.environ.get("FLEET_SCOUT_STATE", "")
    judge = os.environ.get("FLEET_SCOUT_JUDGE", "")
    if not state:
        return [], {"read": False, "reason": "FLEET_SCOUT_STATE is not set"}
    if not judge:
        return [], {"read": False, "reason": "FLEET_SCOUT_JUDGE is not set"}
    record = Path(judge) / "data" / "scout"
    judged_tsv, digests = record / "judged.tsv", record / "digest"
    judged: set[str] = set()
    try:
        if not judged_tsv.is_file() and not digests.is_dir():
            return [], {"read": False, "reason": "no judge record in the judging home"}
        if judged_tsv.is_file():
            for line in judged_tsv.read_text(errors="replace").splitlines():
                day = line.split("\t", 1)[0].strip()
                if SCOUT_DAY_RE.fullmatch(day):
                    judged.add(day)
        if digests.is_dir():
            judged.update(
                f.stem for f in digests.glob("*.md") if SCOUT_DAY_RE.fullmatch(f.stem)
            )
        cand = Path(state) / SCOUT_CANDIDATES
        announced = []
        for f in sorted(cand.glob("*.txt")):
            sent = cand / f"{f.stem}.sent"
            day = SCOUT_DAY_RE.match(f.stem)
            if f.is_file() and day and sent.exists():
                announced.append((f, day.group(1), int(sent.stat().st_mtime)))
    except OSError:
        return [], {"read": False, "reason": "scout output or judge record unreadable"}
    window = int(cfg["scout"]["judge_hours"] * 3600)
    owner = cfg["scout"].get("owner", "firstmate")
    rows = []
    unjudged = [since for _, day, since in announced if day not in judged]
    for f, day, since in announced:
        if day in judged or now - since < window:
            continue
        lenses: dict[str, int] = {}
        try:
            for line in f.read_text(errors="replace").splitlines():
                if line.strip():
                    lens = line.split("\t", 1)[0]
                    lenses[lens] = lenses.get(lens, 0) + 1
        except OSError:
            pass
        counts = ", ".join(f"{k} {v}" for k, v in sorted(lenses.items()))
        rows.append(
            {
                "source": "scout-judge",
                "id": f.stem,
                "home_id": None,
                "title": f"scout {f.stem}: {sum(lenses.values())} lines not judged"
                + (f" ({counts})" if counts else ""),
                "url": None,
                "reason": "not-judged",
                "since": since,
                "threshold": window,
                "owner": owner,
                "lenses": lenses,
            }
        )
    newest = max(judged, default="")
    behind = min((since for _, day, since in announced if day > newest), default=None)
    return rows, {
        "read": True,
        "reason": None,
        "announced": len(announced),
        "open": len(unjudged),
        "oldest": min(unjudged, default=None),
        # The judge's lag: days since the oldest announced day newer than the
        # newest judged day was announced, 0 when the judge is current. Older
        # holes stay stalled rows but do not hold the lag up. Published as
        # fleet_scout_judge_lag_days for the scout-judge-behind alert.
        "lag_days": 0 if behind is None else round(max(0, now - behind) / 86400, 2),
    }


def held_stalls(
    cfg: dict[str, Any] | None, now: int, errors: list[str]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Held items in Kit's daily notes that name a fleet task and were never
    filed as a shaping item (lifekit-stack#684), from FLEET_KIT_HELD_CMD (a
    JSON list of `{id, note, title, since}`, `kit_held.py check`). An item is
    stalled once it has waited `kit_held.hours`; `open` counts every listed
    item, stalled or not. Unset or unreadable: unread, never guessed."""
    if cfg is None or "kit_held" not in cfg:
        return [], {
            "read": False,
            "reason": "no kit_held thresholds in fleet-stalled.json",
        }
    argv = shlex.split(os.environ.get("FLEET_KIT_HELD_CMD") or "")
    if not argv:
        return [], {"read": False, "reason": "FLEET_KIT_HELD_CMD is not set"}
    try:
        doc = json.loads(run(argv, timeout=30))
        assert isinstance(doc, list)
    except (OSError, ValueError, AssertionError, subprocess.SubprocessError) as exc:
        errors.append(f"Kit's held items unreadable ({exc.__class__.__name__})")
        return [], {"read": False, "reason": "Kit's held items unreadable"}
    window = int(cfg["kit_held"]["hours"] * 3600)
    owner = cfg["kit_held"].get("owner", "firstmate")
    rows, listed = [], 0
    sinces: list[int] = []
    for item in doc:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        since = item.get("since")
        if not isinstance(since, int) or isinstance(since, bool):
            continue
        listed += 1
        sinces.append(since)
        if now - since < window:
            continue
        rows.append(
            {
                "source": "held",
                "id": item["id"],
                "home_id": None,
                "title": one_line(item.get("title"), TITLE_CUT),
                "url": None,
                "reason": "not-filed",
                "since": since,
                "threshold": window,
                "owner": owner,
            }
        )
    return rows, {
        "read": True,
        "reason": None,
        "open": listed,
        "oldest": min(sinces, default=None),
    }


def unrouted_read(errors: list[str]) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """The daily unrouted check's state (FLEET_UNROUTED_STATE, its
    `unrouted.json`, scripts/unrouted/unrouted.py): its last run and the owner
    asks and agent promises it found with no receipt. Unset, missing or
    unreadable: unread, never guessed. Missing in a state dir that exists (the
    installer's, before a first run): `installed_at`, the dir's mtime, dates
    the wait for that run."""
    path = os.environ.get("FLEET_UNROUTED_STATE", "")
    if not path:
        return None, {"read": False, "reason": "FLEET_UNROUTED_STATE is not set"}
    try:
        doc = json.loads(Path(path).read_text())
        assert isinstance(doc, dict) and isinstance(doc.get("items", []), list)
    except FileNotFoundError:
        source = {"read": False, "reason": "no unrouted check run recorded"}
        try:
            source["installed_at"] = int(Path(path).parent.stat().st_mtime)
        except OSError:
            pass
        return None, source
    except (OSError, ValueError, AssertionError) as exc:
        errors.append(f"unrouted check state unreadable ({exc.__class__.__name__})")
        return None, {"read": False, "reason": "unrouted check state unreadable"}
    return doc, {"read": True, "reason": None}


def unrouted_items(doc: dict[str, Any] | None) -> list[dict[str, Any]]:
    """One `unrouted` item per ask or promise the check found with no receipt:
    the agent, the day and a one-line quote; the door's receipt, once filed,
    is its state."""
    items = []
    for e in (doc or {}).get("items") or []:
        if not isinstance(e, dict) or not isinstance(e.get("fingerprint"), str):
            continue
        filed = e.get("filed") if isinstance(e.get("filed"), str) else None
        items.append(
            envelope_item(
                UNROUTED_ENVELOPE,
                "unrouted",
                "unrouted",
                e["fingerprint"],
                title=f"{e.get('agent')} {e.get('day')}: {e.get('quote')}",
                since=e.get("at"),
                origin=e.get("agent"),
                acceptance="done, or routed with a receipt",
                state=f"filed {filed}" if filed else "not filed",
                fingerprint=e["fingerprint"],
            )
        )
    return items


def unrouted_stalls(
    doc: dict[str, Any] | None,
    source: dict[str, Any],
    cfg: dict[str, Any] | None,
    now: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The check's dead-man: one row once its last run is `unrouted.hours`
    old (26: a daily job that missed a day), its title naming the first day not
    yet processed (the one after `last_day`, the last day the check processed;
    the next run backfills it on its own). Never run, it counts from the state dir's `installed_at`. Each
    gap the check cut for being past its backfill bound (`gaps` in the state,
    noted by the check and kept for the state's window) is a `gap` row naming
    the days nobody read. `open` counts its listed items."""
    if cfg is None or "unrouted" not in cfg:
        return [], {
            "read": False,
            "reason": "no unrouted thresholds in fleet-stalled.json",
        }
    if doc is None:
        if "installed_at" not in source:
            return [], source
        ran, since = None, source["installed_at"]
    else:
        ran = since = doc.get("ran_at")
        if not isinstance(ran, int) or isinstance(ran, bool):
            return [], {"read": False, "reason": "unrouted check state has no ran_at"}
    window = int(cfg["unrouted"]["hours"] * 3600)
    rows = []
    if now - since >= window:
        title = "the daily unrouted check"
        try:
            last = dt.date.fromisoformat(str((doc or {}).get("last_day")))
            missed = (last + dt.timedelta(days=1)).isoformat()
            title += f": rerun unrouted.py --day {missed}"
        except ValueError:
            pass
        rows.append(
            {
                "source": "unrouted",
                "id": "unrouted-check",
                "home_id": None,
                "title": title,
                "url": None,
                "reason": "no-run",
                "since": since,
                "threshold": window,
                "owner": cfg["unrouted"].get("owner", "firstmate"),
            }
        )
    for gap in (doc or {}).get("gaps") or []:
        try:
            first, last = gap["from"], gap["to"]
            since, days = gap["noted_at"], gap["days"]
            dt.date.fromisoformat(first), dt.date.fromisoformat(last)
        except (KeyError, TypeError, ValueError):
            continue
        if not isinstance(since, int) or isinstance(since, bool):
            continue
        rows.append(
            {
                "source": "unrouted",
                "id": f"unrouted-gap-{first}",
                "home_id": None,
                "title": f"the daily unrouted check did not read {days} day(s):"
                f" {first}..{last}",
                "url": None,
                "reason": "gap",
                "since": since,
                "threshold": 0,
                "owner": cfg["unrouted"].get("owner", "firstmate"),
            }
        )
    listed = len(unrouted_items(doc))
    return rows, {"read": True, "reason": None, "open": listed, "ran_at": ran}


SHAPE_DEFAULTS = {
    "ready_label": "ready",
    "ask_label_prefixes": ["intake:"],
    "id_prefixes": ["shape-", "held-"],
}


def shape_rule(cfg: dict[str, Any], key: str) -> Any:
    return cfg["shape"].get(key, SHAPE_DEFAULTS[key])


def issue_in_shape(issue: dict[str, Any], cfg: dict[str, Any]) -> bool:
    """An open issue is in Shape (decision 0019, stage 3) while it carries an
    owner ask - the `intake:<fingerprint>` receipt label the intake door
    (`file_intake`) puts on what it files - and not yet the `ready` label, the
    shape gate's one mark."""
    if "shape" not in cfg:
        return False
    labels = issue["labels"]
    if shape_rule(cfg, "ready_label").lower() in labels:
        return False
    asks = [p.lower() for p in shape_rule(cfg, "ask_label_prefixes")]
    return any(label.startswith(p) for label in labels for p in asks)


def record_in_shape(rec: dict[str, Any], cfg: dict[str, Any]) -> bool:
    """A backlog record is in Shape while it is a captain-held shaping item: the
    intake shape step's `shape-<key>` (an accepted idea) or Kit's held item
    `held-<fingerprint>` (lifekit-stack#684). Answering it releases the hold or
    closes it, and it leaves Shape."""
    hold = rec.get("hold") or {}
    return (
        rec["state"] == "held"
        and hold.get("kind") == "captain"
        and isinstance(rec.get("id"), str)
        and rec["id"].startswith(tuple(shape_rule(cfg, "id_prefixes")))
    )


def shape_stalls(
    records: list[dict[str, Any]],
    by_home: dict[str, list[dict[str, Any]] | None],
    slugs: set[str],
    pr_cache: dict[str, Any],
    cfg: dict[str, Any],
    now: int,
    state: Path,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Items in Shape longer than `shape.days` (decision 0019, amended
    2026-11-26: Shape stalls on a clock): captain-held shaping items of the
    backlog and open issues that carry an owner ask but not `ready`. An issue
    ages from its creation; a record from its creation date, or, with none,
    from the first run that saw it in Shape (`shape-seen.json` in the state
    dir; a mark is dropped when its home is read and the record has left
    Shape). Getting `ready`, being answered or closed takes an item off."""
    if "shape" not in cfg:
        return [], {
            "read": False,
            "reason": "no shape thresholds in fleet-stalled.json",
        }
    window = int(cfg["shape"]["days"] * 86400)
    owner = cfg["shape"].get("owner", "firstmate")
    rows: list[dict[str, Any]] = []
    listed = 0
    sinces: list[int] = []
    path = state / "shape-seen.json"
    marks = load_cache(path)
    kept: dict[str, Any] = {}
    shaping = [r for r in records if record_in_shape(r, cfg)]
    for rec in shaping:
        key = f"{rec['home_id']}\t{rec['id']}"
        mark = marks.get(key)
        kept[key] = mark if isinstance(mark, int) and mark <= now else now
    for key, mark in marks.items():
        if key not in kept and by_home.get(key.split("\t", 1)[0], []) is None:
            kept[key] = mark  # its home was not read: keep the clock
    if kept != marks:
        save_cache(path, kept)
    for rec in shaping:
        listed += 1
        created = parse_time(f"{rec['created']}T00:00:00Z") if rec["created"] else None
        since = (
            created if created is not None else kept[f"{rec['home_id']}\t{rec['id']}"]
        )
        sinces.append(since)
        if now - since < window:
            continue
        rec["stalled"] = stall(since, window, owner)
        rows.append(
            {
                "source": "shape",
                "id": rec["id"],
                "home_id": rec["home_id"],
                "title": rec["title"],
                "url": None,
                "reason": "not-ready",
                "since": since,
                "threshold": window,
                "owner": owner,
            }
        )
    missing, capped = [], []
    for slug in sorted(slugs):
        issues = current_issues(pr_cache.get(slug), now)
        if issues is None:
            missing.append(slug)
            continue
        if len(issues) >= ISSUE_LIMIT:
            capped.append(slug)
        for issue in issues:
            if not issue_in_shape(issue, cfg) or issue.get("created") is None:
                continue
            if waits_outside(issue, cfg):  # an external wait, not shaping work
                continue
            listed += 1
            sinces.append(issue["created"])
            if now - issue["created"] < window:
                continue
            rows.append(
                {
                    "source": "shape",
                    "id": f"{slug}#{issue['number']}",
                    "home_id": None,
                    "title": issue["title"],
                    "url": issue["url"],
                    "reason": "not-ready",
                    "since": issue["created"],
                    "threshold": window,
                    "owner": issue_owner(slug, issue["labels"], cfg),
                }
            )
    if any(v is None for v in by_home.values()):
        source = {"read": False, "reason": "a home's backlog is unreadable"}
    elif not os.environ.get("FLEET_GH", "gh"):
        source = {"read": False, "reason": "FLEET_GH is empty"}
    elif missing or capped:
        source = {"read": False, "reason": issues_unread(missing, capped)}
    else:
        source = {"read": True, "reason": None}
    return rows, {**source, "open": listed, "oldest": min(sinces, default=None)}


# --- queue truth (issue 1020) ---------------------------------------------------

# A row's issue named at the start of its title, as the fleet writes ship rows
# (`basket#224`, `memory#149 https://.../pull/153`): a short repo name or
# owner/name, then the number. An issue named later in the title is prose.
TITLE_ISSUE_RE = re.compile(
    r"^([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)?)#([0-9]+)(?![A-Za-z0-9_#/-])"
)


TRUTH_NOTE = "a repo no backlog row of any age names in any home is not checked"


def repo_names(rows: list[dict[str, Any]]) -> dict[str, str]:
    """Each spelling a row's title may use for a project -> its owner/name: the
    project's own spelling, its slug, and the short name of either."""
    names: dict[str, str] = {}
    for p in rows:
        slug = p.get("github")
        if not slug:
            continue
        for name in (slug, p["repo"]):
            if name:
                names.setdefault(name, slug)
                names.setdefault(name.rsplit("/", 1)[-1], slug)
    return names


def record_issue(rec: dict[str, Any], names: dict[str, str]) -> tuple[str | None, bool]:
    """The issue a backlog record builds, as `owner/name#n`, and whether its
    repo is known: the record's first GitHub issue link, else the issue its
    title starts with, its repo resolved through `names` (unresolved: the
    title's own spelling, False). (None, False) when it names none."""
    if rec.get("issues"):
        return rec["issues"][0], True
    m = TITLE_ISSUE_RE.match(rec.get("title") or "")
    if not m:
        return None, False
    slug = names.get(m[1])
    return (f"{slug}#{m[2]}", True) if slug else (f"{m[1]}#{m[2]}", False)


def open_issue_lists(
    slugs: set[str], pr_cache: dict[str, Any], now: int
) -> tuple[dict[str, dict[int, dict[str, Any]]], list[str], list[str]]:
    """Each project's open issues by number, from what the open-PR refresh
    read, and the projects whose list is missing, not current or hit
    ISSUE_LIMIT (an issue past the limit is neither seen open nor known
    closed)."""
    lists: dict[str, dict[int, dict[str, Any]]] = {}
    missing, capped = [], []
    for slug in sorted(slugs):
        issues = current_issues(pr_cache.get(slug), now)
        if issues is None:
            missing.append(slug)
        elif len(issues) >= ISSUE_LIMIT:
            capped.append(slug)
        else:
            lists[slug] = {i["number"]: i for i in issues}
    return lists, missing, capped


def truth_side(offenders: list[dict[str, Any]], why: list[str]) -> dict[str, Any]:
    """One side of the section: the offenders and their count when every
    source it needs was read, else `read: false` with no count - a source
    that could not be read is never a zero."""
    if why:
        return {
            "read": False,
            "reason": "; ".join(why),
            "count": None,
            "offenders": None,
        }
    return {
        "read": True,
        "reason": None,
        "count": len(offenders),
        "offenders": offenders,
    }


def queue_truth(
    records: list[dict[str, Any]],
    by_home: dict[str, list[dict[str, Any]] | None],
    capped_homes: set[str],
    rows: list[dict[str, Any]],
    old: list[dict[str, Any]],
    pr_cache: dict[str, Any],
    cfg: dict[str, Any] | None,
    pattern: re.Pattern[str] | None,
    now: int,
) -> dict[str, Any]:
    """Whether the queue says what a worker can pick up (issue 1020): (a) every
    queued ship row with no hold whose issue is not open and labelled ready,
    and (b) every open ready issue of a project with no row, or whose rows are
    all done. Built from what this run already read - every home's backlog
    (`records`, done rows of any age included) and the projects' open issues
    with their labels - so it reads nothing more and writes nothing. `rows`
    are the projects and `old` the repos only old done rows name: a repo no
    backlog row of any age names is not checked, as the section's `note`
    says, and nor are the ready issues of an `old` repo whose issues were not
    read (the note names it; a queued row naming one of its issues leaves the
    rows side unread)."""
    ready = str(((cfg or {}).get("shape") or {}).get("ready_label") or "ready").lower()
    names = repo_names(rows + old)
    current = {p["github"] for p in rows if p.get("github")}
    slugs = current | {p["github"] for p in old if p.get("github")}
    lists, missing, capped = open_issue_lists(slugs, pr_cache, now)
    skipped = [s for s in missing if s not in current]
    missing = [s for s in missing if s in current]
    needed: list[str] = []
    common = []
    if any(v is None for v in by_home.values()):
        common.append("a home's backlog is unreadable")
    for home_id in sorted(capped_homes):
        common.append(f"{home_id} backlog list hit its {LIST_LIMIT}-row limit")
    if not os.environ.get("FLEET_GH", "gh"):
        common.append("FLEET_GH is empty")
    elif not slugs:
        common.append("no registered project has a GitHub repo")
    elif reason := issues_unread(missing, capped):
        common.append(reason)

    queued_bad: list[dict[str, Any]] = []
    by_issue: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        ref, known = record_issue(rec, names)
        if ref and known:
            by_issue.setdefault(ref, []).append(rec)
        if rec.get("kind") != "ship" or rec.get("state") != "queued" or rec.get("hold"):
            continue
        issue = None
        slug, _, number = (ref or "").rpartition("#")
        if ref is None:
            why = "no-issue"
        elif not known or slug not in slugs:
            why = "unknown-repo"  # no registered project's issues to check
        elif slug not in lists:
            if slug in skipped and slug not in needed:
                needed.append(slug)
            continue  # its project's list is unread: the side says so
        else:
            issue = lists[slug].get(int(number))
            if issue is None:
                why = "not-open"
            elif ready not in issue["labels"]:
                why = "not-ready"
            else:
                continue
        queued_bad.append(
            {
                "id": rec["id"],
                "home_id": rec["home_id"],
                "title": rec["title"],
                "issue": ref,
                "url": issue["url"] if issue else None,
                "reason": why,
            }
        )

    ready_bad: list[dict[str, Any]] = []
    for slug in sorted(lists):
        for number in sorted(lists[slug]):
            issue = lists[slug][number]
            if ready not in issue["labels"]:
                continue
            linked = by_issue.get(f"{slug}#{number}", [])
            if any(r.get("state") != "done" for r in linked):
                continue
            ready_bad.append(
                {
                    "issue": f"{slug}#{number}",
                    "title": issue["title"],
                    "url": issue["url"],
                    "reason": "row-done" if linked else "no-row",
                    "rows": sorted(f"{r['home_id']}/{r['id']}" for r in linked),
                }
            )
    queued_bad.sort(key=lambda o: (o["home_id"], o["id"]))
    rows_why = common + ([issues_unread(needed, [])] if needed else [])
    sides = {
        "rows": truth_side(queued_bad, rows_why),
        "issues": truth_side(ready_bad, common),
    }
    unread = [name for name, side in sides.items() if not side["read"]]
    note = TRUTH_NOTE + (
        f"; issues not read for {', '.join(skipped)}, named only by old done"
        " rows, so their ready issues are not checked"
        if skipped
        else ""
    )
    section = {
        "read": not unread,
        "reason": None if not unread else "unread: " + ", ".join(unread),
        "ready_label": ready,
        "note": note,
        **sides,
    }
    if pattern and pattern.search(json.dumps(section)):
        return {
            "read": False,
            "reason": "withheld: it looks like it holds a credential",
            "ready_label": ready,
            "note": TRUTH_NOTE,
            "rows": truth_side([], ["withheld"]),
            "issues": truth_side([], ["withheld"]),
        }
    return section


INSTALLED_PROM_FRESH = 3600  # the gauge rewrites it every 5 minutes
INSTALLED_LINE = re.compile(
    r'^lifekit_component_behind(_since_seconds)?\{component="([a-z0-9][a-z0-9-]*)"\}'
    r" (-?[0-9]+)$"
)


def installed_stalls(
    cfg: dict[str, Any] | None, now: int, state: Path | None = None
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """An installed component is stalled when origin/main has changed a path it
    owns for longer than `installed.behind_hours` without its installer running
    (issue 689). Read from the release gauge's textfile (FLEET_INSTALLED_PROM):
    `lifekit_component_behind` 1 with `_since_seconds`, the commit time of the
    oldest change not installed. A component with no stamp (-1) has no commit to
    age, so the first run that saw it unstamped starts its clock
    (`installed-unstamped.json` in the state dir; a mark is dropped once the
    component is stamped) and it is a row (`unstamped`) after the same
    `behind_hours`; without a state dir it stays unknown. A file that is unset,
    unreadable or not rewritten within the hour is unread: an age is never
    guessed."""
    path = os.environ.get("FLEET_INSTALLED_PROM", "")
    if cfg is None or "installed" not in cfg:
        return [], {
            "read": False,
            "reason": "no installed thresholds in fleet-stalled.json",
        }
    if not path:
        return [], {"read": False, "reason": "FLEET_INSTALLED_PROM is not set"}
    try:
        prom = Path(path)
        age = now - int(prom.stat().st_mtime)
        text = prom.read_text()
    except (OSError, UnicodeDecodeError):
        return [], {"read": False, "reason": "installed-commit gauge unreadable"}
    if age > INSTALLED_PROM_FRESH:
        return [], {"read": False, "reason": "installed-commit gauge is stale"}
    behind: dict[str, int] = {}
    since: dict[str, int] = {}
    for line in text.splitlines():
        m = INSTALLED_LINE.match(line.strip())
        if m:
            (since if m.group(1) else behind)[m.group(2)] = int(m.group(3))
    window = int(cfg["installed"]["behind_hours"] * 3600)
    owner = cfg["installed"].get("owner", "firstmate")
    lagging = [since[n] for n in behind if behind[n] == 1 and n in since]
    unstamped: list[str] = []
    marks: dict[str, int] = {}
    if state is not None:
        path_marks = state / "installed-unstamped.json"
        seen = load_cache(path_marks)
        unstamped = sorted(n for n in behind if behind[n] == -1)
        for name in unstamped:
            mark = seen.get(name)
            marks[name] = mark if isinstance(mark, int) and mark <= now else now
        if marks != seen:
            save_cache(path_marks, marks)
    rows = [
        {
            "source": "installed",
            "id": name,
            "home_id": None,
            "title": name,
            "url": None,
            "reason": "behind-main",
            "since": since[name],
            "threshold": window,
            "owner": owner,
        }
        for name in sorted(behind)
        if behind[name] == 1 and name in since and now - since[name] >= window
    ]
    rows += [
        {
            "source": "installed",
            "id": name,
            "home_id": None,
            "title": name,
            "url": None,
            "reason": "unstamped",
            "since": marks[name],
            "threshold": window,
            "owner": owner,
        }
        for name in unstamped
        if now - marks[name] >= window
    ]
    waiting = lagging + [marks[n] for n in unstamped]
    return rows, {
        "read": True,
        "reason": None,
        "open": len(waiting),
        "oldest": min(waiting, default=None),
    }


CRON_CACHE = "scheduled-gateway.json"
CRON_CACHE_FRESH = 3600
CRON_FAILED = ("error", "failed")
CRON_MANIFEST = "lifekit-fleet-scheduled.json"


def declared_crons(
    live: set[str],
) -> tuple[list[dict[str, Any]], int | None]:
    """The cron rows the repo declares (the manifest `scheduled.py manifest`
    wrote at install, FLEET_SCHEDULED_MANIFEST) that no live row carries, and
    when that manifest was installed. Nothing when the manifest is unread."""
    named = os.environ.get("FLEET_SCHEDULED_MANIFEST")
    path = Path(named) if named else Path(__file__).resolve().parent / CRON_MANIFEST
    doc = load_cache(path)
    try:
        installed = int(path.stat().st_mtime)
    except OSError:
        return [], None
    declared = doc.get("cron")
    if not isinstance(declared, list):
        return [], None
    return [
        c
        for c in declared
        if isinstance(c, dict)
        and isinstance(c.get("name"), str)
        and c["name"] not in live
    ], installed


def cron_stalls(
    cfg: dict[str, Any] | None, now: int, state: Path
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """An enabled OpenClaw cron job is stalled when its last run failed
    `cron.failed_runs` times in a row (`consecutiveErrors`; a failed last run
    with no count is one), or its next run time passed more than
    `cron.late_hours` ago (a job that should have fired and did not). One row
    per job, the failure first, owned by its agent when that is an owner. A cron
    row the repo declares that the gateway does not list at all (`run-missing`,
    issue 829) is stalled too, since the install that declared it, owned by its
    declaring script's agent. Read
    from the gateway rows `scheduled.py gateway` caches in the state directory;
    a missing, unreadable or stale cache leaves the source unread, never read
    as healthy."""
    if cfg is None or "cron" not in cfg:
        return [], {"read": False, "reason": "no cron thresholds in fleet-stalled.json"}
    doc = load_cache(state / CRON_CACHE)
    read, jobs = doc.get("cron_read_epoch"), doc.get("cron")
    if not isinstance(jobs, list) or not isinstance(read, int):
        return [], {"read": False, "reason": "no cron rows cached yet"}
    if now - read > CRON_CACHE_FRESH:
        return [], {"read": False, "reason": "cached cron rows are stale"}
    need = cfg["cron"]["failed_runs"]
    late = int(cfg["cron"]["late_hours"] * 3600)
    fallback = cfg["cron"].get("owner", "firstmate")
    rows: list[dict[str, Any]] = []
    for job in jobs:
        if not isinstance(job, dict) or not job.get("enabled"):
            continue
        name, agent = job.get("name"), job.get("agent")
        if not isinstance(name, str):
            continue
        failures = job.get("failures")
        if not isinstance(failures, int):
            failures = 1 if job.get("result") in CRON_FAILED else 0
        elif job.get("result") not in CRON_FAILED:
            failures = 0
        due = job.get("next")
        if failures >= need:
            reason, since, threshold = "run-failed", job.get("last") or now, 0
        elif isinstance(due, int) and now - due > late:
            reason, since, threshold = "run-late", due, late
        else:
            continue
        rows.append(
            {
                "source": "cron",
                "id": f"{agent}:{name}" if agent else name,
                "home_id": None,
                "title": one_line(name, TITLE_CUT),
                "url": None,
                "reason": reason,
                "since": since,
                "threshold": threshold,
                "owner": agent if agent in cfg["owners"] else fallback,
            }
        )
    names = {j["name"] for j in jobs if isinstance(j, dict) and "name" in j}
    absent, installed = declared_crons(names)
    for c in absent:
        agent = c.get("agent") if isinstance(c.get("agent"), str) else None
        rows.append(
            {
                "source": "cron",
                "id": f"{agent}:{c['name']}" if agent else c["name"],
                "home_id": None,
                "title": one_line(c["name"], TITLE_CUT),
                "url": None,
                "reason": "run-missing",
                "since": installed or now,
                "threshold": 0,
                "owner": agent if agent in cfg["owners"] else fallback,
            }
        )
    return rows, {"read": True, "reason": None, "open": len(jobs)}


def spool_stall(
    cfg: dict[str, Any] | None,
    key: str,
    store: str,
    kind: str,
    spool: dict[str, Any] | None,
    unread: str,
    window: int,
    now: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """A spooled item that has waited past its threshold (decision 0019: a
    hand-off held at the Capture stage). One row per spool at most, the oldest
    item's, with that item's attempts and last reason (null where the store
    keeps none); `open` counts every item waiting, stalled or not. The row is
    `kind` at stage `capture`; the store is a detail field. A spool that was
    not read (`spool` is None, `unread` says why) is never read as empty."""
    if spool is None:
        return [], {"read": False, "reason": unread}
    source = {
        "read": True,
        "reason": None,
        "open": spool["pending"],
        "oldest": spool["oldest_epoch"],
    }
    since, first = spool["oldest_epoch"], spool.get("oldest") or {}
    if not since or now - since < window:
        return [], source
    title = one_line(first.get("title"), TITLE_CUT) or store
    return [
        {
            "source": f"{store}-spool",
            "id": one_line(first.get("key"), TITLE_CUT) or f"oldest-{since}",
            "home_id": None,
            "title": title,
            "url": None,
            "reason": "spool-aged",
            "since": since,
            "threshold": window,
            "owner": (cfg or {}).get(key, {}).get("owner", "firstmate"),
            "kind": kind,
            "stage": "capture",
            "store": f"{store}-door",
            "state": "spooled",
            "attempts": first.get("attempts")
            if isinstance(first.get("attempts"), int)
            else None,
            "last_reason": one_line(first.get("last_reason"), TITLE_CUT),
            "pending": spool["pending"],
        }
    ], source


def intake_spool_stalls(
    cfg: dict[str, Any] | None, spool: dict[str, Any] | None, now: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The intake door's spool is stalled once its oldest hand-off has waited
    `intake_spool.hours` (the door retries every ten minutes, so a hand-off
    this old keeps failing: an unknown project, a devclaw that refuses it)."""
    if cfg is None or "intake_spool" not in cfg:
        return [], {
            "read": False,
            "reason": "no intake_spool thresholds in fleet-stalled.json",
        }
    return spool_stall(
        cfg,
        "intake_spool",
        "intake",
        "idea",
        spool,
        "intake spool unreadable or not read",
        int(cfg["intake_spool"]["hours"] * 3600),
        now,
    )


def ops_spool_stalls(
    cfg: dict[str, Any] | None, spool: dict[str, Any] | None, now: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The ops door's escalation spool is stalled once its oldest Tier 2 call
    has waited `ops_spool.minutes` (the host drainer runs every minute)."""
    if cfg is None or "ops_spool" not in cfg:
        return [], {
            "read": False,
            "reason": "no ops_spool thresholds in fleet-stalled.json",
        }
    return spool_stall(
        cfg,
        "ops_spool",
        "ops",
        "ops",
        spool,
        "FLEET_OPS_SPOOL_DIR is not set or the spool is unreadable",
        int(cfg["ops_spool"]["minutes"] * 60),
        now,
    )


# --- the intake index (issue 740) ---------------------------------------------------
#
# The intake index (`index.md`, FLEET_INTAKE_INDEX) holds one row per judged item,
# written only by skills/video-eval/video.py; the shape step adds `status` and `ref`
# to a row it took on. An index row is an item of kind `idea`; its stage is where
# the row itself says it waits, and a row someone else owns, or one that is done,
# is no item here:
#
#   Capture   no verdict yet: captured, waiting to be evaluated
#   Evaluate  `park`: judged, held until its `recheck` date
#   Shape     `accept` or `adopt` with no `status`: nothing has opened its shaping
#             item (a `shaping` row is that item, counted by the Shape clock; a
#             `handed-off` row is the issue's, a `dropped` one is done)
#
# `drop` is done. The store (`intake-index`) is a detail field of each item.

INTAKE_INDEX_COLUMNS = (
    "date",
    "kind",
    "origin",
    "category",
    "source",
    "title",
    "gist",
    "verdict",
    "reason",
    "project",
    "recheck",
    "next step or why",
    "rubric",
    "report",
)
INTAKE_INDEX_MARKS = ("status", "ref")
INTAKE_ENVELOPE = {"owner": "firstmate", "class": "unclear", "store": "intake-index"}
INTAKE_KIND = "idea"
INTAKE_STAGES = ("capture", "evaluate", "shape")
# (stage, native state) of a row by its verdict.
INTAKE_VERDICT_STAGE = {
    "": ("capture", "captured"),
    "park": ("evaluate", "parked"),
    "accept": ("shape", "accepted"),
    "adopt": ("shape", "accepted"),
}
# The threshold key and the stalled reason of each stage's rule.
INTAKE_RULES = {
    "capture": ("hours", "evaluate-pending"),
    "evaluate": ("recheck_grace_hours", "recheck-due"),
    "shape": ("hours", "not-shaped"),
}


def check_intake_block(block: Any, owners: list[str]) -> None:
    """The `intake` block: `owner`, then `idea`, the item kind, keyed by stage
    (`capture.hours`, `evaluate.recheck_grace_hours`, `shape.hours`); a stage
    left out has no rule. Never keyed by store."""
    assert isinstance(block, dict) and block.get("owner", "firstmate") in owners
    assert set(block) <= {"owner", INTAKE_KIND}
    kind = block.get(INTAKE_KIND, {})
    assert isinstance(kind, dict) and set(kind) <= set(INTAKE_STAGES)
    for stage, rule in kind.items():
        key = INTAKE_RULES[stage][0]
        assert isinstance(rule, dict) and set(rule) == {key}
        value = rule[key]
        assert isinstance(value, (int, float)) and not isinstance(value, bool)
        assert value >= 0 if stage == "evaluate" else value > 0


def intake_index_read(
    errors: list[str],
) -> tuple[list[dict[str, Any]] | None, dict[str, Any]]:
    """The index's open rows (FLEET_INTAKE_INDEX), each `{stage, state, native,
    title, since, recheck, ...}`. Unset, missing or unreadable, or holding a table
    row of a width this does not know (the rubric's columns changed): unread,
    never guessed as empty."""
    path = os.environ.get("FLEET_INTAKE_INDEX", "")
    if not path:
        return None, {"read": False, "reason": "FLEET_INTAKE_INDEX is not set"}
    try:
        text = Path(path).read_text()
    except OSError as exc:
        errors.append(f"intake index unreadable ({exc.__class__.__name__})")
        return None, {"read": False, "reason": "intake index unreadable"}
    names = INTAKE_INDEX_COLUMNS + INTAKE_INDEX_MARKS
    newest: dict[str, dict[str, str]] = {}
    for line in text.splitlines():
        if not line.startswith("| ") or line.startswith("| date |"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if set(cells) == {"---"}:
            continue
        if len(cells) not in (len(INTAKE_INDEX_COLUMNS), len(names)):
            errors.append("intake index has a row of an unknown width: not read")
            return None, {"read": False, "reason": "intake index row of unknown width"}
        row = dict(zip(names, cells))
        newest[row["source"]] = row  # the index only grows: the last judging counts
    rows = []
    for row in newest.values():
        verdict = INTAKE_VERDICT_STAGE.get(row["verdict"])
        if verdict is None or row.get("status"):
            continue
        stage, state = verdict
        recheck = parse_time(f"{row['recheck']}T00:00:00Z") if row["recheck"] else None
        rows.append(
            {
                "stage": stage,
                "state": state,
                "native": f"{row['source']}@{row['rubric']}",
                "title": row["title"] or row["source"],
                "url": row["source"] if row["source"].startswith("http") else None,
                "origin": row["origin"],
                "since": parse_time(f"{row['date']}T00:00:00Z"),
                "recheck": recheck,
            }
        )
    return rows, {"read": True, "reason": None}


def intake_index_items(rows: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """One `idea` item per open index row: its stage (`Capture`, `Evaluate` or
    `Shape`), `since` the row's date, its A2A state `submitted` with the
    index's own word (`captured`, `parked`, `accepted`) in `native_state`."""
    return [
        envelope_item(
            INTAKE_ENVELOPE,
            "intake-index",
            INTAKE_KIND,
            r["native"],
            title=r["title"],
            ref=r["url"],
            since=r["since"],
            origin=r["origin"],
            state=r["state"],
            stage=r["stage"].capitalize(),
        )
        for r in rows or []
    ]


def intake_index_stalls(
    rows: list[dict[str, Any]] | None,
    source: dict[str, Any],
    cfg: dict[str, Any] | None,
    now: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The three index rules, keyed by kind and stage in `intake.idea`: a row
    with no verdict for `capture.hours` (`evaluate-pending`, from its date), a
    parked row whose `recheck` date passed `evaluate.recheck_grace_hours` ago
    (`recheck-due`, from the recheck date), and an `accept` or `adopt` row with
    no `status` for `shape.hours` (`not-shaped`, from its date: it counts rows
    from before the shaper's `.shape-since` too). The source's `open` and
    `oldest` count every open row, stalled or not, with the same per stage."""
    if cfg is None or "intake" not in cfg:
        return [], {
            "read": False,
            "reason": "no intake thresholds in fleet-stalled.json",
        }
    if rows is None:
        return [], source
    rules = cfg["intake"].get(INTAKE_KIND, {})
    owner = cfg["intake"].get("owner", "firstmate")
    out = []
    for r in rows:
        stage = r["stage"]
        if stage not in rules:
            continue
        key, reason = INTAKE_RULES[stage]
        window = int(rules[stage][key] * 3600)
        since = r["recheck"] if stage == "evaluate" else r["since"]
        if since is None or now - since < window:
            continue
        out.append(
            {
                "source": "intake-index",
                "id": r["native"],
                "home_id": None,
                "title": one_line(r["title"], TITLE_CUT),
                "url": r["url"],
                "reason": reason,
                "since": since,
                "threshold": window,
                "owner": owner,
                "kind": INTAKE_KIND,
                "stage": stage,
                "store": "intake-index",
                "state": r["state"],
            }
        )

    def tally(mine: list[dict[str, Any]]) -> dict[str, Any]:
        sinces = [r["since"] for r in mine if r["since"] is not None]
        return {"open": len(mine), "oldest": min(sinces, default=None)}

    return out, {
        "read": True,
        "reason": None,
        **tally(rows),
        "stages": {
            s: tally([r for r in rows if r["stage"] == s]) for s in INTAKE_STAGES
        },
    }


DEPLOY_STATES = ("ok", "needs-host-step", "failed")


def deploy_stalls(
    cfg: dict[str, Any] | None, now: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """How the last deploy ended (issue 844): scripts/lib/deploy-state.sh writes
    `deploy-state.json` (FLEET_DEPLOY_STATE) at the end of every deploy, with a
    state of `ok`, `needs-host-step` (everything the deploy owns passed; an
    installer still has to run on the host, `steps` carries its exact command)
    or `failed`. The two that are not `ok` are one row each once they are older
    than `deploy.hours`, the row's title naming the components, so a deploy that
    only waits on a host step reads as that on the fleet page, not as a red
    deploy. The next deploy rewrites the file, which clears the row. A file
    unset, unreadable or of a shape this does not know is unread: the state is
    never guessed."""
    path = os.environ.get("FLEET_DEPLOY_STATE", "")
    if cfg is None or "deploy" not in cfg:
        return [], {
            "read": False,
            "reason": "no deploy thresholds in fleet-stalled.json",
        }
    if not path:
        return [], {"read": False, "reason": "FLEET_DEPLOY_STATE is not set"}
    try:
        doc = json.loads(Path(path).read_text())
        state, at = doc["state"], doc["at"]
        assert state in DEPLOY_STATES
        assert isinstance(at, int) and not isinstance(at, bool)
        steps = doc.get("steps", [])
        assert isinstance(steps, list)
    except (OSError, ValueError, KeyError, TypeError, AssertionError):
        return [], {"read": False, "reason": "deploy state unreadable"}
    window = int(cfg["deploy"]["hours"] * 3600)
    source = {"read": True, "reason": None, "state": state}
    if state == "ok" or now - at < window:
        return [], source
    # Every step left is one the deploy could not install (issue 845): a root
    # installer, or a no-root one that did not complete in that deploy.
    components = sorted(
        str(step["component"])
        for step in steps
        if isinstance(step, dict) and step.get("component")
    )
    if state == "needs-host-step":
        title = "deploy: " + (", ".join(components) or "installer")
        reason = "needs-host-step"
    else:
        title = "last deploy"
        reason = "deploy-failed"
    return [
        {
            "source": "deploy",
            "id": state,
            "home_id": None,
            "title": one_line(title, 200),
            "url": None,
            "reason": reason,
            "since": at,
            "threshold": window,
            "owner": cfg["deploy"].get("owner", "ops"),
        }
    ], source


def learnharness_stalls(
    cfg: dict[str, Any] | None, now: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The LearnHarness record's copy on the host is stalled when its last pull
    from the PC that succeeded is older than `learnharness.hours`
    (issue 691). learnharness-sync writes that pull's UTC time, as
    `YYYY-MM-DDTHH:MM:SSZ`, to `.synced-at` beside the data
    (FLEET_LEARNHARNESS_SYNCED); a failed pull leaves it as it was. The record
    is a record, not an item store: one freshness row at most, no envelope. A
    file unset, absent (never synced since install) or of a shape this does
    not know is unread: an age is never guessed."""
    path = os.environ.get("FLEET_LEARNHARNESS_SYNCED", "")
    if cfg is None or "learnharness" not in cfg:
        return [], {
            "read": False,
            "reason": "no learnharness thresholds in fleet-stalled.json",
        }
    if not path:
        return [], {"read": False, "reason": "FLEET_LEARNHARNESS_SYNCED is not set"}
    try:
        text = Path(path).read_text().strip()
    except FileNotFoundError:
        return [], {
            "read": False,
            "reason": "learnharness never synced (no .synced-at)",
        }
    except (OSError, ValueError):
        return [], {"read": False, "reason": "learnharness .synced-at unreadable"}
    try:
        assert SYNCED_AT_RE.match(text)
        at = int(dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())
    except (ValueError, AssertionError):
        return [], {"read": False, "reason": "learnharness .synced-at unreadable"}
    window = int(cfg["learnharness"]["hours"] * 3600)
    source = {"read": True, "reason": None, "synced_at": at}
    if now - at < window:
        return [], source
    return [
        {
            "source": "learnharness",
            "id": "learnharness",
            "home_id": None,
            "title": "LearnHarness record",
            "url": None,
            "reason": "not-synced",
            "since": at,
            "threshold": window,
            "owner": cfg["learnharness"].get("owner", "firstmate"),
        }
    ], source


def stalled_section(
    rows: list[dict[str, Any]], owners: list[str]
) -> list[dict[str, Any]]:
    """The stalled rows grouped by owner, one group per configured owner (a
    count of 0 is shown), the oldest first inside a group."""
    groups = []
    for owner in owners:
        items = sorted(
            (r for r in rows if r["owner"] == owner),
            key=lambda r: (r["since"], r["source"], r["id"]),
        )
        groups.append(
            {
                "owner": owner,
                "count": len(items),
                "items": [{k: v for k, v in r.items() if k != "owner"} for r in items],
            }
        )
    return groups


# --- problems --------------------------------------------------------------------

PROBLEMS_SHOWN = 3
PROBLEM_TITLE_CUT = 50
PROBLEM_SOURCE_KEY = {
    "backlog": "backlog",
    "issue": "github",
    "job": "jobq",
    "thread": "a2a",
    "clip": "clip",
    "scout": "scout",
    "scout-judge": "scout_judge",
    "held": "kit_held",
    "unrouted": "unrouted",
    "installed": "installed",
    "deploy": "deploy",
    "learnharness": "learnharness",
    "shape": "shape",
    "doc": "doc_door",
    "needs-you": "needs_you",
    "finance": "finance",
    "devclaw": "devclaw",
    "note": "inbox",
    "cron": "cron",
    "intake-spool": "intake_spool",
    "ops-spool": "ops_spool",
    "intake-index": "intake",
}
PROBLEM_PHRASE = {
    "no-status-line": "silent",
    "no-update": "no update",
    "attempts-exhausted": "job failed",
    "waiting": "job waiting",
    "past-deadline": "past deadline",
    "no-turn": "thread quiet",
    "no-post": "no post",
    "buffer-short": "buffer short",
    "failed-old": "failed source",
    "running-stuck": "source stuck running",
    "pending-aged": "intake aging",
    "no-output": "no output",
    "not-judged": "not judged",
    "not-filed": "held, not filed",
    "no-run": "check not run",
    "gap": "days not checked",
    "behind-main": "behind main",
    "unstamped": "never installed",
    "needs-host-step": "needs host step",
    "deploy-failed": "failed",
    "not-synced": "not synced",
    "not-ready": "stuck in Shape",
    "open": "document open",
    "idle": "idle",
    "unacknowledged": "not acknowledged",
    "run-failed": "cron failing",
    "run-late": "cron late",
    "run-missing": "cron missing",
    "spool-aged": "held in spool",
    "evaluate-pending": "waiting to be evaluated",
    "recheck-due": "recheck due",
    "not-shaped": "accepted, not shaped",
    "pending": "pending",
}


def problem_line(shown: list[dict[str, Any]], more: int) -> str:
    """The one brief line: `Problems: <what> (<owner>, <n>d); ...; +<N> more`."""
    parts = [f"{p['label']} ({p['owner']}, {p['age_days']}d)" for p in shown]
    if more:
        parts.append(f"+{more} more")
    return "Problems: " + "; ".join(parts)


def problems(
    rows: list[dict[str, Any]] | None,
    sources: dict[str, Any] | None,
    state: Path,
    now: int,
    errors: list[str],
) -> dict[str, Any] | None:
    """The problems of the day, mechanically, from the stalled rows (red CI is
    not read by the publisher, so it is not here): `{count, shown, more, line}`
    with the three oldest first, or None when there is none.

    A problem's age counts from the first run that saw it. The first-seen mark
    lives in this publisher's state (`problems-seen.json`) and is dropped only
    when a run reads the problem's source and no longer finds it, so the age
    resets only when the problem clears; a source that could not be read this
    run keeps its marks. Unreadable stalled thresholds or mark file: None
    (and an `errors[]` line from its own reader or here), never a guess."""
    if rows is None:
        return None
    path = state / "problems-seen.json"
    try:
        marks = json.loads(path.read_text()) if path.exists() else {}
        assert isinstance(marks, dict)
    except (OSError, ValueError, AssertionError):
        errors.append("problems-seen.json unreadable: no problems line")
        return None
    current = {f"{r['source']}:{r.get('home_id')}:{r['id']}": r for r in rows}
    kept: dict[str, Any] = {}
    for key, mark in marks.items():
        source = key.split(":", 1)[0]
        read = ((sources or {}).get(PROBLEM_SOURCE_KEY.get(source, ""), {})).get("read")
        if key in current or not read:
            kept[key] = mark
    for key in current:
        mark = kept.get(key)
        if not isinstance(mark, dict) or not isinstance(mark.get("first_seen"), int):
            kept[key] = {"first_seen": now}
    if kept != marks:
        save_cache(path, kept)
    found = []
    for key, row in current.items():
        first = kept[key]["first_seen"]
        title = one_line(row.get("title"), PROBLEM_TITLE_CUT) or row["id"]
        found.append(
            {
                "source": row["source"],
                "id": row["id"],
                "home_id": row.get("home_id"),
                "owner": row["owner"],
                "reason": row["reason"],
                "label": f"{title} {PROBLEM_PHRASE.get(row['reason'], 'stalled')}",
                "url": row.get("url"),
                "first_seen": first,
                "age_days": max(0, now - first) // 86400,
            }
        )
    if not found:
        return None
    found.sort(key=lambda p: (p["first_seen"], p["source"], p["id"]))
    shown, more = found[:PROBLEMS_SHOWN], max(0, len(found) - PROBLEMS_SHOWN)
    return {
        "count": len(found),
        "shown": shown,
        "more": more,
        "line": problem_line(shown, more),
    }


# --- clip feed parsing -----------------------------------------------------------

CHANNEL_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def feed_epoch(value: Any) -> int | None:
    if not isinstance(value, str):
        return None
    try:
        when = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    return int(when.timestamp())


def feed_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


# --- goal outcomes ---------------------------------------------------------------

GOALS_CONFIG = ("fleet-goals.json", "lifekit-fleet-goals.json")
GOAL_SHOWN = 20  # outcomes listed per goal; landed_count counts them all
GOAL_PR_BUDGET = 15  # seconds of gh reads per run for PRs not yet cached
GOAL_TEXT_CUT = 240
GOAL_HEADING_RE = re.compile(r"^## \d+\. .+$", re.M)
PULL_URL_RE = re.compile(
    r"https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/(\d+)"
)
DONE_WHEN_RE = re.compile(r"^[\s>*_#-]*done when\b[\s*_]*:?[\s*_]*(.*)$", re.I)
BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?(.*\S)\s*$")


def goals_config(errors: list[str]) -> dict[str, Any] | None:
    """The goal-to-source map (fleet-goals.json beside this script, or
    FLEET_GOALS_CONFIG), or None with an `errors` line when it is missing or
    malformed. A repo or store maps to at most one goal, and never a machine
    repo: the fleet's own repos are how the work is done, not an outcome."""
    here = Path(__file__).resolve().parent
    named = os.environ.get("FLEET_GOALS_CONFIG")
    paths = [Path(named)] if named else [here / n for n in GOALS_CONFIG]
    path = next((p for p in paths if p.is_file()), None)
    if path is None:
        errors.append("goal map not found: goal_outcomes not published")
        return None
    try:
        cfg = json.loads(path.read_text())
        assert isinstance(cfg["page"], str) and cfg["page"].endswith(".md")
        days = cfg["days"]
        assert isinstance(days, int) and not isinstance(days, bool) and days > 0
        machine = cfg["machine"]
        assert isinstance(machine, list) and all(isinstance(m, str) for m in machine)
        goals = cfg["goals"]
        assert isinstance(goals, list) and goals
        seen: dict[str, set[str]] = {"repos": set(), "stores": set(), "classes": set()}
        names = set()
        for g in goals:
            assert isinstance(g["goal"], str) and g["goal"] and g["goal"] not in names
            assert isinstance(g["anchor"], str) and g["anchor"]
            names.add(g["goal"])
            for key, taken in seen.items():
                vals = g.get(key, [])
                assert isinstance(vals, list)
                assert all(isinstance(v, str) and v for v in vals)
                assert not taken & set(vals)
                taken.update(vals)
        assert not seen["repos"] & {m.lower() for m in machine}
    except (OSError, ValueError, KeyError, TypeError, AssertionError):
        errors.append(f"goal map {path.name} unreadable: goal_outcomes not published")
        return None
    return cfg


def ranked_goals(
    cfg: dict[str, Any], vault: Path, errors: list[str], page_source: dict[str, Any]
) -> list[dict[str, Any]]:
    """The map's goals in the goals page's order (each found by its `anchor`,
    the line the page names it with). A goal the page no longer names is left
    out and a numbered goal heading the map lacks is named, each with an
    `errors` line; an unreadable page keeps the map's order."""
    try:
        text = (vault / cfg["page"]).read_text()
    except (OSError, UnicodeDecodeError):
        page_source.update(read=False, reason=f"{cfg['page']} unreadable: map order")
        return list(cfg["goals"])
    found = []
    for g in cfg["goals"]:
        at = text.find(g["anchor"])
        if at < 0:
            errors.append(f"goal {g['goal']!r} is not on the goals page: left out")
        else:
            found.append((at, g))
    for m in GOAL_HEADING_RE.finditer(text):
        if not any(m.group(0).startswith(g["anchor"]) for g in cfg["goals"]):
            errors.append(f"goals page heading {m.group(0)!r} has no goal map entry")
    return [g for _, g in sorted(found, key=lambda pair: pair[0])]


def done_when(body: Any) -> str | None:
    """An issue body's Done when, as one line: the text after `Done when:`, else
    its bullets below (joined with `; `), up to the next blank-after-bullets,
    heading or rule. None when the body has none."""
    if not isinstance(body, str):
        return None
    lines = body.splitlines()
    for i, line in enumerate(lines):
        m = DONE_WHEN_RE.match(line)
        if not m:
            continue
        if inline := m.group(1).strip().strip("*_").strip():
            return one_line(inline, GOAL_TEXT_CUT)
        bullets: list[str] = []
        for nxt in lines[i + 1 :]:
            if b := BULLET_RE.match(nxt):
                bullets.append(b.group(1).strip())
            elif bullets or nxt.lstrip().startswith(("#", "---")):
                break
            elif nxt.strip():
                bullets.append(nxt.strip())
                break
        return one_line("; ".join(bullets), GOAL_TEXT_CUT) if bullets else None
    return None


def pr_outcome(
    url: str, cache: dict[str, Any], now: int, deadline: float
) -> dict[str, Any] | None:
    """{merged_at, issue, done_when} of a PR: when it merged and the Done when
    of the first issue it closes that carries one. A merged PR is cached for
    good (it no longer changes); an unmerged one is looked up again after
    FLEET_PR_TTL seconds. None when gh is off, out of budget or failed."""
    hit = cache.get(url)
    ttl = int(os.environ.get("FLEET_PR_TTL") or 600)
    if isinstance(hit, dict) and (
        hit.get("merged_at") or now - int(hit.get("as_of") or 0) < ttl
    ):
        return hit
    gh = shlex.split(os.environ.get("FLEET_GH", "gh"))
    left = deadline - time.monotonic()
    if not gh or left < 1:
        return None
    raw = json.loads(
        run(
            [*gh, "pr", "view", url, "--json", "mergedAt,closingIssuesReferences"],
            timeout=min(15, int(left)),
        )
    )
    got: dict[str, Any] = {
        "merged_at": parse_time(raw.get("mergedAt")),
        "issue": None,
        "done_when": None,
        "as_of": now,
    }
    for ref in raw.get("closingIssuesReferences") or []:
        repo = (ref.get("repository") or {}) if isinstance(ref, dict) else {}
        owner = (repo.get("owner") or {}).get("login")
        name, number = repo.get("name"), ref.get("number")
        if not (owner and name and isinstance(number, int)):
            continue
        left = deadline - time.monotonic()
        if left < 1:
            return None
        body = json.loads(
            run(
                [*gh, "issue", "view", str(number), "-R", f"{owner}/{name}"]
                + ["--json", "body"],
                timeout=min(15, int(left)),
            )
        ).get("body")
        if text := done_when(body):
            got["issue"] = f"{owner}/{name}#{number}"
            got["done_when"] = text
            break
    cache[url] = got
    return got


def ledger_merges(
    homes: list[tuple[str, str]], since: int, errors: list[str]
) -> list[tuple[str, int]]:
    """(PR URL, epoch) of each `task.merged` event in the homes' ledgers
    (state/fleet-ledger.jsonl) since `since`: the fleet's merged PRs, kept
    there for longer than the backlog keeps its done records. A missing
    ledger is a home without one; an unreadable one is an `errors` line."""
    out = []
    for home_id, home in homes:
        path = Path(home) / "state/fleet-ledger.jsonl"
        try:
            with path.open(encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if '"task.merged"' not in line:
                        continue
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    ts, pr = ev.get("ts"), ev.get("pr")
                    if (
                        ev.get("event") == "task.merged"
                        and isinstance(ts, int)
                        and ts >= since
                        and isinstance(pr, str)
                    ):
                        out.append((pr, ts))
        except FileNotFoundError:
            continue
        except OSError as exc:
            errors.append(f"{home_id}: ledger unreadable ({exc.__class__.__name__})")
    return out


def goal_pr_outcomes(
    merges: list[tuple[str, int]],
    repo_goal: dict[str, str],
    cache: dict[str, Any],
    since: int,
    now: int,
    run_deadline: float,
    errors: list[str],
) -> tuple[list[tuple[str, dict[str, Any]]], dict[str, Any]]:
    """(goal, outcome) for each PR of a goal repo the fleet merged in the
    window (ledger_merges) whose closing issue carries a Done when: that line
    is the outcome's text. The gh reads stop at GOAL_PR_BUDGET seconds or at
    `run_deadline`, whichever comes first. A cached PR merged (or, unmerged,
    last read) before the window is dropped: the ledger no longer lists it."""
    for url in [
        u
        for u, e in cache.items()
        if not isinstance(e, dict)
        or int(e.get("merged_at") or e.get("as_of") or 0) < since
    ]:
        del cache[url]
    urls: dict[str, str] = {}
    for pr, _ts in merges:
        m = PULL_URL_RE.fullmatch(pr.strip())
        goal = repo_goal.get(m.group(2).lower()) if m else None
        if goal:
            urls.setdefault(m.group(0), goal)
    if not urls:
        return [], {"read": True, "reason": None}
    deadline = min(time.monotonic() + GOAL_PR_BUDGET, run_deadline)
    out, unread = [], 0
    for url, goal in sorted(urls.items()):
        try:
            got = pr_outcome(url, cache, now, deadline)
        except (OSError, ValueError, TypeError, subprocess.SubprocessError):
            got = None
        if got is None:
            unread += 1
            continue
        at = got.get("merged_at")
        if got.get("done_when") and isinstance(at, int) and since <= at <= now:
            out.append(
                (goal, {"text": got["done_when"], "kind": "pr", "ref": url, "at": at})
            )
    if not unread:
        return out, {"read": True, "reason": None}
    if not os.environ.get("FLEET_GH", "gh"):
        return out, {"read": False, "reason": "FLEET_GH is empty"}
    errors.append(f"{unread} goal PR(s) unread: gh failed or ran out of time")
    return out, {"read": False, "reason": f"{unread} PR(s) unread"}


def goal_clip_outcomes(
    rows: list[dict[str, Any]] | None, since: int, now: int
) -> list[dict[str, Any]]:
    """One outcome per clip published in the window (events.jsonl `published`):
    the channel, and the day it goes public when the upload is scheduled, or
    `private` when it is uploaded private with no schedule (clip's default) - it
    still counts. A later `made_public` event is not read here."""
    out = []
    for ev in rows or []:
        at = feed_epoch(ev.get("at"))
        channel = ev.get("channel")
        if ev.get("kind") != "published" or at is None or not since <= at <= now:
            continue
        if not isinstance(channel, str) or not CHANNEL_RE.match(channel):
            continue
        text = f"{channel} clip published"
        public = feed_epoch(ev.get("publish_at"))
        if public is not None and public > at:
            day = dt.datetime.fromtimestamp(public, dt.timezone.utc).date()
            text += f", public {day.isoformat()}"
        elif ev.get("privacy") == "private":
            text += ", private"
        url = ev.get("url")
        ref = url if isinstance(url, str) and url.startswith("https://") else None
        ref = ref or one_line(ev.get("clip"), TITLE_CUT) or channel
        out.append({"text": text, "kind": "clip", "ref": ref, "at": at})
    return out


def goal_finance_outcomes(
    doc: list[Any] | None, since: int, now: int
) -> list[dict[str, Any]]:
    """One outcome per finance decision in the window (finance_feed's
    `decision` rows: a revision or recommendation the owner confirmed or
    rejected)."""
    out = []
    for e in doc or []:
        if not isinstance(e, dict) or e.get("kind") != "decision":
            continue
        at = parse_time(e.get("since"))
        text = one_line(e.get("title"), GOAL_TEXT_CUT)
        native = e.get("id")
        if at is None or not text or not isinstance(native, str) or not native:
            continue
        if since <= at <= now:
            out.append({"text": text, "kind": "finance", "ref": native, "at": at})
    return out


def goal_item_outcomes(
    doc: dict[str, Any] | None,
    store_goal: dict[str, str],
    class_goal: dict[str, str],
    since: int,
    now: int,
) -> list[tuple[str, dict[str, Any]]]:
    """(goal, outcome) per job the queue finished in the window that carries an
    acceptance line (the line is the text): mapped by its store, else its class."""
    out = []
    for job in (doc or {}).get("jobs", []):
        native = job_native(job)
        if native is None or job_status(job) != "done":
            continue
        if job.get("state") not in (None, "completed"):
            continue
        text = one_line(job.get("acceptance"), GOAL_TEXT_CUT)
        at = parse_time(job.get("finished_at"))
        goal = store_goal.get("jobq") or class_goal.get(str(job.get("class")))
        if text and goal and at is not None and since <= at <= now:
            out.append((goal, {"text": text, "kind": "item", "ref": native, "at": at}))
    return out


def goal_outcomes(
    cfg: dict[str, Any] | None,
    vault: Path,
    homes: list[tuple[str, str]],
    sources: dict[str, Any],
    cache: dict[str, Any],
    now: int,
    run_deadline: float,
    pattern: re.Pattern[str] | None,
    errors: list[str],
) -> tuple[list[dict[str, Any]] | None, dict[str, Any] | None]:
    """Per ranked goal, what landed in the last `days` in the owner's terms:
    merged PRs whose issue carries a Done when, finished jobs' acceptance lines,
    published clips and finance decisions, mapped to a goal by the goal map.
    Every goal gets an entry, `landed_count: 0` when nothing landed; an
    outcome that looks like it holds a credential is withheld. Returns
    (the list, each outcome source's `{read, reason}`), or (None, None) when
    the goal map is unreadable."""
    if cfg is None:
        return None, None
    since = now - cfg["days"] * 86400
    page_source: dict[str, Any] = {"read": True, "reason": None}
    goals = ranked_goals(cfg, vault, errors, page_source)
    repo_goal = {r.lower(): g["goal"] for g in cfg["goals"] for r in g.get("repos", [])}
    store_goal = {s: g["goal"] for g in cfg["goals"] for s in g.get("stores", [])}
    class_goal = {c: g["goal"] for g in cfg["goals"] for c in g.get("classes", [])}
    found: list[tuple[str, dict[str, Any]]] = []
    merges = ledger_merges(homes, since, errors)
    prs, pr_source = goal_pr_outcomes(
        merges, repo_goal, cache, since, now, run_deadline, errors
    )
    found += prs
    if goal := store_goal.get("clip-queue"):
        found += [(goal, o) for o in goal_clip_outcomes(sources["clip"], since, now)]
    if goal := store_goal.get("finance-db"):
        found += [
            (goal, o) for o in goal_finance_outcomes(sources["finance"], since, now)
        ]
    found += goal_item_outcomes(sources["jobq"], store_goal, class_goal, since, now)
    safe = [(name, o) for name, o in found if not withheld(o, pattern)]
    if len(safe) < len(found):
        errors.append(
            f"{len(found) - len(safe)} goal outcome(s) withheld: they look like"
            " they hold a credential"
        )
    found = safe
    out = []
    for g in goals:
        mine = sorted(
            (o for name, o in found if name == g["goal"]),
            key=lambda o: (-o["at"], o["kind"], o["ref"]),
        )
        out.append(
            {
                "goal": g["goal"],
                "outcomes": mine[:GOAL_SHOWN],
                "landed_count": len(mine),
                "since": since,
            }
        )
    return out, {
        "page": page_source,
        "pr": pr_source,
        "clip": {"read": sources["clip"] is not None, "reason": None}
        if sources["clip"] is not None
        else {"read": False, "reason": "no clip events.jsonl"},
        "finance": sources["finance_source"],
        "jobq": sources["jobq_source"],
    }


# --- assembly --------------------------------------------------------------------


def decisions_config(errors: list[str]) -> dict[str, Any]:
    """The decision follow-through config (brief time zone and hour, and the
    items of records that do not declare their own), or defaults when absent."""
    here = Path(__file__).resolve().parent
    named = os.environ.get("FLEET_DECISIONS_CONFIG")
    paths = [Path(named)] if named else [here / n for n in DECISIONS_CONFIG]
    path = next((p for p in paths if p.is_file()), None)
    cfg: dict[str, Any] = {"brief": {"tz": "UTC", "at": "08:30"}, "backfill": {}}
    if path is None:
        return cfg
    try:
        doc = json.loads(path.read_text())
        brief, backfill = doc["brief"], doc["backfill"]
        dt.datetime.strptime(brief["at"], "%H:%M")
        zoneinfo.ZoneInfo(brief["tz"])
        assert isinstance(backfill, dict)
        assert all(
            isinstance(v, list) and all(ITEM_RE.match(str(i)) for i in v)
            for v in backfill.values()
        )
    except (OSError, ValueError, KeyError, TypeError, AssertionError, LookupError):
        errors.append(f"decision config {path.name} unreadable: defaults used")
        return cfg
    return {"brief": brief, "backfill": backfill}


def record_fields(text: str) -> tuple[dict[str, str], str]:
    """A decision record's frontmatter (flat `key: value` lines) and its title."""
    fields: dict[str, str] = {}
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for line in lines[1:]:
            if line.strip() == "---":
                break
            key, sep, value = line.partition(":")
            if sep:
                fields[key.strip()] = value.strip().strip("\"'")
    title = next(
        (m.group(1) for ln in lines if (m := re.match(r"^# \d{4} - (.+)$", ln))), ""
    )
    return fields, title


def record_items(fields: dict[str, str], backfill: list[str] | None) -> list[str]:
    """The record's own `items: [owner/repo#N, ...]` when it declares them,
    else the config's list; empty (never a guess) when neither has any."""
    raw = fields.get("items", "")
    if raw.startswith("[") and raw.endswith("]"):
        own = [i.strip().strip("\"'") for i in raw[1:-1].split(",") if i.strip()]
        if own and all(ITEM_RE.match(i) for i in own):
            return own
    return list(backfill or [])


def issue_state(
    ref: str, cache: dict[str, Any], now: int, errors: list[str]
) -> dict[str, Any] | None:
    """{state, title, url, closed_at} of one issue; a closed one is cached for
    good, an open or unread one is looked up again after FLEET_PR_TTL seconds.
    None when gh could not say (the item then counts as not closed)."""
    hit = cache.get(ref)
    ttl = int(os.environ.get("FLEET_PR_TTL") or 600)
    if isinstance(hit, dict) and (
        hit.get("state") == "CLOSED" or now - int(hit.get("as_of") or 0) < ttl
    ):
        return hit
    gh = os.environ.get("FLEET_GH", "gh")
    if not gh:
        return hit if isinstance(hit, dict) else None
    repo, _, number = ref.partition("#")
    try:
        out = run(
            [
                *shlex.split(gh),
                "issue",
                "view",
                number,
                "-R",
                repo,
                "--json",
                "state,title,url,closedAt",
            ],
            timeout=15,
        )
        raw = json.loads(out)
        got = {
            "state": str(raw["state"]).upper(),
            "title": one_line(raw.get("title"), TITLE_CUT) or ref,
            "url": raw.get("url")
            if str(raw.get("url", "")).startswith("https://")
            else None,
            "closed_at": raw.get("closedAt"),
            "as_of": now,
        }
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        errors.append(f"decision item {ref} unreadable")
        return hit if isinstance(hit, dict) else None
    cache[ref] = got
    return got


def next_brief_day(epoch: int, brief: dict[str, Any]) -> dt.date:
    """The date of the first brief that runs after `epoch`."""
    zone = zoneinfo.ZoneInfo(brief["tz"])
    when = dt.datetime.fromtimestamp(epoch, zone)
    hour, minute = (int(x) for x in brief["at"].split(":"))
    day = when.date()
    if (when.hour, when.minute) >= (hour, minute):
        day += dt.timedelta(days=1)
    return day


def outcome_lines(
    fields: dict[str, str], title: str, issues: list[dict[str, Any]]
) -> list[str]:
    """The 3-line outcome, composed from the record and its closed items only."""
    names = [i["title"] for i in issues]
    shown = "; ".join(names[:3]) + (
        f"; +{len(names) - 3} more" if len(names) > 3 else ""
    )
    name = title or fields.get("name", "decision")
    changed = fields.get("summary") or "the decision's chosen option is in force."
    left = (
        fields.get("still_open")
        or "nothing from this decision; follow-ups are filed as their own items."
    )
    return [
        one_line(
            f"Shipped ({name}): {len(issues)} of {len(issues)} items closed - {shown}.",
            240,
        )
        or "",
        one_line(f"Changed: {changed}", 240) or "",
        one_line(f"Still open: {left}", 240) or "",
    ]


def delivered(
    state: Path, now: int, errors: list[str], vault: Path, gh_cache: dict[str, Any]
) -> list[dict[str, Any]] | None:
    """Mark every accepted decision record whose items are all closed as
    delivered, once, and return all delivered outcomes (oldest first).

    The delivered mark lives in this publisher's state (`decisions-delivered.json`),
    never in the vault, and an outcome is composed the run it is marked and kept
    verbatim, so a delivered decision is never posted again and its text never
    drifts. `brief_date` is the one daily brief that carries it: the first brief
    after delivery with no other outcome, so a brief never holds more than one.
    An unreadable mark file posts nothing (None) rather than risk a second post."""
    path = state / "decisions-delivered.json"
    try:
        marks = json.loads(path.read_text()) if path.exists() else {}
        assert isinstance(marks, dict)
    except (OSError, ValueError, AssertionError):
        errors.append("decisions-delivered.json unreadable: no outcome posted")
        return None
    cfg = decisions_config(errors)
    folder = vault / "system" / "decisions"
    try:
        files = sorted(f for f in folder.iterdir() if DECISION_FILE_RE.match(f.name))
    except OSError:
        files = []
    changed = False
    for f in files:
        did = f.name[:4]
        if did in marks:
            continue
        try:
            fields, title = record_fields(f.read_text())
        except OSError:
            continue
        if fields.get("status") != "accepted":
            continue
        items = record_items(fields, cfg["backfill"].get(did))
        if not items:
            continue
        got = [issue_state(i, gh_cache, now, errors) for i in items]
        if not all(g and g["state"] == "CLOSED" for g in got):
            continue
        issues = [g for g in got if g]
        taken = {m.get("brief_date") for m in marks.values()}
        day = next_brief_day(now, cfg["brief"])
        while day.isoformat() in taken:
            day += dt.timedelta(days=1)
        marks[did] = {
            "id": did,
            "title": title or fields.get("name", did),
            "delivered_epoch": now,
            "date": dt.datetime.fromtimestamp(now, dt.timezone.utc).date().isoformat(),
            "brief_date": day.isoformat(),
            "lines": outcome_lines(fields, title, issues),
            "items": [
                {
                    "ref": r,
                    "title": g["title"],
                    "url": g["url"],
                    "closed_at": g["closed_at"],
                }
                for r, g in zip(items, issues)
            ],
        }
        changed = True
    if changed:
        save_cache(path, marks)
        try:
            marks = json.loads(path.read_text())
        except (OSError, ValueError):
            errors.append("decisions-delivered.json not saved: outcome may repeat")
    return sorted(
        marks.values(), key=lambda m: (m.get("delivered_epoch", 0), m.get("id", ""))
    )


def load_cache(path: Path) -> dict[str, Any]:
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def save_cache(path: Path, doc: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, sort_keys=True))
        tmp.replace(path)
    except OSError as exc:
        print(f"fleet-status: cache {path.name} not saved: {exc}", file=sys.stderr)


def withheld(item: dict[str, Any], pattern: re.Pattern[str] | None) -> bool:
    return bool(pattern and pattern.search(json.dumps(item)))


# --- queues: one part per legacy source, folded into the pipeline view ------------
#
# Decision 0019: every item has a type and sits in one of six stages, and the fleet
# page shows the queue system by stage. `queue_summary` builds one part per legacy
# source from what this run already read (no second read of any store); the
# published rows are the per-type x stage fold of `pipeline_rows`. A part whose
# source is unread carries `read: false`, a reason, and null `count`,
# `oldest_age_s` and `stalled`: never 0.

QUEUE_STAGES = ("capture", "evaluate", "shape", "build", "deliver", "learn")
NO_THRESHOLDS = "no stalled thresholds read"


def queue_row(
    qid: str,
    title: str,
    stage: str,
    store: str,
    owner: str | None,
    *,
    read: bool,
    reason: str | None = None,
    count: int | None = None,
    oldest: int | None = None,
    threshold: float | None = None,
    stalled: int | None = None,
    now: int = 0,
) -> dict[str, Any]:
    """One source part of a pipeline row. `oldest` is the epoch of the oldest
    waiting item, published as an age; `threshold` the seconds after which an
    item is stalled (null when no rule governs the queue, then `stalled` is null
    too). An unread row keeps only its reason."""
    assert stage in QUEUE_STAGES
    if not read:
        count = oldest = stalled = None
        reason = reason or "unread"
    else:
        reason = None
    return {
        "id": qid,
        "title": title,
        "stage": stage,
        "store": store,
        "owner": owner,
        "count": count,
        "oldest_age_s": None if oldest is None else max(0, now - int(oldest)),
        "threshold_s": None if threshold is None else int(threshold),
        "read": read,
        "reason": reason,
        "stalled": stalled,
    }


def queue_summary(ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """The pipeline rows, in stage order. `ctx` holds what `build` already read:
    now, cfg, stalled rows, `stalled_sources`, items and `item_sources`, the clip
    section and source, the backlog records and the issues of
    the registered projects. A queue with no adapter merged is published unread
    with that reason, so the page still lists it."""
    now, cfg = ctx["now"], ctx["cfg"]
    rows, sources = ctx["rows"], ctx["sources"]
    items, item_sources = ctx["items"], ctx["item_sources"]

    def hours(key: str, field: str) -> float | None:
        value = (cfg or {}).get(key, {}).get(field)
        return None if value is None else value * 3600

    def minutes(key: str, field: str) -> float | None:
        value = (cfg or {}).get(key, {}).get(field)
        return None if value is None else value * 60

    known = known_issues(ctx)

    def hit(
        threshold: float | None,
        source: str,
        *reasons: str,
        skip: Any = frozenset(),
    ) -> int | None:
        """Stalled rows of a source (of the given reasons, when named, without
        the `(home_id, id)` pairs in `skip`); null when no threshold governs the
        queue."""
        if threshold is None or rows is None:
            return None
        return sum(
            r["source"] == source
            and not is_alert(r)
            and (not reasons or r["reason"] in reasons)
            and (r["home_id"], r["id"]) not in skip
            for r in rows
        )

    def owner_of(qid: str) -> str | None:
        block = (cfg or {}).get(OWNER_BLOCKS.get(qid, ""))
        if not block:
            return None
        return block.get(
            "default_owner" if qid == "github-issues" else "owner", "firstmate"
        )

    def of(qid: str, title: str, stage: str, store: str, **kw: Any):
        return queue_row(qid, title, stage, store, owner_of(qid), now=now, **kw)

    def from_source(
        qid: str,
        title: str,
        stage: str,
        store: str,
        key: str,
        *,
        threshold: float | None,
        stalled_source: str,
    ) -> dict[str, Any]:
        """A queue counted by a stalled source's own `open` and `oldest`."""
        src = (sources or {}).get(key)
        if src is None:
            return of(qid, title, stage, store, read=False, reason=NO_THRESHOLDS)
        if not src.get("read") or not isinstance(src.get("open"), int):
            return of(
                qid,
                title,
                stage,
                store,
                read=False,
                reason=src.get("reason") or "source not read",
            )
        return of(
            qid,
            title,
            stage,
            store,
            read=True,
            count=src["open"],
            oldest=src.get("oldest"),
            threshold=threshold,
            stalled=hit(threshold, stalled_source),
        )

    def from_items(
        qid: str,
        title: str,
        stage: str,
        store: str,
        source: str,
        *,
        threshold: float | None = None,
        stalled_source: str | None = None,
    ) -> dict[str, Any]:
        """A queue counted by every item its source read (`item_sources[source]`),
        withheld ones included: withholding hides details, never the count. An
        item that refs an open GitHub issue is that issue's own item and is left
        to the issues row, and one whose stalled row is an alert is the alerts
        row's."""
        src = item_sources.get(source) or {"read": False, "reason": "source not read"}
        if not src.get("read"):
            return of(qid, title, stage, store, read=False, reason=src.get("reason"))
        here = [i for i in items if i["store"] == store]
        alerts = {f"{store}:{r['id']}" for r in rows or () if is_alert(r)}
        mine = [
            i
            for i in here
            if not known.intersection(i.get("refs") or ()) and i["id"] not in alerts
        ]
        linked = {(None, i["id"]) for i in here if i not in mine}
        since = [i["since"] for i in mine if i["since"] is not None]
        return of(
            qid,
            title,
            stage,
            store,
            read=True,
            count=len(mine),
            oldest=min(since, default=None),
            threshold=threshold,
            stalled=hit(threshold, stalled_source, skip=linked)
            if stalled_source
            else None,
        )

    def unadapted(qid: str, title: str, stage: str, store: str, why: str):
        return of(qid, title, stage, store, read=False, reason=why)

    out: list[dict[str, Any]] = []
    out.append(
        from_source(
            "inbox",
            "Inbox notes",
            "capture",
            "fm-inbox",
            "inbox",
            threshold=hours("inbox", "hours"),
            stalled_source="note",
        )
    )
    out.append(
        from_source(
            "intake-spool",
            "Intake spool",
            "capture",
            "intake-spool",
            "intake_spool",
            threshold=hours("intake_spool", "hours"),
            stalled_source="intake-spool",
        )
    )
    out.append(
        from_source(
            "ops-door-spool",
            "Ops-door spool",
            "capture",
            "ops-door-spool",
            "ops_spool",
            threshold=minutes("ops_spool", "minutes"),
            stalled_source="ops-spool",
        )
    )
    out.append(
        from_items(
            "unrouted",
            "Unrouted asks",
            "capture",
            "unrouted",
            "unrouted",
        )
    )
    out.append(
        from_source(
            "scout",
            "Scout candidates",
            "evaluate",
            "scout",
            "scout_judge",
            threshold=hours("scout", "judge_hours"),
            stalled_source="scout-judge",
        )
    )
    out.extend(intake_index_parts(ctx, of, hit))
    out.append(
        from_items(
            "finance",
            "Finance items",
            "evaluate",
            "finance-db",
            "finance",
            threshold=hours("finance", "hours"),
            stalled_source="finance",
        )
    )
    out.append(
        from_source(
            "shape-clock",
            "Shape clock",
            "shape",
            "backlog-dispatch",
            "shape",
            threshold=None
            if cfg is None or "shape" not in cfg
            else cfg["shape"]["days"] * 86400,
            stalled_source="shape",
        )
    )
    out.append(
        from_source(
            "kit-held",
            "Kit-held items",
            "shape",
            "kit-notes",
            "kit_held",
            threshold=hours("kit_held", "hours"),
            stalled_source="held",
        )
    )
    out.append(
        from_items(
            "needs-you",
            "Needs you",
            "shape",
            "needs-you",
            "needs_you",
            threshold=hours("needs_you", "hours"),
            stalled_source="needs-you",
        )
    )
    out.append(clip_pending_row(ctx, of))
    out.append(github_row(ctx, of, hit))
    out.append(backlog_row(ctx, of, hit))
    out.append(
        from_items(
            "devclaw-goals",
            "Devclaw goals",
            "build",
            "devclaw",
            "devclaw",
            threshold=hours("devclaw", "idle_hours"),
            stalled_source="devclaw",
        )
    )
    out.append(
        from_items(
            "jobq",
            "Job queue",
            "build",
            "jobq",
            "jobq",
            threshold=None if cfg is None else cfg["jobq"]["waiting_hours"] * 3600,
            stalled_source="job",
        )
    )
    out.append(
        from_source(
            "a2a",
            "A2A threads",
            "build",
            "a2a",
            "a2a",
            threshold=None if cfg is None else cfg["a2a"]["idle_hours"] * 3600,
            stalled_source="thread",
        )
    )
    out.append(clip_buffer_row(ctx, of, hit))
    out.append(
        from_items(
            "doc-door",
            "Doc-door documents",
            "deliver",
            "doc-door",
            "doc_door",
            threshold=hours("doc_door", "open_hours"),
            stalled_source="doc",
        )
    )
    out.append(
        from_source(
            "installed",
            "Installed gauge",
            "deliver",
            "release-gauge",
            "installed",
            threshold=hours("installed", "behind_hours"),
            stalled_source="installed",
        )
    )
    out.append(
        unadapted(
            "crons",
            "Crons",
            "deliver",
            "openclaw-cron",
            "no cron count adapter in the status page: scheduled work is the"
            " summary's `scheduled` list",
        )
    )
    out.append(
        unadapted(
            "decision-measures",
            "Decision measures",
            "learn",
            "decision-measures",
            "no decision-measures adapter merged",
        )
    )
    out.append(alert_row(ctx, of))
    return pipeline_rows(out)


# The pipeline view (decision 0019, "Four stores, one pipeline"): one row per item
# type x stage, never per store. Each legacy source maps to the type its items
# are; the store is a detail of the row. A backlog record or devclaw goal that
# names an open GitHub issue is that issue's own item, counted once as the issue.
PIPELINE_TYPES = (
    "build",
    "idea",
    "scout",
    "clip",
    "finance",
    "doc",
    "ask",
    "alert",
    "ops",
)
PIPELINE_SOURCES = {
    # source id: type
    "inbox": "ask",
    "unrouted": "ask",
    "intake-spool": "idea",
    "ops-door-spool": "ops",
    "alerts": "alert",
    "scout": "scout",
    "intake-index": "idea",
    "finance": "finance",
    "kit-held": "ask",
    "needs-you": "ask",
    "shape-clock": "build",
    "github-issues": "build",
    "backlog": "build",
    "devclaw-goals": "build",
    "clip-pending": "clip",
    "jobq": "ops",
    "a2a": "ask",
    "clip-buffer": "clip",
    "doc-door": "doc",
    "installed": "build",
    "crons": "ops",
    "decision-measures": "ask",
}
# The fleet-stalled.json block whose `owner` a pipeline source carries (the GitHub
# block's is `default_owner`). A source with no block there has no owner.
OWNER_BLOCKS = {
    "inbox": "inbox",
    "unrouted": "unrouted",
    "intake-index": "intake",
    "intake-spool": "intake_spool",
    "ops-door-spool": "ops_spool",
    "scout": "scout",
    "shape-clock": "shape",
    "kit-held": "kit_held",
    "github-issues": "github",
    "devclaw-goals": "devclaw",
    "clip-pending": "clip",
    "clip-buffer": "clip",
    "doc-door": "doc_door",
    "needs-you": "needs_you",
    "finance": "finance",
    "installed": "installed",
}
# Dead-man signals, jobs past their attempts and the clip channels' own rules are
# alerts, never items of the queue they were raised on: (source, reason) of a
# stalled row.
ALERT_STALLS = {
    ("unrouted", "no-run"),
    ("unrouted", "gap"),
    ("job", "attempts-exhausted"),
    ("clip", "no-post"),
    ("clip", "buffer-short"),
    ("clip", "failed-old"),
    ("clip", "running-stuck"),
}


def is_alert(row: dict[str, Any]) -> bool:
    return (row["source"], row["reason"]) in ALERT_STALLS


def pipeline_rows(parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge the per-source rows into one row per (type, stage), in stage order.
    A row is read only when every store that counts into it is read: a partial
    sum is never published as the whole. Its `count` and `stalled` add up its
    stores, `oldest_age_s` is the oldest of them and `threshold_s` the tightest
    rule."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for part in parts:
        groups.setdefault((PIPELINE_SOURCES[part["id"]], part["stage"]), []).append(
            part
        )
    order = {s: n for n, s in enumerate(QUEUE_STAGES)}
    rows = []
    for (kind, stage), members in sorted(
        groups.items(), key=lambda g: (order[g[0][1]], PIPELINE_TYPES.index(g[0][0]))
    ):
        unread = [p for p in members if not p["read"]]
        read = not unread
        if read:
            reason = None
        elif len(members) == 1:
            reason = unread[0]["reason"]
        else:
            reason = "; ".join(f"{p['store']}: {p['reason']}" for p in unread)
        ages = [p["oldest_age_s"] for p in members if p["oldest_age_s"] is not None]
        cuts = [p["threshold_s"] for p in members if p["threshold_s"] is not None]
        hits = [p["stalled"] for p in members if p["stalled"] is not None]
        owners = {p["owner"] for p in members if p["owner"]}
        rows.append(
            {
                "id": f"{kind}:{stage}",
                "type": kind,
                "stage": stage,
                "owner": next(iter(owners)) if len(owners) == 1 else None,
                "stores": [p["store"] for p in members],
                "count": sum(p["count"] for p in members) if read else None,
                "oldest_age_s": max(ages, default=None) if read else None,
                "threshold_s": min(cuts, default=None),
                "read": read,
                "reason": reason,
                "stalled": (sum(hits) if hits else None) if read else None,
            }
        )
    return rows


def clip_totals(
    ctx: dict[str, Any], count_of: Any
) -> tuple[int | None, str | None, list[dict[str, Any]]]:
    """(the total over the channels, why it is unread, the channel rows): unread
    when the clip section is missing or any channel's number is unavailable,
    never a partial sum."""
    section = ctx["clip"]
    if section is None:
        return None, ctx["clip_source"].get("reason") or "no clip queue", []
    chans = section["channels"]
    values = [count_of(c) for c in chans]
    lost = [c["queue"] for c, v in zip(chans, values, strict=True) if v is None]
    if lost:
        return None, f"clip count unavailable for {', '.join(lost)}", chans
    return sum(values), None, chans


def clip_pending_row(ctx: dict[str, Any], of: Any) -> dict[str, Any]:
    """Sources waiting in the channels' `pending/` directories."""
    cfg = ctx["cfg"]
    total, why, chans = clip_totals(
        ctx, lambda c: (c["counts"] or {}).get("pending") if c["counts"] else None
    )
    oldest_ages = [c["oldest"] for c in chans if c["oldest"] is not None]
    cut = (
        cfg["clip"]["pending_hours"] * 3600
        if cfg and "pending_hours" in cfg.get("clip", {})
        else None
    )
    rows = ctx["rows"]
    stalled = (
        None
        if cut is None or rows is None
        else sum(r["source"] == "clip" and r["reason"] == "pending-aged" for r in rows)
    )
    return of(
        "clip-pending",
        "Clip pending",
        "build",
        "clip-queue",
        read=total is not None,
        reason=why,
        count=total,
        oldest=None if not oldest_ages else ctx["now"] - max(oldest_ages),
        threshold=cut,
        stalled=stalled,
    )


def clip_buffer_row(ctx: dict[str, Any], of: Any, hit: Any) -> dict[str, Any]:
    """Rendered clips waiting to publish (`buffer_waiting`). The channels' own
    rules (no post in the slot window, buffer short, failed, running too long)
    are alerts, so no rule stalls an item of this row."""
    cfg = ctx["cfg"]
    total, why, _ = clip_totals(ctx, lambda c: c["count"])
    cut = cfg["clip"]["slot_window_hours"] * 3600 if cfg and "clip" in cfg else None
    stalled = None if cut is None or ctx["rows"] is None else 0
    return of(
        "clip-buffer",
        "Clip buffer",
        "deliver",
        "clip-queue",
        read=total is not None,
        reason=why,
        count=total,
        threshold=cut,
        stalled=stalled,
    )


def alert_row(ctx: dict[str, Any], of: Any) -> dict[str, Any]:
    """Alerts: the stalled rows that are signals, not items of a queue (the daily
    unrouted check's dead-man, a job past its attempts, a clip channel's own
    rules). Every alert is past its rule, so `stalled` is the count. Read only
    when all three sources are."""
    args = ("alerts", "Alerts", "capture", "stalled-rules")
    rows, sources = ctx["rows"], ctx["sources"]
    if rows is None or sources is None:
        return of(*args, read=False, reason=NO_THRESHOLDS)
    unread = [
        f"{key}: {sources[key].get('reason') or 'source not read'}"
        for key in ("unrouted", "jobq", "clip")
        if not sources[key].get("read")
    ]
    if unread:
        return of(*args, read=False, reason="; ".join(unread))
    mine = [r for r in rows if is_alert(r)]
    return of(
        *args,
        read=True,
        count=len(mine),
        oldest=min((r["since"] for r in mine), default=None),
        threshold=min((r["threshold"] for r in mine), default=None),
        stalled=len(mine),
    )


def known_issues(ctx: dict[str, Any]) -> set[str]:
    """`owner/repo#N` of every open issue read for the registered projects."""
    found = set()
    for slug in ctx["slugs"]:
        hit = ctx["pr_cache"].get(slug)
        issues = hit.get("issues") if isinstance(hit, dict) else None
        found.update(f"{slug}#{i['number']}" for i in issues or [])
    return found


def intake_index_parts(ctx: dict[str, Any], of: Any, hit: Any) -> list[dict[str, Any]]:
    """The intake index's three parts, one per stage it holds items at (`idea` at
    Capture, Evaluate and Shape), counted by the source's own per-stage tally;
    each stage's threshold is its rule's, none when the stage has no rule."""
    cfg, sources = ctx["cfg"], ctx["sources"]
    src = (sources or {}).get("intake")
    rules = ((cfg or {}).get("intake") or {}).get(INTAKE_KIND, {})
    titles = {
        "capture": "Intake index: waiting to be evaluated",
        "evaluate": "Intake index: parked",
        "shape": "Intake index: accepted, not shaped",
    }
    parts = []
    for stage in INTAKE_STAGES:
        args = ("intake-index", titles[stage], stage, "intake-index")
        if src is None:
            parts.append(of(*args, read=False, reason=NO_THRESHOLDS))
        elif not src.get("read") or "stages" not in src:
            parts.append(
                of(*args, read=False, reason=src.get("reason") or "source not read")
            )
        else:
            key, reason = INTAKE_RULES[stage]
            cut = rules[stage][key] * 3600 if stage in rules else None
            tally = src["stages"][stage]
            parts.append(
                of(
                    *args,
                    read=True,
                    count=tally["open"],
                    oldest=tally["oldest"],
                    threshold=cut,
                    stalled=hit(cut, "intake-index", reason),
                )
            )
    return parts


def github_row(ctx: dict[str, Any], of: Any, hit: Any) -> dict[str, Any]:
    """Open issues of the registered projects, from the issues the open-PR
    refresh read."""
    cfg, slugs, cache = ctx["cfg"], ctx["slugs"], ctx["pr_cache"]
    args = ("github-issues", "GitHub issues", "build", "gh")
    if not os.environ.get("FLEET_GH", "gh"):
        return of(*args, read=False, reason="FLEET_GH is empty")
    if not slugs:
        return of(*args, read=False, reason="no registered project has a GitHub repo")
    count, created, missing, capped = 0, [], [], []
    for slug in sorted(slugs):
        hit_ = cache.get(slug)
        issues = hit_.get("issues") if isinstance(hit_, dict) else None
        if not isinstance(issues, list):
            missing.append(slug)
            continue
        if len(issues) >= ISSUE_LIMIT:
            capped.append(slug)
        mine = [
            i
            for i in issues
            if not (cfg and issue_in_shape(i, cfg)) and not waits_outside(i, cfg)
        ]
        count += len(mine)
        created += [i["created"] for i in mine if i.get("created") is not None]
    if missing or capped:
        return of(*args, read=False, reason=issues_unread(missing, capped))
    cut = cfg["github"]["days"] * 86400 if cfg else None
    return of(
        *args,
        read=True,
        count=count,
        oldest=min(created, default=None),
        threshold=cut,
        stalled=hit(cut, "issue"),
    )


def backlog_row(ctx: dict[str, Any], of: Any, hit: Any) -> dict[str, Any]:
    """Queued and in-flight backlog records, dated by their creation day. A
    record linking an open issue is that issue's own item and is left to the
    issues row."""
    cfg = ctx["cfg"]
    args = ("backlog", "Backlog", "build", "backlog-dispatch")
    if not ctx["backlog_read"]:
        return of(*args, read=False, reason="a home's backlog is unreadable")
    known = known_issues(ctx)
    live = [r for r in ctx["records"] if r["state"] in ("queued", "in_flight")]
    open_ = [r for r in live if not known.intersection(r["issues"])]
    linked = {(r["home_id"], r["id"]) for r in live if r not in open_}
    made = [
        t
        for r in open_
        if r["created"] and (t := parse_time(f"{r['created']}T00:00:00Z")) is not None
    ]
    cut = cfg["backlog"]["hours"] * 3600 if cfg else None
    return of(
        *args,
        read=True,
        count=len(open_),
        oldest=min(made, default=None),
        threshold=cut,
        stalled=hit(cut, "backlog", skip=linked),
    )


def build(args: argparse.Namespace) -> dict[str, Any]:
    homes: list[tuple[str, str]] = args.home
    tasks_axi = os.environ.get("TASKS_AXI", "")
    raw_re = os.environ.get("CREDENTIAL_RE")
    pattern = re.compile(raw_re) if raw_re else None
    state = Path(args.state_dir)
    record_cache = load_cache(state / "status-records.json")
    pr_cache = load_cache(state / "status-open-prs.json")
    errors: list[str] = []
    records: list[dict[str, Any]] = []
    by_home: dict[str, list[dict[str, Any]] | None] = {}
    old_done: list[dict[str, Any]] = []
    capped_homes: set[str] = set()
    kept = unresolved = 0
    run_deadline = time.monotonic() + RUN_BUDGET
    show_deadline = time.monotonic() + SHOW_BUDGET
    for home_id, home in homes:
        try:
            home_old: list[dict[str, Any]] = []
            got, cut = read_records(
                home_id,
                home,
                tasks_axi,
                record_cache,
                args.now,
                errors,
                show_deadline,
                home_old,
                capped_homes,
            )
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            errors.append(
                f"{home_id}: backlog unreadable ({exc.__class__.__name__}: {exc})"[:300]
            )
            by_home[home_id] = None
            continue
        unresolved += cut
        safe = [r for r in got if not withheld(r, pattern)]
        kept += len(got) - len(safe)
        by_home[home_id] = safe
        records.extend(safe)
        old_done.extend(r for r in home_old if not withheld(r, pattern))
    if unresolved:
        errors.append(
            f"{unresolved} cut record(s) not shown in full: show failed or ran out of time"
        )
    if kept:
        errors.append(
            f"{kept} record(s) withheld: they look like they hold a credential"
        )
    # Ids no longer listed drop out of the cache; an unreadable home keeps its own.
    listed = {f"{r['home_id']}\t{r['id']}" for r in records}
    record_cache = {
        k: v
        for k, v in record_cache.items()
        if k in listed or by_home.get(k.split("\t", 1)[0], []) is None
    }
    rows, old_projects = projects(records, homes, pr_cache, args.now, errors, old_done)
    stalled, sources, stalled_rows = None, None, None
    cfg = stalled_config(errors)
    job_doc, jobq = read_jobs(errors)
    clip_section, clip_rows, clip_source, clip_checked = clip_queue(cfg, args.now)
    door_entries, door_source = doc_door_read(errors)
    needs_entries, needs_source = needs_you_read(errors)
    devclaw_entries, devclaw_source = devclaw_read(errors)
    unrouted_doc, unrouted_source = unrouted_read(errors)
    intake_rows, intake_source = intake_index_read(errors)
    finance_doc, finance_source = finance_feed(errors)
    finance_open, finance_source = finance_items_from(finance_doc, finance_source)
    spool: dict[str, Any] | None = None
    spool_argv = spool_cmd()
    if spool_argv is not None:
        try:
            spool = intake_spool(spool_argv)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            errors.append(f"intake spool unreadable ({exc.__class__.__name__})")
    ops = ops_spool(errors)
    if cfg:
        found = backlog_stalls(records, homes, cfg, args.now)
        issues, github = issue_stalls(
            {r["github"] for r in rows if r["github"]}, pr_cache, cfg, args.now
        )
        jobs = job_stalls(cfg, args.now, job_doc) if job_doc else []
        threads, a2a = thread_stalls(cfg, args.now, errors)
        scout_rows, scout_source = scout_stalls(cfg, args.now)
        judge_rows, judge_source = scout_judge_stalls(cfg, args.now)
        held_rows, held_source = held_stalls(cfg, args.now, errors)
        unrouted_rows, unrouted_stalled = unrouted_stalls(
            unrouted_doc, unrouted_source, cfg, args.now
        )
        installed_rows, installed_source = installed_stalls(cfg, args.now, state)
        deploy_rows, deploy_source = deploy_stalls(cfg, args.now)
        learnharness_rows, learnharness_source = learnharness_stalls(cfg, args.now)
        shape_rows, shape_source = shape_stalls(
            records,
            by_home,
            {r["github"] for r in rows if r["github"]},
            pr_cache,
            cfg,
            args.now,
            state,
        )
        door_rows, door_stalled = doc_door_stalls(
            door_entries, door_source, cfg, args.now
        )
        needs_rows, needs_stalled = needs_you_stalls(
            needs_entries, needs_source, cfg, args.now
        )
        finance_rows, finance_stalled = finance_stalls(
            finance_open, finance_source, cfg, args.now
        )
        # A withheld item (it looks like it holds a credential) keeps its row, so
        # the stall still counts, but not its text; the items pass reports it.
        for r in finance_rows:
            if withheld(r, pattern):
                r["title"], r["url"] = "withheld finance item", None
        devclaw_rows, devclaw_stalled = devclaw_stalls(
            devclaw_entries, devclaw_source, cfg, args.now
        )
        inbox_rows, inbox_source = inbox_stalls(homes, cfg, args.now, errors)
        cron_rows, cron_source = cron_stalls(cfg, args.now, state)
        intake_spool_rows, intake_spool_source = intake_spool_stalls(
            cfg, spool, args.now
        )
        ops_spool_rows, ops_spool_source = ops_spool_stalls(cfg, ops, args.now)
        intake_stall_rows, intake_stalled = intake_index_stalls(
            intake_rows, intake_source, cfg, args.now
        )
        stalled_rows = (
            found
            + issues
            + jobs
            + threads
            + clip_rows
            + scout_rows
            + judge_rows
            + held_rows
            + unrouted_rows
            + installed_rows
            + deploy_rows
            + learnharness_rows
            + shape_rows
            + door_rows
            + needs_rows
            + finance_rows
            + devclaw_rows
            + inbox_rows
            + cron_rows
            + intake_spool_rows
            + ops_spool_rows
            + intake_stall_rows
        )
        stalled = stalled_section(stalled_rows, cfg["owners"])
        sources = {
            "backlog": {
                "read": all(v is not None for v in by_home.values()),
                "reason": None
                if all(v is not None for v in by_home.values())
                else "a home's backlog is unreadable",
            },
            "github": github,
            "jobq": jobq,
            "a2a": a2a,
            "clip": clip_source,
            "scout": scout_source,
            "scout_judge": judge_source,
            "kit_held": held_source,
            "unrouted": unrouted_stalled,
            "installed": installed_source,
            "deploy": deploy_source,
            "learnharness": learnharness_source,
            "shape": shape_source,
            "doc_door": door_stalled,
            "needs_you": needs_stalled,
            "finance": finance_stalled,
            "devclaw": devclaw_stalled,
            "inbox": inbox_source,
            "cron": cron_source,
            "intake_spool": intake_spool_source,
            "ops_spool": ops_spool_source,
            "intake": intake_stalled,
        }
    depth: dict[str, Any] | None = None
    if os.environ.get("FLEET_INTAKE_CMD") != "":
        try:
            depth = intake()
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            errors.append(f"intake depth unreadable ({exc.__class__.__name__})")
    vault = Path(os.environ.get("FLEET_VAULT") or "/srv/memory")
    how = []
    for wid, title, page in WORKFLOWS:
        url = vault_page_url(vault, page) if page else None
        how.append({"id": wid, "title": title, "url": url})
    decided_cache = load_cache(state / "status-decisions.json")
    outcomes = delivered(state, args.now, errors, vault, decided_cache)
    save_cache(state / "status-decisions.json", decided_cache)
    problem_sources = sources and {**sources, "clip": {"read": clip_checked}}
    problem_list = problems(stalled_rows, problem_sources, state, args.now, errors)
    items: list[dict[str, Any]] = []
    counted: list[dict[str, Any]] = []
    item_sources: dict[str, dict[str, Any]] = {}
    door_read = (doc_door_items(door_entries), door_source)
    devclaw_got = (devclaw_items(devclaw_entries), devclaw_source)
    for name, read in (
        ("finance", lambda _errors: (finance_open, finance_source)),
        (
            "needs_you",
            lambda _errors: (needs_you_entry_items(needs_entries), needs_source),
        ),
        ("doc_door", lambda _errors: door_read),
        ("devclaw", lambda _errors: devclaw_got),
        ("unrouted", lambda _errors: (unrouted_items(unrouted_doc), unrouted_source)),
        (
            "intake_index",
            lambda _errors: (intake_index_items(intake_rows), intake_source),
        ),
    ):
        got, item_sources[name] = read(errors)
        counted.extend(got)
        safe = [i for i in got if not withheld(i, pattern)]
        if len(safe) < len(got):
            errors.append(
                f"{len(got) - len(safe)} {name} item(s) withheld: they look like"
                " they hold a credential"
            )
        items.extend(safe)
    item_sources["jobq"] = jobq
    got = job_items(job_doc)
    counted.extend(got)
    safe = [i for i in got if not withheld(i, pattern)]
    if len(safe) < len(got):
        errors.append(
            f"{len(got) - len(safe)} jobq item(s) withheld: they look like"
            " they hold a credential"
        )
    items.extend(safe)
    goal_cache = load_cache(state / "status-goal-prs.json")
    goals, goal_sources = goal_outcomes(
        goals_config(errors),
        vault,
        homes,
        {
            "clip": clip_event_rows(clip_dir() / CLIP_FILES[3]),
            "finance": finance_doc,
            "finance_source": finance_source,
            "jobq": job_doc,
            "jobq_source": jobq,
        },
        goal_cache,
        args.now,
        run_deadline,
        pattern,
        errors,
    )
    save_cache(state / "status-goal-prs.json", goal_cache)
    save_cache(state / "status-records.json", record_cache)
    save_cache(state / "status-open-prs.json", pr_cache)
    queues = queue_summary(
        {
            "now": args.now,
            "cfg": cfg,
            "rows": stalled_rows,
            "sources": sources,
            "items": counted,
            "item_sources": item_sources,
            "clip": clip_section,
            "clip_source": clip_source,
            "records": records,
            "backlog_read": all(v is not None for v in by_home.values()),
            "slugs": {r["github"] for r in rows if r["github"]},
            "pr_cache": pr_cache,
        }
    )
    return {
        "schema": SCHEMA,
        "generated_epoch": args.now,
        "records": records,
        "projects": rows,
        "queue": queue(records, args.daily, args.now),
        "intake": depth,
        "intake_spool": spool_field(spool),
        "ops_spool": spool_field(ops),
        "how_it_works": how,
        "box_dashboard": box_dashboard(),
        "stalled": stalled,
        "stalled_sources": sources,
        "delivered": outcomes,
        "problems": problem_list,
        "external_waits": external_waits(
            {r["github"] for r in rows if r["github"]}, pr_cache, cfg
        ),
        "clip_queue": clip_section,
        "items": items,
        "item_sources": item_sources,
        "pipeline": queues,
        "goal_outcomes": goals,
        "goal_sources": goal_sources,
        "decision_measures": decision_measures(errors),
        "queue_truth": queue_truth(
            records + old_done,
            by_home,
            capped_homes,
            rows,
            old_projects,
            pr_cache,
            cfg,
            pattern,
            args.now,
        ),
        "follow_ups": [
            f"owner page for {h['title'].lower()}" for h in how if not h["url"]
        ],
        "errors": errors,
    }


def home_arg(value: str) -> tuple[str, str]:
    home_id, sep, path = value.partition("=")
    if not sep or not home_id or not path.startswith("/"):
        raise argparse.ArgumentTypeError(
            f"--home wants <id>=<absolute path>, not {value!r}"
        )
    return home_id, path


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", type=home_arg, action="append", default=[])
    parser.add_argument("--now", type=int, required=True)
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--daily", action="append", default=[])
    args = parser.parse_args(argv)
    json.dump(build(args), sys.stdout, separators=(",", ":"))
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
