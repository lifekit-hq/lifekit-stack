"""kit-relay's `steps` verb: Kit's count of the fleet's closed steps for its monthly review.

Intent (the owner's lens-loop spec, Dec 25, 2026): the first-Sunday monthly review sets the
fleet's steps closed in Infinitary last month against the month before. The relay's other
verbs and its stand-ins are test_kit_relay.py's. Here the stand-in infinitary-axi also
answers `api inf:sql:query`, run with sqlite3 on a small record holding the columns of the
app's published view v_tasks_v1. The rows carry the kind, status and closed_reason pairs the
app's record holds, so each one the count must leave out is one the record writes.
"""

# ruff: noqa: F401, F811 - the shared fixtures are imported, then named as arguments
import datetime
import json
import sqlite3
import subprocess
import zoneinfo

import pytest
from test_kit_relay import (
    CLIENT,
    CONF,
    FAKE_AXI,
    FAKE_SSH_FORCED,
    Relay,
    lines,
    recording_ssh,
    write_exec,
)

# v_tasks_v1's columns as the Infinitary app publishes the view.
TASK_VIEW_COLUMNS = (
    "task_id key project_key parent_id kind status activity closed_reason title goal"
    " priority repo_name branch assignee model provider tier deliverable rigor delivery"
    " created_at updated_at started_at closed_at basis"
).split()
DUBLIN = zoneinfo.ZoneInfo("Europe/Dublin")

# FAKE_AXI ends on its last verb's branch, so this one follows it.
STEPS_AXI = (
    FAKE_AXI
    + r"""elif verb == "api":
    import re, sqlite3
    channel, ask = args[0], json.loads(args[1])
    # The app's engine reads only the views a request names, and refuses others.
    named = set(re.findall(r"\bv_[a-z_]+_v[0-9]+\b", ask["sql"]))
    # How many more queries the app stops at its panels' 250 ms cap, or "every".
    cut = state / "cut"
    left = cut.read_text() if cut.exists() else "0"
    if left != "0":
        if left != "every":
            left = str(int(left) - 1)
            cut.write_text(left)
            # The mode the app answers in once it stops cutting.
            then = state / "then"
            if left == "0" and then.exists():
                (state / "mode").write_text(then.read_text())
        # The app's answer, word for word (sqlService.ts timedOut, SQL_LIMITS.timeMs).
        value = {"refused": "sql_timeout",
                 "message": "the query ran past 250 ms and was stopped;"
                            " narrow it with a WHERE or a LIMIT"}
    elif mode == "stalls":
        # The app takes the query and never answers: the evening journal's read
        # of 28 Dec 2026 at 21:31 Dublin time.
        time.sleep(30)
        sys.exit(1)
    elif mode == "sql-refused" or not named <= set(ask["views"]):
        value = {"refused": "sql_view_not_declared",
                 "message": 'the query reads "v_tasks_v1"; a query reads only these'
                            " views, each by its plain name: v_tasks_v2, v_version_v1"}
    else:
        db = sqlite3.connect(state / "record.sqlite")
        cur = db.execute(ask["sql"], ask.get("params", []))
        cols = [d[0] for d in cur.description]
        value = {"columns": cols, "rows": [dict(zip(cols, r)) for r in cur],
                 "truncated": False, "elapsedMs": 4.18}
    # api --json prints the answer as JSON.stringify(data, null, 2).
    print(json.dumps({"channel": channel, "value": value}, indent=2))
"""
)


class StepsRelay(Relay):
    def __init__(self, tmp):
        super().__init__(tmp)
        write_exec(self.axi, STEPS_AXI)

    def cut(self, queries: int | str, then: str | None = None) -> None:
        """The app stops this many of the next queries at its 250 ms cap ("every": all),
        then answers in the mode `then` names."""
        (self.state / "cut").write_text(str(queries))
        if then is not None:
            (self.state / "then").write_text(then)

    def record(self, rows: list[dict]) -> None:
        """The app's task record as its published view v_tasks_v1 shows it."""
        db = sqlite3.connect(self.state / "record.sqlite")
        db.execute(f"CREATE TABLE v_tasks_v1 ({', '.join(TASK_VIEW_COLUMNS)})")
        for n, row in enumerate(rows, 1):
            full = {"task_id": f"t{n:07x}", "key": f"APP-{n}", "priority": 2, **row}
            db.execute(
                f"INSERT INTO v_tasks_v1 ({', '.join(full)}) VALUES"
                f" ({', '.join('?' * len(full))})",
                list(full.values()),
            )
        db.commit()
        db.close()


@pytest.fixture
def relay(tmp_path):
    return StepsRelay(tmp_path)


def ms(utc: str) -> int:
    """An instant written in UTC, as the record keeps it: milliseconds since 1970."""
    return int(datetime.datetime.fromisoformat(utc).timestamp() * 1000)


def task(
    kind: str, status: str, reason: str | None, closed: str | None, **more
) -> dict:
    created = more.pop("created", "2026-10-20T09:00:00+00:00")
    return {
        "kind": kind,
        "status": status,
        "closed_reason": reason,
        "created_at": ms(created),
        "closed_at": None if closed is None else ms(closed),
        **more,
    }


def work(reason: str, closed: str, **more) -> dict:
    return task(
        "work",
        "done",
        reason,
        closed,
        tier="low",
        deliverable="change",
        rigor="standard",
        delivery="direct-pr",
        **more,
    )


def steps(relay, month: str | None = None, sender: tuple[str, ...] = ()):
    result = relay.run("steps" + (f" {month}" if month else ""), sender=sender)
    return result, (lines(result)[0] if result.returncode == 0 else None)


def test_steps_count_last_months_closed_work_against_the_month_before(relay):
    relay.record(
        [
            # December 2026: five steps, two of them merged pull requests.
            work("merged", "2026-12-01T00:00:00+00:00"),
            work("merged", "2026-12-31T23:59:59+00:00"),
            work("finished", "2026-12-09T14:10:00+00:00"),
            task(
                "work",
                "done",
                "answered",
                "2026-12-10T08:00:00+00:00",
                tier="high",
                deliverable="answer",
                delivery="local-only",
            ),
            work("released", "2026-12-22T16:00:00+00:00"),
            # Not steps: handed on to another task, dropped, the first mate's
            # operations, the owner's own decisions, and work still open.
            work("superseded", "2026-12-04T11:00:00+00:00"),
            task("work", "dropped", "cancelled", "2026-12-05T11:00:00+00:00"),
            task("work", "dropped", "failed", "2026-12-06T11:00:00+00:00"),
            task("operation", "done", "settled", "2026-12-07T11:00:00+00:00"),
            task("decision", "done", "answered", "2026-12-08T11:00:00+00:00"),
            task("work", "active", None, None, tier="low", deliverable="change"),
            # November 2026: two steps, one merged.
            work("merged", "2026-11-14T10:00:00+00:00"),
            work("finished", "2026-11-30T23:59:59+00:00"),
            # Outside both months.
            work("merged", "2026-10-31T23:59:59+00:00"),
            work("merged", "2027-01-01T00:00:00+00:00"),
        ]
    )
    write_exec(relay.bin / "ssh", FAKE_SSH_FORCED)
    # Through Kit's client and the forced command, as the monthly review runs it.
    result = subprocess.run(
        ["sh", str(CLIENT), "steps", "2026-12"],
        env=relay.env,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert lines(result) == [
        {
            "schema": "kit-relay-steps.v1",
            "zone": "Europe/Dublin",
            "record_from": "2026-10-20",
            "months": [
                {"month": "2026-12", "closed": 5, "merged": 2, "covered": "whole"},
                {"month": "2026-11", "closed": 2, "merged": 1, "covered": "whole"},
            ],
        }
    ]
    # One read through the app's published view; the client named only the month.
    [call] = relay.calls()
    assert call["argv"][:2] == ["api", "inf:sql:query"]
    assert call["argv"][3:] == ["--json"]
    assert json.loads(call["argv"][2])["views"] == ["v_tasks_v1"]
    assert call["env"] == {
        "HOME": relay.env["HOME"],
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
    }
    assert "steps month=2026-12 exit=0" in relay.logged()


JUNE = "2026-06-15T08:00:00+00:00"


def test_steps_months_are_the_owners_calendar_months(relay):
    # Summer time in Dublin is UTC+1: 23:30 UTC on 31 July is 00:30 on 1 August.
    relay.record(
        [
            work("merged", "2026-07-31T22:59:00+00:00", created=JUNE),
            work("merged", "2026-07-31T23:30:00+00:00", created=JUNE),
            work("finished", "2026-08-31T22:30:00+00:00", created=JUNE),
            work("finished", "2026-08-31T23:00:00+00:00", created=JUNE),
        ]
    )
    result, out = steps(relay, "2026-08")
    assert result.returncode == 0, result.stderr
    assert out["months"] == [
        {"month": "2026-08", "closed": 2, "merged": 1, "covered": "whole"},
        {"month": "2026-07", "closed": 1, "merged": 1, "covered": "whole"},
    ]


def test_steps_before_the_record_began_are_not_recorded_never_zero(relay):
    # The record began mid-December, as the owner's did.
    relay.record(
        [
            task(
                "operation",
                "done",
                "settled",
                "2026-12-15T20:43:22+00:00",
                created="2026-12-15T20:43:22+00:00",
            ),
            work(
                "merged",
                "2026-12-20T10:00:00+00:00",
                created="2026-12-16T09:00:00+00:00",
            ),
        ]
    )
    result, out = steps(relay, "2026-12")
    assert result.returncode == 0, result.stderr
    assert out["record_from"] == "2026-12-15"
    assert out["months"] == [
        {"month": "2026-12", "closed": 1, "merged": 1, "covered": "part"},
        {"month": "2026-11", "closed": None, "merged": None, "covered": "none"},
    ]
    # In January's review December stays part: the record began inside it.
    result, out = steps(relay, "2027-01")
    assert out["months"] == [
        {"month": "2027-01", "closed": 0, "merged": 0, "covered": "whole"},
        {"month": "2026-12", "closed": 1, "merged": 1, "covered": "part"},
    ]


def test_steps_on_an_empty_record_count_nothing(relay):
    relay.record([])
    result, out = steps(relay, "2026-12")
    assert result.returncode == 0, result.stderr
    assert out["record_from"] is None
    assert [m["covered"] for m in out["months"]] == ["none", "none"]
    assert [m["closed"] for m in out["months"]] == [None, None]


def test_steps_with_no_month_read_last_month_in_dublin(relay):
    relay.record([])

    def last_month() -> str:
        first = datetime.datetime.now(DUBLIN).date().replace(day=1)
        return (first - datetime.timedelta(days=1)).strftime("%Y-%m")

    before = last_month()
    result, out = steps(relay)
    after = last_month()
    assert result.returncode == 0, result.stderr
    # A run across midnight on the 1st may read either month.
    assert out["months"][0]["month"] in {before, after}
    assert "steps month=last exit=0" in relay.logged()


@pytest.mark.parametrize(
    "sender", [("dashboard",), ("finance-sentry",), ("openclaw",), ("connector",)]
)
def test_steps_are_kits_read_alone(relay, sender):
    relay.record([])
    result, _ = steps(relay, "2026-12", sender)
    assert result.returncode == 64
    assert result.stderr.decode() == (
        "kit-relay: refused: steps is Kit's read; this key has note and receipts\n"
    )
    assert relay.calls() == []


@pytest.mark.parametrize(
    "cmd",
    [
        "steps 2026-13",
        "steps 2026-00",
        "steps 2026-1",
        "steps 26-12",
        "steps last",
        "steps 2026-12 2026-11",
        "steps 1999-12",
    ],
)
def test_steps_take_one_month_or_none(relay, cmd):
    result = relay.run(cmd)
    assert result.returncode == 64
    assert result.stderr.decode().startswith("kit-relay: refused: ")
    assert relay.calls() == []


@pytest.mark.parametrize(
    "mode, why",
    [
        ("closed", "Infinitary is not open, so infinitary-axi cannot reach it"),
        ("off", "infinitary-axi is off in Settings \u2192 Integrations."),
        ("garbage", "unreadable answer from Infinitary"),
        ("sql-refused", 'the record refused the count: the query reads "v_tasks_v1"'),
    ],
)
def test_steps_that_cannot_be_read_exit_75_and_print_nothing(relay, mode, why):
    relay.record([work("merged", "2026-12-20T10:00:00+00:00")])
    relay.set_mode(mode)
    result, _ = steps(relay, "2026-12")
    assert result.returncode == 75
    assert result.stdout == b""
    err = result.stderr.decode()
    assert err.startswith("kit-relay: refused: steps not read from Infinitary (")
    assert why in err


def test_client_steps_with_and_without_a_month(recording_ssh):
    result, argv, sent = recording_ssh("steps")
    assert result.returncode == 0
    assert argv == ["-F", CONF, "relay", "steps"]
    assert sent == b""
    _, argv, _ = recording_ssh("steps", "2026-11")
    assert argv == ["-F", CONF, "relay", "steps", "2026-11"]


@pytest.mark.parametrize(
    "args", [["steps", "last"], ["steps", "2026-1"], ["steps", "2026-12", "extra"]]
)
def test_client_refuses_a_steps_word_that_is_not_one_month(recording_ssh, args):
    result, argv, _ = recording_ssh(*args)
    assert result.returncode == 64
    assert argv is None
