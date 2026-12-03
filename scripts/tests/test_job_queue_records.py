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
    "origin": "alert-inbox",
    "owner": "firstmate",
    "class": "ops",
    "acceptance": "the alert is resolved",
    "fingerprint": "disk-full",
    "thread": "alert-disk",
}
FLAGS = [a for k, v in ENVELOPE.items() for a in (f"--{k}", v)]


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
