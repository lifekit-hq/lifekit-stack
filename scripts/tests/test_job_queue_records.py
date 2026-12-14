"""The fleet store side of the job queue (lifekit-stack#834): an item's type and
stage, the record-only kinds and retention per type (docs/runbook.md, "Shared job
queue"). test_job_queue.py covers the jobs the queue runs itself.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[2] / "skills/job-queue"
_SPEC = importlib.util.spec_from_file_location("jobq_records", SKILL / "jobq.py")
jobq = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(jobq)

DAY = 86400
ENVELOPE = {
    "origin": "grafana",
    "owner": "firstmate",
    "class": "ops",
    "acceptance": "the alert is resolved",
    "fingerprint": "disk-full",
    "thread": "alert-disk",
}
FLAGS = [a for k, v in ENVELOPE.items() for a in (f"--{k}", v)]
T = "2999-01-01T12:00:00Z"
T_EPOCH = 32472187200.0


@pytest.fixture
def q(tmp_path, monkeypatch):
    monkeypatch.setenv("JOBQ_DIR", str(tmp_path / "queue"))
    monkeypatch.setenv("LIFEKIT_EGRESS_PROXY", "direct")
    for k in [k for k in os.environ if k.startswith("JOBQ_") and k != "JOBQ_DIR"]:
        monkeypatch.delenv(k)
    return tmp_path / "queue"


def _record(kind="alert", key="disk", now=1000.0, **kw):
    kw = {"handler": [], "probe": "", "envelope": ENVELOPE, **kw}
    return jobq.add(kind, key, owner="firstmate", now=now, **kw)


def _run_job(key="AAA", now=1000.0, **kw):
    kw = {"handler": ["true"], "probe": "", **kw}
    return jobq.add("video", key, owner="video-eval", now=now, **kw)


def _cli(*args):
    return subprocess.run(
        [sys.executable, str(SKILL / "jobq.py"), *args],
        capture_output=True,
        text=True,
        timeout=30,
    )


def _receipt(*args):
    r = _cli(*args)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _listed(now=2000.0):
    return {i["ref"]: i for i in jobq.envelopes(now)["jobs"]}


# --- type and stage ---------------------------------------------------------------


@pytest.mark.parametrize("type_", jobq.TYPES)
@pytest.mark.parametrize("stage", jobq.STAGES)
def test_enqueue_takes_every_type_and_stage_into_the_receipt_and_the_list(
    q, type_, stage
):
    args = (
        ["video", "AAA", "--skill", "s", "--handler", '["true"]']
        if type_ == "idea"
        else [type_, "AAA", *FLAGS]
    )
    got = _receipt("enqueue", *args, "--type", type_, "--stage", stage)
    assert (got["type"], got["stage"], got["state"]) == (type_, stage, "submitted")
    assert _receipt("status", got["id"]) == got
    (row,) = json.loads(_cli("list", "--json").stdout)["jobs"]
    assert (row["type"], row["stage"]) == (type_, stage)
    assert (row["status"], row["state"]) == ("queued", "submitted")


def test_an_item_with_no_type_or_stage_lists_and_answers_as_before(q):
    got = _receipt("enqueue", "video", "AAA", "--skill", "s", "--handler", '["true"]')
    assert set(got) == {"id", "url", "state"}
    (row,) = json.loads(_cli("list", "--json").stdout)["jobs"]
    assert row["stage"] == "queued"
    assert not {"type", "status"} & set(row)


def test_a_type_with_no_stage_is_at_capture_and_a_stage_needs_no_type(q):
    _record()
    _run_job(stage="Build")
    assert _listed()["alert-disk"]["stage"] == "Capture"
    assert _listed()["video-AAA"]["stage"] == "Build"
    assert "type" not in _listed()["video-AAA"]
    assert "alert/Capture  record-only" in jobq.listing(2000.0)


@pytest.mark.parametrize("flag", [("--type", "mail"), ("--stage", "capture")])
def test_enqueue_refuses_an_unknown_type_or_stage(q, flag):
    args = ["enqueue", "video", "AAA", "--skill", "s", "--handler", '["true"]']
    assert _cli(*args, *flag).returncode == 1
    with pytest.raises(ValueError):
        _run_job(**{flag[0].removeprefix("--"): flag[1]})
    assert jobq.envelopes()["jobs"] == []


# --- record-only items --------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        {"handler": ["true"]},
        {"probe": "www.example.com"},
        {"quiet": True},
        {"envelope": None},
        {"type": "doc"},
    ],
)
def test_a_record_only_kind_refuses_what_only_a_run_needs(q, bad):
    with pytest.raises(ValueError):
        _record(**bad)
    assert jobq.get("alert-disk") is None


@pytest.mark.parametrize(
    "args",
    [
        ["alert", "disk"],
        ["alert", "disk", *FLAGS, "--skill", "s"],
        ["alert", "disk", *FLAGS, "--handler", '["true"]'],
        ["video", "AAA", *FLAGS],
        ["video", "AAA", "--skill", "s", *FLAGS],
    ],
)
def test_enqueue_asks_for_the_envelope_or_the_handler_by_kind(q, args):
    assert _cli("enqueue", *args).returncode == 1


def test_the_gate_and_the_launcher_never_start_a_record_only_item(q):
    _record()
    assert jobq.next_job(2000.0) == ("idle", "")
    assert jobq.claim("alert-disk", 2000.0) is None
    jobq.claim_record("alert-disk", 2000.0)
    assert jobq.next_job(9999999.0) == ("idle", "")  # its lease is long gone
    assert jobq.get("alert-disk")["status"] == "running"


@pytest.mark.parametrize("claimed", [False, True])
def test_a_record_only_item_holds_no_job_back(q, claimed):
    _record(now=500.0)
    if claimed:
        jobq.claim_record("alert-disk", 1000.0)
    assert _run_job(now=1000.0) == (True, 1)
    assert jobq.position("video-AAA") == (1, 1)
    assert jobq.depth(1100.0)["waiting"] == 1
    assert _listed()["video-AAA"]["waiting"] == "runs at the next drain"
    assert jobq.claim("video-AAA", 1100.0)["status"] == "running"


def test_a_queued_record_only_item_waits_to_be_claimed(q):
    _record()
    assert _listed()["alert-disk"]["waiting_on"] == "claim"


def test_a_record_only_item_moves_by_claim_and_finish(q):
    _receipt("enqueue", "alert", "disk", *FLAGS)
    assert _receipt("claim", "alert-disk")["state"] == "working"
    assert _receipt("finish", "alert-disk", "disk cleared")["state"] == "completed"
    job = jobq.get("alert-disk")
    assert (job["result"], job["attempts"]) == ("disk cleared", 0)
    for move in (["claim"], ["finish"], ["close"]):
        tail = ["completed"] if move == ["close"] else []
        assert _cli(*move, "alert-disk", *tail).returncode == 1
    assert jobq.get("alert-disk") == job


@pytest.mark.parametrize("state", ["completed", "failed"])
@pytest.mark.parametrize("claimed", [False, True])
def test_close_ends_an_open_item_claimed_or_not(q, claimed, state):
    _record()
    if claimed:
        jobq.claim_record("alert-disk", 1000.0)
    got = _receipt("close", "alert-disk", state, "why")
    assert got["state"] == state
    assert jobq.get("alert-disk")["result"] == "why"


@pytest.mark.parametrize("state", ["", "done", "working"])
def test_close_takes_only_completed_or_failed(q, state):
    _record()
    assert _cli("close", "alert-disk", state).returncode == 1
    assert jobq.get("alert-disk")["status"] == "queued"


def test_finish_needs_a_claim_and_a_claim_is_held_for_its_lease(q):
    _record()
    with pytest.raises(ValueError, match="submitted, not working"):
        jobq.finish_record("alert-disk")
    jobq.claim_record("alert-disk", 1000.0)
    with pytest.raises(ValueError, match="working: not claimed"):
        jobq.claim_record("alert-disk", 1000.0 + 30 * 60)
    assert jobq.claim_record("alert-disk", 1001.0 + 30 * 60)["claimed_at"] == 2801.0


def test_only_one_of_many_claims_takes_the_item(q):
    _record()
    with ThreadPoolExecutor(8) as pool:
        codes = list(
            pool.map(lambda _: _cli("claim", "alert-disk").returncode, "x" * 8)
        )
    assert sorted(codes) == [0] + [1] * 7


def test_the_moves_refuse_a_job_the_queue_runs_and_a_missing_one(q):
    _run_job()
    for args in (["claim"], ["finish"], ["close", "failed"]):
        for jid in ("video-AAA", "alert-none"):
            assert _cli(args[0], jid, *args[1:]).returncode == 1
    assert jobq.get("video-AAA")["status"] == "queued"
    _record()
    for report in (
        lambda: jobq.finish("alert-disk", "x"),
        lambda: jobq.retry("alert-disk", "x"),
        lambda: jobq.release("alert-disk"),
    ):
        with pytest.raises(ValueError, match="record-only"):
            report()


def test_a_repeat_counts_on_the_open_item_and_reopens_a_closed_one(q):
    _record()
    assert _record(now=1100.0)[0] is False
    assert jobq.get("alert-disk")["repeats"] == 1
    jobq.close_record("alert-disk", "completed", now=1200.0)
    assert _record(now=1300.0)[0] is True
    job = jobq.get("alert-disk")
    assert (job["status"], job["reopens"]["finished_at"]) == ("queued", 1200.0)


# --- priority, hold, until, blocked-by and ready ------------------------------------


def _ready(now=2000.0):
    return [i["ref"] for i in jobq.ready(now)["jobs"]]


def test_enqueue_and_set_take_the_scheduling_fields_and_set_clears_them(q):
    _record(key="first")
    flags = ["--priority", "0", "--hold", "captain:wants  a look", "--until", T]
    got = _receipt(
        "enqueue", "alert", "disk", *FLAGS, *flags, "--blocked-by", "alert-first"
    )
    assert set(got) == {"id", "url", "state", "type", "stage"}
    row = _listed()["alert-disk"]
    assert (row["priority"], row["until"]) == (0, T_EPOCH)
    assert row["hold"] == {"kind": "captain", "reason": "wants a look"}
    assert row["blocked_by"] == ["alert-first"]
    assert (row["waiting_on"], row["waiting"]) == ("hold", "held: captain")

    _receipt("set", "alert-disk", "--priority", "4", "--hold", "")
    row = _listed()["alert-disk"]
    assert (row["priority"], row["waiting_on"]) == (4, "blocked")
    assert "hold" not in row
    _receipt("set", "alert-disk", "--blocked-by", "")
    assert _listed()["alert-disk"]["waiting_on"] == "until"
    _receipt("set", "alert-disk", "--until", "")
    row = _listed()["alert-disk"]
    assert row["waiting_on"] == "claim"
    assert not {"hold", "until", "blocked_by"} & set(row)


def test_a_repeat_leaves_the_scheduling_fields_of_an_open_item(q):
    _record(priority=1)
    _record(priority=3, hold="captain:later")
    job = jobq.get("alert-disk")
    assert (job["priority"], job.get("hold")) == (1, None)


@pytest.mark.parametrize(
    "flags",
    [
        ["--priority", "5"],
        ["--priority", "high"],
        ["--hold", "captain"],
        ["--hold", ":why"],
        ["--until", "tomorrow"],
        ["--blocked-by", "alert-none"],
        ["--blocked-by", "alert-disk"],
    ],
)
def test_a_bad_scheduling_value_is_refused_and_changes_nothing(q, flags):
    assert _cli("enqueue", "alert", "disk", *FLAGS, *flags).returncode == 1
    assert jobq.get("alert-disk") is None
    _record()
    before = jobq.get("alert-disk")
    assert _cli("set", "alert-disk", *flags).returncode == 1
    assert jobq.get("alert-disk") == before


def test_set_needs_an_open_item_and_something_to_set(q):
    assert _cli("set", "alert-disk", "--priority", "1").returncode == 1
    _record()
    assert _cli("set", "alert-disk").returncode == 1
    jobq.close_record("alert-disk", "completed")
    assert _cli("set", "alert-disk", "--priority", "1").returncode == 1


def test_a_ring_of_blockers_is_refused(q):
    for key in "abc":
        _record(key=key)
    jobq.set_fields("alert-b", blocked_by=["alert-a"])
    jobq.set_fields("alert-c", blocked_by=["alert-b"])
    with pytest.raises(ValueError, match="ring"):
        jobq.set_fields("alert-a", blocked_by=["alert-c"])
    jobq.close_record("alert-b", "completed")  # a finished item blocks nothing
    jobq.set_fields("alert-a", blocked_by=["alert-c"])


def test_ready_lists_what_can_be_worked_by_priority_then_age(q):
    _record(key="old", now=100.0)  # no priority: 2
    _record(key="new", now=300.0, priority=2)
    _record(key="urgent", now=400.0, priority=0)
    _record(key="low", now=50.0, priority=4)
    _run_job(now=200.0, priority=1)
    _record(key="held", priority=0, hold="captain:why")
    _record(key="later", priority=0, until=T)
    _record(key="blocked", priority=0, blocked_by=["alert-old"])
    _record(key="done", priority=0)
    jobq.close_record("alert-done", "completed")
    _record(key="taken", priority=0)
    jobq.claim_record("alert-taken")
    got = json.loads(_cli("ready", "--json").stdout)
    assert got["schema"] == "jobq-ready.v1"
    assert [(i["ref"], i["priority"]) for i in got["jobs"]] == [
        ("alert-urgent", 0),
        ("video-AAA", 1),
        ("alert-old", 2),
        ("alert-new", 2),
        ("alert-low", 4),
    ]


@pytest.mark.parametrize("how", ["finish", "drop"])
def test_an_item_is_ready_once_every_blocker_is_gone(q, how):
    _record(key="a")
    _record(key="b")
    flags = ["--blocked-by", "alert-a", "--blocked-by", "alert-b"]
    _receipt("enqueue", "alert", "disk", *FLAGS, *flags)
    for key in "ab":
        assert "alert-disk" not in _ready()
        assert _cli("claim", "alert-disk").returncode == 1
        if how == "drop":
            jobq.drop(f"alert-{key}")
        else:
            jobq.close_record(f"alert-{key}", "completed")
    assert "alert-disk" in _ready()


def test_a_claim_past_its_lease_is_ready_again(q):
    _record()
    jobq.claim_record("alert-disk", 1000.0)
    assert _ready(1000.0 + 30 * 60) == []
    assert _ready(1001.0 + 30 * 60) == ["alert-disk"]


@pytest.mark.parametrize(
    "fields", [{"hold": "captain:why"}, {"until": T}, {"blocked_by": ["alert-x"]}]
)
def test_the_gate_starts_no_job_that_is_held_blocked_or_early(q, fields):
    _record(key="x")
    _run_job(**fields)
    assert jobq.next_job(2000.0) == ("idle", "")
    assert jobq.claim("video-AAA", 2000.0) is None
    assert jobq.get("video-AAA")["attempts"] == 0


def test_release_returns_a_claimed_item_at_its_time(q):
    _record()
    _receipt("claim", "alert-disk")
    assert _receipt("release", "alert-disk", "--until", T)["state"] == "submitted"
    assert jobq.get("alert-disk")["until"] == T_EPOCH
    assert _cli("claim", "alert-disk").returncode == 1
    assert _ready(T_EPOCH - 1) == []
    assert _ready(T_EPOCH) == ["alert-disk"]
    assert jobq.claim_record("alert-disk", T_EPOCH)["status"] == "running"
    last = jobq.history("alert-disk")["events"][-2]
    assert (last["from"], last["state"]) == ("working", "submitted")


def test_release_with_no_time_returns_the_item_at_once(q):
    _record()
    jobq.claim_record("alert-disk", 1000.0)
    jobq.release_record("alert-disk", now=1500.0)
    assert _ready(1500.0) == ["alert-disk"]
    assert _listed()["alert-disk"]["since"] == 1500.0


def test_release_takes_only_a_claimed_record_only_item(q):
    _record()
    _run_job()
    for jid in ("alert-disk", "video-AAA", "alert-none"):
        assert _cli("release", jid, "--until", T).returncode == 1
    assert "until" not in jobq.get("alert-disk")


# --- retention per type -------------------------------------------------------------


def _finished(kind):
    _record(kind, "old")
    jobq.close_record(f"{kind}-old", "completed", now=1000.0)


@pytest.mark.parametrize("kind", jobq.TYPES)
def test_retention_is_set_per_type_and_defaults_to_14_days(q, monkeypatch, kind):
    _finished(kind)
    assert f"{kind}-old" in _listed(1000.0 + 14 * DAY)
    assert f"{kind}-old" not in _listed(1001.0 + 14 * DAY)
    name = "JOBQ_KEEP_DAYS_" + kind.upper().replace("-", "_")
    monkeypatch.setenv(name, "30")
    assert f"{kind}-old" in jobq.listing(1000.0 + 30 * DAY)
    monkeypatch.setenv(name, "2")
    assert f"{kind}-old" not in jobq.listing(1001.0 + 2 * DAY)
    assert jobq.get(f"{kind}-old") is None


def test_one_types_days_leave_the_others_and_the_untyped_jobs_alone(q, monkeypatch):
    monkeypatch.setenv("JOBQ_KEEP_DAYS_ALERT", "2")
    monkeypatch.setenv("JOBQ_KEEP_DAYS_DOC", "")  # an unset compose variable
    _finished("alert")
    _finished("doc")
    _run_job()
    jobq.finish("video-AAA", "done", now=1000.0)
    assert set(_listed(1000.0 + 10 * DAY)) == {"doc-old", "video-AAA"}


@pytest.mark.parametrize("kind", ["alert", "needs-you"])
@pytest.mark.parametrize("claimed", [False, True])
def test_an_open_item_is_never_pruned(q, monkeypatch, kind, claimed):
    monkeypatch.setenv("JOBQ_KEEP_DAYS", "1")
    monkeypatch.setenv("JOBQ_KEEP_DAYS_ALERT", "1")
    monkeypatch.setenv("JOBQ_KEEP_DAYS_NEEDS_YOU", "1")
    _record(kind, "old")
    if claimed:
        jobq.claim_record(f"{kind}-old", 1000.0)
    years = 1000.0 + 1000 * DAY
    assert f"{kind}-old" in jobq.listing(years)
    jobq.next_job(years)
    assert f"{kind}-old" in _listed(years)
