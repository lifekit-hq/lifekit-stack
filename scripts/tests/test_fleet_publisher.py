"""Behaviour of scripts/fleet-publisher/fleet-publisher.sh against fixture state."""

from __future__ import annotations

import configparser
import importlib.util
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DIR = REPO / "scripts/fleet-publisher"
SCRIPT = DIR / "fleet-publisher.sh"
NOW = 1_800_000_000
# The status page's live sources stay off unless a test stubs one: no gh, no
# docker exec into a gateway, no host vault.
NO_LIVE_SOURCES = {
    "FLEET_GH": "",
    "FLEET_PROM_URL": "",
    "FLEET_GRAFANA_URL": "",
    "FLEET_CLIP_STATS": "",
    "FLEET_SCREEN_REPOS": "",
    "FLEET_INTAKE_CMD": "",
    "FLEET_INTAKE_SPOOL_CMD": "",
    "FLEET_OPS_SPOOL_DIR": "",
    "FLEET_VAULT": "/nonexistent",
    "FLEET_POLICY_DIR": "/nonexistent",
    "FLEET_SYSTEMCTL": "",
    "FLEET_CRON_CMD": "",
    "FLEET_INTENTS_CMD": "",
    "FLEET_SCHEDULED_MANIFEST": "/nonexistent",
    "FLEET_DEPLOY_STATE": "",
    "FLEET_LEARNHARNESS_SYNCED": "",
    "FLEET_INTAKE_INDEX": "",
    "FLEET_NOTIFY_DOCKER": "",
}


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """HOME is a temp dir with no clip-data, so no run reads the real
    ~/clip-data/queue; clip_world builds its queue under it."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def decision(id_, key=None, **extra):
    return {"id": id_, "key": key or id_, "verb": "captain-hold", **extra}


def summary(**overrides):
    base = {
        "schema": "fm-secondmate-home-summary.v1",
        "generated_epoch": NOW - 30,
        "valid": True,
        "active_children": [
            {"id": "a", "state": "working"},
            {"id": "b", "state": "working"},
            {"id": "c", "state": "blocked"},
        ],
        "decisions_open": [],
    }
    return {**base, **overrides}


def session(file, url, status="open", updated="2026-10-02T08:00:00Z"):
    return {"file": file, "url": url, "status": status, "updated_at": updated}


def event(ts, task="t", state="working", key=None, text=""):
    return {
        "v": 1,
        "ts": ts,
        "event": "task.status",
        "task": task,
        "state": state,
        "key": key,
        "text": text,
    }


@pytest.fixture
def fleet(tmp_path):
    out, prom = tmp_path / "out", tmp_path / "prom"
    out.mkdir()
    prom.mkdir()
    (tmp_path / "data").mkdir()

    def write(source=None, ledger=(), lavish=None):
        src = tmp_path / "home-summary.json"
        src.write_text(
            source if isinstance(source, str) else json.dumps(source or summary())
        )
        (tmp_path / "ledger.jsonl").write_text(
            "".join(json.dumps(e) + "\n" for e in ledger)
        )
        if lavish is not None:
            (tmp_path / "lavish.json").write_text(
                json.dumps({"sessions": dict(enumerate(lavish))})
            )

    def run(cwd=None, **env):
        return subprocess.run(
            ["bash", str(SCRIPT), str(out), str(prom)],
            cwd=cwd,
            env={
                **os.environ,
                "FM_HOME": str(tmp_path),
                "SUMMARY_FILE": str(tmp_path / "home-summary.json"),
                "LEDGER_FILE": str(tmp_path / "ledger.jsonl"),
                "DATA_DIR": str(tmp_path / "data"),
                "LAVISH_STATE": str(tmp_path / "lavish.json"),
                "FLEET_NOW": str(NOW),
                "FLEET_STATE_DIR": str(tmp_path / "state"),
                **NO_LIVE_SOURCES,
                **env,
            },
            capture_output=True,
            text=True,
            check=False,
        )

    def metrics():
        parsed = {}
        for line in (prom / "fleet.prom").read_text().splitlines():
            if line and not line.startswith("#"):
                name, value = line.rsplit(" ", 1)
                parsed[name] = int(value)
        return parsed

    def published():
        return json.loads((out / "home-summary.json").read_text())

    return type(
        "Fleet",
        (),
        {
            "write": staticmethod(write),
            "run": staticmethod(run),
            "metrics": staticmethod(metrics),
            "published": staticmethod(published),
            "out": out,
            "prom": prom,
            "tmp": tmp_path,
        },
    )


def test_publishes_world_readable_copy_and_worker_counts(fleet):
    fleet.write(summary())
    result = fleet.run()
    assert result.returncode == 0, result.stderr
    assert (fleet.out / "home-summary.json").stat().st_mode & 0o777 == 0o644
    assert (fleet.prom / "fleet.prom").stat().st_mode & 0o777 == 0o644
    got = fleet.published()
    assert got["published_epoch"] == NOW
    # One home: its summary unchanged, each item tagged with the home's id.
    home = fleet.tmp.name
    assert got["active_children"] == [
        {**c, "home_id": home} for c in summary()["active_children"]
    ]
    assert {k: got[k] for k in ("schema", "generated_epoch", "valid")} == {
        k: summary()[k] for k in ("schema", "generated_epoch", "valid")
    }
    assert got["homes"] == [
        {
            "id": home,
            "path": str(fleet.tmp),
            "published": True,
            "schema": "fm-secondmate-home-summary.v1",
            "generated_epoch": NOW - 30,
            "valid": True,
            "reason": None,
            "state": None,
            "counts": None,
            "invalidity": None,
        }
    ]
    m = fleet.metrics()
    assert m['fleet_workers{state="working"}'] == 2
    assert m['fleet_workers{state="blocked"}'] == 1
    assert m['fleet_workers{state="idle"}'] == 0
    assert m["fleet_decisions_open"] == 0
    assert m["fleet_oldest_decision_age_seconds"] == 0
    assert m["fleet_summary_valid"] == 1
    assert m["fleet_summary_generated_timestamp_seconds"] == NOW - 30
    assert m["fleet_publisher_last_success_timestamp_seconds"] == NOW
    assert m[f'fleet_home_summary_valid{{home="{home}"}}'] == 1
    assert m[f'fleet_home_summary_generated_timestamp_seconds{{home="{home}"}}'] == (
        NOW - 30
    )
    assert not [
        p for p in fleet.out.iterdir() if p.name not in ("home-summary.json", "journal")
    ]
    assert not [p for p in fleet.prom.iterdir() if p.name != "fleet.prom"]


def test_invalid_reason_gauge_carries_the_invalidity_kind(fleet):
    fleet.write(
        summary(
            valid=False,
            reason="in-flight backlog item has no child metadata: x",
            invalidity={"kind": "orphan_in_flight", "ids": ["x"]},
        )
    )
    assert fleet.run().returncode == 0
    home = fleet.tmp.name
    assert (
        fleet.metrics()[
            f'fleet_home_summary_invalid_reason{{home="{home}",kind="orphan_in_flight"}}'
        ]
        == 1
    )


def test_home_invalidity_is_passed_through_as_is(fleet):
    invalidity = {"kind": "terminal_in_flight", "ids": ["done-task", "other"]}
    fleet.write(
        summary(valid=False, reason="finished work in flight", invalidity=invalidity)
    )
    fleet.run()
    got = fleet.published()
    assert got["homes"][0]["valid"] is False
    assert got["homes"][0]["invalidity"] == invalidity


def test_unknown_worker_state_gets_its_own_series(fleet):
    fleet.write(summary(active_children=[{"id": "a", "state": "stuck"}]))
    fleet.run()
    assert fleet.metrics()['fleet_workers{state="stuck"}'] == 1


def test_invalid_summary_is_reported_as_invalid(fleet):
    fleet.write(summary(valid=False))
    fleet.run()
    assert fleet.metrics()["fleet_summary_valid"] == 0


def test_decision_gets_the_newest_open_board_of_its_own_data_dir(fleet):
    data = fleet.tmp / "data"
    fleet.write(
        summary(
            decisions_open=[
                decision("task-a"),
                decision("task-b"),
                decision("task-c"),
                decision("task"),
            ]
        ),
        lavish=[
            session(
                f"{data}/task-a/old.html",
                "http://board/old",
                updated="2026-10-01T00:00:00Z",
            ),
            session(
                f"{data}/task-a/plan.html",
                "http://board/new",
                updated="2026-10-02T00:00:00Z",
            ),
            session(
                f"{data}/task-a/ended.html",
                "http://board/ended",
                status="ended",
                updated="2026-10-03T00:00:00Z",
            ),
            session(f"{data}/task-b/plan.html", "http://board/b", status="ended"),
            session(f"{data}/task-c-extra/plan.html", "http://board/other"),
        ],
    )
    assert fleet.run().returncode == 0
    urls = {d["id"]: d["board_url"] for d in fleet.published()["decisions_open"]}
    assert urls == {
        "task-a": "http://board/new",
        "task-b": None,
        "task-c": None,
        "task": None,
    }


LAVISH_HOST = "http://lifekit-vps.tail1cb676.ts.net:4387"
LAVISH_ADDR = f"{LAVISH_HOST}/session/12b5d64c38b4ae60"


def test_board_address_in_the_full_question_fills_board_url_and_ask_link(fleet):
    # The glossary call's shape: the address only in the full question; the
    # short title and the 150-character reason do not carry it.
    question = (
        "Which glossary terms stay? Review the board at "
        f"https://example.com/docs and then {LAVISH_ADDR}."
    )
    fleet.write(
        summary(
            decisions_open=[
                decision(
                    "glossary-board-review",
                    title="Glossary board review",
                    reason="r" * 150,
                    question=question,
                    ask={
                        "question": "Keep these terms?",
                        "options": [],
                        "free_text_allowed": True,
                        "link": None,
                    },
                ),
                decision("plain", reason="no address here"),
            ]
        )
    )
    assert fleet.run().returncode == 0
    items = {d["id"]: d for d in fleet.published()["decisions_open"]}
    glossary = items["glossary-board-review"]
    assert glossary["board_url"] == LAVISH_ADDR
    assert glossary["ask"]["link"] == LAVISH_ADDR
    assert items["plain"]["board_url"] is None
    assert items["plain"].get("ask") is None


def test_open_session_beats_a_text_address_and_a_session_url_beats_another_link(fleet):
    data = str(fleet.tmp / "data")
    fleet.write(
        summary(
            decisions_open=[
                decision("on-disk", question=f"see {LAVISH_ADDR}"),
                decision(
                    "text-only", summary=f"docs https://x.test/a then {LAVISH_ADDR})"
                ),
                decision("other-link", reason="read https://x.test/page, please"),
            ]
        ),
        lavish=[session(f"{data}/on-disk/plan.html", f"{LAVISH_HOST}/session/disk")],
    )
    assert fleet.run().returncode == 0
    urls = {d["id"]: d["board_url"] for d in fleet.published()["decisions_open"]}
    assert urls == {
        "on-disk": f"{LAVISH_HOST}/session/disk",
        "text-only": LAVISH_ADDR,
        "other-link": "https://x.test/page",
    }


def test_another_services_session_link_does_not_outrank_the_lavish_host(fleet):
    data = str(fleet.tmp / "data")
    fleet.write(
        summary(
            decisions_open=[
                decision(
                    "glossary-board-review",
                    question=f"see https://other.example/session/abc then {LAVISH_ADDR}",
                ),
            ]
        ),
        lavish=[
            session(
                f"{data}/elsewhere/plan.html",
                f"{LAVISH_HOST}/session/gone",
                status="ended",
            )
        ],
    )
    assert fleet.run().returncode == 0
    (item,) = fleet.published()["decisions_open"]
    assert item["board_url"] == LAVISH_ADDR


def test_task_rows_get_open_url_from_their_board_or_their_text(fleet):
    data = str(fleet.tmp / "data")
    fleet.write(
        summary(
            active_children=[
                {"id": "a", "state": "working", "status": f"board up at {LAVISH_ADDR}"},
                {"id": "b", "state": "working"},
                {"id": "c", "state": "working"},
            ],
            queued=[{"id": "q", "reason": f"waits on {LAVISH_ADDR}"}, {"id": "z"}],
        ),
        lavish=[session(f"{data}/c/plan.html", f"{LAVISH_HOST}/session/c")],
    )
    assert fleet.run().returncode == 0
    published = fleet.published()
    assert {t["id"]: t.get("open_url") for t in published["active_children"]} == {
        "a": LAVISH_ADDR,
        "b": None,
        "c": f"{LAVISH_HOST}/session/c",
    }
    assert {t["id"]: t.get("open_url") for t in published["queued"]} == {
        "q": LAVISH_ADDR,
        "z": None,
    }


@pytest.mark.parametrize("lavish", [None, "not json"])
def test_missing_or_broken_lavish_state_still_publishes(fleet, lavish):
    fleet.write(summary(decisions_open=[decision("x")]))
    if lavish:
        (fleet.tmp / "lavish.json").write_text(lavish)
    assert fleet.run().returncode == 0
    assert fleet.published()["decisions_open"][0]["board_url"] is None


def stub(path, body):
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(0o755)
    return str(path)


HOLD_BINDS_BOUND_AND_WRONG = (
    'case "$1 $2" in "binding lavish-bound"|"binding lavish-wrong") echo "(any)";;'
    " *) exit 1;; esac"
)
# `list` answers the ids in LISTED_IDS (default: both decisions) from anywhere;
# every `show` is recorded in SHOW_LOG when set, and answers only from the home.
TASKS_AXI_ONLY_FROM_FM_HOME = (
    'if [[ "$1" == list ]]; then\n'
    '  echo "count: 0"; echo "tasks[0]{id,state,kind,repo,title,priority}:"\n'
    '  for i in ${LISTED_IDS-held-call other-call}; do echo "  $i,queued,ship,r,\\"T\\",-"; done\n'
    "  exit 0\n"
    "fi\n"
    '[[ -z "${SHOW_LOG:-}" ]] || echo "$2" >> "$SHOW_LOG"\n'
    '[[ "$PWD" == "$EXPECTED_PWD" ]] || { echo "NOT_FOUND" >&2; exit 1; }\n'
    'echo "body: \\"Captain hold origin: scout-origin\\n\\nRouted by x\\""'
)


def bound_board_fleet(fleet):
    data = fleet.tmp / "data"
    fleet.write(
        summary(decisions_open=[decision("held-call"), decision("other-call")]),
        lavish=[
            session(f"{data}/scout-origin/board.html", "http://board/bound"),
            session(f"{data}/elsewhere/board.html", "http://board/wrong"),
            session(f"{data}/scout-origin/unbound.html", "http://board/unbound"),
        ],
    )


def test_board_url_follows_the_captain_hold_binding_not_the_directory(fleet):
    hold = stub(fleet.tmp / "hold.sh", HOLD_BINDS_BOUND_AND_WRONG)
    tasks = stub(fleet.tmp / "tasks.sh", TASKS_AXI_ONLY_FROM_FM_HOME)
    bound_board_fleet(fleet)
    # The session key is the last url segment: only "bound" and "wrong" are bound.
    result = fleet.run(
        CAPTAIN_HOLD=hold,
        TASKS_AXI=tasks,
        FM_HOME=str(fleet.tmp),
        EXPECTED_PWD=str(fleet.tmp),
    )
    assert result.returncode == 0, result.stderr
    urls = {d["id"]: d["board_url"] for d in fleet.published()["decisions_open"]}
    assert urls == {
        "held-call": "http://board/bound",
        "other-call": "http://board/bound",
    }


def test_hold_origin_lookup_runs_from_the_fleet_home(fleet, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    hold = stub(fleet.tmp / "hold.sh", HOLD_BINDS_BOUND_AND_WRONG)
    tasks = stub(fleet.tmp / "tasks.sh", TASKS_AXI_ONLY_FROM_FM_HOME)
    bound_board_fleet(fleet)
    env = {"CAPTAIN_HOLD": hold, "TASKS_AXI": tasks, "EXPECTED_PWD": str(fleet.tmp)}
    # A lookup the backlog cannot answer is logged, and the board falls back.
    result = fleet.run(cwd=elsewhere, FM_HOME=str(elsewhere), **env)
    assert result.returncode == 0
    assert "tasks-axi show held-call failed: NOT_FOUND" in result.stderr
    assert {d["board_url"] for d in fleet.published()["decisions_open"]} == {None}
    # Run from FM_HOME it answers, whatever directory the publisher started in.
    result = fleet.run(cwd=elsewhere, FM_HOME=str(fleet.tmp), **env)
    assert result.returncode == 0, result.stderr
    assert {d["board_url"] for d in fleet.published()["decisions_open"]} == {
        "http://board/bound"
    }


def test_decisions_without_a_backlog_record_are_not_looked_up_or_logged(
    fleet, tmp_path
):
    hold = stub(fleet.tmp / "hold.sh", HOLD_BINDS_BOUND_AND_WRONG)
    tasks = stub(fleet.tmp / "tasks.sh", TASKS_AXI_ONLY_FROM_FM_HOME)
    shows = tmp_path / "shows.log"
    bound_board_fleet(fleet)
    env = {
        "CAPTAIN_HOLD": hold,
        "TASKS_AXI": tasks,
        "FM_HOME": str(fleet.tmp),
        "EXPECTED_PWD": str(fleet.tmp),
        "LISTED_IDS": "held-call",
        "SHOW_LOG": str(shows),
    }
    for _ in range(3):
        result = fleet.run(**env)
        assert result.returncode == 0, result.stderr
        assert "tasks-axi" not in result.stderr
    assert set(shows.read_text().split()) == {"held-call"}
    urls = {d["id"]: d["board_url"] for d in fleet.published()["decisions_open"]}
    # The decision with a record is still placed under its origin's board.
    assert urls["held-call"] == "http://board/bound"


def test_a_failing_show_for_a_listed_decision_is_still_logged(fleet):
    hold = stub(fleet.tmp / "hold.sh", HOLD_BINDS_BOUND_AND_WRONG)
    tasks = stub(fleet.tmp / "tasks.sh", TASKS_AXI_ONLY_FROM_FM_HOME)
    bound_board_fleet(fleet)
    result = fleet.run(
        CAPTAIN_HOLD=hold,
        TASKS_AXI=tasks,
        FM_HOME=str(fleet.tmp),
        EXPECTED_PWD=str(fleet.tmp / "not-the-home"),
        LISTED_IDS="held-call",
    )
    assert result.returncode == 0, result.stderr
    assert "tasks-axi show held-call failed: NOT_FOUND" in result.stderr
    assert "other-call" not in result.stderr


def test_hold_origin_lookup_puts_the_tasks_axi_directory_on_path(fleet, tmp_path):
    bindir = tmp_path / "toolchain"
    bindir.mkdir()
    stub(bindir / "node", "exit 0\n")
    tasks = stub(
        bindir / "tasks-axi",
        'command -v node > /dev/null || { echo "node: not found" >&2; exit 127; }\n'
        + TASKS_AXI_ONLY_FROM_FM_HOME,
    )
    hold = stub(fleet.tmp / "hold.sh", HOLD_BINDS_BOUND_AND_WRONG)
    bound_board_fleet(fleet)
    result = fleet.run(
        CAPTAIN_HOLD=hold,
        TASKS_AXI=tasks,
        FM_HOME=str(fleet.tmp),
        EXPECTED_PWD=str(fleet.tmp),
        # Only the system dirs plus wherever jq lives: node must come from tasks-axi.
        PATH=f"/usr/bin:/bin:{Path(shutil.which('jq')).parent}",
    )
    assert result.returncode == 0, result.stderr
    assert "node: not found" not in result.stderr
    assert {d["board_url"] for d in fleet.published()["decisions_open"]} == {
        "http://board/bound"
    }


def test_board_url_falls_back_to_the_directory_when_nothing_is_bound(fleet):
    data = fleet.tmp / "data"
    hold = stub(fleet.tmp / "hold.sh", "exit 1")
    fleet.write(
        summary(decisions_open=[decision("task-a")]),
        lavish=[session(f"{data}/task-a/plan.html", "http://board/dir")],
    )
    assert fleet.run(CAPTAIN_HOLD=hold).returncode == 0
    assert fleet.published()["decisions_open"][0]["board_url"] == "http://board/dir"


# A lavish-axi that opens a session for the file it is given the way the real
# one does: it lists the session in the Lavish state and prints its address.
# FAIL_FOR names a board it refuses; every call is logged to OPEN_LOG.
LAVISH_OPENS_SESSION = (
    'echo "$1" >> "$OPEN_LOG"\n'
    'case "$1" in *"${FAIL_FOR:-%none%}"*) echo "boom" >&2; exit 1;; esac\n'
    'key="board$(wc -l < "$OPEN_LOG" | tr -d " ")"\n'
    '[[ -f "$LAVISH_STATE" ]] || echo \'{"sessions":{}}\' > "$LAVISH_STATE"\n'
    'jq --arg f "$1" --arg k "$key" \'.sessions[$k] = {file: $f, status: "open",'
    ' url: ("http://lavish.test:4387/session/" + $k), updated_at: "2026-12-06T00:00:00Z"}\''
    ' "$LAVISH_STATE" > "$LAVISH_STATE.new" && mv "$LAVISH_STATE.new" "$LAVISH_STATE"\n'
    'printf "session:\\n  file: %s\\n  url: \\"http://lavish.test:4387/session/%s\\"\\n  status: opened\\n" "$1" "$key"\n'
)
HOLD_LOGS_BINDS = (
    '[[ "$1" == bind ]] || exit 1\n'
    'echo "$FM_HOME $2 $3" >> "$BIND_LOG"\n'
    'echo "bound: $2 -> $3"'
)
OPTIONS_ASK = {
    "question": "Ship the <b>polish</b> list?",
    "options": [
        {"id": "accept", "label": "Accept all", "recommended": True},
        {"id": "review", "label": "Review one by one", "recommended": False},
    ],
    "free_text_allowed": True,
    "link": "https://example.test/ctx",
}


def call_boards_fleet(fleet, decisions, asks=None):
    """A home whose open calls are `decisions`; `asks` maps a call id to the
    data/<id>/ask.json the filing path wrote for it."""
    data = fleet.tmp / "data"
    for call_id, ask in (asks or {}).items():
        (data / call_id).mkdir(parents=True, exist_ok=True)
        (data / call_id / "ask.json").write_text(json.dumps(ask))
    fleet.write(summary(decisions_open=decisions))
    log = fleet.tmp / "opened.log"
    binds = fleet.tmp / "binds.log"
    env = {
        "FLEET_LAVISH_AXI": stub(fleet.tmp / "lavish-axi", LAVISH_OPENS_SESSION),
        "CAPTAIN_HOLD": stub(fleet.tmp / "hold.sh", HOLD_LOGS_BINDS),
        "OPEN_LOG": str(log),
        "BIND_LOG": str(binds),
    }
    return env, log, binds


def test_call_filed_with_options_gets_a_board_and_its_row_carries_the_address(fleet):
    env, log, binds = call_boards_fleet(
        fleet, [decision("held-call")], {"held-call": OPTIONS_ASK}
    )
    result = fleet.run(**env)
    assert result.returncode == 0, result.stderr
    (row,) = fleet.published()["decisions_open"]
    assert row["board_url"] == "http://lavish.test:4387/session/board1"
    assert row["ask"]["link"] == row["board_url"] or row["ask"]["link"].startswith(
        "https://example.test"
    )
    board = fleet.tmp / "data/held-call/.lavish/board.html"
    assert log.read_text().split() == [str(board)]
    # Bound to the decision through the home's captain-hold CLI, as that home.
    assert binds.read_text().split() == [str(fleet.tmp), "lavish-board1", "held-call"]
    page = board.read_text()
    assert 'value="accept" data-label="Accept all" checked' in page
    assert 'value="review" data-label="Review one by one">' in page
    assert "Ship the &lt;b&gt;polish&lt;/b&gt; list?" in page
    assert "<b>polish</b>" not in page
    assert 'name="text"' in page
    assert 'data-lavish-annotate="off"' in page
    assert "'answer ' + f.dataset.decision" in page
    # A second publish finds the board it opened and opens nothing more.
    assert fleet.run(**env).returncode == 0
    assert len(log.read_text().split()) == 1
    assert fleet.published()["decisions_open"][0]["board_url"] == row["board_url"]


def test_call_board_is_built_from_the_snapshots_own_ask(fleet):
    env, log, _ = call_boards_fleet(
        fleet, [decision("held-call", ask={**OPTIONS_ASK, "link": None})]
    )
    assert fleet.run(**env).returncode == 0
    (row,) = fleet.published()["decisions_open"]
    assert row["board_url"] == "http://lavish.test:4387/session/board1"
    assert row["ask"]["link"] == row["board_url"]


def test_no_call_board_without_lavish_axi_options_or_a_needing_call(fleet):
    free_text = {**OPTIONS_ASK, "options": []}
    env, log, _ = call_boards_fleet(
        fleet,
        [
            decision("no-ask"),
            decision("no-options"),
            decision("has-board"),
            decision("has-text-link", question="see http://elsewhere.test/page"),
        ],
        {
            "no-options": free_text,
            "has-board": OPTIONS_ASK,
            "has-text-link": OPTIONS_ASK,
        },
    )
    data = fleet.tmp / "data"
    fleet.write(
        summary(
            decisions_open=[
                decision("no-ask"),
                decision("no-options"),
                decision("has-board"),
                decision("has-text-link", question="see http://elsewhere.test/page"),
            ]
        ),
        lavish=[session(f"{data}/has-board/plan.html", "http://board/own")],
    )
    # Off unless the box names lavish-axi.
    without = {k: v for k, v in env.items() if k != "FLEET_LAVISH_AXI"}
    assert fleet.run(**without).returncode == 0
    assert not log.exists()
    assert fleet.run(**env).returncode == 0
    assert not log.exists()
    urls = {d["id"]: d["board_url"] for d in fleet.published()["decisions_open"]}
    assert urls == {
        "no-ask": None,
        "no-options": None,
        "has-board": "http://board/own",
        "has-text-link": "http://elsewhere.test/page",
    }


def test_call_board_failures_are_logged_and_never_fail_the_publish(fleet):
    env, log, binds = call_boards_fleet(
        fleet,
        [decision("bad-call"), decision("good-call")],
        {"bad-call": OPTIONS_ASK, "good-call": OPTIONS_ASK},
    )
    result = fleet.run(FAIL_FOR="bad-call", **env)
    assert result.returncode == 0, result.stderr
    assert "call board for bad-call not opened" in result.stderr
    urls = {d["id"]: d["board_url"] for d in fleet.published()["decisions_open"]}
    assert urls["bad-call"] is None
    assert urls["good-call"].startswith("http://lavish.test:4387/session/")
    # A refused board is not retried every minute: its file stays.
    assert fleet.run(FAIL_FOR="bad-call", **env).returncode == 0
    assert log.read_text().count("bad-call") == 1
    # A hold that cannot bind leaves the board linked through its directory.
    fleet.write(
        summary(decisions_open=[decision("unbound-call")]),
    )
    (fleet.tmp / "data/unbound-call").mkdir()
    (fleet.tmp / "data/unbound-call/ask.json").write_text(json.dumps(OPTIONS_ASK))
    broken = stub(fleet.tmp / "hold.sh", "echo no >&2; exit 1")
    result = fleet.run(**{**env, "CAPTAIN_HOLD": broken})
    assert result.returncode == 0
    assert "call board for unbound-call not bound" in result.stderr
    (row,) = fleet.published()["decisions_open"]
    assert row["board_url"].startswith("http://lavish.test:4387/session/")


def test_call_boards_are_capped_per_run(fleet):
    ids = [f"call-{n}" for n in range(5)]
    env, log, _ = call_boards_fleet(
        fleet, [decision(i) for i in ids], {i: OPTIONS_ASK for i in ids}
    )
    assert fleet.run(**env).returncode == 0
    assert len(log.read_text().split()) == 3
    assert fleet.run(**env).returncode == 0
    assert len(log.read_text().split()) == 5


def test_an_ended_call_board_is_not_reopened(fleet):
    env, log, _ = call_boards_fleet(
        fleet, [decision("held-call")], {"held-call": OPTIONS_ASK}
    )
    assert fleet.run(**env).returncode == 0
    state = json.loads((fleet.tmp / "lavish.json").read_text())
    for s in state["sessions"].values():
        s["status"] = "ended"
    (fleet.tmp / "lavish.json").write_text(json.dumps(state))
    assert fleet.run(**env).returncode == 0
    assert len(log.read_text().split()) == 1
    assert fleet.published()["decisions_open"][0]["board_url"] is None


def test_a_board_bound_to_the_decision_links_wherever_its_file_lives(fleet):
    # The boards the dashboard calls had no address for: opened by a scout in
    # its own directory, bound to the call by id.
    data = fleet.tmp / "data"
    hold = stub(
        fleet.tmp / "hold.sh",
        'case "$1 $2" in "binding lavish-aa42") echo dash-polish-board;;'
        ' "binding lavish-3770") echo devclaw-console-polish-board;;'
        ' "binding lavish-12b5") echo glossary-board;; *) exit 1;; esac',
    )
    fleet.write(
        summary(
            decisions_open=[
                decision("dash-polish-board"),
                decision("devclaw-console-polish-board"),
                decision("glossary-board"),
            ]
        ),
        lavish=[
            session(
                f"{data}/dash-polish-scout/.lavish/b.html",
                f"{LAVISH_HOST}/session/aa42",
            ),
            session(
                f"{data}/devclaw-console-polish-scout/.lavish/b.html",
                f"{LAVISH_HOST}/session/3770",
            ),
            session(
                f"{data}/glossary-one-run/.lavish/board.html",
                f"{LAVISH_HOST}/session/12b5",
            ),
        ],
    )
    assert fleet.run(CAPTAIN_HOLD=hold).returncode == 0
    urls = {d["id"]: d["board_url"] for d in fleet.published()["decisions_open"]}
    assert urls == {
        "dash-polish-board": f"{LAVISH_HOST}/session/aa42",
        "devclaw-console-polish-board": f"{LAVISH_HOST}/session/3770",
        "glossary-board": f"{LAVISH_HOST}/session/12b5",
    }


def test_finished_reports_are_copied_and_served_by_url(fleet):
    data = fleet.tmp / "data"
    (data / "scout-a").mkdir()
    (data / "scout-a/report.md").write_text("# Report A\n")
    fleet.write(
        summary(
            landed=[
                {
                    "id": "scout-a",
                    "title": "Scout: a",
                    "report_path": "data/scout-a/report.md",
                }
            ]
        )
    )
    assert (
        fleet.run(
            REPORT_ROOT=str(fleet.tmp), REPORT_URL_BASE="/api/fleet/reports/"
        ).returncode
        == 0
    )
    (item,) = fleet.published()["landed"]
    assert item["report_url"] == "/api/fleet/reports/scout-a/report.md"
    assert item["report_path"] == "data/scout-a/report.md"
    copy = fleet.out / "reports/scout-a/report.md"
    assert copy.read_text() == "# Report A\n"
    assert copy.stat().st_mode & 0o777 == 0o644
    assert (fleet.out / "reports").stat().st_mode & 0o777 == 0o755
    # Once no landed item names a report the stale copy goes away.
    fleet.write(summary())
    assert fleet.run().returncode == 0
    assert not (fleet.out / "reports").exists()
    assert not [
        p for p in fleet.out.iterdir() if p.name not in ("home-summary.json", "journal")
    ]


def test_republishing_reports_keeps_served_ones_in_place_and_drops_stale(fleet):
    data = fleet.tmp / "data"
    for id_ in ("keep", "drop"):
        (data / id_).mkdir()
        (data / id_ / "report.md").write_text(f"# {id_} v1\n")

    def landed(*ids):
        return summary(
            landed=[
                {"id": i, "title": i, "report_path": f"data/{i}/report.md"} for i in ids
            ]
        )

    fleet.write(landed("keep", "drop"))
    assert fleet.run(REPORT_ROOT=str(fleet.tmp)).returncode == 0
    served = fleet.out / "reports"
    served_inode = served.stat().st_ino
    (data / "keep/report.md").write_text("# keep v2\n")
    fleet.write(landed("keep"))
    assert fleet.run(REPORT_ROOT=str(fleet.tmp)).returncode == 0
    assert served.stat().st_ino == served_inode
    assert (served / "keep/report.md").read_text() == "# keep v2\n"
    assert not (served / "drop").exists()
    assert sorted(p.name for p in served.iterdir()) == ["keep"]
    assert sorted(p.name for p in fleet.out.iterdir()) == [
        "home-summary.json",
        "journal",
        "reports",
    ]


def test_reports_outside_the_data_dir_or_with_credentials_are_not_served(fleet):
    data = fleet.tmp / "data"
    (data / "ok").mkdir()
    (data / "ok/report.md").write_text("fine")
    (data / "secret").mkdir()
    (data / "secret/report.md").write_text("key " + "ghp_" + "A" * 24)
    (fleet.tmp / "outside.md").write_text("outside")
    (data / "link").mkdir()
    (data / "link/report.md").symlink_to(fleet.tmp / "outside.md")
    (data / "notes.txt").write_text("not markdown")
    paths = {
        "ok": "data/ok/report.md",
        "secret": "data/secret/report.md",
        "link": "data/link/report.md",
        "dotdot": "data/../outside.md",
        "abs": str(fleet.tmp / "outside.md"),
        "txt": "data/notes.txt",
        "missing": "data/missing/report.md",
    }
    fleet.write(
        summary(
            landed=[{"id": k, "title": k, "report_path": v} for k, v in paths.items()]
        )
    )
    assert fleet.run(REPORT_ROOT=str(fleet.tmp)).returncode == 0
    urls = {i["id"]: i["report_url"] for i in fleet.published()["landed"]}
    assert urls == {
        "ok": "reports/ok/report.md",
        **{k: None for k in paths if k != "ok"},
    }
    assert sorted(p.name for p in (fleet.out / "reports").iterdir()) == ["ok"]


def test_oldest_decision_age_uses_ledger_open_time_then_hold_days(fleet):
    fleet.write(
        summary(
            decisions_open=[
                decision("newer", "k1"),
                decision("older", "k2"),
                decision("held", hold_age_days=2),
                decision("unknown", "k9"),
            ]
        ),
        ledger=[
            event(NOW - 600, "newer", "needs-decision", "k1"),
            event(NOW - 1000, "older", "needs-decision", "k2"),
            event(NOW - 100, "older", "working", "k2"),
            event(NOW - 9000, "older", "needs-decision", "other-key"),
        ],
    )
    fleet.run()
    m = fleet.metrics()
    assert m["fleet_decisions_open"] == 4
    assert m["fleet_oldest_decision_age_seconds"] == 2 * 86400


def aged_call(id_, days, **extra):
    """A captain call the snapshot bucketed as aged: it sits in queued only."""
    return {
        "id": id_,
        "title": f"Call {id_}",
        "question": f"Call {id_}: pick one",
        "hold_reason": "pick one",
        "hold_kind": "captain",
        "hold_bucket": "aged",
        "hold_age_days": days,
        "hold_until": None,
        "captain_actionable": False,
        **extra,
    }


def test_a_call_held_20_days_is_counted_and_its_wait_grows_each_day(fleet):
    fleet.write(
        summary(
            generated_epoch=NOW,
            decisions_open=[decision("live", hold_age_days=3)],
            queued=[{"id": "q"}, aged_call("old", 20), held("dat", "dated")],
            counts={"decisions_open": 1, "queued": 3},
        )
    )
    assert fleet.run().returncode == 0
    got = fleet.published()
    assert got["counts"]["decisions_open"] == 2
    assert [(d["id"], d["days_waited"]) for d in got["decisions_open"]] == [
        ("live", 3),
        ("old", 20),
    ]
    old = got["decisions_open"][1]
    assert old["verb"] == "captain-hold"
    assert old["question"] == "Call old: pick one"
    assert old["summary"] == "Call old"
    assert old["hold_bucket"] == "aged"
    assert old["home_id"] == fleet.tmp.name
    assert len(got["queued"]) == 3  # the queued list itself is unchanged
    m = fleet.metrics()
    assert m["fleet_decisions_open"] == 2
    assert m["fleet_oldest_decision_age_seconds"] == 20 * 86400

    # The next day, with the same summary, the wait reads one day longer.
    assert fleet.run(FLEET_NOW=str(NOW + 86400)).returncode == 0
    assert [d["days_waited"] for d in fleet.published()["decisions_open"]] == [4, 21]


def test_days_waited_comes_from_the_ledger_before_the_hold_age(fleet):
    fleet.write(
        summary(
            generated_epoch=NOW,
            decisions_open=[
                decision("asked", "k1", hold_age_days=9),
                decision("unknown", "k2"),
            ],
        ),
        ledger=[event(NOW - 2 * 86400 - 5, "asked", "needs-decision", "k1")],
    )
    assert fleet.run().returncode == 0
    got = fleet.published()["decisions_open"]
    assert [(d["id"], d["days_waited"]) for d in got] == [
        ("asked", 2),
        ("unknown", None),
    ]


def test_an_aged_call_already_listed_or_folded_is_not_added_twice(homes):
    vps = make_home(
        homes.tmp,
        "fm-vps",
        summary(
            decisions_open=[decision("old", hold_age_days=15)],
            queued=[aged_call("old", 15), aged_call("other", 16)],
            counts={"decisions_open": 1},
        ),
    )
    assert homes.run(vps).returncode == 0
    got = homes.published()
    assert [d["id"] for d in got["decisions_open"]] == ["old", "other"]
    assert got["counts"]["decisions_open"] == 2


def backlog_record(id_, state="queued", **extra):
    """A record as the home's `fm-fleet-snapshot.sh --contribution-input` gives it."""
    return {
        "id": id_,
        "title": f"Task {id_}",
        "state": state,
        "structured": True,
        "current_role": "queued" if state == "queued" else "worker",
        "blocked_by": None,
        "blocked_by_ids": [],
        "unresolved_blocker_ids": [],
        "blocked_reason": None,
        "hold_reason": None,
        "hold_kind": None,
        "hold_until": None,
        "hold_bucket": None,
        "hold_age_days": None,
        "captain_actionable": False,
        "repo": "lifekit-stack",
        "kind": "ship",
        "since": "2026-11-01",
        "body_lines": ["long body text the summary never carries"],
        **extra,
    }


def hundred_queued_home(fleet, aged_at=89):
    """100 queued records, the one at position 90 an aged captain call, and a
    summary that lists the first 20 and counts the other 80 as omitted. The
    home's snapshot CLI answers the backlog read and logs each call."""
    records = [backlog_record(f"q{n:03}") for n in range(100)]
    records[aged_at] = backlog_record(
        f"q{aged_at:03}",
        title="Pick the vendor",
        hold_kind="captain",
        hold_reason="which vendor",
        hold_bucket="aged",
        hold_age_days=30,
        since="2026-10-01",
    )
    records += [
        backlog_record("done1", state="done"),
        backlog_record("busy", state="in_flight", current_role="held"),
        backlog_record("old-row", state="queued", structured=False),
    ]
    (fleet.tmp / "bin").mkdir(exist_ok=True)
    (fleet.tmp / "backlog.json").write_text(
        json.dumps({"backlog": {"present": True, "records": records}, "tasks": []})
    )
    stub(
        fleet.tmp / "bin/fm-fleet-snapshot.sh",
        'echo "$* FM_HOME=$FM_HOME" >> "$(dirname "$0")/../snapshot-calls.log"\n'
        '[ "$1" = --contribution-input ] && cat "$(dirname "$0")/../backlog.json"\n',
    )
    listed = [{"id": r["id"], "title": r["title"]} for r in records[:20]]
    fleet.write(
        summary(
            generated_epoch=NOW,
            active_children=[{"id": "busy", "state": "working"}],
            queued=listed,
            counts={"decisions_open": 0, "queued": 100},
            omitted=[
                {"surface": "queued", "count": 80},
                {"surface": "landed", "count": 3},
            ],
        )
    )
    return records


def test_queued_rows_past_the_summary_cap_come_from_the_home_backlog(fleet):
    hundred_queued_home(fleet)
    result = fleet.run()
    assert result.returncode == 0, result.stderr
    got = fleet.published()
    # Every queued row is listed: the 20 the summary gave first, then the rest.
    ids = [q["id"] for q in got["queued"]]
    assert len(ids) == 100 == got["counts"]["queued"]
    assert ids[:20] == [f"q{n:03}" for n in range(20)]
    assert sorted(ids) == [f"q{n:03}" for n in range(100)]
    assert got["omitted"] == [
        {"surface": "landed", "count": 3, "home_id": fleet.tmp.name}
    ]
    # The aged call at position 90 is on the page, in the decisions and their count.
    call = next(q for q in got["queued"] if q["id"] == "q089")
    assert call["hold_bucket"] == "aged"
    assert call["question"] == "Pick the vendor: which vendor"
    assert "body_lines" not in call and call["home_id"] == fleet.tmp.name
    assert [(d["id"], d["days_waited"]) for d in got["decisions_open"]] == [
        ("q089", 30)
    ]
    assert got["counts"]["decisions_open"] == 1
    assert got["counts"]["queued_open"] == 99
    assert fleet.metrics()["fleet_decisions_open"] == 1
    assert fleet.metrics()["fleet_oldest_decision_age_seconds"] == 30 * 86400
    # One read, from the home.
    calls = (fleet.tmp / "snapshot-calls.log").read_text().splitlines()
    assert calls == [f"--contribution-input FM_HOME={fleet.tmp}"]


def test_the_backlog_is_read_only_when_the_summary_cut_its_queued_list(fleet):
    hundred_queued_home(fleet)
    full = json.loads((fleet.tmp / "home-summary.json").read_text())
    fleet.write({**full, "omitted": [{"surface": "landed", "count": 3}]})
    assert fleet.run().returncode == 0
    assert len(fleet.published()["queued"]) == 20
    assert not (fleet.tmp / "snapshot-calls.log").exists()


def test_a_failed_backlog_read_leaves_the_queued_list_as_the_summary_gave_it(fleet):
    hundred_queued_home(fleet)
    stub(fleet.tmp / "bin/fm-fleet-snapshot.sh", "echo 'backlog locked' >&2; exit 1\n")
    result = fleet.run()
    assert result.returncode == 0, result.stderr
    assert "backlog read failed: backlog locked" in result.stderr
    got = fleet.published()
    assert len(got["queued"]) == 20
    assert {"surface": "queued", "count": 80, "home_id": fleet.tmp.name} in got[
        "omitted"
    ]
    assert got["counts"]["decisions_open"] == 0


def test_a_cut_row_that_looks_like_a_credential_keeps_the_cut(fleet):
    records = hundred_queued_home(fleet)
    records[50]["title"] = "token sk-ant-abc123 pasted"
    (fleet.tmp / "backlog.json").write_text(
        json.dumps({"backlog": {"present": True, "records": records}, "tasks": []})
    )
    result = fleet.run()
    assert result.returncode == 0, result.stderr
    assert "looks like it holds a credential" in result.stderr
    assert len(fleet.published()["queued"]) == 20
    assert "sk-ant-" not in (fleet.out / "home-summary.json").read_text()


def test_oldest_decision_age_from_ledger_alone(fleet):
    fleet.write(
        summary(decisions_open=[decision("a", "k1"), decision("b", "k2")]),
        ledger=[
            event(NOW - 600, "a", "needs-decision", "k1"),
            event(NOW - 1000, "b", "needs-decision", "k2"),
        ],
    )
    fleet.run()
    assert fleet.metrics()["fleet_oldest_decision_age_seconds"] == 1000


def test_usage_limit_events_counted_in_the_last_hour_only(fleet):
    fleet.write(
        summary(),
        ledger=[
            event(NOW - 10, text="blocked: Usage limit reached, needs rerun"),
            event(NOW - 3000, key="usage-limit-123"),
            event(NOW - 3500, text="usage-limit pause until reset"),
            event(NOW - 3700, text="usage limit reached"),
            event(NOW - 20, text="lint failed"),
            {
                "v": 1,
                "ts": NOW - 5,
                "event": "task.dispatched",
                "task": "t",
                "text": "usage limit",
            },
        ],
    )
    fleet.run()
    assert fleet.metrics()["fleet_usage_limit_events_1h"] == 3


def test_ledger_tolerates_garbage_lines_and_absence(fleet):
    fleet.write(summary())
    (fleet.tmp / "ledger.jsonl").write_text('not json\n{"ts": 1}\n')
    assert fleet.run().returncode == 0
    (fleet.tmp / "ledger.jsonl").unlink()
    assert fleet.run().returncode == 0
    assert fleet.metrics()["fleet_usage_limit_events_1h"] == 0


@pytest.mark.parametrize(
    "source",
    [
        "{not json",
        json.dumps({"schema": "other", "generated_epoch": 1}),
        json.dumps({"schema": "fm-secondmate-home-summary.v1"}),
    ],
    ids=["malformed", "wrong-schema", "no-epoch"],
)
def test_bad_source_keeps_previous_files(fleet, source):
    fleet.write(summary())
    assert fleet.run().returncode == 0
    before = (
        (fleet.out / "home-summary.json").read_text(),
        (fleet.prom / "fleet.prom").read_text(),
    )
    fleet.write(source)
    assert fleet.run(FLEET_NOW=str(NOW + 60)).returncode != 0
    assert (
        (fleet.out / "home-summary.json").read_text(),
        (fleet.prom / "fleet.prom").read_text(),
    ) == before


def test_missing_source_keeps_previous_files(fleet):
    fleet.write(summary())
    fleet.run()
    (fleet.tmp / "home-summary.json").unlink()
    assert fleet.run().returncode != 0
    assert fleet.published()["generated_epoch"] == NOW - 30


@pytest.mark.parametrize(
    "secret",
    [
        "sk-" + "ant-" + "a" * 20,
        "ghp_" + "A" * 24,
        "xoxb-" + "1" * 12,
        "-----BEGIN " + "OPENSSH PRIVATE KEY-----",
        "tskey-" + "auth-abc123",
    ],
)
def test_summary_carrying_a_credential_is_not_published(fleet, secret):
    fleet.write(summary(decisions_open=[decision("x", reason=f"leaked {secret}")]))
    result = fleet.run()
    assert result.returncode == 3
    assert not (fleet.out / "home-summary.json").exists()
    assert secret not in result.stderr


def test_ordinary_token_talk_is_not_a_credential(fleet):
    fleet.write(
        summary(
            decisions_open=[
                decision("x", summary="rotate the setup-token and the api key")
            ]
        )
    )
    assert fleet.run().returncode == 0


def daily_row(date, home=None, **over):
    row = {
        "schema": "fleet-metrics-daily.v1",
        "date": date,
        "home": home,
        "computed_at": f"{date}T23:59:00Z",
        "partial": False,
        "backfilled": False,
        "runs": 10,
        "first_pass_runs": 4,
        "fix_rounds": 7,
        "merged_prs": 3,
        "weighted_tokens": 1000,
        "stall_task_hours": 1.5,
        "asks_new": {"t0": 0, "t1": 1, "t2": 2, "untiered": 3},
        "asks_avoidable": 1,
        "ask_answer_hours_median": None,
        "allowance_week_pct": 19,
        "five_hour_peak_pct": 8,
        "by_tier": {"sonnet": {"runs": 3, "first_pass": 1}},
        "peak_workers": 6,
        "mem_available_min": 6278980,
        "swap_used_max": 0,
        "psi_some_max": 0.18,
    }
    return {**row, **over}


@pytest.fixture
def daily(fleet):
    home = fleet.tmp.name
    src = fleet.tmp / "data" / "fleet-metrics"
    out = fleet.out / "metrics" / "daily.jsonl"

    def write(*rows):
        src.mkdir(exist_ok=True)
        (src / "daily.jsonl").write_text(
            "".join(
                r
                if isinstance(r, str)
                else json.dumps({**r, "home": r["home"] or home}) + "\n"
                for r in rows
            )
        )

    def read():
        return [json.loads(x) for x in out.read_text().splitlines()]

    fleet.write(summary())
    return type(
        "Daily",
        (),
        {
            "write": staticmethod(write),
            "read": staticmethod(read),
            "out": out,
            "home": home,
        },
    )


def test_daily_metrics_are_copied_sorted_by_date(fleet, daily):
    daily.write(daily_row("2026-10-12"), daily_row("2026-10-11"))
    result = fleet.run()
    assert result.returncode == 0, result.stderr
    assert [r["date"] for r in daily.read()] == ["2026-10-11", "2026-10-12"]
    assert {r["home"] for r in daily.read()} == {daily.home}
    assert daily.out.stat().st_mode & 0o777 == 0o644


def test_daily_metrics_rerun_replaces_the_day_never_duplicates(fleet, daily):
    daily.write(daily_row("2026-10-13", partial=True, runs=2))
    assert fleet.run().returncode == 0
    assert [(r["runs"], r["partial"]) for r in daily.read()] == [(2, True)]
    # The capture appends: the later row for the date wins, in file order.
    daily.write(
        daily_row("2026-10-13", partial=True, runs=2),
        daily_row("2026-10-13", runs=9),
    )
    assert fleet.run().returncode == 0
    assert fleet.run().returncode == 0
    assert [(r["runs"], r["partial"]) for r in daily.read()] == [(9, False)]


def test_daily_metrics_history_outlives_the_source(fleet, daily):
    daily.write(daily_row("2026-10-11"))
    assert fleet.run().returncode == 0
    daily.write(daily_row("2026-10-12"))
    assert fleet.run().returncode == 0
    assert [r["date"] for r in daily.read()] == ["2026-10-11", "2026-10-12"]


def test_daily_metrics_skip_invalid_rows_and_count_them(fleet, daily):
    daily.write(
        daily_row("2026-10-10"),
        daily_row("2026-10-11", schema="fleet-metrics-daily.v2"),
        daily_row("2026-10-12", runs="ten"),
        {**daily_row("2026-10-13"), "date": "13/10/2026"},
        daily_row("2026-10-14", fix_rounds=-1),
        daily_row("2026-10-15", asks_new={"t0": 1}),
        daily_row("2026-10-16", home="someone-else"),
        "not json at all\n",
        daily_row("2026-10-17"),
    )
    result = fleet.run()
    assert result.returncode == 0, result.stderr
    assert [r["date"] for r in daily.read()] == ["2026-10-10", "2026-10-17"]
    assert "skipped 7 invalid" in result.stderr
    assert fleet.published()["valid"] is True


def test_daily_metrics_keep_only_published_fields(fleet, daily):
    daily.write(
        daily_row(
            "2026-10-11",
            surprise="x",
            ask_answer_hours_median=0.5,
            asks_new={"t0": 0, "t1": 1, "t2": 2, "untiered": 3, "note": "x"},
            by_tier={"sonnet": {"runs": 3, "first_pass": 1, "note": "x"}},
        )
    )
    assert fleet.run().returncode == 0
    (row,) = daily.read()
    assert "surprise" not in row
    assert row["asks_new"] == {"t0": 0, "t1": 1, "t2": 2, "untiered": 3}
    assert row["ask_answer_hours_median"] == 0.5
    assert row["by_tier"] == {"sonnet": {"runs": 3, "first_pass": 1}}


def test_missing_daily_source_leaves_output_and_summary_alone(fleet, daily):
    result = fleet.run()
    assert result.returncode == 0, result.stderr
    assert not daily.out.exists()
    assert fleet.published()["published_epoch"] == NOW
    daily.write(daily_row("2026-10-11"))
    assert fleet.run().returncode == 0
    before = daily.out.read_bytes()
    (fleet.tmp / "data" / "fleet-metrics" / "daily.jsonl").unlink()
    result = fleet.run()
    assert result.returncode == 0, result.stderr
    assert daily.out.read_bytes() == before
    assert fleet.published()["valid"] is True


def test_unreadable_daily_source_does_not_break_the_summary(fleet, daily):
    daily.write(daily_row("2026-10-11"))
    assert fleet.run().returncode == 0
    before = daily.out.read_bytes()
    daily.write("garbage\n", '{"schema": "fleet-metrics-daily.v1"}\n')
    result = fleet.run()
    assert result.returncode == 0, result.stderr
    assert daily.out.read_bytes() == before
    assert "skipped 2 invalid" in result.stderr


def test_daily_source_outside_the_home_data_is_not_read(fleet, daily, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("elsewhere") / "daily.jsonl"
    elsewhere.write_text(json.dumps(daily_row("2026-10-11", home=daily.home)) + "\n")
    src = fleet.tmp / "data" / "fleet-metrics"
    src.mkdir()
    (src / "daily.jsonl").symlink_to(elsewhere)
    assert fleet.run().returncode == 0
    assert not daily.out.exists()


def test_daily_source_with_a_credential_is_not_read(fleet, daily):
    daily.write(daily_row("2026-10-11", note="sk-ant-api03-abcdef"))
    result = fleet.run()
    assert result.returncode == 0, result.stderr
    assert not daily.out.exists()
    assert "credential" in result.stderr


def test_daily_write_is_atomic_and_leaves_no_temp_files(fleet, daily):
    daily.write(daily_row("2026-10-11"))
    assert fleet.run().returncode == 0
    inode = daily.out.stat().st_ino
    assert fleet.run().returncode == 0
    assert daily.out.stat().st_ino == inode  # unchanged content is not rewritten
    daily.write(daily_row("2026-10-11"), daily_row("2026-10-12"))
    assert fleet.run().returncode == 0
    assert daily.out.stat().st_ino != inode  # replaced by rename, never edited in place
    assert [p.name for p in daily.out.parent.iterdir()] == ["daily.jsonl"]


def test_a_failed_daily_write_is_logged_and_never_blocks_the_summary(fleet, daily):
    # metrics/ cannot be created: something else holds its name.
    (fleet.out / "metrics").write_text("in the way")
    daily.write(daily_row("2026-10-11"))
    result = fleet.run()
    assert result.returncode != 0
    assert "daily metrics were not published" in result.stderr
    assert fleet.published()["published_epoch"] == NOW
    assert fleet.metrics()["fleet_decisions_open"] == 0


def test_needs_a_fleet_home(fleet):
    result = subprocess.run(
        ["bash", str(SCRIPT), str(fleet.out), str(fleet.prom)],
        env={
            k: v for k, v in os.environ.items() if k not in ("FM_HOME", "SUMMARY_FILE")
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2


def make_home(root, name, source, ledger=(), hold=None):
    """A fleet home laid out as the publisher reads it: state/, data/, bin/."""
    home = root / name
    (home / "state").mkdir(parents=True)
    (home / "data").mkdir()
    (home / "state/home-summary.json").write_text(
        source if isinstance(source, str) else json.dumps(source)
    )
    (home / "state/fleet-ledger.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in ledger)
    )
    if hold is not None:
        (home / "bin").mkdir()
        stub(home / "bin/fm-captain-hold.sh", hold)
    return home


@pytest.fixture
def homes(tmp_path):
    out, prom = tmp_path / "out", tmp_path / "prom"
    out.mkdir()
    prom.mkdir()

    def run(*dirs, **env):
        clean = {
            k: v
            for k, v in os.environ.items()
            if k not in ("FM_HOME", "SUMMARY_FILE", "LEDGER_FILE", "DATA_DIR")
        }
        return subprocess.run(
            ["bash", str(SCRIPT), str(out), str(prom)],
            env={
                **clean,
                "FM_HOMES": " ".join(str(d) for d in dirs),
                "LAVISH_STATE": str(tmp_path / "lavish.json"),
                "FLEET_NOW": str(NOW),
                "FLEET_STATE_DIR": str(tmp_path / "state"),
                **NO_LIVE_SOURCES,
                **env,
            },
            capture_output=True,
            text=True,
            check=False,
        )

    def published():
        return json.loads((out / "home-summary.json").read_text())

    def metrics():
        parsed = {}
        for line in (prom / "fleet.prom").read_text().splitlines():
            if line and not line.startswith("#"):
                name, value = line.rsplit(" ", 1)
                parsed[name] = int(value)
        return parsed

    return type(
        "Homes",
        (),
        {
            "run": staticmethod(run),
            "published": staticmethod(published),
            "metrics": staticmethod(metrics),
            "out": out,
            "prom": prom,
            "tmp": tmp_path,
        },
    )


def two_homes(root):
    vps = make_home(
        root,
        "fm-vps",
        summary(
            active_children=[{"id": "v1", "state": "working"}],
            decisions_open=[decision("vps-call", "k1")],
            holds=[{"id": "vps-hold"}],
            landed=[{"id": "vps-done", "title": "done"}],
            counts={"active_children": 1, "holds": 4},
            state="ok",
        ),
        ledger=[event(NOW - 600, "vps-call", "needs-decision", "k1")],
    )
    main = make_home(
        root,
        "firstmate",
        summary(
            generated_epoch=NOW - 90,
            valid=False,
            reason="item x is stale",
            active_children=[
                {"id": "m1", "state": "working"},
                {"id": "m2", "state": "blocked"},
            ],
            decisions_open=[decision("main-call", "k2"), decision("main-two")],
            queued=[{"id": "main-next"}],
            counts={"active_children": 2, "holds": 0, "queued": 1},
        ),
        ledger=[
            event(NOW - 2000, "main-call", "needs-decision", "k2"),
            event(NOW - 60, text="usage limit reached"),
        ],
    )
    return vps, main


def test_every_home_is_published_with_each_item_tagged_by_its_home(homes):
    vps, main = two_homes(homes.tmp)
    result = homes.run(vps, main)
    assert result.returncode == 0, result.stderr
    got = homes.published()
    # Lists are concatenated in FM_HOMES order, every item naming its home.
    assert [(c["id"], c["home_id"]) for c in got["active_children"]] == [
        ("v1", "fm-vps"),
        ("m1", "firstmate"),
        ("m2", "firstmate"),
    ]
    assert [(d["id"], d["home_id"]) for d in got["decisions_open"]] == [
        ("vps-call", "fm-vps"),
        ("main-call", "firstmate"),
        ("main-two", "firstmate"),
    ]
    assert [(h["id"], h["home_id"]) for h in got["holds"]] == [("vps-hold", "fm-vps")]
    assert [(q["id"], q["home_id"]) for q in got["queued"]] == [
        ("main-next", "firstmate")
    ]
    assert got["landed"] == [
        {"id": "vps-done", "title": "done", "report_url": None, "home_id": "fm-vps"}
    ]
    # Whole-fleet fields: the oldest summary, valid only when every home is,
    # each home's reason named, counts summed; the rest is the first home's.
    assert got["generated_epoch"] == NOW - 90
    assert got["valid"] is False
    assert got["reason"] == "firstmate: item x is stale"
    assert got["counts"] == {
        "active_children": 3,
        "holds": 4,
        "queued": 1,
        "queued_open": 1,
    }
    assert got["state"] == "ok"
    assert got["published_epoch"] == NOW
    assert [
        (h["id"], h["path"], h["published"], h["generated_epoch"], h["valid"])
        for h in got["homes"]
    ] == [
        ("fm-vps", str(vps), True, NOW - 30, True),
        ("firstmate", str(main), True, NOW - 90, False),
    ]
    m = homes.metrics()
    assert m['fleet_workers{state="working"}'] == 2
    assert m['fleet_workers{state="blocked"}'] == 1
    assert m["fleet_decisions_open"] == 3
    assert m["fleet_oldest_decision_age_seconds"] == 2000
    assert m["fleet_usage_limit_events_1h"] == 1
    assert m["fleet_summary_valid"] == 0
    assert m["fleet_summary_generated_timestamp_seconds"] == NOW - 90
    assert m['fleet_home_summary_valid{home="fm-vps"}'] == 1
    assert m['fleet_home_summary_valid{home="firstmate"}'] == 0
    # An invalid home carries its reason kind next to the gauge; a valid one none.
    assert (
        m['fleet_home_summary_invalid_reason{home="firstmate",kind="unspecified"}'] == 1
    )
    assert not [
        k
        for k in m
        if k.startswith("fleet_home_summary_invalid_reason") and "fm-vps" in k
    ]
    assert m['fleet_home_summary_generated_timestamp_seconds{home="fm-vps"}'] == (
        NOW - 30
    )
    assert m['fleet_home_summary_generated_timestamp_seconds{home="firstmate"}'] == (
        NOW - 90
    )


def test_a_child_homes_decisions_folded_into_its_parent_count_once(homes):
    vps, main = two_homes(homes.tmp)
    (main / "data/secondmates.md").write_text(
        f"- kid - Second mate on this host. (home: {vps}; scope: all)\n"
        "- away - Overflow mate. (host: pc; root: /elsewhere/r; home: /elsewhere/h; scope: x)\n"
    )
    summ = json.loads((main / "state/home-summary.json").read_text())
    summ["decisions_open"] = [
        decision("kid", "k1"),
        decision("kid", "k9"),
        decision("away", "k3"),
        decision("main-call", "k2"),
    ]
    (main / "state/home-summary.json").write_text(json.dumps(summ))
    result = homes.run(vps, main)
    assert result.returncode == 0, result.stderr
    # The child's own item stays; the parent's copies of it go; an item for a
    # secondmate nobody publishes, and the parent's own, are kept.
    assert [(d["id"], d["home_id"]) for d in homes.published()["decisions_open"]] == [
        ("vps-call", "fm-vps"),
        ("away", "firstmate"),
        ("main-call", "firstmate"),
    ]
    assert homes.metrics()["fleet_decisions_open"] == 3
    # Order of FM_HOMES does not matter: the parent first still drops them.
    assert homes.run(main, vps).returncode == 0
    assert homes.metrics()["fleet_decisions_open"] == 3


def test_a_parents_counts_drop_the_folded_child_items_it_no_longer_lists(homes):
    # The live case: 26 counted, 13 listed. The parent folds the child's 13
    # waits into its own list and its own count; the publisher drops the
    # copies from the list, so the count has to drop them too.
    vps = make_home(
        homes.tmp,
        "fm-vps",
        summary(
            decisions_open=[decision(f"v{n}") for n in range(7)],
            counts={"decisions_open": 7},
        ),
    )
    main = make_home(
        homes.tmp,
        "firstmate",
        summary(
            decisions_open=[decision("kid", f"k{n}") for n in range(13)]
            + [decision(f"m{n}") for n in range(6)],
            counts={"decisions_open": 19},
        ),
    )
    (main / "data/secondmates.md").write_text(
        f"- kid - Second mate on this host. (home: {vps}; scope: all)\n"
    )
    result = homes.run(vps, main)
    assert result.returncode == 0, result.stderr
    got = homes.published()
    assert len(got["decisions_open"]) == 13
    assert got["counts"]["decisions_open"] == 13
    assert [(h["id"], h["counts"]["decisions_open"]) for h in got["homes"]] == [
        ("fm-vps", 7),
        ("firstmate", 6),
    ]
    assert homes.metrics()["fleet_decisions_open"] == 13
    # Parent first changes nothing.
    assert homes.run(main, vps).returncode == 0
    assert homes.published()["counts"]["decisions_open"] == 13


def test_counts_that_cannot_go_below_zero_or_name_unlisted_items_stay_put(homes):
    vps = make_home(homes.tmp, "fm-vps", summary(counts={"decisions_open": 0}))
    main = make_home(
        homes.tmp,
        "firstmate",
        # counts beyond the capped list (30 counted, 2 listed): only the listed
        # folded item is subtracted. A count already below the listed folded
        # items bottoms out at 0 rather than going negative.
        summary(
            decisions_open=[decision("kid"), decision("kid", "k2"), decision("own")],
            counts={"decisions_open": 1},
        ),
    )
    (main / "data/secondmates.md").write_text(
        f"- kid - Mate. (home: {vps}; scope: x)\n"
    )
    assert homes.run(vps, main).returncode == 0
    assert homes.published()["counts"]["decisions_open"] == 0
    summ = json.loads((main / "state/home-summary.json").read_text())
    summ["counts"] = {"decisions_open": 30}
    (main / "state/home-summary.json").write_text(json.dumps(summ))
    assert homes.run(vps, main).returncode == 0
    assert homes.published()["counts"]["decisions_open"] == 28


def held(id_, bucket=None, kind="captain"):
    return {"id": id_, "hold_kind": kind, "hold_bucket": bucket}


def test_queued_open_counts_only_items_nobody_holds(homes):
    # The live case: 33 queued, 13 of them really queued, the other 20 held.
    vps = make_home(
        homes.tmp,
        "fm-vps",
        summary(
            queued=[
                {"id": f"q{n}", "hold_kind": None, "hold_bucket": None}
                for n in range(6)
            ]
            + [held(f"live{n}", "live") for n in range(7)]
            + [held("blk1", "blocked"), held("blk2", "blocked")]
            + [held("dat1", "dated"), held("dat2", "dated")]
            + [held(f"ext{n}", None, "external") for n in range(3)],
            counts={"queued": 20},
        ),
    )
    main = make_home(
        homes.tmp,
        "firstmate",
        summary(
            # items of an older summary carry no hold fields: not held
            queued=[{"id": f"n{n}"} for n in range(7)]
            + [held(f"mlive{n}", "live") for n in range(5)]
            + [held("mdat", "dated")],
            counts={"queued": 13},
        ),
    )
    assert homes.run(vps, main).returncode == 0
    got = homes.published()
    assert got["counts"]["queued"] == 33
    assert got["counts"]["queued_open"] == 13
    assert [(h["id"], h["counts"]["queued_open"]) for h in got["homes"]] == [
        ("fm-vps", 6),
        ("firstmate", 7),
    ]
    assert len(got["queued"]) == 33  # the list itself is not filtered


def test_queued_open_plus_the_later_buckets_accounts_for_every_queued_item(fleet):
    queued = (
        [{"id": f"q{n}", "hold_kind": None, "hold_bucket": None} for n in range(2)]
        + [held("aged1", "aged"), held("dat1", "dated"), held("blk1", "blocked")]
        + [held(f"ext{n}", None, "external") for n in range(2)]
    )
    fleet.write(summary(queued=queued, counts={"queued": 7, "decisions_open": 0}))
    assert fleet.run().returncode == 0
    got = fleet.published()
    counts = got["counts"]
    assert counts["queued_open"] == 2

    def bucket(item):
        if item["hold_bucket"] in ("dated", "blocked"):
            return item["hold_bucket"]
        if item["hold_bucket"] == "aged" or item["hold_kind"]:
            return "parked"
        return "open"

    tally = {}
    for item in got["queued"]:
        tally[bucket(item)] = tally.get(bucket(item), 0) + 1
    assert tally == {"open": 2, "parked": 3, "dated": 1, "blocked": 1}
    assert sum(tally.values()) == counts["queued"]


def test_queued_open_counts_the_listed_items_when_the_list_is_capped(fleet):
    # 25 queued, 20 listed (the held live ones sort last and are cut): the
    # listed unheld items are the count, not counts.queued minus listed holds.
    listed = [{"id": f"q{n}"} for n in range(3)] + [
        held(f"h{n}", "live") for n in range(17)
    ]
    fleet.write(summary(queued=listed, counts={"queued": 25, "decisions_open": 0}))
    assert fleet.run().returncode == 0
    counts = fleet.published()["counts"]
    assert counts["queued"] == 25
    assert counts["queued_open"] == 3


def test_a_non_object_queued_entry_does_not_abort_the_publish(fleet):
    listed = [{"id": "q1"}, "stray", None, held("h1", "live")]
    fleet.write(summary(queued=listed, counts={"queued": 4, "decisions_open": 0}))
    assert fleet.run().returncode == 0
    counts = fleet.published()["counts"]
    assert counts["queued"] == 4
    assert counts["queued_open"] == 1


def test_a_summary_without_counts_or_queued_gets_no_new_counts(fleet):
    fleet.write(summary(queued=[{"id": "q"}]))
    assert fleet.run().returncode == 0
    assert "counts" not in fleet.published()
    fleet.write(summary(counts={"decisions_open": 2}))
    assert fleet.run().returncode == 0
    assert fleet.published()["counts"] == {"decisions_open": 2}


def test_a_parents_items_for_an_unpublished_child_are_kept(homes):
    vps, main = two_homes(homes.tmp)
    (main / "data/secondmates.md").write_text(
        f"- kid - Second mate. (home: {vps}; scope: all)\n"
    )
    summ = json.loads((main / "state/home-summary.json").read_text())
    summ["decisions_open"] = [decision("kid", "k1")]
    (main / "state/home-summary.json").write_text(json.dumps(summ))
    (vps / "state/home-summary.json").write_text("not json")
    assert homes.run(vps, main).returncode == 1
    assert [d["id"] for d in homes.published()["decisions_open"]] == ["kid"]
    assert homes.metrics()["fleet_decisions_open"] == 1


def test_fm_homes_defaults_to_fm_home(homes):
    vps, _ = two_homes(homes.tmp)
    assert homes.run(FM_HOMES="", FM_HOME=str(vps)).returncode == 0
    got = homes.published()
    assert [h["id"] for h in got["homes"]] == ["fm-vps"]
    assert got["valid"] is True
    assert "reason" not in got


# Binds session "s-<home>" to the decision "held", only when called as that
# home: the CLI takes its home from FM_HOME, so a call that inherits another
# home's FM_HOME misses.
HOLD_BINDS_OWN_SESSION = (
    '[[ "$FM_HOME" == "$(cd "$(dirname "$0")/.." && pwd)" ]] || exit 1\n'
    '[[ "$2" == "lavish-s-$(basename "$FM_HOME")" ]] && echo held || exit 1\n'
)


def test_boards_are_found_through_each_homes_own_binding_and_data_dir(homes):
    vps = make_home(
        homes.tmp,
        "fm-vps",
        summary(decisions_open=[decision("held")]),
        hold=HOLD_BINDS_OWN_SESSION,
    )
    main = make_home(
        homes.tmp,
        "firstmate",
        summary(decisions_open=[decision("held"), decision("dir-call")]),
        hold=HOLD_BINDS_OWN_SESSION,
    )
    (homes.tmp / "lavish.json").write_text(
        json.dumps(
            {
                "sessions": dict(
                    enumerate(
                        [
                            session(
                                f"{vps}/data/elsewhere/b.html", "http://board/s-fm-vps"
                            ),
                            session(
                                f"{main}/data/elsewhere/b.html",
                                "http://board/s-firstmate",
                            ),
                            session(
                                f"{vps}/data/dir-call/b.html", "http://board/wrong-home"
                            ),
                            session(
                                f"{main}/data/dir-call/b.html", "http://board/main-dir"
                            ),
                        ]
                    )
                )
            }
        )
    )
    # The old unit's FM_HOME names the first home; it must not leak into the second.
    result = homes.run(vps, main, FM_HOME=str(vps), TASKS_AXI="/nonexistent")
    assert result.returncode == 0, result.stderr
    boards = [
        (d["home_id"], d["id"], d["board_url"])
        for d in homes.published()["decisions_open"]
    ]
    assert boards == [
        ("fm-vps", "held", "http://board/s-fm-vps"),
        ("firstmate", "held", "http://board/s-firstmate"),
        ("firstmate", "dir-call", "http://board/main-dir"),
    ]


def test_a_report_id_both_homes_land_is_served_from_the_first_home(homes):
    vps, main = (
        make_home(
            homes.tmp,
            name,
            summary(
                landed=[{"id": "same", "report_path": "data/same/report.md"}],
            ),
        )
        for name in ("fm-vps", "firstmate")
    )
    for home in (vps, main):
        (home / "data/same").mkdir()
        (home / "data/same/report.md").write_text(f"# from {home.name}\n")
    result = homes.run(vps, main)
    assert result.returncode == 0, result.stderr
    assert "firstmate: report same clashes" in result.stderr
    urls = [(i["home_id"], i["report_url"]) for i in homes.published()["landed"]]
    assert urls == [("fm-vps", "reports/same/report.md"), ("firstmate", None)]
    assert (homes.out / "reports/same/report.md").read_text() == "# from fm-vps\n"


@pytest.mark.parametrize(
    ("source", "code"),
    [
        ("{not json", 1),
        (json.dumps(summary(reason="leaked " + "ghp_" + "A" * 24)), 3),
    ],
    ids=["malformed", "credential"],
)
def test_an_unreadable_home_is_left_out_and_fails_the_run(homes, source, code):
    vps, _ = two_homes(homes.tmp)
    broken = make_home(homes.tmp, "broken", source)
    result = homes.run(vps, broken)
    assert result.returncode == code
    got = homes.published()
    assert {c["home_id"] for c in got["active_children"]} == {"fm-vps"}
    assert got["valid"] is False
    assert got["homes"][1] == {
        "id": "broken",
        "path": str(broken),
        "published": False,
        "valid": False,
        "reason": got["homes"][1]["reason"],
    }
    assert "ghp_" not in (homes.out / "home-summary.json").read_text()
    m = homes.metrics()
    assert m['fleet_home_summary_valid{home="broken"}'] == 0
    assert m['fleet_home_summary_invalid_reason{home="broken",kind="unpublished"}'] == 1
    assert 'fleet_home_summary_generated_timestamp_seconds{home="broken"}' not in m
    assert m["fleet_summary_generated_timestamp_seconds"] == NOW - 30


def test_no_readable_home_keeps_previous_files(homes):
    vps, main = two_homes(homes.tmp)
    assert homes.run(vps, main).returncode == 0
    before = (homes.out / "home-summary.json").read_text()
    for home in (vps, main):
        (home / "state/home-summary.json").write_text("{not json")
    assert homes.run(vps, main).returncode == 1
    assert (homes.out / "home-summary.json").read_text() == before


@pytest.mark.parametrize(
    "dirs",
    [("/srv/a/fleet", "/srv/b/fleet"), ("relative/fleet",), ("/srv/a/-bad",)],
    ids=["duplicate-id", "relative", "bad-id"],
)
def test_home_list_needs_absolute_paths_with_unique_ids(homes, dirs):
    result = homes.run(*dirs)
    assert result.returncode == 2
    assert not (homes.out / "home-summary.json").exists()


def test_the_summary_carries_the_scheduled_list(fleet):
    """A declared row with no live gateway rows cached yet is unknown; once the
    slow section has cached them, a declared row they lack is missing."""
    manifest = fleet.tmp / "scheduled.json"
    manifest.write_text(
        json.dumps(
            {
                "timers": [],
                "cron": [
                    {
                        "name": "ledger-pulse",
                        "script": "scripts/ensure-finance-pulse.sh",
                    },
                    {
                        "name": "planning-reminder",
                        "script": "scripts/ensure-planning-reminder.sh",
                    },
                ],
            }
        )
    )
    cron = fleet.tmp / "cron.json"
    cron.write_text(
        json.dumps(
            {
                "jobs": [
                    {
                        "name": "ledger-pulse",
                        "agentId": "finance",
                        "enabled": True,
                        "schedule": {"kind": "cron", "expr": "20 9 * * *"},
                        "delivery": {"to": "4223"},
                        "state": {"lastRunStatus": "ok"},
                    }
                ]
            }
        )
    )
    fleet.write(summary())
    env = {"FLEET_SCHEDULED_MANIFEST": str(manifest), "FLEET_SCHEDULED_EVERY": "300"}
    result = fleet.run(**env)
    assert result.returncode == 0, result.stderr
    # The first run reads the gateway after the summary is out: nothing cached yet.
    assert {e["name"]: e["state"] for e in fleet.published()["scheduled"]} == {
        "ledger-pulse": "unknown",
        "planning-reminder": "unknown",
    }
    result = fleet.run(
        **{**env, "FLEET_CRON_CMD": f"cat {cron}", "FLEET_SCHEDULED_EVERY": "0"}
    )
    assert result.returncode == 0, result.stderr
    result = fleet.run(**env)
    assert result.returncode == 0, result.stderr
    scheduled = fleet.published()["scheduled"]
    assert [(e["name"], e["owner"], e["state"]) for e in scheduled] == [
        ("ledger-pulse", "finance", "live"),
        ("planning-reminder", None, "missing"),
    ]
    assert "4223" not in (fleet.out / "home-summary.json").read_text()


def test_a_failed_gateway_read_keeps_its_old_stamp_and_goes_unknown(fleet):
    """Three cadences after the last good cron read, the cached rows are not live."""
    manifest = fleet.tmp / "scheduled.json"
    manifest.write_text(
        json.dumps(
            {
                "timers": [],
                "cron": [
                    {
                        "name": "ledger-pulse",
                        "script": "scripts/ensure-finance-pulse.sh",
                    },
                    {
                        "name": "planning-reminder",
                        "script": "scripts/ensure-planning-reminder.sh",
                    },
                ],
            }
        )
    )
    cron = fleet.tmp / "cron.json"
    cron.write_text(
        json.dumps(
            {"jobs": [{"name": "ledger-pulse", "agentId": "finance", "enabled": True}]}
        )
    )
    fleet.write(summary())
    env = {"FLEET_SCHEDULED_MANIFEST": str(manifest), "FLEET_SCHEDULED_EVERY": "300"}
    assert fleet.run(**env, FLEET_CRON_CMD=f"cat {cron}").returncode == 0
    # The gateway is gone from here on: every due read fails.
    down = {**env, "FLEET_CRON_CMD": "false"}
    assert fleet.run(**down, FLEET_NOW=str(NOW + 600)).returncode == 0
    states = {e["name"]: e["state"] for e in fleet.published()["scheduled"]}
    assert states == {"ledger-pulse": "live", "planning-reminder": "missing"}
    assert fleet.run(**down, FLEET_NOW=str(NOW + 1000)).returncode == 0
    scheduled = fleet.published()["scheduled"]
    assert [(e["name"], e["state"], e["stale_seconds"]) for e in scheduled] == [
        ("ledger-pulse", "unknown", 1000),
        ("planning-reminder", "unknown", 1000),
    ]


def test_the_summary_scheduled_list_is_empty_without_a_manifest(fleet):
    fleet.write(summary())
    result = fleet.run()
    assert result.returncode == 0, result.stderr
    assert fleet.published()["scheduled"] == []


def test_installer_renders_units_and_enables_the_timer(tmp_path):
    root, calls = tmp_path / "root", tmp_path / "calls"
    fake = tmp_path / "systemctl"
    fake.write_text(f'#!/usr/bin/env bash\necho "$*" >> {calls}\n')
    fake.chmod(0o755)
    result = subprocess.run(
        ["bash", str(DIR / "install-fleet-publisher.sh")],
        env={
            **{k: v for k, v in os.environ.items() if k not in ITEM_SOURCES},
            "ADMIN_USER": "fleetadmin",
            "FM_HOMES": " /srv/fleet-home   /srv/main-home ",
            "TASKS_AXI": "/opt/tools/bin/tasks-axi",
            "INSTALL_ROOT": str(root),
            "SYSTEMCTL": str(fake),
            "TAILSCALE": "false",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr

    units = root / "etc/systemd/system"
    service = configparser.ConfigParser(interpolation=None)
    service.optionxform = str
    service.read_string((units / "lifekit-fleet-publisher.service").read_text())
    assert service["Service"]["User"] == "fleetadmin"
    assert (
        service["Service"]["Environment"]
        == '"FM_HOMES=/srv/fleet-home /srv/main-home" "TASKS_AXI=/opt/tools/bin/tasks-axi"'
        ' "FLEET_LEDGER_ROTATE=/usr/local/bin/lifekit-fleet-ledger-rotate.sh"'
        ' "FLEET_NEEDS_YOU_LEDGER=/run/lifekit-fleet-needs-you/open.json"'
        ' "FLEET_A2A_CMD=python3 /usr/local/bin/lifekit-fleet-a2a.py'
        ' --cache /var/lib/lifekit-fleet/a2a-threads.json"'
        ' "FLEET_KIT_HELD_CMD=/usr/local/libexec/kit-held/kit_held.py check'
        " --notes /srv/memory/agents/kit/memory --home /srv/fleet-home"
        " --home /srv/main-home"
        ' --seen /var/lib/lifekit-fleet/kit-held-seen.json"'
        ' "FLEET_MEASURES_CMD=python3 /usr/local/bin/lifekit-fleet-measures.py"'
    )
    assert service["Service"]["Type"] == "oneshot"
    assert "__" not in (units / "lifekit-fleet-publisher.service").read_text()

    timer = configparser.ConfigParser(interpolation=None)
    timer.read_string((units / "lifekit-fleet-publisher.timer").read_text())
    assert timer["Timer"]["OnUnitActiveSec"] == "1min"

    a2a_service = configparser.ConfigParser(interpolation=None)
    a2a_service.optionxform = str
    a2a_service.read_string((units / "lifekit-fleet-a2a.service").read_text())
    assert a2a_service["Service"]["User"] == "fleetadmin"
    assert a2a_service["Service"]["Type"] == "oneshot"
    assert a2a_service["Service"]["ExecStart"].endswith(
        "/usr/local/bin/lifekit-fleet-a2a.py --refresh"
        " --cache /var/lib/lifekit-fleet/a2a-threads.json"
    )
    assert "__" not in (units / "lifekit-fleet-a2a.service").read_text()
    a2a_timer = configparser.ConfigParser(interpolation=None)
    a2a_timer.read_string((units / "lifekit-fleet-a2a.timer").read_text())
    assert a2a_timer["Timer"]["OnUnitActiveSec"] == "20min"

    script = root / "usr/local/bin/lifekit-fleet-publisher.sh"
    assert os.access(script, os.X_OK)
    assert os.access(root / "usr/local/bin/lifekit-fleet-ledger-rotate.sh", os.X_OK)
    assert script.read_text() == SCRIPT.read_text()
    helper = root / "usr/local/bin/lifekit-fleet-status.py"
    assert os.access(helper, os.X_OK)
    assert helper.read_text() == (DIR / "fleet_status.py").read_text()
    stalled = root / "usr/local/bin/lifekit-fleet-stalled.json"
    assert stalled.read_text() == (DIR / "fleet-stalled.json").read_text()
    goals = root / "usr/local/bin/lifekit-fleet-goals.json"
    assert goals.read_text() == (DIR / "fleet-goals.json").read_text()
    taken = root / "usr/local/bin/lifekit-fleet-taken.py"
    assert os.access(taken, os.X_OK)
    assert taken.read_text() == (DIR / "taken_feed.py").read_text()
    finance = root / "usr/local/bin/lifekit-fleet-finance.py"
    assert os.access(finance, os.X_OK)
    assert finance.read_text() == (DIR / "finance_items.py").read_text()
    screens = root / "usr/local/bin/lifekit-fleet-screens.py"
    assert os.access(screens, os.X_OK)
    assert screens.read_text() == (DIR / "screen_changes.py").read_text()
    runway = root / "usr/local/bin/lifekit-fleet-runway.py"
    assert os.access(runway, os.X_OK)
    assert runway.read_text() == (DIR / "queue_runway.py").read_text()
    truth = root / "usr/local/bin/lifekit-fleet-queue-truth-alert.py"
    assert os.access(truth, os.X_OK)
    assert truth.read_text() == (DIR / "queue_truth_alert.py").read_text()
    scheduled = root / "usr/local/bin/lifekit-fleet-scheduled.py"
    assert os.access(scheduled, os.X_OK)
    assert scheduled.read_text() == (DIR / "scheduled.py").read_text()
    manifest = json.loads(
        (root / "usr/local/bin/lifekit-fleet-scheduled.json").read_text()
    )
    assert "lifekit-fleet-publisher.timer" in {t["unit"] for t in manifest["timers"]}
    assert "today-brief" in {c["name"] for c in manifest["cron"]}
    assert service["Service"]["ExecStart"].startswith(
        "/usr/local/bin/lifekit-fleet-publisher.sh "
    )
    assert (root / "var/lib/lifekit-fleet").is_dir()
    assert (root / "var/lib/node_exporter/textfile").is_dir()
    assert calls.read_text().splitlines() == [
        "daemon-reload",
        "enable --now lifekit-fleet-publisher.timer",
        "enable --now lifekit-fleet-a2a.timer",
    ]


def test_installer_finds_tasks_axi_through_an_interactive_admin_shell(tmp_path):
    # A plain login shell lacks the node version manager set up in .bashrc: the
    # fake su answers only the interactive form.
    fake_su = tmp_path / "su"
    fake_su.write_text(
        "#!/usr/bin/env bash\n"
        'case "$4" in *"bash -ic"*) echo "noise"; echo /home/admin/.nvm/bin/tasks-axi;; esac\n'
    )
    fake_su.chmod(0o755)
    result = run_installer(
        tmp_path, SU=str(fake_su), TASKS_AXI="", FM_HOME="/srv/fleet-home"
    )
    assert result.returncode == 0, result.stderr
    unit = (
        tmp_path / "root/etc/systemd/system/lifekit-fleet-publisher.service"
    ).read_text()
    assert "TASKS_AXI=/home/admin/.nvm/bin/tasks-axi" in unit


ITEM_SOURCES = (
    "FLEET_NEEDS_YOU_LEDGER",
    "FLEET_FINANCE_CMD",
    "FLEET_FINANCE_OWNER",
    "FLEET_A2A_CMD",
    "FLEET_SCOUT_STATE",
    "FLEET_DEVCLAW_CMD",
    "FLEET_MEASURES_CMD",
    "FLEET_SCOUT_JUDGE",
    "FLEET_KIT_HELD_CMD",
    "FLEET_UNROUTED_STATE",
    "FLEET_LAVISH_AXI",
    "FLEET_GRAFANA_URL",
)


def run_installer(tmp_path, **env):
    """The installer under INSTALL_ROOT. The needs-you ledger is off unless a test
    names it (None: unset, so the installer's default applies)."""
    fake = tmp_path / "systemctl"
    fake.write_text("#!/usr/bin/env bash\n")
    fake.chmod(0o755)
    merged = {
        **{
            k: v
            for k, v in os.environ.items()
            if k not in ("FM_HOME", "FM_HOMES", *ITEM_SOURCES)
        },
        "TASKS_AXI": "/opt/tools/bin/tasks-axi",
        "INSTALL_ROOT": str(tmp_path / "root"),
        "SYSTEMCTL": str(fake),
        "FLEET_NEEDS_YOU_LEDGER": "",
        "FLEET_KIT_HELD_CMD": "",
        "FLEET_A2A_CMD": "",
        "FLEET_MEASURES_CMD": "",
        "TAILSCALE": "false",
        **env,
    }
    return subprocess.run(
        ["bash", str(DIR / "install-fleet-publisher.sh")],
        env={k: v for k, v in merged.items() if v is not None},
        capture_output=True,
        text=True,
        check=False,
    )


def installed_env(tmp_path):
    unit = (
        tmp_path / "root/etc/systemd/system/lifekit-fleet-publisher.service"
    ).read_text()
    service = configparser.ConfigParser(interpolation=None)
    service.optionxform = str
    service.read_string(unit)
    return service["Service"]["Environment"]


def test_installer_derives_the_grafana_url_from_the_tailnet_name(tmp_path):
    fake = stub(
        tmp_path / "tailscale",
        """echo '{"Self": {"DNSName": "Box.Example.ts.net."}}'\n""",
    )
    result = run_installer(tmp_path, FM_HOME="/srv/fleet-home", TAILSCALE=str(fake))
    assert result.returncode == 0, result.stderr
    assert '"FLEET_GRAFANA_URL=https://box.example.ts.net:3000"' in installed_env(
        tmp_path
    )


@pytest.mark.parametrize(
    ("url", "want"),
    [
        (
            "https://grafana.example:8443",
            "FLEET_GRAFANA_URL=https://grafana.example:8443",
        ),
        ("", None),  # set but empty: no link, the tailnet is not asked
    ],
)
def test_an_explicit_grafana_url_wins_over_the_tailnet_name(tmp_path, url, want):
    fake = stub(
        tmp_path / "tailscale",
        """echo '{"Self": {"DNSName": "box.example.ts.net."}}'\n""",
    )
    result = run_installer(
        tmp_path, FM_HOME="/srv/fleet-home", TAILSCALE=str(fake), FLEET_GRAFANA_URL=url
    )
    assert result.returncode == 0, result.stderr
    env = installed_env(tmp_path)
    assert ("FLEET_GRAFANA_URL" in env) == (want is not None)
    assert want is None or f'"{want}"' in env


def test_installer_refuses_a_grafana_url_that_is_not_https(tmp_path):
    result = run_installer(
        tmp_path, FM_HOME="/srv/fleet-home", FLEET_GRAFANA_URL="http://box:3000"
    )
    assert result.returncode == 1
    assert "FLEET_GRAFANA_URL must be an https URL" in result.stderr


def test_installer_defaults_the_home_list_to_fm_home(tmp_path):
    result = run_installer(tmp_path, FM_HOME="/srv/fleet-home")
    assert result.returncode == 0, result.stderr
    unit = tmp_path / "root/etc/systemd/system/lifekit-fleet-publisher.service"
    assert '"FM_HOMES=/srv/fleet-home" ' in unit.read_text()


def installed_environment(tmp_path):
    unit = tmp_path / "root/etc/systemd/system/lifekit-fleet-publisher.service"
    service = configparser.ConfigParser(interpolation=None)
    service.optionxform = str
    service.read_string(unit.read_text())
    return service["Service"]["Environment"]


def test_installer_carries_the_plan_map_into_the_unit(tmp_path):
    result = run_installer(
        tmp_path, FM_HOMES="/srv/fleet-home", FLEET_PLAN_MAP="alias=project other=thing"
    )
    assert result.returncode == 0, result.stderr
    assert installed_environment(tmp_path) == (
        '"FM_HOMES=/srv/fleet-home" "TASKS_AXI=/opt/tools/bin/tasks-axi"'
        ' "FLEET_LEDGER_ROTATE=/usr/local/bin/lifekit-fleet-ledger-rotate.sh"'
        ' "FLEET_PLAN_MAP=alias=project other=thing"'
    )


@pytest.mark.parametrize("plan_map", [None, ""])
def test_installer_leaves_the_plan_map_out_of_the_unit_when_unset(tmp_path, plan_map):
    env = {} if plan_map is None else {"FLEET_PLAN_MAP": plan_map}
    result = run_installer(tmp_path, FM_HOMES="/srv/fleet-home", **env)
    assert result.returncode == 0, result.stderr
    assert installed_environment(tmp_path) == (
        '"FM_HOMES=/srv/fleet-home" "TASKS_AXI=/opt/tools/bin/tasks-axi"'
        ' "FLEET_LEDGER_ROTATE=/usr/local/bin/lifekit-fleet-ledger-rotate.sh"'
    )


@pytest.mark.parametrize("plan_map", ['a="b', "a=b|c", "a=b&c"])
def test_installer_refuses_a_plan_map_it_cannot_render(tmp_path, plan_map):
    result = run_installer(
        tmp_path, FM_HOMES="/srv/fleet-home", FLEET_PLAN_MAP=plan_map
    )
    assert result.returncode == 1
    assert not (tmp_path / "root/etc/systemd").exists()


def test_installer_carries_no_clip_stats_feed_into_the_unit(tmp_path):
    # Issue 692: the clip queue is read from ~/clip-data/queue; a leftover
    # FLEET_CLIP_STATS_FEED in the installer's environment is not rendered.
    result = run_installer(
        tmp_path,
        FM_HOMES="/srv/fleet-home",
        FLEET_CLIP_STATS_FEED="/home/x/clip-data/queue/stats.jsonl",
    )
    assert result.returncode == 0, result.stderr
    assert installed_environment(tmp_path) == (
        '"FM_HOMES=/srv/fleet-home" "TASKS_AXI=/opt/tools/bin/tasks-axi"'
        ' "FLEET_LEDGER_ROTATE=/usr/local/bin/lifekit-fleet-ledger-rotate.sh"'
    )


def installed_service(tmp_path):
    unit = tmp_path / "root/etc/systemd/system/lifekit-fleet-publisher.service"
    service = configparser.ConfigParser(interpolation=None, strict=False)
    service.optionxform = str
    service.read_string(unit.read_text())
    return service["Service"]


KIT_LEDGER = "/srv/openclaw/config/agents/kit/workspace/needs-you/open.json"


def test_installer_defaults_the_needs_you_ledger_to_kits_bound_read_only(tmp_path):
    result = run_installer(
        tmp_path, FM_HOMES="/srv/fleet-home", FLEET_NEEDS_YOU_LEDGER=None
    )
    assert result.returncode == 0, result.stderr
    service = installed_service(tmp_path)
    assert service["Environment"] == (
        '"FM_HOMES=/srv/fleet-home" "TASKS_AXI=/opt/tools/bin/tasks-axi"'
        ' "FLEET_LEDGER_ROTATE=/usr/local/bin/lifekit-fleet-ledger-rotate.sh"'
        ' "FLEET_NEEDS_YOU_LEDGER=/run/lifekit-fleet-needs-you/open.json"'
    )
    # Kit's workspace is the gateway account's alone: the unit reads the ledger's
    # directory through a read-only bind, and starts without it on a box that has none.
    assert service["BindReadOnlyPaths"] == (
        f"-{KIT_LEDGER.rsplit('/', 1)[0]}:/run/lifekit-fleet-needs-you"
    )


def test_installer_carries_every_item_source_into_the_unit(tmp_path):
    result = run_installer(
        tmp_path,
        FM_HOMES="/srv/fleet-home",
        FLEET_NEEDS_YOU_LEDGER="/srv/kit/needs-you/ledger.json",
        FLEET_FINANCE_CMD="python3 /usr/local/bin/lifekit-fleet-finance.py"
        " --base-url https://finance.example",
        FLEET_FINANCE_OWNER="0b8f6a52-3c1d-4e7a-9f20-5d6c7b8a9e01",
        FLEET_A2A_CMD="/usr/local/bin/a2a-threads --json",
        FLEET_SCOUT_STATE="/home/denys/.local/state/lifekit-scout",
        FLEET_DEVCLAW_CMD="python3 /usr/local/bin/lifekit-fleet-devclaw.py",
        FLEET_SCOUT_JUDGE="/srv/fleet-home",
        FLEET_KIT_HELD_CMD="python3 /srv/lifekit-stack/scripts/kit-held/kit_held.py check --notes /srv/memory/agents/kit/memory --home /srv/fleet-home --seen /var/lib/lifekit-fleet/kit-held-seen.json",
        FLEET_UNROUTED_STATE="/var/lib/lifekit-fleet/unrouted/unrouted.json",
        FLEET_LAVISH_AXI="/home/admin/.local/bin/lavish-axi",
    )
    assert result.returncode == 0, result.stderr
    service = installed_service(tmp_path)
    assert service["Environment"] == (
        '"FM_HOMES=/srv/fleet-home" "TASKS_AXI=/opt/tools/bin/tasks-axi"'
        ' "FLEET_LEDGER_ROTATE=/usr/local/bin/lifekit-fleet-ledger-rotate.sh"'
        ' "FLEET_NEEDS_YOU_LEDGER=/run/lifekit-fleet-needs-you/ledger.json"'
        ' "FLEET_FINANCE_CMD=python3 /usr/local/bin/lifekit-fleet-finance.py'
        ' --base-url https://finance.example"'
        ' "FLEET_A2A_CMD=/usr/local/bin/a2a-threads --json"'
        ' "FLEET_DEVCLAW_CMD=python3 /usr/local/bin/lifekit-fleet-devclaw.py"'
        ' "FLEET_KIT_HELD_CMD=python3 /srv/lifekit-stack/scripts/kit-held/kit_held.py'
        " check --notes /srv/memory/agents/kit/memory --home /srv/fleet-home"
        ' --seen /var/lib/lifekit-fleet/kit-held-seen.json"'
        ' "FLEET_FINANCE_OWNER=0b8f6a52-3c1d-4e7a-9f20-5d6c7b8a9e01"'
        ' "FLEET_SCOUT_STATE=/home/denys/.local/state/lifekit-scout"'
        ' "FLEET_SCOUT_JUDGE=/srv/fleet-home"'
        ' "FLEET_UNROUTED_STATE=/var/lib/lifekit-fleet/unrouted/unrouted.json"'
        ' "FLEET_LAVISH_AXI=/home/admin/.local/bin/lavish-axi"'
    )
    assert service["BindReadOnlyPaths"] == (
        "-/srv/kit/needs-you:/run/lifekit-fleet-needs-you"
    )
    # The finance command is installed beside the publisher.
    assert (tmp_path / "root/usr/local/bin/lifekit-fleet-finance.py").is_file()
    devclaw = tmp_path / "root/usr/local/bin/lifekit-fleet-devclaw.py"
    assert os.access(devclaw, os.X_OK)
    assert devclaw.read_text() == (DIR / "devclaw_items.py").read_text()
    # The call board helper is installed beside the publisher, found by name.
    boards = tmp_path / "root/usr/local/bin/lifekit-fleet-boards.py"
    assert os.access(boards, os.X_OK)
    assert boards.read_text() == (DIR / "call_boards.py").read_text()


def test_installer_defaults_the_measures_command_to_the_installed_helper(tmp_path):
    result = run_installer(
        tmp_path, FM_HOMES="/srv/fleet-home", FLEET_MEASURES_CMD=None
    )
    assert result.returncode == 0, result.stderr
    assert installed_env(tmp_path).endswith(
        ' "FLEET_MEASURES_CMD=python3 /usr/local/bin/lifekit-fleet-measures.py"'
    )
    helper = tmp_path / "root/usr/local/bin/lifekit-fleet-measures.py"
    assert os.access(helper, os.X_OK)
    assert helper.read_text() == (DIR / "decision_measures.py").read_text()


def test_installer_carries_no_measures_command_when_set_empty(tmp_path):
    result = run_installer(tmp_path, FM_HOMES="/srv/fleet-home", FLEET_MEASURES_CMD="")
    assert result.returncode == 0, result.stderr
    assert "FLEET_MEASURES_CMD" not in installed_env(tmp_path)


def test_installer_defaults_the_a2a_command_to_the_installed_threads_reader(tmp_path):
    result = run_installer(tmp_path, FM_HOMES="/srv/fleet-home", FLEET_A2A_CMD=None)
    assert result.returncode == 0, result.stderr
    assert (
        ' "FLEET_A2A_CMD=python3 /usr/local/bin/lifekit-fleet-a2a.py'
        ' --cache /var/lib/lifekit-fleet/a2a-threads.json"'
    ) in installed_service(tmp_path)["Environment"]
    reader = tmp_path / "root/usr/local/bin/lifekit-fleet-a2a.py"
    assert os.access(reader, os.X_OK)
    assert reader.read_text() == (DIR / "a2a_threads.py").read_text()


def test_installer_leaves_empty_item_sources_out_of_the_unit(tmp_path):
    env = {name: "" for name in ITEM_SOURCES}
    result = run_installer(tmp_path, FM_HOMES="/srv/fleet-home", **env)
    assert result.returncode == 0, result.stderr
    service = installed_service(tmp_path)
    assert service["Environment"] == (
        '"FM_HOMES=/srv/fleet-home" "TASKS_AXI=/opt/tools/bin/tasks-axi"'
        ' "FLEET_LEDGER_ROTATE=/usr/local/bin/lifekit-fleet-ledger-rotate.sh"'
    )
    assert "BindReadOnlyPaths" not in service


def test_installer_defaults_the_kit_held_command_from_the_homes(tmp_path):
    result = run_installer(
        tmp_path,
        FM_HOMES="/srv/fleet-home /srv/second-home",
        FLEET_KIT_HELD_CMD=None,
    )
    assert result.returncode == 0, result.stderr
    assert installed_service(tmp_path)["Environment"] == (
        '"FM_HOMES=/srv/fleet-home /srv/second-home"'
        ' "TASKS_AXI=/opt/tools/bin/tasks-axi"'
        ' "FLEET_LEDGER_ROTATE=/usr/local/bin/lifekit-fleet-ledger-rotate.sh"'
        ' "FLEET_KIT_HELD_CMD=/usr/local/libexec/kit-held/kit_held.py check'
        " --notes /srv/memory/agents/kit/memory --home /srv/fleet-home"
        " --home /srv/second-home"
        ' --seen /var/lib/lifekit-fleet/kit-held-seen.json"'
    )


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("FLEET_NEEDS_YOU_LEDGER", "relative/open.json"),
        ("FLEET_NEEDS_YOU_LEDGER", "/srv/a b/open.json"),
        ("FLEET_NEEDS_YOU_LEDGER", "/open.json"),
        ("FLEET_FINANCE_CMD", 'python3 "x"'),
        ("FLEET_FINANCE_CMD", "cat /x | sh"),
        ("FLEET_FINANCE_CMD", "echo %h"),
        ("FLEET_A2A_CMD", "echo $HOME"),
        ("FLEET_A2A_CMD", "a & b"),
        ("FLEET_DEVCLAW_CMD", "docker exec x sh -c 'devclaw tasks'"),
        ("FLEET_DEVCLAW_CMD", "devclaw tasks --json; rm x"),
        ("FLEET_KIT_HELD_CMD", "kit_held.py check --notes $HOME"),
        ("FLEET_MEASURES_CMD", "measures.py; rm x"),
        ("FLEET_FINANCE_OWNER", "owner"),
        ("FLEET_FINANCE_OWNER", "0b8f6a52-3c1d-4e7a-9f20-5d6c7b8a9e01 x"),
        ("FLEET_FINANCE_OWNER", "0b8f6a523c1d4e7a9f205d6c7b8a9e01"),
        ("FLEET_SCOUT_STATE", "relative/scout"),
        ("FLEET_SCOUT_STATE", "/srv/a b"),
        ("FLEET_SCOUT_JUDGE", "relative/fm"),
        ("FLEET_SCOUT_JUDGE", "/srv/a b"),
        ("FLEET_UNROUTED_STATE", "relative/unrouted.json"),
        ("FLEET_UNROUTED_STATE", "/srv/a b/unrouted.json"),
    ],
)
def test_installer_refuses_an_item_source_it_cannot_render(tmp_path, name, value):
    result = run_installer(tmp_path, FM_HOMES="/srv/fleet-home", **{name: value})
    assert result.returncode == 1
    assert name in result.stderr
    assert not (tmp_path / "root/etc/systemd").exists()


@pytest.mark.parametrize("home", ["relative/home", '/srv/a"b', "/srv/a|b"])
def test_installer_refuses_a_home_it_cannot_render(tmp_path, home):
    result = run_installer(tmp_path, FM_HOMES=f"/srv/ok {home}")
    assert result.returncode == 1
    assert not (tmp_path / "root/etc/systemd").exists()


def test_installer_skips_without_a_fleet_home():
    result = subprocess.run(
        ["bash", str(DIR / "install-fleet-publisher.sh")],
        env={k: v for k, v in os.environ.items() if k not in ("FM_HOME", "FM_HOMES")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert "skipping" in result.stderr


# --- started_at / landed_at / priority / ask sidecar -------------------------


def test_items_gain_start_land_times_and_backlog_priority(fleet):
    fleet.write(
        summary(
            active_children=[{"id": "a", "state": "working"}, {"id": "z"}],
            landed=[{"id": "m"}, {"id": "c"}, {"id": "n"}],
            queued=[{"id": "q1"}, {"id": "q2"}],
        ),
        ledger=[
            {"ts": 100, "event": "task.dispatched", "task": "a"},
            {"ts": 150, "event": "task.dispatched", "task": "a"},
            {"ts": 120, "event": "task.dispatched", "task": "m"},
            {"ts": 300, "event": "task.merged", "task": "m"},
            {"ts": 400, "event": "task.cleaned_up", "task": "m"},
            {"ts": 500, "event": "task.cleaned_up", "task": "c"},
        ],
    )
    (fleet.tmp / "data" / "backlog.md").write_text(
        "# Backlog\n\n## In flight\n"
        "- [ ] q1 - First thing (repo: x) (kind: ship) (priority: 2) (since 2026-10-01)\n"
        "  (priority: 9) is not on an item line\n"
        "- [ ] q2 - No priority here (repo: x)\n"
    )
    assert fleet.run().returncode == 0
    got = fleet.published()
    assert [c.get("started_at") for c in got["active_children"]] == [150, None]
    assert [x.get("landed_at") for x in got["landed"]] == [300, 500, None]
    assert [q.get("priority") for q in got["queued"]] == [2, None]


def valid_ask(**extra):
    return {
        "question": "Ship it?",
        "options": [
            {"id": "yes", "label": "Yes", "recommended": True},
            {"id": "no", "label": "No"},
        ],
        "free_text_allowed": True,
        **extra,
    }


def ask_dir(fleet, id_):
    d = fleet.tmp / "data" / id_
    d.mkdir(parents=True, exist_ok=True)
    return d


def test_ask_sidecar_fills_a_decision_without_an_ask(fleet):
    own = {"question": "From snapshot", "options": [], "free_text_allowed": True}
    fleet.write(
        summary(
            decisions_open=[decision("d1"), decision("d2", ask=own), decision("d3")]
        )
    )
    (ask_dir(fleet, "d1") / "ask.json").write_text(json.dumps(valid_ask()))
    (ask_dir(fleet, "d2") / "ask.json").write_text(json.dumps(valid_ask()))
    assert fleet.run().returncode == 0, fleet.run().stderr
    d1, d2, d3 = fleet.published()["decisions_open"]
    assert d1["ask"] == {**valid_ask(), "link": None} | {
        "options": [
            {"id": "yes", "label": "Yes", "recommended": True},
            {"id": "no", "label": "No", "recommended": False},
        ]
    }
    assert d2["ask"] == own  # the snapshot's own ask wins
    assert "ask" not in d3


@pytest.mark.parametrize(
    "bad",
    [
        "not json",
        json.dumps(valid_ask(options=[{"id": "a", "label": "A"}] * 7)),
        json.dumps(
            valid_ask(
                options=[
                    {"id": "a", "label": "A"},
                    {"id": "b", "label": "B", "recommended": True},
                ]
            )
        ),
        json.dumps(valid_ask(question="")),
        json.dumps(valid_ask(link="http://insecure.example")),
        json.dumps(valid_ask(note="sk-ant-" + "x" * 20)),
        json.dumps(valid_ask(free_text_allowed="yes")),
    ],
)
def test_invalid_ask_sidecar_is_skipped_not_fatal(fleet, bad):
    fleet.write(summary(decisions_open=[decision("d1")]))
    (ask_dir(fleet, "d1") / "ask.json").write_text(bad)
    result = fleet.run()
    assert result.returncode == 0, result.stderr
    assert "ask" not in fleet.published()["decisions_open"][0]
    assert "ask.json" in result.stderr


ASK_DETAIL = "1. Rename the unit (recommended: yes)\n2. Drop the cron (recommended: no)"


@pytest.mark.parametrize(
    "extra, detail",
    [
        ({"detail": ASK_DETAIL}, ASK_DETAIL),
        ({"detail": "x" * 8000}, "x" * 8000),
        ({}, None),
        ({"detail": "x" * 8001}, None),
        ({"detail": ["not", "a", "string"]}, None),
        ({"detail": 42}, None),
    ],
    ids=["with-detail", "at-limit", "without", "over-limit", "list", "number"],
)
def test_ask_sidecar_detail_is_published_only_when_valid(fleet, extra, detail):
    fleet.write(summary(decisions_open=[decision("d1")]))
    (ask_dir(fleet, "d1") / "ask.json").write_text(json.dumps(valid_ask(**extra)))
    result = fleet.run()
    assert result.returncode == 0, result.stderr
    ask = fleet.published()["decisions_open"][0]["ask"]
    # The rest of the ask is read either way; detail is there only when valid.
    assert ask["question"] == "Ship it?"
    assert [o["id"] for o in ask["options"]] == ["yes", "no"]
    if detail is None:
        assert "detail" not in ask
    else:
        assert ask["detail"] == detail
    assert "ask.json" not in result.stderr


def test_ask_sidecar_detail_with_a_credential_is_not_read(fleet):
    fleet.write(summary(decisions_open=[decision("d1")]))
    (ask_dir(fleet, "d1") / "ask.json").write_text(
        json.dumps(valid_ask(detail="token ghp_" + "a" * 30))
    )
    result = fleet.run()
    assert result.returncode == 0, result.stderr
    assert "ask" not in fleet.published()["decisions_open"][0]
    assert "looks like it holds a credential" in result.stderr


def test_ask_sidecar_outside_the_data_dir_is_not_read(fleet, tmp_path_factory):
    outside = tmp_path_factory.mktemp("elsewhere") / "ask.json"
    outside.write_text(json.dumps(valid_ask()))
    fleet.write(summary(decisions_open=[decision("d1")]))
    (ask_dir(fleet, "d1") / "ask.json").symlink_to(outside)
    assert fleet.run().returncode == 0
    assert "ask" not in fleet.published()["decisions_open"][0]


# --- PC home -------------------------------------------------------------


def pc_cache(fleet, **overrides):
    cache = fleet.tmp / "state" / "secondmate-summary-cache"
    cache.mkdir(parents=True, exist_ok=True)
    body = summary(
        **{
            "generated_epoch": NOW - 60,
            "state": "no_active_work",
            "active_children": [],
            "counts": {"active_children": 0, "landed": 10},
            "landed": [{"id": f"l{i}"} for i in range(10)],
            **overrides,
        }
    )
    (cache / "61ab.json").write_text(json.dumps(body))
    return cache


def pc_entry(fleet):
    return [h for h in fleet.published()["homes"] if h["id"] == "pc"]


def test_pc_home_shows_state_and_last_seen_only(fleet):
    fleet.write(summary())
    pc_cache(fleet)
    result = fleet.run(FM_HOMES=str(fleet.tmp))
    assert result.returncode == 0, result.stderr
    got = fleet.published()
    assert pc_entry(fleet) == [
        {
            "id": "pc",
            "path": None,
            "published": True,
            "remote": True,
            "valid": True,
            "reason": None,
            "last_seen_epoch": NOW - 60,
            "state": "idle",
        }
    ]
    # No count, no list items, and the fleet's own fields are untouched.
    assert "counts" not in pc_entry(fleet)[0]
    assert all(
        x["home_id"] != "pc" for x in got["active_children"] + got.get("landed", [])
    )
    assert got["valid"] is True and got["generated_epoch"] == NOW - 30
    assert 'home="pc"' not in (fleet.prom / "fleet.prom").read_text()


def test_pc_home_is_working_when_it_has_active_children(fleet):
    fleet.write(summary())
    cache = pc_cache(fleet)
    f = cache / "61ab.json"
    body = json.loads(f.read_text())
    body["counts"]["active_children"] = 2
    f.write_text(json.dumps(body))
    assert fleet.run(FM_HOMES=str(fleet.tmp)).returncode == 0
    assert pc_entry(fleet)[0]["state"] == "working"


def test_stale_pc_summary_is_off_never_an_error(fleet):
    fleet.write(summary())
    pc_cache(fleet, generated_epoch=NOW - 99_999)
    result = fleet.run(FM_HOMES=str(fleet.tmp))
    assert result.returncode == 0, result.stderr
    got = fleet.published()
    assert pc_entry(fleet)[0]["state"] == "off"
    assert pc_entry(fleet)[0]["last_seen_epoch"] == NOW - 99_999
    assert got["valid"] is True and got.get("reason") is None


@pytest.mark.parametrize(
    "content",
    ["not json", json.dumps({"schema": "other"}), "sk-ant-" + "x" * 30],
)
def test_unreadable_pc_summary_is_off_without_a_last_seen(fleet, content):
    fleet.write(summary())
    cache = fleet.tmp / "state" / "secondmate-summary-cache"
    cache.mkdir(parents=True)
    (cache / "x.json").write_text(content)
    result = fleet.run(FM_HOMES=str(fleet.tmp))
    assert result.returncode == 0, result.stderr
    assert pc_entry(fleet)[0]["state"] == "off"
    assert pc_entry(fleet)[0]["last_seen_epoch"] is None
    assert "sk-ant" not in (fleet.out / "home-summary.json").read_text()


def test_no_pc_cache_means_no_pc_entry(fleet):
    fleet.write(summary())
    assert fleet.run(FM_HOMES=str(fleet.tmp)).returncode == 0
    assert pc_entry(fleet) == []


def pc_cache_in(home, name="61ab.json"):
    cache = home / "state" / "secondmate-summary-cache"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / name).write_text(
        json.dumps(summary(generated_epoch=NOW - 60, counts={"active_children": 0}))
    )
    return cache / name


def homes_pc_entry(homes):
    return [h for h in homes.published()["homes"] if h["id"] == "pc"]


def test_pc_cache_in_a_later_home_is_published(homes):
    first = make_home(homes.tmp, "fm-vps", summary(home_id="vps"))
    main = make_home(homes.tmp, "firstmate", summary(home_id="main"))
    pc_cache_in(main)
    result = homes.run(first, main)
    assert result.returncode == 0, result.stderr
    pc = homes_pc_entry(homes)
    assert len(pc) == 1 and pc[0]["state"] == "idle"
    assert pc[0]["last_seen_epoch"] == NOW - 60


def test_first_home_with_exactly_one_cached_summary_wins(homes):
    first = make_home(homes.tmp, "fm-vps", summary(home_id="vps"))
    main = make_home(homes.tmp, "firstmate", summary(home_id="main"))
    pc_cache_in(first, "a.json")
    pc_cache_in(first, "b.json")
    pc_cache_in(main).write_text(
        json.dumps(summary(generated_epoch=NOW - 90, counts={"active_children": 1}))
    )
    assert homes.run(first, main).returncode == 0
    pc = homes_pc_entry(homes)
    assert pc[0]["last_seen_epoch"] == NOW - 90 and pc[0]["state"] == "working"


def test_pc_summary_file_overrides_every_home_cache(homes, tmp_path_factory):
    first = make_home(homes.tmp, "fm-vps", summary(home_id="vps"))
    main = make_home(homes.tmp, "firstmate", summary(home_id="main"))
    pc_cache_in(main)
    named = tmp_path_factory.mktemp("pc") / "pc.json"
    named.write_text(json.dumps(summary(generated_epoch=NOW - 120)))
    assert homes.run(first, main, PC_SUMMARY_FILE=str(named)).returncode == 0
    assert homes_pc_entry(homes)[0]["last_seen_epoch"] == NOW - 120


def test_no_pc_cache_in_any_home_means_no_pc_entry(homes):
    first = make_home(homes.tmp, "fm-vps", summary(home_id="vps"))
    main = make_home(homes.tmp, "firstmate", summary(home_id="main"))
    assert homes.run(first, main).returncode == 0
    assert homes_pc_entry(homes) == []


# --- PC summary read from the PC itself (issue 792) ---------------------------


def pc_registered(home, fm_on_body):
    """Register the PC as a second mate of <home> and stub its fm-on.sh, which
    logs its arguments and FM_HOME to <home>/fm-on.log."""
    (home / "data/secondmates.md").write_text(
        "- pc - Overflow second mate (host: pc-box; home: /pc/fm-pc)\n"
    )
    (home / "bin").mkdir(exist_ok=True)
    stub(
        home / "bin/fm-on.sh",
        f'echo "$FM_HOME $*" >> "{home}/fm-on.log"\n' + fm_on_body,
    )


def pc_reads(body):
    return f"cat <<'JSON'\n{json.dumps(body)}\nJSON\n"


def test_a_fresh_pc_read_beats_a_stale_snapshot_cache(homes):
    first = make_home(homes.tmp, "fm-vps", summary(home_id="vps"))
    main = make_home(homes.tmp, "firstmate", summary(home_id="main"))
    # The snapshot cache is a month old: alone, it reads as off.
    pc_cache_in(main).write_text(json.dumps(summary(generated_epoch=NOW - 2_900_000)))
    pc_registered(
        main,
        pc_reads(
            summary(
                generated_epoch=NOW - 40,
                counts={"active_children": 0},
                queued=[],
            )
        ),
    )
    result = homes.run(first, main)
    assert result.returncode == 0, result.stderr
    # The read ran once, through the registering home, for the summary file.
    assert (main / "fm-on.log").read_text() == (
        f"{main} pc fm-remote-file.sh get state/home-summary.json 1048576\n"
    )
    copy = homes.tmp / "state/pc-summary.json"
    assert json.loads(copy.read_text())["generated_epoch"] == NOW - 40
    assert copy.stat().st_mode & 0o777 == 0o600
    # The next run publishes from the fresh copy: on.
    result = homes.run(first, main, FLEET_NOW=str(NOW + 60))
    assert result.returncode == 0, result.stderr
    (pc,) = homes_pc_entry(homes)
    assert (pc["state"], pc["last_seen_epoch"]) == ("idle", NOW - 40)
    # Inside the cadence the PC is not read again.
    assert len((main / "fm-on.log").read_text().splitlines()) == 1


def test_a_pc_that_stops_answering_goes_off_from_its_last_copy(homes):
    first = make_home(homes.tmp, "fm-vps", summary(home_id="vps"))
    main = make_home(homes.tmp, "firstmate", summary(home_id="main"))
    pc_registered(main, pc_reads(summary(generated_epoch=NOW - 40)))
    assert homes.run(first, main).returncode == 0
    # The PC switches off: ssh fails, the copy stays and ages past the limit.
    pc_registered(main, "echo 'ssh: connect timed out' >&2; exit 255\n")
    later = NOW + 1300
    result = homes.run(first, main, FLEET_NOW=str(later))
    assert result.returncode == 0, result.stderr
    assert "the PC summary read failed (exit 255)" in result.stderr
    (pc,) = homes_pc_entry(homes)
    assert (pc["state"], pc["last_seen_epoch"]) == ("off", NOW - 40)


@pytest.mark.parametrize(
    "body",
    [
        "echo 'not json'\n",
        pc_reads({"schema": "other"}),
        "echo '" + json.dumps(summary(note="sk-ant-" + "x" * 30)) + "'\n",
        "sleep 5\n",
    ],
)
def test_a_bad_or_hung_pc_read_keeps_the_previous_copy(homes, body):
    first = make_home(homes.tmp, "fm-vps", summary(home_id="vps"))
    main = make_home(homes.tmp, "firstmate", summary(home_id="main"))
    pc_registered(main, pc_reads(summary(generated_epoch=NOW - 40)))
    assert homes.run(first, main).returncode == 0
    pc_registered(main, body)
    result = homes.run(first, main, FLEET_NOW=str(NOW + 300), PC_FETCH_TIMEOUT="1")
    assert result.returncode == 0, result.stderr
    copy = homes.tmp / "state/pc-summary.json"
    assert json.loads(copy.read_text())["generated_epoch"] == NOW - 40
    assert not list((homes.tmp / "state").glob(".pc-summary.*"))


def test_with_no_source_at_all_there_is_no_pc_entry(homes):
    first = make_home(homes.tmp, "fm-vps", summary(home_id="vps"))
    main = make_home(homes.tmp, "firstmate", summary(home_id="main"))
    pc_registered(main, "exit 255\n")
    assert homes.run(first, main).returncode == 0
    assert not (homes.tmp / "state/pc-summary.json").exists()
    assert homes.run(first, main, FLEET_NOW=str(NOW + 60)).returncode == 0
    assert homes_pc_entry(homes) == []


def test_a_newer_snapshot_cache_beats_an_older_pc_copy(homes):
    first = make_home(homes.tmp, "fm-vps", summary(home_id="vps"))
    main = make_home(homes.tmp, "firstmate", summary(home_id="main"))
    (homes.tmp / "state").mkdir()
    (homes.tmp / "state/pc-summary.json").write_text(
        json.dumps(summary(generated_epoch=NOW - 900))
    )
    pc_cache_in(main)  # generated NOW - 60
    assert homes.run(first, main).returncode == 0
    assert homes_pc_entry(homes)[0]["last_seen_epoch"] == NOW - 60


def test_an_unregistered_pc_is_never_read(homes):
    first = make_home(homes.tmp, "fm-vps", summary(home_id="vps"))
    main = make_home(homes.tmp, "firstmate", summary(home_id="main"))
    pc_registered(main, pc_reads(summary()))
    (main / "data/secondmates.md").write_text("- vps - the VPS mate\n")
    assert homes.run(first, main).returncode == 0
    assert not (main / "fm-on.log").exists()


# --- quota history and snapshot ------------------------------------------


def quota_row(ts, key="e00c3368", used=10, **extra):
    return {
        "v": 1,
        "ts": ts,
        "at": "2026-10-16T18:07:02Z",
        "source_tool": "quota-axi --provider claude --full --json",
        "provider": "claude",
        "plan": "max",
        "account_key": key,
        "source": "oauth",
        "status": "fresh",
        "stale": False,
        "refreshed_at": "2026-10-16T18:07:04.106Z",
        "error": None,
        "five_hour": {"percent_used": used, "resets_at": "2026-10-16T23:10:00+00:00"},
        "seven_day": {"percent_used": 75, "resets_at": "2026-10-19T06:00:00+00:00"},
        "fable_week": {"percent_used": 3, "resets_at": "2026-10-19T06:00:00+00:00"},
        "ok": True,
        **extra,
    }


def write_quota(fleet, *rows):
    src = fleet.tmp / "data" / "fleet-metrics"
    src.mkdir(parents=True, exist_ok=True)
    (src / "quota.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def read_quota(fleet):
    f = fleet.out / "metrics" / "quota.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()]


def test_quota_history_is_sanitised_to_percentages_resets_and_slot(fleet):
    fleet.write(summary())
    write_quota(
        fleet,
        quota_row(2, key="bbbb2222", error="Claude quota endpoint rate limited"),
        quota_row(1),
        quota_row(3, key=""),
        {"ts": "bad"},
    )
    result = fleet.run()
    assert result.returncode == 0, result.stderr
    rows = read_quota(fleet)
    # Numbered by first appearance in time order, whatever the file order.
    assert [(r["ts"], r["slot"]) for r in rows] == [(1, 1), (2, 2), (3, None)]
    assert set(rows[0]) == {"ts", "slot", "five_hour", "seven_day", "fable_week"}
    text = (fleet.out / "metrics" / "quota.jsonl").read_text()
    for leak in ("e00c3368", "bbbb2222", "account_key", "rate limited", "quota-axi"):
        assert leak not in text
    # The slot ledger is private, host-side, and holds hashes, never keys.
    ledger = fleet.tmp / "state" / "quota-slots"
    assert ledger.stat().st_mode & 0o777 == 0o600
    assert "e00c3368" not in ledger.read_text()
    assert not list(fleet.out.rglob("quota-slots"))
    assert (fleet.out / "metrics" / "quota.jsonl").stat().st_mode & 0o777 == 0o644


def test_quota_slot_map_pins_slot_numbers(fleet):
    fleet.write(summary())
    write_quota(fleet, quota_row(1, key="aaaa1111"), quota_row(2, key="bbbb2222"))
    assert fleet.run(QUOTA_SLOT_MAP="bbbb2222=1 aaaa1111=4").returncode == 0
    assert [(r["ts"], r["slot"]) for r in read_quota(fleet)] == [(1, 4), (2, 1)]


def test_quota_slots_stay_with_their_account_when_the_source_changes(fleet):
    fleet.write(summary())
    write_quota(fleet, quota_row(1, key="aaaa1111"), quota_row(2, key="bbbb2222"))
    assert fleet.run().returncode == 0
    # The first account's rows leave the source and a new account shows up first.
    write_quota(
        fleet,
        quota_row(3, key="cccc3333"),
        quota_row(4, key="bbbb2222"),
        quota_row(5, key="aaaa1111"),
    )
    assert fleet.run().returncode == 0
    assert [(r["ts"], r["slot"]) for r in read_quota(fleet)] == [
        (1, 1),
        (2, 2),
        (3, 3),
        (4, 2),
        (5, 1),
    ]


def test_quota_slot_map_wins_over_the_ledger_and_is_not_recycled(fleet):
    fleet.write(summary())
    write_quota(fleet, quota_row(1, key="aaaa1111"))
    assert fleet.run().returncode == 0
    write_quota(fleet, quota_row(2, key="aaaa1111"), quota_row(3, key="bbbb2222"))
    assert fleet.run(QUOTA_SLOT_MAP="aaaa1111=7").returncode == 0
    assert [(r["ts"], r["slot"]) for r in read_quota(fleet)] == [(1, 1), (2, 7), (3, 8)]


def test_unreadable_quota_sample_is_a_null_percentage(fleet):
    fleet.write(summary())
    write_quota(fleet, quota_row(1, five_hour=None, seven_day=None, fable_week=None))
    assert fleet.run().returncode == 0
    (row,) = read_quota(fleet)
    for w in ("five_hour", "seven_day", "fable_week"):
        assert row[w] == {"percent_used": None, "resets_at": None}


def test_quota_history_survives_the_source_and_never_duplicates(fleet):
    fleet.write(summary())
    write_quota(fleet, quota_row(1), quota_row(2))
    assert fleet.run().returncode == 0
    write_quota(fleet, quota_row(2, used=50), quota_row(3))
    assert fleet.run().returncode == 0
    rows = read_quota(fleet)
    assert [r["ts"] for r in rows] == [1, 2, 3]
    assert rows[1]["five_hour"]["percent_used"] == 50


def test_quota_rows_with_out_of_range_percentages_are_dropped(fleet):
    fleet.write(summary())
    write_quota(fleet, quota_row(1, used=250), quota_row(2))
    assert fleet.run().returncode == 0
    assert [r["ts"] for r in read_quota(fleet)] == [2]


def test_missing_quota_source_publishes_no_quota_files(fleet):
    fleet.write(summary())
    result = fleet.run()
    assert result.returncode == 0, result.stderr
    assert not (fleet.out / "metrics" / "quota.jsonl").exists()
    assert not (fleet.out / "metrics" / "quota-snapshot.json").exists()


GAUGE = """claude_quota_percent_remaining{window="five_hour"} 91
claude_quota_burn_multiple{window="five_hour"} 0.268
claude_quota_reserve_percent_points{window="five_hour"} 24.5802
claude_quota_resets_at_seconds{window="five_hour"} 1792192200
claude_quota_percent_remaining{window="seven_day"} 24
claude_quota_burn_multiple{window="seven_day"} 1.1624
claude_quota_reserve_percent_points{window="seven_day"} -10.6157
claude_quota_resets_at_seconds{window="seven_day"} 1792389600
claude_quota_percent_remaining{window="model:fable"} 97
claude_quota_runway_seconds 124877
claude_quota_projected_exhausted_at_seconds 1792305121
claude_quota_runway_status{status="projected_exhaustion"} 1
claude_quota_limiting_window{window="seven_day"} 1
"""


def test_quota_snapshot_comes_from_the_gauge_textfile(fleet):
    fleet.write(summary())
    (fleet.prom / "claude_quota.prom").write_text(GAUGE)
    result = fleet.run()
    assert result.returncode == 0, result.stderr
    snap = json.loads((fleet.out / "metrics" / "quota-snapshot.json").read_text())
    assert snap["schema"] == "fleet-quota-snapshot.v1"
    assert snap["windows"]["five_hour"] == {
        "percent_remaining": 91,
        "burn_multiple": 0.268,
        "reserve_percent_points": 24.5802,
        "resets_at": 1792192200,
    }
    assert snap["windows"]["seven_day"]["reserve_percent_points"] == -10.6157
    assert snap["windows"]["model:fable"]["percent_remaining"] == 97
    assert snap["runway_seconds"] == 124877
    assert snap["projected_exhausted_at"] == 1792305121
    assert snap["runway_status"] == "projected_exhaustion"
    assert snap["limiting_window"] == "seven_day"
    assert isinstance(snap["generated_epoch"], int)


# --- status page sections -----------------------------------------------------

_SPEC = importlib.util.spec_from_file_location("fleet_status", DIR / "fleet_status.py")
fleet_status = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(fleet_status)


def test_the_gateway_is_found_by_compose_only_labels(monkeypatch):
    """The image carries the project and service labels itself, so a canary or
    rehearsal `docker run` of it matches those; only the container compose
    started from the deploy checkout carries oneoff=False and its working dir."""
    seen = []

    def fake_run(cmd, **_):
        seen.append(cmd)
        return "abc123\n"

    monkeypatch.setattr(fleet_status, "run", fake_run)
    assert fleet_status.gateway() == "abc123"
    filters = [seen[0][i + 1] for i, a in enumerate(seen[0]) if a == "--filter"]
    assert filters == [
        "label=com.docker.compose.project=openclaw",
        "label=com.docker.compose.service=openclaw-gateway",
        "label=com.docker.compose.oneoff=False",
        "label=com.docker.compose.project.working_dir=/srv/lifekit-stack/compose/openclaw",
    ]


def test_more_than_one_gateway_is_refused_not_guessed(monkeypatch):
    monkeypatch.setattr(fleet_status, "run", lambda cmd, **_: "new1\nold2\n")
    with pytest.raises(OSError, match="more than one"):
        fleet_status.gateway()
    errors = []
    monkeypatch.delenv("FLEET_JOBS_CMD", raising=False)
    monkeypatch.delenv("FLEET_INTAKE_CMD", raising=False)
    doc, source = fleet_status.read_jobs(errors)
    assert doc is None
    assert source == {"read": False, "reason": "job queue unreadable"}


LIST_COLUMNS = (
    "id,state,kind,repo,title,held,hold_kind,hold_until,hold_reason,priority,"
    "closed,links,blocked,created"
)


def task(id_, state="queued", repo="alpha", title=None, **extra):
    base = {
        "id": id_,
        "state": state,
        "kind": "ship",
        "repo": repo,
        "title": title or f"Task {id_}",
        "held": "no",
        "hold_kind": None,
        "hold_until": None,
        "hold_reason": None,
        "priority": None,
        "closed": None,
        "links": None,
        "blocked": "no",
        "created": "2027-01-14",
    }
    return {**base, **extra}


def toon_cell(value):
    if value is None:
        return '"-"'
    text = str(value)
    return json.dumps(text) if any(c in text for c in ',"\n ') else text


def toon_list(tasks):
    cols = LIST_COLUMNS.split(",")
    rows = "".join(
        "  " + ",".join(toon_cell(t.get(c)) for c in cols) + "\n" for t in tasks
    )
    return f"count: {len(tasks)}\ntasks[{len(tasks)}]{{{LIST_COLUMNS}}}:\n{rows}"


def status_home(root, name, tasks, shows=None, ledger=()):
    """A fleet home with a backlog wrapper. `list` prints
    the tasks; `show <id> --full` prints shows[id]; every call is logged."""
    home = make_home(root, name, summary(), ledger=ledger)
    (home / "bin").mkdir(exist_ok=True)
    (home / "list.txt").write_text(toon_list(tasks))
    for id_, fields in (shows or {}).items():
        body = "".join(f"  {k}: {json.dumps(v)}\n" for k, v in fields.items())
        (home / f"show-{id_}.txt").write_text(f"task:\n  id: {id_}\n{body}")
    stub(
        home / "bin/fm-tasks-axi.sh",
        'echo "$*" >> "$FM_HOME/calls.log"\n'
        'case "$1" in list) cat "$FM_HOME/list.txt";; '
        'show) cat "$FM_HOME/show-$2.txt";; *) exit 2;; esac\n',
    )
    return home


def clone(home, repo, origin):
    path = home / "projects" / repo
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(
        ["git", "-C", str(path), "remote", "add", "origin", origin], check=True
    )


def vault(root, *plans):
    path = root / "vault"
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "remote",
            "add",
            "origin",
            "https://github.com/o/vault.git",
        ],
        check=True,
    )
    for project in plans:
        (path / "projects" / project).mkdir(parents=True)
        (path / "projects" / project / "plan.md").write_text("# plan\n")
    return path


def fake_gh(root, counts):
    """gh that answers `pr list -R <slug>` with counts[slug] PRs, logging each call."""
    (root / "gh-counts.json").write_text(json.dumps(counts))
    return stub(
        root / "gh",
        f'echo "$*" >> {root}/gh.log\n'
        f'python3 -c \'import json,sys; n=json.load(open("{root}/gh-counts.json"))'
        '[sys.argv[1]]; print(json.dumps([{"number": i} for i in range(n)]))\' "$4"\n',
    )


def status(homes):
    return homes.published()["status_page"]


def test_records_come_whole_from_each_home_backlog_with_their_own_repo(homes):
    long = "A title long enough that the list cuts it " + "x" * 80
    vps = status_home(
        homes.tmp,
        "fm-vps",
        [
            task("q1", priority=2),
            task(
                "cut",
                title=long[:60]
                + "\n... (truncated, 130 chars total - use show cut --full)",
            ),
            task(
                "h1",
                held="yes",
                hold_kind="captain",
                hold_until="2026-11-02",
                hold_reason="Pick a or b",
            ),
            task("p1", held="yes", hold_kind="parked", hold_reason="after the bump"),
            task("f1", state="in_flight", repo="beta"),
            task(
                "d1",
                state="done",
                closed="2027-01-14",
                links="pr:https://github.com/o/alpha/pull/7",
            ),
            task("old", state="done", closed="2027-01-07"),
            task("orphan", repo=None),
        ],
        shows={"cut": {"title": long}},
    )
    main = status_home(homes.tmp, "firstmate", [task("m1", repo="beta")])
    result = homes.run(vps, main)
    assert result.returncode == 0, result.stderr
    page = status(homes)
    assert page["schema"] == "fleet-status-page.v1"
    assert page["errors"] == []
    got = {(r["home_id"], r["id"]): r for r in page["records"]}
    assert set(got) == {
        ("fm-vps", i) for i in ("q1", "cut", "h1", "p1", "f1", "d1", "orphan")
    } | {("firstmate", "m1")}
    assert got["fm-vps", "cut"]["title"] == long
    assert got["fm-vps", "q1"]["priority"] == 2
    assert got["fm-vps", "h1"]["state"] == "held"
    assert got["fm-vps", "h1"]["hold"] == {
        "kind": "captain",
        "owner": "captain",
        "until": "2026-11-02",
        "reason": "Pick a or b",
    }
    assert got["fm-vps", "p1"]["hold"]["owner"] == "firstmate"
    assert got["fm-vps", "f1"]["state"] == "in_flight"
    assert got["fm-vps", "d1"]["pr_url"] == "https://github.com/o/alpha/pull/7"
    assert got["fm-vps", "orphan"]["repo"] is None
    assert ("fm-vps", "old") not in got
    # The backlog is read through the home's own wrapper, from the home.
    assert "list --limit 1000 --fields" in (vps / "calls.log").read_text()


def test_a_full_backlog_list_is_reported_as_possibly_incomplete(homes):
    vps = status_home(
        homes.tmp, "fm-vps", [task(f"t{i}") for i in range(fleet_status.LIST_LIMIT)]
    )
    assert homes.run(vps).returncode == 0
    page = status(homes)
    assert len(page["records"]) == fleet_status.LIST_LIMIT
    assert any("row limit" in e for e in page["errors"])


def test_a_stalled_gh_cannot_starve_the_other_sources(homes, monkeypatch):
    monkeypatch.setattr(fleet_status, "PR_BUDGET", 5)
    gh = stub(homes.tmp / "gh", "sleep 0.1\necho '[]'\n")
    errors: list[str] = []
    cache: dict = {}
    monkeypatch.setenv("FLEET_GH", gh)
    fleet_status.open_prs({"o/a", "o/b", "o/c"}, cache, NOW, errors)
    assert errors == []
    assert set(cache) == {"o/a", "o/b", "o/c"}
    monkeypatch.setattr(fleet_status, "PR_BUDGET", 2)
    stall = stub(homes.tmp / "gh2", "sleep 30\n")
    monkeypatch.setenv("FLEET_GH", stall)
    errors, cache = [], {"o/c": {"count": 4, "as_of": NOW - 3600}}
    started = time.monotonic()
    fleet_status.open_prs({"o/a", "o/b", "o/c"}, cache, NOW, errors)
    assert time.monotonic() - started < 3
    # The kept count is never blanked; the failed slug gets only the marker
    # that keeps a never-readable repo from being retried each minute.
    assert cache == {
        "o/c": {"count": 4, "as_of": NOW - 3600},
        "o/a": {"failed_at": NOW},
    }
    assert errors == [
        "open PRs of o/a unreadable (TimeoutExpired)",
        "open PRs not refreshed: the time budget ran out",
    ]


def test_a_cut_row_is_shown_once_and_then_served_from_the_cache(homes):
    vps = status_home(
        homes.tmp,
        "fm-vps",
        [
            task(
                "cut",
                title="Short\n... (truncated, 90 chars total - use show cut --full)",
            )
        ],
        shows={"cut": {"title": "Short and then the rest"}},
    )
    for _ in range(2):
        assert homes.run(vps).returncode == 0
    assert (vps / "calls.log").read_text().count("show cut --full") == 1
    assert status(homes)["records"][0]["title"] == "Short and then the rest"


def test_cut_rows_past_the_show_budget_keep_the_list_cells(homes):
    cut = "Short\n... (truncated, 90 chars total - use show cut --full)"
    vps = status_home(
        homes.tmp,
        "fm-vps",
        [task("cut", title=cut)],
        shows={"cut": {"title": "Short and then the rest"}},
    )
    cache: dict = {}
    errors: list[str] = []
    got, unresolved = fleet_status.read_records(
        "fm-vps", str(vps), "", cache, NOW, errors, time.monotonic() - 1
    )
    assert (got[0]["title"], unresolved, cache) == (cut, 1, {})
    assert not (vps / "calls.log").read_text().count("show")
    got, unresolved = fleet_status.read_records(
        "fm-vps", str(vps), "", cache, NOW, errors, time.monotonic() + 30
    )
    assert (got[0]["title"], unresolved) == ("Short and then the rest", 0)
    assert errors == []
    stub(
        vps / "bin/fm-tasks-axi.sh",
        'case "$1" in list) cat "$FM_HOME/list.txt";; show) sleep 30;; esac\n',
    )
    cache = {}
    started = time.monotonic()
    got, unresolved = fleet_status.read_records(
        "fm-vps", str(vps), "", cache, NOW, errors, time.monotonic() + 2
    )
    assert time.monotonic() - started < 3
    assert (got[0]["title"], unresolved, cache) == (cut, 1, {})


def test_a_failing_show_keeps_the_home_and_the_list_cells(homes):
    gone = "Gone\n... (truncated, 90 chars total - use show gone --full)"
    bare = "Bare\n... (truncated, 90 chars total - use show bare --full)"
    vps = status_home(
        homes.tmp,
        "fm-vps",
        [task("q1"), task("gone", title=gone), task("bare", title=bare)],
        shows={"bare": {"kind": "ship"}},
    )
    assert homes.run(vps).returncode == 0
    page = status(homes)
    titles = {r["id"]: r["title"] for r in page["records"]}
    assert titles == {"q1": "Task q1", "gone": gone, "bare": bare}
    assert [e for e in page["errors"] if "not shown in full" in e] == [
        "1 cut record(s) not shown in full: show failed or ran out of time"
    ]
    assert homes.run(vps).returncode == 0
    assert (vps / "calls.log").read_text().count("show gone --full") == 2


def test_projects_roll_up_by_repo_with_no_project_last(homes):
    vps = status_home(
        homes.tmp,
        "fm-vps",
        [
            task("a1"),
            task("a2", held="yes", hold_kind="external"),
            task("a3", state="in_flight"),
            task("a4", state="done", closed="2027-01-09"),
            task(
                "a5",
                state="done",
                closed="2027-01-14",
                links="pr:https://github.com/o/alpha/pull/9",
            ),
            task("b1", repo="o/beta"),
            task("n1", repo=None),
        ],
    )
    clone(vps, "alpha", "git@github.com:o/alpha.git")
    plans = vault(homes.tmp, "alpha")
    gh = fake_gh(homes.tmp, {"o/alpha": 3, "o/beta": 0})
    result = homes.run(vps, FLEET_GH=gh, FLEET_VAULT=str(plans))
    assert result.returncode == 0, result.stderr
    rows = {p["name"]: p for p in status(homes)["projects"]}
    assert [p["name"] for p in status(homes)["projects"]] == [
        "alpha",
        "o/beta",
        "no project",
    ]
    assert rows["alpha"] | {"last_landed": None} == {
        "repo": "alpha",
        "name": "alpha",
        "github": "o/alpha",
        "in_flight": 1,
        "queued": 1,
        "held": 1,
        "held_external": 1,
        "last_landed": None,
        "open_prs": 3,
        "open_prs_as_of": NOW,
        "plan_url": "https://github.com/o/vault/blob/HEAD/projects/alpha/plan.md",
    }
    assert rows["alpha"]["last_landed"] == {
        "id": "a5",
        "home_id": "fm-vps",
        "title": "Task a5",
        "closed": "2027-01-14",
        "pr_url": "https://github.com/o/alpha/pull/9",
    }
    assert (rows["o/beta"]["open_prs"], rows["o/beta"]["plan_url"]) == (0, None)
    assert rows["no project"] | {"queued": 0} == {
        "repo": None,
        "name": "no project",
        "github": None,
        "in_flight": 0,
        "queued": 0,
        "held": 0,
        "held_external": 0,
        "last_landed": None,
        "open_prs": None,
        "open_prs_as_of": None,
        "plan_url": None,
    }
    assert rows["no project"]["queued"] == 1


def test_open_prs_are_cached_and_a_failed_refresh_keeps_the_last_count(homes):
    vps = status_home(homes.tmp, "fm-vps", [task("b1", repo="o/beta")])
    gh = fake_gh(homes.tmp, {"o/beta": 2})
    assert homes.run(vps, FLEET_GH=gh).returncode == 0
    assert homes.run(vps, FLEET_GH=gh, FLEET_NOW=str(NOW + 60)).returncode == 0
    assert (homes.tmp / "gh.log").read_text().count("pr list") == 1
    # Past the TTL gh is asked again; when it fails the last count stays.
    broken = stub(homes.tmp / "gh-broken", "exit 1\n")
    result = homes.run(vps, FLEET_GH=broken, FLEET_NOW=str(NOW + 700))
    assert result.returncode == 0, result.stderr
    (row,) = status(homes)["projects"]
    assert (row["open_prs"], row["open_prs_as_of"]) == (2, NOW)
    assert status(homes)["errors"] == [
        "open PRs of o/beta unreadable (CalledProcessError)"
    ]


def test_plan_map_names_the_vault_project_when_it_differs(homes):
    vps = status_home(homes.tmp, "fm-vps", [task("a1", repo="alpha-repo")])
    plans = vault(homes.tmp, "alpha")
    result = homes.run(vps, FLEET_VAULT=str(plans), FLEET_PLAN_MAP="alpha-repo=alpha")
    assert result.returncode == 0, result.stderr
    (row,) = status(homes)["projects"]
    assert row["plan_url"].endswith("/projects/alpha/plan.md")


def test_spellings_of_one_repo_are_one_row_with_summed_counts(homes):
    vps = status_home(
        homes.tmp,
        "fm-vps",
        [
            task("s1", repo="sentry"),
            task("s2", repo="o/sentry", state="in_flight"),
            task("s3", repo="sentry", held="yes", hold_kind="external"),
            task("s4", repo="p/sentry"),
        ],
    )
    clone(vps, "sentry", "git@github.com:o/sentry.git")
    gh = fake_gh(homes.tmp, {"o/sentry": 4, "p/sentry": 1})
    assert homes.run(vps, FLEET_GH=gh).returncode == 0
    rows = {p["name"]: p for p in status(homes)["projects"]}
    assert sorted(rows) == ["o/sentry", "p/sentry"]
    row = rows["o/sentry"]
    assert (row["repo"], row["github"], row["open_prs"]) == ("o/sentry", "o/sentry", 4)
    assert (row["in_flight"], row["queued"], row["held"]) == (1, 1, 1)
    assert row["held_external"] == 1
    assert rows["p/sentry"]["queued"] == 1


def test_an_externally_blocked_item_is_a_counted_state_not_a_message(homes):
    """A backlog record firstmate holds as an external wait; the page counts it
    apart from the captain's and firstmate's own holds (docs/runbook.md,
    "Development-class problems: file and carry on")."""
    vps = status_home(
        homes.tmp,
        "fm-vps",
        [
            task("e1", repo="sentry", held="yes", hold_kind="external"),
            task("e2", repo="sentry", held="yes", hold_kind="external"),
            task("c1", repo="sentry", held="yes", hold_kind="captain"),
            task("p1", repo="sentry", held="yes", hold_kind="parked"),
            task("q1", repo="sentry"),
        ],
    )
    assert homes.run(vps).returncode == 0
    page = status(homes)
    by_id = {r["id"]: r for r in page["records"]}
    assert by_id["e1"]["state"] == "held"
    assert by_id["e1"]["hold"]["owner"] == "external"
    assert by_id["c1"]["hold"]["owner"] == "captain"
    assert by_id["p1"]["hold"]["owner"] == "firstmate"
    (row,) = [p for p in page["projects"] if p["name"] == "sentry"]
    assert (row["held"], row["held_external"], row["queued"]) == (4, 2, 1)
    assert (page["queue"]["held"], page["queue"]["held_external"]) == (4, 2)


def test_a_short_name_without_a_clone_joins_the_only_owner_spelling(homes):
    vps = status_home(
        homes.tmp, "fm-vps", [task("s1", repo="sentry"), task("s2", repo="o/sentry")]
    )
    assert homes.run(vps).returncode == 0
    (row,) = status(homes)["projects"]
    assert (row["name"], row["github"], row["queued"]) == ("o/sentry", "o/sentry", 2)


def test_plan_map_aliases_fold_vault_spellings_into_one_row(homes):
    vps = status_home(
        homes.tmp,
        "fm-vps",
        [
            task("v1", repo="vault"),
            task("v2", repo="memory", state="in_flight"),
            task("v3", repo="o/memory"),
            task("x1", repo="o/other"),
        ],
    )
    plans = vault(homes.tmp, "memory")
    gh = fake_gh(homes.tmp, {"o/memory": 2, "o/other": 0})
    result = homes.run(
        vps, FLEET_GH=gh, FLEET_VAULT=str(plans), FLEET_PLAN_MAP="vault=memory"
    )
    assert result.returncode == 0, result.stderr
    rows = {p["name"]: p for p in status(homes)["projects"]}
    assert sorted(rows) == ["o/memory", "o/other"]
    row = rows["o/memory"]
    assert (row["in_flight"], row["queued"], row["open_prs"]) == (1, 2, 2)
    assert row["plan_url"].endswith("/projects/memory/plan.md")


def test_the_vault_spellings_are_one_row_linking_the_memory_plan(homes):
    records = [task(f"v{i}", repo=r) for i, r in enumerate(("vault", "memory"))]
    vps = status_home(homes.tmp, "fm-vps", records)
    plans = vault(homes.tmp, "memory")
    assert homes.run(vps, FLEET_VAULT=str(plans)).returncode == 0
    (row,) = status(homes)["projects"]
    assert (row["name"], row["queued"]) == ("memory", 2)
    assert row["plan_url"] == (
        "https://github.com/o/vault/blob/HEAD/projects/memory/plan.md"
    )


def test_status_page_has_no_capacity_or_self_check_and_links_the_box_dashboard(
    homes,
):
    # Grafana's box dashboard draws the host and quota series (issue 940): the
    # page carries a plain link to it, not its own copy of them.
    vps = status_home(homes.tmp, "fm-vps", [task("q1")])
    result = homes.run(vps, FLEET_GRAFANA_URL="https://box.example.ts.net:3000/")
    assert result.returncode == 0, result.stderr
    page = status(homes)
    assert "capacity" not in page
    assert "self_check" not in page
    assert page["box_dashboard"] == {
        "title": "Box at a glance",
        "link": "https://box.example.ts.net:3000/d/lifekit-box",
    }
    # The uid the link names is the provisioned box dashboard's own.
    box = (
        REPO / "compose/observability/grafana/provisioning/dashboards/lifekit/box.json"
    )
    assert json.loads(box.read_text())["uid"] == "lifekit-box"


@pytest.mark.parametrize("url", ["", "http://box:3000", "https://box :3000"])
def test_no_https_grafana_url_publishes_no_box_dashboard_link(homes, url):
    vps = status_home(homes.tmp, "fm-vps", [task("q1")])
    assert homes.run(vps, FLEET_GRAFANA_URL=url).returncode == 0
    assert status(homes)["box_dashboard"] is None


def test_the_pc_entry_carries_state_and_last_seen_only(homes):
    vps = status_home(homes.tmp, "fm-vps", [task("q1")])
    pc_cache_in(vps).write_text(
        json.dumps(
            summary(
                generated_epoch=NOW - 60,
                counts={"active_children": 1},
                lane_capacity={"schema": "fm-lane-capacity.v1"},
                queued=[{"id": "q"}, {"id": "h", "hold_kind": "captain"}],
            )
        )
    )
    assert homes.run(vps).returncode == 0
    (entry,) = homes_pc_entry(homes)
    assert set(entry) == {
        "id",
        "path",
        "published",
        "remote",
        "valid",
        "reason",
        "last_seen_epoch",
        "state",
    }


def test_queue_has_its_count_top_ten_and_seven_day_throughput(homes):
    tasks = [task(f"q{i:02}", priority=(None if i % 3 else 1)) for i in range(14)]
    tasks.append(task("held", held="yes", hold_kind="captain"))
    daily = [
        daily_row(date, merged_prs=n, runs=n + 1)
        for date, n in [
            ("2027-01-07", 99),  # eight days back: outside the window
            ("2027-01-08", 2),
            ("2027-01-14", 3),
            ("2027-01-15", 50),  # today: not a whole day yet
        ]
    ]
    vps = status_home(homes.tmp, "fm-vps", tasks)
    (vps / "data/fleet-metrics").mkdir()
    (vps / "data/fleet-metrics/daily.jsonl").write_text(
        "".join(json.dumps(r | {"home": "fm-vps"}) + "\n" for r in daily)
    )
    result = homes.run(vps)
    assert result.returncode == 0, result.stderr
    q = status(homes)["queue"]
    assert (q["count"], q["held"], q["held_external"]) == (14, 1, 0)
    # Priority first, the backlog's order within it, unprioritised last.
    assert [t["id"] for t in q["top"]] == [
        "q00",
        "q03",
        "q06",
        "q09",
        "q12",
        "q01",
        "q02",
        "q04",
        "q05",
        "q07",
    ]
    assert q["throughput"] == {
        "days": 7,
        "from": "2027-01-08",
        "to": "2027-01-14",
        "days_with_data": 2,
        "merged_prs": 5,
        "runs": 7,
    }


def test_intake_is_the_job_queue_depth(homes):
    vps = status_home(homes.tmp, "fm-vps", [])
    depth = stub(
        homes.tmp / "depth",
        'echo \'{"schema":"jobq-depth.v1","waiting":3,"running":1,"done_24h":4,"failed_24h":0}\'\n',
    )
    assert homes.run(vps, FLEET_INTAKE_CMD=depth).returncode == 0
    assert status(homes)["intake"] == {
        "waiting": 3,
        "running": 1,
        "done_24h": 4,
        "failed_24h": 0,
    }
    junk = stub(homes.tmp / "junk", "echo '{\"waiting\": -1}'\n")
    assert homes.run(vps, FLEET_INTAKE_CMD=junk).returncode == 0
    assert status(homes)["intake"] is None
    assert status(homes)["errors"] == ["intake depth unreadable (ValueError)"]


def test_intake_spool_is_the_door_s_held_hand_offs(homes):
    vps = status_home(homes.tmp, "fm-vps", [])
    count = stub(
        homes.tmp / "spool",
        'echo \'{"schema":"intake-spool-count.v1","pending":2,"oldest_epoch":1799999000}\'\n',
    )
    assert homes.run(vps, FLEET_INTAKE_SPOOL_CMD=count).returncode == 0
    got = status(homes)
    assert got["intake_spool"] == {"pending": 2, "oldest_epoch": 1799999000}
    assert got["errors"] == []
    empty = stub(
        homes.tmp / "empty",
        'echo \'{"schema":"intake-spool-count.v1","pending":0,"oldest_epoch":null}\'\n',
    )
    assert homes.run(vps, FLEET_INTAKE_SPOOL_CMD=empty).returncode == 0
    assert status(homes)["intake_spool"] == {"pending": 0, "oldest_epoch": None}
    junk = stub(homes.tmp / "junk", "echo '{\"pending\": 1}'\n")
    assert homes.run(vps, FLEET_INTAKE_SPOOL_CMD=junk).returncode == 0
    assert status(homes)["intake_spool"] is None
    assert status(homes)["errors"] == ["intake spool unreadable (ValueError)"]
    assert homes.run(vps).returncode == 0
    assert status(homes)["intake_spool"] is None


def test_how_it_works_links_each_owner_page_the_vault_has(homes):
    # Issue 836: the Monday loop entry is gone, even when the vault has its page.
    vps = status_home(homes.tmp, "fm-vps", [])
    plans = vault(homes.tmp)
    (plans / "system" / "workflows").mkdir(parents=True)
    for wid in ("intake", "monday-loop"):
        (plans / "system" / "workflows" / f"{wid}.md").write_text("# owner\n")
    assert homes.run(vps, FLEET_VAULT=str(plans)).returncode == 0
    page = status(homes)
    blob = "https://github.com/o/vault/blob/HEAD/system/workflows"
    assert [(w["id"], w["url"]) for w in page["how_it_works"]] == [
        ("intake", f"{blob}/intake.md"),
        ("queue-to-merge", None),
    ]
    assert page["follow_ups"] == ["owner page for a task from queue to merge"]


def test_a_record_that_looks_like_a_credential_is_withheld(homes):
    vps = status_home(
        homes.tmp,
        "fm-vps",
        [task("ok"), task("leak", hold_reason="token ghp_" + "a" * 30, held="yes")],
    )
    result = homes.run(vps)
    assert result.returncode == 0, result.stderr
    page = status(homes)
    assert [r["id"] for r in page["records"]] == ["ok"]
    assert page["errors"] == [
        "1 record(s) withheld: they look like they hold a credential"
    ]


def test_an_unreadable_backlog_is_an_error_line_not_a_failure(homes):
    vps = status_home(homes.tmp, "fm-vps", [task("a1")])
    stub(vps / "bin/fm-tasks-axi.sh", "echo boom >&2; exit 1\n")
    result = homes.run(vps)
    assert result.returncode == 0, result.stderr
    page = status(homes)
    assert page["records"] == []
    assert page["errors"][0].startswith(
        "fm-vps: backlog unreadable (CalledProcessError"
    )


def test_a_failing_helper_publishes_the_summary_with_a_null_status_page(homes):
    vps = status_home(homes.tmp, "fm-vps", [])
    broken = homes.tmp / "broken.py"
    broken.write_text("raise SystemExit(1)\n")
    result = homes.run(vps, FLEET_STATUS=str(broken))
    assert result.returncode == 0, result.stderr
    assert "fleet_status.py failed" in result.stderr
    assert homes.published()["status_page"] is None
    assert homes.published()["homes"][0]["published"] is True


def test_an_installed_publisher_finds_the_helper_beside_itself(homes, tmp_path):
    bindir = tmp_path / "usr-local-bin"
    bindir.mkdir()
    shutil.copy(SCRIPT, bindir / "lifekit-fleet-publisher.sh")
    shutil.copy(DIR / "fleet_status.py", bindir / "lifekit-fleet-status.py")
    shutil.copy(DIR / "fleet-stalled.json", bindir / "lifekit-fleet-stalled.json")
    vps = status_home(homes.tmp, "fm-vps", [task("a1")])
    result = subprocess.run(
        [
            "bash",
            str(bindir / "lifekit-fleet-publisher.sh"),
            str(homes.out),
            str(homes.prom),
        ],
        env={
            **os.environ,
            "FM_HOMES": str(vps),
            "FLEET_NOW": str(NOW),
            "FLEET_STATE_DIR": str(tmp_path / "state"),
            "LAVISH_STATE": str(tmp_path / "lavish.json"),
            **NO_LIVE_SOURCES,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert [r["id"] for r in status(homes)["records"]] == ["a1"]


# ── The "Taken for you" feed ────────────────────────────────────────────────


def p16_row(
    ts, subject="lifekit-dashboard#212", ruling="P8", outcome="merged", **extra
):
    return {
        "ts": ts,
        "actor": "firstmate",
        "home": "fm-vps",
        "class": "github.merge-green",
        "cell": "firstmate",
        "ruling": ruling,
        "subject": subject,
        "outcome": outcome,
        **extra,
    }


def self_call(ts, question="Merge the green PR 995?", **extra):
    return {
        "ts": ts,
        "id": "dc-979-merge",
        "home": "firstmate",
        "question": question,
        "answer": "merge, with a long free-text reason that must not be published",
        "record": "agent-behavior.md#P8 (merge green PRs) and #P2",
        **extra,
    }


def policy_dir(tmp, p16=None, self_calls=None):
    directory = tmp / "policy"
    directory.mkdir()
    for name, lines in (("p16.jsonl", p16), ("self-calls.jsonl", self_calls)):
        if lines is not None:
            (directory / name).write_text(
                "".join(
                    x if isinstance(x, str) else json.dumps(x) + "\n" for x in lines
                )
            )
    return directory


def taken(fleet):
    return json.loads((fleet.out / "taken-for-you.json").read_text())


def test_taken_feed_merges_both_logs_newest_first(fleet):
    fleet.write(summary())
    directory = policy_dir(
        fleet.tmp,
        p16=[
            p16_row("2026-11-08T10:00:00+00:00"),
            p16_row("2026-11-08T12:00:00Z", subject="skills#4", outcome="labelled"),
        ],
        self_calls=[self_call("2026-11-08T11:00:00+00:00")],
    )
    result = fleet.run(FLEET_POLICY_DIR=str(directory))
    assert result.returncode == 0, result.stderr
    assert (fleet.out / "taken-for-you.json").stat().st_mode & 0o777 == 0o644
    feed = taken(fleet)
    assert feed["schema"] == "fleet-taken-feed.v1"
    assert feed["generated_epoch"] == NOW
    assert feed["sources"] == {
        "p16": {"read": True, "lines": 2, "skipped": 0},
        "self_calls": {"read": True, "lines": 1, "skipped": 0},
    }
    assert [(i["source"], i["line"]) for i in feed["items"]] == [
        ("p16", "labelled skills#4 (P8)"),
        ("self_calls", "self-answered Merge the green PR 995? (P8)"),
        ("p16", "merged lifekit-dashboard#212 (P8)"),
    ]
    first = feed["items"][0]
    assert first == {
        "id": first["id"],
        "source": "p16",
        "ts": 1_794_139_200,
        "ruling": "P8",
        "subject": "skills#4",
        "outcome": "labelled",
        "line": "labelled skills#4 (P8)",
        "class": "github.merge-green",
        "actor": "firstmate",
        "home_id": "fm-vps",
    }
    assert (
        first["id"].startswith("p16-") and len(set(i["id"] for i in feed["items"])) == 3
    )
    # The self-answered call's answer and record text never leave the host.
    assert "free-text" not in (fleet.out / "taken-for-you.json").read_text()
    # Ids are stable across reruns.
    assert fleet.run(FLEET_POLICY_DIR=str(directory)).returncode == 0
    assert [i["id"] for i in taken(fleet)["items"]] == [i["id"] for i in feed["items"]]
    assert not [p for p in fleet.out.iterdir() if p.name.startswith(".taken.")]


def test_taken_feed_skips_and_counts_lines_it_cannot_use(fleet):
    fleet.write(summary())
    good = p16_row(1_794_139_000)
    no_ruling = {k: v for k, v in p16_row(1_794_139_001).items() if k != "ruling"}
    directory = policy_dir(
        fleet.tmp,
        p16=[
            json.dumps(good) + "\n",
            "{not json\n",
            "\n",
            "[1, 2]\n",
            json.dumps(no_ruling) + "\n",
            json.dumps(p16_row("yesterday")) + "\n",
            json.dumps(p16_row(1_794_139_002, subject="   ")) + "\n",
            json.dumps(p16_row(1_794_139_003, outcome=7)) + "\n",
            json.dumps(p16_row("PLACEHOLDER")).replace('"PLACEHOLDER"', "1e999") + "\n",
            json.dumps(p16_row("PLACEHOLDER")).replace('"PLACEHOLDER"', "9" * 400)
            + "\n",
            "[" * 60_000 + "\n",
        ],
        self_calls=["not json at all\n", json.dumps({"ts": 1_794_139_004}) + "\n"],
    )
    result = fleet.run(FLEET_POLICY_DIR=str(directory))
    assert result.returncode == 0, result.stderr
    feed = taken(fleet)
    assert [i["subject"] for i in feed["items"]] == ["lifekit-dashboard#212"]
    assert feed["sources"]["p16"] == {"read": True, "lines": 10, "skipped": 9}
    assert feed["sources"]["self_calls"] == {"read": True, "lines": 2, "skipped": 2}


def test_taken_feed_is_empty_for_empty_logs(fleet):
    fleet.write(summary())
    directory = policy_dir(fleet.tmp, p16=[], self_calls=[])
    assert fleet.run(FLEET_POLICY_DIR=str(directory)).returncode == 0
    feed = taken(fleet)
    assert feed["items"] == []
    assert feed["sources"]["p16"] == {"read": True, "lines": 0, "skipped": 0}


def test_taken_feed_reports_a_missing_log_and_publishes_the_other(fleet):
    fleet.write(summary())
    directory = policy_dir(fleet.tmp, self_calls=[self_call(1_794_139_000)])
    assert fleet.run(FLEET_POLICY_DIR=str(directory)).returncode == 0
    feed = taken(fleet)
    assert feed["sources"]["p16"] == {"read": False, "lines": 0, "skipped": 0}
    assert [i["source"] for i in feed["items"]] == ["self_calls"]


def test_taken_feed_with_no_log_leaves_the_previous_feed_alone(fleet):
    fleet.write(summary())
    (fleet.out / "taken-for-you.json").write_text('{"previous": true}')
    result = fleet.run(FLEET_POLICY_DIR=str(fleet.tmp / "absent"))
    assert result.returncode == 0, result.stderr
    assert json.loads((fleet.out / "taken-for-you.json").read_text()) == {
        "previous": True
    }
    assert not [p for p in fleet.out.iterdir() if p.name.startswith(".taken.")]


def test_taken_feed_cuts_a_very_long_subject_to_one_line(fleet):
    fleet.write(summary())
    long_subject = "line one\nline two\t" + "x" * 5000
    directory = policy_dir(
        fleet.tmp, p16=[p16_row(1_794_139_000, subject=long_subject)]
    )
    assert fleet.run(FLEET_POLICY_DIR=str(directory)).returncode == 0
    (item,) = taken(fleet)["items"]
    assert item["subject"].startswith("line one line two xxx")
    assert item["subject"].endswith("…") and len(item["subject"]) == 160
    assert "\n" not in item["line"]
    # A line past the size bound is skipped, not truncated.
    huge = json.dumps(p16_row(1_794_139_001, subject="y" * 70_000)) + "\n"
    directory = tmp_dir = fleet.tmp / "policy2"
    directory.mkdir()
    (tmp_dir / "p16.jsonl").write_text(huge)
    assert fleet.run(FLEET_POLICY_DIR=str(directory)).returncode == 0
    feed = taken(fleet)
    assert feed["items"] == [] and feed["sources"]["p16"]["skipped"] == 1


def test_taken_feed_is_bounded_to_the_newest_200(fleet):
    fleet.write(summary())
    rows = [p16_row(1_794_000_000 + n, subject=f"pr#{n}") for n in range(250)]
    directory = policy_dir(fleet.tmp, p16=rows)
    assert fleet.run(FLEET_POLICY_DIR=str(directory)).returncode == 0
    items = taken(fleet)["items"]
    assert len(items) == 200
    assert items[0]["subject"] == "pr#249" and items[-1]["subject"] == "pr#50"


def test_taken_feed_keeps_duplicate_lines_apart_and_withholds_credentials(fleet):
    fleet.write(summary())
    row = p16_row(1_794_139_000)
    leaked = p16_row(1_794_139_001, subject="tskey-auth-abcdef0123456789")
    directory = policy_dir(fleet.tmp, p16=[row, row, leaked])
    result = fleet.run(FLEET_POLICY_DIR=str(directory))
    assert result.returncode == 0, result.stderr
    feed = taken(fleet)
    assert len({i["id"] for i in feed["items"]}) == 2
    assert feed["sources"]["p16"]["skipped"] == 1
    assert "tskey-" not in (fleet.out / "taken-for-you.json").read_text()


def test_taken_feed_reads_only_the_tail_of_a_large_log(fleet):
    fleet.write(summary())
    directory = fleet.tmp / "policy"
    directory.mkdir()
    old = json.dumps(p16_row(1_794_000_000, subject="old " + "z" * 900)) + "\n"
    new = json.dumps(p16_row(1_794_139_000, subject="new")) + "\n"
    (directory / "p16.jsonl").write_text(old * 6000 + new)  # about 5.7 MiB
    assert fleet.run(FLEET_POLICY_DIR=str(directory)).returncode == 0
    feed = taken(fleet)
    assert feed["items"][0]["subject"] == "new"
    # The cut first line is dropped, not counted as a bad line.
    assert feed["sources"]["p16"]["skipped"] == 0


def test_a_failing_taken_helper_fails_the_run_but_not_the_summary(fleet):
    fleet.write(summary())
    broken = fleet.tmp / "broken.py"
    broken.write_text("raise SystemExit(1)\n")
    result = fleet.run(FLEET_TAKEN=str(broken))
    assert result.returncode == 1
    assert "the taken feed was not published" in result.stderr
    assert fleet.published()["published_epoch"] == NOW
    assert not (fleet.out / "taken-for-you.json").exists()
    assert not [p for p in fleet.out.iterdir() if p.name.startswith(".taken.")]


def test_an_installed_publisher_finds_the_taken_helper_beside_itself(fleet, tmp_path):
    bindir = tmp_path / "usr-local-bin"
    bindir.mkdir()
    shutil.copy(SCRIPT, bindir / "lifekit-fleet-publisher.sh")
    shutil.copy(DIR / "taken_feed.py", bindir / "lifekit-fleet-taken.py")
    fleet.write(summary())
    directory = policy_dir(fleet.tmp, p16=[p16_row(1_794_139_000)])
    result = subprocess.run(
        [
            "bash",
            str(bindir / "lifekit-fleet-publisher.sh"),
            str(fleet.out),
            str(fleet.prom),
        ],
        env={
            **os.environ,
            "FM_HOME": str(fleet.tmp),
            "SUMMARY_FILE": str(fleet.tmp / "home-summary.json"),
            "LEDGER_FILE": str(fleet.tmp / "ledger.jsonl"),
            "DATA_DIR": str(fleet.tmp / "data"),
            "LAVISH_STATE": str(fleet.tmp / "lavish.json"),
            "FLEET_NOW": str(NOW),
            "FLEET_STATE_DIR": str(fleet.tmp / "state"),
            **NO_LIVE_SOURCES,
            "FLEET_POLICY_DIR": str(directory),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert [i["subject"] for i in taken(fleet)["items"]] == ["lifekit-dashboard#212"]


# --- the screen changes feed ---------------------------------------------------

SCREEN_REPO = "lifekit-hq/lifekit-dashboard"
PNG = b"\x89PNG\r\n\x1a\n".decode("latin-1")
HEAD, BASE, MERGE_BASE = "a" * 40, "b" * 40, "c" * 40
COMMIT_TIME, ACTIVITY_TIME = 1_800_003_600, 1_800_007_200
BASELINE = "frontend/e2e/pixel.spec.ts-snapshots/fleet-phone-light-chromium-linux.png"
ADDED = "frontend/e2e/pixel.spec.ts-snapshots/pace-desktop-dark-chromium-linux.png"

FAKE_GH = r"""#!/usr/bin/env python3
import json, sys
root = __ROOT__
args = sys.argv[1:]
open(root + "/gh.log", "a").write(" ".join(args) + "\n")
world = json.load(open(root + "/gh-world.json"))
if world.get("fail"):
    sys.exit(1)
if args[:2] == ["pr", "list"]:
    kind = "merged" if args[args.index("--state") + 1] == "merged" else "pulls"
    print(json.dumps(world.get(kind, {}).get(args[args.index("-R") + 1], [])))
elif args[0] == "api" and "/compare/" in args[-1]:
    repo = args[-1].split("repos/")[1].split("/compare/")[0]
    head = args[-1].split("...")[1]
    print(json.dumps(world["compares"][repo][head]))
elif args[0] == "api":
    path, ref = args[-1].split("?ref=")
    key = path.split("/contents/", 1)[1] + "@" + ref
    sys.stdout.buffer.write(world["files"][key].encode("latin-1"))
else:
    sys.exit(2)
"""


def screens_world(
    fleet, pulls=None, compares=None, files=None, fail=False, merged=None
):
    (fleet.tmp / "gh-world.json").write_text(
        json.dumps(
            {
                "pulls": pulls or {},
                "merged": merged or {},
                "compares": compares or {},
                "files": files or {},
                "fail": fail,
            }
        )
    )
    gh = fleet.tmp / "gh"
    gh.write_text(FAKE_GH.replace("__ROOT__", repr(str(fleet.tmp))))
    gh.chmod(0o755)
    return str(gh)


def screen_pull(number, head=HEAD, title="Root every page on cmn-page"):
    return {
        "number": number,
        "title": title,
        "headRefOid": head,
        "baseRefOid": BASE,
        "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ACTIVITY_TIME)),
    }


def screen_compare(*files, when=COMMIT_TIME):
    return {
        "merge_base_commit": {"sha": MERGE_BASE},
        "commits": [
            {
                "commit": {
                    "committer": {
                        "date": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when))
                    }
                }
            }
        ],
        "files": [{"filename": path, "status": status} for path, status in files],
    }


def screen_feed(fleet):
    return json.loads((fleet.out / "screen-changes.json").read_text())


def run_screens(fleet, gh, **env):
    fleet.write(summary())
    # Every call is a fresh run of the feed: its cadence is covered on its own.
    env = {"FLEET_SCREEN_REPOS": SCREEN_REPO, "FLEET_SCREENS_EVERY": "0", **env}
    return fleet.run(FLEET_GH=gh, FLEET_SCREEN_HOME="fm-vps", **env)


def one_screen_world(fleet, **kwargs):
    return screens_world(
        fleet,
        pulls={SCREEN_REPO: [screen_pull(212)]},
        compares={
            SCREEN_REPO: {
                HEAD: screen_compare(
                    (BASELINE, "modified"),
                    (ADDED, "added"),
                    ("frontend/src/app/app.ts", "modified"),
                )
            }
        },
        files={
            f"{BASELINE}@{MERGE_BASE}": PNG + "before",
            f"{BASELINE}@{HEAD}": PNG + "after",
            f"{ADDED}@{HEAD}": PNG + "added",
        },
        **kwargs,
    )


def test_screen_changes_feed_has_the_contract_shape_and_copies_the_images(fleet):
    result = run_screens(fleet, one_screen_world(fleet))
    assert result.returncode == 0, result.stderr
    assert (fleet.out / "screen-changes.json").stat().st_mode & 0o777 == 0o644
    assert screen_feed(fleet) == {
        "schema": "fleet-screen-changes.v1",
        "generated_epoch": NOW,
        "items": [
            {
                "id": "lifekit-dashboard-212",
                "home_id": "fm-vps",
                "repo": "lifekit-dashboard",
                "pr": 212,
                "title": "Root every page on cmn-page",
                "url": f"https://github.com/{SCREEN_REPO}/pull/212",
                "state": "open",
                # The head commit's time, not the PR's last activity.
                "ts": COMMIT_TIME,
                "screens": [
                    {
                        "name": "fleet-phone-light",
                        "status": "changed",
                        "before": "before-fleet-phone-light.png",
                        "after": "after-fleet-phone-light.png",
                    },
                    {
                        "name": "pace-desktop-dark",
                        "status": "added",
                        "before": None,
                        "after": "after-pace-desktop-dark.png",
                    },
                ],
            }
        ],
    }
    images = fleet.out / "screen-changes/lifekit-dashboard-212"
    assert sorted(p.name for p in images.iterdir()) == [
        "after-fleet-phone-light.png",
        "after-pace-desktop-dark.png",
        "before-fleet-phone-light.png",
    ]
    assert (images / "before-fleet-phone-light.png").read_bytes() == (
        PNG + "before"
    ).encode("latin-1")
    assert (images / "after-fleet-phone-light.png").stat().st_mode & 0o777 == 0o644


def test_screen_changes_reads_only_allowlisted_repos_and_baseline_paths(fleet):
    gh = one_screen_world(fleet)
    other = "someone/else"
    world = json.loads((fleet.tmp / "gh-world.json").read_text())
    world["pulls"][other] = [screen_pull(7)]
    (fleet.tmp / "gh-world.json").write_text(json.dumps(world))
    assert run_screens(fleet, gh).returncode == 0
    log = (fleet.tmp / "gh.log").read_text()
    assert other not in log
    # The one non-baseline file in the diff is never fetched.
    assert "app.ts" not in log
    assert len(screen_feed(fleet)["items"]) == 1
    # An explicit allowlist replaces the default.
    (fleet.tmp / "gh.log").write_text("")
    assert run_screens(fleet, gh, FLEET_SCREEN_REPOS=other).returncode == 0
    assert SCREEN_REPO not in (fleet.tmp / "gh.log").read_text()


def test_screen_changes_leaves_out_a_pull_request_with_no_baseline_change(fleet):
    gh = screens_world(
        fleet,
        pulls={SCREEN_REPO: [screen_pull(5)]},
        compares={SCREEN_REPO: {HEAD: screen_compare(("README.md", "modified"))}},
    )
    assert run_screens(fleet, gh).returncode == 0
    assert screen_feed(fleet)["items"] == []
    assert not (fleet.out / "screen-changes/lifekit-dashboard-5").exists()


def test_screen_changes_skips_a_screen_missing_the_image_its_status_needs(fleet):
    gh = screens_world(
        fleet,
        pulls={SCREEN_REPO: [screen_pull(9)]},
        compares={
            SCREEN_REPO: {HEAD: screen_compare((BASELINE, "removed"), (ADDED, "added"))}
        },
        # Not a PNG: the removed screen has no usable before; the added one is fine.
        files={f"{BASELINE}@{MERGE_BASE}": "<html>", f"{ADDED}@{HEAD}": PNG + "x"},
    )
    assert run_screens(fleet, gh).returncode == 0
    (item,) = screen_feed(fleet)["items"]
    assert [s["name"] for s in item["screens"]] == ["pace-desktop-dark"]


def test_screen_changes_is_capped_at_20_items_newest_first(fleet):
    pulls, compares = [], {}
    for n in range(1, 26):
        head = f"{n:040x}"
        pulls.append(screen_pull(n, head=head))
        compares[head] = screen_compare((ADDED, "added"), when=COMMIT_TIME + n)
    gh = screens_world(
        fleet,
        pulls={SCREEN_REPO: pulls},
        compares={SCREEN_REPO: compares},
        files={f"{ADDED}@{n:040x}": PNG + "x" for n in range(1, 26)},
    )
    assert run_screens(fleet, gh).returncode == 0
    items = screen_feed(fleet)["items"]
    assert [i["pr"] for i in items] == list(range(25, 5, -1))
    # Only the listed items keep images.
    dirs = {p.name for p in (fleet.out / "screen-changes").iterdir()}
    assert dirs == {f"lifekit-dashboard-{n}" for n in range(6, 26)}


def test_screen_changes_caps_a_pull_requests_screens_at_40(fleet):
    paths = [f"snaps/screen{n}-chromium-linux.png" for n in range(45)]
    gh = screens_world(
        fleet,
        pulls={SCREEN_REPO: [screen_pull(3)]},
        compares={SCREEN_REPO: {HEAD: screen_compare(*[(p, "added") for p in paths])}},
        files={f"{p}@{HEAD}": PNG + "x" for p in paths},
    )
    assert run_screens(fleet, gh).returncode == 0
    (item,) = screen_feed(fleet)["items"]
    assert len(item["screens"]) == 40


def test_screen_changes_reuses_what_it_fetched_and_drops_a_closed_pull_request(fleet):
    gh = one_screen_world(fleet)
    assert run_screens(fleet, gh).returncode == 0
    fetched = (fleet.tmp / "gh.log").read_text().count("compare")
    assert fetched == 1
    assert run_screens(fleet, gh).returncode == 0
    assert (fleet.tmp / "gh.log").read_text().count("compare") == 1
    # A new head commit is read again.
    world = json.loads((fleet.tmp / "gh-world.json").read_text())
    new = "d" * 40
    world["pulls"][SCREEN_REPO] = [screen_pull(212, head=new)]
    world["compares"][SCREEN_REPO][new] = world["compares"][SCREEN_REPO][HEAD]
    world["files"][f"{BASELINE}@{new}"] = PNG + "newer"
    world["files"][f"{ADDED}@{new}"] = PNG + "added"
    (fleet.tmp / "gh-world.json").write_text(json.dumps(world))
    assert run_screens(fleet, gh).returncode == 0
    images = fleet.out / "screen-changes/lifekit-dashboard-212"
    assert (images / "after-fleet-phone-light.png").read_bytes().endswith(b"newer")
    # Closed unmerged: no longer open and not merged, so item and images go.
    world["pulls"][SCREEN_REPO] = []
    (fleet.tmp / "gh-world.json").write_text(json.dumps(world))
    assert run_screens(fleet, gh).returncode == 0
    assert screen_feed(fleet)["items"] == []
    assert not (fleet.out / "screen-changes/lifekit-dashboard-212").exists()


def merged_pull(number, merged_at, head=HEAD):
    return {
        **screen_pull(number, head=head),
        "mergedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(merged_at)),
    }


WINDOW = 7 * 86400


def test_screen_changes_keeps_a_merged_pull_request_for_seven_days(fleet):
    gh = one_screen_world(fleet)
    assert run_screens(fleet, gh).returncode == 0
    images = fleet.out / "screen-changes/lifekit-dashboard-212"
    assert screen_feed(fleet)["items"][0]["state"] == "open"
    # Merged inside the window: still listed, as merged, with its images.
    world = json.loads((fleet.tmp / "gh-world.json").read_text())
    world["pulls"][SCREEN_REPO] = []
    world["merged"][SCREEN_REPO] = [merged_pull(212, NOW - WINDOW + 60)]
    (fleet.tmp / "gh-world.json").write_text(json.dumps(world))
    assert run_screens(fleet, gh).returncode == 0
    (item,) = screen_feed(fleet)["items"]
    assert item["state"] == "merged"
    assert item["merged_epoch"] == NOW - WINDOW + 60
    assert item["ts"] == COMMIT_TIME
    assert (images / "before-fleet-phone-light.png").is_file()
    assert (fleet.tmp / "gh.log").read_text().count("compare") == 1
    # Merged outside the window: item and images go.
    world["merged"][SCREEN_REPO] = [merged_pull(212, NOW - WINDOW - 1)]
    (fleet.tmp / "gh-world.json").write_text(json.dumps(world))
    assert run_screens(fleet, gh).returncode == 0
    assert screen_feed(fleet)["items"] == []
    assert not images.exists()


def test_screen_changes_lists_a_pull_request_first_seen_merged(fleet):
    gh = one_screen_world(fleet)
    world = json.loads((fleet.tmp / "gh-world.json").read_text())
    world["pulls"][SCREEN_REPO] = []
    world["merged"][SCREEN_REPO] = [
        merged_pull(212, NOW - 86400),
        merged_pull(213, NOW - 30 * 86400, head="d" * 40),
    ]
    (fleet.tmp / "gh-world.json").write_text(json.dumps(world))
    assert run_screens(fleet, gh).returncode == 0
    (item,) = screen_feed(fleet)["items"]
    assert (item["pr"], item["state"]) == (212, "merged")
    assert "d" * 40 not in (fleet.tmp / "gh.log").read_text()


def test_screen_changes_keeps_the_previous_feed_when_gh_fails(fleet):
    assert run_screens(fleet, one_screen_world(fleet)).returncode == 0
    before = (fleet.out / "screen-changes.json").read_text()
    result = run_screens(fleet, one_screen_world(fleet, fail=True))
    assert result.returncode != 0
    assert "screen changes feed was not published" in result.stderr
    assert (fleet.out / "screen-changes.json").read_text() == before
    assert (fleet.out / "screen-changes/lifekit-dashboard-212").is_dir()


def test_screen_changes_is_off_without_gh(fleet):
    fleet.write(summary())
    assert fleet.run().returncode == 0
    assert not (fleet.out / "screen-changes.json").exists()


def test_screen_changes_withholds_an_item_that_looks_like_a_credential(fleet):
    gh = one_screen_world(fleet)
    world = json.loads((fleet.tmp / "gh-world.json").read_text())
    world["pulls"][SCREEN_REPO][0]["title"] = "key " + "ghp_" + "A" * 24
    (fleet.tmp / "gh-world.json").write_text(json.dumps(world))
    assert run_screens(fleet, gh).returncode == 0
    assert screen_feed(fleet)["items"] == []
    assert "ghp_" not in (fleet.out / "screen-changes.json").read_text()


# --- stalled: one mechanical check over every queue's native age -----------------

DAY = 86400


def jobq_row(ref, stage, **fields):
    """One job as `jobq.py list --json` prints it."""
    states = {"queued": "submitted", "running": "working", "done": "completed"}
    return {
        "id": f"jobq:{ref}",
        "store": "jobq",
        "ref": ref,
        "stage": stage,
        "state": states.get(stage, stage),
        "since": fields.get("queued_at"),
        "finished_at": None,
        "owner": "video-eval",
        **fields,
    }


def stalled_world(homes, *, a2a=True, jobs=True, issues=True):
    """The four sources of the done-when, plus what must stay quiet: a fresh
    item per queue and a held one. Returns the run's extra environment."""
    tmp = homes.tmp
    old = "2027-01-01"  # two weeks before NOW
    vps = status_home(
        tmp,
        "fm-vps",
        [
            task("silent", state="in_flight", repo="o/alpha", created=old),
            task("fresh", state="in_flight", repo="o/alpha", created="2027-01-15"),
            task(
                "parked",
                held="yes",
                hold_kind="parked",
                repo="o/alpha",
                created=old,
            ),
            task("spoken", state="in_flight", repo="o/alpha", created=old),
        ],
    )
    (vps / "state").mkdir(exist_ok=True)
    (vps / "state/silent.status").write_text(f"working [at={NOW - 3 * DAY}]: x\n")
    (vps / "state/spoken.status").write_text(
        f"working [at={NOW - 3 * DAY}]: x\nworking [at={NOW - 60}]: y\n"
    )

    def iso(age):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - age))

    listed = [
        {
            "number": 1,
            "title": "Aged",
            "url": "https://github.com/o/alpha/issues/1",
            "updatedAt": iso(8 * DAY),
            "labels": [{"name": "ops"}],
        },
        {
            "number": 2,
            "title": "Fresh",
            "url": "https://github.com/o/alpha/issues/2",
            "updatedAt": iso(DAY),
            "labels": [],
        },
        {
            "number": 3,
            "title": "Aged but held",
            "url": "https://github.com/o/alpha/issues/3",
            "updatedAt": iso(30 * DAY),
            "labels": [{"name": "Hold"}],
        },
    ]
    (tmp / "gh-issues.json").write_text(json.dumps(listed))
    gh = stub(
        tmp / "gh",
        'if [ "$1" = issue ]; then cat ' + str(tmp / "gh-issues.json") + "\n"
        "else echo '[]'; fi\n",
    )
    job = {"kind": "video", "attempts": 0, "queued_at": NOW - DAY // 2}
    (tmp / "jobs.json").write_text(
        json.dumps(
            {
                "schema": "jobq-list.v1",
                "max_attempts": 3,
                "jobs": [
                    jobq_row(
                        "spent",
                        "failed",
                        **{
                            **job,
                            "attempts": 3,
                            "finished_at": NOW - 5000,
                            "class": "life",
                        },
                    ),
                    jobq_row(
                        "waiting", "queued", **{**job, "queued_at": NOW - 2 * DAY}
                    ),
                    jobq_row("young", "queued", **{**job, "class": "life"}),
                    jobq_row("last-try", "running", **{**job, "attempts": 3}),
                    jobq_row("finished", "done", **{**job, "attempts": 1}),
                ],
            }
        )
    )
    (tmp / "threads.json").write_text(
        json.dumps(
            [
                {
                    "thread": "late",
                    "owner": "finance",
                    "deadline": NOW - 60,
                    "last_turn": NOW - 10,
                },
                {"thread": "quiet", "owner": "dev", "last_turn": NOW - 2 * DAY},
                {
                    "thread": "live",
                    "owner": "dev",
                    "deadline": NOW + DAY,
                    "last_turn": NOW - 60,
                },
                {
                    "thread": "over",
                    "owner": "dev",
                    "state": "completed",
                    "deadline": NOW - DAY,
                },
            ]
        )
    )
    env = {"FLEET_GH": str(gh), "FLEET_PR_TTL": "0"}
    env["FLEET_JOBS_CMD"] = f"cat {tmp / 'jobs.json'}"
    env["FLEET_A2A_CMD"] = f"cat {tmp / 'threads.json'}"
    return vps, env


def flat_stalled(page):
    return [dict(i, owner=g["owner"]) for g in page["stalled"] for i in g["items"]]


def stalled_ids(page):
    return {g["owner"]: sorted(i["id"] for i in g["items"]) for g in page["stalled"]}


def test_every_queue_marks_its_aged_items_stalled_with_the_right_owner(homes):
    vps, env = stalled_world(homes)
    assert homes.run(vps, **env).returncode == 0
    page = status(homes)
    assert page["errors"] == []
    assert [g["owner"] for g in page["stalled"]] == [
        "dev",
        "ops",
        "finance",
        "life",
        "firstmate",
    ]
    assert stalled_ids(page) == {
        "dev": ["quiet"],
        "ops": ["o/alpha#1"],
        "finance": ["late"],
        "life": ["spent"],
        "firstmate": ["silent", "waiting"],
    }
    assert [g["count"] for g in page["stalled"]] == [1, 1, 1, 1, 2]
    # The held issue, the held record, the fresh and the finished never stall.
    flat = {i["id"]: i for g in page["stalled"] for i in g["items"]}
    assert flat["silent"]["reason"] == "no-status-line"
    assert flat["silent"]["since"] == NOW - 3 * DAY
    assert flat["silent"]["threshold"] == 48 * 3600
    assert flat["o/alpha#1"]["reason"] == "no-update"
    assert flat["o/alpha#1"]["threshold"] == 7 * DAY
    assert flat["spent"]["reason"] == "attempts-exhausted"
    assert flat["waiting"]["reason"] == "waiting"
    assert flat["late"]["reason"] == "past-deadline"
    assert flat["quiet"]["reason"] == "no-turn"
    assert page["stalled_sources"]["a2a"] == {
        "read": True,
        "reason": None,
        "open": 3,
        "oldest": 1799827200,
    }


def test_a_stalled_record_carries_its_owner_and_a_fresh_one_carries_null(homes):
    vps, env = stalled_world(homes)
    assert homes.run(vps, **env).returncode == 0
    got = {r["id"]: r for r in status(homes)["records"]}
    assert got["silent"]["stalled"] == {
        "since": NOW - 3 * DAY,
        "threshold": 48 * 3600,
        "owner": "firstmate",
    }
    for quiet in ("fresh", "parked", "spoken"):
        assert got[quiet]["stalled"] is None
    tops = {t["id"]: t for t in status(homes)["queue"]["top"]}
    assert tops["parked"]["stalled"] is None if "parked" in tops else True


def test_an_in_flight_record_stalls_on_its_creation_date_a_queued_one_never(homes):
    # Issue 836: a queued record has no worker to write a status line.
    vps = status_home(
        homes.tmp,
        "fm-vps",
        [
            task("old", state="in_flight", created="2027-01-10"),
            task("new", state="in_flight"),
            task("waiting", created="2027-01-10"),
        ],
    )
    assert homes.run(vps).returncode == 0
    page = status(homes)
    got = {r["id"]: r["stalled"] for r in page["records"]}
    assert got["new"] is None and got["waiting"] is None
    assert got["old"]["owner"] == "firstmate"
    assert got["old"]["since"] == NOW - 5 * DAY - 8 * 3600
    assert stalled_ids(page)["firstmate"] == ["old"]


def test_a_threshold_in_config_changes_the_result_with_no_code_change(homes):
    vps, env = stalled_world(homes)
    cfg = json.loads((DIR / "fleet-stalled.json").read_text())
    cfg["github"]["days"] = 30
    cfg["backlog"]["hours"] = 24 * 30
    cfg["jobq"]["waiting_hours"] = 24 * 30
    cfg["a2a"]["idle_hours"] = 24 * 30
    path = homes.tmp / "stalled.json"
    path.write_text(json.dumps(cfg))
    assert homes.run(vps, FLEET_STALLED_CONFIG=str(path), **env).returncode == 0
    # Only what is stalled by its own rule remains: spent attempts, a passed deadline.
    assert stalled_ids(status(homes)) == {
        "dev": [],
        "ops": [],
        "finance": ["late"],
        "life": ["spent"],
        "firstmate": [],
    }


def test_a_missing_or_broken_threshold_file_marks_nothing_and_says_so(homes):
    vps, env = stalled_world(homes)
    path = homes.tmp / "stalled.json"
    path.write_text("{not json")
    assert homes.run(vps, FLEET_STALLED_CONFIG=str(path), **env).returncode == 0
    page = status(homes)
    assert page["stalled"] is None and page["stalled_sources"] is None
    assert all(r["stalled"] is None for r in page["records"])
    assert any("stalled thresholds" in e for e in page["errors"])


@pytest.mark.parametrize("key", ["failed_hours", "running_hours", "pending_hours"])
@pytest.mark.parametrize("bad", [None, "72", 0, -1, True])
def test_a_bad_clip_age_threshold_rejects_the_file_not_the_run(homes, key, bad):
    vps, env = stalled_world(homes)
    cfg = json.loads((DIR / "fleet-stalled.json").read_text())
    cfg["clip"][key] = bad
    path = homes.tmp / "stalled.json"
    path.write_text(json.dumps(cfg))
    assert homes.run(vps, FLEET_STALLED_CONFIG=str(path), **env).returncode == 0
    page = status(homes)
    assert page["stalled"] is None
    assert any("stalled thresholds" in e for e in page["errors"])


def test_an_unreachable_a2a_source_is_said_not_guessed(homes):
    vps, env = stalled_world(homes)
    del env["FLEET_A2A_CMD"]
    assert homes.run(vps, **env).returncode == 0
    page = status(homes)
    assert page["stalled_sources"]["a2a"] == {
        "read": False,
        "reason": "intentionally unread: FLEET_A2A_CMD is not set",
    }
    assert page["errors"] == []
    assert stalled_ids(page)["finance"] == []


def test_a_failing_source_empties_only_its_own_rows(homes):
    vps, env = stalled_world(homes)
    env["FLEET_JOBS_CMD"] = "false"
    assert homes.run(vps, **env).returncode == 0
    page = status(homes)
    assert page["stalled_sources"]["jobq"]["read"] is False
    assert any("job queue unreadable" in e for e in page["errors"])
    assert stalled_ids(page)["life"] == []
    assert stalled_ids(page)["ops"] == ["o/alpha#1"]


def test_issues_are_read_inside_the_pr_budget_and_cached_with_the_count(homes):
    vps, env = stalled_world(homes)
    env["FLEET_PR_TTL"] = "600"
    assert homes.run(vps, **env).returncode == 0
    cache = json.loads((homes.tmp / "state/status-open-prs.json").read_text())
    assert [i["number"] for i in cache["o/alpha"]["issues"]] == [1, 2, 3]
    # A second run inside the TTL reads no gh at all and stalls the same.
    (homes.tmp / "gh-issues.json").write_text("[]")
    assert homes.run(vps, **env).returncode == 0
    assert stalled_ids(status(homes))["ops"] == ["o/alpha#1"]


# --- decision follow-through: a delivered decision posts one outcome -------


def decisions_vault(root, items, status="accepted", extra=""):
    folder = root / "vault/system/decisions"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "0042-demo-decision.md").write_text(
        "---\nname: decision-0042-demo\n"
        'summary: "Demo queues now have one owner each."\n'
        f"status: {status}\ndate: 2026-11-16\n"
        f"items: [{', '.join(items)}]\n{extra}---\n\n# 0042 - Demo decision\n"
    )
    return root / "vault"


def issues_gh(root, closed):
    """A gh stub: `issue view N -R repo` answers closed or open per the file."""
    (root / "closed.txt").write_text("\n".join(closed))
    return stub(
        root / "gh-issues",
        'n="$3"; state=OPEN; grep -qx "$n" "$(dirname "$0")/closed.txt" && state=CLOSED\n'
        'printf \'{"state":"%s","title":"Item %s","url":"https://github.com/o/r/issues/%s",'
        '"closedAt":"2026-11-17T00:00:00Z"}\' "$state" "$n" "$n"\n',
    )


def delivered_page(homes, tmp_path, closed, **env):
    vps = homes.tmp / "fm-vps"
    if not vps.exists():
        status_home(homes.tmp, "fm-vps", [])
    vault = decisions_vault(tmp_path, ["o/r#1", "o/r#2"])
    gh = issues_gh(tmp_path, closed)
    res = homes.run(
        vps,
        FLEET_GH=gh,
        FLEET_VAULT=str(vault),
        FLEET_DECISIONS_CONFIG=str(tmp_path / "none.json"),
        **env,
    )
    assert res.returncode == 0, res.stderr
    return status(homes)["delivered"]


def test_a_decision_with_an_open_item_posts_nothing(homes, tmp_path):
    assert delivered_page(homes, tmp_path, ["1"]) == []
    assert not (tmp_path / "state/decisions-delivered.json").exists()


def test_a_decision_with_every_item_closed_posts_one_outcome_once(homes, tmp_path):
    first = delivered_page(homes, tmp_path, ["1", "2"])
    assert len(first) == 1
    out = first[0]
    assert out["id"] == "0042" and out["date"] == "2027-01-15"
    assert [ln.split(" ")[0] for ln in out["lines"]] == ["Shipped", "Changed:", "Still"]
    assert "2 of 2 items closed" in out["lines"][0]
    assert "Demo queues now have one owner each." in out["lines"][1]
    assert out["brief_date"] == "2027-01-15"  # NOW is before 08:30 UTC that day
    # a later run, even with an item reopened, never posts it again
    second = delivered_page(homes, tmp_path, ["1"], FLEET_NOW=str(NOW + 7200))
    assert second == first


def test_one_brief_day_carries_one_outcome(homes, tmp_path):
    vps = status_home(homes.tmp, "fm-vps", [])
    vault = decisions_vault(tmp_path, ["o/r#1"])
    folder = vault / "system/decisions"
    (folder / "0043-second.md").write_text(
        (folder / "0042-demo-decision.md").read_text().replace("0042", "0043")
    )
    gh = issues_gh(tmp_path, ["1"])
    res = homes.run(
        vps,
        FLEET_GH=gh,
        FLEET_VAULT=str(vault),
        FLEET_DECISIONS_CONFIG=str(tmp_path / "none.json"),
    )
    assert res.returncode == 0, res.stderr
    days = [d["brief_date"] for d in status(homes)["delivered"]]
    assert len(days) == 2 and len(set(days)) == 2


def test_a_record_that_is_not_accepted_posts_nothing(homes, tmp_path):
    vps = status_home(homes.tmp, "fm-vps", [])
    vault = decisions_vault(tmp_path, ["o/r#1"], status="proposed")
    gh = issues_gh(tmp_path, ["1"])
    homes.run(vps, FLEET_GH=gh, FLEET_VAULT=str(vault))
    assert status(homes)["delivered"] == []


def test_back_fill_posts_0015_and_0016_on_the_first_run(homes, tmp_path):
    vps = status_home(homes.tmp, "fm-vps", [])
    folder = tmp_path / "vault/system/decisions"
    folder.mkdir(parents=True)
    for did, slug in (("0015", "ownership-routing"), ("0016", "queue-mechanics")):
        (folder / f"{did}-{slug}.md").write_text(
            f'---\nname: decision-{did}-{slug}\nsummary: "S {did}."\n'
            f"status: accepted\n---\n\n# {did} - {slug}\n"
        )
    every = [str(n) for n in range(1, 2000)]
    gh = issues_gh(tmp_path, every)
    res = homes.run(vps, FLEET_GH=gh, FLEET_VAULT=str(tmp_path / "vault"))
    assert res.returncode == 0, res.stderr
    page = status(homes)["delivered"]
    assert [d["id"] for d in page] == ["0015", "0016"]
    assert len(page[1]["items"]) == 8


def test_an_unreadable_mark_file_posts_nothing(homes, tmp_path):
    (tmp_path / "state").mkdir()
    (tmp_path / "state/decisions-delivered.json").write_text("{not json")
    assert delivered_page(homes, tmp_path, ["1", "2"]) is None


def test_publisher_writes_the_activity_journal_once_per_day(fleet):
    fleet.write(summary())
    # NOW is 2027-01-15 08:00 UTC: yesterday is a finished day, with no source to read.
    assert fleet.run().returncode == 0
    store = fleet.out / "journal/activity.jsonl"
    (row,) = [json.loads(x) for x in store.read_text().splitlines()]
    assert row["date"] == "2027-01-14" and row["openclaw_runs"] == "unavailable"
    again = fleet.run(FLEET_NOW=str(NOW + 60), FLEET_JOURNAL_EVERY="0")
    assert again.returncode == 0
    assert len(store.read_text().splitlines()) == 1


# --- the daily brief's Problems line ---------------------------------------


def test_four_problems_show_the_three_oldest_and_count_the_rest(homes):
    vps, env = stalled_world(homes)
    assert homes.run(vps, **env).returncode == 0
    seen = homes.tmp / "state/problems-seen.json"
    marks = json.loads(seen.read_text())
    assert len(marks) == 6
    # age the marks by hand: the first runs saw these days ago
    for key, days in (("quiet", 9), ("spent", 7), ("o/alpha#1", 6), ("late", 2)):
        (hit,) = [k for k in marks if k.endswith(f":{key}")]
        marks[hit]["first_seen"] = NOW - days * DAY
    seen.write_text(json.dumps(marks))
    assert homes.run(vps, **env).returncode == 0
    problems = status(homes)["problems"]
    assert problems["count"] == 6 and problems["more"] == 3
    assert [p["id"] for p in problems["shown"]] == ["quiet", "spent", "o/alpha#1"]
    assert [p["age_days"] for p in problems["shown"]] == [9, 7, 6]
    assert [p["owner"] for p in problems["shown"]] == ["dev", "life", "ops"]
    line = problems["line"]
    assert line.startswith("Problems: ") and "\n" not in line
    assert line.endswith("; +3 more") and line.count("(") == 3


def test_exactly_four_problems_say_one_more(homes):
    vps, env = stalled_world(homes, a2a=False)
    env = {k: v for k, v in env.items() if k != "FLEET_A2A_CMD"}
    # without threads the world holds spent, waiting, silent, o/alpha#1
    assert homes.run(vps, **env).returncode == 0
    problems = status(homes)["problems"]
    assert problems["count"] == 4
    assert len(problems["shown"]) == 3 and problems["more"] == 1
    assert problems["line"].endswith("; +1 more")


def test_no_problems_means_no_problems_line(homes):
    vps = status_home(homes.tmp, "fm-vps", [task("fresh", created="2027-01-15")])
    assert homes.run(vps).returncode == 0
    assert status(homes)["problems"] is None


def test_a_problem_ages_from_its_first_run_and_resets_only_when_it_clears(homes):
    vps, env = stalled_world(homes)

    def day(n):
        return {**env, "FLEET_NOW": str(NOW + n * DAY)}

    assert homes.run(vps, **day(0)).returncode == 0
    assert status(homes)["problems"]["count"] == 6
    assert homes.run(vps, **day(3)).returncode == 0
    page = status(homes)
    assert {p["age_days"] for p in page["problems"]["shown"]} == {3}
    # the job clears: its mark is dropped; it returns as a new problem, age 0
    (homes.tmp / "jobs.json").write_text(
        json.dumps({"schema": "jobq-list.v1", "max_attempts": 3, "jobs": []})
    )
    assert homes.run(vps, **day(4)).returncode == 0
    assert "job:None:spent" not in json.loads(
        (homes.tmp / "state/problems-seen.json").read_text()
    )
    (homes.tmp / "jobs.json").write_text(
        json.dumps(
            {
                "schema": "jobq-list.v1",
                "max_attempts": 3,
                "jobs": [
                    jobq_row(
                        "spent",
                        "failed",
                        kind="video",
                        attempts=3,
                        finished_at=NOW,
                        queued_at=NOW,
                        **{"class": "life"},
                    )
                ],
            }
        )
    )
    assert homes.run(vps, **day(5)).returncode == 0
    marks = json.loads((homes.tmp / "state/problems-seen.json").read_text())
    assert marks["job:None:spent"]["first_seen"] == NOW + 5 * DAY
    assert marks["thread:None:quiet"]["first_seen"] == NOW  # never cleared


def test_an_unreadable_source_keeps_its_problems_aging(homes):
    vps, env = stalled_world(homes)
    assert homes.run(vps, **env).returncode == 0
    bad = {**env, "FLEET_JOBS_CMD": "false", "FLEET_NOW": str(NOW + 2 * DAY)}
    assert homes.run(vps, **bad).returncode == 0
    marks = json.loads((homes.tmp / "state/problems-seen.json").read_text())
    assert marks["job:None:spent"]["first_seen"] == NOW


def test_a_broken_mark_file_posts_no_problems_line(homes):
    vps, env = stalled_world(homes)
    (homes.tmp / "state").mkdir(exist_ok=True)
    (homes.tmp / "state/problems-seen.json").write_text("{not json")
    assert homes.run(vps, **env).returncode == 0
    page = status(homes)
    assert page["problems"] is None
    assert any("problems-seen.json" in e for e in page["errors"])


def test_a_queued_record_is_never_silent_and_stale_marks_are_pruned(homes):
    # Issue 836: a queued record has no worker to write a status line, so it is
    # never a `no-status-line` row; its old mark goes on the next run. An
    # in-flight one still counts.
    old = "2027-01-01"
    vps = status_home(
        homes.tmp,
        "fm-vps",
        [
            task("waiting", state="queued", repo="o/alpha", created=old),
            task("silent", state="in_flight", repo="o/alpha", created=old),
        ],
    )
    (homes.tmp / "state").mkdir(exist_ok=True)
    seen = homes.tmp / "state/problems-seen.json"
    seen.write_text(
        json.dumps({"backlog:fm-vps:waiting": {"first_seen": NOW - 16 * DAY}})
    )
    assert homes.run(vps).returncode == 0
    page = status(homes)
    rows = [i for g in page["stalled"] for i in g["items"]]
    assert [(r["id"], r["reason"]) for r in rows] == [("silent", "no-status-line")]
    assert {r["id"]: r["stalled"] for r in page["records"]}["waiting"] is None
    assert [p["id"] for p in page["problems"]["shown"]] == ["silent"]
    assert set(json.loads(seen.read_text())) == {"backlog:fm-vps:silent"}


# --- the retired side-hustle section -------------------------------------------


def side_home(homes):
    """The one empty home of the test (made on first use)."""
    home = homes.tmp / "fm-vps"
    return home if home.exists() else status_home(homes.tmp, "fm-vps", [])


def test_the_page_has_no_side_hustles_key_and_no_stats_feed_is_read(homes):
    # Issue 692: clip's stats.jsonl was never written; its reader is gone, so a
    # run never names it, even with the old variable still in the environment.
    res = homes.run(
        side_home(homes),
        FLEET_NOW=str(NOW),
        FLEET_CLIP_STATS_FEED=str(homes.tmp / "stats.jsonl"),
    )
    assert res.returncode == 0, res.stderr
    page = status(homes)
    assert "side_hustles" not in page
    assert not any("stats feed" in e for e in page["errors"])


# --- goal outcomes ----------------------------------------------------------------


def test_the_status_page_publishes_a_row_per_goal_of_the_goal_map(homes):
    # Issue 800: every goal gets a row, zero when nothing landed; with no vault
    # the map's order stands, and with gh off the PR source says why.
    vps = status_home(
        homes.tmp,
        "fm-vps",
        [],
        ledger=[
            {
                "ts": NOW - 3600,
                "event": "task.merged",
                "task": "t",
                "pr": "https://github.com/lifekit-hq/finance-sentry/pull/1",
            }
        ],
    )
    res = homes.run(vps, FLEET_NOW=str(NOW))
    assert res.returncode == 0, res.stderr
    page = status(homes)
    shipped = json.loads((DIR / "fleet-goals.json").read_text())
    assert [g["goal"] for g in page["goal_outcomes"]] == [
        g["goal"] for g in shipped["goals"]
    ]
    for row in page["goal_outcomes"]:
        assert row["outcomes"] == [] and row["landed_count"] == 0
        assert row["since"] == NOW - 7 * 86400
    assert page["goal_sources"]["pr"] == {"read": False, "reason": "FLEET_GH is empty"}
    assert page["goal_sources"]["page"] == {
        "read": False,
        "reason": "system/goals.md unreadable: map order",
    }


# --- clip queue rows and the clip and scout stalled sources -----------------------


CLIP_QUEUE = "home/clip-data/queue"
CLIP_LIVE = ("cosmos", "mind", "neural", "yc", "vice-footage")


def clip_iso(age):
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(NOW - age))


def clip_channel(**over):
    base = {
        "buffer_days": 3.0,
        "buffer_waiting": 3,
        "checked_at": clip_iso(600),
        "last_post": clip_iso(6 * 3600),
        "slot": clip_iso(8 * 3600),
        "status": "ok",
    }
    return {**base, **over}


def clip_world(homes, channels, *, egress="up", files=True, events=()):
    """A clip queue directory with its own outputs; returns the run's env."""
    queue = homes.tmp / CLIP_QUEUE
    queue.mkdir(parents=True, exist_ok=True)
    if files:
        (queue / "daily-check.json").write_text(json.dumps({"channels": channels}))
        (queue / "egress.json").write_text(json.dumps({"state": egress}))
        (queue / "queue-run.json").write_text(
            json.dumps({"at": clip_iso(900), "ran": [], "idle": list(channels)})
        )
        (queue / "events.jsonl").write_text(
            "".join(e if isinstance(e, str) else json.dumps(e) + "\n" for e in events)
        )
    for name in channels:
        pending = queue / name / "pending"
        pending.mkdir(parents=True, exist_ok=True)
    return {"FLEET_NOW": str(NOW)}


def clip_aged(path, age_s):
    path.write_text("https://x/s\n")
    os.utime(path, (NOW - age_s, NOW - age_s))


def clip_rows(homes, env):
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    return page, {r["queue"]: r for r in page["clip_queue"]["channels"]}


def test_a_healthy_clip_channel_is_published_not_stalled(homes):
    env = clip_world(homes, {"cosmos": clip_channel()})
    pend = homes.tmp / CLIP_QUEUE / "cosmos/pending"
    (pend / "a").write_text(f"https://x/a\nadded: {clip_iso(7200)}\nby: seed\n")
    (pend / "b").write_text(f"https://x/b\nadded: {clip_iso(3600)}\nby: seed\n")
    page, rows = clip_rows(homes, env)
    assert rows["cosmos"] == {
        "queue": "cosmos",
        "status": "ok",
        "count": 3,
        "oldest": 7200,
        "waiting_on": "none",
        "buffer_days": 3.0,
        "counts": {"pending": 2, "running": 0, "done": 0, "failed": 0},
        "events_7d": {"published": 0, "judged": 0, "failed": 0},
        "last_published_at": None,
        "egress": "up",
        "stalled": False,
        "stalled_reason": None,
        "unavailable": [],
        "owner": "clip",
        "class": "ops",
        "store": "clip-queue",
        "ref": "cosmos",
    }
    assert [
        i for g in page["stalled"] for i in g["items"] if i["source"] == "clip"
    ] == []
    assert page["stalled_sources"]["clip"] == {"read": True, "reason": None}


def test_every_live_channel_has_a_row_and_the_missing_ones_say_unavailable(homes):
    env = clip_world(homes, {"cosmos": clip_channel()})
    _, rows = clip_rows(homes, env)
    assert list(rows) == ["cosmos", "mind", "neural", "yc", "vice-footage"]
    gone = rows["vice-footage"]
    assert gone["status"] == "unavailable"
    assert gone["count"] is None and gone["buffer_days"] is None
    assert gone["stalled"] is None and "count" in gone["unavailable"]


def test_missing_clip_inputs_are_unavailable_never_zero(homes):
    env = clip_world(homes, {"cosmos": clip_channel()}, files=False)
    page, rows = clip_rows(homes, env)
    for row in rows.values():
        assert row["count"] is None and row["buffer_days"] is None
        assert row["egress"] is None and row["stalled"] is None
        assert row["events_7d"] is None and row["last_published_at"] is None
    assert page["clip_queue"]["unavailable"] == [
        "daily-check.json",
        "egress.json",
        "queue-run.json",
        "events.jsonl",
    ]
    # Named once, as the unread source; never an errors line.
    assert page["stalled_sources"]["clip"] == {
        "read": False,
        "reason": "unread: daily-check.json, egress.json, queue-run.json, events.jsonl",
    }
    assert not any("clip" in e for e in page["errors"])


def test_counts_and_seven_day_events_come_from_the_queue_and_events_jsonl(homes):
    def ev(kind, age, channel="cosmos"):
        return {"at": clip_iso(age), "channel": channel, "kind": kind}

    events = [
        ev("published", 9 * DAY),  # outside the window: last time only
        ev("published", 2 * DAY),
        ev("published", 3600),
        ev("judged", 2 * 3600),
        ev("failed", 3 * 3600),
        ev("queued", 3600),  # a kind the row does not count
        ev("published", 600, channel="mind"),
        "not json\n",
        ev("published", -3600),  # a future stamp is not counted
    ]
    env = clip_world(homes, {"cosmos": clip_channel()}, events=events)
    queue = homes.tmp / CLIP_QUEUE / "cosmos"
    for state, n in (("running", 1), ("done", 3), ("failed", 2)):
        (queue / state).mkdir()
        for i in range(n):
            clip_aged(queue / state / f"s{i}", 60)
    page, rows = clip_rows(homes, env)
    cosmos = rows["cosmos"]
    assert cosmos["counts"] == {"pending": 0, "running": 1, "done": 3, "failed": 2}
    assert cosmos["events_7d"] == {"published": 2, "judged": 1, "failed": 1}
    assert cosmos["last_published_at"] == NOW - 3600
    assert rows["mind"]["events_7d"]["published"] == 1
    assert rows["mind"]["counts"] is None  # no channel directory: unavailable
    assert "counts" in rows["mind"]["unavailable"]
    assert rows["yc"]["events_7d"] == {"published": 0, "judged": 0, "failed": 0}
    assert page["clip_queue"]["unavailable"] == []
    assert page["stalled_sources"]["clip"] == {"read": True, "reason": None}


def test_a_missing_events_file_is_one_unread_source_and_the_rest_still_reads(homes):
    env = clip_world(homes, {"cosmos": clip_channel()})
    (homes.tmp / CLIP_QUEUE / "events.jsonl").unlink()
    page, rows = clip_rows(homes, env)
    cosmos = rows["cosmos"]
    assert cosmos["count"] == 3 and cosmos["stalled"] is False
    assert cosmos["events_7d"] is None
    assert "events_7d" in cosmos["unavailable"]
    assert page["clip_queue"]["unavailable"] == ["events.jsonl"]
    assert page["stalled_sources"]["clip"] == {
        "read": False,
        "reason": "unread: events.jsonl",
    }
    assert not any("clip" in e for e in page["errors"])


def test_a_cleared_clip_problem_drops_its_mark_while_events_jsonl_is_missing(homes):
    stalled = {"cosmos": clip_channel(last_post=clip_iso(40 * 3600))}
    env = clip_world(homes, stalled)
    assert homes.run(side_home(homes), **env).returncode == 0
    seen = homes.tmp / "state/problems-seen.json"
    assert json.loads(seen.read_text())["clip:None:cosmos"]["first_seen"] == NOW
    clip_world(homes, {"cosmos": clip_channel()})
    (homes.tmp / CLIP_QUEUE / "events.jsonl").unlink()
    later = {**env, "FLEET_NOW": str(NOW + DAY)}
    assert homes.run(side_home(homes), **later).returncode == 0
    assert status(homes)["stalled_sources"]["clip"]["read"] is False
    assert "clip:None:cosmos" not in json.loads(seen.read_text())


def test_a_missing_daily_check_keeps_a_clip_problem_aging(homes):
    stalled = {"cosmos": clip_channel(last_post=clip_iso(40 * 3600))}
    env = clip_world(homes, stalled)
    assert homes.run(side_home(homes), **env).returncode == 0
    (homes.tmp / CLIP_QUEUE / "daily-check.json").unlink()
    later = {**env, "FLEET_NOW": str(NOW + DAY)}
    assert homes.run(side_home(homes), **later).returncode == 0
    marks = json.loads((homes.tmp / "state/problems-seen.json").read_text())
    assert marks["clip:None:cosmos"]["first_seen"] == NOW


def test_a_missing_clip_queue_directory_is_an_unread_source_not_an_error(homes):
    env = {"FLEET_NOW": str(NOW)}
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["clip_queue"] is None
    assert page["stalled_sources"]["clip"] == {
        "read": False,
        "reason": "no clip queue directory",
    }
    assert not any("clip" in e for e in page["errors"])


def test_an_empty_buffer_is_a_stalled_channel_with_a_real_zero(homes):
    chans = {"neural": clip_channel(buffer_days=0.0, buffer_waiting=0)}
    env = clip_world(homes, chans)
    page, rows = clip_rows(homes, env)
    assert rows["neural"]["count"] == 0 and rows["neural"]["buffer_days"] == 0.0
    assert rows["neural"]["oldest"] is None  # nothing waits: no age
    assert rows["neural"]["stalled"] is True
    assert rows["neural"]["stalled_reason"] == "buffer-short"
    items = {i["id"]: i for g in page["stalled"] for i in g["items"]}
    assert items["neural"]["source"] == "clip"
    assert items["neural"]["reason"] == "buffer-short"


def test_no_post_inside_the_slot_window_is_stalled_and_a_never_posted_one_too(homes):
    chans = {
        "mind": clip_channel(last_post=clip_iso(40 * 3600)),
        "vice-footage": clip_channel(last_post=None, buffer_days=0.0),
    }
    page, rows = clip_rows(homes, clip_world(homes, chans))
    assert rows["mind"]["stalled_reason"] == "no-post"
    assert rows["vice-footage"]["stalled_reason"] == "no-post"
    owners = {g["owner"]: [i["id"] for i in g["items"]] for g in page["stalled"]}
    assert sorted(owners["firstmate"]) == ["mind", "vice-footage"]


def test_a_down_egress_is_published_on_every_row(homes):
    env = clip_world(homes, {"yc": clip_channel()}, egress="pc-down")
    _, rows = clip_rows(homes, env)
    assert {r["egress"] for r in rows.values()} == {"pc-down"}
    assert rows["yc"]["stalled"] is False  # a down egress alone is not a stall


def test_the_clip_queue_is_read_only(homes):
    env = clip_world(homes, {"cosmos": clip_channel()})
    queue = homes.tmp / CLIP_QUEUE
    (queue / "cosmos/pending/a").write_text(f"u\nadded: {clip_iso(60)}\n")

    def snapshot():
        return {
            p: (p.read_bytes() if p.is_file() else None, p.stat().st_mtime_ns)
            for p in queue.rglob("*")
        }

    before = snapshot()
    clip_rows(homes, env)
    assert snapshot() == before


def test_the_scout_is_stalled_when_its_output_is_older_than_the_interval(homes):
    state = homes.tmp / "scout"
    (state / "candidates").mkdir(parents=True)
    out = state / "candidates/2027-01-01.txt"
    out.write_text("ideas\tx\n")
    env = {"FLEET_NOW": str(NOW), "FLEET_SCOUT_STATE": str(state)}
    os.utime(out, (NOW - 5 * DAY, NOW - 5 * DAY))
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    item = next(
        i for g in page["stalled"] for i in g["items"] if i["source"] == "scout"
    )
    assert item["reason"] == "no-output" and item["threshold"] == 96 * 3600
    os.utime(out, (NOW - DAY, NOW - DAY))
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert not [
        i for g in page["stalled"] for i in g["items"] if i["source"] == "scout"
    ]
    assert page["stalled_sources"]["scout"] == {"read": True, "reason": None}


def scout_days(homes, days, sent_age=2 * DAY):
    """Candidates files for `days` ({day: lines}), each announced (`.sent`)
    `sent_age` seconds before NOW; returns the scout state dir."""
    cand = homes.tmp / "scout/candidates"
    cand.mkdir(parents=True, exist_ok=True)
    for day, lines in days.items():
        (cand / f"{day}.txt").write_text("".join(f"{line}\n" for line in lines))
        sent = cand / f"{day}.sent"
        sent.write_text("")
        os.utime(sent, (NOW - sent_age, NOW - sent_age))
    return homes.tmp / "scout"


def judge_rows(page):
    return [
        i for g in page["stalled"] for i in g["items"] if i["source"] == "scout-judge"
    ]


def test_an_announced_scout_day_without_a_judge_record_is_stalled(homes):
    # Issue 736: the week of 2026-11-18..24 was fetched and announced, never judged.
    week = [f"2026-11-{d}" for d in range(18, 25)]
    state = scout_days(
        homes,
        {
            "2026-11-17": ["harness\tgh:a x y"],
            **{day: ["harness\tgh:a x y"] * 3 + ["agentic\tgh:b x y"] for day in week},
            "2026-11-25": ["harness\tgh:a x y"],
        },
    )
    judge = homes.tmp / "fm"
    (judge / "data/scout/digest").mkdir(parents=True)
    # 11-17 judged by a row, 11-25 by a digest alone.
    (judge / "data/scout/judged.tsv").write_text("2026-11-17\tgh:a\taccept\n")
    (judge / "data/scout/digest/2026-11-25.md").write_text("# digest\n")
    # A day announced less than judge_hours ago is not stalled yet; a day never
    # announced (no .sent) is the fetch's, not the judge's.
    fresh = scout_days(homes, {"2026-11-26": ["harness\tgh:a x y"]}, sent_age=3600)
    (fresh / "candidates/2026-11-27.txt").write_text("harness\tgh:a x y\n")
    env = {
        "FLEET_NOW": str(NOW),
        "FLEET_SCOUT_STATE": str(state),
        "FLEET_SCOUT_JUDGE": str(judge),
    }
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    rows = judge_rows(page)
    assert [r["id"] for r in rows] == week
    row = rows[0]
    assert row["reason"] == "not-judged" and row["threshold"] == 24 * 3600
    assert row["since"] == NOW - 2 * DAY
    assert row["lenses"] == {"agentic": 1, "harness": 3}
    assert row["title"] == "scout 2026-11-18: 4 lines not judged (agentic 1, harness 3)"
    (group,) = [g for g in page["stalled"] if any(i in g["items"] for i in rows)]
    assert group["owner"] == "firstmate"
    assert page["stalled_sources"]["scout_judge"] == {
        "read": True,
        "reason": None,
        "announced": 10,
        "open": 8,
        "oldest": 1799827200,
        # The 11-18..24 hole is older than the newest judged day (11-25): only
        # 11-26, announced an hour ago, counts.
        "lag_days": 0.04,
    }
    # The judge's row for a day clears it.
    with (judge / "data/scout/judged.tsv").open("a") as fh:
        fh.write("2026-11-18\tgh:a\tdrop\n")
    assert homes.run(side_home(homes), **env).returncode == 0
    assert [r["id"] for r in judge_rows(status(homes))] == week[1:]
    # The judge current again: no lag, while the old hole stays stalled.
    (judge / "data/scout/digest/2026-11-26.md").write_text("# digest\n")
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert [r["id"] for r in judge_rows(page)] == week[1:]
    assert page["stalled_sources"]["scout_judge"]["lag_days"] == 0


def test_a_missing_judge_record_leaves_scout_judging_unread(homes):
    state = scout_days(homes, {"2026-11-18": ["harness\tgh:a x y"]})
    judge = homes.tmp / "fm"
    judge.mkdir()
    env = {"FLEET_NOW": str(NOW), "FLEET_SCOUT_STATE": str(state)}
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert not judge_rows(page)
    assert page["stalled_sources"]["scout_judge"] == {
        "read": False,
        "reason": "FLEET_SCOUT_JUDGE is not set",
    }
    assert (
        homes.run(side_home(homes), FLEET_SCOUT_JUDGE=str(judge), **env).returncode == 0
    )
    page = status(homes)
    assert not judge_rows(page)
    assert page["stalled_sources"]["scout_judge"] == {
        "read": False,
        "reason": "no judge record in the judging home",
    }


def installed_prom(homes, *lines, age=0):
    """The release gauge's lifekit_installed.prom in the publisher's textfile dir."""
    prom = homes.tmp / "prom/lifekit_installed.prom"
    prom.write_text("".join(f"{line}\n" for line in lines))
    os.utime(prom, (NOW - age, NOW - age))
    return prom


def installed_rows(page):
    return [
        i for g in page["stalled"] for i in g["items"] if i["source"] == "installed"
    ]


def test_a_component_behind_main_for_over_a_day_is_a_stalled_source(homes):
    # Issue 689: merged code that never reached the host shows up by name.
    installed_prom(
        homes,
        "# TYPE lifekit_component_behind gauge",
        'lifekit_component_behind{component="fleet-publisher"} 1',
        f'lifekit_component_behind_since_seconds{{component="fleet-publisher"}} {NOW - 2 * DAY}',
        'lifekit_component_behind{component="learnclaw-morning"} 1',
        f'lifekit_component_behind_since_seconds{{component="learnclaw-morning"}} {NOW - 3600}',
        'lifekit_component_behind{component="scout"} 0',
        'lifekit_component_behind{component="learnharness-sync"} -1',
    )
    assert homes.run(side_home(homes)).returncode == 0
    page = status(homes)
    (row,) = installed_rows(page)
    assert row["id"] == row["title"] == "fleet-publisher"
    assert row["reason"] == "behind-main" and row["since"] == NOW - 2 * DAY
    assert row["threshold"] == 24 * 3600
    (group,) = [g for g in page["stalled"] if row in g["items"]]
    assert group["owner"] == "ops"
    assert page["stalled_sources"]["installed"] == {
        "read": True,
        "reason": None,
        "open": 3,
        "oldest": 1799827200,
    }
    labels = [p["label"] for p in page["problems"]["shown"]]
    assert "fleet-publisher behind main" in labels


def test_an_unstamped_component_is_a_row_once_its_clock_passes_the_threshold(homes):
    # A component no installer has stamped has no commit to age: the first run
    # that sees it starts a clock, and it is a row after behind_hours.
    marks = homes.tmp / "state/installed-unstamped.json"

    def seen(now):
        installed_prom(
            homes,
            'lifekit_component_behind{component="fleet-publisher"} 0',
            'lifekit_component_behind{component="scout"} 1',
            f'lifekit_component_behind_since_seconds{{component="scout"}} {now - 3600}',
            'lifekit_component_behind{component="doc-door"} -1',
            age=NOW - now,
        )
        assert homes.run(side_home(homes), FLEET_NOW=str(now)).returncode == 0
        return status(homes)

    page = seen(NOW)  # first sight: the clock starts, no row yet
    assert not installed_rows(page)
    assert json.loads(marks.read_text()) == {"doc-door": NOW}
    assert page["stalled_sources"]["installed"]["open"] == 2
    page = seen(NOW + 25 * 3600)  # past 24h: unstamped is a row, stamped is not
    (row,) = installed_rows(page)
    assert row["id"] == "doc-door" and row["reason"] == "unstamped"
    assert row["since"] == NOW and row["threshold"] == 24 * 3600
    labels = [p["label"] for p in page["problems"]["shown"]]
    assert "doc-door never installed" in labels
    installed_prom(
        homes,
        'lifekit_component_behind{component="doc-door"} 0',
        age=-26 * 3600,
    )
    assert homes.run(side_home(homes), FLEET_NOW=str(NOW + 26 * 3600)).returncode == 0
    assert not installed_rows(status(homes))
    assert json.loads(marks.read_text()) == {}


def test_a_stale_or_missing_installed_gauge_is_unread_not_current(homes):
    assert homes.run(side_home(homes)).returncode == 0
    assert status(homes)["stalled_sources"]["installed"]["read"] is False
    installed_prom(
        homes,
        'lifekit_component_behind{component="fleet-publisher"} 1',
        f'lifekit_component_behind_since_seconds{{component="fleet-publisher"}} {NOW - 2 * DAY}',
        age=2 * 3600,
    )
    assert homes.run(side_home(homes)).returncode == 0
    page = status(homes)
    assert not installed_rows(page)
    assert page["stalled_sources"]["installed"] == {
        "read": False,
        "reason": "installed-commit gauge is stale",
    }


def deploy_state(homes, state, steps=(), at=NOW - 2 * 3600):
    path = homes.tmp / "deploy-state.json"
    path.write_text(
        json.dumps(
            {
                "state": state,
                "commit": "abc1234",
                "at": at,
                "steps": list(steps),
                "failures": [],
            }
        )
    )
    return {"FLEET_DEPLOY_STATE": str(path)}


def deploy_rows(page):
    return [i for g in page["stalled"] for i in g["items"] if i["source"] == "deploy"]


HOST_STEPS = [
    {
        "component": "host-gauges",
        "why": "behind",
        "kind": "host",
        "command": "sudo bash /srv/lifekit-stack/scripts/release-gauge/install-release-gauge.sh",
    },
    {
        "component": "fleet-publisher",
        "why": "behind",
        "kind": "host",
        "command": "sudo bash x",
    },
    {"component": "doc-door", "why": "behind", "kind": "deploy", "command": "bash y"},
]


def test_a_deploy_waiting_on_a_host_step_is_a_stalled_row_not_a_failure(homes):
    # Issue 844: everything the deploy owns passed; a root installer is left,
    # and (issue 845) a no-root one that did not complete in that deploy.
    env = deploy_state(homes, "needs-host-step", HOST_STEPS)
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    (row,) = deploy_rows(page)
    assert row["id"] == "needs-host-step" and row["reason"] == "needs-host-step"
    assert row["title"] == "deploy: doc-door, fleet-publisher, host-gauges"
    assert row["since"] == NOW - 2 * 3600 and row["threshold"] == 3600
    (group,) = [g for g in page["stalled"] if row in g["items"]]
    assert group["owner"] == "ops"
    assert page["stalled_sources"]["deploy"] == {
        "read": True,
        "reason": None,
        "state": "needs-host-step",
    }
    labels = [p["label"] for p in page["problems"]["shown"]]
    assert "deploy: doc-door, fleet-publisher, host-gauges needs host step" in labels


def test_a_failed_deploy_is_its_own_stalled_reason(homes):
    env = deploy_state(homes, "failed")
    assert homes.run(side_home(homes), **env).returncode == 0
    (row,) = deploy_rows(status(homes))
    assert row["reason"] == "deploy-failed" and row["title"] == "last deploy"


def test_an_ok_or_fresh_deploy_state_has_no_row(homes):
    ok = deploy_state(homes, "ok")
    assert homes.run(side_home(homes), **ok).returncode == 0
    page = status(homes)
    assert not deploy_rows(page)
    assert page["stalled_sources"]["deploy"]["state"] == "ok"
    fresh = deploy_state(homes, "needs-host-step", HOST_STEPS, at=NOW - 60)
    assert homes.run(side_home(homes), **fresh).returncode == 0
    assert not deploy_rows(status(homes))


def test_an_unset_or_unreadable_deploy_state_is_unread_not_ok(homes):
    assert homes.run(side_home(homes)).returncode == 0
    assert status(homes)["stalled_sources"]["deploy"] == {
        "read": False,
        "reason": "FLEET_DEPLOY_STATE is not set",
    }
    env = deploy_state(homes, "needs-host-step", HOST_STEPS)
    Path(env["FLEET_DEPLOY_STATE"]).write_text('{"state": "weird", "at": 1}')
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert not deploy_rows(page)
    assert page["stalled_sources"]["deploy"] == {
        "read": False,
        "reason": "deploy state unreadable",
    }


def synced_at(homes, at=None, text=None):
    """learnharness-sync's stamp (issue 691), `date -u +%Y-%m-%dT%H:%M:%SZ`."""
    path = homes.tmp / ".synced-at"
    if text is None and at is not None:
        text = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)) + "\n"
    if isinstance(text, bytes):
        path.write_bytes(text)
    elif text is not None:
        path.write_text(text)
    return {"FLEET_LEARNHARNESS_SYNCED": str(path)}


def learnharness_rows(page):
    return [
        i for g in page["stalled"] for i in g["items"] if i["source"] == "learnharness"
    ]


def test_a_learnharness_copy_not_synced_past_its_threshold_is_one_stalled_row(homes):
    # Issue 691: the PC off keeps the copy as it was; .synced-at says since when.
    at = NOW - 49 * 3600
    env = synced_at(homes, at)
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    (row,) = learnharness_rows(page)
    assert row["id"] == "learnharness" and row["reason"] == "not-synced"
    assert row["title"] == "LearnHarness record"
    assert row["since"] == at and row["threshold"] == 48 * 3600
    (group,) = [g for g in page["stalled"] if row in g["items"]]
    assert group["owner"] == "ops"
    # A record, not an item store: no envelope fields on the row.
    assert not {"kind", "stage", "store", "state"} & row.keys()
    assert page["stalled_sources"]["learnharness"] == {
        "read": True,
        "reason": None,
        "synced_at": at,
    }
    labels = [p["label"] for p in page["problems"]["shown"]]
    assert "LearnHarness record not synced" in labels


def test_a_fresh_learnharness_stamp_has_no_row(homes):
    env = synced_at(homes, NOW - 600)
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert not learnharness_rows(page)
    assert page["stalled_sources"]["learnharness"]["read"] is True


@pytest.mark.parametrize(
    "text, reason",
    [
        (None, "learnharness never synced (no .synced-at)"),
        ("yesterday\n", "learnharness .synced-at unreadable"),
        ("2026-12-07T07:10:03+01:00\n", "learnharness .synced-at unreadable"),
        (b"\xff\xfe", "learnharness .synced-at unreadable"),
    ],
)
def test_an_absent_or_odd_learnharness_stamp_is_unread_not_fresh(homes, text, reason):
    env = synced_at(homes, text=text)
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert not learnharness_rows(page)
    assert page["stalled_sources"]["learnharness"] == {"read": False, "reason": reason}


def test_an_unset_learnharness_stamp_is_unread(homes):
    assert homes.run(side_home(homes)).returncode == 0
    assert status(homes)["stalled_sources"]["learnharness"] == {
        "read": False,
        "reason": "FLEET_LEARNHARNESS_SYNCED is not set",
    }


def test_an_unset_scout_or_an_absent_clip_queue_is_said_not_guessed(homes):
    assert homes.run(side_home(homes), FLEET_NOW=str(NOW)).returncode == 0
    page = status(homes)
    assert page["clip_queue"] is None
    assert page["stalled_sources"]["clip"]["read"] is False
    assert page["stalled_sources"]["scout"]["read"] is False


def test_a_held_fleet_task_left_unfiled_is_stalled_after_a_day(homes):
    held = homes.tmp / "held.json"
    held.write_text(
        json.dumps(
            [
                {
                    "id": "2026-11-25:aaa",
                    "note": "2026-11-25.md",
                    "title": "for firstmate: share the coach context",
                    "since": NOW - 25 * 3600,
                },
                {
                    "id": "2026-11-26:bbb",
                    "note": "2026-11-26.md",
                    "title": "for devclaw: fix the backup job",
                    "since": NOW - 3600,
                },
                {"id": "no-since"},
            ]
        )
    )
    env = {"FLEET_NOW": str(NOW), "FLEET_KIT_HELD_CMD": f"cat {held}"}
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    rows = [i for g in page["stalled"] for i in g["items"] if i["source"] == "held"]
    assert [r["id"] for r in rows] == ["2026-11-25:aaa"]
    assert rows[0]["reason"] == "not-filed"
    assert rows[0]["threshold"] == 24 * 3600
    assert rows[0]["since"] == NOW - 25 * 3600
    group = next(g for g in page["stalled"] if g["owner"] == "firstmate")
    assert "2026-11-25:aaa" in [i["id"] for i in group["items"]]
    assert page["stalled_sources"]["kit_held"] == {
        "read": True,
        "reason": None,
        "open": 2,
        "oldest": 1799910000,
    }


def test_unset_or_unreadable_held_items_are_said_not_guessed(homes):
    assert homes.run(side_home(homes), FLEET_NOW=str(NOW)).returncode == 0
    assert status(homes)["stalled_sources"]["kit_held"]["read"] is False
    bad = homes.tmp / "bad.json"
    bad.write_text("not json")
    assert (
        homes.run(
            side_home(homes), FLEET_NOW=str(NOW), FLEET_KIT_HELD_CMD=f"cat {bad}"
        ).returncode
        == 0
    )
    page = status(homes)
    assert page["stalled_sources"]["kit_held"]["read"] is False
    assert any("held items unreadable" in e for e in page["errors"])


# --- fm-inbox notes stall unacknowledged (issue 735) -----------------------------


def inbox_note(home, note_id, at, source="text", body="a private body"):
    inbox = home / "state/inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))
    (inbox / f"{note_id}.note").write_text(
        f"id={note_id}\nat={iso}\nsource={source}\nannounce_marker=1\n--\n{body}\n"
    )


def note_rows(page):
    return [i for g in page["stalled"] for i in g["items"] if i["source"] == "note"]


def test_an_empty_inbox_is_read_with_no_notes(homes):
    home = side_home(homes)
    inbox_note(home, "old-handled", NOW - 9 * DAY)
    (home / "state/inbox/handled").mkdir()
    (home / "state/inbox/old-handled.note").rename(
        home / "state/inbox/handled/old-handled.note"
    )
    assert homes.run(home).returncode == 0
    page = status(homes)
    assert not note_rows(page)
    assert page["stalled_sources"]["inbox"] == {
        "read": True,
        "reason": None,
        "open": 0,
        "oldest": None,
        "stalled": 0,
        "oldest_stalled": None,
    }


def test_an_aged_note_is_stalled_under_firstmate_and_a_fresh_one_is_counted(homes):
    home = side_home(homes)
    inbox_note(home, "1-aged", NOW - 3 * DAY, source="alert")
    inbox_note(home, "2-fresh", NOW - 3600)
    assert homes.run(home).returncode == 0
    page = status(homes)
    rows = note_rows(page)
    assert [r["id"] for r in rows] == ["1-aged"]
    row = rows[0]
    assert row["home_id"] == "fm-vps"
    assert row["reason"] == "unacknowledged"
    assert row["since"] == NOW - 3 * DAY
    assert row["threshold"] == 48 * 3600
    assert row["title"] == "fm-inbox note from alert"
    assert "private body" not in json.dumps(page)
    group = next(g for g in page["stalled"] if g["owner"] == "firstmate")
    assert "1-aged" in [i["id"] for i in group["items"]]
    assert page["stalled_sources"]["inbox"] == {
        "read": True,
        "reason": None,
        "open": 2,
        "oldest": NOW - 3 * DAY,
        "stalled": 1,
        "oldest_stalled": NOW - 3 * DAY,
    }


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 directory")
def test_an_unreadable_inbox_is_said_not_read_as_empty(homes):
    # README: an unreadable inbox adds an errors[] line and leaves the source
    # read: false. Reading it as empty would hide every aged note.
    home = side_home(homes)
    inbox_note(home, "1-aged", NOW - 3 * DAY)
    inbox = home / "state/inbox"
    inbox.chmod(0o000)
    try:
        assert homes.run(home).returncode == 0
    finally:
        inbox.chmod(0o755)
    page = status(homes)
    assert not note_rows(page)
    assert page["stalled_sources"]["inbox"]["read"] is False
    assert "fm-vps" in page["stalled_sources"]["inbox"]["reason"]
    assert any("fm-inbox unreadable" in e for e in page["errors"])


def test_no_inbox_threshold_leaves_the_inbox_unread(homes):
    home = side_home(homes)
    inbox_note(home, "1-aged", NOW - 3 * DAY)
    cfg = json.loads((DIR / "fleet-stalled.json").read_text())
    del cfg["inbox"]
    path = homes.tmp / "stalled.json"
    path.write_text(json.dumps(cfg))
    assert homes.run(home, FLEET_STALLED_CONFIG=str(path)).returncode == 0
    page = status(homes)
    assert not note_rows(page)
    assert page["stalled_sources"]["inbox"]["read"] is False


# --- OpenClaw cron jobs stall when failing or late (issue 738) ------------------


def cron_cache(homes, jobs, read=NOW - 60):
    state = homes.tmp / "state"
    state.mkdir(exist_ok=True)
    (state / "scheduled-gateway.json").write_text(
        json.dumps({"cron": jobs, "cron_read_epoch": read})
    )


def cron_job(name, agent="ops", **fields):
    return {
        "name": name,
        "agent": agent,
        "enabled": True,
        "next": NOW + 3600,
        "last": NOW - 3600,
        "result": "ok",
        "failures": 0,
        **fields,
    }


def cron_rows(page):
    return {
        i["id"]: i for g in page["stalled"] for i in g["items"] if i["source"] == "cron"
    }


def test_an_ok_cron_job_is_not_stalled_and_is_counted(homes):
    home = side_home(homes)
    cron_cache(homes, [cron_job("ok-job"), cron_job("off", enabled=False, next=1)])
    assert homes.run(home).returncode == 0
    page = status(homes)
    assert not cron_rows(page)
    assert page["stalled_sources"]["cron"] == {"read": True, "reason": None, "open": 2}


def test_a_cron_job_failing_twice_in_a_row_is_stalled_under_its_agent(homes):
    home = side_home(homes)
    cron_cache(
        homes,
        [
            cron_job("flaky", agent="finance", result="error", failures=2),
            cron_job("once", result="error", failures=1),
            cron_job("legacy", result="error", failures=None),
            cron_job("recovered", result="ok", failures=3),
        ],
    )
    assert homes.run(home).returncode == 0
    page = status(homes)
    rows = cron_rows(page)
    assert list(rows) == ["finance:flaky"]
    row = rows["finance:flaky"]
    assert row["reason"] == "run-failed"
    assert row["since"] == NOW - 3600
    group = next(g for g in page["stalled"] if g["owner"] == "finance")
    assert row in group["items"]


def test_a_cron_job_past_its_next_run_by_the_threshold_is_stalled(homes):
    home = side_home(homes)
    cron_cache(
        homes,
        [
            cron_job("late", agent="kit", next=NOW - 7 * 3600),
            cron_job("a-little-late", next=NOW - 3600),
        ],
    )
    assert homes.run(home).returncode == 0
    rows = cron_rows(status(homes))
    assert list(rows) == ["kit:late"]
    assert rows["kit:late"]["reason"] == "run-late"
    assert rows["kit:late"]["since"] == NOW - 7 * 3600
    assert rows["kit:late"]["threshold"] == 6 * 3600
    # kit is no configured owner: the cron block's owner takes it
    group = next(g for g in status(homes)["stalled"] if g["owner"] == "ops")
    assert "kit:late" in [i["id"] for i in group["items"]]


def declared_cron(homes, *rows):
    manifest = homes.tmp / "manifest.json"
    manifest.write_text(json.dumps({"cron": list(rows)}))
    return manifest


def test_a_declared_cron_job_the_gateway_lacks_is_stalled_under_its_agent(homes):
    home = side_home(homes)
    manifest = declared_cron(
        homes,
        {"name": "present", "script": "scripts/a.sh", "agent": "ops"},
        {"name": "gone", "script": "scripts/b.sh", "agent": "finance"},
        {"name": "orphan", "script": "scripts/c.sh", "agent": None},
    )
    cron_cache(homes, [cron_job("present"), cron_job("undeclared")])
    assert homes.run(home, FLEET_SCHEDULED_MANIFEST=str(manifest)).returncode == 0
    page = status(homes)
    rows = cron_rows(page)
    assert sorted(rows) == ["finance:gone", "orphan"]
    row = rows["finance:gone"]
    assert row["reason"] == "run-missing"
    assert row["since"] == int(manifest.stat().st_mtime)
    group = next(g for g in page["stalled"] if g["owner"] == "finance")
    assert row in group["items"]
    # no agent: the cron block's owner
    ops = next(g for g in page["stalled"] if g["owner"] == "ops")
    assert rows["orphan"] in ops["items"]
    assert page["stalled_sources"]["cron"]["read"] is True


def test_a_stale_or_missing_cron_cache_leaves_the_source_unread(homes):
    home = side_home(homes)
    assert homes.run(home).returncode == 0
    assert status(homes)["stalled_sources"]["cron"]["read"] is False
    cron_cache(homes, [cron_job("late", next=NOW - 9 * 3600)], read=NOW - 3 * 3600)
    assert homes.run(home).returncode == 0
    page = status(homes)
    assert not cron_rows(page)
    assert page["stalled_sources"]["cron"]["read"] is False


# --- the intake-door and ops-door spools stall when their oldest item waits (issue 744)


def spool_rows(page, source):
    return [i for g in page["stalled"] for i in g["items"] if i["source"] == source]


def intake_spool_cmd(homes, pending, oldest_epoch, oldest):
    doc = {
        "schema": "intake-spool-count.v1",
        "pending": pending,
        "oldest_epoch": oldest_epoch,
        "oldest": oldest,
    }
    stub(homes.tmp / "spool", f"echo '{json.dumps(doc)}'\n")
    return {"FLEET_INTAKE_SPOOL_CMD": str(homes.tmp / "spool")}


def test_an_intake_hand_off_past_its_hours_is_a_stalled_row_with_its_failures(homes):
    since = NOW - 7 * 3600
    env = intake_spool_cmd(
        homes,
        3,
        since,
        {
            "key": "hand-off-a1",
            "project": "lifekit-stack",
            "attempts": 41,
            "last_reason": "unknown project",
        },
    )
    env.update(intake_index_env(homes))  # idea:capture is read only with both stores
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    (row,) = spool_rows(page, "intake-spool")
    assert row["id"] == "hand-off-a1"
    assert row["title"] == "intake hand-off for lifekit-stack"
    assert row["reason"] == "spool-aged"
    assert row["since"] == since and row["threshold"] == 6 * 3600
    assert (row["attempts"], row["last_reason"]) == (41, "unknown project")
    assert (row["kind"], row["stage"], row["store"], row["state"]) == (
        "idea",
        "capture",
        "intake-door",
        "spooled",
    )
    assert row["pending"] == 3
    (group,) = [g for g in page["stalled"] if row in g["items"]]
    assert group["owner"] == "ops"
    assert page["intake_spool"] == {"pending": 3, "oldest_epoch": since}
    assert page["stalled_sources"]["intake_spool"] == {
        "read": True,
        "reason": None,
        "open": 3,
        "oldest": since,
    }
    idea = pipeline_by_id(page)["idea:capture"]
    assert idea["read"] is True and idea["count"] == 3
    assert idea["threshold_s"] == 6 * 3600 and idea["stalled"] == 1
    # the spool is ops's, the index firstmate's: no single owner for the row
    assert idea["owner"] is None
    assert sorted(idea["stores"]) == ["intake-index", "intake-spool"]
    labels = [p["label"] for p in page["problems"]["shown"]]
    assert "intake hand-off for lifekit-stack held in spool" in labels


def test_an_intake_hand_off_inside_its_hours_or_an_empty_spool_has_no_row(homes):
    fresh = intake_spool_cmd(
        homes, 1, NOW - 5 * 3600, {"key": "k", "project": "x", "attempts": 0}
    )
    assert homes.run(side_home(homes), **fresh).returncode == 0
    page = status(homes)
    assert not spool_rows(page, "intake-spool")
    assert page["stalled_sources"]["intake_spool"]["open"] == 1
    empty = intake_spool_cmd(homes, 0, None, None)
    assert homes.run(side_home(homes), **empty).returncode == 0
    page = status(homes)
    assert not spool_rows(page, "intake-spool")
    assert page["intake_spool"] == {"pending": 0, "oldest_epoch": None}


def test_a_count_without_the_oldest_items_fields_still_stalls_without_them(homes):
    # An older reader (`spool.mjs count`) prints no `oldest`: the row stays, bare.
    env = intake_spool_cmd(homes, 2, NOW - 9 * 3600, None)
    assert homes.run(side_home(homes), **env).returncode == 0
    (row,) = spool_rows(status(homes), "intake-spool")
    assert row["title"] == "intake" and row["attempts"] is None
    assert row["last_reason"] is None and row["id"] == f"oldest-{NOW - 9 * 3600}"


def test_an_unread_intake_spool_is_unread_not_empty(homes):
    assert homes.run(side_home(homes)).returncode == 0
    page = status(homes)
    assert page["stalled_sources"]["intake_spool"]["read"] is False
    assert not spool_rows(page, "intake-spool")
    stub(homes.tmp / "junk", "echo '{\"pending\": 1}'\n")
    env = {"FLEET_INTAKE_SPOOL_CMD": str(homes.tmp / "junk")}
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["stalled_sources"]["intake_spool"]["read"] is False
    assert page["errors"] == ["intake spool unreadable (ValueError)"]


# --- The intake index is a queue: capture, evaluate and shape rows (issue 740) ---

INTAKE_HEADER = (
    "| date | kind | origin | category | source | title | gist | verdict | reason "
    "| project | recheck | next step or why | rubric | report |\n"
    "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
)


def day(offset_days):
    """The UTC date `offset_days` before the tests' NOW, as the index writes it."""
    return time.strftime("%Y-%m-%d", time.gmtime(NOW - offset_days * DAY))


def index_row(date, source, verdict, recheck="", status=None, ref="", **cells):
    fields = [
        date,
        "video",
        "feed",
        "tooling",
        source,
        cells.get("title", f"Title of {source}"),
        "gist",
        verdict,
        "reason",
        "-",
        recheck,
        "next step",
        cells.get("rubric", "r1"),
        "-",
    ]
    if status is not None:
        fields += [status, ref]
    return "| " + " | ".join(fields) + " |\n"


def intake_index_env(homes, *rows):
    path = homes.tmp / "index.md"
    path.write_text("# Intake index\n\n" + INTAKE_HEADER + "".join(rows))
    return {"FLEET_NOW": str(NOW), "FLEET_INTAKE_INDEX": str(path)}


def index_rows(page):
    return {r["id"]: r for r in spool_rows(page, "intake-index")}


def test_the_index_rows_are_items_of_kind_idea_at_capture_evaluate_and_shape(homes):
    env = intake_index_env(
        homes,
        index_row(day(1), "https://v/new", "", title="Just captured"),
        index_row(day(30), "https://v/park", "park", recheck=day(-10)),
        index_row(day(3), "https://v/accept", "accept"),
        index_row(day(3), "https://v/adopt", "adopt"),
    )
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["item_sources"]["intake_index"] == {"read": True, "reason": None}
    items = {i["id"]: i for i in page["items"] if i["source"] == "intake-index"}
    assert set(items) == {
        "intake-index:https://v/new@r1",
        "intake-index:https://v/park@r1",
        "intake-index:https://v/accept@r1",
        "intake-index:https://v/adopt@r1",
    }
    new = items["intake-index:https://v/new@r1"]
    assert (new["kind"], new["stage"], new["store"], new["state"]) == (
        "idea",
        "Capture",
        "intake-index",
        "submitted",
    )
    assert new["title"] == "Just captured" and new["owner"] == "firstmate"
    assert new["since"] == NOW - DAY - 8 * 3600  # the row's date, midnight UTC
    stages = {i["id"].split("/")[-1]: i["stage"] for i in items.values()}
    assert stages == {
        "new@r1": "Capture",
        "park@r1": "Evaluate",
        "accept@r1": "Shape",
        "adopt@r1": "Shape",
    }
    assert {i["native_state"] for i in items.values()} == {
        "captured",
        "parked",
        "accepted",
    }
    assert page["errors"] == []


def test_a_row_with_a_status_a_drop_or_an_older_judging_is_not_an_open_item(homes):
    env = intake_index_env(
        homes,
        index_row(day(20), "https://v/shaping", "accept", status="shaping", ref="x"),
        index_row(day(20), "https://v/handed", "adopt", status="handed-off", ref="u"),
        index_row(day(20), "https://v/dropped", "accept", status="dropped"),
        index_row(day(20), "https://v/drop", "drop"),
        index_row(day(20), "https://v/again", "park", recheck=day(5)),
        index_row(day(2), "https://v/again", "accept"),
    )
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    ids = [i["id"] for i in page["items"] if i["source"] == "intake-index"]
    assert ids == ["intake-index:https://v/again@r1"]
    (item,) = [i for i in page["items"] if i["source"] == "intake-index"]
    assert item["stage"] == "Shape"  # the newest row of a source is the one that counts
    assert not spool_rows(page, "intake-index") or all(
        r["id"] == "https://v/again@r1" for r in spool_rows(page, "intake-index")
    )


def test_the_three_rules_mark_a_pending_a_due_recheck_and_an_unshaped_row(homes):
    env = intake_index_env(
        homes,
        index_row(day(5), "https://v/pending", "", title="Never judged"),
        index_row(day(1), "https://v/fresh", ""),  # under 48h: not stalled
        index_row(day(40), "https://v/due", "park", recheck=day(2)),
        index_row(day(40), "https://v/later", "park", recheck=day(-9)),
        index_row(day(60), "https://v/orphan", "accept"),
        index_row(day(1), "https://v/soon", "adopt"),
    )
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    rows = index_rows(page)
    assert set(rows) == {
        "https://v/pending@r1",
        "https://v/due@r1",
        "https://v/orphan@r1",
    }
    pending, due, orphan = (
        rows["https://v/pending@r1"],
        rows["https://v/due@r1"],
        rows["https://v/orphan@r1"],
    )
    assert pending["reason"] == "evaluate-pending" and pending["stage"] == "capture"
    assert pending["since"] == NOW - 5 * DAY - 8 * 3600
    assert pending["threshold"] == 48 * 3600
    assert due["reason"] == "recheck-due" and due["stage"] == "evaluate"
    assert due["since"] == NOW - 2 * DAY - 8 * 3600  # from the recheck date
    assert due["threshold"] == 0
    assert orphan["reason"] == "not-shaped" and orphan["stage"] == "shape"
    assert orphan["since"] == NOW - 60 * DAY - 8 * 3600
    for row in rows.values():
        assert (row["kind"], row["store"], row["source"]) == (
            "idea",
            "intake-index",
            "intake-index",
        )
    assert due["state"] == "parked" and orphan["state"] == "accepted"
    (group,) = [g for g in page["stalled"] if pending in g["items"]]
    assert group["owner"] == "firstmate"
    src = page["stalled_sources"]["intake"]
    assert src["read"] is True and src["open"] == 6
    assert src["stages"]["capture"]["open"] == 2
    assert src["stages"]["evaluate"]["open"] == 2
    assert src["stages"]["shape"]["open"] == 2
    labels = [p["label"] for p in page["problems"]["shown"]]
    assert "Never judged waiting to be evaluated" in labels


def test_an_accepted_row_older_than_the_shaper_cutoff_still_stalls_without_a_status(
    homes,
):
    # The shaper opens only rows dated on or after `.shape-since`; the earlier
    # accept/adopt rows never get a status, and this rule is how they show.
    env = intake_index_env(homes, index_row(day(45), "https://v/early", "adopt"))
    assert homes.run(side_home(homes), **env).returncode == 0
    (row,) = spool_rows(status(homes), "intake-index")
    assert row["reason"] == "not-shaped"


def test_the_index_rows_are_pipeline_rows_by_kind_and_stage_with_their_threshold(
    homes,
):
    env = intake_index_env(
        homes,
        index_row(day(5), "https://v/pending", ""),
        index_row(day(40), "https://v/due", "park", recheck=day(2)),
        index_row(day(60), "https://v/orphan", "accept"),
        index_row(day(1), "https://v/soon", "accept"),
    )
    assert homes.run(side_home(homes), **env).returncode == 0
    got = pipeline_by_id(status(homes))
    shape = got["idea:shape"]
    assert shape["read"] is True and shape["count"] == 2 and shape["stalled"] == 1
    assert shape["threshold_s"] == 48 * 3600 and shape["owner"] == "firstmate"
    assert shape["stores"] == ["intake-index"]
    evaluate = got["idea:evaluate"]
    assert evaluate["read"] is True and evaluate["count"] == 1
    assert evaluate["stalled"] == 1 and evaluate["threshold_s"] == 0
    assert "intake-index" in evaluate["stores"]
    capture = got["idea:capture"]
    assert "intake-index" in capture["stores"]


def test_an_unset_or_unreadable_index_is_unread_never_empty(homes):
    assert homes.run(side_home(homes), FLEET_NOW=str(NOW)).returncode == 0
    page = status(homes)
    assert page["stalled_sources"]["intake"]["read"] is False
    assert page["item_sources"]["intake_index"]["read"] is False
    assert pipeline_by_id(page)["idea:shape"]["read"] is False
    assert not spool_rows(page, "intake-index")
    env = {"FLEET_NOW": str(NOW), "FLEET_INTAKE_INDEX": str(homes.tmp / "gone.md")}
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["stalled_sources"]["intake"]["read"] is False
    assert page["errors"] == ["intake index unreadable (FileNotFoundError)"]
    assert pipeline_by_id(page)["idea:evaluate"]["read"] is False


def test_an_index_row_of_an_unknown_width_leaves_the_index_unread(homes):
    env = intake_index_env(homes, index_row(day(60), "https://v/a", "accept"))
    path = Path(env["FLEET_INTAKE_INDEX"])
    path.write_text(path.read_text() + "| a | b | c |\n")
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["stalled_sources"]["intake"]["read"] is False
    assert not spool_rows(page, "intake-index")
    assert page["errors"] == ["intake index has a row of an unknown width: not read"]


def test_an_empty_index_is_read_with_nothing_open(homes):
    env = intake_index_env(homes)
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    src = page["stalled_sources"]["intake"]
    assert src["read"] is True and src["open"] == 0 and src["oldest"] is None
    assert not spool_rows(page, "intake-index")
    assert pipeline_by_id(page)["idea:shape"]["count"] == 0


def test_the_intake_thresholds_are_keyed_by_kind_and_stage_and_follow_the_config(
    homes,
):
    cfg = json.loads((DIR / "fleet-stalled.json").read_text())
    assert cfg["intake"]["idea"] == {
        "capture": {"hours": 48},
        "evaluate": {"recheck_grace_hours": 0},
        "shape": {"hours": 48},
    }
    env = intake_index_env(
        homes,
        index_row(day(5), "https://v/pending", ""),
        index_row(day(40), "https://v/due", "park", recheck=day(2)),
        index_row(day(3), "https://v/orphan", "accept"),
    )
    cfg["intake"]["idea"]["capture"]["hours"] = 24 * 30
    cfg["intake"]["idea"]["evaluate"]["recheck_grace_hours"] = 24 * 10
    del cfg["intake"]["idea"]["shape"]
    path = homes.tmp / "stalled.json"
    path.write_text(json.dumps(cfg))
    env["FLEET_STALLED_CONFIG"] = str(path)
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert not spool_rows(page, "intake-index")  # none of the three is over its rule
    got = pipeline_by_id(page)
    assert got["idea:shape"]["count"] == 1 and got["idea:shape"]["threshold_s"] is None
    assert got["idea:shape"]["stalled"] is None  # no rule, so nothing is counted


def test_no_intake_block_leaves_the_index_unread(homes):
    cfg = json.loads((DIR / "fleet-stalled.json").read_text())
    del cfg["intake"]
    path = homes.tmp / "stalled.json"
    path.write_text(json.dumps(cfg))
    env = intake_index_env(homes, index_row(day(60), "https://v/a", "accept"))
    env["FLEET_STALLED_CONFIG"] = str(path)
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["stalled_sources"]["intake"]["read"] is False
    assert not spool_rows(page, "intake-index")


@pytest.mark.parametrize(
    "block",
    [
        {"owner": "nobody"},
        {"idea": {"capture": {"hours": 0}}},
        {"idea": {"capture": {"hours": "48"}}},
        {"idea": {"evaluate": {"recheck_grace_hours": -1}}},
        {"idea": {"shape": {"days": 2}}},
        {"idea": {"build": {"hours": 2}}},
        {"intake-index": {"capture": {"hours": 2}}},  # keyed by store: refused
    ],
)
def test_a_malformed_intake_block_marks_nothing(homes, block):
    cfg = json.loads((DIR / "fleet-stalled.json").read_text())
    cfg["intake"] = {"owner": "firstmate", **block}
    path = homes.tmp / "stalled.json"
    path.write_text(json.dumps(cfg))
    env = intake_index_env(homes, index_row(day(60), "https://v/a", "accept"))
    env["FLEET_STALLED_CONFIG"] = str(path)
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["stalled"] is None and page["stalled_sources"] is None
    assert page["errors"]


def door_spool_file(spool, name, epoch_ms, **fields):
    """One spooled occurrence as door.js writes it."""
    doc = {
        "schema": "intake-spool.v1",
        "key": name.split("-")[1],
        "spooled_at": epoch_ms,
        "attempts": 0,
        "last_reason": "devclaw unreachable",
        "item": {"project": "lifekit-stack", "title": "t"},
        **fields,
    }
    (spool / name).write_text(json.dumps(doc) + "\n")


def run_reader(spool, tmp_path):
    spec = importlib.util.spec_from_file_location(
        "fleet_status", DIR / "fleet_status.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    script = tmp_path / "reader.py"
    script.write_text(mod.SPOOL_READER)
    out = subprocess.run(
        ["python3", str(script)],
        env={**os.environ, "INTAKE_DOOR_SPOOL": str(spool)},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return json.loads(out)


def test_the_gateway_reader_names_the_oldest_hand_off_and_matches_spool_count(tmp_path):
    spool = tmp_path / "intake-spool"
    spool.mkdir()
    door_spool_file(spool, "01799990000000-bbbb-1.json", 1_799_990_000_000)
    door_spool_file(
        spool,
        "01799900000000-aaaa-2.json",
        1_799_900_000_000,
        attempts=12,
        last_reason="project not known",
    )
    (spool / "01799800000000-cccc-3.json").write_text("{not json")  # unreadable
    (spool / ".retry.lock").mkdir()
    (spool / ".01799700000000-dddd-4.json.tmp").write_text("{}")
    got = run_reader(spool, tmp_path)
    assert got["schema"] == "intake-spool-count.v1" and got["pending"] == 3
    # the unreadable file is pending too, its age from its name: it is the oldest
    assert got["oldest_epoch"] == 1_799_800_000
    assert got["oldest"]["attempts"] is None and got["oldest"]["key"] == "cccc"
    (spool / "01799800000000-cccc-3.json").unlink()
    got = run_reader(spool, tmp_path)
    assert got["oldest_epoch"] == 1_799_900_000
    assert got["oldest"] == {
        "key": "aaaa",
        "project": "lifekit-stack",
        "attempts": 12,
        "last_reason": "project not known",
    }
    if shutil.which("node"):  # the door's own count agrees on pending and age
        door = REPO / "compose/openclaw-gateway/plugins/intake-door/spool.mjs"
        count = json.loads(
            subprocess.run(
                ["node", str(door), "count"],
                env={**os.environ, "INTAKE_DOOR_SPOOL": str(spool)},
                capture_output=True,
                text=True,
                check=True,
            ).stdout
        )
        assert (count["pending"], count["oldest_epoch"]) == (
            got["pending"],
            got["oldest_epoch"],
        )
    empty = tmp_path / "none"
    got = run_reader(empty, tmp_path)
    assert (got["pending"], got["oldest_epoch"], got["oldest"]) == (0, None, None)


def ops_spool_dir(homes, files=()):
    """An ops-door escalation spool: (name, age in seconds, body or None)."""
    spool = homes.tmp / "escalations"
    spool.mkdir(exist_ok=True)
    for name, age, body in files:
        path = spool / name
        path.write_text(
            body
            if body is not None
            else json.dumps({"id": path.stem, "title": f"Alert {path.stem}"})
        )
        os.utime(path, (NOW - age, NOW - age))
    return {"FLEET_OPS_SPOOL_DIR": str(spool)}


def test_an_ops_call_waiting_past_its_minutes_is_a_stalled_row(homes):
    env = ops_spool_dir(
        homes,
        [
            ("ops-repeat-disk-12.json", 30 * 60, None),
            ("ops-repeat-cpu-9.json", 60, None),
        ],
    )
    done = Path(env["FLEET_OPS_SPOOL_DIR"]) / "done"
    done.mkdir()
    (done / "ops-repeat-old-1.json").write_text("{}")  # filed: not waiting
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    (row,) = spool_rows(page, "ops-spool")
    assert row["id"] == "ops-repeat-disk-12"
    assert row["title"] == "Alert ops-repeat-disk-12"
    assert row["since"] == NOW - 30 * 60 and row["threshold"] == 15 * 60
    assert row["attempts"] is None and row["last_reason"] is None
    assert (row["kind"], row["stage"], row["store"], row["state"]) == (
        "ops",
        "capture",
        "ops-door",
        "spooled",
    )
    assert row["pending"] == 2
    (group,) = [g for g in page["stalled"] if row in g["items"]]
    assert group["owner"] == "ops"
    assert page["ops_spool"] == {"pending": 2, "oldest_epoch": NOW - 30 * 60}
    assert page["stalled_sources"]["ops_spool"] == {
        "read": True,
        "reason": None,
        "open": 2,
        "oldest": NOW - 30 * 60,
    }
    ops = pipeline_by_id(page)["ops:capture"]
    assert ops["read"] is True and ops["count"] == 2
    assert ops["threshold_s"] == 15 * 60 and ops["stalled"] == 1
    assert ops["owner"] == "ops" and ops["stores"] == ["ops-door-spool"]


def test_an_ops_call_the_drainer_would_refuse_says_so(homes):
    env = ops_spool_dir(homes, [("ops-repeat-bad-3.json", 3600, "{not json")])
    assert homes.run(side_home(homes), **env).returncode == 0
    (row,) = spool_rows(status(homes), "ops-spool")
    assert row["last_reason"] == "malformed request"
    env = ops_spool_dir(
        homes, [("ops-repeat-bad-3.json", 3600, '{"id": "other", "title": "t"}')]
    )
    assert homes.run(side_home(homes), **env).returncode == 0
    (row,) = spool_rows(status(homes), "ops-spool")
    assert row["last_reason"] == "malformed request"


def test_a_fresh_or_empty_ops_spool_has_no_row(homes):
    env = ops_spool_dir(homes, [("ops-repeat-cpu-9.json", 60, None)])
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert not spool_rows(page, "ops-spool")
    assert page["stalled_sources"]["ops_spool"]["open"] == 1
    (Path(env["FLEET_OPS_SPOOL_DIR"]) / "ops-repeat-cpu-9.json").unlink()
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["ops_spool"] == {"pending": 0, "oldest_epoch": None}
    assert page["stalled_sources"]["ops_spool"]["open"] == 0


def test_an_unset_or_missing_ops_spool_is_unread_not_empty(homes):
    assert homes.run(side_home(homes)).returncode == 0
    page = status(homes)
    assert page["ops_spool"] is None
    assert page["stalled_sources"]["ops_spool"]["read"] is False
    missing = {"FLEET_OPS_SPOOL_DIR": str(homes.tmp / "no-such-spool")}
    assert homes.run(side_home(homes), **missing).returncode == 0
    page = status(homes)
    assert page["ops_spool"] is None
    assert page["stalled_sources"]["ops_spool"]["read"] is False
    assert not spool_rows(page, "ops-spool")


# --- the daily unrouted check (issue 687) ---------------------------------------


def unrouted_state(homes, ran_at, items, day="2027-01-14", gaps=()):
    path = homes.tmp / "unrouted.json"
    path.write_text(
        json.dumps(
            {
                "schema": "lifekit-unrouted.v1",
                "ran_at": ran_at,
                "day": day,
                "last_day": "2027-01-14",
                "items": items,
                "gaps": list(gaps),
                "errors": [],
            }
        )
    )
    return path


UNROUTED_ITEM = {
    "agent": "kit",
    "channel": "telegram",
    "day": "2027-01-14",
    "at": "2027-01-14T22:11:55.000Z",
    "ask_at": "2027-01-14T22:11:42.000Z",
    "kind": "promise",
    "quote": "I've saved this for tomorrow.",
    "receipt": None,
    "receipt_cited": None,
    "fingerprint": "unrouted-kit-2027-01-14-0123456789",
    "filed": "spool:0123456789abcdef",
}


def test_an_unrouted_ask_is_listed_with_agent_day_and_quote(homes):
    path = unrouted_state(homes, NOW - 3600, [UNROUTED_ITEM, {"no": "fingerprint"}])
    env = {"FLEET_NOW": str(NOW), "FLEET_UNROUTED_STATE": str(path)}
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["item_sources"]["unrouted"] == {"read": True, "reason": None}
    (item,) = [i for i in page["items"] if i["source"] == "unrouted"]
    assert item["kind"] == "unrouted"
    assert item["title"] == "kit 2027-01-14: I've saved this for tomorrow."
    assert item["owner"] == "firstmate" and item["store"] == "unrouted"
    assert item["since"] == NOW - 9 * 3600 - 48 * 60 - 5  # 2027-01-14T22:11:55Z
    # A fresh run: no dead-man row.
    assert not [
        i for g in page["stalled"] for i in g["items"] if i["source"] == "unrouted"
    ]
    assert page["stalled_sources"]["unrouted"] == {
        "read": True,
        "reason": None,
        "open": 1,
        "ran_at": NOW - 3600,
    }
    assert page["errors"] == []


def test_the_unrouted_check_is_stalled_after_26_hours_without_a_run(homes):
    # The last run was a --day backfill of 2027-01-12; the latest day checked
    # is still 2027-01-14.
    path = unrouted_state(homes, NOW - 27 * 3600, [], day="2027-01-12")
    env = {"FLEET_NOW": str(NOW), "FLEET_UNROUTED_STATE": str(path)}
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    rows = [i for g in page["stalled"] for i in g["items"] if i["source"] == "unrouted"]
    assert [(r["id"], r["reason"]) for r in rows] == [("unrouted-check", "no-run")]
    assert rows[0]["threshold"] == 26 * 3600 and rows[0]["since"] == NOW - 27 * 3600
    # The first missed day is the one after the latest day checked.
    assert (
        rows[0]["title"]
        == "the daily unrouted check: rerun unrouted.py --day 2027-01-15"
    )
    group = next(g for g in page["stalled"] if g["owner"] == "firstmate")
    assert "unrouted-check" in [i["id"] for i in group["items"]]


def test_days_the_unrouted_check_cut_are_a_gap_alert_on_the_page(homes):
    """A run that found more missed days than its backfill bound records the
    cut days in `gaps`; the page lists them as an alert row, not silently."""
    gaps = [
        {"from": "2027-01-01", "to": "2027-01-07", "days": 7, "noted_at": NOW - 3600},
        {"from": "bad", "to": "2027-01-07", "days": 1, "noted_at": NOW},
        {"from": "2027-01-02", "noted_at": NOW},
    ]
    path = unrouted_state(homes, NOW - 3600, [], gaps=gaps)
    env = {"FLEET_NOW": str(NOW), "FLEET_UNROUTED_STATE": str(path)}
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    rows = [i for g in page["stalled"] for i in g["items"] if i["source"] == "unrouted"]
    assert [(r["id"], r["reason"]) for r in rows] == [
        ("unrouted-gap-2027-01-01", "gap")
    ]
    assert rows[0]["title"] == (
        "the daily unrouted check did not read 7 day(s): 2027-01-01..2027-01-07"
    )
    assert rows[0]["since"] == NOW - 3600 and rows[0]["threshold"] == 0
    group = next(g for g in page["stalled"] if g["owner"] == "firstmate")
    assert "unrouted-gap-2027-01-01" in [i["id"] for i in group["items"]]
    assert page["errors"] == []
    assert fleet_status.is_alert(rows[0])  # an alert, never an item of the ask queue


def test_a_missing_or_unreadable_unrouted_state_is_said_not_guessed(homes):
    missing = homes.tmp / "no-state-dir" / "unrouted.json"
    env = {"FLEET_NOW": str(NOW), "FLEET_UNROUTED_STATE": str(missing)}
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["item_sources"]["unrouted"]["read"] is False
    assert page["stalled_sources"]["unrouted"]["read"] is False
    assert not [
        i for g in page["stalled"] for i in g["items"] if i["source"] == "unrouted"
    ]
    assert page["errors"] == []
    bad = homes.tmp / "bad.json"
    bad.write_text("not json")
    env["FLEET_UNROUTED_STATE"] = str(bad)
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["item_sources"]["unrouted"]["read"] is False
    assert any("unrouted check state unreadable" in e for e in page["errors"])


def never_ran_unrouted(homes, installed_at):
    """The installer made the state dir at `installed_at`; no run wrote
    unrouted.json since."""
    state_dir = homes.tmp / "unrouted-state"
    state_dir.mkdir()
    os.utime(state_dir, (installed_at, installed_at))
    env = {
        "FLEET_NOW": str(NOW),
        "FLEET_UNROUTED_STATE": str(state_dir / "unrouted.json"),
    }
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    rows = [i for g in page["stalled"] for i in g["items"] if i["source"] == "unrouted"]
    return page, rows


def test_an_unrouted_check_that_never_ran_is_stalled_26_hours_after_install(homes):
    page, rows = never_ran_unrouted(homes, NOW - 27 * 3600)
    assert [(r["id"], r["reason"]) for r in rows] == [("unrouted-check", "no-run")]
    assert rows[0]["since"] == NOW - 27 * 3600
    assert rows[0]["threshold"] == 26 * 3600
    assert rows[0]["title"] == "the daily unrouted check"
    assert page["stalled_sources"]["unrouted"]["open"] == 0
    assert page["stalled_sources"]["unrouted"]["ran_at"] is None
    assert page["item_sources"]["unrouted"]["read"] is False
    assert page["errors"] == []


def test_an_unrouted_check_installed_under_26_hours_ago_is_not_stalled(homes):
    page, rows = never_ran_unrouted(homes, NOW - 25 * 3600)
    assert rows == []
    assert page["stalled_sources"]["unrouted"]["ran_at"] is None
    assert page["errors"] == []


# --- the Shape stage stalls on a clock (decision 0019, issue 695) ---------------


def shape_world(homes, records, issues):
    """A home whose records name o/alpha (so its issues are read) and a gh
    that lists `issues` for it. Returns (home, env)."""
    tmp = homes.tmp
    vps = status_home(tmp, "fm-vps", records)
    (tmp / "gh-issues.json").write_text(json.dumps(issues))
    gh = stub(
        tmp / "gh",
        'if [ "$1" = issue ]; then cat ' + str(tmp / "gh-issues.json") + "\n"
        "else echo '[]'; fi\n",
    )
    return vps, {"FLEET_GH": str(gh), "FLEET_PR_TTL": "0"}


def shaping(id_, created, **extra):
    """A captain-held shaping item of the backlog."""
    return task(
        id_,
        repo="o/alpha",
        kind="captain",
        held="yes",
        hold_kind="captain",
        hold_reason="Shape: approve, drop or change",
        created=created,
        **extra,
    )


def gh_issue(number, age, labels, updated_age=3600):
    def at(seconds):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - seconds))

    return {
        "number": number,
        "title": f"Issue {number}",
        "url": f"https://github.com/o/alpha/issues/{number}",
        "createdAt": at(age),
        "updatedAt": at(updated_age),
        "labels": [{"name": n} for n in labels],
    }


def shape_rows(page):
    return {
        i["id"]: {**i, "owner": g["owner"]}
        for g in page["stalled"]
        for i in g["items"]
        if i["source"] == "shape"
    }


def test_an_item_in_shape_past_three_days_is_stalled_with_owner_and_age(homes):
    vps, env = shape_world(
        homes,
        [
            shaping("shape-link-aaa", "2027-01-10"),  # five days in Shape
            shaping("held-bbb", "2027-01-11"),
        ],
        [
            gh_issue(5, 5 * DAY, ["intake:do-this", "ops"]),
            gh_issue(6, 4 * DAY, ["intake:other"]),
        ],
    )
    assert homes.run(vps, **env).returncode == 0
    page = status(homes)
    assert page["errors"] == []
    rows = shape_rows(page)
    assert set(rows) == {"shape-link-aaa", "held-bbb", "o/alpha#5", "o/alpha#6"}
    idea = rows["shape-link-aaa"]
    assert idea["reason"] == "not-ready"
    assert idea["owner"] == "firstmate"
    assert idea["home_id"] == "fm-vps"
    assert idea["since"] == NOW - 5 * DAY - 8 * 3600  # 2027-01-10T00:00Z
    assert idea["threshold"] == 3 * DAY
    ask = rows["o/alpha#5"]
    assert ask["owner"] == "ops"  # the issue's own class label
    assert ask["since"] == NOW - 5 * DAY
    assert ask["url"] == "https://github.com/o/alpha/issues/5"
    assert rows["o/alpha#6"]["owner"] == "dev"  # the github default owner
    got = {r["id"]: r for r in page["records"]}
    assert got["shape-link-aaa"]["stalled"] == {
        "since": NOW - 5 * DAY - 8 * 3600,
        "threshold": 3 * DAY,
        "owner": "firstmate",
    }
    assert page["stalled_sources"]["shape"] == {
        "read": True,
        "reason": None,
        "open": 4,
        "oldest": 1799539200,
    }
    assert any("stuck in Shape" in p["label"] for p in page["problems"]["shown"])


def test_an_item_in_shape_under_the_threshold_is_counted_not_stalled(homes):
    vps, env = shape_world(
        homes,
        [shaping("shape-link-new", "2027-01-14")],
        [gh_issue(7, 2 * DAY, ["intake:fresh"])],
    )
    assert homes.run(vps, **env).returncode == 0
    page = status(homes)
    assert shape_rows(page) == {}
    assert {r["id"]: r for r in page["records"]}["shape-link-new"]["stalled"] is None
    assert page["stalled_sources"]["shape"]["open"] == 2


def door_body(blocked_on=None):
    """An issue body as the intake door writes it (intake-door/door.js)."""
    rows = [
        "Filed through the lifekit intake door.",
        "",
        "```intake-envelope",
        "origin: ledger",
        "owner: finance-sentry",
        "class: dev",
        "acceptance: the filings pull reads EDGAR",
        "thread: ",
    ]
    if blocked_on:
        rows.append(f"blocked-on: {blocked_on}")
    return "\n".join([*rows, "```", "", "403 Forbidden from efts.sec.gov"])


def test_an_externally_blocked_issue_is_a_state_on_the_page_not_a_ping(homes):
    """Decision D5 (issue 820): an issue an agent filed through the intake door
    with `blocked_on`, or one labelled `blocked-external`, is listed as an
    external wait, and never ages into a stalled row, a Shape row or the
    brief's Problems line, the owner's ping. The same issues without the mark
    still stall, as do envelope-like lines outside the door's block."""
    old = 10 * DAY
    issues = [
        {
            **gh_issue(11, old, ["intake:edgar-403"], updated_age=old),
            "body": door_body("SEC EDGAR"),
        },
        {**gh_issue(12, old, ["blocked-external"], updated_age=old), "body": "x"},
        {
            **gh_issue(13, old, ["intake:own-bug"], updated_age=old),
            "body": door_body(),
        },
        {
            **gh_issue(14, old, [], updated_age=old),
            "body": "blocked-on: SEC EDGAR, said outside the envelope",
        },
    ]
    vps, env = build_world(homes, [task("q", repo="o/alpha")], issues, [])
    assert homes.run(vps, **env).returncode == 0
    page = status(homes)
    assert page["external_waits"] == [
        {
            "id": "o/alpha#11",
            "github": "o/alpha",
            "title": "Issue 11",
            "url": "https://github.com/o/alpha/issues/11",
            "blocked_on": "SEC EDGAR",
            "since": NOW - old,
        },
        {
            "id": "o/alpha#12",
            "github": "o/alpha",
            "title": "Issue 12",
            "url": "https://github.com/o/alpha/issues/12",
            "blocked_on": None,
            "since": NOW - old,
        },
    ]
    rows = {i["id"]: i["source"] for g in page["stalled"] for i in g["items"]}
    assert rows == {"o/alpha#13": "shape", "o/alpha#14": "issue"}
    assert page["problems"]["count"] == 2
    assert "11" not in page["problems"]["line"] and "12" not in page["problems"]["line"]
    assert page["stalled_sources"]["shape"]["open"] == 1
    # The build row counts the open issue #14 and the record, not the waits.
    assert pipeline_by_id(page)["build:build"]["count"] == 2


def test_a_door_body_edited_in_the_browser_keeps_its_external_wait(homes):
    """GitHub's web editor saves an issue body with CRLF line endings; the
    door's `blocked-on:` mark must still read, or the issue would come back
    as a stalled row and a Problems ping after the owner adds a note."""
    old = 10 * DAY
    body = door_body("SEC EDGAR").replace("\n", "\r\n")
    issues = [
        {**gh_issue(11, old, ["intake:edgar-403"], updated_age=old), "body": body}
    ]
    vps, env = build_world(homes, [task("q", repo="o/alpha")], issues, [])
    assert homes.run(vps, **env).returncode == 0
    page = status(homes)
    assert [(w["id"], w["blocked_on"]) for w in page["external_waits"]] == [
        ("o/alpha#11", "SEC EDGAR")
    ]
    assert [i["id"] for g in page["stalled"] for i in g["items"]] == []


def test_a_config_without_external_labels_reads_only_the_door_mark(homes):
    cfg = json.loads((DIR / "fleet-stalled.json").read_text())
    del cfg["github"]["external_labels"]
    path = homes.tmp / "stalled.json"
    path.write_text(json.dumps(cfg))
    old = 10 * DAY
    issues = [
        {**gh_issue(1, old, [], updated_age=old), "body": door_body("SEC EDGAR")},
        {**gh_issue(2, old, ["blocked-external"], updated_age=old), "body": None},
    ]
    vps, env = shape_world(homes, [task("q", repo="o/alpha")], issues)
    assert homes.run(vps, FLEET_STALLED_CONFIG=str(path), **env).returncode == 0
    page = status(homes)
    assert [w["id"] for w in page["external_waits"]] == ["o/alpha#1"]
    rows = [i["id"] for g in page["stalled"] for i in g["items"]]
    assert rows == ["o/alpha#2"]


def test_an_item_that_became_ready_or_was_answered_leaves_the_panel(homes):
    issues = [gh_issue(8, 10 * DAY, ["intake:asked"], updated_age=10 * DAY)]
    records = [shaping("shape-link-ccc", "2027-01-01")]
    vps, env = shape_world(homes, records, issues)
    assert homes.run(vps, **env).returncode == 0
    page = status(homes)
    assert set(shape_rows(page)) == {"o/alpha#8", "shape-link-ccc"}
    # An issue in Shape is aged by the Shape clock only, not also as no-update.
    assert [
        i["id"] for g in page["stalled"] for i in g["items"] if i["source"] == "issue"
    ] == []
    # The shape gate marks the issue `ready`; the owner answers the shaping item.
    issues[0] = gh_issue(8, 10 * DAY, ["intake:asked", "ready"], updated_age=3600)
    (homes.tmp / "gh-issues.json").write_text(json.dumps(issues))
    (vps / "list.txt").write_text(
        toon_list([{**records[0], "held": "no", "hold_kind": None}])
    )
    assert homes.run(vps, **env).returncode == 0
    page = status(homes)
    assert shape_rows(page) == {}
    assert page["stalled_sources"]["shape"]["open"] == 0


def test_a_shaping_record_with_no_creation_date_ages_from_first_seen(homes):
    vps, env = shape_world(homes, [shaping("held-nodate", None)], [])
    assert homes.run(vps, **env).returncode == 0
    assert shape_rows(status(homes)) == {}
    later = NOW + 4 * DAY
    assert homes.run(vps, FLEET_NOW=str(later), **env).returncode == 0
    row = shape_rows(status(homes))["held-nodate"]
    assert row["since"] == NOW
    seen = json.loads((homes.tmp / "state/shape-seen.json").read_text())
    assert seen == {"fm-vps\theld-nodate": NOW}


def test_without_a_shape_block_the_stage_is_said_unread(homes):
    vps, env = shape_world(
        homes, [shaping("shape-link-aaa", "2027-01-01")], [gh_issue(5, 9 * DAY, [])]
    )
    cfg = json.loads((DIR / "fleet-stalled.json").read_text())
    del cfg["shape"]
    path = homes.tmp / "stalled.json"
    path.write_text(json.dumps(cfg))
    assert homes.run(vps, FLEET_STALLED_CONFIG=str(path), **env).returncode == 0
    page = status(homes)
    assert shape_rows(page) == {}
    assert page["stalled_sources"]["shape"]["read"] is False


# --- queue items: the 0019 envelope on finance, needs-you and clip records -------


def test_every_clip_channel_row_carries_the_envelope_and_no_acceptance(homes):
    env = clip_world(homes, {"cosmos": clip_channel()})
    _, rows = clip_rows(homes, env)
    for name, row in rows.items():
        assert row["owner"] == "clip" and row["class"] == "ops"
        assert row["store"] == "clip-queue" and row["ref"] == name
        assert "acceptance" not in row


def items_by_id(page):
    return {i["id"]: i for i in page["items"]}


def test_finance_items_carry_the_envelope_and_their_own_acceptance(homes):
    feed = homes.tmp / "finance.json"
    feed.write_text(
        json.dumps(
            [
                {
                    "kind": "thesis-revision",
                    "id": 41,
                    "title": "Revise  the thesis\nfor ACME",
                    "acceptance": "The revised thesis is confirmed or rejected",
                    "url": "https://finance.example/research/thesis-revisions/41",
                    "since": "2027-01-14T08:00:00Z",
                },
                {"kind": "alert", "id": "a-7", "title": "Balance below floor"},
                {"kind": "not-a-kind", "id": "x", "title": "skipped"},
                {"kind": "recommendation", "title": "no id: skipped"},
                "garbage",
            ]
        )
    )
    env = {"FLEET_NOW": str(NOW), "FLEET_FINANCE_CMD": f"cat {feed}"}
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["item_sources"]["finance"] == {"read": True, "reason": None}
    got = items_by_id(page)
    assert set(got) == {
        "finance-db:thesis-revision/41",
        "finance-db:alert/a-7",
    }
    assert got["finance-db:thesis-revision/41"] == {
        "id": "finance-db:thesis-revision/41",
        "source": "finance",
        "kind": "thesis-revision",
        "title": "Revise the thesis for ACME",
        "owner": "finance",
        "class": "finance",
        "store": "finance-db",
        "ref": "https://finance.example/research/thesis-revisions/41",
        "since": NOW - DAY,  # NOW is 2027-01-15T08:00:00Z
        "acceptance": "The revised thesis is confirmed or rejected",
        "origin": None,
        "state": None,
        "fingerprint": None,
        "thread": None,
        "stage": None,
        "profile": {"id": "finance", "version": "1"},
    }
    # No acceptance and no URL in the source: published without the key, ref the
    # native id, never a failure.
    alert = got["finance-db:alert/a-7"]
    assert alert["acceptance"] is None
    assert alert["ref"] == "alert/a-7" and alert["since"] is None
    assert alert["owner"] == "finance" and alert["class"] == "finance"
    assert page["errors"] == []


def test_a_needs_you_decision_lands_as_a_kit_life_item_with_its_acceptance(homes):
    ledger = homes.tmp / "kit/needs-you/open.json"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(
        json.dumps(
            [
                {
                    "id": "dentist-slot",
                    "ask": "Book the Tuesday or the Friday dentist slot?",
                    "options": ["Tuesday", "Friday"],
                    "origin": "telegram",
                    "opened": "2027-01-10",
                },
                {"id": "no-options", "ask": "Anything else?"},
                {"id": "options-a-number", "ask": "Which?", "options": 2},
                {"id": "options-a-string", "ask": "When?", "options": "Tuesday"},
                {"ask": "no id: skipped"},
            ]
        )
    )
    before = ledger.read_bytes()
    env = {"FLEET_NOW": str(NOW), "FLEET_NEEDS_YOU_LEDGER": str(ledger)}
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["item_sources"]["needs_you"] == {"read": True, "reason": None}
    got = items_by_id(page)
    assert list(got) == [
        "needs-you:dentist-slot",
        "needs-you:no-options",
        "needs-you:options-a-number",
        "needs-you:options-a-string",
    ]
    assert got["needs-you:dentist-slot"] == {
        "id": "needs-you:dentist-slot",
        "source": "needs-you",
        "kind": "decision",
        "title": "Book the Tuesday or the Friday dentist slot?",
        "owner": "kit",
        "class": "life",
        "store": "needs-you",
        "ref": "dentist-slot",
        "since": NOW - 5 * DAY - 8 * 3600,  # 2027-01-10
        "acceptance": "The owner answers in Kit's chat: Tuesday / Friday",
        "origin": "telegram",
        "state": None,
        "fingerprint": None,
        "thread": None,
        "stage": None,
        "profile": {"id": "life", "version": "1"},
    }
    # Kit's contract makes options a list of labels; anything else is none.
    for ref in ("no-options", "options-a-number", "options-a-string"):
        assert (
            got[f"needs-you:{ref}"]["acceptance"] == "The owner answers in Kit's chat"
        )
        assert got[f"needs-you:{ref}"]["origin"] is None  # the ledger names none
    assert got["needs-you:no-options"]["since"] is None
    assert ledger.read_bytes() == before  # read-only
    assert page["errors"] == []


def test_an_open_needs_you_entry_past_its_hours_is_stalled_with_the_ledgers_origin(
    homes,
):
    ledger = homes.tmp / "kit/needs-you/open.json"
    ledger.parent.mkdir(parents=True)
    old, fresh = "2027-01-08", "2027-01-15"  # NOW is 2027-01-15 08:00 UTC
    ledger.write_text(
        json.dumps(
            [
                {"id": "old-ask", "ask": "Old?", "origin": "a2a:ledger", "opened": old},
                {"id": "fresh-ask", "ask": "Fresh?", "origin": "main", "opened": fresh},
                {"id": "undated", "ask": "When?"},
            ]
        )
    )
    env = {"FLEET_NOW": str(NOW), "FLEET_NEEDS_YOU_LEDGER": str(ledger)}
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    rows = [
        i for g in page["stalled"] for i in g["items"] if i["source"] == "needs-you"
    ]
    assert [(r["id"], r["reason"], r["threshold"]) for r in rows] == [
        ("old-ask", "open", DAY)
    ]
    group = next(g for g in page["stalled"] if g["owner"] == "life")
    assert [i["id"] for i in group["items"]] == ["old-ask"]
    assert page["stalled_sources"]["needs_you"] == {
        "read": True,
        "reason": None,
        "open": 3,
    }
    got = items_by_id(page)
    assert got["needs-you:old-ask"]["origin"] == "a2a:ledger"
    assert got["needs-you:fresh-ask"]["origin"] == "main"
    assert page["errors"] == []


def test_a_pending_finance_item_past_its_hours_is_a_stalled_row_owned_by_finance(
    homes,
):
    feed = homes.tmp / "finance.json"
    feed.write_text(
        json.dumps(
            [
                {
                    "kind": "thesis-revision",
                    "id": 41,
                    "title": "Revise the thesis for ACME",
                    "since": NOW - 3 * DAY,  # past finance.hours (48)
                },
                {"kind": "recommendation", "id": "r-2", "since": NOW - 3600},
                {"kind": "alert", "id": "a-7", "title": "no since"},
                {"kind": "decision", "id": "d-1", "since": NOW - 9 * DAY},
            ]
        )
    )
    env = {"FLEET_NOW": str(NOW), "FLEET_FINANCE_CMD": f"cat {feed}"}
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    group = next(g for g in page["stalled"] if g["owner"] == "finance")
    assert [i["id"] for i in group["items"]] == ["thesis-revision/41"]
    row = group["items"][0]
    assert row["source"] == "finance" and row["reason"] == "pending"
    assert row["since"] == NOW - 3 * DAY and row["threshold"] == 2 * DAY
    # The row is keyed by kind and stage; the store is a detail of it.
    assert (row["kind"], row["stage"], row["store"]) == (
        "thesis-revision",
        "evaluate",
        "finance-db",
    )
    assert page["stalled_sources"]["finance"] == {
        "read": True,
        "reason": None,
        "open": 3,
        "oldest": NOW - 3 * DAY,
    }
    queue = next(r for r in page["pipeline"] if r["id"] == "finance:evaluate")
    assert queue["count"] == 3 and queue["stalled"] == 1
    assert queue["threshold_s"] == 2 * DAY and queue["owner"] == "finance"
    assert page["errors"] == []


def test_an_unread_finance_feed_marks_nothing_stalled(homes):
    assert homes.run(side_home(homes), FLEET_NOW=str(NOW)).returncode == 0
    page = status(homes)
    assert page["stalled_sources"]["finance"] == {
        "read": False,
        "reason": "FLEET_FINANCE_CMD is not set",
    }
    assert not any(
        i["source"] == "finance" for g in page["stalled"] for i in g["items"]
    )


def test_unset_item_sources_say_so_and_the_existing_page_is_unchanged(homes):
    assert homes.run(side_home(homes), FLEET_NOW=str(NOW)).returncode == 0
    page = status(homes)
    assert page["schema"] == "fleet-status-page.v1"
    assert page["items"] == []
    assert page["item_sources"] == {
        "finance": {"read": False, "reason": "FLEET_FINANCE_CMD is not set"},
        "needs_you": {"read": False, "reason": "FLEET_NEEDS_YOU_LEDGER is not set"},
        "jobq": {"read": False, "reason": "job queue skipped"},
        "doc_door": {"read": False, "reason": "doc-door skipped"},
        "devclaw": {"read": False, "reason": "FLEET_DEVCLAW_CMD is not set"},
        "unrouted": {"read": False, "reason": "FLEET_UNROUTED_STATE is not set"},
        "intake_index": {"read": False, "reason": "FLEET_INTAKE_INDEX is not set"},
    }
    assert page["errors"] == []


def test_a_missing_ledger_is_not_read_and_a_broken_source_is_an_error(homes):
    env = {
        "FLEET_NOW": str(NOW),
        "FLEET_NEEDS_YOU_LEDGER": str(homes.tmp / "nowhere/open.json"),
        "FLEET_FINANCE_CMD": "false",
    }
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["items"] == []
    assert page["item_sources"]["needs_you"] == {
        "read": False,
        "reason": "needs-you ledger missing",
    }
    assert not any("needs-you" in e for e in page["errors"])
    assert page["item_sources"]["finance"]["read"] is False
    assert any("finance items unreadable" in e for e in page["errors"])


@pytest.mark.parametrize(
    "text, error",
    [
        ("{}", "AssertionError"),
        ("[{", "JSONDecodeError"),
        (b"\xff", "UnicodeDecodeError"),
        (None, "IsADirectoryError"),
    ],
)
def test_a_broken_ledger_file_is_an_error(monkeypatch, tmp_path, text, error):
    ledger = tmp_path / "open.json"
    if text is None:
        ledger.mkdir()
    elif isinstance(text, bytes):
        ledger.write_bytes(text)
    else:
        ledger.write_text(text)
    monkeypatch.setenv("FLEET_NEEDS_YOU_LEDGER", str(ledger))
    errors = []
    assert fleet_status.needs_you_items(errors) == (
        [],
        {"read": False, "reason": "needs-you ledger unreadable"},
    )
    assert errors == [f"needs-you ledger unreadable ({error})"]


def test_a_job_with_a_pipeline_stage_is_an_item_of_its_type_and_stage(homes):
    """`stage` is then 0019's, and the queue's own state is `status`."""

    def row(ref, status, **fields):
        return jobq_row(
            ref, "Capture", kind="alert", status=status, attempts=0, **fields
        )

    feed = homes.tmp / "jobs.json"
    feed.write_text(
        json.dumps(
            {
                "schema": "jobq-list.v1",
                "max_attempts": 3,
                "jobs": [
                    row(
                        "alert-old",
                        "queued",
                        type="alert",
                        queued_at=NOW - 90 * DAY,
                        waiting_on="claim",
                    ),
                    row("alert-held", "running", type="alert", queued_at=NOW - 90),
                    row("alert-done", "done", type="alert", queued_at=NOW - 90),
                ],
            }
        )
    )
    env = {"FLEET_NOW": str(NOW), "FLEET_JOBS_CMD": f"cat {feed}"}
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    got = items_by_id(page)
    assert set(got) == {"jobq:alert-old", "jobq:alert-held"}
    assert got["jobq:alert-old"]["waiting_on"] == "claim"
    for item in got.values():
        assert (item["type"], item["stage"]) == ("alert", "Capture")
    rows = [i for g in page["stalled"] for i in g["items"] if i["source"] == "job"]
    assert [(r["id"], r["reason"]) for r in rows] == [("alert-old", "waiting")]


def test_waiting_and_running_jobs_are_items_with_their_envelope(homes):
    feed = homes.tmp / "jobs.json"
    envelope = {
        "origin": "kit",
        "owner": "kit",
        "class": "life",
        "fingerprint": "https://example/reel",
        "acceptance": "the reel is judged",
        "thread": "reel-AAA111",
    }
    feed.write_text(
        json.dumps(
            {
                "schema": "jobq-list.v1",
                "max_attempts": 3,
                "jobs": [
                    jobq_row(
                        "reel-AAA111",
                        "queued",
                        kind="reel",
                        queued_at=NOW - 3600,
                        since=NOW - 600,
                        attempts=1,
                        waiting_on="egress",
                        waiting="waits for the PC relay to reach www.instagram.com",
                        **envelope,
                    ),
                    jobq_row(
                        "video-file-B",
                        "running",
                        kind="video",
                        queued_at=NOW - 60,
                        since=NOW - 30,
                        attempts=1,
                    ),
                    jobq_row(
                        "video-done", "done", kind="video", queued_at=NOW, attempts=1
                    ),
                    {"id": "jobq:forged", "store": "jobq", "ref": "other"},
                    "garbage",
                ],
            }
        )
    )
    env = {"FLEET_NOW": str(NOW), "FLEET_JOBS_CMD": f"cat {feed}"}
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["item_sources"]["jobq"] == {"read": True, "reason": None}
    got = items_by_id(page)
    assert set(got) == {"jobq:reel-AAA111", "jobq:video-file-B"}
    assert got["jobq:reel-AAA111"] == {
        "id": "jobq:reel-AAA111",
        "source": "jobq",
        "kind": "reel",
        "title": "reel-AAA111",
        "owner": "kit",
        "class": "life",
        "store": "jobq",
        "ref": "reel-AAA111",
        "since": NOW - 600,
        "acceptance": "the reel is judged",
        "origin": "kit",
        "stage": "queued",
        "state": "submitted",
        "fingerprint": "https://example/reel",
        "thread": "reel-AAA111",
        "profile": None,
        "waiting_on": "egress",
        "waiting": "waits for the PC relay to reach www.instagram.com",
    }
    # No envelope: the skill that answers it owns it, its class unclear.
    run = got["jobq:video-file-B"]
    assert (run["owner"], run["class"], run["stage"], run["state"]) == (
        "video-eval",
        "unclear",
        "running",
        "working",
    )
    assert run["acceptance"] is None and "waiting" not in run
    assert page["errors"] == []


def test_an_empty_or_broken_job_queue_publishes_no_job_items(homes):
    feed = homes.tmp / "jobs.json"
    feed.write_text(
        json.dumps({"schema": "jobq-list.v1", "max_attempts": 3, "jobs": []})
    )
    env = {"FLEET_NOW": str(NOW), "FLEET_JOBS_CMD": f"cat {feed}"}
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["items"] == []
    assert page["item_sources"]["jobq"] == {"read": True, "reason": None}
    assert (
        homes.run(side_home(homes), **{**env, "FLEET_JOBS_CMD": "false"}).returncode
        == 0
    )
    page = status(homes)
    assert page["items"] == []
    assert page["item_sources"]["jobq"] == {
        "read": False,
        "reason": "job queue unreadable",
    }
    assert any("job queue unreadable" in e for e in page["errors"])


# --- doc-door: open documents through `door.py list --json` ------------------------

DOOR = REPO / "skills/doc-door/door.py"


def door_world(homes, docs):
    """A doc-door state dir with `docs` ({doc id: (record, intake age)}), read by
    the real `door.py list --json` as the publisher's FLEET_DOC_DOOR_CMD."""
    state = homes.tmp / "doc-door"
    (state / "documents").mkdir(parents=True)
    (state / "state.json").write_text(
        json.dumps({"docs": {d: rec for d, (rec, _) in docs.items()}})
    )
    for d, (_, age) in docs.items():
        original = state / "documents" / f"{d}.pdf"
        original.write_bytes(b"%PDF private")
        os.utime(original, (NOW - age, NOW - age))
    return {
        "FLEET_NOW": str(NOW),
        "DOC_DOOR_DIR": str(state),
        "FLEET_DOC_DOOR_CMD": f"python3 {DOOR} list --json",
    }


def test_open_documents_are_life_items_and_stall_after_the_threshold(homes):
    pdf = {"filename": "payslip.pdf", "subject": "Your payslip", "from": "hr"}
    env = door_world(
        homes,
        {
            "aaaaaaaaaaaaaaaa": ({**pdf, "status": "converted"}, 2 * DAY),
            "bbbbbbbbbbbbbbbb": (
                {**pdf, "status": "reported", "title": "Payslip", "logged": True},
                3600,
            ),
            "cccccccccccccccc": (
                {
                    **pdf,
                    "status": "reported",
                    "title": "Done",
                    "drive": "filed",
                    "logged": True,
                },
                5 * DAY,
            ),
        },
    )
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["item_sources"]["doc_door"] == {"read": True, "reason": None}
    got = items_by_id(page)
    assert set(got) == {"doc-door:aaaaaaaaaaaaaaaa", "doc-door:bbbbbbbbbbbbbbbb"}
    assert got["doc-door:bbbbbbbbbbbbbbbb"] == {
        "id": "doc-door:bbbbbbbbbbbbbbbb",
        "source": "doc-door",
        "kind": "document",
        "title": "Payslip",
        "owner": "reader",
        "class": "life",
        "store": "doc-door",
        "ref": "bbbbbbbbbbbbbbbb",
        "since": NOW - 3600,
        "acceptance": "the original is filed in its Drive subject folder",
        "origin": "mail",
        "state": "working",
        "native_state": "drive-pending",
        "thread": None,
        "stage": None,
        "profile": {"id": "mail-doc", "version": "1"},
        "fingerprint": "sha256:bbbbbbbbbbbbbbbb",
    }
    waiting = got["doc-door:aaaaaaaaaaaaaaaa"]
    assert waiting["title"] is None and waiting["state"] == "submitted"
    for private in ("payslip.pdf", "Your payslip"):  # the title only
        assert private not in json.dumps(page["items"])
    rows = [i for g in page["stalled"] for i in g["items"] if i["source"] == "doc"]
    assert [(r["id"], r["reason"]) for r in rows] == [("aaaaaaaaaaaaaaaa", "open")]
    assert rows[0]["since"] == NOW - 2 * DAY and rows[0]["threshold"] == DAY
    group = next(g for g in page["stalled"] if g["owner"] == "life")
    assert [i["id"] for i in group["items"]] == ["aaaaaaaaaaaaaaaa"]
    assert page["stalled_sources"]["doc_door"] == {
        "read": True,
        "reason": None,
        "open": 2,
    }
    assert page["errors"] == []


def test_an_empty_door_reads_as_no_documents(homes):
    env = {
        "FLEET_NOW": str(NOW),
        "DOC_DOOR_DIR": str(homes.tmp / "no-door-yet"),
        "FLEET_DOC_DOOR_CMD": f"python3 {DOOR} list --json",
    }
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["items"] == []
    assert page["item_sources"]["doc_door"] == {"read": True, "reason": None}
    assert page["stalled_sources"]["doc_door"]["open"] == 0
    assert page["errors"] == []


def test_an_unreadable_door_is_said_not_guessed(homes):
    env = {"FLEET_NOW": str(NOW), "FLEET_DOC_DOOR_CMD": "false"}
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["item_sources"]["doc_door"]["read"] is False
    assert page["stalled_sources"]["doc_door"]["read"] is False
    assert any("doc-door documents unreadable" in e for e in page["errors"])


# --- devclaw: open goals and tasks through `devclaw tasks --json` ----------------


def devclaw_world(homes, envelopes):
    """A `devclaw tasks --json` export, printed by `cat` as the publisher's
    FLEET_DEVCLAW_CMD."""
    feed = homes.tmp / "devclaw.json"
    feed.write_text(json.dumps(envelopes))
    return {"FLEET_NOW": str(NOW), "FLEET_DEVCLAW_CMD": f"cat {feed}"}


def devclaw_envelope(id_, since, **over):
    return {
        "id": f"devclaw:{id_}",
        "kind": "goal",
        "store": "devclaw",
        "ref": "lifekit-hq/devclaw#1061",
        "refs": ["lifekit-hq/devclaw#1061", "lifekit-hq/devclaw#1062"],
        "stage": "build",
        "state": "running",
        "since": since,
        "owner": "devclaw",
        "class": "dev",
        **over,
    }


def test_devclaw_envelopes_are_items_as_given_and_stall_after_the_threshold(homes):
    env = devclaw_world(
        homes,
        [
            devclaw_envelope("night-1", "2027-01-15T07:00:00Z"),
            devclaw_envelope(
                "goal-2",
                "2027-01-12T08:00:00Z",
                ref="lifekit-hq/lifekit-stack#754",
                refs=["lifekit-hq/lifekit-stack#754"],
                state="blocked",
                owner="owner",
            ),
            devclaw_envelope(
                "task-3", "2027-01-15T08:00:00Z", kind="task", state="pending"
            ),
            {**devclaw_envelope("other", NOW), "store": "jobq"},  # not devclaw's
            {**devclaw_envelope("x", NOW), "id": "jobq:x"},
            "garbage",
        ],
    )
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["item_sources"]["devclaw"] == {"read": True, "reason": None}
    got = items_by_id(page)
    assert set(got) == {"devclaw:night-1", "devclaw:goal-2", "devclaw:task-3"}
    assert got["devclaw:night-1"] == {
        "id": "devclaw:night-1",
        "source": "devclaw",
        "kind": "goal",
        "title": "lifekit-hq/devclaw#1061",
        "owner": "devclaw",
        "class": "dev",
        "store": "devclaw",
        "ref": "lifekit-hq/devclaw#1061",
        "refs": ["lifekit-hq/devclaw#1061", "lifekit-hq/devclaw#1062"],
        "since": NOW - 3600,
        "stage": "build",
        "state": "working",
        "native_state": "running",
        "acceptance": None,
        "origin": None,
        "fingerprint": None,
        "thread": None,
        "profile": {"id": "build", "version": "1"},
    }
    blocked = got["devclaw:goal-2"]
    assert blocked["owner"] == "owner" and blocked["state"] == "input-required"
    assert got["devclaw:task-3"]["kind"] == "task"
    rows = [i for g in page["stalled"] for i in g["items"] if i["source"] == "devclaw"]
    assert [(r["id"], r["reason"]) for r in rows] == [("devclaw:goal-2", "idle")]
    assert rows[0]["since"] == NOW - 3 * DAY and rows[0]["threshold"] == 2 * DAY
    group = next(g for g in page["stalled"] if g["owner"] == "dev")
    assert "devclaw:goal-2" in [i["id"] for i in group["items"]]
    assert page["stalled_sources"]["devclaw"] == {
        "read": True,
        "reason": None,
        "open": 3,
    }
    assert page["errors"] == []


def test_an_empty_devclaw_export_reads_as_no_items(homes):
    env = devclaw_world(homes, [])
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["items"] == []
    assert page["item_sources"]["devclaw"] == {"read": True, "reason": None}
    assert page["stalled_sources"]["devclaw"]["open"] == 0
    assert page["errors"] == []


@pytest.mark.parametrize("cmd", ["false", "echo {}", "echo [{"])
def test_a_failing_devclaw_command_is_unread_and_the_page_still_publishes(homes, cmd):
    env = {"FLEET_NOW": str(NOW), "FLEET_DEVCLAW_CMD": cmd}
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["item_sources"]["devclaw"] == {
        "read": False,
        "reason": "devclaw tasks unreadable",
    }
    assert page["stalled_sources"]["devclaw"]["read"] is False
    assert any("devclaw tasks unreadable" in e for e in page["errors"])
    assert page["schema"] == "fleet-status-page.v1"


# --- load: a busy host must not starve the stamp ------------------------------

SLOW_STUB = """\
import os, time
log = os.environ["SLOW_LOG"]
prom = open(os.environ["PROM_FILE"]).read()
fresh = f"fleet_publisher_last_success_timestamp_seconds {os.environ['FLEET_NOW']}" in prom
with open(log, "a") as f:
    f.write(f"{os.environ['SLOW_NAME']} {os.environ['FLEET_NOW']} stamp={'fresh' if fresh else 'old'}\\n")
time.sleep(float(os.environ.get("SLOW_SLEEP", "0")))
"""


def slow_helpers(fleet, sleep="0"):
    """Stand-ins for the two slow helpers: they log each start and whether the
    freshness stamp was already published when they began."""
    log = fleet.tmp / "slow.log"
    env = {
        "SLOW_LOG": str(log),
        "SLOW_SLEEP": sleep,
        "PROM_FILE": str(fleet.prom / "fleet.prom"),
    }
    for name, var in (("screens", "FLEET_SCREENS"), ("journal", "FLEET_JOURNAL")):
        path = fleet.tmp / f"{name}_stub.py"
        path.write_text(SLOW_STUB.replace("os.environ['SLOW_NAME']", repr(name)))
        env[var] = str(path)

    def starts():
        return log.read_text().splitlines() if log.exists() else []

    return env, starts


def timings(result):
    (line,) = [
        ln
        for ln in result.stderr.splitlines()
        if ln.startswith("fleet-publisher: timings_ms")
    ]
    return line


def test_slow_sections_follow_their_cadence_and_start_after_the_stamp(fleet):
    fleet.write(summary())
    env, starts = slow_helpers(fleet)

    def run(offset):
        result = fleet.run(FLEET_NOW=str(NOW + offset), **env)
        assert result.returncode == 0, result.stderr
        return result

    run(0)
    assert starts() == [f"screens {NOW} stamp=fresh", f"journal {NOW} stamp=fresh"]
    skipped = run(60)  # inside both cadences: neither helper starts
    assert len(starts()) == 2
    assert "skipped=screens:cadence,journal:cadence" in timings(skipped)
    run(300)  # the screens cadence (300 s) is due, the journal's (900 s) is not
    assert starts()[2:] == [f"screens {NOW + 300} stamp=fresh"]
    run(900)
    assert starts()[3:] == [
        f"screens {NOW + 900} stamp=fresh",
        f"journal {NOW + 900} stamp=fresh",
    ]
    # Every run, skipped sections or not, published its stamp.
    assert (
        fleet.metrics()["fleet_publisher_last_success_timestamp_seconds"] == NOW + 900
    )


def test_cadence_is_configurable_and_a_clock_step_back_runs_the_section(fleet):
    fleet.write(summary())
    env, starts = slow_helpers(fleet)
    env.update(FLEET_SCREENS_EVERY="30", FLEET_JOURNAL_EVERY="100000")
    for offset in (0, 30, 40):
        assert fleet.run(FLEET_NOW=str(NOW + offset), **env).returncode == 0
    names = [s.split()[0] for s in starts()]
    assert names == ["screens", "journal", "screens"]
    # A cadence stamp from the future (the clock stepped back) counts as due:
    # screens last started at NOW + 40, the journal's stamp is NOW (not due).
    assert fleet.run(FLEET_NOW=str(NOW), **env).returncode == 0
    assert [s.split()[0] for s in starts()][3:] == ["screens"]


def test_a_run_past_its_slow_budget_skips_the_slow_sections_and_keeps_them_due(fleet):
    fleet.write(summary())
    env, starts = slow_helpers(fleet)
    late = fleet.run(FLEET_SLOW_BUDGET="-1", **env)
    assert late.returncode == 0, late.stderr
    assert starts() == []
    assert "skipped=screens:budget,journal:budget" in timings(late)
    assert fleet.metrics()["fleet_publisher_last_success_timestamp_seconds"] == NOW
    # A budget skip leaves no cadence stamp, so the next run starts them.
    assert fleet.run(**env).returncode == 0
    assert [s.split()[0] for s in starts()] == ["screens", "journal"]


def test_cheap_path_stays_small_when_the_slow_sections_are_skipped(fleet):
    fleet.write(summary())
    env, starts = slow_helpers(fleet, sleep="60")  # a loaded host's slow helper
    state = fleet.tmp / "state"
    state.mkdir()
    for name in ("screens", "journal"):
        (state / f"cadence-{name}").write_text(f"{NOW}\n")
    began = time.monotonic()
    result = fleet.run(**env)
    elapsed = time.monotonic() - began
    assert result.returncode == 0, result.stderr
    assert starts() == []
    assert elapsed < 20, f"cheap path took {elapsed:.1f}s"
    total_ms = int(timings(result).split("total=")[1].split()[0])
    assert total_ms < 20_000
    assert fleet.metrics()["fleet_publisher_last_success_timestamp_seconds"] == NOW


def test_every_section_is_timed_on_the_timings_line(fleet):
    fleet.write(summary())
    line = timings(fleet.run())
    for section in (
        "homes",
        "status_page",
        "publish",
        "daily",
        "quota",
        "taken",
        "screens",
        "journal",
    ):
        assert f" {section}=" in line


# --- the run owns its working directory ----------------------------------------

SWEEPS_TMP = (
    'rm -rf "$SWEEP_DIR"/tmp.* "$SWEEP_DIR"/.[!.]* 2>/dev/null\n'
    'case "$1 $2" in "binding lavish-bound"|"binding lavish-wrong") echo "(any)";; *) exit 1;; esac'
)


def test_a_tmp_cleaner_cannot_take_the_working_directory_mid_run(fleet):
    # The failure seen on a busy host: something cleared /tmp/tmp.* while the run
    # was between two steps, and the next write into it died on "No such file".
    scratch = fleet.tmp / "scratch"
    scratch.mkdir()
    hold = stub(fleet.tmp / "hold.sh", SWEEPS_TMP)
    tasks = stub(fleet.tmp / "tasks.sh", TASKS_AXI_ONLY_FROM_FM_HOME)
    bound_board_fleet(fleet)
    result = fleet.run(
        CAPTAIN_HOLD=hold,
        TASKS_AXI=tasks,
        FM_HOME=str(fleet.tmp),
        EXPECTED_PWD=str(fleet.tmp),
        TMPDIR=str(scratch),
        SWEEP_DIR=str(scratch),
    )
    assert result.returncode == 0, result.stderr
    assert "bound.tsv" not in result.stderr
    urls = {d["id"]: d["board_url"] for d in fleet.published()["decisions_open"]}
    assert urls == {
        "held-call": "http://board/bound",
        "other-call": "http://board/bound",
    }
    # Nothing was made in the shared temp dir, and the run's own dir is gone.
    assert list(scratch.iterdir()) == []
    assert not [p for p in fleet.out.iterdir() if p.name.startswith(".")]


def test_a_working_directory_a_killed_run_left_behind_is_removed_after_a_day(fleet):
    fleet.write(summary())
    old, fresh = fleet.out / ".work.old123", fleet.out / ".work.new456"
    for d in (old, fresh):
        d.mkdir()
        (d / "bound.tsv").write_text("x")
    two_days_ago = time.time() - 2 * 86400
    os.utime(old, (two_days_ago, two_days_ago))
    assert fleet.run().returncode == 0
    assert not old.exists()
    assert fresh.exists()  # could belong to a run still going


# --- a failed run still moves the stamp ----------------------------------------


def write_a_summary_whose_publish_fails(fleet, **overrides):
    """The home's own file is fine, but the board address it joins in looks like a
    credential, so the run refuses the merged summary (exit 3) after reading
    everything and before it replaces fleet.prom."""
    data = fleet.tmp / "data"
    fleet.write(
        summary(decisions_open=[decision("d1")], **overrides),
        lavish=[session(f"{data}/d1/board.html", "http://board/ghp_" + "a" * 24)],
    )


def test_a_failed_run_does_not_leave_the_previous_stamp_to_age(fleet):
    fleet.write(summary(generated_epoch=NOW - 3000))
    assert fleet.run(FLEET_NOW=str(NOW - 600)).returncode == 0
    assert fleet.metrics()["fleet_summary_generated_timestamp_seconds"] == NOW - 3000
    # The home refreshes its own summary; the next publish then fails.
    write_a_summary_whose_publish_fails(fleet, generated_epoch=NOW - 20)
    result = fleet.run()
    assert result.returncode == 3
    assert "freshness gauges were refreshed" in result.stderr
    m = fleet.metrics()
    home = fleet.tmp.name
    assert m["fleet_summary_generated_timestamp_seconds"] == NOW - 20
    assert (
        m[f'fleet_home_summary_generated_timestamp_seconds{{home="{home}"}}']
        == NOW - 20
    )
    assert m["fleet_summary_valid"] == 1
    # Everything else is the last good run's, including its success time.
    assert m["fleet_publisher_last_success_timestamp_seconds"] == NOW - 600
    assert m['fleet_workers{state="working"}'] == 2
    assert not [p for p in fleet.prom.iterdir() if p.name != "fleet.prom"]


def test_a_failed_run_reports_an_invalid_home_invalid_not_fresh(fleet):
    fleet.write(summary())
    assert fleet.run(FLEET_NOW=str(NOW - 600)).returncode == 0
    write_a_summary_whose_publish_fails(
        fleet, generated_epoch=NOW - 20, valid=False, reason="stuck"
    )
    assert fleet.run().returncode == 3
    m = fleet.metrics()
    assert m["fleet_summary_valid"] == 0
    home = fleet.tmp.name
    assert (
        m[f'fleet_home_summary_invalid_reason{{home="{home}",kind="unspecified"}}'] == 1
    )
    assert m["fleet_summary_generated_timestamp_seconds"] == NOW - 20


def test_a_failed_run_with_no_readable_home_leaves_fleet_prom_alone(fleet):
    fleet.write(summary())
    assert fleet.run().returncode == 0
    before = (fleet.prom / "fleet.prom").read_text()
    fleet.write("not json")
    assert fleet.run(FLEET_NOW=str(NOW + 600)).returncode != 0
    assert (fleet.prom / "fleet.prom").read_text() == before


@pytest.mark.parametrize(
    ("held", "want"),
    [
        ({"id": "build", "version": 2}, {"id": "build", "version": "2"}),
        ("build@3", {"id": "build", "version": "3"}),
        ({"id": "build"}, None),
        ({"id": "build", "version": ["2"]}, None),
        ({"id": "build", "version": True}, None),
        ("build", None),
        (7, None),
    ],
)
def test_a_held_profile_without_a_usable_version_is_never_given_one(held, want):
    assert fleet_status.item_profile("devclaw", held) == want


def test_a_failed_or_running_source_past_its_threshold_is_a_stalled_row(homes):
    env = clip_world(homes, {"mind": clip_channel(), "yc": clip_channel()})
    mind = homes.tmp / CLIP_QUEUE / "mind"
    for state in ("failed", "running"):
        (mind / state).mkdir()
    clip_aged(mind / "failed/old", 80 * 3600)  # past failed_hours (72)
    clip_aged(mind / "failed/fresh", 3600)
    clip_aged(mind / "running/stuck", 7 * 3600)  # past running_hours (6)
    yc = homes.tmp / CLIP_QUEUE / "yc"
    (yc / "failed").mkdir()
    clip_aged(yc / "failed/recent", 70 * 3600)  # inside the threshold
    page, rows = clip_rows(homes, env)
    assert rows["mind"]["stalled"] is True
    assert rows["yc"]["stalled"] is False
    hits = {
        i["id"]: i for g in page["stalled"] for i in g["items"] if i["source"] == "clip"
    }
    assert sorted(hits) == ["mind:failed-old", "mind:running-stuck"]
    failed = hits["mind:failed-old"]
    assert failed["reason"] == "failed-old" and failed["threshold"] == 72 * 3600
    assert failed["since"] == NOW - 80 * 3600
    assert hits["mind:running-stuck"]["threshold"] == 6 * 3600


def test_a_pc_handoff_clip_lists_as_stalled_is_a_stalled_row_and_one_within_is_not(
    homes,
):
    late = {"key": "aaaaaaaaaaa", "via": "pc", "age_hours": 13.0}
    late["running_at"] = clip_iso(13 * 3600)
    chans = {
        "neural": clip_channel(handoffs=1, handoffs_stalled=[late]),
        "mind": clip_channel(handoffs=1, handoffs_stalled=[]),  # within the threshold
    }
    env = clip_world(homes, chans)
    page, rows = clip_rows(homes, env)
    assert rows["neural"]["stalled"] is True
    assert rows["neural"]["stalled_reason"] == "handoff-stalled"
    assert rows["mind"]["stalled"] is False
    (item,) = (i for g in page["stalled"] for i in g["items"] if i["source"] == "clip")
    assert item["id"] == "neural:handoff-stalled"
    assert item["since"] == NOW - 13 * 3600


def test_a_stalled_pc_handoff_with_no_readable_running_at_is_still_a_stalled_row(
    homes,
):
    blind = {"key": "bbbbbbbbbbb", "via": "pc", "running_at": None, "age_hours": None}
    env = clip_world(
        homes, {"neural": clip_channel(handoffs=1, handoffs_stalled=[blind])}
    )
    page, rows = clip_rows(homes, env)
    assert rows["neural"]["stalled"] is True
    (item,) = (i for g in page["stalled"] for i in g["items"] if i["source"] == "clip")
    assert item["id"] == "neural:handoff-stalled"


def test_an_aged_pending_source_is_stalled_only_when_nothing_else_is_waited_on(homes):
    chans = {"yc": clip_channel()}
    env = clip_world(homes, chans)
    pend = homes.tmp / CLIP_QUEUE / "yc/pending"
    (pend / "a").write_text(f"https://x/a\nadded: {clip_iso(23 * 86400)}\n")
    page, rows = clip_rows(homes, env)
    assert rows["yc"]["waiting_on"] == "none"
    assert rows["yc"]["oldest"] == 23 * 86400
    assert rows["yc"]["stalled"] is True
    assert rows["yc"]["stalled_reason"] == "pending-aged"
    (item,) = (i for g in page["stalled"] for i in g["items"] if i["source"] == "clip")
    assert item["id"] == "yc:pending-aged" and item["threshold"] == 168 * 3600
    # The same age while the egress is down is the egress's wait, not a stall.
    env = clip_world(homes, chans, egress="pc-down")
    page, rows = clip_rows(homes, env)
    assert rows["yc"]["waiting_on"] == "egress"
    assert rows["yc"]["stalled"] is False
    assert not any(i["source"] == "clip" for g in page["stalled"] for i in g["items"])


# --- the 0019 item record: every item has every record field --------------------

RECORD_FIELDS = (
    "acceptance",
    "origin",
    "state",
    "fingerprint",
    "thread",
    "stage",
    "profile",
)
A2A_NAMES = {
    "submitted",
    "working",
    "input-required",
    "auth-required",
    "completed",
    "failed",
    "canceled",
    "rejected",
}


def all_source_items():
    fs = fleet_status
    door = [
        {"ref": "0123456789abcdef", "state": "drive-pending", "fingerprint": "sha256:0"}
    ]
    devclaw = [
        {"id": "devclaw:g1", "store": "devclaw", "ref": "o/r#1", "state": "blocked"}
    ]
    job = {
        "id": "jobq:j1",
        "store": "jobq",
        "ref": "j1",
        "stage": "queued",
        "state": "submitted",
        "kind": "video",
        "thread": "t-1",
        "fingerprint": "fp-1",
    }
    unrouted = {
        "items": [{"fingerprint": "u1", "agent": "kit", "day": "d", "filed": "R-9"}]
    }
    ledger = [{"kind": "alert", "id": 1, "title": "t"}]
    return (
        fs.job_items({"jobs": [job]})
        + fs.doc_door_items(door)
        + fs.devclaw_items(devclaw)
        + fs.unrouted_items(unrouted)
        + fs.finance_items_from(ledger, {})[0]
    )


def test_every_item_carries_every_0019_record_field_null_when_absent():
    items = all_source_items()
    assert {i["source"] for i in items} == {
        "jobq",
        "doc-door",
        "devclaw",
        "unrouted",
        "finance",
    }
    for item in items:
        assert set(RECORD_FIELDS) <= set(item), item["id"]
        assert item["state"] is None or item["state"] in A2A_NAMES
    bare = next(i for i in items if i["source"] == "finance")
    for key in ("acceptance", "origin", "state", "fingerprint", "thread", "stage"):
        assert bare[key] is None
    assert bare["profile"] == {"id": "finance", "version": "1"}


def test_item_fields_are_carried_through_and_native_states_mapped_to_a2a():
    got = {i["source"]: i for i in all_source_items()}
    job = got["jobq"]
    assert (job["stage"], job["state"], job["thread"]) == ("queued", "submitted", "t-1")
    assert job["fingerprint"] == "fp-1" and job["profile"] is None
    assert "native_state" not in job
    door = got["doc-door"]
    assert door["state"] == "working" and door["native_state"] == "drive-pending"
    assert door["fingerprint"] == "sha256:0"
    assert door["profile"] == {"id": "mail-doc", "version": "1"}
    assert got["devclaw"]["state"] == "input-required"
    assert got["devclaw"]["profile"] == {"id": "build", "version": "1"}
    assert got["unrouted"]["state"] == "working"
    assert got["unrouted"]["native_state"] == "filed R-9"
    assert got["unrouted"]["fingerprint"] == "u1"


def test_an_unmapped_native_state_is_null_with_the_native_name_kept():
    item = fleet_status.envelope_item(
        {"owner": "o", "class": "dev", "store": "devclaw"},
        "devclaw",
        "goal",
        "x",
        title="t",
        state="weird",
        profile={"id": "idea", "version": "8"},
    )
    assert item["state"] is None and item["native_state"] == "weird"
    assert item["profile"] == {"id": "idea", "version": "8"}


# --- the pipeline view: one row per item type x stage (0019, issue 823) -----------

PIPELINE_IDS = (
    "ask:capture",
    "idea:capture",
    "ops:capture",
    "alert:capture",
    "scout:evaluate",
    "idea:evaluate",
    "finance:evaluate",
    "ask:shape",
    "idea:shape",
    "build:shape",
    "build:build",
    "clip:build",
    "ops:build",
    "ask:build",
    "clip:deliver",
    "doc:deliver",
    "build:deliver",
    "ops:deliver",
    "ask:learn",
)
PIPELINE_KEYS = {
    "id",
    "type",
    "stage",
    "owner",
    "stores",
    "count",
    "oldest_age_s",
    "threshold_s",
    "read",
    "reason",
    "stalled",
}
STAGES = ("capture", "evaluate", "shape", "build", "deliver", "learn")
TYPES = ("build", "idea", "scout", "clip", "finance", "doc", "ask", "alert", "ops")


def pipeline_by_id(page):
    return {q["id"]: q for q in page["pipeline"]}


def test_pipeline_has_one_row_per_type_and_stage_in_stage_order(homes):
    assert homes.run(side_home(homes), FLEET_NOW=str(NOW)).returncode == 0
    page = status(homes)
    assert page["schema"] == "fleet-status-page.v1"  # `pipeline` is an optional key
    assert sorted(q["id"] for q in page["pipeline"]) == sorted(PIPELINE_IDS)
    ranks = [STAGES.index(q["stage"]) for q in page["pipeline"]]
    assert ranks == sorted(ranks) and set(ranks) == set(range(6))
    for q in page["pipeline"]:
        assert set(q) == PIPELINE_KEYS
        assert q["id"] == f"{q['type']}:{q['stage']}" and q["type"] in TYPES
        assert q["stores"] and (q["owner"] is None or isinstance(q["owner"], str))


def test_each_legacy_store_feeds_the_rows_of_its_own_records(homes):
    assert homes.run(side_home(homes), FLEET_NOW=str(NOW)).returncode == 0
    page = status(homes)
    got = pipeline_by_id(page)
    assert got["build:build"]["stores"] == ["gh", "backlog-dispatch", "devclaw"]
    # Shape counts the captain-held records, Build the queued and in-flight ones
    assert [q["id"] for q in page["pipeline"] if "backlog-dispatch" in q["stores"]] == [
        "build:shape",
        "build:build",
    ]
    assert [q["id"] for q in page["pipeline"] if "devclaw" in q["stores"]] == [
        "build:build"
    ]


def build_world(homes, records, issues, envelopes):
    """Records of o/alpha, its open issues, and a devclaw export: the three
    stores that count into `build:build`."""
    vps, env = shape_world(homes, records, issues)
    feed = homes.tmp / "devclaw.json"
    feed.write_text(json.dumps(envelopes))
    return vps, {**env, "FLEET_NOW": str(NOW), "FLEET_DEVCLAW_CMD": f"cat {feed}"}


def test_a_backlog_record_or_devclaw_goal_with_no_issue_is_its_own_build_item(homes):
    vps, env = build_world(
        homes,
        [
            task("linked", repo="o/alpha", links="https://github.com/o/alpha/issues/7"),
            task("bare", repo="o/alpha", created="2027-01-10"),
        ],
        [gh_issue(7, 2 * DAY, ["bug"])],
        [
            devclaw_envelope("on-issue", "2027-01-15T07:00:00Z", refs=["o/alpha#7"]),
            devclaw_envelope("bare", "2027-01-15T07:00:00Z", refs=[]),
        ],
    )
    assert homes.run(vps, **env).returncode == 0
    row = pipeline_by_id(status(homes))["build:build"]
    assert row["read"] is True and row["reason"] is None
    # the issue, the unlinked record and the unlinked goal: three items, not five
    assert row["count"] == 3
    assert row["oldest_age_s"] == 5 * DAY + 8 * 3600  # the bare record, 2027-01-10


def test_a_record_linking_an_issue_that_is_not_open_is_its_own_item(homes):
    vps, env = build_world(
        homes,
        [task("gone", repo="o/alpha", links="https://github.com/o/alpha/issues/99")],
        [gh_issue(7, 2 * DAY, ["bug"])],
        [],
    )
    assert homes.run(vps, **env).returncode == 0
    assert pipeline_by_id(status(homes))["build:build"]["count"] == 2


def test_stalled_counts_only_the_items_the_build_row_counts(homes):
    vps, env = build_world(
        homes,
        [
            task(
                "linked",
                state="in_flight",
                repo="o/alpha",
                created="2026-12-01",
                links="https://github.com/o/alpha/issues/7",
            ),
            task("bare", state="in_flight", repo="o/alpha", created="2026-12-01"),
        ],
        [gh_issue(7, 2 * DAY, ["bug"])],
        [],
    )
    assert homes.run(vps, **env).returncode == 0
    page = status(homes)
    assert pipeline_by_id(page)["build:build"]["stalled"] == 1


def test_the_ask_row_threshold_is_the_inbox_rule_never_the_unrouted_dead_man_window(
    homes,
):
    home = side_home(homes)
    inbox_note(home, "1-held", NOW - 30 * 3600)
    path = unrouted_state(homes, NOW - 3600, [])
    env = {"FLEET_NOW": str(NOW), "FLEET_UNROUTED_STATE": str(path)}
    assert homes.run(home, **env).returncode == 0
    row = pipeline_by_id(status(homes))["ask:capture"]
    assert row["read"] is True, row["reason"]
    assert row["oldest_age_s"] == 30 * 3600
    assert row["threshold_s"] == 48 * 3600  # not the unrouted check's 26h window
    assert row["stalled"] == 0


def test_a_build_row_is_unread_when_devclaw_is_not_read(homes):
    vps, env = shape_world(
        homes, [task("t", repo="o/alpha")], [gh_issue(6, 2 * DAY, ["bug"])]
    )
    assert homes.run(vps, **env).returncode == 0
    row = pipeline_by_id(status(homes))["build:build"]
    assert row["read"] is False and row["count"] is None
    assert row["reason"] == "devclaw: FLEET_DEVCLAW_CMD is not set"


def test_a_project_whose_issue_list_hits_the_limit_is_unread_not_capped(homes):
    vps, env = build_world(
        homes,
        [task("t", repo="o/alpha")],
        [gh_issue(n, DAY + n, ["bug"]) for n in range(1, 201)],
        [],
    )
    assert homes.run(vps, **env).returncode == 0
    page = status(homes)
    build_row = pipeline_by_id(page)["build:build"]
    assert build_row["read"] is False and build_row["count"] is None
    assert build_row["oldest_age_s"] is None
    assert "o/alpha hit the 200-issue limit" in build_row["reason"]
    shape = pipeline_by_id(page)["build:shape"]
    assert shape["read"] is False and shape["count"] is None
    assert "o/alpha hit the 200-issue limit" in shape["reason"]


def test_an_unread_row_says_why_with_null_numbers_never_zero(homes):
    assert homes.run(side_home(homes), FLEET_NOW=str(NOW)).returncode == 0
    got = pipeline_by_id(status(homes))
    unread = [q for q in got.values() if not q["read"]]
    assert {"ops:capture", "idea:evaluate", "ops:deliver", "ask:learn"} <= {
        q["id"] for q in unread
    }
    for q in unread:
        assert q["reason"], q["id"]
        assert q["count"] is None and q["oldest_age_s"] is None, q["id"]
        assert q["stalled"] is None, q["id"]
    assert got["finance:evaluate"]["reason"] == "FLEET_FINANCE_CMD is not set"
    for q in got.values():
        if q["read"]:
            assert q["reason"] is None


def test_a_read_row_counts_and_ages_while_an_unread_one_stays_null(homes):
    feed = homes.tmp / "finance.json"
    feed.write_text(
        json.dumps(
            [
                {"kind": "alert", "id": "a", "title": "A", "since": "2027-01-10"},
                {"kind": "alert", "id": "b", "title": "B", "since": "2027-01-12"},
            ]
        )
    )
    env = {"FLEET_NOW": str(NOW), "FLEET_FINANCE_CMD": f"cat {feed}"}
    assert homes.run(side_home(homes), **env).returncode == 0
    got = pipeline_by_id(status(homes))
    fin = got["finance:evaluate"]
    assert fin["read"] is True and fin["reason"] is None
    assert fin["stores"] == ["finance-db"] and fin["owner"] == "finance"
    assert fin["count"] == 2 and fin["stalled"] == 2  # both past finance.hours
    assert fin["oldest_age_s"] == 5 * DAY + 8 * 3600  # 2027-01-10
    bad = got["ops:capture"]
    assert bad["read"] is False and bad["count"] is None


def test_a_row_fed_by_two_stores_is_unread_when_either_is_unread(homes):
    ledger = homes.tmp / "kit/needs-you/open.json"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(json.dumps([{"id": "a", "ask": "First?"}]))
    env = {"FLEET_NOW": str(NOW), "FLEET_NEEDS_YOU_LEDGER": str(ledger)}
    assert homes.run(side_home(homes), **env).returncode == 0
    row = pipeline_by_id(status(homes))["ask:shape"]
    assert row["stores"] == ["kit-notes", "needs-you"]
    # needs-you is read, Kit's held items are not: never a partial sum.
    assert row["read"] is False and row["count"] is None
    assert row["reason"] == "kit-notes: FLEET_KIT_HELD_CMD is not set"


def test_a_withheld_item_still_counts_in_its_read_row(homes):
    feed = homes.tmp / "finance.json"
    feed.write_text(
        json.dumps(
            [
                {"kind": "alert", "id": "a", "title": "A", "since": "2027-01-10"},
                {
                    "kind": "alert",
                    "id": "b",
                    "title": "key ghp_" + "a" * 30,
                    "since": "2027-01-08",
                },
            ]
        )
    )
    env = {"FLEET_NOW": str(NOW), "FLEET_FINANCE_CMD": f"cat {feed}"}
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert [i["id"] for i in page["items"] if i["store"] == "finance-db"] == [
        "finance-db:alert/a"
    ]
    fin = pipeline_by_id(page)["finance:evaluate"]
    assert fin["read"] is True and fin["count"] == 2
    assert fin["oldest_age_s"] == 7 * DAY + 8 * 3600  # the withheld item, 2027-01-08
    # Both are past finance.hours: the withheld one keeps its stalled row (and the
    # count) but not its text.
    group = next(g for g in page["stalled"] if g["owner"] == "finance")
    assert {i["id"]: i["title"] for i in group["items"]} == {
        "alert/a": "A",
        "alert/b": "withheld finance item",
    }
    assert fin["stalled"] == 2


def test_an_issue_in_shape_is_counted_in_shape_not_again_in_build(homes):
    vps, env = build_world(
        homes,
        [task("t", repo="o/alpha", links="https://github.com/o/alpha/issues/6")],
        [gh_issue(5, 5 * DAY, ["intake:ask"]), gh_issue(6, 2 * DAY, ["bug"])],
        [],
    )
    assert homes.run(vps, **env).returncode == 0
    got = pipeline_by_id(status(homes))
    assert got["build:build"]["read"] is True
    assert got["build:build"]["count"] == 1
    assert got["build:build"]["oldest_age_s"] == 2 * DAY


def stalled_config_with(homes, **blocks):
    cfg = json.loads((DIR / "fleet-stalled.json").read_text())
    for key, fields in blocks.items():
        cfg[key].update(fields)
    path = homes.tmp / "stalled.json"
    path.write_text(json.dumps(cfg))
    return {"FLEET_STALLED_CONFIG": str(path)}


def test_a_row_owner_is_the_one_its_stalled_rules_are_configured_with(homes):
    assert homes.run(side_home(homes), FLEET_NOW=str(NOW)).returncode == 0
    got = pipeline_by_id(status(homes))
    # fleet-stalled.json: shape owner firstmate, installed ops, doc_door life,
    # github default_owner dev, finance finance; jobq has no owner there
    assert got["build:shape"]["owner"] == "firstmate"
    assert got["build:deliver"]["owner"] == "ops"
    assert got["doc:deliver"]["owner"] == "life"
    assert got["build:build"]["owner"] == "dev"
    assert got["ops:build"]["owner"] is None
    assert got["finance:evaluate"]["owner"] == "finance"


def test_a_row_owner_follows_the_config_and_is_null_when_its_stores_disagree(homes):
    env = stalled_config_with(
        homes, installed={"owner": "dev"}, devclaw={"owner": "ops"}
    )
    assert homes.run(side_home(homes), FLEET_NOW=str(NOW), **env).returncode == 0
    got = pipeline_by_id(status(homes))
    assert got["build:deliver"]["owner"] == "dev"
    # gh (dev) and devclaw (ops) count into build:build: no single owner
    assert got["build:build"]["owner"] is None


def test_a_dead_man_and_a_failed_job_are_alerts_not_queue_stalls(homes):
    unrouted = unrouted_state(homes, NOW - 2 * DAY, [UNROUTED_ITEM])
    jobs = homes.tmp / "jobs.json"
    job = {"kind": "video", "attempts": 0, "queued_at": NOW - DAY // 2}
    jobs.write_text(
        json.dumps(
            {
                "schema": "jobq-list.v1",
                "max_attempts": 3,
                "jobs": [
                    jobq_row(
                        "spent",
                        "failed",
                        **{**job, "attempts": 3, "finished_at": NOW - 5000},
                    ),
                    jobq_row(
                        "waiting", "queued", **{**job, "queued_at": NOW - 2 * DAY}
                    ),
                ],
            }
        )
    )
    env = {
        **clip_world(homes, {n: clip_channel() for n in CLIP_LIVE}),
        "FLEET_UNROUTED_STATE": str(unrouted),
        "FLEET_JOBS_CMD": f"cat {jobs}",
    }
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    got = pipeline_by_id(page)
    # the late check and the spent job are stalled rows of the page ...
    assert {(r["source"], r["id"]) for r in flat_stalled(page)} >= {
        ("unrouted", "unrouted-check"),
        ("job", "spent"),
        ("job", "waiting"),
    }
    # ... counted in the alert row, never in the queue they were raised on
    assert got["ops:build"]["count"] == 1 and got["ops:build"]["stalled"] == 1
    assert got["ask:capture"]["count"] == 1 and got["ask:capture"]["stalled"] == 0
    alerts = got["alert:capture"]
    assert alerts["read"] is True and alerts["count"] == 2 and alerts["stalled"] == 2
    assert alerts["oldest_age_s"] == 2 * DAY
    for q in got.values():
        if q["stalled"] is not None:
            assert q["stalled"] <= q["count"], q["id"]


def test_a_queued_job_at_its_attempt_limit_is_an_alert_not_a_build_item(homes):
    jobs = homes.tmp / "jobs.json"
    job = {"kind": "video", "attempts": 0, "queued_at": NOW - 600}
    jobs.write_text(
        json.dumps(
            {
                "schema": "jobq-list.v1",
                "max_attempts": 3,
                "jobs": [
                    jobq_row("x", "queued", **{**job, "attempts": 3}),
                    jobq_row("y", "queued", **job),
                ],
            }
        )
    )
    env = {
        **clip_world(homes, {n: clip_channel() for n in CLIP_LIVE}),
        "FLEET_UNROUTED_STATE": str(unrouted_state(homes, NOW - 600, [])),
        "FLEET_JOBS_CMD": f"cat {jobs}",
    }
    assert homes.run(side_home(homes), **env).returncode == 0
    got = pipeline_by_id(status(homes))
    assert got["ops:build"]["count"] == 1 and got["ops:build"]["stalled"] == 0
    assert got["alert:capture"]["count"] == 1
    assert got["alert:capture"]["stalled"] == 1


def test_a_clip_channel_rule_is_an_alert_not_a_stalled_buffer_item(homes):
    channels = {
        n: clip_channel(buffer_waiting=0, last_post=clip_iso(3 * DAY))
        if n == "cosmos"
        else clip_channel()
        for n in CLIP_LIVE
    }
    jobs = homes.tmp / "jobs.json"
    jobs.write_text(
        json.dumps({"schema": "jobq-list.v1", "max_attempts": 3, "jobs": []})
    )
    env = {
        **clip_world(homes, channels),
        "FLEET_UNROUTED_STATE": str(unrouted_state(homes, NOW - 600, [])),
        "FLEET_JOBS_CMD": f"cat {jobs}",
    }
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    got = pipeline_by_id(page)
    assert any(
        r["source"] == "clip" and r["reason"] == "no-post" for r in flat_stalled(page)
    )
    buffer = got["clip:deliver"]
    assert buffer["read"] is True and buffer["count"] == 12 and buffer["stalled"] == 0
    assert got["alert:capture"]["read"] is True
    assert got["alert:capture"]["count"] == 1 and got["alert:capture"]["stalled"] == 1
    for q in got.values():
        if q["stalled"] is not None:
            assert q["stalled"] <= q["count"], q["id"]


def test_the_alert_row_is_unread_when_a_source_of_its_alerts_is_unread(homes):
    jobs = homes.tmp / "jobs.json"
    jobs.write_text(
        json.dumps({"schema": "jobq-list.v1", "max_attempts": 3, "jobs": []})
    )
    env = {"FLEET_NOW": str(NOW), "FLEET_JOBS_CMD": f"cat {jobs}"}
    assert homes.run(side_home(homes), **env).returncode == 0
    alerts = pipeline_by_id(status(homes))["alert:capture"]
    assert alerts["read"] is False and alerts["count"] is None
    assert alerts["stalled"] is None
    assert alerts["reason"].startswith("unrouted: ")
    assert "jobq" not in alerts["reason"]


def test_a_source_read_as_empty_is_zero_and_read(homes):
    feed = homes.tmp / "finance.json"
    feed.write_text("[]")
    env = {"FLEET_NOW": str(NOW), "FLEET_FINANCE_CMD": f"cat {feed}"}
    assert homes.run(side_home(homes), **env).returncode == 0
    got = pipeline_by_id(status(homes))["finance:evaluate"]
    assert got["read"] is True and got["count"] == 0 and got["oldest_age_s"] is None


def test_a_scout_block_without_judge_hours_leaves_the_scout_row_unread(homes):
    cfg = json.loads((DIR / "fleet-stalled.json").read_text())
    del cfg["scout"]["judge_hours"]
    path = homes.tmp / "stalled.json"
    path.write_text(json.dumps(cfg))
    home = side_home(homes)
    assert (
        homes.run(home, FLEET_NOW=str(NOW), FLEET_STALLED_CONFIG=str(path)).returncode
        == 0
    )
    rows = [q for q in status(homes)["pipeline"] if q["type"] == "scout"]
    assert rows
    assert all(q["threshold_s"] is None for q in rows)


# --- the fleet decay alerts' gauges and self-check (issue 793) -------------------


def prom_values(homes):
    """fleet.prom as {series: float}; lag days are fractional."""
    parsed = {}
    for line in (homes.prom / "fleet.prom").read_text().splitlines():
        if line and not line.startswith("#"):
            name, value = line.rsplit(" ", 1)
            parsed[name] = float(value)
    return parsed


NOTE_COUNT = 'fleet_stalled_items{source="note"}'
NOTE_AGE = 'fleet_stalled_oldest_age_seconds{source="note"}'


def test_a_backdated_note_publishes_the_stalled_note_gauges_and_clears(homes):
    home = side_home(homes)
    inbox_note(home, "1-old", NOW - 8 * DAY)
    inbox_note(home, "2-aged", NOW - 3 * DAY)
    inbox_note(home, "3-fresh", NOW - 3600)
    assert homes.run(home).returncode == 0
    values = prom_values(homes)
    assert values[NOTE_COUNT] == 2
    assert values[NOTE_AGE] == 8 * DAY  # over the 7-day inbox-notes-stalled line
    # Acknowledged (moved to handled/): the count and the age fall back.
    (home / "state/inbox/handled").mkdir()
    for name in ("1-old", "2-aged"):
        (home / f"state/inbox/{name}.note").rename(
            home / f"state/inbox/handled/{name}.note"
        )
    assert homes.run(home).returncode == 0
    values = prom_values(homes)
    assert values[NOTE_COUNT] == 0 and values[NOTE_AGE] == 0


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 directory")
def test_an_unreadable_inbox_publishes_no_note_gauge(homes):
    # No series rather than a 0 that reads as "nothing waiting": the self-check
    # then says "no data".
    home = side_home(homes)
    inbox_note(home, "1-old", NOW - 8 * DAY)
    inbox = home / "state/inbox"
    inbox.chmod(0o000)
    try:
        assert homes.run(home).returncode == 0
    finally:
        inbox.chmod(0o755)
    values = prom_values(homes)
    assert NOTE_COUNT not in values and NOTE_AGE not in values


def test_a_backdated_announced_day_publishes_the_judge_lag_and_clears(homes):
    state = scout_days(homes, {"2026-11-27": ["harness\tgh:a x y"]}, sent_age=3 * DAY)
    judge = homes.tmp / "fm"
    (judge / "data/scout").mkdir(parents=True)
    (judge / "data/scout/judged.tsv").write_text("2026-11-26\tgh:a\taccept\n")
    env = {"FLEET_SCOUT_STATE": str(state), "FLEET_SCOUT_JUDGE": str(judge)}
    assert homes.run(side_home(homes), **env).returncode == 0
    assert status(homes)["stalled_sources"]["scout_judge"]["lag_days"] == 3
    assert prom_values(homes)["fleet_scout_judge_lag_days"] == 3
    with (judge / "data/scout/judged.tsv").open("a") as fh:
        fh.write("2026-11-27\tgh:a\tdrop\n")
    assert homes.run(side_home(homes), **env).returncode == 0
    assert prom_values(homes)["fleet_scout_judge_lag_days"] == 0


def test_the_judge_lag_counts_from_the_newest_judged_day(homes):
    scout_days(homes, {"2026-11-20": ["harness\tgh:a x y"]}, sent_age=10 * DAY)
    scout_days(homes, {"2026-11-25": ["harness\tgh:a x y"]}, sent_age=6 * DAY)
    scout_days(homes, {"2026-11-26": ["harness\tgh:a x y"]}, sent_age=3 * DAY)
    state = scout_days(homes, {"2026-11-27": ["harness\tgh:a x y"]}, sent_age=DAY)
    judge = homes.tmp / "fm"
    (judge / "data/scout").mkdir(parents=True)
    (judge / "data/scout/judged.tsv").write_text("2026-11-25\tgh:a\taccept\n")
    env = {"FLEET_SCOUT_STATE": str(state), "FLEET_SCOUT_JUDGE": str(judge)}
    assert homes.run(side_home(homes), **env).returncode == 0
    source = status(homes)["stalled_sources"]["scout_judge"]
    # 11-26 and 11-27 wait behind the newest judged day: 3 days, from 11-26.
    # The 10-day-old hole at 11-20 is a stalled row, not lag.
    assert (source["open"], source["oldest"]) == (3, NOW - 10 * DAY)
    assert source["lag_days"] == 3
    assert prom_values(homes)["fleet_scout_judge_lag_days"] == 3
    # Judging the newest day alone makes the judge current; 11-20 and 11-26
    # stay stalled.
    with (judge / "data/scout/judged.tsv").open("a") as fh:
        fh.write("2026-11-27\tgh:a\tdrop\n")
    assert homes.run(side_home(homes), **env).returncode == 0
    assert prom_values(homes)["fleet_scout_judge_lag_days"] == 0
    assert [r["id"] for r in judge_rows(status(homes))] == ["2026-11-20", "2026-11-26"]


def test_an_unread_judge_publishes_no_lag_gauge(homes):
    assert homes.run(side_home(homes)).returncode == 0
    assert "fleet_scout_judge_lag_days" not in prom_values(homes)


# --- queue runway ------------------------------------------------------------


def merged_event(task_id, ts):
    return {"v": 1, "ts": ts, "event": "task.merged", "task": task_id}


def test_queue_runway_publishes_with_the_summary(homes):
    vps = status_home(
        homes.tmp,
        "fm-vps",
        [task("a1"), task("a2", state="in_flight"), task("a3", kind="ops")],
        ledger=[merged_event("m1", NOW - 3600), merged_event("m2", NOW - 7200)],
    )
    metrics = homes.out / "metrics"
    metrics.mkdir()
    resets = NOW + 3 * 86400
    (metrics / "quota-snapshot.json").write_text(
        json.dumps(
            {
                "schema": "fleet-quota-snapshot.v1",
                "generated_epoch": NOW - 60,
                "windows": {
                    "seven_day": {"percent_remaining": 40, "resets_at": resets}
                },
            }
        )
    )
    (metrics / "quota.jsonl").write_text(
        "".join(
            json.dumps({"ts": ts, "slot": 1, "seven_day": {"percent_used": pct}}) + "\n"
            for ts, pct in ((NOW - 8 * 86400, 10), (NOW - 600, 20))
        )
    )
    result = homes.run(vps)
    assert result.returncode == 0, result.stderr
    block = homes.published()["queue_runway"]
    assert block["schema"] == "fleet-queue-runway.v1"
    assert block["computed_epoch"] == NOW
    assert block["workable_queue"] == 2
    assert block["host_steps_waiting"] == 1
    assert block["inputs"]["merges_7d"] == 2
    assert block["yield_per_percent"] == 0.2  # 2 merges / 10 percent
    assert block["capacity"] == 8.0  # 40 percent x 0.2
    assert block["balance"] == 6.0
    assert block["unknown"] == {}


def test_queue_runway_names_a_missing_quota_input_and_never_zeroes_it(homes):
    vps = status_home(
        homes.tmp, "fm-vps", [task("a1")], ledger=[merged_event("m1", NOW - 60)]
    )
    result = homes.run(vps)
    assert result.returncode == 0, result.stderr
    block = homes.published()["queue_runway"]
    assert block["workable_queue"] == 1
    assert block["inputs"]["merges_7d"] == 1
    for field in ("yield_per_percent", "capacity", "balance", "clear_by_epoch"):
        assert block[field] is None
        assert block["unknown"][field] == "the quota history is unreadable"
    assert block["clear_by_state"] == "unknown"


def test_a_failing_runway_helper_publishes_a_null_queue_runway(homes):
    vps = status_home(homes.tmp, "fm-vps", [task("a1")])
    broken = homes.tmp / "broken.py"
    broken.write_text("raise SystemExit(1)\n")
    result = homes.run(vps, FLEET_QUEUE_RUNWAY=str(broken))
    assert result.returncode == 0, result.stderr
    assert "queue_runway.py failed" in result.stderr
    assert homes.published()["queue_runway"] is None
    assert homes.published()["status_page"]["records"]


def test_a_runway_holding_a_credential_is_not_published(homes):
    vps = status_home(homes.tmp, "fm-vps", [task("a1")])
    leaky = homes.tmp / "leaky.py"
    leaky.write_text('import json\nprint(json.dumps({"x": "ghp_' + "a" * 36 + '"}))\n')
    result = homes.run(vps, FLEET_QUEUE_RUNWAY=str(leaky))
    assert result.returncode == 0, result.stderr
    assert "looks like it holds a credential" in result.stderr
    assert homes.published()["queue_runway"] is None


MEASURES_HELPER = DIR / "decision_measures.py"


def measures_world(homes, this_reached, last_reached):
    """A fake fleet-policy answering `register --json` (fleet-register.v1), and
    the env that runs the real decision_measures.py against it as the
    publisher's FLEET_MEASURES_CMD."""
    fake = homes.tmp / "fleet-policy"
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "cur = 'current' in sys.argv\n"
        "print(json.dumps({'schema': 'fleet-register.v1', 'numbers': {\n"
        "  'week': '2026-W50' if cur else '2026-W49',\n"
        "  'from': '2026-12-07' if cur else '2026-11-30',\n"
        "  'to': '2026-12-13' if cur else '2026-12-06',\n"
        "  'complete': not cur, 'recorded': True,\n"
        f"  'reached_him': {this_reached} if cur else {last_reached},\n"
        "  'reached_him_by_actor': {'agent': 1}, 'reached_him_by_home': {'fm-vps': 1},\n"
        "  'answered': 4, 'picked_recommendation': 3,\n"
        "  'recommendation_pick_rate': 0.75, 'reversals': 1}}))\n"
    )
    fake.chmod(0o755)
    return {
        "FLEET_NOW": str(NOW),
        "FLEET_POLICY_BIN": str(fake),
        "FLEET_MEASURES_CMD": f"python3 {MEASURES_HELPER}",
    }


def test_an_unset_measures_source_is_read_false_not_zero(homes):
    assert homes.run(side_home(homes), FLEET_NOW=str(NOW)).returncode == 0
    page = status(homes)
    assert page["schema"] == "fleet-status-page.v1"
    assert page["decision_measures"] == {
        "read": False,
        "reason": "FLEET_MEASURES_CMD is not set",
    }
    assert page["errors"] == []


def test_the_page_carries_the_decision_measures_of_both_weeks(homes):
    env = measures_world(homes, this_reached=7, last_reached=82)
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    measures = page["decision_measures"]
    assert measures["read"] is True
    assert measures["target"]["under_per_week"] == 10
    assert measures["target"]["by"] == "2026-12-21"
    assert measures["this_week"]["week"] == "2026-W50"
    assert measures["this_week"]["reached_him"] == 7
    assert measures["last_week"]["week"] == "2026-W49"
    assert measures["last_week"]["reached_him"] == 82
    assert measures["last_week"]["recommendation_pick_rate"] == 0.75
    assert measures["last_week"]["reversals"] == 1
    assert measures["last_week"]["reached_him_by_actor"] == {"agent": 1}
    assert page["errors"] == []


def test_a_missing_fleet_policy_publishes_read_false_weeks(homes):
    env = measures_world(homes, 7, 82)
    env["FLEET_POLICY_BIN"] = str(homes.tmp / "nowhere")
    assert homes.run(side_home(homes), **env).returncode == 0
    measures = status(homes)["decision_measures"]
    assert measures["read"] is False
    assert measures["this_week"]["read"] is False
    assert "reached_him" not in measures["this_week"]


def test_a_failing_measures_command_is_read_false_with_an_error(homes):
    env = {"FLEET_NOW": str(NOW), "FLEET_MEASURES_CMD": "false"}
    assert homes.run(side_home(homes), **env).returncode == 0
    page = status(homes)
    assert page["decision_measures"] == {
        "read": False,
        "reason": "decision measures unreadable",
    }
    assert page["errors"] == ["decision measures unreadable (CalledProcessError)"]
    feed = homes.tmp / "not-an-object.json"
    feed.write_text("[]")
    env["FLEET_MEASURES_CMD"] = f"cat {feed}"
    assert homes.run(side_home(homes), **env).returncode == 0
    assert status(homes)["decision_measures"]["read"] is False


# --- queue truth: queued rows and ready issues that disagree (issue 1020) -------


def ready_issue(number, labels=("ready",)):
    return {**gh_issue(number, 2 * DAY, list(labels)), "title": f"Issue {number}"}


def queue_truth_world(homes):
    """One home's backlog and o/alpha's open issues, one of each case."""
    records = [
        task("closed", repo="o/alpha", title="alpha#1 fix the closed one"),
        task("unlabelled", repo="o/alpha", title="alpha#2"),
        task("good", repo="o/alpha", title="alpha#3"),
        task(
            "held",
            repo="o/alpha",
            title="alpha#4",
            held="yes",
            hold_kind="captain",
            hold_reason="pick a or b",
        ),
        task("prose", repo="o/alpha", title="Bump the shell fix (alpha#12) next"),
        task("linked", repo="o/alpha", links="https://github.com/o/alpha/issues/6"),
        task("elsewhere", repo="o/alpha", title="beta#3"),
        task("not-ship", repo="o/alpha", kind="ops", title="rotate a key"),
        task("flying", state="in_flight", repo="o/alpha", title="alpha#10"),
        task(
            "done-recent",
            state="done",
            repo="o/alpha",
            closed="2027-01-14",
            title="alpha#5 https://github.com/o/alpha/pull/50",
        ),
        task(
            "done-old",
            state="done",
            repo="o/alpha",
            closed="2027-01-01",
            title="alpha#7",
        ),
    ]
    issues = [
        ready_issue(2, ()),
        ready_issue(3),
        ready_issue(4, ("hold",)),
        ready_issue(5),
        ready_issue(6),
        ready_issue(7),
        ready_issue(8),
        ready_issue(9, ("bug",)),
        ready_issue(10),
    ]
    return shape_world(homes, records, issues)


def test_queue_truth_lists_each_row_and_ready_issue_that_disagree(homes):
    vps, env = queue_truth_world(homes)
    result = homes.run(vps, **env)
    assert result.returncode == 0, result.stderr
    truth = status(homes)["queue_truth"]
    assert truth["read"] is True and truth["reason"] is None
    rows = truth["rows"]
    assert rows["read"] is True
    got = {o["id"]: (o["issue"], o["reason"]) for o in rows["offenders"]}
    # A held row carries its wait; a good, in-flight, done or non-ship row is fine.
    assert got == {
        "closed": ("o/alpha#1", "not-open"),
        "unlabelled": ("o/alpha#2", "not-ready"),
        "prose": (None, "no-issue"),
        "elsewhere": ("beta#3", "unknown-repo"),
    }
    assert rows["count"] == 4
    unlabelled = next(o for o in rows["offenders"] if o["id"] == "unlabelled")
    assert unlabelled["home_id"] == "fm-vps"
    assert unlabelled["url"] == "https://github.com/o/alpha/issues/2"
    issues = truth["issues"]
    assert issues["read"] is True
    got = {o["issue"]: (o["reason"], o["rows"]) for o in issues["offenders"]}
    # 3 has a queued row, 6 a linked one, 10 an in-flight one; 4 and 9 are not ready.
    assert got == {
        "o/alpha#5": ("row-done", ["fm-vps/done-recent"]),
        "o/alpha#7": ("row-done", ["fm-vps/done-old"]),  # done before the window
        "o/alpha#8": ("no-row", []),
    }
    assert issues["count"] == 3
    # The check wrote nothing to the backlog: only `list` reached the wrapper.
    calls = (vps / "calls.log").read_text().splitlines()
    assert calls and all(c.startswith("list ") for c in calls)
    # The notice's clocks start on the first run that sees offenders.
    clocks = json.loads((homes.tmp / "state/queue-truth-alert.json").read_text())
    assert clocks == {"rows_since": NOW, "issues_since": NOW, "notified": None}


def test_queue_truth_is_unread_never_zero_when_issues_are_not_read(homes):
    assert homes.run(side_home(homes), FLEET_NOW=str(NOW)).returncode == 0
    truth = status(homes)["queue_truth"]
    assert truth["read"] is False
    for side in ("rows", "issues"):
        assert truth[side] == {
            "read": False,
            "reason": "FLEET_GH is empty",
            "count": None,
            "offenders": None,
        }


def test_queue_truth_is_unread_when_an_issue_list_fails(homes):
    vps, env = queue_truth_world(homes)
    stub(homes.tmp / "gh", 'if [ "$1" = issue ]; then exit 1; else echo "[]"; fi\n')
    assert homes.run(vps, **env).returncode == 0
    truth = status(homes)["queue_truth"]
    assert truth["rows"]["read"] is False
    assert truth["rows"]["count"] is None
    assert "issues not read for o/alpha" in truth["issues"]["reason"]


def test_queue_truth_is_unread_when_the_kept_issue_list_is_stale(homes):
    vps, env = queue_truth_world(homes)
    assert homes.run(vps, **env).returncode == 0
    assert status(homes)["queue_truth"]["read"] is True
    # From now on gh cannot list issues; the cache still holds the last list.
    stub(homes.tmp / "gh", 'if [ "$1" = issue ]; then exit 1; else echo "[]"; fi\n')
    assert homes.run(vps, **env, FLEET_NOW=str(NOW + 60)).returncode == 0
    truth = status(homes)["queue_truth"]
    for side in ("rows", "issues"):
        assert truth[side]["read"] is False
        assert truth[side]["count"] is None
        assert "issues not read for o/alpha" in truth[side]["reason"]
    assert status(homes)["stalled_sources"]["shape"]["read"] is False


def test_queue_truth_is_unread_when_a_backlog_list_hits_its_limit(homes):
    tasks = [task(f"t{i}", repo="o/alpha") for i in range(fleet_status.LIST_LIMIT)]
    vps, env = shape_world(homes, tasks, [ready_issue(1)])
    assert homes.run(vps, **env).returncode == 0
    truth = status(homes)["queue_truth"]
    for side in ("rows", "issues"):
        assert truth[side] == {
            "read": False,
            "reason": "fm-vps backlog list hit its 1000-row limit",
            "count": None,
            "offenders": None,
        }


def test_queue_truth_checks_repos_only_old_done_rows_name(homes):
    records = [
        task("good", repo="o/alpha", title="alpha#3"),
        task(
            "done-beta",
            state="done",
            repo="o/beta",
            closed="2027-01-01",
            title="beta#7",
        ),
    ]
    vps, env = shape_world(homes, records, [ready_issue(3), ready_issue(7)])
    assert homes.run(vps, **env).returncode == 0
    page = status(homes)
    truth = page["queue_truth"]
    assert truth["note"] == (
        "a repo no backlog row of any age names in any home is not checked"
    )
    got = {o["issue"]: (o["reason"], o["rows"]) for o in truth["issues"]["offenders"]}
    # The stub lists the same two issues for every repo it is asked about.
    assert got == {
        "o/alpha#7": ("no-row", []),
        "o/beta#3": ("no-row", []),
        "o/beta#7": ("row-done", ["fm-vps/done-beta"]),
    }
    # o/beta has no open or recent row, so it is no project on the page.
    assert [p["github"] for p in page["projects"]] == ["o/alpha"]


def test_an_unreadable_repo_only_old_done_rows_name_is_noted_and_backed_off(homes):
    records = [
        task("good", repo="o/alpha", title="alpha#3"),
        task(
            "done-beta",
            state="done",
            repo="o/beta",
            closed="2027-01-01",
            title="beta#7",
        ),
    ]
    vps, env = shape_world(homes, records, [ready_issue(3), ready_issue(7)])
    log = homes.tmp / "gh.log"
    stub(
        homes.tmp / "gh",
        f'echo "$*" >> {log}\n'
        'case "$*" in *o/beta*) exit 1;; esac\n'
        'if [ "$1" = issue ]; then cat ' + str(homes.tmp / "gh-issues.json") + "\n"
        "else echo '[]'; fi\n",
    )
    env["FLEET_PR_TTL"] = "600"
    assert homes.run(vps, **env).returncode == 0
    truth = status(homes)["queue_truth"]
    # o/beta (issues disabled, say) never reads; o/alpha is still checked.
    assert truth["read"] is True
    assert truth["rows"]["count"] == 0
    got = {o["issue"]: o["reason"] for o in truth["issues"]["offenders"]}
    assert got == {"o/alpha#7": "no-row"}
    assert "issues not read for o/beta" in truth["note"]
    assert "o/beta" not in (truth["rows"]["reason"] or "")
    assert log.read_text().count("o/beta") == 1
    # Within FLEET_PR_TTL the failed repo is not asked again.
    assert homes.run(vps, **env, FLEET_NOW=str(NOW + 60)).returncode == 0
    assert log.read_text().count("o/beta") == 1
    assert homes.run(vps, **env, FLEET_NOW=str(NOW + 600)).returncode == 0
    assert log.read_text().count("o/beta") == 2


def test_a_queued_row_naming_an_unread_old_repo_leaves_the_rows_side_unread(homes):
    records = [
        task("good", repo="o/alpha", title="alpha#3"),
        task("odd", repo="o/alpha", links="https://github.com/o/beta/issues/7"),
        task(
            "done-beta",
            state="done",
            repo="o/beta",
            closed="2027-01-01",
            title="beta#7",
        ),
    ]
    vps, env = shape_world(homes, records, [ready_issue(3)])
    stub(
        homes.tmp / "gh",
        'case "$*" in *o/beta*) exit 1;; esac\n'
        'if [ "$1" = issue ]; then cat ' + str(homes.tmp / "gh-issues.json") + "\n"
        "else echo '[]'; fi\n",
    )
    assert homes.run(vps, **env).returncode == 0
    truth = status(homes)["queue_truth"]
    assert truth["rows"]["read"] is False
    assert truth["rows"]["reason"] == "issues not read for o/beta"
    assert truth["issues"]["read"] is True


def test_queue_truth_is_unread_when_a_home_backlog_is_unreadable(homes):
    vps, env = queue_truth_world(homes)
    stub(vps / "bin/fm-tasks-axi.sh", "exit 2\n")
    assert homes.run(vps, **env).returncode == 0
    truth = status(homes)["queue_truth"]
    for side in ("rows", "issues"):
        assert truth[side]["read"] is False
        assert truth[side]["count"] is None
        assert "backlog is unreadable" in truth[side]["reason"]
